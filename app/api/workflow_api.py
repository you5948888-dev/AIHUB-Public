"""工作流引擎 API。

覆盖需求文档：
- /api/workflows：工作流编排系统（列表 / 创建 / 详情 / 执行 / 删除）——2.1.3 工作流引擎、5.1 接口
- 底层基于 LangGraph，支持 DAG 编排、条件分支（edge.condition）、并行执行。
"""

import inspect
import json
import re
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from ..core import BaseException, ExceptionFactory, get_logger
from ..core.database import DatabaseFactory
from ..models import Workflow, WorkflowVersion
from ..models.base import fmt_datetime, parse_json
from ..workflows import LangGraphEngine, get_langgraph_engine

logger = get_logger(__name__)

router = APIRouter(prefix="/api/workflows", tags=["工作流"])


# 画布可用的节点类型
# fields 描述该节点的配置项，前端据此自动渲染属性面板——新增节点类型无需改前端
NODE_TYPES: List[dict] = [
    {
        "type": "start",
        "name": "开始",
        "desc": "工作流入口，定义输入变量",
        "color": "#0f9d76",
        "fields": [{"key": "inputs", "label": "输入变量（逗号分隔）", "type": "text", "placeholder": "query, context"}],
    },
    {
        "type": "agent",
        "name": "大模型",
        "desc": "调用语言模型；提示词里的 {{变量}} 自动取上游节点产出或工作流入参",
        "color": "#3b6ef5",
        "fields": [
            {
                "key": "prompt_id",
                "label": "引用提示词",
                "type": "prompt",
                "placeholder": "从提示词库选择，改提示词后此处自动生效",
            },
            {
                "key": "prompt_version",
                "label": "版本（留空用当前版本）",
                "type": "text",
                "placeholder": "例如 2",
            },
            {
                "key": "prompt",
                "label": "提示词（未引用提示词库时使用）",
                "type": "textarea",
                "placeholder": "请根据 {{query}} 回答",
            },
            {"key": "model", "label": "模型", "type": "model", "placeholder": "留空则用全局默认模型"},
            {"key": "temperature", "label": "温度", "type": "number", "placeholder": "0.7"},
        ],
    },
    {
        "type": "knowledge",
        "name": "知识库检索",
        "desc": "检索知识库并召回片段；产出可被后续节点的 {{知识库节点ID}} 引用",
        "color": "#12b8a6",
        "fields": [
            {
                "key": "query",
                "label": "查询语句",
                "type": "text",
                "placeholder": "{{query}}",
                "hint": "{{变量}} 取自上游节点的产出（写节点 ID）或工作流入参",
            },
            {"key": "top_k", "label": "召回条数", "type": "number", "placeholder": "5"},
        ],
    },
    {
        "type": "tool",
        "name": "工具调用",
        "desc": "调用已注册的工具",
        "color": "#7c5cf0",
        "fields": [
            {"key": "tool", "label": "工具名称", "type": "text", "placeholder": "calculator"},
            {"key": "args", "label": "参数（JSON）", "type": "textarea", "placeholder": '{"expression": "1+1"}'},
        ],
    },
    {
        "type": "condition",
        "name": "条件分支",
        "desc": "分成两路：第 1 条出线走「成立」，第 2 条走「不成立」",
        "color": "#ff9f1c",
        "fields": [
            {
                "key": "expression",
                "label": "判断条件",
                "type": "select",
                # 选项直接取自引擎自己认的那份清单，避免「界面能选、引擎不认」
                "options": [
                    {"value": c["key"], "label": c["name"]}
                    for c in LangGraphEngine.known_conditions()
                ],
                "hint": "引擎只认这两个条件；写别的会被当成「永远成立」",
            }
        ],
    },
    {
        "type": "review",
        "name": "人工审核",
        "desc": "判定这一步是否需要人工介入，结论供「需要人工审核」条件使用",
        "color": "#e0a800",
        "fields": [
            {
                "key": "auto_pass",
                "label": "审核方式",
                "type": "select",
                "options": [
                    {"value": "false", "label": "需要人工审核"},
                    {"value": "true", "label": "自动通过（不进入人工审核）"},
                ],
            }
        ],
    },
    # 这里**故意没有**「代码执行」节点。
    #
    # 它原先在调色板上，desc 写着「运行 Python 片段」，而引擎收到它就只写一句
    # `status: completed` 返回——一个做不到的承诺比没有它更糟：用户以为自己算过了。
    # 两条路，接执行器或明说不做。选后者：在工作流里跑用户提交的任意代码需要
    # 沙箱、资源限额与超时，收益不抵风险。
    # 引擎里仍留着 `code` 的处理函数（兼容旧定义），它会明确拒绝并指出替代做法。
    {
        "type": "end",
        "name": "结束",
        "desc": "工作流出口，汇总输出",
        "color": "#8a9099",
        "fields": [{"key": "outputs", "label": "输出变量（逗号分隔）", "type": "text", "placeholder": "answer"}],
    },
]


class NodeSpec(BaseModel):
    """工作流节点定义。"""

    id: str = Field(..., description="节点ID")
    type: str = Field(..., description="节点类型: start/agent/tool/condition/end/parallel")
    name: Optional[str] = None
    config: Dict[str, Any] = Field(default_factory=dict)
    # 画布坐标。曾经缺这两个字段，导致前端精心排布的布局每次保存都被丢弃，
    # 重新打开回到自动排布——画布看着是可视化编辑器，实际布局不落库。
    x: Optional[float] = Field(None, description="画布横坐标")
    y: Optional[float] = Field(None, description="画布纵坐标")


class EdgeSpec(BaseModel):
    """工作流边定义。"""

    from_: str = Field(..., alias="from", description="源节点")
    to: str = Field(..., description="目标节点")
    condition: Optional[str] = Field(None, description="条件类型: has_error/needs_review 等")


class WorkflowDefinition(BaseModel):
    """工作流定义（DAG）。"""

    id: str = Field(..., description="工作流ID")
    name: str = Field(..., description="工作流名称")
    description: Optional[str] = ""
    entry: Optional[str] = Field(None, description="入口节点")
    nodes: List[NodeSpec] = Field(default_factory=list)
    edges: List[EdgeSpec] = Field(default_factory=list)


class ExecuteRequest(BaseModel):
    """执行工作流请求。"""

    inputs: Dict[str, Any] = Field(default_factory=dict, description="工作流入参")
    messages: Optional[List[dict]] = Field(default=None, description="初始消息，可选")
    results: Optional[Dict[str, Any]] = Field(default=None, description="初始结果，可选")


# 引擎是否已注册过内置节点与示例工作流（进程级一次性初始化）
_engine_initialized = False


# 节点提示词里的变量：{{name}}。只认标识符形态，免得把 {{ 1+1 }} 之类也当变量。
_VAR_RE = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")


