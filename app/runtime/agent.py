"""智能体运行时：把所有部件装配成一个可用的执行引擎。

``AgentRuntime`` 是这套子系统的门面（facade），职责边界非常清晰：

- **装配**：把模型、工具、策略、记忆、预算、检查点组装成一次可执行运行；
- **收敛**：保证无论内部发生什么，都产出 ``AgentResult`` 并向事件流发出终态事件；
- **留痕**：把每次运行的轨迹、事件、结果登记进 ``RunRegistry``，供 API 查询。

它不包含任何推理逻辑——推理属于 ``strategies``。
"""

from __future__ import annotations

import asyncio
import threading
import time
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Dict, List, Optional

from ..core import get_logger
from .budget import BudgetGuard
from .checkpoint import CheckpointStore, get_default_store
from .context import MemoryProtocol, NullMemory, RunContext
from .errors import AgentRuntimeError
from .events import TERMINAL_EVENTS, EventBus, EventType, RunEvent
from .llm import ChatModel, OpenAICompatibleChatModel
from .run_lease import (
    LEASE_REFRESH_SECONDS,
    LEASE_TTL_SECONDS,
    RuntimeLeaseHeld,
    acquire_lease,
    lease_holder,
    refresh_lease,
    release_lease,
)
from .run_signals import cancel_requested_reason, clear_cancel
from .strategies import STRATEGIES, available_strategies, create_strategy
from .tools import ToolExecutor
from .tracing import Trace
from .types import AgentResult, RunState, RuntimeConfig

logger = get_logger(__name__)

__all__ = ["AgentRuntime", "RunRecord", "RunRecordUnreadable", "RunRegistry", "build_default_runtime"]


class RunRecordUnreadable(RuntimeError):
    """运行记录**存在**，但无法还原（字段不兼容 / 数据损坏 / 数据库不可用）。

    与「记录不存在」严格区分：两者给用户的结论完全不同——
    「不存在」会让人以为记录被删了，去别处找；「读不出」才是事实。
    早期实现把两种情况都返回 ``None``，接口一律回 404「运行不存在」，
    于是一次解析失败就变成了一个错误的事实。
    """


# --------------------------------------------------------------------------- #
# 运行登记
# --------------------------------------------------------------------------- #
@dataclass
class RunRecord:
    """一次运行的可查询快照。"""

    run_id: str
    task: str
    strategy: str
    # 归属用户（第 139 轮 W88）。None = 无主（鉴权关闭 / 历史数据 / 评测自跑），
    # 控制面对无主运行只放行管理员。
    owner_id: Optional[int] = None
    status: str = "running"
    output: str = ""
    error: Optional[str] = None
    started_at: float = field(default_factory=time.time)
    finished_at: Optional[float] = None
    events: List[RunEvent] = field(default_factory=list)
    trace: Optional[Dict[str, Any]] = None
    usage: Dict[str, int] = field(default_factory=dict)
    tool_calls: List[Dict[str, Any]] = field(default_factory=list)
    steps: List[Dict[str, Any]] = field(default_factory=list)
    # 从数据库还原时带上落库那一刻的耗时。为 None 表示「本次进程内的运行」，
    # 此时按 ``finished_at - started_at`` 现算——运行中的记录耗时会自然增长，
    # 这是对的。但**历史记录不能现算**：一条当年卡在 running 的记录，
    # 现算会得到一个随「现在」无限变大的耗时，把平均值也一起带偏。
    duration_ms: Optional[float] = None

    def to_dict(self, include_events: bool = False) -> Dict[str, Any]:
        """转换为可序列化字典。"""
        if self.duration_ms is None:
            duration = round(((self.finished_at or time.time()) - self.started_at) * 1000, 3)
        else:
            duration = round(self.duration_ms, 3)
        payload: Dict[str, Any] = {
            "run_id": self.run_id,
            "owner_id": self.owner_id,
            "task": self.task,
            "strategy": self.strategy,
            "status": self.status,
            "output": self.output,
            "error": self.error,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "duration_ms": duration,
            "usage": self.usage,
            "tool_calls": self.tool_calls,
            "steps": self.steps,
            "event_count": len(self.events),
        }
        if include_events:
            payload["events"] = [e.to_dict() for e in self.events]
        return payload


