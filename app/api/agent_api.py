"""智能体管理API。

把智能体做成可配置、可选择、可执行的实体：
选模型、写提示词（或引用提示词库）、挂工具、挂知识库；
多智能体则配置成员与协作模式。
"""

import json
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from ..core import BaseException, ExceptionFactory, get_logger
from ..core.database import DatabaseFactory
from ..models import AGGREGATE_MODES, COLLAB_MODES, Agent, KnowledgeBase

logger = get_logger(__name__)

router = APIRouter(prefix="/api/agents", tags=["智能体管理"])


class AgentCreate(BaseModel):
    """创建 / 更新智能体。"""

    name: str = Field(..., min_length=1, max_length=200)
    description: Optional[str] = None
    icon: Optional[str] = Field(None, max_length=20)
    agent_type: str = Field("single", pattern="^(single|multi)$")
    model: Optional[str] = Field(None, max_length=100)
    system_prompt: Optional[str] = None
    prompt_id: Optional[int] = None
    prompt_version: Optional[int] = None
    temperature: float = Field(0.7, ge=0, le=2)
    max_steps: int = Field(6, ge=1, le=50)
    tools: List[str] = Field(default_factory=list)
    skills: List[str] = Field(default_factory=list, description="挂载的技能名列表")
    knowledge_base_ids: List[int] = Field(default_factory=list)
    members: List[int] = Field(default_factory=list)
    collaboration_mode: str = Field("sequential")
    aggregate_mode: str = Field("summary", description="成员结果的汇总方式")
    max_rounds: int = Field(3, ge=1, le=20, description="多智能体最大轮次")
    enabled: bool = True


class AgentRunRequest(BaseModel):
    """试跑请求。"""

    query: str = Field(..., min_length=1)
    history: List[Dict[str, str]] = Field(default_factory=list)


def _tool_catalog() -> Tuple[List[Dict[str, str]], Optional[str]]:
    """可挂载的工具清单。返回 ``(清单, 错误原因)``。

    **清单必须来自真实注册表。** 这里给出的名字会被原样存进 ``Agent.tools``，
    运行时再按名去注册表取；若名字不存在，用户勾了等于没勾，全程没有任何提示。

    读不出来时**不许编一份看起来合理的清单**——返回空清单 + 原因，
    界面据此提示「读取失败」，而不是让用户勾到不存在的工具。
    """
    try:
        from ..tools.base import ToolRegistry
        from ..tools.registry import ToolManager

        if not ToolRegistry.get_all_tools():
            ToolManager().initialize()
        tools = ToolRegistry.get_all_tools()
    except Exception as exc:  # noqa: BLE001
        logger.warning("工具注册表读取失败: %s", exc)
        # 第 236 轮：这句话会原样进响应的 ``data.tools_error``、再被智能体表单
        # 显示给用户。ToolManager 初始化失败时正文里可能带文件路径或 SQL 片段，
        # 所以走**单点净化出口**（与 ``history_error`` 同一口径，见 R142），
        # 完整原因留在上面这行日志里。
        from ..core.exceptions import sanitize_public_message

        return [], sanitize_public_message(f"{type(exc).__name__}: {exc}", with_note=False)

    if not tools:
        logger.warning("工具注册表为空：界面将没有可挂载的工具")
        return [], "工具注册表为空"

    items = [
        {"name": name, "desc": (getattr(tool, "description", "") or "").strip(), "source": "builtin"}
        for name, tool in sorted(tools.items())
    ]

    # 自定义工具是库里的配置，不在全局注册表里。不列出来，用户建完工具
    # 却挂不到智能体上——能力存在、入口不存在，只能靠人肉猜。
    try:
        from ..models import CustomTool

        with DatabaseFactory.session_scope() as session:
            rows = session.query(CustomTool).filter(CustomTool.enabled == 1).all()
        items += [
            {"name": r.name, "desc": (r.description or "").strip(), "source": "custom"}
            for r in rows
        ]
    except Exception as exc:  # noqa: BLE001
        # 读不出来不影响内置工具可用，但**必须留痕**：
        # 否则用户只会看到「我的自定义工具不见了」。
        logger.warning("读取自定义工具失败（智能体页将看不到它们）: %s", exc)

    return items, None