def _lookup_var(name: str, state: dict):
    """把一个变量名解析成字符串；解析不到返回 ``None``。

    来源按优先级：**上游节点的产出（按节点 ID）** → **工作流入参**。
    取到的值若是字典，优先取里面的 ``text`` / ``answer`` / ``content`` /
    ``output``——节点产出是结构化的，而提示词要的是一段文字。
    """
    results = state.get("results") or {}
    value = results.get(name) if name in results else (state.get("inputs") or {}).get(name)
    if value is None:
        return None
    if isinstance(value, dict):
        for key in ("text", "answer", "content", "output"):
            if isinstance(value.get(key), str):
                return value[key]
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (list, tuple)):
        return "\n".join(str(x) for x in value)
    return str(value)


def _render_vars(template: str, state: dict):
    """渲染 ``{{变量}}``，返回 ``(文本, 未解析到的变量名列表)``。

    **解析不到的变量原样留着，并且报出来。** 换成空串的话，模型会收到一份
    缺了关键信息的提示词，而用户看到的是一次「成功」——这是「错误事实」里
    最难查的一种。所以调用方要把 ``missing`` 一并写进节点产出，界面能显示。
    """
    missing = []

    def _sub(match):
        value = _lookup_var(match.group(1), state)
        if value is None:
            missing.append(match.group(1))
            return match.group(0)
        return value

    return _VAR_RE.sub(_sub, template or ""), sorted(set(missing))


def _resolve_prompt(config: dict, state: dict):
    """取出这个「大模型」节点真正要用的提示词。

    优先引用提示词库（``prompt_id``，可指定 ``prompt_version``），否则用节点自带的
    ``prompt``。引用失败要报出来——静默退回空提示词的话，模型会收到一句空话，
    而用户以为自己引用上了。
    """
    text = config.get("prompt") or ""
    pid = str(config.get("prompt_id") or "").strip()
    if pid:
        from ..models import Prompt, PromptVersion

        with DatabaseFactory.session_scope() as session:
            prompt = session.query(Prompt).filter(Prompt.id == int(pid)).first() if pid.isdigit() else None
            if not prompt:
                raise ExceptionFactory.validation(f"引用的提示词不存在（id={pid}），请重新选择。")
            want = str(config.get("prompt_version") or "").strip()
            version = int(want) if want.isdigit() else prompt.current_version
            row = (
                session.query(PromptVersion)
                .filter(PromptVersion.prompt_id == prompt.id, PromptVersion.version == version)
                .first()
            )
            if not row:
                raise ExceptionFactory.validation(
                    f"提示词「{prompt.name}」没有 v{version} 这个版本（当前 v{prompt.current_version}）。"
                )
            text = row.content
    return _render_vars(text, state)


