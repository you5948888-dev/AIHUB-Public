"""运行时专用异常。

刻意与 ``app.core.exceptions`` 的领域异常体系解耦：运行时异常描述的是
「智能体执行过程中」的失败（超预算、被取消、模型/工具故障），
由 ``AgentRuntime`` 捕获并转成 ``ERROR`` 事件，而不是直接冒泡成 HTTP 500。
"""

from __future__ import annotations

from typing import Any, Dict, Optional

__all__ = [
    "AgentRuntimeError",
    "BudgetExceededError",
    "MaxStepsExceededError",
    "RunCancelledError",
    "ModelInvocationError",
    "ToolExecutionError",
    "CheckpointError",
]


class AgentRuntimeError(Exception):
    """运行时异常基类。"""

    code = "runtime_error"

    def __init__(self, message: str, *, details: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}

    def to_dict(self) -> Dict[str, Any]:
        """转换为可序列化字典。"""
        return {"code": self.code, "message": self.message, "details": self.details}


class BudgetExceededError(AgentRuntimeError):
    """预算（步数 / token / 工具调用 / 时长）超限。"""

    code = "budget_exceeded"


class MaxStepsExceededError(BudgetExceededError):
    """达到最大步数仍未收敛。"""

    code = "max_steps_exceeded"


class RunCancelledError(AgentRuntimeError):
    """运行被外部取消。"""

    code = "run_cancelled"


class ModelInvocationError(AgentRuntimeError):
    """模型调用失败。"""

    code = "model_error"


class ToolExecutionError(AgentRuntimeError):
    """工具执行失败。"""

    code = "tool_error"


class CheckpointError(AgentRuntimeError):
    """检查点读写失败。"""

    code = "checkpoint_error"