@router.get("/meta", summary="智能体可选项元信息")
def agent_meta():
    """返回配置智能体所需的全部可选项：协作模式、策略、工具、知识库、模型。"""
    try:
        with DatabaseFactory.session_scope() as session:
            bases = session.query(KnowledgeBase).order_by(KnowledgeBase.id.asc()).all()
            kb_items = [{"id": b.id, "name": b.name, "doc_count": b.doc_count or 0} for b in bases]

        # 可挂载的技能：前端据此渲染勾选项
        try:
            from ..skills import get_skill_registry

            registry = get_skill_registry()
            skill_items = [
                {"name": n, "description": getattr(registry.get(n), "description", "")} for n in registry.list_skills()
            ]
        except Exception:  # noqa: BLE001
            skill_items = []

        from ..core.provider_settings import text_settings

        settings = text_settings()
        tool_items, tool_error = _tool_catalog()
        return {
            "status": "success",
            "data": {
                # 第 115 轮 W23：这里原来有一行 ``"strategies"``，由
                # ``AGENT_STRATEGIES`` 生成、喂给智能体表单的「策略」下拉框。
                # 删掉了：运行器（``app/agents/runner.py``）从不读这个值，
                # 而 ``tool_first`` / ``cot`` 两条全仓没有实现。
                # 策略归「智能体运行时」按**每次运行**选（``/api/runtime/strategies``）。
                "collaboration_modes": [{"value": k, "label": v} for k, v in COLLAB_MODES.items()],
                "tools": tool_items,
                "tools_error": tool_error,
                "knowledge_bases": kb_items,
                "skills": skill_items,
                "aggregate_modes": [{"value": k, "label": v} for k, v in AGGREGATE_MODES.items()],
                "default_model": settings.get("model") or "",
                "model_available": settings.get("available", False),
            },
        }
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"获取智能体元信息失败: {exc}")
        raise ExceptionFactory.database_error(f"获取智能体元信息失败: {exc}")


@router.get("", summary="智能体列表")
def list_agents(
    agent_type: Optional[str] = Query(None, description="single / multi"),
    enabled: Optional[bool] = Query(None),
):
    """列出智能体，附成员名称便于列表直接展示。"""
    try:
        with DatabaseFactory.session_scope() as session:
            query = session.query(Agent)
            if agent_type:
                query = query.filter(Agent.agent_type == agent_type)
            if enabled is not None:
                query = query.filter(Agent.enabled == (1 if enabled else 0))
            rows = query.order_by(Agent.is_default.desc(), Agent.updated_at.desc(), Agent.id.desc()).all()

            # 一次取出全部名称，避免逐个查库
            name_map = {a.id: a.name for a in session.query(Agent).all()}
            items = []
            for a in rows:
                data = a.to_dict(brief=True)
                full = a.to_dict()
                data["member_names"] = [name_map.get(mid, f"#{mid}") for mid in full["members"]]
                data["knowledge_base_ids"] = full["knowledge_base_ids"]
                data["tools"] = full["tools"]
                data["collaboration_mode"] = full["collaboration_mode"]
                items.append(data)

            counts = {
                "total": len(items),
                "single": sum(1 for i in items if i["agent_type"] == "single"),
                "multi": sum(1 for i in items if i["agent_type"] == "multi"),
                "enabled": sum(1 for i in items if i["enabled"]),
            }
        return {"status": "success", "data": {"items": items, "counts": counts}}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"查询智能体失败: {exc}")
        raise ExceptionFactory.database_error(f"查询智能体失败: {exc}")


def _check_dispatch_values(payload: AgentCreate) -> None:
    """写库前先确认这两个取值**运行器真的能区分**（第 114 轮 W2）。

    以前这里不校验，界面下拉给什么就存什么，而运行器只认 parallel/hierarchical，
    其余一律落进 sequential 那条 else —— 于是「选了 debate、跑的是顺序执行」，
    配置页、详情接口和返回体里的 ``collaboration_mode`` 一起把谎话说圆。
    声明面收缩到 ``COLLAB_MODES`` 之后，这道校验让「存的值」与「有分支的值」同源。
    """
    if payload.collaboration_mode not in COLLAB_MODES:
        raise ExceptionFactory.validation(
            f"未知的协作模式: {payload.collaboration_mode}（可选: {'、'.join(COLLAB_MODES)}）"
        )
    if payload.aggregate_mode not in AGGREGATE_MODES:
        raise ExceptionFactory.validation(
            f"未知的汇总方式: {payload.aggregate_mode}（可选: {'、'.join(AGGREGATE_MODES)}）"
        )