def _builtin_node_factories() -> Dict[str, object]:
    """内置节点函数，签名统一为 ``(state, node_id, config)``。

    注册时由 ``_bind_node`` 把「节点 ID + 该节点的配置」绑进去。引擎里节点是按
    **ID** 注册的，而 LangGraph 调用节点只传 state——不绑配置，节点就只能靠
    类型名猜自己的参数，同类型的两个节点也没法有不同行为
    （比如一个「人工审核」要求人工、另一个自动通过）。

    节点返回值里的 ``current_step`` 一律写**自己的节点 ID**。以前这里写的是
    类型名（``"review"``），节点 ID 一旦不叫 ``review`` 就对不上了，
    结果里看到的「停在哪个节点」是错的。

    **这些函数必须真的做事。** 此前它们全都只写一句 ``status: completed``
    就返回：卡片上写着「调用语言模型处理输入」，而它不调用。用户按它搭出来的
    工作流全是假的，而且没有任何一层报错——「错误事实」里最贵的一种。
    """

    def start(state, node_id, config):
        """入口：把声明的入参复制进结果，供后续节点的 ``{{变量}}`` 取用。"""
        declared = [v.strip() for v in str(config.get("inputs") or "").split(",") if v.strip()]
        results = dict(state.get("results") or {})
        supplied = state.get("inputs") or {}
        carried = {}
        for name in declared:
            if name in supplied:
                carried[name] = supplied[name]
                results[name] = supplied[name]
        out: Dict[str, Any] = {"status": "completed", "declared": declared, "received": sorted(carried)}
        if declared:
            absent = [n for n in declared if n not in supplied]
            if absent:
                # 声明了但调用方没传：不算失败，但要说出来，否则后续 {{name}} 会悬空
                out["missing_inputs"] = absent
        return {"current_step": node_id, "results": {**results, node_id: out}}

    async def run_agent(state, node_id, config):
        """真的调用语言模型。"""
        text, missing = _resolve_prompt(config, state)
        if not text.strip():
            raise ExceptionFactory.validation(
                f"节点「{node_id}」没有提示词：在属性面板里填「提示词」，或引用提示词库里的一个提示词。"
            )

        # 走全站唯一的文本模型调用实现（``chat_api.call_text_once``）。
        #
        # 曾经这里用的是 ``ai_models.clients.TextClient``：那条路从
        # ``model_manager`` 取 URL，而 ``model_manager`` 读 config.yaml 时
        # **不替换环境变量**，拿到的是字面量 ``${COMPANY_TEXT_URL}``；
        # ``is_available()`` 又只看「配置里写了 enabled: true」，照样返回 True，
        # 所以没有任何一层拦得住——节点必然调不通，报错还是一句 httpx 的
        # 「Request URL is missing ...」。而同一时刻对话功能是好的，
        # 因为它走 ``text_settings``。
        kwargs: Dict[str, Any] = {}
        temp = str(config.get("temperature") or "").strip()
        if temp:
            try:
                kwargs["temperature"] = float(temp)
            except ValueError:
                raise ExceptionFactory.validation(f"节点「{node_id}」的温度「{temp}」不是数字。")

        from .chat_api import call_text_once

        try:
            answer = await call_text_once(
                [{"role": "user", "content": text}],
                model=str(config.get("model") or "").strip() or None,
                **kwargs,
            )
        except HTTPException as exc:
            # HTTPException 的 detail 已经是人话（含「哪个提供商缺 URL/KEY」）
            raise ExceptionFactory.validation(f"节点「{node_id}」调用模型失败：{exc.detail}")

        out: Dict[str, Any] = {
            "status": "completed",
            "text": answer["content"],
            "prompt": text,
            "model": answer.get("model") or "",
        }
        if missing:
            out["unresolved"] = missing
        return {"current_step": node_id, "results": {**state.get("results", {}), node_id: out}}

    async def run_knowledge(state, node_id, config):
        """真的检索知识库。"""
        query, missing = _render_vars(str(config.get("query") or "").strip() or "{{query}}", state)
        query = query.strip()
        if not query:
            raise ExceptionFactory.validation(
                f"节点「{node_id}」没有查询语句：在属性面板里填「查询语句」，一般写 {{{{query}}}}。"
            )
        try:
            top_k = int(str(config.get("top_k") or "5").strip() or 5)
        except ValueError:
            raise ExceptionFactory.validation(f"节点「{node_id}」的召回条数不是整数。")

        # 延迟导入：rag 那条链会加载向量模型，放模块顶层会拖慢/拖挂整个接口
        from .rag_chat_api import retrieve_with_strategy

        hits, mode, _applied, note = await retrieve_with_strategy(query, top_k)
        texts = [str(h.get("text") or h.get("content") or "") for h in hits]
        out: Dict[str, Any] = {
            "status": "completed",
            "mode": mode,
            "count": len(hits),
            "text": "\n\n".join(t for t in texts if t),
            "hits": hits,
        }
        if not hits:
            # 「没召回」和「检索坏了」必须分得开：前者是数据问题，后者要报错
            out["note"] = note or "未召回任何片段（知识库里可能没有相关内容，或文档尚未入库完成）"
        if missing:
            out["unresolved"] = missing
        return {"current_step": node_id, "results": {**state.get("results", {}), node_id: out}}

    def run_tool(state, node_id, config):
        """真的调用工具。"""
        name = str(config.get("tool") or "").strip()
        if not name:
            raise ExceptionFactory.validation(
                f"节点「{node_id}」没有指定工具：在属性面板里填工具名（可到「工具」页查看有哪些）。"
            )
        raw_args = str(config.get("args") or "").strip() or "{}"
        rendered, missing = _render_vars(raw_args, state)
        try:
            parsed = json.loads(rendered)
        except Exception:
            raise ExceptionFactory.validation(f"节点「{node_id}」的参数不是合法 JSON：{rendered[:120]}")
        if not isinstance(parsed, dict):
            raise ExceptionFactory.validation(
                f'节点「{node_id}」的参数必须是 JSON 对象，例如 {{"expression": "1+1"}}。'
            )

        # 工具可能还没被任何页面初始化过（用户直接跑工作流时就是这样）。
        # 节点自己保证「我要调的工具已注册」，而不是指望别的入口先点过。
        from ..tools.registry import get_tool_manager

        get_tool_manager()
        from ..tools.base import get_tool_registry

        result = get_tool_registry().execute_tool(name, **parsed)
        out: Dict[str, Any] = {"status": "completed", "tool": name, "text": str(result)}
        if missing:
            out["unresolved"] = missing
        return {"current_step": node_id, "results": {**state.get("results", {}), node_id: out}}

    def review(state, node_id, config):
        """人工审核节点。

        ``auto_pass`` 决定这一步到底要不要人工介入，结论写进
        ``state.needs_review``——它是 ``needs_review`` 条件边的**唯一**判据。
        不写进状态，条件边就没有判据，只能永远走同一条路。
        """
        raw = config.get("auto_pass", "false")
        auto = str(raw).strip().lower() in ("1", "true", "yes", "on")
        return {
            "current_step": node_id,
            "needs_review": not auto,
            "results": {
                **state.get("results", {}),
                node_id: {"status": "passed" if auto else "required", "auto_pass": auto},
            },
        }

    def end(state, node_id, config):
        """出口：按声明的输出变量汇总，界面直接就能看到结果。

        变量解析走 ``_lookup_var``——与 ``{{变量}}`` 同一套规则、同一份实现。
        各写一套的话，``{{agent}}`` 能取到值而 ``outputs: agent`` 取不到，
        这种不一致最难向用户解释。
        """
        names = [v.strip() for v in str(config.get("outputs") or "").split(",") if v.strip()]
        results = dict(state.get("results") or {})
        picked: Dict[str, Any] = {}
        absent = []
        for name in names:
            value = _lookup_var(name, {**state, "results": results})
            if value is None:
                absent.append(name)
            else:
                picked[name] = value
        out: Dict[str, Any] = {"status": "completed", "outputs": picked}
        if absent:
            out["missing_outputs"] = absent
        return {"current_step": node_id, "results": {**results, node_id: out, "done": True}}

    def condition(state, node_id, config):
        """条件分支节点自身只是路过：真正的分叉在它的出边上（见 create_workflow）。"""
        return {"current_step": node_id}

    def parallel(state, node_id, config):
        return {"current_step": node_id}

    def run_code(state, node_id, config):
        """**明确拒绝执行**任意 Python 代码。

        这个节点的卡片原先写着「运行 Python 片段」，而它什么都不做。
        两条路：接一个执行器，或者明说不做。这里选后者——在工作流里执行用户
        提交的任意代码，需要沙箱、资源限额与超时，收益不抵风险。
        关键是**不能继续假装**：假装执行会让人以为算过了。
        """
        raise ExceptionFactory.validation(
            f"节点「{node_id}」是「代码执行」，当前版本不执行任意 Python 代码"
            "（工作流内执行用户代码需要沙箱与资源限额，尚未提供）。"
            "需要计算或数据处理，请改用「工具调用」节点（例如 calculator）；"
            "需要生成或改写文本，请用「大模型」节点写提示词。"
        )

    return {
        "start": start,
        "agent": run_agent,
        "knowledge": run_knowledge,
        "tool": run_tool,
        "review": review,
        "end": end,
        "condition": condition,
        "parallel": parallel,
        "code": run_code,
    }


def _bind_node(factory, node_id: str, config: dict):
    """把「节点 ID + 节点配置」绑进节点函数（见 ``_builtin_node_factories``）。"""
    bound = dict(config or {})

    async def runner(state):
        result = factory(state, node_id, bound)
        if inspect.isawaitable(result):
            result = await result
        return result

    runner.__name__ = f"wf_node_{node_id}"
    return runner


def _ensure_engine() -> LangGraphEngine:
    """初始化引擎：注册内置节点并创建一个示例工作流。

    示例工作流只注册到引擎（不写库），用户可在画布中打开它作为起点，
    另存为新 ID 即成为自己的定义。
    """
    global _engine_initialized
    engine = get_langgraph_engine()

    if not _engine_initialized:
        # 先置位再注册：_register_to_engine 会回头调 _ensure_engine，不置位就递归了
        _engine_initialized = True

        # 示例工作流：start → agent → review(人工审核) → 条件分支 → 结束
        #
        # 形状要点（旧示例两条都踩了）：
        #   1. 条件边不能和普通边挂在同一个节点上。LangGraph 会把两条出边当成
        #      并行分支同时跑，两边都写 current_step，直接抛
        #      「Can receive only one value per step」。所以分叉统一交给
        #      「条件分支」节点：它自己出两条线，按顺序是「成立」「不成立」。
        #   2. 条件边的判据必须真的能变。旧示例把 needs_review 挂在审核节点的
        #      **上游**，而 needs_review 看的是审核节点的判定，于是它恒为假——
        #      示例里的审核分支从来没走到过。
        demo = {
            "id": "demo_qa",
            "name": "示例问答工作流",
            "description": "start → 回答生成 → 人工审核 → 条件分支（需要人工？）→ 结束",
            "entry": "start",
            "nodes": [
                {"id": "start", "type": "start", "name": "开始", "config": {"inputs": "query"}},
                {
                    "id": "agent",
                    "type": "agent",
                    "name": "回答生成",
                    "config": {"prompt": "请回答：{{query}}", "temperature": "0.5"},
                },
                {"id": "review", "type": "review", "name": "人工审核", "config": {"auto_pass": "false"}},
                {
                    "id": "route",
                    "type": "condition",
                    "name": "需要人工？",
                    "config": {"expression": "needs_review"},
                },
                {"id": "end_human", "type": "end", "name": "结束（待人工复核）", "config": {}},
                {"id": "end", "type": "end", "name": "结束", "config": {"outputs": "answer"}},
            ],
            "edges": [
                {"from": "start", "to": "agent"},
                {"from": "agent", "to": "review"},
                {"from": "review", "to": "route"},
                # 条件分支节点的出线按顺序：第 1 条走「成立」，第 2 条走「不成立」
                {"from": "route", "to": "end_human"},
                {"from": "route", "to": "end"},
            ],
        }
        _register_to_engine(WorkflowDefinition(**demo))

    return engine


