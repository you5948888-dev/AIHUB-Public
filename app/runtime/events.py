"""智能体运行时事件模型。

运行时（Runtime）以「事件流」作为唯一的可观测出口：
策略（Strategy）只负责 ``await ctx.emit(...)``，事件的分发、聚合、
SSE 序列化都由本模块承担，从而把「执行逻辑」与「可观测性」解耦。

设计要点：
- ``RunEvent`` 是纯数据对象，可直接 JSON 序列化 / 走 SSE；
- ``EventBus`` 支持同步与异步订阅者，订阅返回「取消订阅」句柄；
- 事件自带单调递增的 ``seq``，便于前端按序拼接与断线重放。
"""

from __future__ import annotations

import inspect
import json
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Awaitable, Callable, Dict, List, Optional, Union

__all__ = [
    "EventType",
    "RunEvent",
    "EventBus",
    "EventSubscriber",
]


class EventType(str, Enum):
    """运行时事件类型（也是 SSE 的 event 名）。"""

    RUN_STARTED = "run_started"
    RUN_FINISHED = "run_finished"
    STEP_STARTED = "step_started"
    THOUGHT = "thought"
    PLAN_CREATED = "plan_created"
    LLM_STARTED = "llm_started"
    LLM_DELTA = "llm_delta"
    LLM_FINISHED = "llm_finished"
    TOOL_STARTED = "tool_started"
    TOOL_FINISHED = "tool_finished"
    OBSERVATION = "observation"
    REFLECTION = "reflection"
    INTERRUPT = "interrupt"
    CHECKPOINT_SAVED = "checkpoint_saved"
    ERROR = "error"


# 允许的终态，便于上层判断运行是否已结束
TERMINAL_EVENTS = {EventType.RUN_FINISHED.value, EventType.ERROR.value}


@dataclass
class RunEvent:
    """一次运行中的单个事件。

    Attributes:
        type: 事件类型（``EventType`` 的取值）。
        run_id: 所属运行 ID。
        seq: 运行内单调递增序号，从 0 开始。
        ts: Unix 时间戳（秒，浮点）。
        data: 事件负载，必须可 JSON 序列化。
    """

    type: str
    run_id: str
    seq: int = 0
    ts: float = field(default_factory=time.time)
    data: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        """转换为可序列化字典。"""
        return {
            "type": self.type,
            "run_id": self.run_id,
            "seq": self.seq,
            "ts": self.ts,
            "data": self.data,
        }

    def to_sse(self) -> str:
        """序列化为 Server-Sent Events 报文。"""
        payload = json.dumps(self.to_dict(), ensure_ascii=False)
        return f"event: {self.type}\ndata: {payload}\n\n"


EventSubscriber = Callable[[RunEvent], Union[None, Awaitable[None]]]


class EventBus:
    """极简事件总线。

    使用示例::

        bus = EventBus()
        unsubscribe = bus.subscribe(lambda e: print(e.type))
        await bus.emit(RunEvent(type="run_started", run_id="r1"))
        unsubscribe()

    订阅者可以是同步函数，也可以 ``async def``；异步订阅者会被 ``await``。
    单个订阅者抛错不会影响其它订阅者（错误仅记录到 ``errors`` 列表）。
    """

    def __init__(self) -> None:
        self._subscribers: List[EventSubscriber] = []
        self._seq: int = 0
        self.errors: List[Exception] = []

    # ---- 订阅 ----
    def subscribe(self, subscriber: EventSubscriber) -> Callable[[], None]:
        """注册订阅者，返回取消订阅函数。"""
        self._subscribers.append(subscriber)

        def _unsubscribe() -> None:
            try:
                self._subscribers.remove(subscriber)
            except ValueError:  # pragma: no cover - 重复取消
                pass

        return _unsubscribe

    @property
    def subscriber_count(self) -> int:
        """当前订阅者数量。"""
        return len(self._subscribers)

    # ---- 分发 ----
    def next_seq(self) -> int:
        """分配下一个序号。"""
        current = self._seq
        self._seq += 1
        return current

    async def emit(self, event: RunEvent) -> RunEvent:
        """分发事件；同步/异步订阅者均受支持。"""
        for subscriber in list(self._subscribers):
            try:
                result = subscriber(event)
                if inspect.isawaitable(result):
                    await result
            except Exception as exc:  # pragma: no cover - 订阅者自身异常
                self.errors.append(exc)
        return event

    async def aclose(self) -> None:
        """清空订阅者（运行结束调用，释放引用）。"""
        self._subscribers.clear()


class EventRecorder:
    """事件录制器：既做订阅者，又能在结束后回放。

    用于「非流式」调用（``AgentRuntime.arun``）保存完整事件轨迹，
    以及单元测试断言执行顺序。
    """

    def __init__(self) -> None:
        self.events: List[RunEvent] = []

    def __call__(self, event: RunEvent) -> None:
        self.events.append(event)

    def types(self) -> List[str]:
        """返回事件类型序列。"""
        return [e.type for e in self.events]

    def first(self, event_type: str) -> Optional[RunEvent]:
        """返回首个指定类型事件。"""
        for event in self.events:
            if event.type == event_type:
                return event
        return None

    def last(self, event_type: str) -> Optional[RunEvent]:
        """返回最后一个指定类型事件。"""
        for event in reversed(self.events):
            if event.type == event_type:
                return event
        return None