@router.post("", summary="创建智能体")
def create_agent(payload: AgentCreate):
    """创建智能体。多智能体需至少配置一个成员。"""
    if payload.agent_type == "multi" and not payload.members:
        raise ExceptionFactory.validation("多智能体至少需要配置一个成员")
    _check_dispatch_values(payload)

    try:
        with DatabaseFactory.session_scope() as session:
            exists = session.query(Agent).filter(Agent.name == payload.name.strip()).first()
            if exists:
                raise ExceptionFactory.validation(f"智能体名称已存在: {payload.name}")

            row = Agent(
                name=payload.name.strip(),
                description=(payload.description or "").strip() or None,
                icon=(payload.icon or "").strip() or None,
                agent_type=payload.agent_type,
                model=(payload.model or "").strip() or None,
                system_prompt=(payload.system_prompt or "").strip() or None,
                prompt_id=payload.prompt_id,
                prompt_version=payload.prompt_version,
                temperature=payload.temperature,
                max_steps=payload.max_steps,
                tools_json=json.dumps(payload.tools, ensure_ascii=False) if payload.tools else None,
                skills_json=json.dumps(payload.skills, ensure_ascii=False) if payload.skills else None,
                knowledge_base_ids_json=(
                    json.dumps(payload.knowledge_base_ids) if payload.knowledge_base_ids else None
                ),
                members_json=json.dumps(payload.members) if payload.members else None,
                collaboration_mode=payload.collaboration_mode,
                aggregate_mode=payload.aggregate_mode,
                max_rounds=payload.max_rounds,
                enabled=1 if payload.enabled else 0,
            )
            session.add(row)
            session.flush()
            return {"status": "success", "data": row.to_dict()}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"创建智能体失败: {exc}")
        raise ExceptionFactory.database_error(f"创建智能体失败: {exc}")


@router.get("/{agent_id}", summary="智能体详情")
def get_agent_detail(agent_id: int):
    """返回智能体配置，并附带成员与知识库的名称。"""
    try:
        with DatabaseFactory.session_scope() as session:
            row = session.query(Agent).filter(Agent.id == agent_id).first()
            if not row:
                raise ExceptionFactory.not_found(f"智能体不存在: {agent_id}")
            data = row.to_dict()
            data["member_details"] = [
                {"id": m.id, "name": m.name, "agent_type": m.agent_type, "enabled": bool(m.enabled)}
                for m in session.query(Agent).filter(Agent.id.in_(data["members"] or [0])).all()
            ]
            data["knowledge_bases"] = [
                {"id": b.id, "name": b.name}
                for b in session.query(KnowledgeBase)
                .filter(KnowledgeBase.id.in_(data["knowledge_base_ids"] or [0]))
                .all()
            ]
            if data["prompt_id"]:
                from ..models import Prompt

                p = session.query(Prompt).filter(Prompt.id == data["prompt_id"]).first()
                data["prompt_name"] = p.name if p else ""
                data["prompt_current_version"] = p.current_version if p else 0
            return {"status": "success", "data": data}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"查询智能体详情失败: {exc}")
        raise ExceptionFactory.database_error(f"查询智能体详情失败: {exc}")


