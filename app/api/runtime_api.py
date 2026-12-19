"""智能体运行时 API。

对外暴露四类能力：

1. **执行**：``POST /api/runtime/run``（一次性）与 ``POST /api/runtime/stream``（SSE 实时事件流）；
2. **查询**：运行列表 / 单次运行详情 / 事件轨迹 / 链路追踪 / OTLP 转换；
3. **控制**：``POST /api/runtime/runs/{run_id}/cancel`` 协作式取消、
   ``POST /api/runtime/runs/{run_id}/resume`` 从检查点恢复；
4. **自省**：``GET /api/runtime/info`` 与 ``GET /api/runtime/strategies``。

**权限口径（第 138 轮立、第 139 轮补归属、第 140 轮按归属分视野）**：运行记录里存的是
**任务正文、模型输出与工具入参**，所以「查询运行」等于读全站——接口必须锁，而不是只把
导航藏起来。但**锁成整页看不见**是另一种坏：第 138 轮把六个读口整组收进管理员之后，
普通用户连自己跑过什么都读不到（残项 W90）。第 140 轮的口径因此换成**同一入口、
按归属分视野**：管理员读全站，普通用户只读自己的行，``scope`` 由服务端在响应里如实标出
（``all`` / ``mine``），列表与统计成对过滤。唯一保持管理员独占的是
``POST /runs/{run_id}/trace/export`` —— 它把内容**送出系统**，是运维动作而不是读取。
**执行 / 控制 / 自省**保持登录用户可用：用户要跑自己的智能体、取消自己的运行。
跨用户的 ``cancel`` / ``resume`` 由 ``agent_runs.owner_id`` + :func:`_require_run_control`
收口（第 139 轮 W88）：归属只从 Token 取，主人不符 403，**无主的运行只允许管理员动**
（无主 ≠ 公有）。读取面看别人的行回 **404** 而不是 403 —— 见 :func:`_record_for_reader`。

设计约束：
- 运行时为进程级单例（惰性构造），避免每次请求都重新解析提供商配置；
- SSE 直接透传 ``RunEvent``，前端无需轮询；
- 所有领域异常交由全局异常处理器统一出口，路由内不做二次包装。
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Body, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from ..core import ExceptionFactory, get_logger
from ..core.auth import auth_enabled, get_current_user, require_admin
from ..runtime import (
    AgentEvaluator,
    AgentRuntime,
    BudgetGuard,
    EvalCase,
    FileCheckpointStore,
    RunRecordUnreadable,
    build_default_runtime,
)
from ..runtime.run_lease import RuntimeLeaseHeld
from ..runtime.run_signals import request_cancel

logger = get_logger(__name__)

router = APIRouter(prefix="/api/runtime", tags=["智能体运行时"])

# 进程级单例（活跃运行登记在 AgentRuntime.active 中）
_runtime: Optional[AgentRuntime] = None


def get_runtime() -> AgentRuntime:
    """获取进程级运行时单例。

    检查点默认落**共享目录**（``AF_CHECKPOINT_DIR``，缺省 ``data/checkpoints``）：
    内存检查点在进程重启或换副本后就没了，「恢复」永远 404 —— 第 134 轮实测。
    """
    global _runtime
    if _runtime is None:
        _runtime = build_default_runtime(
            strategy="react",
            checkpoint_store=FileCheckpointStore(),
        )
    return _runtime


def set_runtime(runtime: AgentRuntime) -> None:
    """替换运行时单例。

    **只作测试注入缝**（第 119 轮裁定为存档）：生产没有调用点，
    装配走 ``get_runtime()`` 的惰性构造。不要拿它当运行时的公开入口。
    """
    global _runtime
    _runtime = runtime


# --------------------------------------------------------------------------- #
# 请求模型
# --------------------------------------------------------------------------- #
class RuntimeRunRequest(BaseModel):
    """运行请求。"""

    task: str = Field(..., description="任务描述", min_length=1)
    strategy: Optional[str] = Field(None, description="策略：react / plan_execute / reflexion")
    max_steps: Optional[int] = Field(None, ge=1, le=50, description="最大步数")
    max_tool_calls: Optional[int] = Field(None, ge=0, le=100, description="最大工具调用次数")
    temperature: Optional[float] = Field(None, ge=0.0, le=2.0)
    allow_tools: Optional[List[str]] = Field(None, description="仅允许这些工具")
    run_id: Optional[str] = Field(None, description="自定义运行 ID（便于前端关联）")


class RuntimeResumeRequest(BaseModel):
    """恢复请求（第 119 轮：把 ``AgentRuntime.aresume`` 接出入口）。"""

    task: Optional[str] = Field(None, description="覆盖原任务；留空则取检查点里的最后一条用户消息")
    strategy: Optional[str] = Field(None, description="策略：react / plan_execute / reflexion")
    max_steps: Optional[int] = Field(None, ge=1, le=50, description="最大步数")
    max_tool_calls: Optional[int] = Field(None, ge=0, le=100, description="最大工具调用次数")


class RuntimeRunResponse(BaseModel):
    """运行响应。"""

    run_id: str
    status: str
    output: str
    error: Optional[str] = None
    duration_ms: float = 0.0
    strategy: str = ""
    usage: Dict[str, int] = Field(default_factory=dict)
    tool_calls: List[Dict[str, Any]] = Field(default_factory=list)
    steps: List[Dict[str, Any]] = Field(default_factory=list)


class EvalCaseModel(BaseModel):
    """评测用例。"""

    id: Optional[str] = None
    task: str = Field(..., min_length=1)
    expected: Optional[str] = None
    expected_regex: Optional[str] = None
    expected_tools: Optional[List[str]] = None
    max_steps: Optional[int] = Field(None, ge=1, le=50)


class EvaluateRequest(BaseModel):
    """评测请求。"""

    cases: List[EvalCaseModel] = Field(..., min_length=1)
    strategies: Optional[List[str]] = Field(None, description="留空则只评默认策略")
    concurrency: int = Field(4, ge=1, le=16)
    include_results: bool = True


def _make_runtime(
    strategy: Optional[str] = None,
    *,
    allow_tools: Optional[List[str]] = None,
    temperature: Optional[float] = None,
) -> AgentRuntime:
    """按参数派生一个运行时（复用单例的模型 / 记忆 / 检查点 / 登记表）。"""
    base = get_runtime()
    config = replace(
        base.config,
        temperature=temperature if temperature is not None else base.config.temperature,
        stream=True,
    )
    tools = base.tools.derive(allow=allow_tools) if allow_tools else base.tools
    return AgentRuntime(
        model=base.model,
        tools=tools,
        strategy=strategy or base.strategy_name,
        config=config,
        memory=base.memory,
        checkpoint_store=base.checkpoint_store,
        registry=base.registry,
        # 活跃登记必须与单例共用一份：派生运行时执行、单例收取消请求，
        # 各持一份字典时取消接口永远是空的（第 134 轮实测）。
        active=base.active,
    )


def _build_runtime_for(request: RuntimeRunRequest) -> AgentRuntime:
    """按运行请求定制运行时（策略 / 工具白名单 / 采样参数）。"""
    return _make_runtime(
        request.strategy,
        allow_tools=request.allow_tools,
        temperature=request.temperature,
    )


def _budget_for(request: RuntimeRunRequest) -> BudgetGuard:
    """按请求构造预算护栏。"""
    return BudgetGuard(
        max_steps=request.max_steps,
        max_tool_calls=request.max_tool_calls,
    )


def _actor_id(user: Optional[Dict[str, Any]]) -> Optional[int]:
    """请求者身份 —— **只认已校验的 Token**，不认请求体里的任何字段。"""
    if not user:
        return None
    return user.get("user_id")


def _require_run_control(run_id: str, user: Optional[Dict[str, Any]]) -> None:
    """控制面归属围栏（第 139 轮 W88）。

    判定顺序与理由：

    * **鉴权关闭 / 无身份** → 放行。与 :func:`require_admin` 同口径：没有身份
      就没有「谁是谁」，硬拦会把单机/演示模式变成故障。
    * **管理员** → 放行（运维要能救火：用户被停用、跑死的运行都得能停）。
    * **记录查不到** → 不在这里编造 403，交回各接口原有的「不存在 / 没有检查点」出口。
    * **记录无主**（升级前的老数据、评测与系统自跑）→ 只允许管理员。
      无主**绝不等于公有**：把 ``owner_id is None`` 当成「谁都能动」，
      等于用一次加字段把所有老运行变成公共资源。
    * **主人不是自己** → 403。

    本函数只做判定。记录**读不出**时转成 500 并说明原因，不降级成「不属于你」，
    也不降级成「放行」——那条路径会让一次解析故障变成一次越权。
    """
    if not auth_enabled() or not user:
        return
    if user.get("is_admin"):
        return

    try:
        record = get_runtime().registry.get(run_id)
    except RunRecordUnreadable as exc:
        raise ExceptionFactory.database_error(f"运行记录 {run_id} 读取失败：{exc}") from exc
    if record is None:
        return
    owner = record.owner_id
    if owner is None:
        raise ExceptionFactory.forbidden(
            f"运行 {run_id} 没有归属记录（升级前的历史数据或系统自跑），只有管理员可以操作它"
        )
    if owner != _actor_id(user):
        raise ExceptionFactory.forbidden(f"运行 {run_id} 不属于你（归属用户 {owner}）")


def _owner_scope(user: Optional[Dict[str, Any]]) -> Optional[int]:
    """查询面的归属条件（第 140 轮 W90）。返回 ``None`` 表示**不加归属条件**。

    * **鉴权关闭** → ``None``。与 :func:`require_admin`、:func:`_require_run_control`
      同口径：没有身份就没有「谁是谁」，在这里硬拦会把单机/演示模式的
      「运行追踪」页变成一次 401 故障。
    * **鉴权开启却取不到身份** → 401。无凭据的 ``/api`` 请求本该被中间件挡住，
      真走到这里说明链路出了问题；此时**一条记录都不给**，绝不退化成「全部」。
    * **管理员** → 也是自己的 ``user_id``。全站口径由 :func:`_is_admin_reader` 决定，
      不看这个函数的返回值放宽条件。
    """
    if not auth_enabled():
        return None
    if not user:
        raise ExceptionFactory.unauthorized("读取运行记录需要先登录")
    return _actor_id(user)


def _is_admin_reader(user: Optional[Dict[str, Any]]) -> bool:
    """这条请求能不能读**全站**运行。鉴权关闭时算能（单机口径，同上）。"""
    return (not auth_enabled()) or bool(user and user.get("is_admin"))


def _reader_scope(user: Optional[Dict[str, Any]]) -> tuple[Optional[int], str]:
    """把「谁能读到什么」收成一对值：``(归属条件, scope)``。

    ``scope`` 会出现在列表与统计的响应里（``all`` / ``mine``），**由服务端说**
    ——界面上「统计范围：全部 320 次」还是「我的 12 次」必须与这一处判定同源，
    前端自己再判一次角色就会出现「接口按归属过滤、页面写着全站口径」。
    """
    if _is_admin_reader(user):
        return None, "all"
    return _owner_scope(user), "mine"


def _record_for_reader(run_id: str, user: Optional[Dict[str, Any]]):
    """按读取者身份取出运行记录。

    判定顺序与理由：

    * 记录**读不出**（坏 JSON / 库不可用）→ 500 并说明原因。既不降级成 404
      「不存在」（那是骗用户记录被删了），也不降级成 403「不属于你」
      （读不出与归属无关）。第 139 轮控制面同一口径。
    * 记录不存在 → 404。
    * **不属于我 / 无主** → 也是 **404**，不说「没有权限」。读取面回 403 等于
      替陌生人确认「这个 run_id 真的存在」，而「不存在」对普通用户就是完整答案；
      控制面（``cancel``/``resume``）反过来刻意回 403 并写出归属 id，因为被拦的
      用户需要一条出路（找管理员）。两种口径的差别见 D51。
    """
    try:
        record = get_runtime().registry.get(run_id)
    except RunRecordUnreadable as exc:
        raise ExceptionFactory.database_error(f"运行记录 {run_id} 读取失败：{exc}") from exc
    if record is None:
        raise HTTPException(status_code=404, detail=f"运行不存在: {run_id}")
    owner_id, _scope = _reader_scope(user)
    if owner_id is not None and record.owner_id != owner_id:
        raise HTTPException(status_code=404, detail=f"运行不存在: {run_id}")
    return record


# --------------------------------------------------------------------------- #
# 自省
# --------------------------------------------------------------------------- #
@router.get("/info")
def runtime_info() -> Dict[str, Any]:
    """返回运行时的能力描述。"""
    return get_runtime().describe()


@router.get("/strategies")
def list_strategies() -> Dict[str, Any]:
    """列出全部可用策略。"""
    from ..runtime.strategies import STRATEGIES

    return {
        "strategies": [
            {"name": name, "class": cls.__name__, "description": (cls.__doc__ or "").strip().splitlines()[0]}
            for name, cls in sorted(STRATEGIES.items())
        ],
        "default": get_runtime().strategy_name,
    }


# --------------------------------------------------------------------------- #
# 执行
# --------------------------------------------------------------------------- #
@router.post("/run", response_model=RuntimeRunResponse)
async def run_agent(
    request: RuntimeRunRequest,
    user: Optional[Dict[str, Any]] = Depends(get_current_user),
) -> RuntimeRunResponse:
    """同步执行一次智能体运行并返回最终结果。

    同一个 ``run_id`` 同时只允许一个执行者：租约被其他副本持有时返回 **409**，
    而不是两边各跑一份（第 136 轮）。

    运行的**归属**取自 Token（``owner_id``），请求体里没有这个字段，也不接受它 ——
    自称是别人的账号不会把运行写到别人名下（第 139 轮 W88）。
    """
    runtime = _build_runtime_for(request)
    try:
        result = await runtime.arun(
            request.task,
            run_id=request.run_id,
            budget=_budget_for(request),
            owner_id=_actor_id(user),
        )
    except RuntimeLeaseHeld as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return RuntimeRunResponse(**result.to_dict())


@router.post("/stream")
async def stream_agent(
    request: RuntimeRunRequest,
    user: Optional[Dict[str, Any]] = Depends(get_current_user),
) -> StreamingResponse:
    """以 SSE 实时推送运行事件。"""
    runtime = _build_runtime_for(request)
    budget = _budget_for(request)
    owner_id = _actor_id(user)

    async def event_source():
        # 先把运行登记进 _active 以支持取消：借助 astream 的内部上下文
        agen = runtime.astream(request.task, run_id=request.run_id, budget=budget, owner_id=owner_id)
        try:
            async for event in agen:
                yield event.to_sse()
        except asyncio.CancelledError:  # pragma: no cover - 客户端断开
            raise
        except RuntimeLeaseHeld as exc:
            payload = {"code": "lease_held", "message": str(exc)}
            yield f"event: error\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
        except Exception as exc:  # noqa: BLE001 - 流式错误必须变成事件
            payload = {"code": "stream_error", "message": str(exc)}
            yield f"event: error\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        event_source(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


# --------------------------------------------------------------------------- #
# 评测
# --------------------------------------------------------------------------- #
@router.post("/evaluate")
async def evaluate_agent(request: EvaluateRequest) -> Dict[str, Any]:
    """对一组用例跑评测；``strategies`` 给出多个策略时返回横向对比。"""
    cases = [EvalCase.from_dict(case.model_dump()) for case in request.cases]
    evaluator = AgentEvaluator(lambda strategy: _make_runtime(strategy), concurrency=request.concurrency)

    if request.strategies:
        reports = await evaluator.compare(cases, request.strategies)
        return {
            "mode": "compare",
            "strategies": request.strategies,
            "reports": {name: report.to_dict(request.include_results) for name, report in reports.items()},
        }

    report = await evaluator.evaluate(cases)
    return {"mode": "single", **report.to_dict(request.include_results)}


# --------------------------------------------------------------------------- #
# 查询
# --------------------------------------------------------------------------- #
@router.get("/runs")
def list_runs(
    limit: int = 50,
    offset: int = 0,
    status: Optional[str] = None,
    q: Optional[str] = None,
    user: Optional[Dict[str, Any]] = Depends(get_current_user),
) -> Dict[str, Any]:
    """列出运行记录（支持分页与筛选）。

    ``total`` 是**筛选后**的记录总数（内存与数据库并集），``count`` 是本页条数。
    ``status`` 取值 ``running`` / ``succeeded`` / ``failed``；``q`` 匹配任务文本或运行 ID。

    **归属决定视野**（第 140 轮 W90）：管理员读全站，普通用户只读自己的行
    （``scope='mine'``，响应里如实标出来），鉴权关闭时单机口径读全部。
    升级前**无主**的历史运行不属于任何普通用户，因此不会出现在他的列表里 ——
    界面必须据此解释空列表，而不是让用户以为他从没跑过。

    空列表还有第三种成因（第 141 轮 W91）：**历史读不出来**。此时 ``total`` 只数得到
    本副本内存里的运行，``history_available=false`` + ``history_error`` 说明原因，
    界面必须显示「读不出来」并给重试，不许显示「暂无运行记录」。
    """
    owner_id, scope = _reader_scope(user)
    runtime = get_runtime()
    limit = max(1, min(limit, 200))
    offset = max(0, offset)
    report: Dict[str, Any] = {}
    records = runtime.registry.list(
        limit=limit, offset=offset, status=status, q=q, owner_id=owner_id, report=report
    )
    total = runtime.registry.count(status=status, q=q, owner_id=owner_id, report=report)
    history_error = report.get("history_error")
    return {
        "scope": scope,
        "owner_id": owner_id,
        "total": total,
        "count": len(records),
        "limit": limit,
        "offset": offset,
        "has_more": offset + len(records) < total,
        "status": status or "",
        "q": q or "",
        # 读不出历史时这份列表**不完整**：只含本副本内存里的运行。
        # 必须下发，界面才有「读不出」和「真没有」两种话术（第 141 轮 W91）。
        "history_available": history_error is None,
        "history_error": history_error,
        "runs": [r.to_dict() for r in records],
    }


@router.get("/runs/stats")
def run_stats(
    status: Optional[str] = None,
    q: Optional[str] = None,
    user: Optional[Dict[str, Any]] = Depends(get_current_user),
) -> Dict[str, Any]:
    """运行聚合统计（全部匹配记录，不是当前页）。

    必须声明在 ``/runs/{run_id}`` **之前**，否则 ``stats`` 会被当成 run_id。

    筛选口径与列表**必须成对改动**：这里同样带 ``owner_id``，否则普通用户的
    列表只数自己的运行，顶上统计卡却还是全站的成功率与总 Token（第 138 轮
    「两个数字描述两个集合」的同款缺陷换个位置复发——它最早是第 10 轮 G46：
    「运行次数」拿首屏 50 条当全量，与同页分页器的 320 矛盾）。
    """
    owner_id, scope = _reader_scope(user)
    report: Dict[str, Any] = {}
    agg = get_runtime().registry.stats(status=status, q=q, owner_id=owner_id, report=report)
    return {"scope": scope, "owner_id": owner_id, **agg, "history_error": report.get("history_error")}


@router.get("/runs/{run_id}")
def get_run(run_id: str, user: Optional[Dict[str, Any]] = Depends(get_current_user)) -> Dict[str, Any]:
    """获取单次运行详情（含事件）。

    注意区分三种失败：**记录不存在** → 404；**记录存在但读不出来**（字段不兼容 /
    数据损坏 / 库不可用）→ 500 且说明原因。早期两者都回 404「运行不存在」，
    于是一次解析失败就让用户以为记录被删了。第三种是第 140 轮加的：
    **记录存在但不属于你** → 也按 404 处理，理由见 :func:`_record_for_reader`。
    """
    return _record_for_reader(run_id, user).to_dict(include_events=True)


@router.get("/runs/{run_id}/trace")
def get_run_trace(run_id: str, user: Optional[Dict[str, Any]] = Depends(get_current_user)) -> Dict[str, Any]:
    """获取单次运行的链路追踪树（归属判定见 :func:`_record_for_reader`）。"""
    return _record_for_reader(run_id, user).trace or {}


@router.get("/runs/{run_id}/trace/otlp")
def get_run_trace_otlp(
    run_id: str, user: Optional[Dict[str, Any]] = Depends(get_current_user)
) -> Dict[str, Any]:
    """把运行的追踪树导出为 **OTLP/JSON**（OpenTelemetry 协议，第 95 轮 E4）。

    载荷符合 OTLP ``ExportTraceServiceRequest``，可直接转发给 Jaeger 或
    OTel Collector。**只读**：不推任何东西，也不连 collector —— 所以它和
    ``/trace`` 同视野（按归属过滤），而不像下面的 ``POST /trace/export``
    那样会把数据**送出系统**（那个动作仍然只有管理员能做）。
    """
    from app.monitoring.otlp import to_otlp

    record = _record_for_reader(run_id, user)
    return to_otlp(record.trace or {}, service_name="aihub")


@router.post("/runs/{run_id}/trace/export", dependencies=[Depends(require_admin)])
def export_run_trace(run_id: str) -> Dict[str, Any]:
    """把运行的追踪树**推送**给已配置的 OTLP collector。

    endpoint 取自环境变量 ``OTEL_EXPORTER_OTLP_TRACES_ENDPOINT``（或
    ``OTEL_EXPORTER_OTLP_ENDPOINT``）。**未配置时是 no-op**：返回
    ``{"exported": false, "reason": ...}`` 且 HTTP 200 —— 不把它当成错误。

    这一条**不随第 140 轮放开**：读取按归属过滤解决的是「看得见自己的」，
    而推送是把内容交给外部系统，属于运维动作，仍然只有管理员能做。
    """
    from app.monitoring.otlp import export_trace

    try:
        record = get_runtime().registry.get(run_id)
    except RunRecordUnreadable as exc:
        raise ExceptionFactory.database_error(f"运行记录 {run_id} 读取失败：{exc}") from exc
    if record is None:
        raise HTTPException(status_code=404, detail=f"运行不存在: {run_id}")
    return export_trace(record.trace or {}, service_name="aihub")


@router.get("/runs/{run_id}/events")
def get_run_events(
    run_id: str, since: int = 0, user: Optional[Dict[str, Any]] = Depends(get_current_user)
) -> Dict[str, Any]:
    """获取单次运行的事件流（支持 ``since`` 增量拉取）。"""
    record = _record_for_reader(run_id, user)
    events = [e.to_dict() for e in record.events if e.seq >= since]
    return {"run_id": run_id, "count": len(events), "events": events}


@router.post("/runs/{run_id}/cancel")
def cancel_run(
    run_id: str, user: Optional[Dict[str, Any]] = Depends(get_current_user)
) -> Dict[str, Any]:
    """请求取消一次运行（协作式，在下一个检查点生效）。

    **先验归属，再动状态**（第 139 轮 W88）：此前只要有 run_id，任何登录用户都能
    停掉别人的运行 —— 前端藏按钮不算隔离。归属判定见 :func:`_require_run_control`。

    两条投递路径：

    * **本副本**：运行上下文就在 ``active`` 里 → 直接置取消位，立即生效；
    * **其它副本**：本副本没有上下文时，只有运行登记仍为 ``running`` 才写
      共享取消标记（``data/run-cancels``，``AF_RUNTIME_CANCEL_DIR`` 可覆盖），
      执行进程会在下一个检查点读到。已结束/不存在的 run 不写标记。

    返回值里的 ``scope`` 说明信号投递到哪：``local`` / ``shared``。
    ``shared`` 是「已送达，等执行进程到检查点」，不是「已经停了」。
    """
    _require_run_control(run_id, user)
    context = get_runtime().active.get(run_id)
    if context is not None:
        context.cancel("用户请求取消")
        return {"run_id": run_id, "cancelled": True, "scope": "local"}

    try:
        record = get_runtime().registry.get(run_id)
    except RunRecordUnreadable as exc:
        raise ExceptionFactory.database_error(f"运行记录 {run_id} 读取失败：{exc}") from exc
    if record is not None and record.status == "running":
        request_cancel(run_id, "用户请求取消")
        return {
            "run_id": run_id,
            "cancelled": True,
            "scope": "shared",
            "delivery": "next_checkpoint",
        }
    return {"run_id": run_id, "cancelled": False, "reason": "运行不存在或已结束"}


@router.post("/runs/{run_id}/resume", response_model=RuntimeRunResponse)
async def resume_run(
    run_id: str,
    request: RuntimeResumeRequest = Body(default_factory=RuntimeResumeRequest),
    user: Optional[Dict[str, Any]] = Depends(get_current_user),
) -> RuntimeRunResponse:
    """从检查点恢复一次运行。

    **归属围栏在一切之前**（第 139 轮 W88）：不是主人且不是管理员 → 403，
    排在「本副本正在执行」之前，避免用一个 409 泄露「这条运行还活着」。
    恢复**不改变主人**：管理员代跑别人的运行后，归属仍是原用户。

    检查点存在共享文件目录（``AF_CHECKPOINT_DIR``，缺省 ``data/checkpoints``），
    进程重启或换副本后仍可恢复；没有检查点时返回 404，而不是「假装跑完」。
    运行失败（模型/工具异常）仍按原有领域异常出口走，不在这里冒充「不存在」。

    **同一 run_id 同时只允许一个执行者**：本副本正在执行返回 409；其他副本正在执行
    （共享租约 `data/run-leases`，`AF_RUNTIME_LEASE_DIR` 可覆盖）同样返回 409。
    持有者崩溃后租约在 TTL（120 秒）内自然过期，之后可被接管。

    请求体可省略（四个字段全留空 = 按检查点原样继续）；这里把模型直接标在参数上，
    而不是 ``Optional[...]`` —— 请求体尺子不拆 ``Optional`` 包装，
    包一层就等于让四个字段逃出「收下必须有人读」的判定。

    预算**从恢复点重新计数**：只传一个上限时，另一个保持 ``BudgetGuard`` 的默认值
    （8 步 / 16 次工具调用），不会因为没填就变成「不设限」。
    """
    _require_run_control(run_id, user)
    if run_id in get_runtime().active:
        raise HTTPException(status_code=409, detail=f"运行 {run_id} 正在本副本执行，不能同时恢复")
    runtime = _make_runtime(request.strategy)
    store = runtime.checkpoint_store
    if store is None or store.load(run_id) is None:
        raise HTTPException(status_code=404, detail=f"运行 {run_id} 没有可恢复的检查点")
    budget: Optional[BudgetGuard] = None
    if request.max_steps is not None or request.max_tool_calls is not None:
        budget = BudgetGuard()
        if request.max_steps is not None:
            budget.max_steps = request.max_steps
        if request.max_tool_calls is not None:
            budget.max_tool_calls = request.max_tool_calls
    try:
        result = await runtime.aresume(run_id, task=request.task, budget=budget)
    except RuntimeLeaseHeld as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return RuntimeRunResponse(**result.to_dict())
