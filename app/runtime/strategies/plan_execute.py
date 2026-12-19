"""Plan-and-Execute 策略：先规划，再逐步执行，最后汇总。

与 ReAct 的区别在于「全局视野」：ReAct 每步都重新决策，容易在长任务里
打转；Plan-Execute 先一次性产出结构化计划，再让每一步在受限步数内用
ReAct 完成，最后统一汇总。适合「调研—分析—成文」这类多阶段任务。
"""

from __future__ import annotations

import json
import re
from typing import List, Optional, Tuple

from ...core import get_logger
from ..context import RunContext
from ..errors import AgentRuntimeError
from ..events import EventType
from ..llm import ChatMessage
from ..strategies.base import Strategy
from ..types import AgentResult, RunState

logger = get_logger(__name__)

__all__ = ["PlanExecuteStrategy"]

PLAN_PROMPT = (
    "请把下面的任务拆解为 2-6 个**可顺序执行**的子步骤，每个步骤应当是一次可独立完成的具体动作。\n"
    "只输出 JSON，不要输出任何解释文字，格式严格如下：\n"
    '{{"steps": ["第一步……", "第二步……"]}}\n\n'
    "任务：{task}"
)

SYNTHESIS_PROMPT = (
    "下面是一个任务的分步执行结果。请综合全部信息，输出一份**结构清晰、可直接交付**的最终答案。\n"
    "要求：不要复述步骤编号，不要暴露内部执行过程，直接给出结论与必要细节。\n\n"
    "原始任务：{task}\n\n"
    "各步骤结果：\n{results}"
)


class PlanExecuteStrategy(Strategy):
    """规划—执行策略。"""

    name = "plan_execute"
    max_sub_steps: int = 4

    async def run(self, ctx: RunContext, state: Optional[RunState] = None) -> AgentResult:
        """执行「规划 -> 逐步执行 -> 汇总」。"""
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
            plan = await self._make_plan(ctx, messages, state)
            await ctx.emit(EventType.PLAN_CREATED, steps=plan, count=len(plan))

            results: List[Tuple[str, str]] = []
            for index, step in enumerate(plan):
                ctx.raise_if_cancelled()
                await ctx.emit(EventType.STEP_STARTED, index=state.step, label=f"子步骤 {index + 1}/{len(plan)}")
                step_messages = self._step_messages(ctx, plan, results, step, index)
                answer, _ = await self.react_loop(
                    ctx,
                    state,
                    step_messages,
                    schemas=self.tools.openai_schemas() or None,
                    max_steps=self.max_sub_steps,
                    label=f"step_{index + 1}",
                )
                results.append((step, answer))
                await ctx.emit(
                    EventType.OBSERVATION,
                    index=state.step,
                    label=f"子步骤 {index + 1}/{len(plan)}",
                    content=answer,
                )

            final = await self._synthesize(ctx, results, state)
            state.final_answer = final
            state.status = "succeeded"
            await self._save_checkpoint(ctx, state)
            return self._finish(ctx, state, status="succeeded", output=final)

        return await self._guarded_run(ctx, state, body)

    # ------------------------------------------------------------------ #
    async def _make_plan(self, ctx: RunContext, messages: List[ChatMessage], state: RunState) -> List[str]:
        """产出结构化计划；解析失败时降级为「单步 = 原任务」。"""
        prompt = PLAN_PROMPT.format(task=ctx.task)
        plan_messages = list(messages) + [ChatMessage(role="user", content=prompt)]
        try:
            response = await self.call_model(ctx, plan_messages, None, state.step)
            steps = self._parse_plan(response.content)
            if steps:
                return steps[:6]
        except AgentRuntimeError as exc:
            logger.warning(f"规划阶段失败，降级为单步执行: {exc}")
        return [ctx.task]

    @staticmethod
    def _parse_plan(text: str) -> List[str]:
        """从模型输出里尽力抽取步骤列表。"""
        if not text:
            return []
        match = re.search(r"\{[\s\S]*\}", text)
        candidate = match.group(0) if match else text
        try:
            payload = json.loads(candidate)
            steps = payload.get("steps") if isinstance(payload, dict) else payload
            if isinstance(steps, list):
                return [str(s).strip() for s in steps if str(s).strip()]
        except (json.JSONDecodeError, AttributeError, TypeError):
            pass
        # 降级：按行解析 "- xxx" / "1. xxx"
        lines = []
        for line in text.splitlines():
            cleaned = re.sub(r"^\s*(?:[-*]|\d+[.、)])\s*", "", line).strip()
            if cleaned and len(cleaned) > 1:
                lines.append(cleaned)
        return lines[:6]

    def _step_messages(
        self,
        ctx: RunContext,
        plan: List[str],
        results: List[Tuple[str, str]],
        step: str,
        index: int,
    ) -> List[ChatMessage]:
        """为单个子步骤构造上下文。"""
        parts = [f"总任务：{ctx.task}", f"完整计划：{' → '.join(plan)}"]
        if results:
            done = "\n".join(f"- {s}：{r[:400]}" for s, r in results)
            parts.append(f"已完成的前置步骤结果：\n{done}")
        parts.append(f"现在只专注于第 {index + 1} 步：{step}\n请使用工具完成它，并给出该步骤的结论。")
        return [
            self.system_message(ctx),
            ChatMessage(role="user", content="\n\n".join(parts)),
        ]

    async def _synthesize(self, ctx: RunContext, results: List[Tuple[str, str]], state: RunState) -> str:
        """汇总各步骤结果。"""
        if not results:
            return ""
        rendered = "\n\n".join(f"### {i + 1}. {step}\n{answer}" for i, (step, answer) in enumerate(results))
        prompt = SYNTHESIS_PROMPT.format(task=ctx.task, results=rendered)
        messages = [self.system_message(ctx), ChatMessage(role="user", content=prompt)]
        try:
            response = await self.call_model(ctx, messages, None, state.step)
            return response.content or rendered
        except AgentRuntimeError as exc:
            logger.warning(f"汇总阶段失败，回退为步骤拼接: {exc}")
            return rendered
