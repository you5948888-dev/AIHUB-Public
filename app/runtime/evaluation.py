"""智能体评测（Agent Evaluation）。

运行时解决「怎么跑」，评测解决「跑得好不好」。本模块把评测做成可复用的一等能力：

- ``EvalCase``：一条评测用例（任务 + 期望答案 + 期望工具 + 步数上限）；
- ``AgentEvaluator``：把用例集**并发**跑过运行时，按多个正交维度打分；
- ``compare_strategies``：同一用例集在不同策略下的横向对比。

评分维度（任一不满足即整条用例不通过，但每项都会单独记录）：

============  ==================================================
维度           判定
============  ==================================================
``status``    运行状态为 ``succeeded``
``answer``    输出匹配期望（子串或正则，二者都填则都要满足）
``tools``     期望工具全部被实际调用过
``steps``     步数不超过 ``max_steps``
============  ==================================================

设计上刻意与具体模型解耦：评测器只依赖 ``AgentRuntime``，因此既能评测
真实模型，也能用 ``ScriptedChatModel`` 在 CI 里做零成本回归。
"""

from __future__ import annotations

import asyncio
import re
import statistics
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence

from ..core import get_logger
from .agent import AgentRuntime
from .errors import AgentRuntimeError

logger = get_logger(__name__)

__all__ = [
    "EvalCase",
    "CaseResult",
    "EvalReport",
    "AgentEvaluator",
]

RuntimeFactory = Callable[[Optional[str]], AgentRuntime]


# --------------------------------------------------------------------------- #
# 数据模型
# --------------------------------------------------------------------------- #
@dataclass
class EvalCase:
    """一条评测用例。"""

    id: str
    task: str
    expected: Optional[str] = None
    expected_regex: Optional[str] = None
    expected_tools: Optional[List[str]] = None
    max_steps: Optional[int] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, payload: Dict[str, Any]) -> "EvalCase":
        """从字典构造（用于加载数据集文件）。"""
        return cls(
            id=str(payload.get("id") or payload.get("task", "")[:24]),
            task=payload.get("task", ""),
            expected=payload.get("expected"),
            expected_regex=payload.get("expected_regex"),
            expected_tools=list(payload.get("expected_tools") or []) or None,
            max_steps=payload.get("max_steps"),
            metadata=dict(payload.get("metadata") or {}),
        )

    def to_dict(self) -> Dict[str, Any]:
        """转换为字典。"""
        return {
            "id": self.id,
            "task": self.task,
            "expected": self.expected,
            "expected_regex": self.expected_regex,
            "expected_tools": self.expected_tools,
            "max_steps": self.max_steps,
            "metadata": self.metadata,
        }


@dataclass
class CaseResult:
    """单条用例的评测结果。"""

    case_id: str
    task: str
    status: str
    output: str = ""
    passed: bool = False
    checks: Dict[str, bool] = field(default_factory=dict)
    tools_used: List[str] = field(default_factory=list)
    steps: int = 0
    tokens: int = 0
    cost_usd: float = 0.0
    duration_ms: float = 0.0
    error: Optional[str] = None
    run_id: str = ""

    @property
    def failed_checks(self) -> List[str]:
        """未通过的维度。"""
        return [name for name, ok in self.checks.items() if not ok]

    def to_dict(self) -> Dict[str, Any]:
        """转换为字典。"""
        return {
            "case_id": self.case_id,
            "task": self.task,
            "status": self.status,
            "output": self.output,
            "passed": self.passed,
            "checks": self.checks,
            "failed_checks": self.failed_checks,
            "tools_used": self.tools_used,
            "steps": self.steps,
            "tokens": self.tokens,
            "cost_usd": self.cost_usd,
            "duration_ms": self.duration_ms,
            "error": self.error,
            "run_id": self.run_id,
        }


@dataclass
class EvalReport:
    """一次评测的汇总报告。"""

    strategy: str = ""
    total: int = 0
    passed: int = 0
    pass_rate: float = 0.0
    avg_steps: float = 0.0
    avg_tokens: float = 0.0
    avg_duration_ms: float = 0.0
    total_cost_usd: float = 0.0
    checks_summary: Dict[str, int] = field(default_factory=dict)
    results: List[CaseResult] = field(default_factory=list)

    def to_dict(self, include_results: bool = True) -> Dict[str, Any]:
        """转换为字典。"""
        payload: Dict[str, Any] = {
            "strategy": self.strategy,
            "total": self.total,
            "passed": self.passed,
            "pass_rate": self.pass_rate,
            "avg_steps": self.avg_steps,
            "avg_tokens": self.avg_tokens,
            "avg_duration_ms": self.avg_duration_ms,
            "total_cost_usd": self.total_cost_usd,
            "checks_summary": self.checks_summary,
        }
        if include_results:
            payload["results"] = [r.to_dict() for r in self.results]
        return payload


