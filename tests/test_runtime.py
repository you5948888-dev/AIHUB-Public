"""智能体运行时（app.runtime）测试。

覆盖目标：
- 事件总线 / 追踪 / 预算 / 工具适配 等基础设施；
- 三种策略（react / plan_execute / reflexion）的端到端行为；
- 检查点保存与恢复；
- SSE 事件流与 REST 接口。

全部用例使用 ``ScriptedChatModel`` 与 ``SimpleToolRegistry``，
零网络依赖、结果确定。
"""

import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from app.runtime import (  # noqa: E402
    AgentEvaluator,
    AgentRuntime,
    BudgetExceededError,
    BudgetGuard,
    ChatMessage,
    EvalCase,
    EventBus,
    EventRecorder,
    EventType,
    FileCheckpointStore,
    FunctionTool,
    InMemoryCheckpointStore,
    LLMResponse,
    MaxStepsExceededError,
    OpenAICompatibleChatModel,
    PlanExecuteStrategy,
    ReactStrategy,
    ReflexionStrategy,
    RunContext,
    RunEvent,
    RunState,
    RuntimeConfig,
    ScriptedChatModel,
    SimpleToolRegistry,
    TokenUsage,
    ToolCall,
    ToolExecutor,
    Trace,
    estimate_cost,
)
from app.runtime.checkpoint import get_default_store  # noqa: E402
from app.runtime.errors import ModelInvocationError, RunCancelledError  # noqa: E402


# --------------------------------------------------------------------------- #
# 测试夹具
# --------------------------------------------------------------------------- #
def echo_tool() -> FunctionTool:
    """回显工具。"""
    return FunctionTool(
        "echo",
        "回显输入文本",
        lambda text: f"echo:{text}",
        {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
    )


def boom_tool() -> FunctionTool:
    """永远失败的工具。"""

    def _boom(text: str = "") -> str:
        raise RuntimeError("boom")

    return FunctionTool(
        "boom",
        "总是抛错",
        _boom,
        {"type": "object", "properties": {"text": {"type": "string"}}},
    )


def make_registry() -> SimpleToolRegistry:
    """构造包含 echo / boom 的工具注册表。"""
    return SimpleToolRegistry([echo_tool(), boom_tool()])


def tool_call(name: str, arguments: dict, call_id: str = "c1") -> dict:
    """构造脚本模型可识别的工具调用指令。"""
    return {"name": name, "arguments": arguments, "id": call_id}


class KeywordModel:
    """按任务关键词返回固定答案的测试模型（用于评测器用例）。"""

    model_name = "keyword-model"

    def __init__(self, mapping: dict, default: str = "默认答案") -> None:
        self.mapping = mapping
        self.default = default
        self.calls = 0

    async def acomplete(self, messages, tools=None, *, temperature=None, max_tokens=None, on_delta=None):
        """按最后一条用户消息中的关键词作答。"""
        self.calls += 1
        task = messages[-1].content if messages else ""
        answer = self.default
        for key, value in self.mapping.items():
            if key in task:
                answer = value
                break
        if on_delta is not None:
            maybe = on_delta(answer)
            if hasattr(maybe, "__await__"):
                await maybe
        return LLMResponse(
            content=answer,
            usage=TokenUsage(prompt_tokens=8, completion_tokens=8, total_tokens=16),
            model=self.model_name,
            finish_reason="stop",
        )


# --------------------------------------------------------------------------- #
# 事件总线
# --------------------------------------------------------------------------- #
class TestEventBus:
    """事件总线。"""

    async def test_sync_and_async_subscribers(self):
        """同步与异步订阅者都会被调用，且序号单调递增。"""
        bus = EventBus()
        seen = []

        def sync_sub(event):
            seen.append(("sync", event.type))

        async def async_sub(event):
            seen.append(("async", event.type))

        bus.subscribe(sync_sub)
        bus.subscribe(async_sub)
        await bus.emit(RunEvent("a", "r", bus.next_seq()))
        await bus.emit(RunEvent("b", "r", bus.next_seq()))

        assert ("sync", "a") in seen and ("async", "a") in seen
        assert ("sync", "b") in seen and ("async", "b") in seen

    async def test_unsubscribe(self):
        """取消订阅后不再收到事件。"""
        bus = EventBus()
        recorder = EventRecorder()
        unsubscribe = bus.subscribe(recorder)
        await bus.emit(RunEvent("a", "r"))
        unsubscribe()
        await bus.emit(RunEvent("b", "r"))
        assert recorder.types() == ["a"]
        assert bus.subscriber_count == 0

    async def test_subscriber_error_is_isolated(self):
        """单个订阅者抛错不影响其它订阅者。"""
        bus = EventBus()
        recorder = EventRecorder()
        bus.subscribe(lambda e: (_ for _ in ()).throw(RuntimeError("bad")))
        bus.subscribe(recorder)
        await bus.emit(RunEvent("a", "r"))
        assert recorder.types() == ["a"]
        assert len(bus.errors) == 1


# --------------------------------------------------------------------------- #
# 追踪与成本
# --------------------------------------------------------------------------- #
class TestTracing:
    """链路追踪与成本核算。"""

    def test_token_usage_accumulates(self):
        """TokenUsage 支持累加与 API 字段解析。"""
        total = TokenUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15)
        total += TokenUsage.from_api({"prompt_tokens": 1, "completion_tokens": 2})
        assert total.prompt_tokens == 11
        assert total.completion_tokens == 7
        assert total.total_tokens == 18

    def test_estimate_cost(self):
        """已知模型按价目表计费，未知模型计 0。"""
        usage = TokenUsage(prompt_tokens=1000, completion_tokens=1000, total_tokens=2000)
        assert estimate_cost("gpt-4o", usage) > 0
        assert estimate_cost("不存在的模型", usage) == 0.0

    async def test_trace_span_and_summary(self):
        """片段计时与摘要统计正确。"""
        trace = Trace("run_x", model="gpt-4o")
        async with trace.span("llm", step=0) as span:
            span.set(note="hello")
        trace.add_usage(TokenUsage(prompt_tokens=100, completion_tokens=50, total_tokens=150))
        trace.incr("llm_calls")
        trace.finish()

        summary = trace.summary()
        assert summary["span_count"] == 1
        assert summary["usage"]["total_tokens"] == 150
        assert summary["counters"]["llm_calls"] == 1
        assert summary["cost_usd"] > 0
        assert trace.to_dict()["spans"][0]["status"] == "ok"


