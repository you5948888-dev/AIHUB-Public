"""Reflexion 策略：在 ReAct 之上叠加「自我批判—修订」闭环。

 论文（Shinn et al., 2023）的核心思想：一次作答往往不是
最优解，让模型以「审稿人」身份回看自己的答案、指出问题并重写，可以显著
提升事实性与完整性。这里把批判与修订都做成可观测事件（``REFLECTION``），
并把轮次纳入预算约束，避免「越改越差还停不下来」。
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, Optional

from ...core import get_logger
from ..context import RunContext
from ..errors import AgentRuntimeError
from ..events import EventType
from ..llm import ChatMessage
from ..strategies.react import ReactStrategy
from ..types import AgentResult, RunState

logger = get_logger(__name__)

__all__ = ["ReflexionStrategy"]

CRITIQUE_PROMPT = (
    "你是一名严格的质量审查员。请审查下面这份针对任务的回答，判断它是否已经可以交付。\n\n"
    "任务：{task}\n\n"
    "回答：\n{answer}\n\n"
    "请只输出 JSON，格式严格如下：\n"
    '{{"ok": true 或 false, "score": 0-10 的整数, "issues": ["问题1", "问题2"], "advice": "如何改进"}}\n'
    "若回答已完整准确，ok 为 true 且 issues 为空。"
)

REVISE_PROMPT = (
    "请根据审查意见重写这份回答。保留其中正确的部分，修复被指出的问题，输出完整的最终回答（不要输出审查意见本身）。\n\n"
    "任务：{task}\n\n"
    "原回答：\n{answer}\n\n"
    "审查意见：{advice}\n"
    "具体问题：{issues}"
)


class ReflexionStrategy(ReactStrategy):
    """带自我批判闭环的 ReAct 策略。"""

    name = "reflexion"
    max_rounds: int = 2
    # 评分低于该阈值才触发修订
    score_threshold: int = 7

    async def run(self, ctx: RunContext, state: Optional[RunState] = None) -> AgentResult:
        """先执行 ReAct，再对答案做至多 ``max_rounds`` 轮批判与修订。"""
        state = state or RunState()
        result = await super().run(ctx, state)
        if result.status not in ("succeeded", "max_steps"):
            return result

        answer = result.output
        for round_index in range(self.max_rounds):
            ctx.raise_if_cancelled()
            try:
                critique = await self._critique(ctx, answer, state)
            except AgentRuntimeError as exc:
                logger.warning(f"批判阶段失败，提前结束反思: {exc}")
                break

            await ctx.emit(
                EventType.REFLECTION,
                round=round_index + 1,
                ok=critique.get("ok", True),
                score=critique.get("score"),
                issues=critique.get("issues", []),
                advice=critique.get("advice", ""),
            )

            if critique.get("ok") or int(critique.get("score") or 10) >= self.score_threshold:
                break

            try:
                answer = await self._revise(ctx, answer, critique, state)
            except AgentRuntimeError as exc:
                logger.warning(f"修订阶段失败，保留上一版答案: {exc}")
                break

        state.final_answer = answer
        state.status = "succeeded"
        return self._finish(ctx, state, status="succeeded", output=answer)

    # ------------------------------------------------------------------ #
    async def _critique(self, ctx: RunContext, answer: str, state: RunState) -> Dict[str, Any]:
        """请求模型给出结构化审查结论。"""
        prompt = CRITIQUE_PROMPT.format(task=ctx.task, answer=answer or "（空回答）")
        messages = [self.system_message(ctx), ChatMessage(role="user", content=prompt)]
        response = await self.call_model(ctx, messages, None, state.step)
        return self._parse_critique(response.content)

    @staticmethod
    def _parse_critique(text: str) -> Dict[str, Any]:
        """解析审查 JSON；解析失败时保守地认为「通过」。"""
        if not text:
            return {"ok": True, "score": 10, "issues": [], "advice": ""}
        match = re.search(r"\{[\s\S]*\}", text)
        if not match:
            return {"ok": True, "score": 10, "issues": [], "advice": ""}
        try:
            payload = json.loads(match.group(0))
        except json.JSONDecodeError:
            return {"ok": True, "score": 10, "issues": [], "advice": ""}
        issues = payload.get("issues") or []
        if not isinstance(issues, list):
            issues = [str(issues)]
        return {
            "ok": bool(payload.get("ok", True)),
            "score": payload.get("score", 10),
            "issues": [str(i) for i in issues],
            "advice": str(payload.get("advice", "")),
        }

    async def _revise(self, ctx: RunContext, answer: str, critique: Dict[str, Any], state: RunState) -> str:
        """按审查意见重写答案。"""
        prompt = REVISE_PROMPT.format(
            task=ctx.task,
            answer=answer,
            advice=critique.get("advice", ""),
            issues="；".join(critique.get("issues", [])) or "（无）",
        )
        messages = [self.system_message(ctx), ChatMessage(role="user", content=prompt)]
        response = await self.call_model(ctx, messages, None, state.step)
        return response.content or answer
