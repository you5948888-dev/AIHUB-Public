"""运行时策略包。

提供三种经过工程验证的推理范式，并暴露统一的注册表 ``STRATEGIES``：

- ``react``：Reason + Act，通用默认；
- ``plan_execute``：先规划再执行，适合多阶段长任务；
- ``reflexion``：ReAct + 自我批判修订，适合对答案质量要求高的场景。
"""

from __future__ import annotations

from typing import Any, Callable, Dict, Optional

from .base import Strategy, build_memory_block, build_system_prompt
from .plan_execute import PlanExecuteStrategy
from .react import ReactStrategy
from .reflexion import ReflexionStrategy

__all__ = [
    "Strategy",
    "ReactStrategy",
    "PlanExecuteStrategy",
    "ReflexionStrategy",
    "STRATEGIES",
    "create_strategy",
    "available_strategies",
]


STRATEGIES: Dict[str, type] = {
    ReactStrategy.name: ReactStrategy,
    PlanExecuteStrategy.name: PlanExecuteStrategy,
    ReflexionStrategy.name: ReflexionStrategy,
}


def available_strategies() -> list:
    """返回全部可用策略名。"""
    return sorted(STRATEGIES)


def create_strategy(name: str, model: Any, tools: Any, config: Optional[Any] = None) -> Strategy:
    """按名构造策略；未知名称回退 ``react``。

    Raises:
        ValueError: 名称不在注册表中。
    """
    key = (name or "react").strip().lower()
    if key not in STRATEGIES:
        raise ValueError(f"未知策略: {name}（可选: {', '.join(available_strategies())}）")
    return STRATEGIES[key](model, tools, config)
