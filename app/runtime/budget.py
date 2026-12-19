"""运行时预算护栏。

智能体最容易失控的地方是「无限循环调用工具」。``BudgetGuard`` 用四个正交的
上限把失控成本钉死，并在超限时抛出明确的 ``BudgetExceededError``：

============  ==========================  ==============================
维度          参数                        超限异常
============  ==========================  ==============================
步数          ``max_steps``               ``MaxStepsExceededError``
模型调用      ``max_llm_calls``           ``BudgetExceededError``
工具调用      ``max_tool_calls``          ``BudgetExceededError``
token 总量    ``max_tokens``              ``BudgetExceededError``
时长（秒）    ``max_seconds``             ``BudgetExceededError``
============  ==========================  ==============================
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

from .errors import BudgetExceededError, MaxStepsExceededError

__all__ = ["BudgetGuard"]


@dataclass
class BudgetGuard:
    """预算计数器。

    任意上限传 ``None`` 表示该维度不设限。所有 ``consume_*`` 方法在放行前
    先自增再校验，保证「刚好用完最后一次额度」是允许的。
    """

    max_steps: Optional[int] = 8
    max_llm_calls: Optional[int] = 16
    max_tool_calls: Optional[int] = 16
    max_tokens: Optional[int] = 100_000
    max_seconds: Optional[float] = 300.0

    steps: int = 0
    llm_calls: int = 0
    tool_calls: int = 0
    tokens: int = 0
    _started_at: float = field(default_factory=time.time)

    # ---- 消耗与校验 ----
    def consume_step(self) -> int:
        """消耗一步。"""
        self.steps += 1
        if self.max_steps is not None and self.steps > self.max_steps:
            raise MaxStepsExceededError(
                f"已达到最大步数 {self.max_steps}",
                details={"steps": self.steps, "max_steps": self.max_steps},
            )
        self._check_time()
        return self.steps

    def consume_llm_call(self) -> int:
        """消耗一次模型调用。"""
        self.llm_calls += 1
        if self.max_llm_calls is not None and self.llm_calls > self.max_llm_calls:
            raise BudgetExceededError(
                f"已达到最大模型调用次数 {self.max_llm_calls}",
                details={"llm_calls": self.llm_calls, "max_llm_calls": self.max_llm_calls},
            )
        self._check_time()
        return self.llm_calls

    def consume_tool_call(self) -> int:
        """消耗一次工具调用。"""
        self.tool_calls += 1
        if self.max_tool_calls is not None and self.tool_calls > self.max_tool_calls:
            raise BudgetExceededError(
                f"已达到最大工具调用次数 {self.max_tool_calls}",
                details={"tool_calls": self.tool_calls, "max_tool_calls": self.max_tool_calls},
            )
        self._check_time()
        return self.tool_calls

    def consume_tokens(self, count: int) -> int:
        """累加 token 消耗。"""
        if count > 0:
            self.tokens += int(count)
        if self.max_tokens is not None and self.tokens > self.max_tokens:
            raise BudgetExceededError(
                f"已超出 token 预算 {self.max_tokens}",
                details={"tokens": self.tokens, "max_tokens": self.max_tokens},
            )
        return self.tokens

    def _check_time(self) -> None:
        if self.max_seconds is not None and self.elapsed > self.max_seconds:
            raise BudgetExceededError(
                f"运行时长超出预算 {self.max_seconds}s",
                details={"elapsed": round(self.elapsed, 3), "max_seconds": self.max_seconds},
            )

    # ---- 视图 ----
    @property
    def elapsed(self) -> float:
        """已运行秒数。"""
        return time.time() - self._started_at

    def remaining_steps(self) -> Optional[int]:
        """剩余步数；未设限时返回 ``None``。"""
        if self.max_steps is None:
            return None
        return max(0, self.max_steps - self.steps)

    def to_dict(self) -> Dict[str, Any]:
        """导出用量快照。"""
        return {
            "steps": self.steps,
            "max_steps": self.max_steps,
            "remaining_steps": self.remaining_steps(),
            "llm_calls": self.llm_calls,
            "max_llm_calls": self.max_llm_calls,
            "tool_calls": self.tool_calls,
            "max_tool_calls": self.max_tool_calls,
            "tokens": self.tokens,
            "max_tokens": self.max_tokens,
            "elapsed": round(self.elapsed, 3),
            "max_seconds": self.max_seconds,
        }
