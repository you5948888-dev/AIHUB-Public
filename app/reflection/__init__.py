"""反思模块。

提供答案反思和改进功能：
- 答案质量评估
- 自我反思
- 答案改进
"""

import re
from dataclasses import dataclass
from enum import Enum
from typing import Any, Dict, List, Optional

from ..core import LLMFactory, get_logger
from ..utils.helpers import chinese_ngrams

logger = get_logger(__name__)


class QualityLevel(str, Enum):
    """质量等级。"""

    EXCELLENT = "excellent"  # 优秀 90-100
    GOOD = "good"  # 良好 70-89
    FAIR = "fair"  # 一般 50-69
    POOR = "poor"  # 差 0-49


@dataclass
class ReflectionResult:
    """反思结果。"""

    quality_score: float  # 质量分数 0-100
    quality_level: QualityLevel
    issues: List[str]  # 发现的问题
    suggestions: List[str]  # 改进建议
    need_regenerate: bool  # 是否需要重新生成
    improved_answer: Optional[str] = None  # 改进后的答案
    # 这个分数是谁算出来的：``rule``（仅规则法）/ ``rule+llm``（规则法与大模型加权）。
    # 第 18 轮补上——不给来源，用户分不清「大模型说它差」与「大模型根本没参与」。
    score_source: str = "rule"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "quality_score": self.quality_score,
            "quality_level": self.quality_level.value,
            "score_source": self.score_source,
            "issues": self.issues,
            "suggestions": self.suggestions,
            "need_regenerate": self.need_regenerate,
            "has_improved": self.improved_answer is not None,
            # 改进后的正文也要给出去：算都算出来了，只回一个布尔值等于白算
            "improved_answer": self.improved_answer,
        }


