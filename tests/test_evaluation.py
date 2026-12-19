"""RAG评估测试。"""

import sys
from pathlib import Path

import pytest

# 添加项目根目录到路径
sys.path.insert(0, str(Path(__file__).parent.parent))

from app.evaluation import EvalResult, EvalSample, RAGEvaluator, evaluate_rag
from app.evaluation.rag_evaluator import METRIC_INFO, METRIC_WEIGHTS


class TestRAGEvaluator:
    """RAG评估器测试。"""

    def setup_method(self):
        """测试前准备。"""
        self.evaluator = RAGEvaluator()

    def test_context_relevancy(self):
        """测试上下文相关性评估。"""
        query = "人工智能专业毕业学分要求"
        contexts = [
            "人工智能专业最低毕业学分要求为160学分。",
            "今天天气很好。",  # 不相关
        ]

        score = self.evaluator._eval_context_relevancy(query, contexts)

        # 第一个上下文应该有高相关性
        assert score > 0.3

    def test_context_precision(self):
        """测试上下文精确度评估。"""
        query = "学分要求"
        contexts = [
            "人工智能专业最低160学分。",
            "计算机专业最低160学分。",
            "无关内容。",
        ]

        score = self.evaluator._eval_context_precision(query, contexts)
        assert 0 <= score <= 1

    def test_faithfulness(self):
        """测试忠实度评估。"""
        answer = "人工智能专业最低160学分"
        contexts = [
            "人工智能专业毕业要求最低160学分，包含必修课和选修课。",
        ]

        score = self.evaluator._eval_faithfulness(answer, contexts)
        assert score > 0.5  # 数字应该匹配

    def test_answer_relevancy(self):
        """测试答案相关性评估。"""
        query = "人工智能专业毕业学分要求"
        answer = "人工智能专业最低160学分"

        score = self.evaluator._eval_answer_relevancy(query, answer)
        assert score > 0.3

    def test_correctness(self):
        """测试正确性评估。"""
        answer = "最低160学分"
        ground_truth = "160学分"

        score = self.evaluator._eval_correctness(answer, ground_truth)
        assert score > 0.8  # 数字匹配

    def test_evaluate_single(self):
        """测试单样本评估。"""
        result = self.evaluator.evaluate(
            query="人工智能专业学分要求",
            answer="最低160学分",
            contexts=["人工智能专业最低毕业学分要求为160学分。"],
            ground_truth="160学分",
        )

        assert result.overall_score > 0
        assert 0 <= result.context_relevancy <= 1
        assert 0 <= result.faithfulness <= 1

    def test_evaluate_batch(self):
        """测试批量评估。"""
        samples = [
            EvalSample(
                query="人工智能专业学分要求",
                answer="最低160学分",
                contexts=["人工智能专业最低毕业学分要求为160学分。"],
                ground_truth="160学分",
            ),
            EvalSample(
                query="计算机专业学分要求",
                answer="最低160学分",
                contexts=["计算机专业最低毕业学分要求为160学分。"],
            ),
        ]

        result = self.evaluator.evaluate_batch(samples)

        assert result["sample_count"] == 2
        assert "average_scores" in result

    def test_convenience_function(self):
        """测试便捷函数。"""
        result = evaluate_rag(
            query="学分要求",
            answer="160学分",
            contexts=["最低160学分"],
        )

        assert "overall_score" in result


class TestEvalResult:
    """评估结果测试。"""

    def test_to_dict(self):
        """测试转换为字典。"""
        result = EvalResult(
            context_relevancy=0.8,
            faithfulness=0.9,
            overall_score=0.85,
        )

        d = result.to_dict()

        assert d["retrieval"]["context_relevancy"] == 0.8
        assert d["generation"]["faithfulness"] == 0.9
        assert d["overall_score"] == 0.85


