"""工具系统与工具市场 API。

覆盖需求文档：
- /api/tools：工具注册表（列表 / 详情 / Schema / 执行）——2.1.2 工具系统、5.1 接口
- /api/marketplace：工具市场（列表 / 搜索 / 安装 / 卸载）——2.1.2 工具市场
"""

import json
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from ..core import BaseException, ExceptionFactory, get_logger
from ..core.auth import require_admin
from ..core.database import DatabaseFactory
from ..tools.marketplace import ToolMarketplace
from ..tools.registry import get_tool_manager, get_tool_registry

logger = get_logger(__name__)

router = APIRouter(prefix="/api/tools", tags=["工具系统"])

marketplace_router = APIRouter(prefix="/api/marketplace", tags=["工具市场"])


def get_marketplace() -> ToolMarketplace:
    """工具市场目录，**每次现取**。

    早先这里是进程级单例 + 写死 `installed: True`：目录会随进程老化（新建的
    自定义工具永远不出现在市场里），而 `installed` 从头到尾没人读（第 114 轮 W1）。
    现在内置工具标 `uninstallable=False`（代码随进程走，没有装卸语义），
    自定义工具的 `installed` 直接取数据库的 `enabled` —— 那正是运行器过滤用的标志。
    """
    manager = get_tool_manager()
    registry = manager.registry if hasattr(manager, "registry") else get_tool_registry()

    market = ToolMarketplace(registry)
    for name, tool in registry.get_all_tools().items():
        market.register_tool(
            name,
            {
                "id": name,
                "name": tool.name,
                "description": tool.description,
                "category": "builtin",
                "installed": True,
                "uninstallable": False,
                "version": "1.0.0",
                "author": "AIHUB",
            },
        )
    for row in _custom_tools():
        market.register_tool(
            row["name"],
            {
                "id": row["name"],
                "name": row["name"],
                "description": row.get("description") or "",
                "category": "custom",
                "installed": bool(row.get("enabled")),
                "uninstallable": True,
                "version": "1.0.0",
                "author": row.get("created_by") or "自定义",
            },
        )
    return market


class ToolExecuteRequest(BaseModel):
    """工具执行请求。"""

    params: Dict[str, Any] = Field(default_factory=dict, description="工具入参")


class InstallToolRequest(BaseModel):
    """安装/卸载工具请求。"""

    tool_id: str = Field(..., description="工具ID")


# ========== 工具注册表 ==========


@router.get("", summary="获取工具列表")
def list_tools():
    """列出所有工具：内置（只读）+ 自定义（可增删改）。"""
    try:
        builtin = get_tool_manager().get_all_tools()
        # 统一字段名，前端不必区分两套结构
        items = [{**t, "source": "builtin", "source_name": "内置", "editable": False, "enabled": True} for t in builtin]
        custom = _custom_tools()
        return {
            "status": "success",
            "data": {
                "items": items + custom,
                "total": len(items) + len(custom),
                "builtin_count": len(items),
                "custom_count": len(custom),
            },
        }
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"获取工具列表失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/schemas", summary="获取 Function Calling 工具 Schema")
def get_tool_schemas():
    """获取所有工具的 JSON Schema，供 LLM Function Calling 使用。"""
    try:
        return {"status": "success", "data": get_tool_manager().get_schemas()}
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"获取工具 Schema 失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# ========== 自定义工具 CRUD ==========
#
# 内置工具是代码（只读）；自定义工具是配置（可增删改）。
# 刻意不提供「任意代码执行」类型——配置式的 HTTP 与模板工具
# 已覆盖大多数需求，且边界清晰、可审计。


def _custom_tools() -> List[dict]:
    """读取全部自定义工具，失败时返回空（不影响内置工具可用）。"""
    from ..models import CustomTool

    try:
        with DatabaseFactory.session_scope() as session:
            rows = session.query(CustomTool).order_by(CustomTool.id.desc()).all()
            return [r.to_dict() for r in rows]
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"读取自定义工具失败（仅返回内置）: {exc}")
        return []