def _to_engine_definition(defn: WorkflowDefinition) -> dict:
    """把 API 定义转成 LangGraph 引擎需要的结构。

    ``description`` 必须一起带上：引擎留下的这份定义同时也是
    「画布加载内置工作流」的数据源，少一个字段，界面上就少一块内容
    ——而且丢得很安静，看起来就像「这个工作流本来就没有描述」。
    """
    return {
        "name": defn.name,
        "description": defn.description or "",
        "entry": defn.entry or (defn.nodes[0].id if defn.nodes else None),
        "nodes": [n.model_dump() for n in defn.nodes],
        "edges": [e.model_dump(by_alias=True) for e in defn.edges],
    }


def _register_to_engine(defn: WorkflowDefinition) -> None:
    """把定义注册进引擎，使其可被执行。

    注册时**必须带上该节点的配置**（``_bind_node``）：引擎按节点 ID 注册函数，
    而节点函数要靠配置决定自己的行为，不带配置等于所有同类节点行为一样。
    """
    engine = _ensure_engine()
    factories = _builtin_node_factories()
    for node in defn.nodes:
        factory = factories.get(node.type)
        if factory is not None:
            engine.register_node(node.id, _bind_node(factory, node.id, node.config or {}))
    engine.create_workflow(defn.id, _to_engine_definition(defn))


def _definition_from_row(row: Workflow) -> WorkflowDefinition:
    """把数据库中的一行还原为 API 定义对象。"""
    data = row.to_dict()
    return WorkflowDefinition(
        id=data["id"],
        name=data["name"],
        description=data.get("description", ""),
        entry=data.get("entry"),
        nodes=data.get("nodes", []),
        edges=data.get("edges", []),
    )


def _same_definition(stored_raw: Optional[str], payload: dict) -> bool:
    """判断库里已存的定义与本次提交的是否等价。

    按解析后的结构比，不比 JSON 字符串：键顺序或空白不同不代表定义变了，
    拿字符串比会把一次纯格式差异记成一个新版本，历史里就多出无意义的快照。
    """
    if not stored_raw:
        return False
    try:
        return json.loads(stored_raw) == payload
    except (TypeError, ValueError):
        return False


def _snapshot_current(session, row: Workflow) -> None:
    """给工作流当前这一版留一份快照。

    存的是**内容副本**而不是指针：工作流后面再改，这一行仍代表它当时的样子。
    """
    session.add(
        WorkflowVersion(
            workflow_id=row.id,
            version=row.version or 1,
            definition_json=row.definition_json,
            name=row.name,
            description=row.description or "",
        )
    )


def _upsert_workflow(defn: WorkflowDefinition, force_new_version: bool = False) -> dict:
    """写入或更新工作流定义（同一 ID 覆盖），并同步注册到引擎。

    先做一次**定义合法性校验**，把不合法的定义挡在入口。
    此前没有这一步：零节点的定义会一路走到 LangGraph 的 ``compile()``，
    抛出一句英文内部报错「Graph must have an entrypoint: add at least one
    edge from START to another node」——用户既看不懂，也不知道该做什么。

    ``force_new_version`` 供回滚使用：回滚是用户显式要求的状态变更，
    即使内容碰巧与当前一致，也应当作为新版本留痕，而不是静默返回旧版本号。
    """
    if not defn.nodes:
        raise ExceptionFactory.validation(
            "工作流至少要有一个节点。从左侧「节点」面板拖入（或点击）一个节点后再保存。"
        )
    ids = [n.id for n in defn.nodes]
    dup = {i for i in ids if ids.count(i) > 1}
    if dup:
        raise ExceptionFactory.validation(f"节点 ID 重复：{'、'.join(sorted(dup))}")
    known = set(ids)
    for e in defn.edges:
        if e.from_ not in known or e.to not in known:
            raise ExceptionFactory.validation(
                f"连线指向不存在的节点：{e.from_} → {e.to}"
            )
        if e.from_ == e.to:
            raise ExceptionFactory.validation(f"节点不能连到自己：{e.from_}")

    # 条件分支节点的出线是「分支」而不是普通连线，所以条数与条件名都要校验。
    # 这两条此前都没有：用户随手多连一条线，要等到点「执行」才拿到一句
    # LangGraph 的英文内部报错，既看不懂也不知道该删哪条。
    routers = {n.id for n in defn.nodes if n.type == "condition"}
    known_conds = {c["key"] for c in LangGraphEngine.known_conditions()}
    for n in defn.nodes:
        if n.id not in routers:
            continue
        outs = [e for e in defn.edges if e.from_ == n.id]
        if len(outs) > 2:
            raise ExceptionFactory.validation(
                f"条件分支节点「{n.id}」最多两条出线（第 1 条走「成立」、第 2 条走「不成立」），"
                f"当前有 {len(outs)} 条。请删掉多余的连线。"
            )
        expr = str((n.config or {}).get("expression") or "").strip()
        if expr and expr not in known_conds:
            raise ExceptionFactory.validation(
                f"条件分支节点「{n.id}」的判断条件「{expr}」引擎不认识，会一律按「成立」处理，"
                f"等于没有分支。可用条件：{'、'.join(sorted(known_conds))}。"
            )

    # 同一个节点既挂条件连线又挂普通连线 → 执行时两条分支并行跑，
    # 在同一步写入状态，LangGraph 抛「Can receive only one value per step」。
    # 这是「一执行就失败」的形状，必须在保存时就挡下来。
    for nid in {e.from_ for e in defn.edges if e.condition}:
        if nid in routers:
            continue
        if any(e.from_ == nid and not e.condition for e in defn.edges):
            raise ExceptionFactory.validation(
                f"节点「{nid}」同时有「条件连线」和「普通连线」，执行时两条分支会并行执行并相互覆盖。"
                "请改用「条件分支」节点（从它连两条线出去），或删掉其中一条连线。"
            )

    _register_to_engine(defn)
    payload = {
        "name": defn.name,
        "description": defn.description or "",
        "entry": defn.entry,
        "nodes": [n.model_dump() for n in defn.nodes],
        "edges": [e.model_dump(by_alias=True) for e in defn.edges],
    }
    with DatabaseFactory.session_scope() as session:
        row = session.query(Workflow).filter(Workflow.id == defn.id).first()
        if row:
            # 定义没变就不算新版本：画布重复点保存、只提交了未生效的字段，
            # 都不该让历史里堆满内容相同的快照。
            if force_new_version or not _same_definition(row.definition_json, payload):
                row.name = defn.name
                row.description = defn.description or ""
                row.definition_json = json.dumps(payload, ensure_ascii=False)
                row.version = (row.version or 1) + 1  # 每次保存递增，便于追溯改动
                session.flush()  # 先拿到自增后的版本号，快照才与它对齐
                _snapshot_current(session, row)
        else:
            row = Workflow(
                id=defn.id,
                name=defn.name,
                description=defn.description or "",
                definition_json=json.dumps(payload, ensure_ascii=False),
                status="draft",
            )
            session.add(row)
            session.flush()
            _snapshot_current(session, row)
        session.flush()
        return row.to_dict()


