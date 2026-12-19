"""反思模块测试。"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from app.reflection import AnswerEvaluator, QualityLevel, ReflectionAgent, ReflectionResult


class TestAnswerEvaluator:
    """答案评估器测试。"""

    def setup_method(self):
        """测试前准备。"""
        self.evaluator = AnswerEvaluator()

    def test_evaluate_good_answer(self):
        """测试评估好答案。"""
        result = self.evaluator.evaluate(
            query="人工智能专业毕业学分要求",
            answer="人工智能专业最低毕业学分要求为160学分，包含必修课120学分和选修课40学分。",
            contexts=["人工智能专业培养方案显示，最低毕业学分要求为160学分。"],
        )

        assert result.quality_score > 60
        assert result.quality_level in [QualityLevel.GOOD, QualityLevel.EXCELLENT]

    def test_evaluate_short_answer(self):
        """测试评估过短答案。"""
        result = self.evaluator.evaluate(
            query="人工智能专业毕业学分要求", answer="160", contexts=["人工智能专业最低毕业学分要求为160学分。"]
        )

        assert "答案过短" in result.issues

    def test_evaluate_negative_answer(self):
        """测试评估否定答案。"""
        result = self.evaluator.evaluate(
            query="人工智能专业毕业学分要求", answer="抱歉，我不知道这个问题的答案。", contexts=[]
        )

        assert result.quality_score < 60
        assert any("否定词" in issue for issue in result.issues)

    def test_evaluate_with_numbers(self):
        """测试包含数字的答案。"""
        result = self.evaluator.evaluate(query="学分要求是多少", answer="最低160学分", contexts=["毕业要求160学分"])

        # 数字应该匹配
        assert result.quality_score > 50

    def test_quality_levels(self):
        """测试质量等级。"""
        assert self.evaluator._get_quality_level(95) == QualityLevel.EXCELLENT
        assert self.evaluator._get_quality_level(75) == QualityLevel.GOOD
        assert self.evaluator._get_quality_level(55) == QualityLevel.FAIR
        assert self.evaluator._get_quality_level(30) == QualityLevel.POOR


class TestReflectionAgent:
    """反思智能体测试。"""

    def setup_method(self):
        """测试前准备。"""
        self.agent = ReflectionAgent(auto_improve=False)

    def test_reflect_good_answer(self):
        """测试反思好答案。"""
        result = self.agent.reflect(
            query="学分要求",
            answer="人工智能专业最低160学分",
            contexts=["人工智能专业最低毕业学分要求为160学分。"],
            auto_improve=False,
        )

        assert result.quality_score > 0
        assert not result.need_regenerate or result.quality_score < 60

    def test_reflect_poor_answer(self):
        """测试反思差答案。"""
        result = self.agent.reflect(query="学分要求", answer="不知道", contexts=[], auto_improve=False)

        assert result.need_regenerate
        assert len(result.suggestions) > 0


class _FakeLLM:
    """替身大模型：按构造时给的内容回话（给 Exception 就抛）。"""

    def __init__(self, reply):
        self._reply = reply

    def invoke(self, prompt):
        if isinstance(self._reply, Exception):
            raise self._reply
        return self._reply


class _FakeFactory:
    def __init__(self, reply):
        self._factory_reply = reply

    def get_llm(self):
        return _FakeLLM(self._factory_reply)


# 一个「规则法看着挺好」的答案：够长、有数字、没有否定词 → 规则分 100。
# 用它才能显出「大模型说它 0 分」与「大模型没参与」的区别。
_GOOD_LOOKING_ANSWER = (
    "根据培养方案，人工智能专业最低毕业学分要求为 160 学分，"
    "其中必修课 120 学分、选修课 40 学分。另外还要求完成实践环节与毕业设计。"
)


class TestScoresAreHonest:
    """第 18 轮：分数必须说真话。

    旧写法 `if llm_score > 0:` 把「大模型给了 0 分」与「大模型没参与」混为一谈，
    实测后果是一个被模型判为 0 分的答案反而拿到 100 分（excellent）、
    且 `need_regenerate=False`——最差的答案拿到最好的评价。
    """

    def _evaluate_with_llm(self, monkeypatch, reply):
        monkeypatch.setattr("app.reflection.LLMFactory", _FakeFactory(reply))
        return AnswerEvaluator().evaluate(
            query="人工智能专业毕业学分要求",
            answer=_GOOD_LOOKING_ANSWER,
            contexts=[],
        )

    def test_real_zero_from_llm_is_counted_not_dropped(self, monkeypatch):
        """大模型给 0 分是**合法结果**，必须计入综合分。"""
        result = self._evaluate_with_llm(monkeypatch, '{"score": 0, "issues": ["答非所问"]}')
        # 规则 100 × 0.4 + 大模型 0 × 0.6 = 40
        assert result.quality_score == 40.0
        assert result.need_regenerate is True
        assert result.quality_level == QualityLevel.POOR

    def test_a_zero_is_not_the_same_as_no_llm(self, monkeypatch):
        """「算了得 0」必须比「没算」低——这是本轮的核心判据。"""
        zero = self._evaluate_with_llm(monkeypatch, '{"score": 0, "issues": []}')
        missing = self._evaluate_with_llm(monkeypatch, RuntimeError("LLM 未配置"))
        assert zero.quality_score < missing.quality_score

    def test_llm_unavailable_still_falls_back_to_rule(self, monkeypatch):
        """大模型不可用时要退回规则法，并且如实说明只用了规则法。"""
        result = self._evaluate_with_llm(monkeypatch, RuntimeError("LLM 未配置"))
        assert result.score_source == "rule"
        assert result.quality_score == 100.0

    def test_score_source_says_who_computed_it(self, monkeypatch):
        """分数要带来源，界面才分得清「模型说它差」与「模型没参与」。"""
        both = self._evaluate_with_llm(monkeypatch, '{"score": 80, "issues": []}')
        assert both.score_source == "rule+llm"
        only_rule = self._evaluate_with_llm(monkeypatch, RuntimeError("boom"))
        assert only_rule.score_source == "rule"

    def test_missing_score_field_is_not_replaced_by_a_made_up_number(self, monkeypatch):
        """JSON 里没有 score 时不许凭空补一个分数。

        旧写法 `result.get("score", 70)` 会造出一个「良好」的分数，
        而事实是**这次没有拿到模型评分**。
        """
        result = self._evaluate_with_llm(monkeypatch, '{"issues": ["只说问题不给分"]}')
        assert result.score_source == "rule"
        assert result.quality_score == 100.0  # 规则分，不是 70 拼出来的 82

    def test_improved_answer_is_returned_to_the_caller(self):
        """改进后的正文要能取到——只回一个 has_improved 等于让这次调用白花。"""
        result = ReflectionResult(
            quality_score=30.0,
            quality_level=QualityLevel.POOR,
            issues=["答案过短"],
            suggestions=["补充细节"],
            need_regenerate=True,
            improved_answer="改进后的完整答案正文",
        )
        payload = result.to_dict()
        assert payload["improved_answer"] == "改进后的完整答案正文"
        assert payload["has_improved"] is True


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