@router.put("/{agent_id}", summary="更新智能体")
def update_agent(agent_id: int, payload: AgentCreate):
    """全量更新智能体配置。"""
    if payload.agent_type == "multi" and not payload.members:
        raise ExceptionFactory.validation("多智能体至少需要配置一个成员")
    _check_dispatch_values(payload)

    try:
        with DatabaseFactory.session_scope() as session:
            row = session.query(Agent).filter(Agent.id == agent_id).first()
            if not row:
                raise ExceptionFactory.not_found(f"智能体不存在: {agent_id}")
            dup = session.query(Agent).filter(Agent.name == payload.name.strip(), Agent.id != agent_id).first()
            if dup:
                raise ExceptionFactory.validation(f"智能体名称已存在: {payload.name}")

            row.name = payload.name.strip()
            row.description = (payload.description or "").strip() or None
            row.icon = (payload.icon or "").strip() or None
            row.agent_type = payload.agent_type
            row.model = (payload.model or "").strip() or None
            row.system_prompt = (payload.system_prompt or "").strip() or None
            row.prompt_id = payload.prompt_id
            row.prompt_version = payload.prompt_version
            row.temperature = payload.temperature
            row.max_steps = payload.max_steps
            row.tools_json = json.dumps(payload.tools, ensure_ascii=False) if payload.tools else None
            row.skills_json = json.dumps(payload.skills, ensure_ascii=False) if payload.skills else None
            row.knowledge_base_ids_json = json.dumps(payload.knowledge_base_ids) if payload.knowledge_base_ids else None
            row.members_json = json.dumps(payload.members) if payload.members else None
            row.collaboration_mode = payload.collaboration_mode
            row.aggregate_mode = payload.aggregate_mode
            row.max_rounds = payload.max_rounds
            row.enabled = 1 if payload.enabled else 0
            session.flush()
            return {"status": "success", "data": row.to_dict()}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"更新智能体失败: {exc}")
        raise ExceptionFactory.database_error(f"更新智能体失败: {exc}")


@router.delete("/{agent_id}", summary="删除智能体")
def delete_agent(agent_id: int):
    """删除智能体；被其他多智能体引用时拒绝删除。"""
    try:
        with DatabaseFactory.session_scope() as session:
            row = session.query(Agent).filter(Agent.id == agent_id).first()
            if not row:
                raise ExceptionFactory.not_found(f"智能体不存在: {agent_id}")

            # 检查是否被别的多智能体当作成员
            referenced_by = []
            for other in session.query(Agent).filter(Agent.id != agent_id, Agent.agent_type == "multi").all():
                if agent_id in (other.to_dict().get("members") or []):
                    referenced_by.append(other.name)
            if referenced_by:
                raise ExceptionFactory.validation("该智能体正被以下多智能体引用，请先移除：" + "、".join(referenced_by))
            session.delete(row)
        return {"status": "success", "data": {"id": agent_id}}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"删除智能体失败: {exc}")
        raise ExceptionFactory.database_error(f"删除智能体失败: {exc}")


@router.post("/{agent_id}/toggle", summary="启用/停用智能体")
def toggle_agent(agent_id: int):
    """切换启用状态。停用后不会出现在可选择列表中。"""
    try:
        with DatabaseFactory.session_scope() as session:
            row = session.query(Agent).filter(Agent.id == agent_id).first()
            if not row:
                raise ExceptionFactory.not_found(f"智能体不存在: {agent_id}")
            row.enabled = 0 if row.enabled else 1
            session.flush()
            return {"status": "success", "data": {"id": agent_id, "enabled": bool(row.enabled)}}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"切换智能体状态失败: {exc}")
        raise ExceptionFactory.database_error(f"切换智能体状态失败: {exc}")


@router.post("/{agent_id}/run", summary="试跑智能体")
async def run_agent(agent_id: int, payload: AgentRunRequest):
    """用给定问题真实执行一次智能体，返回答案、来源与执行步骤。

    这是把智能体从「能看」变成「能用」的关键：配置改完立刻能验证效果。
    """
    try:
        with DatabaseFactory.session_scope() as session:
            row = session.query(Agent).filter(Agent.id == agent_id).first()
            if not row:
                raise ExceptionFactory.not_found(f"智能体不存在: {agent_id}")
            if not row.enabled:
                raise ExceptionFactory.validation("该智能体已停用，请先启用")
            # 会话内读取完所需字段，执行期间不再持有会话
            agent_snapshot = row
            from ..agents.runner import AgentRunner

            result = await AgentRunner.run(agent_snapshot, payload.query.strip(), history=payload.history)
        return {"status": "success", "data": result}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"执行智能体失败: {exc}")
        raise ExceptionFactory.business(f"执行智能体失败: {exc}")