@router.get("", summary="获取工作流列表")
def list_workflows():
    """列出全部工作流。

    以数据库为准（画布保存的定义），同时并入引擎内置的示例工作流，
    保证「打开即有可跑的例子」。
    """
    try:
        with DatabaseFactory.session_scope() as session:
            rows = session.query(Workflow).order_by(Workflow.updated_at.desc(), Workflow.id.asc()).all()
            stored = [r.to_dict(with_definition=False) for r in rows]

        known = {w["id"] for w in stored}
        engine = _ensure_engine()
        for wf in engine.list_workflows():
            if wf.get("id") not in known:
                wf.setdefault("status", "builtin")
                wf.setdefault("version", 1)
                wf.setdefault("run_count", 0)
                # 列表保持轻量：节点与边只在详情里给（详情才需要画布）
                for heavy in ("nodes", "edges"):
                    wf.pop(heavy, None)
                stored.append(wf)
        return {"status": "success", "data": stored}
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"获取工作流列表失败: {e}")
        raise ExceptionFactory.database_error(f"获取工作流列表失败: {e}")


@router.post("", summary="创建工作流")
def create_workflow(defn: WorkflowDefinition):
    """创建或覆盖一个工作流（DAG）。

    同一 ID 再次提交视为更新并递增版本——画布保存走的就是这个接口。
    """
    try:
        return {"status": "success", "data": _upsert_workflow(defn)}
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"创建工作流失败: {e}")
        raise ExceptionFactory.database_error(f"创建工作流失败: {e}")


@router.put("/{workflow_id}", summary="更新工作流")
def update_workflow(workflow_id: str, defn: WorkflowDefinition):
    """更新工作流定义（路径 ID 为准，避免请求体 ID 不一致）。"""
    try:
        defn.id = workflow_id
        return {"status": "success", "data": _upsert_workflow(defn)}
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"更新工作流失败: {e}")
        raise ExceptionFactory.database_error(f"更新工作流失败: {e}")


@router.get("/node-types", summary="节点类型清单")
def list_node_types():
    """返回画布可用的节点类型，供左侧节点面板渲染。

    前端据此生成节点面板，新增节点类型无需改前端。
    """
    return {"status": "success", "data": NODE_TYPES}


@router.get("/edge-conditions", summary="连线的条件分支清单")
def list_edge_conditions():
    """列出引擎**真正认得**的连线条件。

    为什么要有这个接口，而不是在前端写死一个下拉：
    连线上的 ``condition`` 由引擎的 ``_create_condition`` 解释，**只认
    ``has_error`` / ``needs_review``，其余一律返回 True**。
    如果前端自己列一堆看起来合理的条件，用户选了却不会生效——
    那就是「写了不生效」，而且没有任何一层会报错。
    所以选项必须来自引擎自己的清单：**能选的，都是能生效的。**
    """
    return {"status": "success", "data": get_langgraph_engine().known_conditions()}


# ========== 工作流模板 ==========
#
# 空白画布对第一次用的人不友好——不知道该放哪些节点、怎么连。
# 这里提供几个开箱可用的骨架，套用后按需改，比从零搭快得多。


