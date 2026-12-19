"""评估模块。

提供RAG系统评估功能：
- 风格评估
- 检索质量评估
- 生成质量评估
"""

from .experiments import compare_runs, synthesize_dataset
from .rag_evaluator import EvalResult, EvalSample, RAGEvaluator, evaluate_rag

__all__ = [
    "RAGEvaluator",
    "EvalSample",
    "EvalResult",
    "evaluate_rag",
    "synthesize_dataset",
    "compare_runs",
]