# --------------------------------------------------------------------------- #
# 预算护栏
# --------------------------------------------------------------------------- #
class TestBudget:
    """预算护栏。"""

    def test_max_steps(self):
        """超出步数抛 MaxStepsExceededError。"""
        guard = BudgetGuard(max_steps=1)
        guard.consume_step()
        with pytest.raises(MaxStepsExceededError):
            guard.consume_step()

    def test_max_tool_calls(self):
        """超出工具调用次数抛 BudgetExceededError。"""
        guard = BudgetGuard(max_tool_calls=1)
        guard.consume_tool_call()
        with pytest.raises(BudgetExceededError):
            guard.consume_tool_call()

    def test_max_tokens(self):
        """超出 token 预算抛 BudgetExceededError。"""
        guard = BudgetGuard(max_tokens=100)
        guard.consume_tokens(100)
        with pytest.raises(BudgetExceededError):
            guard.consume_tokens(1)

    def test_max_llm_calls(self):
        """超出模型调用次数抛 BudgetExceededError。"""
        guard = BudgetGuard(max_llm_calls=1)
        guard.consume_llm_call()
        with pytest.raises(BudgetExceededError):
            guard.consume_llm_call()

    def test_snapshot(self):
        """导出快照字段完整（含剩余步数 —— 第 119 轮把读数接进了快照）。"""
        guard = BudgetGuard(max_steps=5)
        guard.consume_step()
        snapshot = guard.to_dict()
        assert snapshot["steps"] == 1
        assert snapshot["max_steps"] == 5
        assert snapshot["remaining_steps"] == 4
        assert guard.remaining_steps() == 4

    def test_remaining_steps_is_exported_not_just_computed(self):
        """``remaining_steps`` 必须真的出现在对外快照里。

        修之前它算得出来却没人调：``to_dict`` 不含它，运行元数据里看不到
        「还剩几步」。只断 ``remaining_steps()`` 的返回值，测的是算术而不是接线。
        """
        snapshot = BudgetGuard(max_steps=3).to_dict()
        assert "remaining_steps" in snapshot, "剩余步数又退回「算得出来、看不到」"
        assert snapshot["remaining_steps"] == 3


# --------------------------------------------------------------------------- #
# 工具适配
# --------------------------------------------------------------------------- #
class TestToolExecutor:
    """运行时工具执行器。"""

    def test_execute_ok(self):
        """成功执行并返回结构化结果。"""
        executor = ToolExecutor(make_registry())
        result = executor.execute("echo", {"text": "hi"})
        assert result.ok and result.output == "echo:hi"
        assert result.duration_ms >= 0

    def test_execute_failure_is_captured(self):
        """工具异常被收敛为 ok=False，而不是抛出。"""
        executor = ToolExecutor(make_registry())
        result = executor.execute("boom", {})
        assert not result.ok
        assert "boom" in result.error

    def test_allow_list(self):
        """白名单之外的工具不可见、不可执行。"""
        executor = ToolExecutor(make_registry(), allow=["echo"])
        assert executor.tool_names() == ["echo"]
        result = executor.execute("boom", {})
        assert not result.ok and "可达范围" in result.error

    def test_deny_list(self):
        """黑名单优先级高于白名单。"""
        executor = ToolExecutor(make_registry(), deny=["boom"])
        assert "boom" not in executor.tool_names()

    def test_output_truncation(self):
        """超长输出被截断。"""
        registry = SimpleToolRegistry([FunctionTool("long", "长输出", lambda: "x" * 100)])
        executor = ToolExecutor(registry, max_output_chars=10)
        result = executor.execute("long", {})
        assert result.truncated and len(result.output) < 100

    def test_result_to_message(self):
        """ToolResult 能转换为回灌模型的 tool 消息。"""
        executor = ToolExecutor(make_registry())
        result = executor.execute("echo", {"text": "hi"}, call_id="call_1")
        message = result.to_message()
        assert message.role == "tool"
        assert message.tool_call_id == "call_1"
        assert "echo:hi" in message.content

    def test_schemas_shape(self):
        """工具 schema 符合 OpenAI 结构。"""
        executor = ToolExecutor(make_registry())
        schema = executor.openai_schemas()[0]
        assert schema["type"] == "function"
        assert schema["function"]["name"] in ("echo", "boom")


# --------------------------------------------------------------------------- #
# 模型数据对象
# --------------------------------------------------------------------------- #
class TestModelTypes:
    """模型消息与工具调用数据结构。"""

    def test_tool_call_from_openai_invalid_arguments(self):
        """非法参数 JSON 降级为空字典而不是崩溃。"""
        call = ToolCall.from_openai({"id": "1", "function": {"name": "x", "arguments": "{not json"}})
        assert call.name == "x"
        assert call.arguments == {}

    def test_tool_call_roundtrip(self):
        """ToolCall 序列化后能还原。"""
        call = ToolCall(name="echo", arguments={"text": "a"}, id="c9")
        restored = ToolCall.from_openai(call.to_openai())
        assert restored.name == "echo"
        assert restored.arguments == {"text": "a"}
        assert restored.id == "c9"

    def test_chat_message_roundtrip(self):
        """ChatMessage 能往返序列化。"""
        message = ChatMessage(role="assistant", content="hi", tool_calls=[ToolCall("echo", {"text": "a"}, "c1")])
        restored = ChatMessage.from_dict(message.to_dict())
        assert restored.role == "assistant"
        assert restored.tool_calls[0].name == "echo"

    def test_openai_compatible_requires_base(self):
        """缺少 base 时构造即失败。"""
        with pytest.raises(ModelInvocationError):
            OpenAICompatibleChatModel(base="", model="m")