WORKFLOW_TEMPLATES: List[dict] = [
    {
        "key": "doc_qa",
        "name": "文档问答",
        "desc": "检索知识库后让模型基于召回内容作答，最常用的 RAG 骨架",
        "tags": ["RAG", "问答", "入门"],
        "definition": {
            "name": "文档问答",
            "description": "start → knowledge → agent → end",
            "entry": "start",
            "nodes": [
                {"id": "start", "type": "start", "name": "开始", "config": {"inputs": "query"}},
                {
                    "id": "knowledge",
                    "type": "knowledge",
                    "name": "检索知识库",
                    "config": {"query": "{{query}}", "top_k": "5"},
                },
                {
                    "id": "agent",
                    "type": "agent",
                    "name": "生成回答",
                    "config": {
                        "prompt": "请依据以下资料回答问题：\n{{knowledge}}\n\n问题：{{query}}",
                        "temperature": "0.3",
                    },
                },
                {"id": "end", "type": "end", "name": "结束"},
            ],
            "edges": [
                {"from": "start", "to": "knowledge"},
                {"from": "knowledge", "to": "agent"},
                {"from": "agent", "to": "end"},
            ],
        },
    },
    {
        "key": "doc_qa_review",
        "name": "文档问答（带人工审核）",
        "desc": "回答生成后按条件转人工复核，适合对外输出的场景",
        "tags": ["RAG", "审核", "条件分支"],
        "definition": {
            "name": "文档问答（带人工审核）",
            "description": "start → 检索 → 生成回答 → 人工审核 → 条件分支（需要人工？）→ 两条出口",
            "entry": "start",
            "nodes": [
                {"id": "start", "type": "start", "name": "开始", "config": {"inputs": "query"}},
                {
                    "id": "knowledge",
                    "type": "knowledge",
                    "name": "检索知识库",
                    "config": {"query": "{{query}}", "top_k": "5"},
                },
                {
                    "id": "agent",
                    "type": "agent",
                    "name": "生成回答",
                    "config": {"prompt": "依据资料作答：{{knowledge}}\n问题：{{query}}", "temperature": "0.3"},
                },
                {"id": "review", "type": "review", "name": "人工审核", "config": {"auto_pass": "false"}},
                {
                    "id": "route",
                    "type": "condition",
                    "name": "需要人工？",
                    "config": {"expression": "needs_review"},
                },
                {"id": "end_human", "type": "end", "name": "结束（待人工复核）", "config": {}},
                {"id": "end", "type": "end", "name": "结束", "config": {}},
            ],
            "edges": [
                {"from": "start", "to": "knowledge"},
                {"from": "knowledge", "to": "agent"},
                {"from": "agent", "to": "review"},
                {"from": "review", "to": "route"},
                # 条件分支节点的出线按顺序：第 1 条走「成立」，第 2 条走「不成立」
                {"from": "route", "to": "end_human"},
                {"from": "route", "to": "end"},
            ],
        },
    },
    {
        "key": "multi_step_analysis",
        "name": "多步分析",
        "desc": "先出一版分析，再让另一个节点复核挑错——两段式比一次生成稳",
        "tags": ["分析", "复核"],
        "definition": {
            "name": "多步分析",
            "description": "start → agent(初析) → agent(复核) → end",
            "entry": "start",
            "nodes": [
                {"id": "start", "type": "start", "name": "开始", "config": {"inputs": "query"}},
                {
                    "id": "draft",
                    "type": "agent",
                    "name": "初步分析",
                    "config": {"prompt": "请对以下问题给出分析：\n{{query}}", "temperature": "0.5"},
                },
                {
                    "id": "review",
                    "type": "agent",
                    "name": "复核完善",
                    "config": {
                        "prompt": "请检查下面的分析是否有误或遗漏，并给出改进后的版本：\n{{draft}}",
                        "temperature": "0.2",
                    },
                },
                {"id": "end", "type": "end", "name": "结束"},
            ],
            "edges": [
                {"from": "start", "to": "draft"},
                {"from": "draft", "to": "review"},
                {"from": "review", "to": "end"},
            ],
        },
    },
    {
        "key": "tool_augmented",
        "name": "工具增强问答",
        "desc": "检索 + 调用工具（如计算器）后再作答，适合需要算数的场景",
        "tags": ["工具调用", "RAG"],
        "definition": {
            "name": "工具增强问答",
            "description": "start → knowledge → agent → tool → agent → end",
            "entry": "start",
            "nodes": [
                {"id": "start", "type": "start", "name": "开始", "config": {"inputs": "query"}},
                {
                    "id": "knowledge",
                    "type": "knowledge",
                    "name": "检索知识库",
                    "config": {"query": "{{query}}", "top_k": "5"},
                },
                {
                    "id": "agent",
                    "type": "agent",
                    "name": "分析需求",
                    "config": {
                        "prompt": "根据资料判断是否需要计算：{{knowledge}}\n问题：{{query}}",
                        "temperature": "0.3",
                    },
                },
                {
                    "id": "tool",
                    "type": "tool",
                    "name": "调用工具",
                    "config": {"tool": "calculator", "args": '{"expression": "1+1"}'},
                },
                {
                    "id": "answer",
                    "type": "agent",
                    "name": "汇总作答",
                    "config": {"prompt": "结合资料与计算结果作答：\n{{knowledge}}\n{{tool}}", "temperature": "0.3"},
                },
                {"id": "end", "type": "end", "name": "结束"},
            ],
            "edges": [
                {"from": "start", "to": "knowledge"},
                {"from": "knowledge", "to": "agent"},
                {"from": "agent", "to": "tool"},
                {"from": "tool", "to": "answer"},
                {"from": "answer", "to": "end"},
            ],
        },
    },
    {
        "key": "content_pipeline",
        "name": "内容生成流水线",
        "desc": "大纲 → 正文 → 人工确认，适合长文写作",
        "tags": ["内容生成", "审核"],
        "definition": {
            "name": "内容生成流水线",
            "description": "start → agent(大纲) → agent(正文) → review → end",
            "entry": "start",
            "nodes": [
                {"id": "start", "type": "start", "name": "开始", "config": {"inputs": "query"}},
                {
                    "id": "outline",
                    "type": "agent",
                    "name": "生成大纲",
                    "config": {"prompt": "请为以下主题列一份大纲：\n{{query}}", "temperature": "0.6"},
                },
                {
                    "id": "draft",
                    "type": "agent",
                    "name": "扩写正文",
                    "config": {"prompt": "请按下面的大纲写正文，要求条理清晰：\n{{outline}}", "temperature": "0.7"},
                },
                {"id": "review", "type": "review", "name": "人工确认"},
                {"id": "end", "type": "end", "name": "结束"},
            ],
            "edges": [
                {"from": "start", "to": "outline"},
                {"from": "outline", "to": "draft"},
                {"from": "draft", "to": "review"},
                {"from": "review", "to": "end"},
            ],
        },
    },
    {
        "key": "condition_route",
        "name": "条件分流",
        "desc": "演示条件分支：先判定要不要人工复核，再按结论走两条不同的出口",
        "tags": ["条件分支", "入门"],
        # 这个模板换过两次形态，前两次都**跑不通**，教训值得留在代码里：
        #   1. 最早是 condition 节点带 expression=true_to/false_to，边是
        #      route→tech(condition=is_technical) 与 route→biz（普通边）。
        #      一个节点同时有「条件出边」和「普通出边」时，LangGraph 会把两个
        #      后继当成并行分支同时跑，两边都写 current_step →
        #      「Can receive only one value per step」。
        #   2. 改成「agent 的条件出边 + 直接结束」之后能跑了，但 needs_review
        #      看的是「审核节点的判定」，而它挂在审核节点的**上游**，恒为假——
        #      这个模板一次都没真分过流，纯粹教了个假的。
        # 现在的形态：分叉交给「条件分支」节点（两条出线＝成立/不成立），
        # 判据由「人工审核」节点按自己的 auto_pass 写进状态。两条路都真的能走到。
        "definition": {
            "name": "条件分流",
            "description": "start → 生成回答 → 人工审核 → 条件分支（需要人工？）→ 待人工复核 / 正常结束",
            "entry": "start",
            "nodes": [
                {"id": "start", "type": "start", "name": "开始", "config": {"inputs": "query"}},
                {
                    "id": "agent",
                    "type": "agent",
                    "name": "生成回答",
                    "config": {"prompt": "请回答：{{query}}", "temperature": "0.5"},
                },
                {"id": "review", "type": "review", "name": "人工审核", "config": {"auto_pass": "false"}},
                {
                    "id": "route",
                    "type": "condition",
                    "name": "需要人工？",
                    "config": {"expression": "needs_review"},
                },
                {"id": "end_human", "type": "end", "name": "结束（待人工复核）", "config": {}},
                {"id": "end", "type": "end", "name": "结束", "config": {"outputs": "answer"}},
            ],
            "edges": [
                {"from": "start", "to": "agent"},
                {"from": "agent", "to": "review"},
                {"from": "review", "to": "route"},
                {"from": "route", "to": "end_human"},
                {"from": "route", "to": "end"},
            ],
        },
    },
]


@router.get("/templates", summary="工作流模板清单")
def list_workflow_templates():
    """返回内置模板。空白画布对新手不友好，给几个骨架更实用。"""
    return {
        "status": "success",
        "data": {
            "items": [
                {
                    "key": t["key"],
                    "name": t["name"],
                    "desc": t["desc"],
                    "tags": t.get("tags", []),
                    "node_count": len(t["definition"]["nodes"]),
                    "nodes": [f"{n['name']}" for n in t["definition"]["nodes"]],
                }
                for t in WORKFLOW_TEMPLATES
            ],
            "total": len(WORKFLOW_TEMPLATES),
        },
    }