# --------------------------------------------------------------------------- #
# 评测器
# --------------------------------------------------------------------------- #
class AgentEvaluator:
    """智能体评测器。

    Args:
        runtime_factory: ``strategy -> AgentRuntime`` 的工厂，每条用例都会
            通过工厂取一个运行时（保证运行之间互不干扰，可安全并发）。
        concurrency: 并发评测的用例数上限。
    """

    def __init__(self, runtime_factory: RuntimeFactory, *, concurrency: int = 4) -> None:
        self.runtime_factory = runtime_factory
        self.concurrency = max(1, concurrency)

    # ---- 对外 ----
    async def evaluate(self, cases: Sequence[EvalCase], *, strategy: Optional[str] = None) -> EvalReport:
        """并发评测全部用例并汇总。"""
        if not cases:
            return EvalReport(strategy=strategy or "")

        semaphore = asyncio.Semaphore(self.concurrency)

        async def _one(case: EvalCase) -> CaseResult:
            async with semaphore:
                return await self.evaluate_case(case, strategy=strategy)

        results = list(await asyncio.gather(*[_one(case) for case in cases]))
        return self._summarize(results, strategy=strategy)

    async def evaluate_case(self, case: EvalCase, *, strategy: Optional[str] = None) -> CaseResult:
        """评测单条用例，任何异常都收敛为「不通过」。"""
        runtime = self.runtime_factory(strategy)
        try:
            result = await runtime.arun(case.task)
        except AgentRuntimeError as exc:
            return CaseResult(
                case_id=case.id,
                task=case.task,
                status="error",
                passed=False,
                checks={"status": False},
                error=str(exc),
            )
        except Exception as exc:  # noqa: BLE001 - 评测器必须给出结果而非崩溃
            logger.exception("评测用例执行失败")
            return CaseResult(
                case_id=case.id,
                task=case.task,
                status="error",
                passed=False,
                checks={"status": False},
                error=str(exc),
            )

        tools_used = [call.get("name", "") for call in result.tool_calls if call.get("name")]
        checks = self._check(case, result, tools_used)
        record = runtime.registry.get(result.run_id)
        cost = float((record.trace or {}).get("cost_usd", 0.0)) if record else 0.0
        return CaseResult(
            case_id=case.id,
            task=case.task,
            status=result.status,
            output=result.output,
            passed=all(checks.values()),
            checks=checks,
            tools_used=tools_used,
            steps=len(result.steps),
            tokens=result.usage.total_tokens,
            cost_usd=cost,
            duration_ms=result.duration_ms,
            error=result.error,
            run_id=result.run_id,
        )

    async def compare(self, cases: Sequence[EvalCase], strategies: Sequence[str]) -> Dict[str, EvalReport]:
        """在多个策略上评测同一用例集，返回「策略 -> 报告」。"""
        reports: Dict[str, EvalReport] = {}
        for strategy in strategies:
            reports[strategy] = await self.evaluate(cases, strategy=strategy)
        return reports

    # ---- 内部 ----
    @staticmethod
    def _check(case: EvalCase, result: Any, tools_used: List[str]) -> Dict[str, bool]:
        """按四个正交维度打分。"""
        checks: Dict[str, bool] = {"status": result.status == "succeeded"}

        if case.expected is not None:
            checks["answer"] = _contains(result.output, case.expected)
        if case.expected_regex:
            checks["answer"] = checks.get("answer", True) and bool(
                re.search(case.expected_regex, result.output or "", re.IGNORECASE | re.DOTALL)
            )
        if case.expected_tools:
            checks["tools"] = set(case.expected_tools).issubset(set(tools_used))
        if case.max_steps is not None:
            checks["steps"] = len(result.steps) <= case.max_steps
        return checks

    @staticmethod
    def _summarize(results: List[CaseResult], *, strategy: Optional[str]) -> EvalReport:
        """汇总为报告。"""
        total = len(results)
        passed = sum(1 for r in results if r.passed)
        checks_summary: Dict[str, int] = {}
        for result in results:
            for name, ok in result.checks.items():
                if ok:
                    checks_summary[name] = checks_summary.get(name, 0) + 1

        def _avg(values: List[float]) -> float:
            return round(statistics.fmean(values), 3) if values else 0.0

        return EvalReport(
            strategy=strategy or "",
            total=total,
            passed=passed,
            pass_rate=round(passed / total, 4) if total else 0.0,
            avg_steps=_avg([r.steps for r in results]),
            avg_tokens=_avg([float(r.tokens) for r in results]),
            avg_duration_ms=_avg([r.duration_ms for r in results]),
            total_cost_usd=round(sum(r.cost_usd for r in results), 8),
            checks_summary=checks_summary,
            results=results,
        )


def _contains(haystack: str, needle: str) -> bool:
    """忽略大小写与空白的子串匹配。"""
    if not needle:
        return True
    normalize = lambda text: re.sub(r"\s+", "", (text or "").lower())  # noqa: E731
    return normalize(needle) in normalize(haystack)