# --------------------------------------------------------------------------- #
# 模型错误处理（回归）
# --------------------------------------------------------------------------- #
class TestModelErrorHandling:
    """模型调用失败的收敛行为。

    回归背景：流式响应在 ``raise_for_status`` 时 body 尚未读取，
    早期实现直接访问 ``exc.response.text`` 会抛 ``httpx.ResponseNotRead``，
    把本应优雅收敛的 ``ModelInvocationError`` 变成未捕获异常。
    """

    async def test_streaming_http_error_becomes_model_invocation_error(self):
        """流式 4xx 必须收敛为 ModelInvocationError，且能取到响应体。"""
        import httpx

        def handler(request):  # noqa: ANN001
            return httpx.Response(404, json={"error": "not found"}, request=request)

        model = OpenAICompatibleChatModel(
            base="http://example.invalid/v1",
            model="test-model",
            api_key="k",
            transport=httpx.MockTransport(handler),
        )
        deltas: list[str] = []
        with pytest.raises(ModelInvocationError) as excinfo:
            await model.acomplete(
                [ChatMessage(role="user", content="hi")],
                on_delta=lambda t: deltas.append(t),
            )
        message = str(excinfo.value)
        assert "404" in message
        assert excinfo.value.details.get("status") == 404
        assert deltas == []

    async def test_non_streaming_http_error_becomes_model_invocation_error(self):
        """非流式 4xx 同样收敛为 ModelInvocationError。"""
        import httpx

        def handler(request):  # noqa: ANN001
            return httpx.Response(500, text="boom", request=request)

        model = OpenAICompatibleChatModel(
            base="http://example.invalid/v1",
            model="test-model",
            api_key="k",
            transport=httpx.MockTransport(handler),
        )
        with pytest.raises(ModelInvocationError) as excinfo:
            await model.acomplete([ChatMessage(role="user", content="hi")])
        assert excinfo.value.details.get("status") == 500

    async def test_streaming_error_body_is_best_effort(self):
        """响应体不可读时退化为空串，绝不因诊断信息而再次抛异常。"""
        import httpx

        class BrokenResponse:
            is_stream_consumed = False
            status_code = 418

            async def aread(self):  # noqa: ANN202
                raise RuntimeError("cannot read")

        class FakeError(httpx.HTTPStatusError):
            pass

        response = httpx.Response(418, request=httpx.Request("POST", "http://x/v1"))

        exc = FakeError("teapot", request=response.request, response=response)
        # 直接调用静态兜底方法，模拟 body 不可用
        body = await OpenAICompatibleChatModel._safe_error_body(exc)
        assert isinstance(body, str)


# --------------------------------------------------------------------------- #
# ReAct 策略
# --------------------------------------------------------------------------- #
class TestReactStrategy:
    """ReAct 策略端到端。"""

    async def test_tool_call_then_answer(self):
        """先调用工具、再给出最终答案，事件与用量完整。"""
        model = ScriptedChatModel(
            [
                {"tool_calls": [tool_call("echo", {"text": "hi"})]},
                "最终答案：hi",
            ]
        )
        runtime = AgentRuntime(model=model, tools=ToolExecutor(make_registry()))
        result = await runtime.arun("测试任务")

        assert result.status == "succeeded"
        assert result.output == "最终答案：hi"
        assert len(result.tool_calls) == 1
        assert result.tool_calls[0]["ok"] is True
        assert result.usage.total_tokens > 0

        record = runtime.registry.get(result.run_id)
        types = [e.type for e in record.events]
        assert EventType.RUN_STARTED.value in types
        assert EventType.TOOL_STARTED.value in types
        assert EventType.TOOL_FINISHED.value in types
        assert types[-1] == EventType.RUN_FINISHED.value

    async def test_parallel_tool_calls(self):
        """一轮内的多个工具调用全部被执行。"""
        model = ScriptedChatModel(
            [
                {
                    "tool_calls": [
                        tool_call("echo", {"text": "a"}, "c1"),
                        tool_call("echo", {"text": "b"}, "c2"),
                    ]
                },
                "完成",
            ]
        )
        runtime = AgentRuntime(model=model, tools=ToolExecutor(make_registry()))
        result = await runtime.arun("并行任务")
        assert len(result.tool_calls) == 2
        assert {c["output"] for c in result.tool_calls} == {"echo:a", "echo:b"}

    async def test_max_steps_triggers_finalize(self):
        """步数耗尽时进入收尾阶段并返回答案。"""
        model = ScriptedChatModel(
            [
                {"tool_calls": [tool_call("echo", {"text": "1"})]},
                {"tool_calls": [tool_call("echo", {"text": "2"})]},
                "收尾答案",
            ]
        )
        runtime = AgentRuntime(model=model, tools=ToolExecutor(make_registry()))
        result = await runtime.arun("长任务", budget=BudgetGuard(max_steps=2))
        assert result.status == "max_steps"
        assert result.output == "收尾答案"

    async def test_failed_tool_does_not_break_loop(self):
        """工具失败会被回灌给模型，循环继续。"""
        model = ScriptedChatModel(
            [
                {"tool_calls": [tool_call("boom", {})]},
                "已根据失败信息作答",
            ]
        )
        runtime = AgentRuntime(model=model, tools=ToolExecutor(make_registry()))
        result = await runtime.arun("失败工具任务")
        assert result.status == "succeeded"
        assert result.tool_calls[0]["ok"] is False
        assert "boom" in result.tool_calls[0]["error"]

    async def test_no_tools_still_answers(self):
        """未挂载工具时仍能直接作答。"""
        runtime = AgentRuntime(model=ScriptedChatModel(["直接回答"]), tools=ToolExecutor(SimpleToolRegistry()))
        result = await runtime.arun("简单问题")
        assert result.status == "succeeded"
        assert result.output == "直接回答"

    async def test_cancelled_context(self):
        """预先取消的上下文会得到 cancelled 状态。"""
        ctx = RunContext(task="任务", bus=EventBus(), trace=Trace("r1"))
        ctx.cancel("测试取消")
        strategy = ReactStrategy(ScriptedChatModel(["不应被调用"]), ToolExecutor(make_registry()))
        result = await strategy.run(ctx)
        assert result.status == "cancelled"