@router.get("/templates/{key}", summary="模板详情")
def get_workflow_template(key: str):
    hit = next((t for t in WORKFLOW_TEMPLATES if t["key"] == key), None)
    if not hit:
        raise ExceptionFactory.not_found(f"模板不存在: {key}")
    return {"status": "success", "data": hit}


class FromTemplateRequest(BaseModel):
    """从模板创建工作流。"""

    template_key: str = Field(..., description="模板 key")
    workflow_id: str = Field(..., min_length=1, max_length=64, description="新工作流 ID")
    name: Optional[str] = Field(None, description="覆盖模板里的名称")
    description: Optional[str] = None


@router.post("/from-template", summary="从模板创建工作流")
def create_from_template(payload: FromTemplateRequest):
    """套用模板生成一份可编辑的工作流。

    生成的是**独立副本**——模板本身不变，后续改动只影响这份。
    """
    hit = next((t for t in WORKFLOW_TEMPLATES if t["key"] == payload.template_key), None)
    if not hit:
        raise ExceptionFactory.not_found(f"模板不存在: {payload.template_key}")

    definition = json.loads(json.dumps(hit["definition"]))  # 深拷贝，避免污染模板常量
    if payload.name:
        definition["name"] = payload.name
    if payload.description:
        definition["description"] = payload.description

    try:
        with DatabaseFactory.session_scope() as session:
            exists = session.query(Workflow).filter(Workflow.id == payload.workflow_id).first()
            if exists:
                raise ExceptionFactory.validation(f"工作流 ID 已存在: {payload.workflow_id}")

            row = Workflow(
                id=payload.workflow_id,
                name=definition.get("name") or payload.workflow_id,
                description=definition.get("description"),
                definition_json=json.dumps(definition, ensure_ascii=False),
                status="draft",
            )
            session.add(row)
            session.flush()
            # 从模板创建也是一次「定义落地」，同样要有 v1 快照，
            # 否则这条工作流的历史从第一版就是空的，回滚无从谈起。
            _snapshot_current(session, row)
            result = row.to_dict() if hasattr(row, "to_dict") else {"id": row.id, "name": row.name}
    except BaseException:
        raise
    except Exception as exc:
        raise ExceptionFactory.database_error(f"从模板创建失败: {exc}")

    return {
        "status": "success",
        "data": result,
        "message": f"已从「{hit['name']}」创建，可直接编辑",
    }


@router.get("/{workflow_id}", summary="获取工作流详情")
def get_workflow(workflow_id: str):
    """获取工作流定义（画布加载走这里）。"""
    try:
        with DatabaseFactory.session_scope() as session:
            row = session.query(Workflow).filter(Workflow.id == workflow_id).first()
            if row:
                return {"status": "success", "data": row.to_dict()}
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"获取工作流详情失败: {e}")
        raise ExceptionFactory.database_error(f"获取工作流详情失败: {e}")

    # 回退：引擎内置的示例工作流
    engine = _ensure_engine()
    for wf in engine.list_workflows():
        if wf.get("id") == workflow_id:
            # 与列表同口径补齐元信息，避免「清单说 builtin v1、详情里什么都没有」
            wf.setdefault("status", "builtin")
            wf.setdefault("version", 1)
            wf.setdefault("run_count", 0)
            return {"status": "success", "data": wf}
    raise ExceptionFactory.not_found(f"工作流不存在: {workflow_id}")


# ========== 版本历史与回滚 ==========
#
# 定义每次真实变更都会留一条快照（见 ``_upsert_workflow``）。
# 这里只负责把历史读出来、把某一版写回去。


@router.get("/{workflow_id}/versions", summary="工作流版本历史")
def list_workflow_versions(workflow_id: str):
    """倒序列出版本历史。

    列表**不返回 definition**：一屏历史可能有几十版，每版都拖着整份 DAG
    会让「看一眼改过什么」变成一次没必要的下载，详情接口再按版本取。
    """
    items = []
    # 先置 None：`current` 只在「工作流存在」的分支里赋值，不预置的话
    # 工作流不存在时会抛 UnboundLocalError（500），而不是本该的 404。
    current = None
    try:
        with DatabaseFactory.session_scope() as session:
            wf = session.query(Workflow).filter(Workflow.id == workflow_id).first()
            if wf:
                current = wf.version or 1
                rows = (
                    session.query(WorkflowVersion)
                    .filter(WorkflowVersion.workflow_id == workflow_id)
                    .order_by(WorkflowVersion.version.desc())
                    .all()
                )
                items = [
                    {
                        "version": r.version,
                        "name": r.name,
                        "created_at": fmt_datetime(r.created_at),
                        "is_current": r.version == current,
                    }
                    for r in rows
                ]
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"获取工作流版本历史失败: {e}")
        raise ExceptionFactory.database_error(f"获取工作流版本历史失败: {e}")

    # 存在性校验放在会话之外：在 session_scope 内抛领域异常会被记为「数据库操作失败」
    if current is None:
        raise ExceptionFactory.not_found(f"工作流不存在: {workflow_id}")
    return {"status": "success", "data": items}


@router.get("/{workflow_id}/versions/{version}", summary="工作流版本详情")
def get_workflow_version(workflow_id: str, version: int):
    """取某一版的完整快照（含 definition），供查看或对比。"""
    exists = False
    snapshot = None
    try:
        with DatabaseFactory.session_scope() as session:
            wf = session.query(Workflow).filter(Workflow.id == workflow_id).first()
            if wf:
                exists = True
                row = (
                    session.query(WorkflowVersion)
                    .filter(WorkflowVersion.workflow_id == workflow_id, WorkflowVersion.version == version)
                    .first()
                )
                if row:
                    snapshot = row.to_dict(with_definition=True)
                    snapshot["is_current"] = row.version == (wf.version or 1)
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"获取工作流版本详情失败: {e}")
        raise ExceptionFactory.database_error(f"获取工作流版本详情失败: {e}")

    if not exists:
        raise ExceptionFactory.not_found(f"工作流不存在: {workflow_id}")
    if snapshot is None:
        raise ExceptionFactory.not_found(f"工作流「{workflow_id}」没有 v{version} 这个版本。")
    return {"status": "success", "data": snapshot}