class RunRegistry:
    """运行登记表：内存缓存 + 数据库留存。

    内存部分保持原有的 FIFO 淘汰（供运行中快速查询），
    数据库负责长期留存——重启后「运行追踪」仍可回溯历史。
    持久化失败只记日志，绝不影响运行本身。
    """

    def __init__(self, max_entries: int = 500) -> None:
        self._records: Dict[str, RunRecord] = {}
        self._order: List[str] = []
        self.max_entries = max_entries

    @staticmethod
    def _model_of(record: RunRecord) -> Optional[str]:
        """从 trace 中提取本次运行实际使用的模型名。

        ``trace.model`` 可能为空串（上下文创建时未传入），此时回落到
        span 的 attributes —— llm span 会记录真实调用的模型，
        这是最可靠的来源。
        """
        trace = record.trace or {}
        model = str(trace.get("model") or "").strip()
        if model:
            return model
        for span in trace.get("spans") or []:
            candidate = str((span.get("attributes") or {}).get("model") or "").strip()
            if candidate:
                return candidate
        return None

    @staticmethod
    def _persist(record: RunRecord) -> None:
        """把运行快照写入数据库（存在则更新）。"""
        try:
            import json

            from ..core.database import DatabaseFactory
            from ..models import AgentRun

            with DatabaseFactory.session_scope() as session:
                row = session.query(AgentRun).filter(AgentRun.run_id == record.run_id).first()
                payload = {
                    "task": record.task,
                    "strategy": record.strategy,
                    # 模型名取自 trace，供按模型统计用量与成本
                    "model": RunRegistry._model_of(record),
                    "status": record.status,
                    "output": record.output,
                    "error": record.error,
                    "started_at": record.started_at,
                    "finished_at": record.finished_at,
                    "duration_ms": round(((record.finished_at or time.time()) - record.started_at) * 1000, 3),
                    "usage_json": json.dumps(record.usage, ensure_ascii=False),
                    "tool_calls_json": json.dumps(record.tool_calls, ensure_ascii=False),
                    "steps_json": json.dumps(record.steps, ensure_ascii=False),
                    "events_json": json.dumps([e.to_dict() for e in record.events], ensure_ascii=False),
                    "trace_json": json.dumps(record.trace or {}, ensure_ascii=False),
                }
                # 归属**只在知道是谁的时候**写：恢复/收尾这一路上 record.owner_id 可能为
                # None（记录由别的副本先建、或是老数据），此时绝不能把已有主人清成空——
                # 清空等于把这条运行降级成「谁都能操作」。
                if record.owner_id is not None:
                    payload["owner_id"] = record.owner_id
                if row is None:
                    session.add(AgentRun(run_id=record.run_id, **payload))
                else:
                    for key, value in payload.items():
                        setattr(row, key, value)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"运行记录持久化失败（不影响运行）: {exc}")

    @staticmethod
    def _events_from_row(raw: Any, *, run_id: str) -> List[RunEvent]:
        """把库里的事件 JSON 还原成 ``RunEvent`` 列表。

        这里是**版本漂移的第一现场**：``events_json`` 是上一个版本写下的 JSON blob，
        而我们随时可能给 ``RunEvent`` 加字段（``run_id`` 就是后加的）。
        因此解析必须**逐字段容错**，而不是 ``RunEvent(**e)`` 硬塞——
        硬塞的后果不是少几个事件，而是整条运行记录读不出来。
        """
        events: List[RunEvent] = []
        skipped = 0
        for item in raw or []:
            if not isinstance(item, dict):
                skipped += 1
                continue
            try:
                events.append(
                    RunEvent(
                        type=str(item.get("type") or "unknown"),
                        # 老版本的事件负载里没有 run_id，回落到所属运行
                        run_id=str(item.get("run_id") or run_id),
                        seq=int(item.get("seq") or 0),
                        ts=float(item.get("ts") or 0.0),
                        data=item.get("data") if isinstance(item.get("data"), dict) else {},
                    )
                )
            except (TypeError, ValueError) as exc:  # noqa: PERF203
                skipped += 1
                logger.warning(f"跳过无法解析的运行事件（run_id={run_id}）: {exc}")
        if skipped:
            # 降级必须留痕：事件数变少会直接影响「事件流」面板的可信度
            logger.warning(f"运行 {run_id} 有 {skipped} 条事件无法解析，已跳过")
        return events

    @staticmethod
    def _record_from_row(data: Dict[str, Any], *, run_id: str) -> RunRecord:
        """由 ``AgentRun.to_dict()`` 的结果构造 ``RunRecord``。"""
        record = RunRecord(
            run_id=data["run_id"],
            task=data["task"],
            strategy=data["strategy"],
            owner_id=data.get("owner_id"),
            status=data["status"],
            output=data["output"],
            error=data["error"],
            usage=data["usage"],
            tool_calls=data["tool_calls"],
            steps=data["steps"],
        )
        record.started_at = data.get("started_at") or time.time()
        record.finished_at = data.get("finished_at")
        # 用落库那一刻的耗时，不要按「现在」重算（见 RunRecord.duration_ms）
        record.duration_ms = data.get("duration_ms")
        record.trace = data.get("trace") or None
        record.events = RunRegistry._events_from_row(data.get("events"), run_id=run_id)
        return record

    @staticmethod
    def _load_from_db(run_id: str) -> Optional[RunRecord]:
        """从数据库还原一条运行记录。

        Returns:
            记录存在且可解析时返回 ``RunRecord``；**仅当记录确实不存在**时返回 ``None``。

        Raises:
            RunRecordUnreadable: 记录存在但读不出来。绝不降级成 ``None``。
        """
        from ..core.database import DatabaseFactory
        from ..models import AgentRun

        try:
            with DatabaseFactory.session_scope() as session:
                row = session.query(AgentRun).filter(AgentRun.run_id == run_id).first()
                if row is None:
                    return None
                data = row.to_dict(include_events=True, include_trace=True)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"读取历史运行记录失败 run_id={run_id}: {exc}")
            raise RunRecordUnreadable(f"{type(exc).__name__}: {exc}") from exc

        try:
            return RunRegistry._record_from_row(data, run_id=run_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"解析历史运行记录失败 run_id={run_id}: {exc}")
            raise RunRecordUnreadable(f"{type(exc).__name__}: {exc}") from exc

    @staticmethod
    def _owner_from_db(run_id: str) -> Optional[int]:
        """查库里这条运行已有的主人（查不到/读不出都回 ``None``，不打断运行）。"""
        try:
            from ..core.database import DatabaseFactory
            from ..models import AgentRun

            with DatabaseFactory.session_scope() as session:
                row = session.query(AgentRun).filter(AgentRun.run_id == run_id).first()
                return None if row is None else row.owner_id
        except Exception as exc:  # noqa: BLE001 - 归属查不到只是少一层保护，不能因此跑不了
            logger.warning(f"读取运行归属失败 run_id={run_id}: {exc}")
            return None

    def start(self, ctx: RunContext) -> RunRecord:
        """登记一次新运行。"""
        record = RunRecord(
            run_id=ctx.run_id,
            task=ctx.task,
            strategy=ctx.strategy or "unknown",
            # 恢复时执行方可能不带身份（管理员代跑 / 别的副本 / 鉴权关闭）。
            # 这时必须**沿用库里已有的主人**，否则内存记录变成无主，
            # 真主人回头取消自己的运行会被判成「无主，仅管理员」——第 139 轮实测。
            owner_id=ctx.owner_id if ctx.owner_id is not None else self._owner_from_db(ctx.run_id),
        )
        self._records[ctx.run_id] = record
        self._order.append(ctx.run_id)
        while len(self._order) > self.max_entries:
            self._records.pop(self._order.pop(0), None)
        self._persist(record)
        return record

    def finish(self, result: AgentResult, ctx: RunContext) -> RunRecord:
        """登记运行结果。"""
        record = self._records.get(result.run_id)
        if record is None:
            record = RunRecord(
                run_id=result.run_id,
                task=ctx.task,
                strategy=result.strategy,
                owner_id=ctx.owner_id,
            )
            self._records[result.run_id] = record
            self._order.append(result.run_id)
        record.status = result.status
        record.output = result.output
        record.error = result.error
        record.finished_at = time.time()
        record.usage = result.usage.to_dict()
        record.tool_calls = result.tool_calls
        record.steps = [s.to_dict() for s in result.steps]
        record.trace = ctx.trace.to_dict()
        record.strategy = result.strategy or record.strategy
        self._persist(record)
        return record

    def get(self, run_id: str) -> Optional[RunRecord]:
        """按 run_id 查询；内存没有时回落到数据库（重启后仍可查历史）。"""
        record = self._records.get(run_id)
        if record is not None:
            return record
        return self._load_from_db(run_id)

    @staticmethod
    def _matches(
        record: RunRecord,
        status: Optional[str],
        q: Optional[str],
        owner_id: Optional[int] = None,
    ) -> bool:
        """内存记录是否命中筛选条件（与 SQL 侧口径保持一致）。

        ``owner_id`` 是第 140 轮 W90 加的归属条件：**只在传值时过滤**。
        传具体用户时，无主记录（``record.owner_id is None``）不命中 ——
        「无主 ≠ 公有」在读取面和 ``_require_run_control`` 是同一个口径。
        """
        if owner_id is not None and record.owner_id != owner_id:
            return False
        if status and (record.status or "") != status:
            return False
        if q:
            needle = q.strip().lower()
            if needle and needle not in (record.task or "").lower() and needle not in (record.run_id or "").lower():
                return False
        return True

    @staticmethod
    def _apply_db_filters(
        query: Any,
        status: Optional[str],
        q: Optional[str],
        owner_id: Optional[int] = None,
    ) -> Any:
        """给数据库查询套上同样的筛选条件。

        两侧口径必须一致，否则「筛选后内存里有、数据库里没有」会造成
        分页缺口——用户点「加载更多」会看到条数对不上。

        ``owner_id`` 同样只在传值时生效；SQL 侧 ``== 具体值`` 天然排除 NULL，
        与内存侧 `_matches` 对齐（第 140 轮 W90）。
        """
        from ..models import AgentRun

        if owner_id is not None:
            query = query.filter(AgentRun.owner_id == owner_id)
        if status:
            query = query.filter(AgentRun.status == status)
        if q and q.strip():
            like = f"%{q.strip()}%"
            query = query.filter(AgentRun.task.ilike(like) | AgentRun.run_id.ilike(like))
        return query

    @staticmethod
    def _mark_history_unreadable(report: Optional[Dict[str, Any]], exc: BaseException) -> None:
        """把「历史读不出来」这件事随结果一起交回调用方（第 141 轮 W91）。

        只打日志不够：接口仍回 200、条数仍是 0，界面上就是「你还没有运行记录」。
        调用方拿到 ``history_error`` 之后必须显式标注不完整，否则这条守卫就白写。

        下发的是**净化过的一句话**（第 142 轮把口径交给 ``sanitize_public_message`` 单点实现）：
        驱动正文里带着完整 SQL、表名列名与绑定值，而这个字段会被渲染到普通用户的页面上
        （日志里仍是全文）。两处降级出口共用一把尺子，才不会一处截干净、另一处漏表名。
        """
        if report is None:
            return
        from app.core.exceptions import sanitize_public_message

        report["history_error"] = sanitize_public_message(
            f"{type(exc).__name__}: {exc}", with_note=False
        )

    def list(
        self,
        limit: int = 50,
        offset: int = 0,
        *,
        status: Optional[str] = None,
        q: Optional[str] = None,
        owner_id: Optional[int] = None,
        report: Optional[Dict[str, Any]] = None,
    ) -> List[RunRecord]:
        """按时间倒序列出运行，内存与数据库结果合并去重。

        分页在合并后统一切片——内存与数据库各取一段再合并会出现重复或缺口。
        ``status`` / ``q`` / ``owner_id`` 是可选筛选，两侧同时生效。

        ``report`` 是第 141 轮 W91 加的**读数出口**：数据库读不出来时，本方法仍然
        返回内存里那些运行（可用性优先），但会把原因写进 ``report["history_error"]``。
        调用方必须把它当成「这份列表不完整」来处理 —— 以前只打一行 warning 就返回，
        接口照样 200、`total` 照样是 0，界面上显示「你还没有运行记录」，
        把「读不出」说成了「没有」。
        """
        limit = max(1, limit)
        offset = max(0, offset)
        need = offset + limit
        records: List[RunRecord] = [
            self._records[rid]
            for rid in reversed(self._order[-need:])
            if rid in self._records and self._matches(self._records[rid], status, q, owner_id)
        ]

        # 补上数据库中的历史记录（内存已被 FIFO 淘汰或进程重启过）
        known = {r.run_id for r in records}
        try:
            from ..core.database import DatabaseFactory
            from ..models import AgentRun

            with DatabaseFactory.session_scope() as session:
                query = self._apply_db_filters(session.query(AgentRun), status, q, owner_id)
                rows = query.order_by(AgentRun.started_at.desc()).limit(need).all()
                for row in rows:
                    if row.run_id in known:
                        continue
                    data = row.to_dict()
                    item = RunRecord(
                        run_id=data["run_id"],
                        task=data["task"],
                        strategy=data["strategy"],
                        owner_id=data.get("owner_id"),
                        status=data["status"],
                        output=data["output"],
                        error=data["error"],
                        usage=data["usage"],
                        tool_calls=data["tool_calls"],
                        steps=data["steps"],
                    )
                    item.started_at = data.get("started_at") or time.time()
                    item.finished_at = data.get("finished_at")
                    # 用落库那一刻的耗时，不要按「现在」重算（见 RunRecord.duration_ms）
                    item.duration_ms = data.get("duration_ms")
                    records.append(item)
                    known.add(row.run_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"读取历史运行列表失败: {exc}")
            self._mark_history_unreadable(report, exc)

        records.sort(key=lambda r: r.started_at or 0, reverse=True)
        return records[offset : offset + limit]

    def count(
        self,
        *,
        status: Optional[str] = None,
        q: Optional[str] = None,
        owner_id: Optional[int] = None,
        report: Optional[Dict[str, Any]] = None,
    ) -> int:
        """运行记录总数（内存与数据库的并集），供分页展示。

        ``report`` 同 :meth:`list`：库读不出时这里的数字**只是内存里那几条**，
        分页器不能拿它当「一共 N 条」用，调用方必须看 ``history_error`` 决定是否如实标注。
        """
        ids = {rid for rid, rec in self._records.items() if self._matches(rec, status, q, owner_id)}
        try:
            from ..core.database import DatabaseFactory
            from ..models import AgentRun

            with DatabaseFactory.session_scope() as session:
                query = self._apply_db_filters(session.query(AgentRun), status, q, owner_id)
                for (run_id,) in query.with_entities(AgentRun.run_id).all():
                    ids.add(run_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"统计运行总数失败: {exc}")
            self._mark_history_unreadable(report, exc)
        return len(ids)

    def stats(
        self,
        *,
        status: Optional[str] = None,
        q: Optional[str] = None,
        owner_id: Optional[int] = None,
        report: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """聚合统计（全部匹配记录，不只是当前页）。

        「运行追踪」页顶部原来拿**首屏 50 条**当全量算成功率与平均耗时，
        而同一屏的分页器写着「已显示 50 / 320」——同一页给出两个不同的运行次数。
        这里在服务端聚合，页面直接用，口径只有一个。

        **列表与统计必须共用这一套筛选**（含 ``owner_id``）。第 138 轮量到的
        「顶部统计说 320 次、下面列表只有 50 条」就是两侧口径分叉的产物；
        第 140 轮加归属过滤时，若只改列表不改这里，普通用户页顶上的成功率
        仍然是全站数字——列表收住了，统计还在漏。

        Returns:
            ``{"available", "runs", "succeeded", "failed", "running",
            "success_rate", "avg_duration_ms", "total_tokens", "tool_calls"}``。
            ``available=False`` 表示统计没算出来，**此时各数值无意义**，
            界面必须说「统计不可用」而不是显示 0。
        """
        agg: Dict[str, Any] = {
            "available": False,
            "runs": 0,
            "succeeded": 0,
            "failed": 0,
            "running": 0,
            "success_rate": None,
            "avg_duration_ms": None,
            "total_tokens": 0,
            "tool_calls": 0,
        }
        seen: set[str] = set()
        durations: List[float] = []
        try:
            from ..core.database import DatabaseFactory
            from ..models import AgentRun
            from ..models.base import parse_json, parse_json_array

            with DatabaseFactory.session_scope() as session:
                query = self._apply_db_filters(session.query(AgentRun), status, q, owner_id)
                rows = query.with_entities(
                    AgentRun.run_id,
                    AgentRun.status,
                    AgentRun.duration_ms,
                    AgentRun.usage_json,
                    AgentRun.tool_calls_json,
                ).all()
            for run_id, run_status, duration_ms, usage_json, tool_calls_json in rows:
                seen.add(run_id)
                key = run_status or "unknown"
                if key in agg:
                    agg[key] += 1
                agg["runs"] += 1
                durations.append(float(duration_ms or 0))
                agg["total_tokens"] += int((parse_json(usage_json) or {}).get("total_tokens") or 0)
                agg["tool_calls"] += len(parse_json_array(tool_calls_json))
            agg["available"] = True
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"聚合运行统计失败: {exc}")
            self._mark_history_unreadable(report, exc)
            return agg

        # 内存里还没落库的记录（持久化失败）也要计入，否则与 count() 口径不一致
        for rid, rec in self._records.items():
            if rid in seen or not self._matches(rec, status, q, owner_id):
                continue
            key = rec.status or "unknown"
            if key in agg:
                agg[key] += 1
            agg["runs"] += 1
            durations.append(float(rec.duration_ms or 0))
            agg["total_tokens"] += int((rec.usage or {}).get("total_tokens") or 0)
            agg["tool_calls"] += len(rec.tool_calls or [])

        agg["success_rate"] = round(agg["succeeded"] / agg["runs"] * 100, 1) if agg["runs"] else None
        agg["avg_duration_ms"] = round(sum(durations) / len(durations), 3) if durations else None
        return agg

    def clear(self) -> None:
        """清空登记表（测试用）。"""
        self._records.clear()
        self._order.clear()