# --------------------------------------------------------------------------- #
# Plan-Execute / Reflexion
# --------------------------------------------------------------------------- #
class TestOtherStrategies:
    """规划执行与反思策略。"""

    async def test_plan_execute(self):
        """规划 -> 执行各步 -> 汇总。"""
        model = ScriptedChatModel(
            [
                '{"steps": ["步骤A", "步骤B"]}',
                "步骤A的结果",
                "步骤B的结果",
                "最终汇总报告",
            ]
        )
        runtime = AgentRuntime(
            model=model,
            tools=ToolExecutor(make_registry()),
            strategy="plan_execute",
            config=RuntimeConfig(stream=False),
        )
        result = await runtime.arun("复杂调研任务")
        assert result.status == "succeeded"
        assert result.output == "最终汇总报告"

        record = runtime.registry.get(result.run_id)
        plan_events = [e for e in record.events if e.type == EventType.PLAN_CREATED.value]
        assert plan_events and plan_events[0].data["count"] == 2

    async def test_plan_execute_degrades_on_bad_plan(self):
        """计划解析失败时降级为单步执行，不崩溃。"""
        model = ScriptedChatModel(["这不是 JSON", "单步结果", "汇总结果"])
        runtime = AgentRuntime(
            model=model,
            tools=ToolExecutor(make_registry()),
            strategy="plan_execute",
            config=RuntimeConfig(stream=False),
        )
        result = await runtime.arun("任务")
        assert result.status == "succeeded"
        assert result.output

    async def test_reflexion_revises(self):
        """批判不通过时触发修订。"""
        model = ScriptedChatModel(
            [
                "初稿答案",
                '{"ok": false, "score": 4, "issues": ["太简略"], "advice": "补充细节"}',
                "修订后的答案",
            ]
        )
        runtime = AgentRuntime(
            model=model,
            tools=ToolExecutor(make_registry()),
            strategy="reflexion",
            config=RuntimeConfig(stream=False),
        )
        result = await runtime.arun("写一段说明")
        assert result.output == "修订后的答案"
        record = runtime.registry.get(result.run_id)
        assert any(e.type == EventType.REFLECTION.value for e in record.events)

    async def test_reflexion_accepts_good_answer(self):
        """批判通过时不再修订。"""
        model = ScriptedChatModel(
            [
                "已足够好的答案",
                '{"ok": true, "score": 9, "issues": [], "advice": ""}',
            ]
        )
        runtime = AgentRuntime(
            model=model,
            tools=ToolExecutor(make_registry()),
            strategy="reflexion",
            config=RuntimeConfig(stream=False),
        )
        result = await runtime.arun("任务")
        assert result.output == "已足够好的答案"

    async def test_unknown_strategy_falls_back_to_react(self):
        """未知策略名回退为 react。"""
        runtime = AgentRuntime(model=ScriptedChatModel(["x"]), strategy="不存在的策略")
        assert runtime.strategy_name == "react"


# --------------------------------------------------------------------------- #
# 检查点
# --------------------------------------------------------------------------- #
class TestCheckpoint:
    """检查点存储与恢复。"""

    async def test_in_memory_store_roundtrip(self):
        """内存存储可写入并读回。"""
        store = InMemoryCheckpointStore()
        state = RunState(messages=[ChatMessage("user", "hi")], step=3)
        store.save("r1", state)
        loaded = store.load("r1")
        assert loaded is not None and loaded.step == 3
        assert store.exists("r1")
        assert store.delete("r1") is True
        assert store.load("r1") is None

    async def test_in_memory_eviction(self):
        """超出容量时淘汰最旧条目。

        第 116 轮 W39 删掉了 ``store.list_runs()``（运行列表的出口是
        ``runtime.registry.list()``，检查点存储再开一个是第二个出口），
        淘汰顺序改用 ``exists()`` 逐个探 —— 断言的是同一件事，且不依赖被删的方法。
        """
        store = InMemoryCheckpointStore(max_entries=2)
        for i in range(3):
            store.save(f"r{i}", RunState())

        assert store.exists("r0") is False
        assert store.exists("r1") and store.exists("r2")

    async def test_file_store_roundtrip(self, tmp_path):
        """文件存储可落盘并读回。"""
        store = FileCheckpointStore(str(tmp_path / "ckpt"))
        store.save("r1", RunState(messages=[ChatMessage("user", "hi")], step=2))
        assert store.load("r1").step == 2
        assert store.exists("r1") is True
        assert store.delete("r1") is True

    async def test_runtime_saves_and_resumes(self, tmp_path):
        """运行后检查点存在，且可据此恢复。"""
        store = InMemoryCheckpointStore()
        model = ScriptedChatModel([{"tool_calls": [tool_call("echo", {"text": "hi"})]}, "答案"])
        runtime = AgentRuntime(model=model, tools=ToolExecutor(make_registry()), checkpoint_store=store)
        result = await runtime.arun("任务", run_id="resume_demo")

        state = store.load("resume_demo")
        assert state is not None and state.step >= 1
        assert state.messages

        resume_runtime = AgentRuntime(
            model=ScriptedChatModel(["恢复后的答案"]),
            tools=ToolExecutor(make_registry()),
            checkpoint_store=store,
        )
        resumed = await resume_runtime.aresume("resume_demo")
        assert resumed.status == "succeeded"
        assert resumed.output == "恢复后的答案"

    async def test_resume_missing_checkpoint(self):
        """无检查点时恢复抛错。"""
        runtime = AgentRuntime(model=ScriptedChatModel(["x"]), checkpoint_store=InMemoryCheckpointStore())
        from app.runtime import AgentRuntimeError

        with pytest.raises(AgentRuntimeError):
            await runtime.aresume("不存在")

    def test_default_store_singleton(self):
        """默认存储为进程级单例。"""
        assert get_default_store() is get_default_store()


