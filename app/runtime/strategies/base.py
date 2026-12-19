"""策略基类、共享提示词装配与通用 ReAct 循环。

``react_loop`` 是运行时唯一的一处「模型 ⇄ 工具」循环实现：
``ReactStrategy`` 直接用它；``PlanExecuteStrategy`` 用它执行每一个子步骤；
``ReflexionStrategy`` 用它做自我批判。把循环收敛到一处，才能保证
预算、追踪、事件、检查点这些横切逻辑在所有策略里行为一致。
"""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional, Tuple

from ...core import get_logger
from ..context import RunContext
from ..errors import AgentRuntimeError, BudgetExceededError, MaxStepsExceededError, RunCancelledError
from ..events import EventType
from ..llm import ChatMessage, ChatModel, LLMResponse
from ..tools import ToolExecutor
from ..types import AgentResult, RunState, RuntimeConfig, StepRecord

logger = get_logger(__name__)

__all__ = ["Strategy", "build_system_prompt", "build_memory_block"]

FINALIZE_INSTRUCTION = (
    "你已达到本轮允许的最大工具调用步数。请立刻停止调用工具，"
    "仅依据上文已获得的工具结果，直接给出尽可能完整的最终回答。"
)


def build_memory_block(ctx: RunContext, query: str, top_k: int = 4) -> str:
    """把长期记忆检索结果拼成提示词片段。"""
    records = ctx.recall(query, limit=top_k)
    if not records:
        return ""
    lines = []
    for record in records:
        content = record.get("content") if isinstance(record, dict) else str(record)
        if content:
            lines.append(f"- {str(content).strip()}")
    if not lines:
        return ""
    return "## 相关历史记忆\n" + "\n".join(lines)


def build_system_prompt(config: RuntimeConfig, tools: ToolExecutor, ctx: RunContext) -> str:
    """组装系统提示词：角色 + 工具清单 + 历史记忆。"""
    sections: List[str] = [config.system_prompt.strip()]

    specs = tools.specs()
    if specs:
        catalog = "\n".join(f"- `{spec.signature()}`：{spec.description}" for spec in specs)
        sections.append("## 可用工具\n" + catalog)
    else:
        sections.append("## 可用工具\n（本次运行未挂载任何工具，请直接作答。）")

    if config.recall_memory:
        memory_block = build_memory_block(ctx, ctx.task, top_k=config.memory_top_k)
        if memory_block:
            sections.append(memory_block)

    return "\n\n".join(section for section in sections if section)


