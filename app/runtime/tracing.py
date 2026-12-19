"""运行时链路追踪与成本核算。

为每次智能体运行建立一棵 ``Trace`` 树：
- ``Span`` 表示一段被计时的逻辑单元（LLM 调用 / 工具调用 / 策略步骤）；
- ``TokenUsage`` 累计 token 消耗；
- ``estimate_cost`` 依据内置价目表估算费用（未命中的模型返回 0，不臆造价格）。

整棵树可通过 ``to_dict()`` 导出，供 ``GET /api/runtime/traces/{run_id}`` 返回，
也可直接喂给前端做瀑布图渲染。
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

__all__ = [
    "TokenUsage",
    "Span",
    "Trace",
    "PRICING",
    "estimate_cost",
    "is_priced",
]


@dataclass
class TokenUsage:
    """token 用量。"""

    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0

    def __add__(self, other: "TokenUsage") -> "TokenUsage":
        return TokenUsage(
            prompt_tokens=self.prompt_tokens + other.prompt_tokens,
            completion_tokens=self.completion_tokens + other.completion_tokens,
            total_tokens=self.total_tokens + other.total_tokens,
        )

    def __iadd__(self, other: "TokenUsage") -> "TokenUsage":
        self.prompt_tokens += other.prompt_tokens
        self.completion_tokens += other.completion_tokens
        self.total_tokens += other.total_tokens
        return self

    @classmethod
    def from_api(cls, payload: Optional[Dict[str, Any]]) -> "TokenUsage":
        """从 OpenAI 兼容响应体的 ``usage`` 字段构造。"""
        payload = payload or {}
        prompt = int(payload.get("prompt_tokens", 0) or 0)
        completion = int(payload.get("completion_tokens", 0) or 0)
        total = int(payload.get("total_tokens", 0) or 0) or (prompt + completion)
        return cls(prompt_tokens=prompt, completion_tokens=completion, total_tokens=total)

    def to_dict(self) -> Dict[str, int]:
        """转换为字典。"""
        return {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
        }


# 每 1000 token 的美元单价（输入 / 输出）。仅收录公开可查的常见模型，
# 未收录的模型按 0 计费——宁可不报，也不臆造价格。
PRICING: Dict[str, Dict[str, float]] = {
    "gpt-3.5-turbo": {"input": 0.0005, "output": 0.0015},
    "gpt-4o": {"input": 0.0025, "output": 0.01},
    "gpt-4o-mini": {"input": 0.00015, "output": 0.0006},
    "deepseek-chat": {"input": 0.00027, "output": 0.0011},
    "qwen-turbo": {"input": 0.0003, "output": 0.0006},
    "qwen-plus": {"input": 0.0004, "output": 0.0012},
}


def estimate_cost(model: str, usage: TokenUsage) -> float:
    """按模型价目表估算费用（美元）。未知模型返回 0.0。"""
    price = PRICING.get((model or "").strip())
    if not price:
        return 0.0
    cost = usage.prompt_tokens / 1000.0 * price["input"]
    cost += usage.completion_tokens / 1000.0 * price["output"]
    return round(cost, 8)


def is_priced(model: str) -> bool:
    """该模型是否在价目表内。

    用来区分「这次运行 0 元」和「我们不知道这次运行多少钱」——
    ``estimate_cost`` 对未收录的模型返回 0，界面若直接渲染 ``$0.00000``
    就是在陈述一个错误的事实（本项目默认走内网模型，几乎必然命中未收录）。
    """
    return (model or "").strip() in PRICING


@dataclass
class Span:
    """单个追踪片段。"""

    name: str
    span_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    parent_id: Optional[str] = None
    start_ts: float = field(default_factory=time.time)
    end_ts: Optional[float] = None
    status: str = "running"
    attributes: Dict[str, Any] = field(default_factory=dict)
    events: List[Dict[str, Any]] = field(default_factory=list)

    @property
    def duration_ms(self) -> float:
        """持续时长（毫秒）；未结束时按当前时间计算。"""
        end = self.end_ts if self.end_ts is not None else time.time()
        return round((end - self.start_ts) * 1000, 3)

    def set(self, **attributes: Any) -> "Span":
        """批量写入属性，返回自身以便链式调用。"""
        self.attributes.update(attributes)
        return self

    def add_event(self, name: str, **payload: Any) -> None:
        """在片段内追加一个带时间戳的子事件。

        第 119 轮裁定为**存档**：生产链路没有调用点，只有 OTLP 导出测试用它
        构造样本（编码器要能处理 events，否则将来接上时才发现发不出去）。
        它不是入口，别把它当成「追踪里已经有事件」的证据。
        """
        self.events.append({"name": name, "ts": time.time(), **payload})

    def end(self, status: str = "ok", **attributes: Any) -> "Span":
        """结束片段。"""
        self.end_ts = time.time()
        self.status = status
        if attributes:
            self.attributes.update(attributes)
        return self

    def to_dict(self) -> Dict[str, Any]:
        """转换为字典。"""
        return {
            "span_id": self.span_id,
            "parent_id": self.parent_id,
            "name": self.name,
            "start_ts": self.start_ts,
            "end_ts": self.end_ts,
            "duration_ms": self.duration_ms,
            "status": self.status,
            "attributes": self.attributes,
            "events": self.events,
        }


class _SpanScope:
    """``async with trace.span("name")`` 的上下文管理器。"""

    def __init__(self, trace: "Trace", span: Span) -> None:
        self._trace = trace
        self.span = span

    async def __aenter__(self) -> Span:
        return self.span

    async def __aexit__(self, exc_type, exc, tb) -> bool:
        if exc_type is not None:
            self.span.end(status="error", error=str(exc))
        else:
            self.span.end(status="ok")
        return False


class Trace:
    """一次运行的完整追踪树。"""

    def __init__(self, run_id: str, model: str = "") -> None:
        self.run_id = run_id
        self.model = model
        self.started_at = time.time()
        self.finished_at: Optional[float] = None
        self.spans: List[Span] = []
        self.usage = TokenUsage()
        self.cost_usd: float = 0.0
        self.counters: Dict[str, int] = {
            "steps": 0,
            "llm_calls": 0,
            "tool_calls": 0,
        }

    # ---- 片段管理 ----
    def start_span(self, name: str, parent: Optional[Span] = None, **attributes: Any) -> Span:
        """创建并登记一个片段。"""
        span = Span(
            name=name,
            parent_id=parent.span_id if parent is not None else None,
            attributes=dict(attributes),
        )
        self.spans.append(span)
        return span

    def span(self, name: str, parent: Optional[Span] = None, **attributes: Any) -> _SpanScope:
        """以 ``async with`` 使用片段。"""
        return _SpanScope(self, self.start_span(name, parent=parent, **attributes))

    # ---- 计量 ----
    def add_usage(self, usage: TokenUsage) -> None:
        """累加 token 用量并重算费用。"""
        self.usage += usage
        self.cost_usd = estimate_cost(self.model, self.usage)

    def incr(self, counter: str, amount: int = 1) -> None:
        """计数器自增。"""
        self.counters[counter] = self.counters.get(counter, 0) + amount

    # ---- 收尾与导出 ----
    def finish(self) -> "Trace":
        """标记运行结束。"""
        self.finished_at = time.time()
        return self

    @property
    def duration_ms(self) -> float:
        """运行总时长（毫秒）。"""
        end = self.finished_at if self.finished_at is not None else time.time()
        return round((end - self.started_at) * 1000, 3)

    def summary(self) -> Dict[str, Any]:
        """运行摘要（不含明细片段）。"""
        return {
            "run_id": self.run_id,
            "model": self.model,
            "duration_ms": self.duration_ms,
            "span_count": len(self.spans),
            "usage": self.usage.to_dict(),
            "cost_usd": self.cost_usd,
            # False = 模型不在价目表内，cost_usd 的 0 是「未收录」而非「免费」
            "cost_known": is_priced(self.model),
            "counters": dict(self.counters),
        }

    def to_dict(self) -> Dict[str, Any]:
        """完整导出（含全部片段）。"""
        return {
            **self.summary(),
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "spans": [s.to_dict() for s in self.spans],
        }
