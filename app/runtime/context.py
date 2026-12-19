"""运行时上下文。

``RunContext`` 是一次运行的全部「横切关注点」的载体：事件总线、链路追踪、
预算护栏、长期记忆、取消信号。策略只接收一个 ``RunContext``，因此新增
一个横切能力（比如审计、计费）不需要改动任何策略代码。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Protocol, runtime_checkable

from ..core import get_logger
from .budget import BudgetGuard
from .errors import RunCancelledError
from .events import EventBus, EventRecorder, EventType, RunEvent
from .tracing import Trace

logger = get_logger(__name__)

__all__ = ["MemoryProtocol", "NullMemory", "RunContext"]


@runtime_checkable
class MemoryProtocol(Protocol):
    """运行时需要的最小记忆接口。"""

    def search(self, query: str, limit: int = 5) -> List[Dict[str, Any]]:
        """检索相关历史记忆。"""
        ...  # pragma: no cover

    def add_message(self, content: str, role: str, **kwargs: Any) -> Any:
        """写入一条消息。"""
        ...  # pragma: no cover


class NullMemory:
    """空记忆实现（默认）。"""

    def search(self, query: str, limit: int = 5) -> List[Dict[str, Any]]:
        """永远返回空列表。"""
        return []

    def add_message(self, content: str, role: str, **kwargs: Any) -> None:
        """丢弃写入。"""
        return None


@dataclass
class RunContext:
    """单次运行的上下文。"""

    run_id: str = field(default_factory=lambda: f"run_{uuid.uuid4().hex[:12]}")
    task: str = ""
    # 归属用户（第 139 轮 W88）。由 API 层从 Token 注入，**绝不从请求体读取**；
    # None = 无身份（鉴权关闭、评测/系统自跑），此时控制面只允许管理员。
    owner_id: Optional[int] = None
    bus: EventBus = field(default_factory=EventBus)
    trace: Trace = field(default_factory=lambda: Trace(""))
    budget: BudgetGuard = field(default_factory=BudgetGuard)
    memory: MemoryProtocol = field(default_factory=NullMemory)
    metadata: Dict[str, Any] = field(default_factory=dict)
    strategy: str = ""
    # 自动订阅事件总线的录制器：运行结束后可通过 ctx.recorder.events 回放全过程
    recorder: EventRecorder = field(default_factory=EventRecorder)
    # 跨进程取消探针：返回取消原因（None 表示未请求）。
    # 由 AgentRuntime 注入共享标记读取函数；直接构造 RunContext 的单测不接也能跑。
    cancel_probe: Optional[Callable[[], Optional[str]]] = None
    _cancelled: bool = False
    _cancel_reason: str = ""

    def __post_init__(self) -> None:
        # 让 trace 与 context 共享 run_id（便于两者独立构造）
        if not self.trace.run_id:
            self.trace.run_id = self.run_id
        # 录制器无条件订阅，保证任何调用路径都有完整事件留痕
        self.bus.subscribe(self.recorder)

    # ---- 事件 ----
    async def emit(self, event_type: str, **data: Any) -> RunEvent:
        """构造并分发一个事件。"""
        event = RunEvent(
            type=event_type.value if isinstance(event_type, EventType) else str(event_type),
            run_id=self.run_id,
            seq=self.bus.next_seq(),
            data=data,
        )
        return await self.bus.emit(event)

    # ---- 取消 ----
    def cancel(self, reason: str = "用户取消") -> None:
        """请求取消本次运行（协作式：在下一个检查点生效）。"""
        self._cancelled = True
        self._cancel_reason = reason

    def _poll_cancel(self) -> None:
        """读取跨进程取消信号；标记读取失败不影响主流程。"""
        if self._cancelled or self.cancel_probe is None:
            return
        try:
            reason = self.cancel_probe()
        except Exception as exc:  # noqa: BLE001 - 取消是增强项，读不到就继续
            logger.warning(f"读取共享取消信号失败（run_id={self.run_id}）: {exc}")
            return
        if reason:
            self._cancelled = True
            self._cancel_reason = reason

    @property
    def cancelled(self) -> bool:
        """是否已请求取消（含跨进程标记）。"""
        self._poll_cancel()
        return self._cancelled

    def raise_if_cancelled(self) -> None:
        """在检查点处抛出取消异常。"""
        self._poll_cancel()
        if self._cancelled:
            raise RunCancelledError(self._cancel_reason or "运行已取消")

    # ---- 记忆 ----
    def recall(self, query: str, limit: int = 5) -> List[Dict[str, Any]]:
        """安全地检索记忆（记忆故障不影响主流程）。"""
        try:
            return list(self.memory.search(query, limit=limit) or [])
        except Exception:  # noqa: BLE001 - 记忆是增强项，失败即降级
            return []