def _validate_tool_config(tool_type: str, config: dict, parameters: list) -> None:
    """建之前先校验配置，避免存进去一个跑不起来的工具。"""
    if tool_type == "http":
        url = (config or {}).get("url") or ""
        if not url.strip():
            raise ExceptionFactory.validation("HTTP 工具必须配置 url")
        if not url.startswith(("http://", "https://")):
            raise ExceptionFactory.validation("url 必须以 http:// 或 https:// 开头")
        method = ((config or {}).get("method") or "GET").upper()
        if method not in ("GET", "POST", "PUT", "PATCH", "DELETE"):
            raise ExceptionFactory.validation(f"不支持的请求方法: {method}")
    elif tool_type == "template":
        if not ((config or {}).get("template") or "").strip():
            raise ExceptionFactory.validation("模板工具必须配置 template")
    else:
        raise ExceptionFactory.validation(f"不支持的工具类型: {tool_type}")

    if not parameters:
        raise ExceptionFactory.validation("至少定义一个参数，否则模型无法传入内容")


@router.get("/types", summary="工具类型清单")
def list_tool_types():
    """返回可创建的工具类型及其配置说明。"""
    from ..models import TOOL_TYPES

    return {
        "status": "success",
        "data": {
            "types": [
                {
                    "key": "http",
                    "name": "HTTP 请求",
                    "desc": TOOL_TYPES["http"],
                    "config_fields": [
                        {
                            "key": "url",
                            "label": "请求地址",
                            "required": True,
                            "placeholder": "https://api.example.com/search?q={{query}}",
                        },
                        {"key": "method", "label": "请求方法", "required": False, "placeholder": "GET / POST"},
                        {
                            "key": "body_template",
                            "label": "请求体（JSON，支持 {{变量}}）",
                            "required": False,
                            "placeholder": '{"q": "{{query}}"}',
                        },
                        {"key": "timeout", "label": "超时秒数", "required": False, "placeholder": "15"},
                    ],
                },
                {
                    "key": "template",
                    "name": "文本模板",
                    "desc": TOOL_TYPES["template"],
                    "config_fields": [
                        {
                            "key": "template",
                            "label": "模板内容",
                            "required": True,
                            "placeholder": "根据 {{topic}} 生成三条要点：",
                        },
                    ],
                },
            ],
            "note": "不提供任意代码执行——服务端跑用户代码风险过高。" "需要执行代码请写自定义 skill 放进 skills/ 目录。",
        },
    }


class CustomToolRequest(BaseModel):
    """创建 / 更新自定义工具。"""

    name: str = Field(
        ...,
        min_length=1,
        max_length=64,
        pattern=r"^[a-zA-Z][a-zA-Z0-9_]*$",
        description="工具标识，字母开头，仅含字母数字下划线",
    )
    description: str = Field(..., min_length=1, description="模型据此判断何时调用")
    tool_type: str = Field("http", description="http / template")
    parameters: List[dict] = Field(default_factory=list, description="参数定义")
    config: Dict[str, Any] = Field(default_factory=dict, description="类型相关配置")
    enabled: bool = True


@router.post("", summary="新建自定义工具", dependencies=[Depends(require_admin)])
def create_custom_tool(payload: CustomToolRequest):
    """新建工具。创建前会校验配置，避免存进去一个跑不起来的工具。

    **要求管理员权限**：注册进来的工具进入**全局**注册表，任意智能体 /
    工作流都能按名字调用；且它携带可执行配置（HTTP 地址 / 模板），
    属于「平台能力」而不是「平台内容」。
    """
    from ..models import CustomTool

    _validate_tool_config(payload.tool_type, payload.config, payload.parameters)

    try:
        with DatabaseFactory.session_scope() as session:
            if session.query(CustomTool).filter(CustomTool.name == payload.name).first():
                raise ExceptionFactory.validation(f"工具名已存在: {payload.name}")

            row = CustomTool(
                name=payload.name,
                description=payload.description.strip(),
                tool_type=payload.tool_type,
                parameters_json=json.dumps(payload.parameters, ensure_ascii=False),
                config_json=json.dumps(payload.config, ensure_ascii=False),
                enabled=1 if payload.enabled else 0,
            )
            session.add(row)
            session.flush()
            data = row.to_dict()
    except BaseException:
        raise
    except Exception as exc:
        raise ExceptionFactory.database_error(f"新建工具失败: {exc}")

    return {"status": "success", "data": data, "message": f"已创建，定义了 {len(payload.parameters)} 个参数"}


