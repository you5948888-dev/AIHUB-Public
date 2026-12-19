"""RAG评估模块。

提供RAG系统评估功能：
- 风格评估
- 检索质量评估
- 生成质量评估
- 端到端评估
"""

import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional

from ..core import LLMFactory, get_logger
from ..utils.helpers import chinese_ngrams

logger = get_logger(__name__)

# 综合分的权重。抽成模块常量：它同时是「计算综合分」和「界面说明口径」的唯一来源。
METRIC_WEIGHTS: Dict[str, float] = {
    "context_relevancy": 0.15,
    "context_precision": 0.15,
    "context_recall": 0.15,
    "faithfulness": 0.25,
    "answer_relevancy": 0.20,
    "correctness": 0.10,
}

# 指标自描述：中文名 / 说明 / 规则法依据 / 是否可能走大模型 / 前置条件。
# 界面**按它渲染**（本项目的老办法：后端自描述 + 前端生成），
# 于是界面上不会再出现 `context_relevancy` 这种内部字段名当标签的情况，
# 也不会出现「同一概念两个说法」（说明卡片写中文、结果卡片写英文）。
METRIC_INFO: Dict[str, Dict[str, str]] = {
    "context_relevancy": {
        "name": "上下文相关性",
        "desc": "上下文与问题的相关性",
        "rule": "2-gram 词重叠",
    },
    "context_precision": {
        "name": "上下文精确度",
        "desc": "检索到的上下文有多少真正有用",
        "rule": "长度与关键词启发式",
        "llm": "大模型打分（0-10）",
    },
    "context_recall": {
        "name": "上下文召回率",
        "desc": "上下文对答案的覆盖率",
        "rule": "答案词在上下文中的覆盖比例",
    },
    "faithfulness": {
        "name": "忠实度",
        "desc": "答案是否基于上下文、无幻觉",
        "rule": "答案词在上下文中的覆盖比例",
    },
    "answer_relevancy": {
        "name": "答案相关性",
        "desc": "答案与问题的相关性",
        "rule": "2-gram 词重叠",
    },
    "correctness": {
        "name": "正确性",
        "desc": "答案与标准答案的一致度",
        "rule": "2-gram 词重叠",
        "needs": "标准答案",
    },
}


@dataclass
class EvalSample:
    """评估样本。"""

    query: str
    answer: str
    contexts: List[str]
    ground_truth: Optional[str] = None  # 标准答案（如果有）


@dataclass
class EvalResult:
    """评估结果。"""

    # 检索指标
    context_relevancy: float = 0.0  # 上下文相关性
    context_precision: float = 0.0  # 上下文精确度
    context_recall: float = 0.0  # 上下文召回率

    # 生成指标
    faithfulness: float = 0.0  # 忠实度（是否基于上下文）
    answer_relevancy: float = 0.0  # 答案相关性
    correctness: float = 0.0  # 正确性（如果有标准答案）

    # 综合分数
    overall_score: float = 0.0

    # 详细信息
    details: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "retrieval": {
                "context_relevancy": round(self.context_relevancy, 4),
                "context_precision": round(self.context_precision, 4),
                "context_recall": round(self.context_recall, 4),
            },
            "generation": {
                "faithfulness": round(self.faithfulness, 4),
                "answer_relevancy": round(self.answer_relevancy, 4),
                "correctness": round(self.correctness, 4),
            },
            "overall_score": round(self.overall_score, 4),
            "details": self.details,
        }