# --------------------------------------------------------------------------- #
# 流式与登记表
# --------------------------------------------------------------------------- #
class TestStreamingAndRegistry:
    """事件流与运行登记。"""

    async def test_astream_yields_terminal_event(self):
        """流式产出以 run_finished 结束。"""
        runtime = AgentRuntime(model=ScriptedChatModel(["流式答案"]), tools=ToolExecutor(make_registry()))
        events = [event async for event in runtime.astream("任务")]
        assert events[0].type == EventType.RUN_STARTED.value
        assert events[-1].type == EventType.RUN_FINISHED.value
        assert [e.seq for e in events] == list(range(len(events)))

    async def test_astream_emits_llm_delta(self):
        """开启 stream 时产出 LLM_DELTA 事件。"""
        runtime = AgentRuntime(
            model=ScriptedChatModel(["分段答案"]),
            tools=ToolExecutor(make_registry()),
            config=RuntimeConfig(stream=True),
        )
        events = [event async for event in runtime.astream("任务")]
        assert any(e.type == EventType.LLM_DELTA.value for e in events)

    async def test_registry_eviction(self):
        """登记表按 FIFO 淘汰。"""
        from app.runtime.agent import RunRegistry

        registry = RunRegistry(max_entries=2)
        for i in range(3):
            ctx = RunContext(task=f"t{i}", run_id=f"r{i}", bus=EventBus(), trace=Trace(f"r{i}"))
            registry.start(ctx)
        assert len(registry.list()) == 2

    def test_describe(self):
        """describe 返回运行时能力。"""
        runtime = AgentRuntime(model=ScriptedChatModel(["x"]), tools=ToolExecutor(make_registry()))
        info = runtime.describe()
        assert info["strategy"] == "react"
        assert "react" in info["available_strategies"]
        assert "echo" in info["tools"]


# --------------------------------------------------------------------------- #
# 评测
# --------------------------------------------------------------------------- #
class TestEvaluation:
    """智能体评测器。"""

    @staticmethod
    def _factory(strategy):
        """每个用例一个独立运行时（关键词模型，零网络）。"""
        return AgentRuntime(
            model=KeywordModel({"日期": "今天是 2026-09-11", "学分": "毕业需 160 学分"}),
            tools=ToolExecutor(SimpleToolRegistry()),
            strategy=strategy or "react",
            config=RuntimeConfig(stream=False),
        )

    async def test_evaluate_scores_dimensions(self):
        """按维度打分并汇总统计。"""
        cases = [
            EvalCase(id="c1", task="今天的日期是？", expected="2026-09-11"),
            EvalCase(id="c2", task="毕业需要多少学分？", expected="160 学分"),
            EvalCase(id="c3", task="无关问题", expected="不存在的答案"),
        ]
        evaluator = AgentEvaluator(self._factory, concurrency=2)
        report = await evaluator.evaluate(cases)

        assert report.total == 3
        assert report.passed == 2
        assert report.pass_rate == pytest.approx(0.6667, abs=0.001)
        assert report.checks_summary["answer"] == 2
        assert report.avg_tokens > 0
        assert report.avg_duration_ms >= 0

        failed = [r for r in report.results if not r.passed]
        assert len(failed) == 1
        assert failed[0].failed_checks == ["answer"]

    async def test_answer_matching_ignores_space(self):
        """答案匹配忽略空白差异。"""
        case = EvalCase(id="c1", task="日期", expected="今天是2026-09-11")
        evaluator = AgentEvaluator(self._factory)
        result = await evaluator.evaluate_case(case)
        assert result.checks["answer"] is True

    async def test_regex_matching(self):
        """正则匹配维度。"""
        case = EvalCase(id="c1", task="日期", expected_regex=r"20\d{2}-\d{2}-\d{2}")
        evaluator = AgentEvaluator(self._factory)
        result = await evaluator.evaluate_case(case)
        assert result.passed

    async def test_tool_expectation_passes(self):
        """期望工具被调用则通过。"""

        def factory(strategy):
            model = ScriptedChatModel([{"tool_calls": [tool_call("echo", {"text": "x"})]}, "完成"])
            return AgentRuntime(
                model=model,
                tools=ToolExecutor(make_registry()),
                config=RuntimeConfig(stream=False),
            )

        case = EvalCase(id="t1", task="调用工具", expected="完成", expected_tools=["echo"])
        result = await AgentEvaluator(factory).evaluate_case(case)
        assert result.passed
        assert result.tools_used == ["echo"]

    async def test_tool_expectation_fails(self):
        """期望工具未被调用则 tools 维度不通过。"""

        def factory(strategy):
            return AgentRuntime(
                model=KeywordModel({}, default="没有调用工具"),
                tools=ToolExecutor(make_registry()),
                config=RuntimeConfig(stream=False),
            )

        case = EvalCase(id="t1", task="任务", expected="工具", expected_tools=["echo"])
        result = await AgentEvaluator(factory).evaluate_case(case)
        assert result.passed is False
        assert result.checks["tools"] is False

    async def test_step_budget_check(self):
        """步数超出上限时 steps 维度不通过。"""

        def factory(strategy):
            model = ScriptedChatModel(
                [
                    {"tool_calls": [tool_call("echo", {"text": "1"}, "c1")]},
                    {"tool_calls": [tool_call("echo", {"text": "2"}, "c2")]},
                    "完成",
                ]
            )
            return AgentRuntime(
                model=model,
                tools=ToolExecutor(make_registry()),
                config=RuntimeConfig(stream=False),
            )

        case = EvalCase(id="s1", task="两步任务", max_steps=1)
        result = await AgentEvaluator(factory).evaluate_case(case)
        assert result.steps == 2
        assert result.checks["steps"] is False

    async def test_compare_strategies(self):
        """多策略横向对比。"""
        cases = [EvalCase(id="c1", task="日期", expected="2026-09-11")]
        evaluator = AgentEvaluator(self._factory)
        reports = await evaluator.compare(cases, ["react", "plan_execute"])
        assert set(reports) == {"react", "plan_execute"}
        assert reports["react"].passed == 1

    async def test_empty_cases(self):
        """空用例集返回空报告而不是崩溃。"""
        report = await AgentEvaluator(self._factory).evaluate([])
        assert report.total == 0
        assert report.pass_rate == 0.0

    def test_eval_case_from_dict_defaults(self):
        """缺少 id 时以任务前缀兜底。"""
        case = EvalCase.from_dict({"task": "这是一个很长很长的任务描述"})
        assert case.id == "这是一个很长很长的任务描述"[:24]


