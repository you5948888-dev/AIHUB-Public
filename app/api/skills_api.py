"""可插拔 Skill 的 HTTP 接口。

Skill 与 Tool 的区别：Tool 是单一函数调用，Skill 是带参数校验与
Schema 描述的能力封装，可直接作为 Function Calling 的定义使用。
"""

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from ..core import BaseException as AppBaseException, ExceptionFactory, get_logger
from ..core.auth import require_admin

router = APIRouter(prefix="/api/skills", tags=["技能"])
logger = get_logger("api.skills")


def _registry():
    from ..skills import get_skill_registry

    return get_skill_registry()


def _describe(skill) -> Dict[str, Any]:
    """把 skill 描述成前端可用的结构。"""
    params = [
        {
            "name": p.name,
            "type": p.type,
            "description": p.description,
            "required": p.required,
            "default": p.default,
        }
        for p in (skill.parameters or [])
    ]
    return {
        "name": skill.name,
        "description": skill.description,
        "version": getattr(skill, "version", "1.0.0"),
        "parameters": params,
        "required_count": sum(1 for p in params if p["required"]),
        # 可直接用作 Function Calling 的定义
        "schema": skill.get_schema(),
        "module": type(skill).__module__,
        "builtin": type(skill).__module__.startswith("app.skills"),
    }


@router.get("", summary="技能列表")
def list_skills(category: Optional[str] = Query(None, description="按分类过滤")):
    """列出全部技能（内置 + skills/ 目录加载的自定义技能）。"""
    registry = _registry()
    names = registry.list_skills(category)
    items = []
    for name in names:
        skill = registry.get(name)
        if skill:
            items.append(_describe(skill))

    return {
        "status": "success",
        "data": {
            "items": items,
            "total": len(items),
            "categories": [
                {"key": c, "name": c, "count": len(registry.categories.get(c, []))} for c in registry.list_categories()
            ],
        },
    }


@router.get("/categories", summary="技能分类")
def list_skill_categories():
    registry = _registry()
    return {
        "status": "success",
        "data": [{"key": c, "count": len(registry.categories.get(c, []))} for c in registry.list_categories()],
    }


@router.get("/schemas", summary="Function Calling Schema")
def get_skill_schemas(category: Optional[str] = Query(None)):
    """按 OpenAI Function Calling 格式返回，可直接塞进请求的 tools 字段。"""
    registry = _registry()
    schemas = registry.get_schemas(category)
    return {
        "status": "success",
        "data": {
            "schemas": [{"type": "function", "function": s} for s in schemas],
            "total": len(schemas),
        },
    }


@router.post("/reload", summary="重新扫描自定义技能", dependencies=[Depends(require_admin)])
def reload_skills():
    """重新扫描 skills/ 目录。

    改了自定义 skill 文件后调用即可生效，不必重启服务。
    加载失败的文件会逐条报告——一个写坏的文件不该拖垮整批。

    **要求管理员权限**：重扫会替换掉全局技能注册表，对所有人生效。
    """
    from ..skills import get_skill_registry, last_load_summary

    # get_skill_registry(reload=True) 内部已完成扫描，这里只读摘要——
    # 再扫一次会撞上「同名 skill 已存在」的误报
    registry = get_skill_registry(reload=True)
    summary = last_load_summary()
    return {
        "status": "success",
        "data": {
            "loaded": summary["loaded"],
            "failures": summary["failures"],
            "directory": summary["directory"],
            "total": len(registry.list_skills()),
        },
        "message": f"已重新扫描：新增 {summary['loaded_count']} 个"
        + (f"，{len(summary['failures'])} 个未通过" if summary["failures"] else ""),
    }


@router.get("/{name}", summary="技能详情")
def get_skill(name: str):
    skill = _registry().get(name)
    if not skill:
        raise ExceptionFactory.not_found(f"技能不存在: {name}")
    return {"status": "success", "data": _describe(skill)}


class SkillExecuteRequest(BaseModel):
    """执行技能。"""

    args: Dict[str, Any] = Field(default_factory=dict, description="技能参数")


@router.post("/{name}/execute", summary="执行技能")
def execute_skill(name: str, payload: SkillExecuteRequest):
    """执行技能。

    依赖未配置或参数缺失会返回**明确原因**，而不是空结果——
    「执行了但没结果」和「根本没执行」是两回事。
    """
    from ..skills import SkillNotConfiguredError

    registry = _registry()
    skill = registry.get(name)
    if not skill:
        raise ExceptionFactory.not_found(f"技能不存在: {name}")

    try:
        result = registry.execute(name, **(payload.args or {}))
        return {"status": "success", "data": {"skill": name, "result": result}}
    except SkillNotConfiguredError as exc:
        # 未配置属于「可预期的不可用」，用业务异常返回可读原因
        raise ExceptionFactory.business(str(exc))
    except ValueError as exc:
        raise ExceptionFactory.validation(f"参数不合法：{exc}")
    except AppBaseException:
        # 已经带 HTTP 状态码的业务异常原样放行，交给全局处理器；
        # 这条必须写在 ``except Exception`` **之前**，否则下面的分支永远走不到
        raise
    except Exception as exc:  # noqa: BLE001
        logger.error(f"技能执行失败 {name}: {exc}")
        raise ExceptionFactory.business(f"执行失败：{type(exc).__name__}: {exc}")