# --------------------------------------------------------------------------- #
# 运行时
# --------------------------------------------------------------------------- #
class AgentRuntime:
    """统一智能体运行时。

    使用示例::

        runtime = build_default_runtime(strategy="react")
        result = runtime.run("查一下今天的日期，并计算 2024 年有多少天")
        print(result.output, result.usage.total_tokens)
    """

    def __init__(
        self,
        model: Optional[ChatModel] = None,
        tools: Optional[ToolExecutor] = None,
        *,
        strategy: str = "react",
        config: Optional[RuntimeConfig] = None,
        memory: Optional[MemoryProtocol] = None,
        budget: Optional[BudgetGuard] = None,
        checkpoint_store: Optional[CheckpointStore] = None,
        registry: Optional[RunRegistry] = None,
        active: Optional[Dict[str, RunContext]] = None,
    ) -> None:
        self.model = model
        self.tools = tools or ToolExecutor()
        self.strategy_name = strategy if strategy in STRATEGIES else "react"
        self.config = config or RuntimeConfig()
        self.memory = memory or NullMemory()
        self.budget = budget
        self.checkpoint_store = checkpoint_store
        self.registry = registry if registry is not None else RunRegistry()
        # 活跃运行登记：run_id -> RunContext，供外部协作式取消。
        # 派生运行时（``_make_runtime``）必须**共用同一个字典**，否则取消接口
        # 查的是空字典 —— 第 134 轮实测：运行在 derived.active 里，取消恒回 False。
        self.active: Dict[str, RunContext] = active if active is not None else {}

    # ---- 装配 ----
    def _resolve_model(self) -> ChatModel:
        if self.model is not None:
            return self.model
        self.model = OpenAICompatibleChatModel.from_settings()
        return self.model

    def _build_context(
        self,
        task: str,
        *,
        run_id: Optional[str],
        metadata: Optional[Dict[str, Any]],
        budget: Optional[BudgetGuard],
        owner_id: Optional[int] = None,
    ) -> RunContext:
        guard = budget or self.budget or BudgetGuard()
        ctx = RunContext(
            task=task,
            bus=EventBus(),
            trace=Trace(run_id or ""),
            budget=guard,
            memory=self.memory,
            metadata=dict(metadata or {}),
            owner_id=owner_id,
        )
        if run_id:
            ctx.run_id = run_id
            ctx.trace.run_id = run_id
        # 跨进程取消：每个检查点读一次共享标记（缺省目录下没有文件 = 未请求）
        ctx.cancel_probe = lambda rid=ctx.run_id: cancel_requested_reason(rid)
        return ctx

    def _build_strategy(self, model: ChatModel):
        strategy = create_strategy(self.strategy_name, model, self.tools, self.config)
        strategy.checkpoint_store = self.checkpoint_store
        return strategy

    # ---- 核心执行 ----
    @staticmethod
    async def _keep_lease(run_id: str, token: str) -> None:
        """定期续租，长任务不会中途丢租约；被接管后停止续租并告警。"""
        while True:
            await asyncio.sleep(LEASE_REFRESH_SECONDS)
            try:
                ok = await asyncio.to_thread(refresh_lease, run_id, token, LEASE_TTL_SECONDS)
            except Exception as exc:  # noqa: BLE001 - 续租失败不该直接打断运行
                logger.warning(f"续租失败（run_id={run_id}）: {exc}")
                continue
            if not ok:
                logger.warning(f"运行 {run_id} 的租约已被其他副本接管，本副本停止续租")
                return

    async def _execute(self, ctx: RunContext, state: Optional[RunState] = None) -> AgentResult:
        """执行一次运行，保证产出终态事件与结果。"""
        # 跨副本租约：同一个 run_id 同时只允许一个执行者。放在任何登记/清标记之前 ——
        # 抢不到租约说明另一个副本正在跑它，此时**不能**清它的取消标记、也不能登记本进程。
        lease_token = acquire_lease(ctx.run_id, LEASE_TTL_SECONDS)
        if lease_token is None:
            holder = lease_holder(ctx.run_id) or {}
            owner = holder.get("owner") or "其他副本"
            raise RuntimeLeaseHeld(f"运行 {ctx.run_id} 正在 {owner} 执行，租约未过期")
        refresher = asyncio.create_task(self._keep_lease(ctx.run_id, lease_token))
        record = self.registry.start(ctx)
        clear_cancel(ctx.run_id)
        self.active[ctx.run_id] = ctx
        try:
            try:
                model = self._resolve_model()
                strategy = self._build_strategy(model)
                result = await strategy.run(ctx, state)
            except Exception as exc:  # noqa: BLE001 - 最后一道防线
                logger.exception("运行时执行失败")
                await ctx.emit(EventType.ERROR, code="runtime_error", message=str(exc))
                result = AgentResult(
                    run_id=ctx.run_id,
                    status="failed",
                    output="",
                    error=str(exc),
                    strategy=self.strategy_name,
                    usage=ctx.trace.usage,
                    duration_ms=ctx.trace.duration_ms,
                )

            record.events = list(ctx.recorder.events)
            self.registry.finish(result, ctx)
            await ctx.emit(
                EventType.RUN_FINISHED,
                status=result.status,
                output=result.output,
                usage=result.usage.to_dict(),
                duration_ms=result.duration_ms,
                trace=ctx.trace.summary(),
            )
            record.events = list(ctx.recorder.events)
            return result
        finally:
            # 无论成功/失败/取消，都必须释放活跃登记、取消标记与租约：
            # 标记留着会让同名 run_id 下次一启动就被判为已取消；
            # 租约留着会让同名 run_id 在 TTL 内无法再被恢复。
            self.active.pop(ctx.run_id, None)
            clear_cancel(ctx.run_id)
            refresher.cancel()
            try:
                await refresher
            except asyncio.CancelledError:
                pass
            release_lease(ctx.run_id, lease_token)
            try:
                await ctx.bus.aclose()
            except Exception as exc:  # noqa: BLE001 - 收尾失败不能盖掉运行结果
                logger.warning(f"关闭事件总线失败（run_id={ctx.run_id}）: {exc}")

    async def arun(
        self,
        task: str,
        *,
        run_id: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        budget: Optional[BudgetGuard] = None,
        owner_id: Optional[int] = None,
    ) -> AgentResult:
        """异步执行一次运行。

        ``owner_id`` 只能由调用方（API 层）从**已校验的 Token** 传入；运行时不解析
        身份，也绝不从 ``metadata``／请求体里取——否则「谁都能自称是主人」。
        """
        ctx = self._build_context(
            task, run_id=run_id, metadata=metadata, budget=budget, owner_id=owner_id
        )
        return await self._execute(ctx)

    async def aresume(
        self,
        run_id: str,
        *,
        task: Optional[str] = None,
        budget: Optional[BudgetGuard] = None,
    ) -> AgentResult:
        """从检查点恢复一次运行。"""
        store = self.checkpoint_store or get_default_store()
        state = store.load(run_id)
        if state is None:
            raise AgentRuntimeError(f"未找到运行 {run_id} 的检查点")
        ctx = self._build_context(task or "（从检查点恢复）", run_id=run_id, metadata={"resumed": True}, budget=budget)
        ctx.task = task or self._task_from_state(state)
        return await self._execute(ctx, state)

    @staticmethod
    def _task_from_state(state: RunState) -> str:
        for message in state.messages:
            if message.role == "user":
                return message.content
        return "（从检查点恢复）"

    def run(
        self,
        task: str,
        *,
        run_id: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        budget: Optional[BudgetGuard] = None,
    ) -> AgentResult:
        """同步执行一次运行（供脚本与非异步环境使用）。"""
        kwargs = {"run_id": run_id, "metadata": metadata, "budget": budget}
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self.arun(task, **kwargs))

        # 已处于事件循环中：另起线程跑，避免 asyncio.run 嵌套报错
        box: Dict[str, Any] = {}

        def _worker() -> None:
            box["result"] = asyncio.run(self.arun(task, **kwargs))

        thread = threading.Thread(target=_worker, name="aihub-runtime")
        thread.start()
        thread.join()
        return box["result"]

    async def astream(
        self,
        task: str,
        *,
        run_id: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        budget: Optional[BudgetGuard] = None,
        owner_id: Optional[int] = None,
    ) -> AsyncIterator[RunEvent]:
        """以异步生成器方式流式产出事件（供 SSE 使用）。

        生成器会在发出终态事件（``run_finished`` / ``error``）后自动结束。
        ``owner_id`` 与 :meth:`arun` 同源：只接受 API 层从已校验 Token 取到的身份。
        """
        ctx = self._build_context(
            task, run_id=run_id, metadata=metadata, budget=budget, owner_id=owner_id
        )
        queue: "asyncio.Queue[RunEvent]" = asyncio.Queue()
        ctx.bus.subscribe(lambda event: queue.put_nowait(event))

        worker = asyncio.create_task(self._execute(ctx))

        async def _watch() -> None:
            """把 worker 的异常投成队列哨兵。

            否则「在发出任何事件前就失败」（如跨副本租约被占）会让下面的
            ``queue.get()`` 永远等不到东西，SSE 连接直接挂死（第 136 轮实测）。
            """
            try:
                await worker
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 交给消费者按事件流错误处理
                queue.put_nowait(exc)  # type: ignore[arg-type]

        watcher = asyncio.create_task(_watch())
        try:
            while True:
                item = await queue.get()
                if isinstance(item, BaseException):
                    raise item
                yield item
                if item.type in TERMINAL_EVENTS:
                    break
        finally:
            watcher.cancel()
            if not worker.done():
                try:
                    await worker
                except Exception:  # pragma: no cover - 已由哨兵上报
                    pass
            await ctx.bus.aclose()

    # ---- 自省 ----
    def describe(self) -> Dict[str, Any]:
        """描述运行时能力（供 ``GET /api/runtime/info``）。"""
        model_name = getattr(self.model, "model_name", "") if self.model is not None else ""
        return {
            "strategy": self.strategy_name,
            "available_strategies": available_strategies(),
            "model": model_name,
            "tools": self.tools.tool_names(),
            "memory": type(self.memory).__name__,
            "checkpoint": type(self.checkpoint_store).__name__ if self.checkpoint_store else None,
        }