# --------------------------------------------------------------------------- #
# REST / SSE 接口
# --------------------------------------------------------------------------- #
@pytest.fixture(scope="class")
def client(tmp_path_factory):
    """提供注入脚本模型后的测试客户端（类级共享）。"""
    import os

    db_path = tmp_path_factory.mktemp("runtime_api_db") / "test_runtime.db"
    old_url = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = f"sqlite:///{db_path.as_posix()}"

    from fastapi.testclient import TestClient

    from app.api import runtime_api
    from app.main import app

    runtime_api.set_runtime(
        AgentRuntime(
            model=ScriptedChatModel(
                [
                    {"tool_calls": [tool_call("echo", {"text": "hi"})]},
                    "接口答案",
                    '{"steps": ["s1"]}',
                    "步骤结果",
                    "汇总",
                ]
            ),
            tools=ToolExecutor(make_registry()),
            config=RuntimeConfig(stream=True),
            checkpoint_store=InMemoryCheckpointStore(),
        )
    )

    with TestClient(app) as client:
        yield client

    runtime_api.set_runtime(None)  # type: ignore[arg-type]
    if old_url is None:
        os.environ.pop("DATABASE_URL", None)
    else:
        os.environ["DATABASE_URL"] = old_url


class TestRuntimeAPI:
    """运行时 HTTP 接口。"""

    def test_info(self, client):
        """能力自省接口。"""
        resp = client.get("/api/runtime/info")
        assert resp.status_code == 200
        assert resp.json()["strategy"] == "react"

    def test_strategies(self, client):
        """策略列表接口。"""
        resp = client.get("/api/runtime/strategies")
        assert resp.status_code == 200
        names = {s["name"] for s in resp.json()["strategies"]}
        assert {"react", "plan_execute", "reflexion"} <= names

    def test_run(self, client):
        """一次性执行接口。"""
        resp = client.post("/api/runtime/run", json={"task": "测试任务"})
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "succeeded"
        assert body["output"] == "接口答案"

    def test_run_with_allow_tools(self, client):
        """工具白名单生效。"""
        resp = client.post("/api/runtime/run", json={"task": "任务", "allow_tools": ["echo"]})
        assert resp.status_code == 200

    def test_get_run_and_trace(self, client):
        """运行详情与追踪接口。"""
        run_id = client.post("/api/runtime/run", json={"task": "任务"}).json()["run_id"]
        detail = client.get(f"/api/runtime/runs/{run_id}")
        assert detail.status_code == 200
        assert detail.json()["run_id"] == run_id

        trace = client.get(f"/api/runtime/runs/{run_id}/trace")
        assert trace.status_code == 200
        assert "spans" in trace.json()

        events = client.get(f"/api/runtime/runs/{run_id}/events")
        assert events.status_code == 200
        assert events.json()["count"] > 0

    def test_get_run_not_found(self, client):
        """不存在的运行返回 404。"""
        assert client.get("/api/runtime/runs/nope").status_code == 404

    def test_list_runs(self, client):
        """运行列表接口。"""
        client.post("/api/runtime/run", json={"task": "任务"})
        resp = client.get("/api/runtime/runs")
        assert resp.status_code == 200
        assert resp.json()["total"] >= 1

    def test_stream(self, client):
        """SSE 接口返回完整事件序列。"""
        resp = client.post("/api/runtime/stream", json={"task": "流式任务"})
        assert resp.status_code == 200
        assert "event: run_started" in resp.text
        assert "event: run_finished" in resp.text

    def test_cancel_unknown_run(self, client):
        """取消不存在的运行返回 cancelled=False。"""
        resp = client.post("/api/runtime/runs/nope/cancel")
        assert resp.status_code == 200
        assert resp.json()["cancelled"] is False

    def test_evaluate_single_strategy(self, client):
        """评测接口（单策略）。"""
        resp = client.post(
            "/api/runtime/evaluate",
            json={"cases": [{"id": "c1", "task": "任务", "expected": "汇总"}]},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["mode"] == "single"
        assert body["total"] == 1

    def test_evaluate_compare_strategies(self, client):
        """评测接口（多策略对比）。"""
        resp = client.post(
            "/api/runtime/evaluate",
            json={
                "cases": [{"id": "c1", "task": "任务"}],
                "strategies": ["react", "plan_execute"],
                "include_results": False,
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["mode"] == "compare"
        assert set(body["reports"]) == {"react", "plan_execute"}


# --------------------------------------------------------------------------- #
# 第 114 轮 W4：默认运行时不许挂「跨用户共享记忆」这个没人读的旋钮
# --------------------------------------------------------------------------- #
class TestDefaultRuntimeHasNoMemoryKnob:
    def test_use_memory_parameter_is_gone(self):
        """`use_memory` 是**收下不读**的死旋钮，且真读它会串号。

        实测 3 个调用点（`app/api/runtime_api.py:50`、`app/runtime/agent.py:471`、
        `tests/test_api.py:54`）全部走默认值 —— 界面/文档里那句「可启用记忆」
        从来没有链路支撑。而 `get_memory_manager()` 不带参数时落在
        `"None_None"` 这个 key 上，等于给进程级运行时单例挂一个**跨用户**记忆桶。
        """
        import inspect

        from app.runtime import build_default_runtime

        params = inspect.signature(build_default_runtime).parameters
        assert "use_memory" not in params, f"死旋钮又回来了：{list(params)}"

    def test_default_runtime_memory_is_null(self):
        """默认运行时必须是空记忆 —— 记忆只在带身份的地方读写。"""
        from app.runtime import build_default_runtime
        from app.runtime.context import NullMemory

        assert isinstance(build_default_runtime(strategy="react").memory, NullMemory)

    def test_no_caller_passes_it(self):
        """三个调用点里不许再出现 `use_memory=`（写了也不会有人读）。

        查的是**传参形态**而不是标识符 —— `agent.py` 自己的 docstring 里
        要留着这段「为什么删掉」的说明，按标识符查会把解释也判成缺陷。
        """
        repo = Path(__file__).parent.parent
        for rel in ("app/api/runtime_api.py", "app/runtime/agent.py", "tests/test_api.py"):
            src = (repo / rel).read_text(encoding="utf-8")
            assert "use_memory=" not in src, f"{rel} 又在传这个旋钮"

    def test_memory_scoping_lives_on_the_api_side(self):
        """记忆的作用域仍由 `advanced_api` 按 user/conversation 提供（那句说明得是真的）。"""
        repo = Path(__file__).parent.parent
        src = (repo / "app/api/advanced_api.py").read_text(encoding="utf-8")
        assert "get_memory_manager(" in src, "记忆读写入口没了，说明成了假话"
        assert "user_id" in src and "conversation_id" in src, "记忆不再按身份取用"

# --------------------------------------------------------------------------- #
# 第 119 轮：恢复能力接入口，其余读侧零消费面删除
# --------------------------------------------------------------------------- #
class TestResumeIsWiredAndAbsentSurfaceStaysDeleted:
    """W36 裁定：``aresume`` 接出 HTTP 入口；没有消费者的读侧面删除（D27）。

    修之前 ``aresume`` 只有测试在调，检查点在生产里**只写不读**；
    而 ``remember`` / ``snapshot`` / ``of_type`` 连测试都没人用。
    """

    def test_context_remember_and_snapshot_are_gone(self):
        assert not hasattr(RunContext, "remember"), "写记忆入口又回来了：没有消费者"
        assert not hasattr(RunContext, "snapshot"), "上下文快照又回来了：没有消费者"

    def test_recorder_of_type_is_gone(self):
        assert not hasattr(EventRecorder, "of_type"), "按类型查事件又回来了：事件页走全量"

    def test_eval_report_markdown_is_gone(self):
        """``to_markdown`` 唯一的「消费者」是 ``multimodal`` 里 ``df.to_markdown()`` 的同名误判。

        表格处理器删除后它当场变成零消费（评测页读的是 ``to_dict()``），随 W36 一并删除。
        """
        from app.runtime.evaluation import EvalReport

        assert not hasattr(EvalReport, "to_markdown"), "to_markdown 又回来了：评测页读的是 to_dict()"

    def test_resume_unknown_run_returns_404(self, client):
        resp = client.post("/api/runtime/runs/no_such_run/resume")
        assert resp.status_code == 404, "没有检查点时不许假装恢复成功"

    def test_resume_runs_from_checkpoint(self, client):
        from app.api import runtime_api

        store = InMemoryCheckpointStore()
        store.save("api_resume", RunState(messages=[ChatMessage("user", "继续")], step=1))
        runtime = AgentRuntime(
            model=ScriptedChatModel(["恢复后的答案"]),
            tools=ToolExecutor(make_registry()),
            checkpoint_store=store,
        )
        previous = runtime_api.get_runtime()
        runtime_api.set_runtime(runtime)
        try:
            resp = client.post("/api/runtime/runs/api_resume/resume")
        finally:
            runtime_api.set_runtime(previous)
        assert resp.status_code == 200
        body = resp.json()
        assert body["run_id"] == "api_resume"
        assert body["output"] == "恢复后的答案"
        assert body["status"] == "succeeded"

    def test_resume_honours_step_budget_override(self, client):
        """请求里的 ``max_steps`` 必须真的作用到恢复后的运行（不是收下不用）。"""
        from app.api import runtime_api

        store = InMemoryCheckpointStore()
        store.save("api_budget", RunState(messages=[ChatMessage("user", "继续")], step=0))
        model = ScriptedChatModel([
            {"tool_calls": [tool_call("echo", {"text": "1"})]},
            "收尾答案",
        ])
        runtime = AgentRuntime(
            model=model,
            tools=ToolExecutor(make_registry()),
            checkpoint_store=store,
        )
        previous = runtime_api.get_runtime()
        runtime_api.set_runtime(runtime)
        try:
            resp = client.post("/api/runtime/runs/api_budget/resume", json={"max_steps": 1})
        finally:
            runtime_api.set_runtime(previous)
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "max_steps", "max_steps=1 必须截断第二步；默认预算下会跑成 succeeded"
        assert body["output"] == "收尾答案"


# --------------------------------------------------------------------------- #
# 第 134 轮（W72）：取消 / 恢复跨进程可见
# --------------------------------------------------------------------------- #
class _BlockingEchoModel:
    """第一次调用阻塞到外部放行，随后发一个工具调用；第二次返回收尾答案。"""

    model_name = "blocking"

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.calls = 0

    async def acomplete(self, messages, tools=None, *, temperature=None, max_tokens=None, on_delta=None):
        self.calls += 1
        if self.calls == 1:
            self.started.set()
            await asyncio.sleep(0.5)
            return LLMResponse(
                content="",
                tool_calls=[ToolCall(name="echo", arguments={"text": "hi"}, id="c1")],
                usage=TokenUsage(prompt_tokens=1, completion_tokens=1, total_tokens=2),
                model=self.model_name,
                finish_reason="tool_calls",
            )
        return LLMResponse(content="不该走到这一步", model=self.model_name, finish_reason="stop")


class TestCrossProcessRuntimeControls:
    def test_derived_runtime_shares_the_active_registry(self):
        """派生运行时与单例必须共用同一份活跃登记。"""
        from app.api import runtime_api
        from app.api.runtime_api import RuntimeRunRequest

        base = AgentRuntime(model=ScriptedChatModel(["x"]), tools=ToolExecutor(make_registry()))
        previous = runtime_api.get_runtime()
        runtime_api.set_runtime(base)
        try:
            derived = runtime_api._build_runtime_for(RuntimeRunRequest(task="t", run_id="shared-active"))
            assert derived.active is base.active, "派生运行时各持一份字典，取消接口永远查不到运行"
        finally:
            runtime_api.set_runtime(previous)

    async def test_cancel_reaches_a_locally_running_run(self):
        """本副本的取消必须真的停住运行（此前生产路径恒回「运行不存在」）。"""
        from app.api import runtime_api
        from app.api.runtime_api import RuntimeRunRequest

        model = _BlockingEchoModel()
        base = AgentRuntime(model=model, tools=ToolExecutor(make_registry()))
        previous = runtime_api.get_runtime()
        runtime_api.set_runtime(base)
        try:
            derived = runtime_api._build_runtime_for(RuntimeRunRequest(task="t", run_id="cancel-live"))
            task = asyncio.create_task(derived.arun("t", run_id="cancel-live"))
            await asyncio.wait_for(model.started.wait(), timeout=5)
            resp = runtime_api.cancel_run("cancel-live", user=None)
            assert resp["cancelled"] is True and resp["scope"] == "local", resp
            result = await asyncio.wait_for(task, timeout=10)
        finally:
            runtime_api.set_runtime(previous)
        assert result.status == "cancelled", "取消只改了返回值，运行仍在继续"

    async def test_a_shared_marker_reaches_a_running_local_run(self, tmp_path, monkeypatch):
        """执行进程自己读共享标记 —— 不经过本进程的取消接口。"""
        from app.api import runtime_api
        from app.api.runtime_api import RuntimeRunRequest
        from app.runtime.run_signals import cancel_requested_reason, request_cancel

        monkeypatch.setenv("AF_RUNTIME_CANCEL_DIR", str(tmp_path / "cancels"))
        model = _BlockingEchoModel()
        base = AgentRuntime(model=model, tools=ToolExecutor(make_registry()))
        previous = runtime_api.get_runtime()
        runtime_api.set_runtime(base)
        try:
            derived = runtime_api._build_runtime_for(RuntimeRunRequest(task="t", run_id="remote-cancel"))
            task = asyncio.create_task(derived.arun("t", run_id="remote-cancel"))
            await asyncio.wait_for(model.started.wait(), timeout=5)
            request_cancel("remote-cancel", "副本 B 取消")
            result = await asyncio.wait_for(task, timeout=10)
        finally:
            runtime_api.set_runtime(previous)
        assert result.status == "cancelled", "执行进程没在检查点读到共享标记，会继续烧 token"
        assert "副本 B 取消" in (result.error or ""), result.error
        assert cancel_requested_reason("remote-cancel") is None, "取消后标记没清，同名 run 下次一启动就被取消"

    def test_cancel_does_not_write_a_marker_for_a_finished_run(self, tmp_path, monkeypatch):
        """已结束的运行不该留下标记：否则同名 run_id 下次一启动就被判取消。"""
        from app.api import runtime_api
        from app.runtime import RunRecord
        from app.runtime.run_signals import cancel_requested_reason

        monkeypatch.setenv("AF_RUNTIME_CANCEL_DIR", str(tmp_path / "cancels"))
        runtime = AgentRuntime(model=ScriptedChatModel(["x"]), tools=ToolExecutor(make_registry()))
        monkeypatch.setattr(
            runtime.registry,
            "get",
            lambda run_id: RunRecord(run_id=run_id, task="t", strategy="react", status="succeeded"),
        )
        previous = runtime_api.get_runtime()
        runtime_api.set_runtime(runtime)
        try:
            resp = runtime_api.cancel_run("done-run", user=None)
        finally:
            runtime_api.set_runtime(previous)
        assert resp["cancelled"] is False
        assert cancel_requested_reason("done-run") is None

    def test_cancel_on_another_replica_writes_a_shared_marker(self, tmp_path, monkeypatch):
        """本副本没有上下文但登记仍 running → 写共享标记，并如实报投递范围。"""
        from app.api import runtime_api
        from app.runtime import RunRecord
        from app.runtime.run_signals import cancel_requested_reason, clear_cancel

        monkeypatch.setenv("AF_RUNTIME_CANCEL_DIR", str(tmp_path / "cancels"))
        runtime = AgentRuntime(model=ScriptedChatModel(["x"]), tools=ToolExecutor(make_registry()))
        monkeypatch.setattr(
            runtime.registry,
            "get",
            lambda run_id: RunRecord(run_id=run_id, task="t", strategy="react", status="running"),
        )
        previous = runtime_api.get_runtime()
        runtime_api.set_runtime(runtime)
        try:
            resp = runtime_api.cancel_run("remote-run", user=None)
        finally:
            runtime_api.set_runtime(previous)
        assert resp == {
            "run_id": "remote-run",
            "cancelled": True,
            "scope": "shared",
            "delivery": "next_checkpoint",
        }
        assert cancel_requested_reason("remote-run") == "用户请求取消"
        clear_cancel("remote-run")
        assert cancel_requested_reason("remote-run") is None

    async def test_shared_marker_stops_the_run_at_the_next_checkpoint(self, tmp_path, monkeypatch):
        from app.runtime.run_signals import cancel_requested_reason, request_cancel

        monkeypatch.setenv("AF_RUNTIME_CANCEL_DIR", str(tmp_path / "cancels"))
        ctx = RunContext(run_id="probe-run", cancel_probe=lambda: cancel_requested_reason("probe-run"))
        assert ctx.cancelled is False
        request_cancel("probe-run", "副本 B 取消")
        with pytest.raises(RunCancelledError):
            ctx.raise_if_cancelled()

    async def test_a_run_clears_its_marker_when_it_finishes(self, tmp_path, monkeypatch):
        from app.runtime.run_signals import cancel_requested_reason, request_cancel

        monkeypatch.setenv("AF_RUNTIME_CANCEL_DIR", str(tmp_path / "cancels"))
        runtime = AgentRuntime(model=ScriptedChatModel(["ok"]), tools=ToolExecutor(make_registry()))
        request_cancel("stale-run")  # 上一次尝试留下的标记
        result = await runtime.arun("t", run_id="stale-run")
        assert result.status == "succeeded", "陈旧标记在启动时没被清掉，运行一上来就被判取消"
        assert cancel_requested_reason("stale-run") is None, "运行结束后标记没清，下一个同名 run 会被误取消"

    def test_production_runtime_uses_file_checkpoints(self):
        """生产单例不能用内存检查点：换副本/重启后恢复必然 404。"""
        from app.api import runtime_api
        from app.runtime import FileCheckpointStore

        previous = runtime_api._runtime
        runtime_api._runtime = None
        try:
            assert isinstance(runtime_api.get_runtime().checkpoint_store, FileCheckpointStore)
        finally:
            runtime_api._runtime = previous

    def test_resume_rejects_a_locally_running_run(self, client):
        """同一副本并发恢复会让两个上下文共用一个 run_id。"""
        from app.api import runtime_api

        runtime = runtime_api.get_runtime()
        runtime.active["busy-run"] = RunContext(run_id="busy-run")
        try:
            resp = client.post("/api/runtime/runs/busy-run/resume")
        finally:
            runtime.active.pop("busy-run", None)
        assert resp.status_code == 409
