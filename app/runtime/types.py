"""运行时的公共数据结构。

把「策略之间共享的数据形状」集中在一处，避免 ``strategies`` 与 ``agent``
互相 import 造成循环依赖。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .llm import ChatMessage
from .tracing import TokenUsage

__all__ = ["RuntimeConfig", "StepRecord", "RunState", "AgentResult", "DEFAULT_SYSTEM_PROMPT"]


DEFAULT_SYSTEM_PROMPT = (
    "你是一个严谨、务实的 AI 智能体。你可以调用工具来获取外部信息或执行操作。\n"
    "工作原则：\n"
    "1. 先判断问题是否必须依赖工具；能直接回答就不要滥用工具。\n"
    "2. 需要工具时，一次可以并行发起多个互不依赖的调用。\n"
    "3. 工具返回失败时，先分析原因再决定重试或换用其它工具，不要重复同样的调用。\n"
    "4. 得出足够证据后立即给出结论，不要无谓地继续调用工具。\n"
    "5. 最终回答要直接、完整，并用中文输出。"
)


@dataclass
class RuntimeConfig:
    """一次运行的行为参数。"""

    system_prompt: str = DEFAULT_SYSTEM_PROMPT
    temperature: Optional[float] = 0.2
    max_tokens: Optional[int] = 2048
    stream: bool = True
    recall_memory: bool = True
    memory_top_k: int = 4


@dataclass
class StepRecord:
    """一步（一轮）的完整记录。"""

    index: int
    thought: str = ""
    tool_calls: List[Dict[str, Any]] = field(default_factory=list)
    observation: str = ""

    def to_dict(self) -> Dict[str, Any]:
        """转换为可序列化字典。"""
        return {
            "index": self.index,
            "thought": self.thought,
            "tool_calls": self.tool_calls,
            "observation": self.observation,
        }


@dataclass
class RunState:
    """可持久化的运行状态（检查点）。

    仅包含「恢复执行所需的最小信息」：消息历史、步数、已发生的工具调用。
    """

    messages: List[ChatMessage] = field(default_factory=list)
    step: int = 0
    tool_calls: List[Dict[str, Any]] = field(default_factory=list)
    steps: List[StepRecord] = field(default_factory=list)
    final_answer: str = ""
    status: str = "running"

    def to_dict(self) -> Dict[str, Any]:
        """转换为可序列化字典。"""
        return {
            "messages": [m.to_dict() for m in self.messages],
            "step": self.step,
            "tool_calls": self.tool_calls,
            "steps": [s.to_dict() for s in self.steps],
            "final_answer": self.final_answer,
            "status": self.status,
        }

    @classmethod
    def from_dict(cls, payload: Dict[str, Any]) -> "RunState":
        """从检查点恢复。"""
        return cls(
            messages=[ChatMessage.from_dict(m) for m in payload.get("messages", [])],
            step=int(payload.get("step", 0)),
            tool_calls=list(payload.get("tool_calls", [])),
            steps=[
                StepRecord(
                    index=int(s.get("index", 0)),
                    thought=s.get("thought", ""),
                    tool_calls=list(s.get("tool_calls", [])),
                    observation=s.get("observation", ""),
                )
                for s in payload.get("steps", [])
            ],
            final_answer=payload.get("final_answer", ""),
            status=payload.get("status", "running"),
        )


@dataclass
class AgentResult:
    """一次运行的最终产物。"""

    run_id: str
    status: str = "succeeded"
    output: str = ""
    steps: List[StepRecord] = field(default_factory=list)
    tool_calls: List[Dict[str, Any]] = field(default_factory=list)
    usage: TokenUsage = field(default_factory=TokenUsage)
    error: Optional[str] = None
    duration_ms: float = 0.0
    strategy: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)

    @property
    def succeeded(self) -> bool:
        """是否成功。"""
        return self.status == "succeeded"

    def to_dict(self) -> Dict[str, Any]:
        """转换为可序列化字典。"""
        return {
            "run_id": self.run_id,
            "status": self.status,
            "output": self.output,
            "steps": [s.to_dict() for s in self.steps],
            "tool_calls": self.tool_calls,
            "usage": self.usage.to_dict(),
            "error": self.error,
            "duration_ms": self.duration_ms,
            "strategy": self.strategy,
            "metadata": self.metadata,
        }
