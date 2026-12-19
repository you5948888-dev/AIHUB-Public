"""AIHUB 智能体运行时（Agent Runtime）。

把「模型 + 工具 + 推理策略 + 记忆 + 预算 + 追踪 + 检查点」装配成一个
可观测、可中断、可恢复、可计费的生产级执行引擎。

快速上手::

    from app.runtime import AgentRuntime, ToolExecutor, ScriptedChatModel

    runtime = AgentRuntime(model=ScriptedChatModel(["你好，我是智能体。"]))
    result = runtime.run("打个招呼")
    print(result.output)

核心概念：
- ``AgentRuntime``：门面，负责装配与收敛；
- ``Strategy``：推理范式（``react`` / ``plan_execute`` / ``reflexion``）；
- ``RunContext``：一次运行的横切上下文（事件、追踪、预算、记忆、取消）；
- ``ToolExecutor``：把既有 ``ToolRegistry`` 适配为运行时工具层；
- ``ChatModel``：运行时依赖的模型协议，内置 OpenAI 兼容实现与脚本实现。
"""

from .agent import AgentRuntime, RunRecord, RunRecordUnreadable, RunRegistry, build_default_runtime
from .budget import BudgetGuard
from .checkpoint import (
    CheckpointStore,
    FileCheckpointStore,
    InMemoryCheckpointStore,
    get_default_store,
)
from .context import MemoryProtocol, NullMemory, RunContext
from .errors import (
    AgentRuntimeError,
    BudgetExceededError,
    CheckpointError,
    MaxStepsExceededError,
    ModelInvocationError,
    RunCancelledError,
    ToolExecutionError,
)
from .evaluation import AgentEvaluator, CaseResult, EvalCase, EvalReport
from .events import EventBus, EventRecorder, EventType, RunEvent
from .run_lease import RuntimeLeaseHeld
from .llm import (
    ChatMessage,
    ChatModel,
    LLMResponse,
    OpenAICompatibleChatModel,
    ScriptedChatModel,
    ToolCall,
)
from .strategies import (
    STRATEGIES,
    PlanExecuteStrategy,
    ReactStrategy,
    ReflexionStrategy,
    Strategy,
    available_strategies,
    create_strategy,
)
from .tools import FunctionTool, SimpleToolRegistry, ToolExecutor, ToolResult, ToolSpec
from .tracing import PRICING, Span, TokenUsage, Trace, estimate_cost
from .types import DEFAULT_SYSTEM_PROMPT, AgentResult, RunState, RuntimeConfig, StepRecord

__all__ = [
    # 门面
    "AgentRuntime",
    "build_default_runtime",
    "RunRecord",
    "RunRecordUnreadable",
    "RunRegistry",
    # 上下文与预算
    "RunContext",
    "MemoryProtocol",
    "NullMemory",
    "BudgetGuard",
    # 事件与追踪
    "EventBus",
    "EventRecorder",
    "EventType",
    "RunEvent",
    "Trace",
    "Span",
    "TokenUsage",
    "PRICING",
    "estimate_cost",
    # 模型
    "ChatModel",
    "ChatMessage",
    "ToolCall",
    "LLMResponse",
    "OpenAICompatibleChatModel",
    "ScriptedChatModel",
    # 工具
    "ToolExecutor",
    "ToolSpec",
    "ToolResult",
    "FunctionTool",
    "SimpleToolRegistry",
    # 策略
    "Strategy",
    "ReactStrategy",
    "PlanExecuteStrategy",
    "ReflexionStrategy",
    "STRATEGIES",
    "available_strategies",
    "create_strategy",
    # 检查点
    "CheckpointStore",
    "InMemoryCheckpointStore",
    "FileCheckpointStore",
    "get_default_store",
    # 评测
    "AgentEvaluator",
    "EvalCase",
    "CaseResult",
    "EvalReport",
    "load_cases",
    # 数据结构
    "AgentResult",
    "RunState",
    "StepRecord",
    "RuntimeConfig",
    "DEFAULT_SYSTEM_PROMPT",
    # 异常
    "AgentRuntimeError",
    "BudgetExceededError",
    "MaxStepsExceededError",
    "RunCancelledError",
    "ModelInvocationError",
    "ToolExecutionError",
    "CheckpointError",
    "RuntimeLeaseHeld",
]