class AnswerEvaluator:
    """答案评估器。

    评估答案的质量，包括：
    - 相关性：是否回答了问题
    - 完整性：是否完整回答
    - 准确性：信息是否准确
    - 清晰度：表达是否清晰
    """

    def __init__(self):
        """初始化评估器。"""
        self.logger = get_logger("reflection.evaluator")
        # 大模型不可用只提示一次，别把日志刷满（同 `rag_evaluator` 的做法）
        self._llm_warned = False

    def evaluate(
        self,
        query: str,
        answer: str,
        contexts: Optional[List[str]] = None,
        context: str = "",
    ) -> ReflectionResult:
        """评估答案质量。

        Args:
            query: 用户问题
            answer: 生成的答案
            contexts: 检索到的上下文列表（推荐，符合 RAG 多片段语义）
            context: 检索到的上下文（单字符串，向后兼容）

        Returns:
            反思结果
        """
        self.logger.info(f"评估答案质量: {query[:50]}...")

        # 统一上下文：优先 context，其次拼接 contexts
        ctx_text = context or (" ".join(contexts) if contexts else "")

        # 规则评估
        rule_score, rule_issues = self._rule_based_evaluate(query, answer, ctx_text)

        # 大模型评估（可选）。返回 None 表示**这次没有大模型打分**——
        # 必须与「大模型给了 0 分」区分开：
        #   · None      → 退回规则法（大模型没参与）
        #   · (0, [...]) → 模型认为答案完全不可用，必须计入综合分
        # 旧写法是 `if llm_score > 0`，把这两件事混成一件，
        # 实测后果：一个被模型判为 0 分的答案反而拿到 100 分（excellent）。
        llm_result = self._llm_based_evaluate(query, answer, ctx_text)
        if llm_result is not None:
            llm_score, llm_issues = llm_result
            final_score = rule_score * 0.4 + llm_score * 0.6
            score_source = "rule+llm"
        else:
            llm_score, llm_issues = 0, []
            final_score = rule_score
            score_source = "rule"

        # 合并问题
        all_issues = rule_issues + llm_issues
        all_issues = list(set(all_issues))  # 去重

        # 生成建议
        suggestions = self._generate_suggestions(all_issues)

        # 确定质量等级
        quality_level = self._get_quality_level(final_score)

        # 是否需要重新生成
        need_regenerate = final_score < 60

        self.logger.info(
            f"评估完成: 分数={final_score:.1f}, 等级={quality_level.value}, 来源={score_source}"
        )

        return ReflectionResult(
            quality_score=final_score,
            quality_level=quality_level,
            issues=all_issues,
            suggestions=suggestions,
            need_regenerate=need_regenerate,
            score_source=score_source,
        )

    def _rule_based_evaluate(
        self,
        query: str,
        answer: str,
        context: str,
    ) -> tuple[float, List[str]]:
        """基于规则的评估。"""
        score = 100.0
        issues = []

        # 1. 检查答案长度
        if len(answer) < 20:
            score -= 30
            issues.append("答案过短")
        elif len(answer) > 2000:
            score -= 10
            issues.append("答案过长")

        # 2. 检查是否包含"抱歉"、"不知道"等
        negative_patterns = ["抱歉", "不知道", "无法回答", "没有相关信息", "不确定"]
        for pattern in negative_patterns:
            if pattern in answer:
                score -= 20
                issues.append(f"答案包含否定词: {pattern}")
                break

        # 3. 检查是否与问题相关
        # 用单字集合判断相关性：对疑问句（如「是多少」）和短答案更鲁棒，
        # 避免虚词 n-gram 稀释覆盖率导致误判「答案与问题相关性低」。
        query_grams = set(chinese_ngrams(query, 1))
        answer_grams = set(chinese_ngrams(answer, 1))

        if query_grams:
            overlap = len(query_grams & answer_grams) / len(query_grams)
            if overlap < 0.2:
                score -= 20
                issues.append("答案与问题相关性低")

        # 4. 检查是否有具体数据
        numbers = re.findall(r"\d+", answer)
        if not numbers and ("学分" in query or "多少" in query):
            score -= 15
            issues.append("缺少具体数据")

        # 5. 检查上下文利用
        if context:
            context_keywords = set(chinese_ngrams(context[:500], 2))
            answer_bigrams = set(chinese_ngrams(answer, 2))
            if context_keywords:
                context_usage = len(answer_bigrams & context_keywords) / len(context_keywords)
                if context_usage < 0.1:
                    score -= 10
                    issues.append("未充分利用检索上下文")

        return max(score, 0), issues

    def _llm_based_evaluate(
        self,
        query: str,
        answer: str,
        context: str,
    ) -> Optional[tuple[float, List[str]]]:
        """基于大模型的评估。

        返回 ``None`` 表示**这次没有拿到大模型分数**（未配置、调用失败、
        或返回的 JSON 里没有可用的 score）——调用方据此退回规则法。

        注意不要用 `result.get("score", 70)` 这种「缺了就给个默认分」的写法：
        那会**凭空造出一个分数**，而且造出来的还是「良好」。缺就是缺，
        返回 None 让调用方去决定怎么降级。
        """
        try:
            llm = LLMFactory.get_llm()

            prompt = f"""请评估以下问答的质量，给出0-100的分数和问题列表。

用户问题：{query}

生成答案：{answer}

参考上下文：{context[:500] if context else "无"}

请用以下JSON格式回复：
{{"score": 分数, "issues": ["问题1", "问题2"]}}

只回复JSON，不要其他内容。"""

            response = llm.invoke(prompt)

            # 解析JSON
            import json

            # 提取JSON部分
            json_match = re.search(r"\{.*\}", response, re.DOTALL)
            if json_match:
                result = json.loads(json_match.group())
                raw = result.get("score")
                if raw is None:
                    self.logger.warning("大模型返回的 JSON 里没有 score 字段，本次不采用其评分")
                    return None
                try:
                    score = float(raw)
                except (TypeError, ValueError):
                    self.logger.warning(f"大模型返回的 score 不是数字（{raw!r}），本次不采用其评分")
                    return None
                # 0 分是**合法结果**（模型认为答案完全不可用），必须原样带回去
                return max(0.0, min(100.0, score)), list(result.get("issues") or [])
            self.logger.warning("大模型返回内容里找不到 JSON，本次不采用其评分")
        except Exception as e:  # noqa: BLE001
            if not self._llm_warned:
                self.logger.warning(f"大模型评估不可用，本次退回规则法（原因：{e}）")
                self._llm_warned = True

        return None

    def _generate_suggestions(self, issues: List[str]) -> List[str]:
        """根据问题生成建议。"""
        suggestions = []

        issue_suggestion_map = {
            "答案过短": "请提供更详细的解释和例子",
            "答案过长": "请精简答案，突出重点",
            "答案与问题相关性低": "请确保答案直接回答用户问题",
            "缺少具体数据": "请提供具体的数字和数据",
            "未充分利用检索上下文": "请参考检索到的信息来回答",
        }

        for issue in issues:
            if issue in issue_suggestion_map:
                suggestions.append(issue_suggestion_map[issue])

        return suggestions

    def _get_quality_level(self, score: float) -> QualityLevel:
        """获取质量等级。"""
        if score >= 90:
            return QualityLevel.EXCELLENT
        elif score >= 70:
            return QualityLevel.GOOD
        elif score >= 50:
            return QualityLevel.FAIR
        else:
            return QualityLevel.POOR