def _ensure_tools_registered() -> None:
    """确保内置工具已注册到全局 ``ToolRegistry``（幂等）。"""
    try:
        from ..tools.base import ToolRegistry

        if ToolRegistry.get_all_tools():
            return
        from ..tools.registry import ToolManager

        ToolManager().initialize()
    except Exception as exc:  # noqa: BLE001 - 工具注册失败不应阻断运行时构造
        logger.warning(f"工具注册失败，运行时将无工具可用: {exc}")


def build_default_runtime(
    *,
    strategy: str = "react",
    config: Optional[RuntimeConfig] = None,
    checkpoint_store: Optional[CheckpointStore] = None,
) -> AgentRuntime:
    """构造一个使用「当前提供商 + 全局工具注册表」的默认运行时。

    **这里刻意没有 `use_memory` 开关**（第 114 轮 W4）。原来的写法是
    `use_memory` 为真时取 `get_memory_manager()` —— 不带参数的调用会落到
    `"None_None"` 这个 key 上，也就是**一个跨用户共享的记忆桶**；
    而进程级运行时单例（`app/api/runtime_api.py::get_runtime`）一旦被它挂上，
    任何人的会话都可能读到别人的记忆。更致命的是**没有任何调用方传过这个参数**
    （实测 3 处调用点全部走默认值），它是「声明了但没人读」那一族缺陷的标准形态。

    记忆的正确作用域在别处：`app/api/advanced_api.py` 按
    `get_memory_manager(user_id, conversation_id)` 读写，每次调用都带身份。
    默认运行时要保持无状态，就只能是 `NullMemory()`。
    """
    _ensure_tools_registered()
    return AgentRuntime(
        tools=ToolExecutor(),
        strategy=strategy,
        config=config,
        memory=NullMemory(),
        checkpoint_store=checkpoint_store,
    )