class RAGEvaluator:
    """RAG评估器。

    实现风格的评估指标。

    使用示例：
        evaluator = RAGEvaluator()
        result = evaluator.evaluate(
            query="人工智能专业学分要求",
            answer="最低160学分",
            contexts=["培养方案显示..."],
            ground_truth="160学分"
        )
    """

    def __init__(self):
        """初始化评估器。"""
        self.logger = get_logger("evaluation.rag")
        self._llm = None
        # 只提示一次：_get_llm 每次评估都会被调到，逐次打日志会把日志刷满
        self._llm_warned = False
        # 本轮评估里每个指标**实际**用的方法（llm / rule），供 details 如实记录。
        # 为什么要记：同一个「上下文精确度」有两个来源，界面把两者渲染成同一个样子，
        # 用户看不出这个数字是大模型打的还是 2-gram 重叠算的。
        self._methods: Dict[str, str] = {}

    def _get_llm(self):
        """获取 LLM，供「LLM 评估」分支使用；拿不到就退回规则评估。

        **拿不到是常态，而且必须留痕。** ``LLMFactory`` 是「当前该用哪个模型」的
        **第四条**解析实现：它读 ``config.llm.provider``（config.yaml 里根本没有
        llm 段，于是恒为硬编码兜底 ``"tongyi"``），再读 ``TONGYI_API_KEY``（通常没有）。
        实测直接抛 ``LLMException: 通义千问API Key未配置``。

        而原来的 ``except Exception: self._llm = None`` 把原因**整个吞掉**，
        于是评估页的「LLM 评估」永远静默退化成规则评估，一条日志都不留——
        用户只看到分数，看不出 LLM 那一路其实从来没跑起来过。

        （把这一路接到 ``chat_api.call_text_once``、彻底消掉第四条实现，属于
        「换实现」，已登记为候选，不在本轮做。）
        """
        if self._llm is None:
            try:
                self._llm = LLMFactory.get_llm()
            except Exception as e:  # noqa: BLE001
                if not self._llm_warned:
                    self.logger.warning(f"LLM 不可用，本次评估退回规则法（原因：{e}）")
                    self._llm_warned = True
                self._llm = None
        return self._llm

    def evaluate(
        self,
        query: str,
        answer: str,
        contexts: List[str],
        ground_truth: Optional[str] = None,
    ) -> EvalResult:
        """评估单个样本。

        Args:
            query: 用户问题
            answer: 生成的答案
            contexts: 检索到的上下文列表
            ground_truth: 标准答案（可选）

        Returns:
            评估结果
        """
        self.logger.info(f"评估样本: {query[:50]}...")

        result = EvalResult()
        self._methods = {k: "rule" for k in METRIC_INFO}

        # 1. 评估检索质量
        result.context_relevancy = self._eval_context_relevancy(query, contexts)
        result.context_precision = self._eval_context_precision(query, contexts)
        result.context_recall = self._eval_context_recall(query, answer, contexts)

        # 2. 评估生成质量
        result.faithfulness = self._eval_faithfulness(answer, contexts)
        result.answer_relevancy = self._eval_answer_relevancy(query, answer)

        # 3. 有标准答案才评估正确性。
        #    「没算」与「算出来是 0」是两回事——前者该退出综合分，后者不该。
        applicable = {k: True for k in METRIC_INFO}
        if ground_truth:
            result.correctness = self._eval_correctness(answer, ground_truth)
        else:
            applicable["correctness"] = False

        # 4. 计算综合分数
        result.overall_score = self._calculate_overall_score(result, applicable)
        # 5. 把「每个分数是谁算的、为什么、哪些没参与」如实写出来
        result.details = self._build_details(result, applicable)

        return result

    def evaluate_batch(
        self,
        samples: List[EvalSample],
    ) -> Dict[str, Any]:
        """批量评估。

        Args:
            samples: 评估样本列表

        Returns:
            汇总结果
        """
        self.logger.info(f"批量评估: {len(samples)} 个样本")

        results = []
        for sample in samples:
            result = self.evaluate(
                query=sample.query,
                answer=sample.answer,
                contexts=sample.contexts,
                ground_truth=sample.ground_truth,
            )
            results.append(result)

        # 汇总
        return self._aggregate_results(results)

    def _eval_context_relevancy(self, query: str, contexts: List[str]) -> float:
        """评估上下文相关性。

        计算上下文中有多少与问题相关。
        """
        if not contexts:
            return 0.0

        # 提取查询关键词
        query_keywords = set(chinese_ngrams(query, 2))

        if not query_keywords:
            return 0.5

        # 计算每个上下文的相关性
        relevancy_scores = []
        for ctx in contexts:
            ctx_keywords = set(chinese_ngrams(ctx, 2))
            if ctx_keywords:
                overlap = len(query_keywords & ctx_keywords) / len(query_keywords)
                relevancy_scores.append(min(overlap * 2, 1.0))  # 放大系数
            else:
                relevancy_scores.append(0.0)

        return sum(relevancy_scores) / len(relevancy_scores)

    def _eval_context_precision(self, query: str, contexts: List[str]) -> float:
        """评估上下文精确度。

        检索到的上下文中有多少是真正有用的。
        """
        if not contexts:
            return 0.0

        # 使用LLM评估（如果可用）
        llm = self._get_llm()
        if llm:
            try:
                score = self._llm_eval_precision(query, contexts, llm)
                self._methods["context_precision"] = "llm"
                return score
            except Exception as e:
                self.logger.warning(f"LLM评估失败，使用规则: {e}")

        # 规则评估：基于长度和关键词
        self._methods["context_precision"] = "rule"
        query_keywords = set(chinese_ngrams(query, 2))

        precision_scores = []
        for ctx in contexts:
            # 过短的上下文可能没用
            if len(ctx) < 20:
                precision_scores.append(0.2)
                continue

            # 检查是否包含查询关键词
            ctx_keywords = set(chinese_ngrams(ctx, 2))
            if query_keywords:
                overlap = len(query_keywords & ctx_keywords) / len(query_keywords)
                precision_scores.append(min(overlap * 1.5, 1.0))
            else:
                precision_scores.append(0.5)

        return sum(precision_scores) / len(precision_scores) if precision_scores else 0.0

    def _eval_context_recall(self, query: str, answer: str, contexts: List[str]) -> float:
        """评估上下文召回率。

        生成答案所需的信息是否都在上下文中。
        """
        if not contexts:
            return 0.0

        # 提取答案中的关键信息
        answer_keywords = set(chinese_ngrams(answer, 2))

        if not answer_keywords:
            return 0.5

        # 检查上下文是否包含答案关键词
        all_ctx = " ".join(contexts)
        ctx_keywords = set(chinese_ngrams(all_ctx, 2))

        if answer_keywords:
            recall = len(answer_keywords & ctx_keywords) / len(answer_keywords)
            return min(recall * 1.2, 1.0)  # 放大系数

        return 0.5

    def _eval_faithfulness(self, answer: str, contexts: List[str]) -> float:
        """评估忠实度。

        答案是否基于上下文，没有幻觉。
        """
        if not contexts:
            return 0.5

        # 提取答案中的事实性陈述
        import re

        # 检查数字是否在上下文中出现
        answer_numbers = set(re.findall(r"\d+", answer))
        all_ctx = " ".join(contexts)
        ctx_numbers = set(re.findall(r"\d+", all_ctx))

        if answer_numbers:
            # 答案中的数字应该来自上下文
            number_match = len(answer_numbers & ctx_numbers) / len(answer_numbers)
            return min(number_match * 1.2, 1.0)

        # 没有数字时，检查关键词
        answer_keywords = set(chinese_ngrams(answer, 2))
        ctx_keywords = set(chinese_ngrams(all_ctx, 2))

        if answer_keywords:
            keyword_match = len(answer_keywords & ctx_keywords) / len(answer_keywords)
            return min(keyword_match * 1.1, 1.0)

        return 0.5

    def _eval_answer_relevancy(self, query: str, answer: str) -> float:
        """评估答案相关性。

        答案是否与问题相关。
        """
        query_keywords = set(chinese_ngrams(query, 2))
        answer_keywords = set(chinese_ngrams(answer, 2))

        if query_keywords:
            overlap = len(query_keywords & answer_keywords) / len(query_keywords)
            return min(overlap * 2, 1.0)

        return 0.5

    def _eval_correctness(self, answer: str, ground_truth: str) -> float:
        """评估正确性。

        与标准答案对比。
        """
        import re

        # 提取数字
        answer_numbers = set(re.findall(r"\d+", answer))
        truth_numbers = set(re.findall(r"\d+", ground_truth))

        if truth_numbers:
            if answer_numbers:
                number_match = len(answer_numbers & truth_numbers) / len(truth_numbers)
                return number_match
            return 0.0

        # 关键词匹配
        answer_keywords = set(chinese_ngrams(answer, 2))
        truth_keywords = set(chinese_ngrams(ground_truth, 2))

        if truth_keywords:
            overlap = len(answer_keywords & truth_keywords) / len(truth_keywords)
            return min(overlap * 1.5, 1.0)

        return 0.5

    def _llm_eval_precision(self, query: str, contexts: List[str], llm) -> float:
        """使用LLM评估精确度。"""
        contexts_text = "\n".join([f"[{i+1}] {ctx[:200]}" for i, ctx in enumerate(contexts)])

        prompt = f"""评估以下检索结果对回答问题的帮助程度（0-10分）。

问题：{query}

检索结果：
{contexts_text}

请只回复一个数字（0-10），不要其他内容。"""

        response = llm.invoke(prompt)

        # 提取数字
        import re

        numbers = re.findall(r"\d+", response)
        if numbers:
            score = min(int(numbers[0]), 10) / 10
            return score

        return 0.5

    def _build_details(self, result: EvalResult, applicable: Dict[str, bool]) -> Dict[str, Any]:
        """把「每个分数是谁算的、依据是什么、哪些没参与综合分」如实写出来。

        ``EvalResult.details`` 此前**声明了却从未被赋值**，永远是 ``{}``——
        一个承诺「详细信息」却恒空的口子。而界面把规则法的分和大模型的分
        渲染成同一个样子：用户看到「上下文精确度 60%」，无从知道那是大模型
        打的，还是 2-gram 重叠算的（本环境实测恒为后者）。
        """
        metrics: Dict[str, Any] = {}
        for key, info in METRIC_INFO.items():
            method = self._methods.get(key, "rule")
            metrics[key] = {
                "name": info["name"],
                "desc": info["desc"],
                "value": round(float(getattr(result, key, 0.0)), 4),
                "weight": METRIC_WEIGHTS.get(key, 0.0),
                "method": method,
                "method_label": "大模型评估" if method == "llm" else "规则法",
                "basis": info.get("llm") if method == "llm" else info["rule"],
                "applicable": bool(applicable.get(key, True)),
            }

        excluded = [
            {"metric": k, "name": METRIC_INFO[k]["name"], "reason": f"缺少{METRIC_INFO[k]['needs']}"}
            for k, ok in applicable.items()
            if not ok and "needs" in METRIC_INFO[k]
        ]
        llm_ok = self._get_llm() is not None

        basis = "按适用指标加权平均"
        if excluded:
            basis += "（" + "、".join(x["name"] for x in excluded) + " 未参与）"

        return {
            "metrics": metrics,
            "excluded": excluded,
            "llm_available": llm_ok,
            "note": (
                "大模型可用：上下文精确度由大模型打分，其余指标为规则法。"
                if llm_ok
                else "大模型不可用，全部指标由规则法计算——分数可复现，"
                "但对语义的理解弱于大模型，请按相对高低参考而非绝对值。"
            ),
            "overall_basis": basis,
        }

    def _calculate_overall_score(
        self, result: EvalResult, applicable: Optional[Dict[str, bool]] = None
    ) -> float:
        """计算综合分数。

        **按「指标是否适用」决定是否参与，不按「分值是否大于 0」。**

        这里曾经写的是 ``if value > 0:``，于是**真实的 0 分被当成「没有这个指标」
        剔除**。实测（修复前）：一个答案完全跑题、忠实度 / 召回 / 相关性全为 0 的
        样本，界面综合分显示 **43%（黄色「还行」）**，而按真实口径算是 **13%（红色）**
        ——虚高 30 个百分点，且没有任何一层报错。

        「没算这个指标」与「算出来是 0 分」是两件事，前者靠 ``applicable`` 表达。
        """
        applicable = applicable if applicable is not None else {k: True for k in METRIC_WEIGHTS}

        score = 0.0
        total_weight = 0.0
        for metric, weight in METRIC_WEIGHTS.items():
            if not applicable.get(metric, True):
                continue
            score += float(getattr(result, metric, 0.0)) * weight
            total_weight += weight

        return score / total_weight if total_weight > 0 else 0.0

    def _aggregate_results(self, results: List[EvalResult]) -> Dict[str, Any]:
        """汇总评估结果。"""
        if not results:
            return {}

        # 计算平均值
        metrics = [
            "context_relevancy",
            "context_precision",
            "context_recall",
            "faithfulness",
            "answer_relevancy",
            "correctness",
            "overall_score",
        ]

        avg_scores = {}
        for metric in metrics:
            # 0 分是**真实的分数**，必须参与平均。
            # 这里原本也是 `if getattr(r, metric) > 0`——批量汇总会把真实 0 分丢掉，
            # 均值同样虚高（与单条综合分是同一个根因）。
            # 「这个指标该不该算」只由 details 里的 applicable 决定
            # （例如 correctness 只在提供了标准答案的样本上才算）。
            values = [
                getattr(r, metric)
                for r in results
                if (r.details.get("metrics", {}).get(metric, {}) or {}).get("applicable", True)
            ]
            avg_scores[metric] = sum(values) / len(values) if values else 0

        return {
            "sample_count": len(results),
            "average_scores": {k: round(v, 4) for k, v in avg_scores.items()},
            "timestamp": datetime.now().isoformat(),
        }


# 便捷函数
def evaluate_rag(
    query: str,
    answer: str,
    contexts: List[str],
    ground_truth: Optional[str] = None,
) -> Dict[str, Any]:
    """评估RAG结果。"""
    evaluator = RAGEvaluator()
    result = evaluator.evaluate(query, answer, contexts, ground_truth)
    return result.to_dict()