class ReflectionAgent:
    """反思智能体。

    负责评估答案质量，必要时进行改进。

    使用示例：
        agent = ReflectionAgent()
        result = agent.reflect(
            query="人工智能专业学分要求",
            answer="人工智能专业最低160学分",
            context="..."
        )

        if result.need_regenerate:
            improved = result.improved_answer
    """

    def __init__(self, auto_improve: bool = True):
        """初始化反思智能体。

        Args:
            auto_improve: 默认是否自动改进答案（可在 reflect 调用时覆盖）
        """
        self.auto_improve = auto_improve
        self.evaluator = AnswerEvaluator()
        self.logger = get_logger("reflection.agent")

    def reflect(
        self,
        query: str,
        answer: str,
        contexts: Optional[List[str]] = None,
        context: str = "",
        auto_improve: Optional[bool] = None,
    ) -> ReflectionResult:
        """反思答案。

        Args:
            query: 用户问题
            answer: 生成的答案
            contexts: 检索到的上下文列表
            context: 检索到的上下文（单字符串，向后兼容）
            auto_improve: 是否自动改进；None 时使用实例默认值

        Returns:
            反思结果
        """
        self.logger.info(f"开始反思: {query[:50]}...")

        # 评估质量
        result = self.evaluator.evaluate(query, answer, contexts=contexts, context=context)

        # 是否自动改进
        should_improve = self.auto_improve if auto_improve is None else auto_improve

        # 如果需要改进且开启自动改进
        if result.need_regenerate and should_improve:
            self.logger.info("尝试改进答案...")
            ctx_text = context or (" ".join(contexts) if contexts else "")
            improved = self._improve_answer(query, answer, ctx_text, result.issues)
            if improved:
                result.improved_answer = improved
                self.logger.info("答案改进完成")

        return result

    def _improve_answer(
        self,
        query: str,
        original_answer: str,
        context: str,
        issues: List[str],
    ) -> Optional[str]:
        """改进答案。"""
        try:
            llm = LLMFactory.get_llm()
        except Exception as e:
            self.logger.warning(f"LLM不可用，跳过改进: {e}")
            return None

        issues_text = "\n".join(f"- {issue}" for issue in issues)

        prompt = f"""请改进以下答案，解决存在的问题。

用户问题：{query}

原始答案：{original_answer}

参考上下文：{context[:500] if context else "无"}

存在的问题：
{issues_text}

请生成一个改进后的答案（直接输出答案，不要解释）："""

        try:
            improved = llm.invoke(prompt)

            # 验证改进后的答案
            if improved and len(improved) > 20 and improved != original_answer:
                return improved
        except Exception as e:
            self.logger.error(f"答案改进失败: {e}")

        return None


# 便捷函数
def reflect_answer(
    query: str,
    answer: str,
    contexts: Optional[List[str]] = None,
    context: str = "",
) -> ReflectionResult:
    """反思答案。"""
    agent = ReflectionAgent()
    return agent.reflect(query, answer, contexts=contexts, context=context)