class Strategy(ABC):
    """智能体推理策略基类。"""

    name: str = "strategy"

    def __init__(self, model: ChatModel, tools: ToolExecutor, config: Optional[RuntimeConfig] = None) -> None:
        self.model = model
        self.tools = tools
        self.config = config or RuntimeConfig()
        # 由 AgentRuntime 注入；为 None 时不做检查点
        self.checkpoint_store: Optional[Any] = None

    @abstractmethod
    async def run(self, ctx: RunContext, state: Optional[RunState] = None) -> AgentResult:
        """执行一次运行；``state`` 非空时表示从检查点恢复。"""
        raise NotImplementedError

    # ------------------------------------------------------------------ #
    # 通用能力
    # ------------------------------------------------------------------ #
    def system_message(self, ctx: RunContext) -> ChatMessage:
        """构造系统消息。"""
        return ChatMessage(role="system", content=build_system_prompt(self.config, self.tools, ctx))

    def initial_messages(self, ctx: RunContext, state: Optional[RunState]) -> List[ChatMessage]:
        """构造初始消息列表（恢复时复用检查点中的历史）。"""
        if state is not None and state.messages:
            return list(state.messages)
        return [self.system_message(ctx), ChatMessage(role="user", content=ctx.task)]

    async def _save_checkpoint(self, ctx: RunContext, state: RunState) -> None:
        """保存检查点；失败不影响主流程。"""
        if self.checkpoint_store is None:
            return
        try:
            self.checkpoint_store.save(ctx.run_id, state)
            await ctx.emit(EventType.CHECKPOINT_SAVED, step=state.step, status=state.status)
        except Exception as exc:  # noqa: BLE001 - 检查点是增强项
            logger.warning(f"保存检查点失败: {exc}")

    # ------------------------------------------------------------------ #
    # 通用 ReAct 循环
    # ------------------------------------------------------------------ #
    async def call_model(
        self,
        ctx: RunContext,
        messages: List[ChatMessage],
        schemas: Optional[List[Dict[str, Any]]],
        step_index: int,
    ) -> LLMResponse:
        """调用模型，把增量文本转发为 ``LLM_DELTA`` 事件。"""
        ctx.budget.consume_llm_call()
        ctx.trace.incr("llm_calls")
        await ctx.emit(EventType.LLM_STARTED, index=step_index, model=self.model.model_name)

        delta_callback = None
        if self.config.stream:

            async def delta_callback(text: str) -> None:  # type: ignore[no-redef]
                await ctx.emit(EventType.LLM_DELTA, index=step_index, text=text)

        async with ctx.trace.span("llm", step=step_index, model=self.model.model_name) as span:
            response = await self.model.acomplete(
                messages,
                schemas,
                temperature=self.config.temperature,
                max_tokens=self.config.max_tokens,
                on_delta=delta_callback,
            )
            span.set(
                prompt_tokens=response.usage.prompt_tokens,
                completion_tokens=response.usage.completion_tokens,
                tool_calls=len(response.tool_calls),
                finish_reason=response.finish_reason,
            )

        ctx.trace.add_usage(response.usage)
        ctx.budget.consume_tokens(response.usage.total_tokens)
        await ctx.emit(
            EventType.LLM_FINISHED,
            index=step_index,
            usage=response.usage.to_dict(),
            tool_calls=len(response.tool_calls),
            finish_reason=response.finish_reason,
        )
        return response

    async def execute_tools(self, ctx: RunContext, tool_calls: List[Any], step_index: int) -> List[Any]:
        """并行执行一轮内的全部工具调用。"""
        for call in tool_calls:
            ctx.budget.consume_tool_call()
            ctx.trace.incr("tool_calls")
            await ctx.emit(
                EventType.TOOL_STARTED,
                index=step_index,
                tool=call.name,
                arguments=call.arguments,
                call_id=call.id,
            )

        async def _run(call: Any):
            async with ctx.trace.span("tool", tool=call.name, call_id=call.id) as span:
                result = await self.tools.aexecute(call.name, call.arguments, call.id)
                span.set(ok=result.ok, duration_ms=result.duration_ms)
                return result

        results = await asyncio.gather(*[_run(call) for call in tool_calls])

        for result in results:
            await ctx.emit(
                EventType.TOOL_FINISHED,
                index=step_index,
                tool=result.name,
                call_id=result.call_id,
                ok=result.ok,
                duration_ms=result.duration_ms,
                output=result.render(),
                error=result.error,
            )
        return results

    async def react_loop(
        self,
        ctx: RunContext,
        state: RunState,
        messages: List[ChatMessage],
        *,
        schemas: Optional[List[Dict[str, Any]]],
        max_steps: Optional[int] = None,
        finalize_on_exhaust: bool = True,
        label: str = "",
    ) -> Tuple[str, List[ChatMessage]]:
        """通用 ReAct 循环，返回 ``(最终文本, 消息列表)``。

        就地更新 ``state``（步数、工具调用、步骤记录）。

        Raises:
            RunCancelledError / BudgetExceededError / AgentRuntimeError
        """
        steps_used = 0
        while True:
            ctx.raise_if_cancelled()

            if max_steps is not None and steps_used >= max_steps:
                if not finalize_on_exhaust:
                    return state.final_answer, messages
                return await self._finalize(ctx, state, messages, schemas, label=label)

            try:
                ctx.budget.consume_step()
            except MaxStepsExceededError:
                if not finalize_on_exhaust:
                    return state.final_answer, messages
                return await self._finalize(ctx, state, messages, schemas, label=label)

            steps_used += 1
            step_index = state.step
            ctx.trace.incr("steps")
            await ctx.emit(EventType.STEP_STARTED, index=step_index, label=label)

            response = await self.call_model(ctx, messages, schemas, step_index)

            if response.content:
                await ctx.emit(EventType.THOUGHT, index=step_index, content=response.content, label=label)

            if not response.has_tool_calls:
                messages.append(ChatMessage(role="assistant", content=response.content))
                state.final_answer = response.content
                state.messages = messages
                await self._save_checkpoint(ctx, state)
                return response.content, messages

            messages.append(ChatMessage(role="assistant", content=response.content, tool_calls=response.tool_calls))
            results = await self.execute_tools(ctx, response.tool_calls, step_index)

            observations: List[str] = []
            for result in results:
                messages.append(result.to_message())
                state.tool_calls.append(result.to_dict())
                observations.append(f"[{result.name}] {result.render()}")

            observation = "\n".join(observations)
            await ctx.emit(EventType.OBSERVATION, index=step_index, content=observation, label=label)

            state.steps.append(
                StepRecord(
                    index=step_index,
                    thought=response.content,
                    tool_calls=[r.to_dict() for r in results],
                    observation=observation,
                )
            )
            state.step += 1
            state.messages = messages
            await self._save_checkpoint(ctx, state)

    async def _finalize(
        self,
        ctx: RunContext,
        state: RunState,
        messages: List[ChatMessage],
        schemas: Optional[List[Dict[str, Any]]],
        *,
        label: str = "",
    ) -> Tuple[str, List[ChatMessage]]:
        """步数耗尽时的收尾：禁用工具，逼出最终答案。"""
        await ctx.emit(EventType.INTERRUPT, kind="max_steps", label=label)
        messages = list(messages) + [ChatMessage(role="user", content=FINALIZE_INSTRUCTION)]
        try:
            response = await self.call_model(ctx, messages, None, state.step)
            answer = response.content or state.final_answer
        except AgentRuntimeError as exc:
            logger.warning(f"收尾调用失败，返回已有结果: {exc}")
            answer = state.final_answer
        state.final_answer = answer
        state.status = "max_steps"
        state.messages = messages
        await self._save_checkpoint(ctx, state)
        return answer, messages

    # ------------------------------------------------------------------ #
    def _finish(
        self,
        ctx: RunContext,
        state: RunState,
        *,
        status: str,
        output: str,
        error: Optional[str] = None,
    ) -> AgentResult:
        """把 ``RunState`` 收敛为 ``AgentResult``。"""
        ctx.trace.finish()
        return AgentResult(
            run_id=ctx.run_id,
            status=status,
            output=output,
            steps=list(state.steps),
            tool_calls=list(state.tool_calls),
            usage=ctx.trace.usage,
            error=error,
            duration_ms=ctx.trace.duration_ms,
            strategy=self.name,
            metadata={"budget": ctx.budget.to_dict()},
        )

    async def _guarded_run(self, ctx: RunContext, state: RunState, body) -> AgentResult:
        """把策略主体包裹进统一的异常收敛逻辑。"""
        try:
            return await body()
        except RunCancelledError as exc:
            return self._finish(ctx, state, status="cancelled", output=state.final_answer, error=str(exc))
        except BudgetExceededError as exc:
            return self._finish(ctx, state, status="budget_exceeded", output=state.final_answer, error=str(exc))
        except AgentRuntimeError as exc:
            return self._finish(ctx, state, status="failed", output=state.final_answer, error=str(exc))
        except Exception as exc:  # noqa: BLE001 - 未知异常也必须收敛为结果
            logger.exception("运行时未捕获异常")
            return self._finish(ctx, state, status="failed", output=state.final_answer, error=str(exc))