@router.put("/{name}", summary="更新自定义工具", dependencies=[Depends(require_admin)])
def update_custom_tool(name: str, payload: CustomToolRequest):
    """更新工具。内置工具不可改。

    **要求管理员权限**：同「新建」——改了会让所有调用它的人受影响。
    """
    from ..models import CustomTool

    if get_tool_manager().get_tool(name) is not None:
        raise ExceptionFactory.validation("内置工具不可修改；如需定制请新建一个自定义工具")

    _validate_tool_config(payload.tool_type, payload.config, payload.parameters)

    try:
        with DatabaseFactory.session_scope() as session:
            row = session.query(CustomTool).filter(CustomTool.name == name).first()
            if not row:
                raise ExceptionFactory.not_found(f"工具不存在: {name}")
            row.description = payload.description.strip()
            row.tool_type = payload.tool_type
            row.parameters_json = json.dumps(payload.parameters, ensure_ascii=False)
            row.config_json = json.dumps(payload.config, ensure_ascii=False)
            row.enabled = 1 if payload.enabled else 0
            session.flush()
            data = row.to_dict()
    except BaseException:
        raise
    except Exception as exc:
        raise ExceptionFactory.database_error(f"更新工具失败: {exc}")

    return {"status": "success", "data": data}


@router.delete("/{name}", summary="删除自定义工具", dependencies=[Depends(require_admin)])
def delete_custom_tool(name: str):
    """删除自定义工具。

    **要求管理员权限**：别人正在用的工作流 / 智能体会因此少一个工具。
    """
    from ..models import CustomTool

    if get_tool_manager().get_tool(name) is not None:
        raise ExceptionFactory.validation("内置工具不可删除")

    try:
        with DatabaseFactory.session_scope() as session:
            row = session.query(CustomTool).filter(CustomTool.name == name).first()
            if not row:
                raise ExceptionFactory.not_found(f"工具不存在: {name}")
            session.delete(row)
    except BaseException:
        raise
    except Exception as exc:
        raise ExceptionFactory.database_error(f"删除工具失败: {exc}")

    return {"status": "success", "message": "已删除"}


@router.post("/{name}/toggle", summary="启用/停用自定义工具", dependencies=[Depends(require_admin)])
def toggle_custom_tool(name: str):
    """启用 / 停用自定义工具。

    **要求管理员权限**：停用会让所有依赖它的智能体 / 工作流执行失败。
    """
    from ..models import CustomTool

    try:
        with DatabaseFactory.session_scope() as session:
            row = session.query(CustomTool).filter(CustomTool.name == name).first()
            if not row:
                raise ExceptionFactory.not_found(f"工具不存在: {name}")
            row.enabled = 0 if row.enabled else 1
            session.flush()
            data = row.to_dict()
    except BaseException:
        raise
    except Exception as exc:
        raise ExceptionFactory.database_error(f"切换状态失败: {exc}")

    return {"status": "success", "data": data, "message": "已启用" if data["enabled"] else "已停用"}


class ToolTestRequest(BaseModel):
    """测试执行自定义工具。"""

    args: Dict[str, Any] = Field(default_factory=dict)


@router.post("/{name}/test", summary="测试自定义工具")
def test_custom_tool(name: str, payload: ToolTestRequest):
    """用给定参数真实执行一次，确认配置正确再挂到智能体上。

    只对自定义工具开放——内置工具的测试走 execute 接口。
    """
    from ..models import CustomTool
    from ..tools.custom_tool import CustomToolAdapter

    try:
        with DatabaseFactory.session_scope() as session:
            row = session.query(CustomTool).filter(CustomTool.name == name).first()
            if not row:
                raise ExceptionFactory.not_found(f"自定义工具不存在: {name}")
            data = row.to_dict()
    except BaseException:
        raise
    except Exception as exc:
        raise ExceptionFactory.database_error(f"读取工具失败: {exc}")

    adapter = CustomToolAdapter(data)
    try:
        args = adapter.validate_parameters(**(payload.args or {}))
    except ValueError as exc:
        raise ExceptionFactory.validation(f"参数不合法：{exc}")

    result = adapter.execute(**args)
    ok = not (isinstance(result, dict) and result.get("error"))
    return {
        "status": "success",
        "data": {"ok": ok, "result": result, "schema": adapter.to_schema()},
    }


class ToolDraftRequest(BaseModel):
    """测试尚未保存的工具配置。"""

    tool: Dict[str, Any] = Field(..., description="工具定义")
    args: Dict[str, Any] = Field(default_factory=dict, description="测试参数")


