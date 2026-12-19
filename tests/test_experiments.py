"""数据集实验 / 回归对比 / 合成测试集测试。

覆盖两件容易「看起来对、实际不可靠」的事：
- 合成必须确定性（否则回归对比的基线每次都在变）；
- 配对比较缺数据时必须报不可比（不能静默判平）。

第 131 轮删掉了 `judge_answer`：答案质量评分走 `rag_evaluator`
（有模型时精判、无模型时标 heuristic），那条入口没有任何接口能到达。
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from app.evaluation.experiments import compare_runs, synthesize_dataset


def _scores(values, metric="score"):
    """把分数数组包装成带样本编号的逐样本记录。"""
    return [{"sample_index": index, metric: value} for index, value in enumerate(values)]


class TestSynthesizeDataset:
    """合成测试集。"""

    def test_deterministic_and_longer_than_seed(self):
        """同输入两次结果完全相同，且派生后的条数多于种子。"""
        seeds = [
            {"question": "人工智能专业毕业学分要求", "reference": "最低 160 学分"},
            {"question": "培养方案包含哪些课程", "reference": "必修课与选修课", "contexts": ["培养方案原文"]},
        ]

        first = synthesize_dataset(seeds, variants=2)
        second = synthesize_dataset(seeds, variants=2)

        assert first == second, "合成结果不确定，回归对比的基线无法复现"
        assert len(first) == len(seeds) * 2
        assert len(first) > len(seeds)
        assert all(item["origin"] == "synthetic" for item in first)
        assert [item["variant_of"] for item in first] == [0, 0, 1, 1]
        assert first[0]["reference"] == "最低 160 学分", "reference 未被保留"
        assert first[2]["contexts"] == ["培养方案原文"]
        for item in first:
            seed_question = seeds[item["variant_of"]]["question"]
            assert item["question"] != seed_question
            assert item["question"].endswith(seed_question), "改写应保留原问题语义"

    def test_empty_seed_rejected(self):
        """空种子必须报错，而不是返回空列表假装成功。"""
        with pytest.raises(ValueError):
            synthesize_dataset([], variants=2)


class TestCompareRuns:
    """配对比较。"""

    def test_a_wins_all_samples(self):
        result = compare_runs(_scores([0.9, 0.8, 0.7]), _scores([0.1, 0.2, 0.3]))

        metric = result["metrics"]["score"]
        assert result["winner"] == "a"
        assert metric["winner"] == "a"
        assert (metric["wins_a"], metric["wins_b"], metric["ties"]) == (3, 0, 0)
        assert metric["delta"] > 0

    def test_b_wins_all_samples(self):
        result = compare_runs(_scores([0.1, 0.2]), _scores([0.9, 0.8]))

        metric = result["metrics"]["score"]
        assert result["winner"] == "b"
        assert metric["winner"] == "b"
        assert (metric["wins_a"], metric["wins_b"]) == (0, 2)
        assert metric["delta"] < 0

    def test_mixed_wins_tie_counts_ties(self):
        """胜负相抵：平局要单独计入 ties，winner 为 tie。"""
        result = compare_runs(_scores([0.9, 0.5, 0.1]), _scores([0.1, 0.5, 0.9]))

        metric = result["metrics"]["score"]
        assert (metric["wins_a"], metric["wins_b"], metric["ties"]) == (1, 1, 1)
        assert metric["winner"] == "tie"
        assert result["winner"] == "tie"
        assert result["significant"] is False

    def test_all_ties_are_not_a_win(self):
        """全平局不是任何一方的优势。"""
        result = compare_runs(_scores([0.5, 0.5]), _scores([0.5, 0.5]))

        metric = result["metrics"]["score"]
        assert metric["ties"] == 2
        assert metric["wins_a"] == metric["wins_b"] == 0
        assert result["winner"] == "tie"

    def test_missing_per_sample_raises(self):
        """缺逐样本数据必须报错，不能拿汇总指标静默判平。"""
        with pytest.raises(ValueError):
            compare_runs([], _scores([0.5]))
        with pytest.raises(ValueError):
            compare_runs(_scores([0.5]), [])

    def test_no_common_metric_raises(self):
        """两份数据没有共同指标时同样不可比。"""
        with pytest.raises(ValueError):
            compare_runs([{"sample_index": 0, "faithfulness": 0.8}], [{"sample_index": 0, "accuracy": 0.6}])

    def test_missing_side_value_is_not_a_tie(self):
        """只有一边有分数时不算平局，而是不参与配对。"""
        with pytest.raises(ValueError):
            compare_runs([{"sample_index": 0, "score": 0.8}], [{"sample_index": 0}])


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    """独立临时 SQLite + 完整应用，避免污染开发库。"""
    import os

    db_path = tmp_path_factory.mktemp("experiment_db") / "test_experiments.db"
    old_url = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = f"sqlite:///{db_path.as_posix()}"

    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as c:
        yield c

    if old_url is None:
        os.environ.pop("DATABASE_URL", None)
    else:
        os.environ["DATABASE_URL"] = old_url


class TestExperimentAPI:
    """实验创建 → 追加 run → 配对比较全链路。"""

    SAMPLES = [
        {"question": "人工智能专业毕业学分要求", "reference": "最低 160 学分"},
        {"question": "培养方案包含哪些课程", "reference": "必修课与选修课"},
    ]

    def test_create_run_compare_flow(self, client):
        resp = client.post(
            "/api/evaluation/experiments",
            json={"name": "回归对比实验", "description": "v1 vs v2", "samples": self.SAMPLES},
        )
        assert resp.status_code == 200, resp.text
        created = resp.json()["data"]
        experiment_id = created["id"]
        assert created["sample_count"] == 2

        # 列表不携带测试集明细
        resp = client.get("/api/evaluation/experiments")
        assert resp.status_code == 200
        items = resp.json()["data"]["items"]
        listed = next(item for item in items if item["id"] == experiment_id)
        assert "dataset" not in listed

        # 详情包含测试集
        resp = client.get(f"/api/evaluation/experiments/{experiment_id}")
        assert resp.status_code == 200
        detail = resp.json()["data"]
        assert len(detail["dataset"]) == 2
        assert detail["dataset"][0]["question"] == self.SAMPLES[0]["question"]
        # 详情必须带上运行记录：前端靠它列出两次 run 供选择，
        # 只给实验和测试集的话，用户还得猜 run id 才能对比。
        assert detail["runs"] == []

        # 追加两次 run
        run_ids = []
        for variant, scores in (("v1", [0.9, 0.8]), ("v2", [0.2, 0.4])):
            resp = client.post(
                f"/api/evaluation/experiments/{experiment_id}/runs",
                json={
                    "variant": variant,
                    "metrics": {"score": sum(scores) / len(scores)},
                    "per_sample": _scores(scores),
                },
            )
            assert resp.status_code == 200, resp.text
            run_ids.append(resp.json()["data"]["id"])

        # 追加后再取详情：run 列表要跟着长出来（前端据此填充两个下拉）
        resp = client.get(f"/api/evaluation/experiments/{experiment_id}")
        runs = resp.json()["data"]["runs"]
        assert [r["id"] for r in runs] == run_ids
        assert [r["variant"] for r in runs] == ["v1", "v2"]

        # 配对比较
        resp = client.get(
            f"/api/evaluation/experiments/{experiment_id}/compare",
            params={"a": run_ids[0], "b": run_ids[1]},
        )
        assert resp.status_code == 200, resp.text
        result = resp.json()["data"]
        metric = result["metrics"]["score"]
        assert metric["delta"] > 0
        assert (metric["wins_a"], metric["wins_b"]) == (2, 0)
        assert result["winner"] == "a"
        assert result["a"]["variant"] == "v1"
        assert result["b"]["variant"] == "v2"

    def test_compare_with_missing_run_returns_404(self, client):
        resp = client.post(
            "/api/evaluation/experiments",
            json={"name": "缺失 run 用例", "samples": self.SAMPLES[:1]},
        )
        experiment_id = resp.json()["data"]["id"]

        resp = client.get(
            f"/api/evaluation/experiments/{experiment_id}/compare",
            params={"a": 999999, "b": 999998},
        )
        assert resp.status_code == 404
        assert "不存在" in resp.text

    def test_compare_without_per_sample_returns_400(self, client):
        """run 只有汇总指标时明确报不可比，而不是返回「打平」。"""
        resp = client.post(
            "/api/evaluation/experiments",
            json={"name": "缺逐样本用例", "samples": self.SAMPLES[:1]},
        )
        experiment_id = resp.json()["data"]["id"]

        run_ids = []
        for variant in ("v1", "v2"):
            resp = client.post(
                f"/api/evaluation/experiments/{experiment_id}/runs",
                json={"variant": variant, "metrics": {"score": 0.5}},
            )
            assert resp.status_code == 200, resp.text
            run_ids.append(resp.json()["data"]["id"])

        resp = client.get(
            f"/api/evaluation/experiments/{experiment_id}/compare",
            params={"a": run_ids[0], "b": run_ids[1]},
        )
        assert resp.status_code == 400
        assert "无法比较" in resp.text

    def test_synthesize_endpoint(self, client):
        """合成端点不落库，返回合成样本。"""
        resp = client.post(
            "/api/evaluation/datasets/synthesize",
            json={"samples": self.SAMPLES, "variants": 2},
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert data["count"] == 4
        assert all(item["origin"] == "synthetic" for item in data["samples"])
        assert all(item["reference"] for item in data["samples"])


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
