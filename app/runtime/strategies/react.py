"""ReAct 策略：Reason + Act 交替推进。

执行范式::

    Thought -> Action(tool_calls) -> Observation -> ... -> Final Answer

循环主体复用 ``Strategy.react_loop``（见 ``base.py``），本模块只负责
「组装初始消息 + 发射运行开始事件 + 收敛结果」。
"""

from __future__ import annotations

from typing import Optional

from ..context import RunContext
from ..events import EventType
from ..strategies.base import Strategy
from ..types import AgentResult, RunState

__all__ = ["ReactStrategy"]


class ReactStrategy(Strategy):
    """Reason + Act 策略。"""

    name = "react"

    async def run(self, ctx: RunContext, state: Optional[RunState] = None) -> AgentResult:
        """执行 ReAct 循环。"""
        state = state or RunState()
        ctx.strategy = self.name
        messages = self.initial_messages(ctx, state)

        await ctx.emit(
            EventType.RUN_STARTED,
            task=ctx.task,
            strategy=self.name,
            tools=self.tools.tool_names(),
            resumed=bool(state.messages),
        )

        async def body() -> AgentResult:
            answer, _ = await self.react_loop(
                ctx,
                state,
                messages,
                schemas=self.tools.openai_schemas() or None,
            )
            status = "succeeded" if state.status != "max_steps" else "max_steps"
            return self._finish(ctx, state, status=status, output=answer)

        return await self._guarded_run(ctx, state, body)