@router.post("/_draft-test", summary="测试未保存的工具配置")
def test_tool_draft(payload: ToolDraftRequest):
    """先验证配置是否跑得通，再决定要不要保存。

    避免「存了一堆跑不起来的工具」——那种情况下用户只有真去调用时才发现。
    """
    from ..tools.custom_tool import CustomToolAdapter

    draft = payload.tool or {}
    try:
        _validate_tool_config(
            draft.get("tool_type") or "http", draft.get("config") or {}, draft.get("parameters") or []
        )
    except BaseException:
        raise

    adapter = CustomToolAdapter({**draft, "name": draft.get("name") or "draft"})
    try:
        args = adapter.validate_parameters(**(payload.args or {}))
    except ValueError as exc:
        raise ExceptionFactory.validation(f"参数不合法：{exc}")

    result = adapter.execute(**args)
    ok = not (isinstance(result, dict) and result.get("error"))
    return {"status": "success", "data": {"ok": ok, "result": result, "schema": adapter.to_schema()}}


@router.get("/{name}", summary="获取工具详情")
def get_tool(name: str):
    """获取单个工具详情与参数 Schema。"""
    manager = get_tool_manager()
    tool = manager.get_tool(name)
    if tool is None:
        raise HTTPException(status_code=404, detail=f"工具不存在: {name}")
    return {
        "status": "success",
        "data": {
            "name": tool.name,
            "description": tool.description,
            "parameters": [
                {"name": p.name, "type": p.type, "description": p.description, "required": p.required}
                for p in tool.get_parameters()
            ],
        },
    }


@router.post("/{name}/execute", summary="执行工具")
def execute_tool(name: str, request: ToolExecuteRequest):
    """执行指定工具，返回执行结果。"""
    try:
        manager = get_tool_manager()
        if manager.get_tool(name) is None:
            raise HTTPException(status_code=404, detail=f"工具不存在: {name}")
        result = manager.execute_tool(name, **request.params)
        return {"status": "success", "data": {"name": name, "result": result}}
    except HTTPException:
        raise
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"执行工具 {name} 失败: {e}")
        raise HTTPException(status_code=500, detail=f"执行工具失败: {e}")


# ========== 工具市场 ==========


@marketplace_router.get("", summary="获取工具市场列表")
def marketplace_list(category: Optional[str] = Query(None, description="分类过滤")):
    """列出工具市场中的工具。"""
    try:
        return {"status": "success", "data": get_marketplace().list_tools(category)}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@marketplace_router.get("/search", summary="搜索工具")
def marketplace_search(q: str = Query(..., description="搜索关键词")):
    """按名称/描述搜索工具。"""
    try:
        return {"status": "success", "data": get_marketplace().search_tools(q)}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@marketplace_router.post("/install", summary="安装工具", dependencies=[Depends(require_admin)])
async def marketplace_install(request: InstallToolRequest):
    """安装（启用）一个自定义工具。

    **要求管理员权限**：启用是**全局**效果，所有智能体 / 工作流都能选到它。
    写入的是 `CustomTool.enabled`，运行器加载自定义工具时按这个标志过滤，
    所以「安装」之后工具真的会出现在可调用集合里（第 114 轮 W1 之前的写法
    只翻进程内存里的一个标志位，谁都不读）。
    """
    return await _set_custom_tool_state(request.tool_id, True)


@marketplace_router.post("/uninstall", summary="卸载工具", dependencies=[Depends(require_admin)])
async def marketplace_uninstall(request: InstallToolRequest):
    """卸载（停用）一个自定义工具。

    **要求管理员权限**：停用会让别人正在用的智能体 / 工作流少一个工具。
    内置工具随代码提供，**没有卸载语义** —— 对内置工具调用本接口返回 400，
    并说明去哪儿停用（智能体配置里取消勾选）。
    """
    return await _set_custom_tool_state(request.tool_id, False)


async def _set_custom_tool_state(tool_id: str, installed: bool):
    """把「安装 / 卸载」落到 `CustomTool.enabled` 这一个真源上。"""
    from ..models import CustomTool

    stripped = (tool_id or "").strip()
    if not stripped:
        raise HTTPException(status_code=400, detail="tool_id 不能为空")
    try:
        with DatabaseFactory.session_scope() as session:
            row = session.query(CustomTool).filter(CustomTool.name == stripped).first()
            if row is None:
                if get_marketplace().has_tool(stripped):
                    raise HTTPException(
                        status_code=400,
                        detail=(
                            f"{stripped} 是内置工具，随代码提供、没有卸载这回事；"
                            "要在某个智能体里不用它，请在智能体配置里取消勾选"
                        ),
                    )
                raise HTTPException(status_code=404, detail=f"工具不存在: {stripped}")
            row.enabled = 1 if installed else 0
            name = row.name
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

    action = "已安装" if installed else "已卸载"
    return {
        "status": "success",
        "data": {"tool_id": name, "installed": installed},
        "message": f"工具 {name} {action}",
    }