@router.post("/{workflow_id}/versions/{version}/rollback", summary="回滚到指定版本")
def rollback_workflow(workflow_id: str, version: int):
    """把某个历史版本的内容写回工作流。

    回滚本身也走一次保存（``force_new_version``），于是历史里多出一条新版本，
    而不是把旧版本号「复活」——否则回滚之后「回滚前是什么样」就查不到了，
    而回滚恰恰是最需要能反悔的操作。
    """
    exists = False
    snapshot = None
    try:
        with DatabaseFactory.session_scope() as session:
            wf = session.query(Workflow).filter(Workflow.id == workflow_id).first()
            if wf:
                exists = True
                row = (
                    session.query(WorkflowVersion)
                    .filter(WorkflowVersion.workflow_id == workflow_id, WorkflowVersion.version == version)
                    .first()
                )
                if row:
                    snapshot = {
                        "name": row.name,
                        "description": row.description or "",
                        "definition": parse_json(row.definition_json),
                    }
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"读取工作流版本失败: {e}")
        raise ExceptionFactory.database_error(f"读取工作流版本失败: {e}")

    if not exists:
        raise ExceptionFactory.not_found(f"工作流不存在: {workflow_id}")
    if snapshot is None:
        raise ExceptionFactory.not_found(f"工作流「{workflow_id}」没有 v{version} 这个版本，无法回滚。")

    # 快照里存的是完整定义（含 entry/nodes/edges），但 payload 不含 id
    definition = snapshot["definition"]
    definition["id"] = workflow_id
    definition["name"] = snapshot["name"] or definition.get("name") or workflow_id
    definition["description"] = snapshot["description"]

    try:
        data = _upsert_workflow(WorkflowDefinition(**definition), force_new_version=True)
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"回滚工作流失败: {e}")
        raise ExceptionFactory.database_error(f"回滚工作流失败: {e}")

    return {
        "status": "success",
        "data": data,
        "message": f"已回滚到 v{version}，当前为 v{data['version']}",
    }


@router.delete("/{workflow_id}", summary="删除工作流")
def delete_workflow(workflow_id: str):
    """删除工作流（同时从引擎注销）。"""
    found = False
    try:
        with DatabaseFactory.session_scope() as session:
            row = session.query(Workflow).filter(Workflow.id == workflow_id).first()
            if row:
                # 版本行一起删：SQLite 默认不强制外键级联，留着它们会变成无主数据，
                # 而同 ID 重建时又会撞上 (workflow_id, version) 唯一约束。
                session.query(WorkflowVersion).filter(
                    WorkflowVersion.workflow_id == workflow_id
                ).delete(synchronize_session=False)
                session.delete(row)
                found = True
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"删除工作流失败: {e}")
        raise ExceptionFactory.database_error(f"删除工作流失败: {e}")

    # 存在性校验放在会话之外：在 session_scope 内抛领域异常会被记为「数据库操作失败」
    if not found:
        raise ExceptionFactory.not_found(f"工作流不存在: {workflow_id}")

    engine = get_langgraph_engine()
    if hasattr(engine, "workflows"):
        engine.workflows.pop(workflow_id, None)
    return {"status": "success", "data": {"id": workflow_id}}


@router.get("/{workflow_id}/prompts", summary="解析工作流引用的提示词")
def resolve_workflow_prompts(workflow_id: str):
    """列出工作流中引用的提示词及其当前生效内容。

    节点只保存 ``prompt_id`` 与可选的 ``prompt_version``，**内容在执行时实时取**——
    这样在提示词 IDE 里改完，工作流下次运行就会用上新版本，
    不必回到画布逐个节点更新。
    """
    from ..models import Prompt, PromptVersion

    try:
        with DatabaseFactory.session_scope() as session:
            row = session.query(Workflow).filter(Workflow.id == workflow_id).first()
            definition = row.to_dict() if row else None

        # 存在性校验放在会话之外：在 session_scope 内抛领域异常会被记为「数据库操作失败」
        if definition is None:
            raise ExceptionFactory.not_found(f"工作流不存在: {workflow_id}")

        refs = []
        for node in definition.get("nodes", []):
            config = node.get("config") or {}
            raw_id = config.get("prompt_id")
            if raw_id in (None, "", 0, "0"):
                continue
            try:
                prompt_id = int(raw_id)
            except (TypeError, ValueError):
                refs.append({"node_id": node.get("id"), "error": f"提示词 ID 非法: {raw_id}"})
                continue
            refs.append(
                {
                    "node_id": node.get("id"),
                    "node_name": node.get("name"),
                    "prompt_id": prompt_id,
                    "requested_version": config.get("prompt_version"),
                }
            )

        # 一次性取出所需提示词与版本，避免在循环里反复查库
        resolved = []
        with DatabaseFactory.session_scope() as session:
            for ref in refs:
                if ref.get("error"):
                    resolved.append(ref)
                    continue
                prompt = session.query(Prompt).filter(Prompt.id == ref["prompt_id"]).first()
                if not prompt:
                    resolved.append({**ref, "error": f"提示词不存在: {ref['prompt_id']}"})
                    continue

                wanted = ref.get("requested_version")
                try:
                    version_no = int(wanted) if str(wanted or "").strip() else prompt.current_version
                except (TypeError, ValueError):
                    version_no = prompt.current_version

                version = (
                    session.query(PromptVersion)
                    .filter(PromptVersion.prompt_id == prompt.id, PromptVersion.version == version_no)
                    .first()
                )
                if not version:
                    resolved.append({**ref, "prompt_name": prompt.name, "error": f"版本不存在: v{version_no}"})
                    continue

                resolved.append(
                    {
                        "node_id": ref["node_id"],
                        "node_name": ref.get("node_name"),
                        "prompt_id": prompt.id,
                        "prompt_name": prompt.name,
                        "version": version.version,
                        "is_current": version.version == prompt.current_version,
                        "content": version.content,
                        "variables": version.to_dict()["variables"],
                        "model": version.model or "",
                        "error": None,
                    }
                )
        return {"status": "success", "data": {"workflow_id": workflow_id, "references": resolved}}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"解析工作流提示词失败: {exc}")
        raise ExceptionFactory.database_error(f"解析工作流提示词失败: {exc}")


@router.post("/{workflow_id}/execute", summary="执行工作流")
async def execute_workflow(workflow_id: str, request: ExecuteRequest):
    """执行指定工作流，返回执行结果与各节点状态。"""
    try:
        engine = _ensure_engine()
        if workflow_id not in engine.workflows:
            # 重启后引擎是空的：先从数据库还原定义再执行，否则会误报「不存在」
            with DatabaseFactory.session_scope() as session:
                row = session.query(Workflow).filter(Workflow.id == workflow_id).first()
            if not row:
                raise ExceptionFactory.not_found(f"工作流不存在: {workflow_id}")
            _register_to_engine(_definition_from_row(row))

        inputs = request.inputs or {}
        if request.messages:
            inputs["messages"] = request.messages
        if request.results:
            inputs["results"] = request.results

        result = await engine.execute_workflow(workflow_id, inputs)

        # 累计运行次数，供列表页展示使用热度。
        # 这是统计口径而非业务结果，写失败不影响本次执行，
        # 但要留痕——否则「运行次数」会悄悄偏小，且没人知道从哪次开始漏。
        try:
            with DatabaseFactory.session_scope() as session:
                row = session.query(Workflow).filter(Workflow.id == workflow_id).first()
                if row:
                    row.run_count = (row.run_count or 0) + 1
        except Exception as exc:  # noqa: BLE001
            logger.warning("工作流运行次数累加失败 id=%s: %s", workflow_id, exc)

        if result.get("error"):
            return {"status": "error", "data": result}
        return {"status": "success", "data": result}
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"执行工作流失败: {e}")
        raise ExceptionFactory.business(f"执行工作流失败: {e}")