class TestScoresAreHonest:
    """分数必须说清「谁算的、哪些没参与」。

    修复前两个缺陷：

    ① ``_calculate_overall_score`` 用 ``if value > 0`` 决定指标是否参与，
       于是**真实的 0 分被当成「没有这个指标」剔除**。实测：一个答案完全跑题、
       忠实度 / 召回 / 相关性全为 0 的样本，界面综合分显示 **43%（黄色「还行」）**，
       真实口径是 **13%（红色）**——虚高 30 个百分点，没有任何一层报错。
    ② ``EvalResult.details`` 声明了却从未被赋值，恒为 ``{}``；界面把规则法的分
       和大模型的分渲染成同一个样子，用户看不出「上下文精确度 60%」是谁算的。

    判据：**「没算这个指标」与「算出来是 0 分」是两件事**，前者退出分母，
    后者必须计入分子；而每个分数都要带上来源与依据。
    """

    def test_real_zero_scores_are_not_dropped(self):
        """真实的 0 分必须参与综合分。"""
        ev = RAGEvaluator()
        r = ev.evaluate(
            query="学分要求",
            answer="今天天气很好，适合出门散步。",
            contexts=["培养方案显示最低毕业学分为 160。"],
            ground_truth="160 学分",
        )
        assert r.faithfulness == 0.0 and r.context_recall == 0.0
        assert r.overall_score < 0.2, f"0 分被剔除，综合分虚高：{r.overall_score}"

    def test_missing_metric_leaves_the_denominator(self):
        """没算的指标退出分母，而不是按 0 分进分子。"""
        ev = RAGEvaluator()
        r = ev.evaluate(query="学分要求", answer="最低 160 学分。", contexts=["最低毕业学分为 160。"])
        m = r.details["metrics"]
        applicable = [k for k, v in m.items() if v["applicable"]]
        assert "correctness" not in applicable, "没给标准答案，正确性不该参与"
        wsum = sum(m[k]["weight"] for k in applicable)
        assert abs(wsum - 0.90) < 1e-9, f"剩余权重和应为 0.90，实际 {wsum}"

        expected = sum(getattr(r, k) * m[k]["weight"] for k in applicable) / wsum
        assert abs(r.overall_score - expected) < 1e-9
        # 旧口径（按 0 分计入、分母 1.0）会更低——两种口径必须不同，否则说明没修
        old = sum(getattr(r, k) * m[k]["weight"] for k in m) / sum(m[k]["weight"] for k in m)
        assert r.overall_score > old

    def test_details_says_who_computed_each_metric(self):
        """每个指标都要写明方法与依据，并用中文名（不许拿内部字段名当标签）。"""
        ev = RAGEvaluator()
        r = ev.evaluate(query="学分要求", answer="最低 160 学分。", contexts=["最低毕业学分为 160。"])
        assert r.details, "details 又变回空的了（声明了却从不赋值）"
        assert set(r.details["metrics"]) == set(METRIC_INFO), "指标集合应与自描述一致"
        for key, info in r.details["metrics"].items():
            assert info["method"] in ("llm", "rule")
            assert info["method_label"] in ("大模型评估", "规则法")
            assert info["basis"], f"{key} 没写计算依据"
            assert info["name"] and not info["name"].isascii(), f"{key} 用内部字段名当了标签"
            assert isinstance(info["applicable"], bool)
        assert isinstance(r.details["llm_available"], bool)
        assert r.details["note"], "没说清大模型可用与否"
        assert r.details["overall_basis"]

    def test_metric_names_have_one_source(self):
        """指标名与权重只能有一份自描述（说明卡片与结果卡片共用）。"""
        from app.api.evaluation_api import get_metrics

        data = get_metrics()["data"]
        assert [m["key"] for m in data["metrics"]] == list(METRIC_INFO), \
            "说明接口与 METRIC_INFO 不是同一份来源（同一个概念两个说法）"
        for m in data["metrics"]:
            assert m["weight"] == METRIC_WEIGHTS[m["key"]]
            assert m["name"] == METRIC_INFO[m["key"]]["name"]
            assert m["rule_basis"] == METRIC_INFO[m["key"]]["rule"]

    def test_batch_average_keeps_zero_scores(self):
        """批量汇总同样不能把真实 0 分丢掉。"""
        ev = RAGEvaluator()
        good = EvalSample(query="学分要求", answer="最低 160 学分。", contexts=["最低毕业学分为 160。"])
        bad = EvalSample(query="学分要求", answer="今天天气不错。", contexts=["最低毕业学分为 160。"])
        agg = ev.evaluate_batch([good, bad])
        assert agg["average_scores"]["faithfulness"] < 1.0, "0 分被剔除，批量均值虚高"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
