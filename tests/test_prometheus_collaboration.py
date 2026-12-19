"""Prometheus 指标的语义（第 117 轮：指标由**真实链路**产生，不再只测函数本身）。

监控的坑是「指标没涨」——接口正常但看板永远是一条平线。第 116 轮之前
这里只验证 ``track_*`` 函数能涨；第 117 轮把七个埋点点接进中间件 / 模型 /
工具 / 检索 / 运行器 / 缓存，本文件改为从这些入口驱动并断言计数器。
多智能体协作的真现在 ``agents/runner.py::AgentRunner.run_multi``（第 118 轮删掉
``coordinator.py`` 那条并行栈后，它成为唯一实现），由 ``tests/test_runtime.py``
与 ``tests/test_dispatch_parity.py`` 覆盖。
"""

import pytest
from prometheus_client import REGISTRY

from app.monitoring import prometheus as P


def sample(name, labels):
    value = REGISTRY.get_sample_value(name, labels)
    assert value is not None, f"指标 {name}{labels} 尚不存在"
    return value


class TestPrometheus:
    def test_request_counter_and_latency_are_recorded(self):
        endpoint = "/test/request-metric"
        labels = {"method": "GET", "endpoint": endpoint, "status": "200"}
        before_count = REGISTRY.get_sample_value("http_requests_total", labels) or 0.0

        P.track_request("GET", endpoint, 200, 0.25)

        assert sample("http_requests_total", labels) == before_count + 1
        assert sample("http_request_duration_seconds_count", {"method": "GET", "endpoint": endpoint}) == 1

    def test_rag_query_records_docs_only_when_present(self):
        mode = "metric-test-rag"
        before_docs = REGISTRY.get_sample_value("rag_retrieval_doc_count_count", {}) or 0.0
        P.track_rag_query(mode, 1.5, doc_count=0)
        P.track_rag_query(mode, 2.0, doc_count=4)

        assert sample("rag_query_total", {"mode": mode}) == 2
        assert sample("rag_query_duration_seconds_count", {"mode": mode}) == 2
        assert sample("rag_retrieval_doc_count_count", {}) == before_docs + 1

    def test_llm_and_tool_counters(self):
        P.track_llm_call("metric-model", "chat", 0.3)
        P.track_tool_call("metric-tool", "success", 0.1)
        P.track_tool_call("metric-tool", "error", 0.2)

        assert sample("llm_call_total", {"model": "metric-model", "function": "chat"}) == 1
        assert sample("tool_call_total", {"tool_name": "metric-tool", "status": "success"}) == 1
        assert sample("tool_call_total", {"tool_name": "metric-tool", "status": "error"}) == 1

    def test_agent_and_cache_counters(self):
        P.track_agent_call("metric-agent", "single")
        P.track_cache_hit("metric-cache")
        P.track_cache_miss("metric-cache")

        assert sample("agent_call_total", {"agent_type": "metric-agent", "mode": "single"}) == 1
        assert sample("cache_hit_total", {"cache_type": "metric-cache"}) == 1
        assert sample("cache_miss_total", {"cache_type": "metric-cache"}) == 1

    def test_metrics_payload_and_content_type(self):
        body = P.get_metrics()

        assert isinstance(body, bytes)
        assert b"http_requests_total" in body
        assert P.get_metrics_content_type().startswith("text/plain")

    @pytest.mark.asyncio
    async def test_scripted_llm_call_is_counted_from_the_model_path(self):
        from app.runtime.llm import ScriptedChatModel

        model = ScriptedChatModel(["答"], model_name="metric-scripted")
        labels = {"model": "metric-scripted", "function": "chat"}
        before = REGISTRY.get_sample_value("llm_call_total", labels) or 0.0

        await model.acomplete([{"role": "user", "content": "问"}])

        assert sample("llm_call_total", labels) == before + 1

    def test_cache_get_feeds_hit_and_miss(self):
        from app.core.cache import MemoryCache

        cache = MemoryCache()
        hit = {"cache_type": "memory"}
        hit_before = REGISTRY.get_sample_value("cache_hit_total", hit) or 0.0
        miss_before = REGISTRY.get_sample_value("cache_miss_total", hit) or 0.0

        assert cache.get("metric:cache:probe") is None
        cache.set("metric:cache:probe", {"v": 1}, ttl=60)
        assert cache.get("metric:cache:probe") == {"v": 1}

        assert sample("cache_miss_total", hit) == miss_before + 1
        assert sample("cache_hit_total", hit) == hit_before + 1

    def test_runtime_and_legacy_tool_paths_are_counted(self, monkeypatch):
        from app.runtime.tools import SimpleToolRegistry
        from app.tools.base import ToolRegistry

        class _Tool:
            def __init__(self, name):
                self.name = name

            def validate_parameters(self, **kwargs):
                return kwargs

            def execute(self, **kwargs):
                return kwargs.get("x", 0)

        runtime = SimpleToolRegistry([_Tool("metric-runtime-tool")])
        runtime_labels = {"tool_name": "metric-runtime-tool", "status": "success"}
        before_runtime = REGISTRY.get_sample_value("tool_call_total", runtime_labels) or 0.0
        assert runtime.execute_tool("metric-runtime-tool", x=7) == 7
        assert sample("tool_call_total", runtime_labels) == before_runtime + 1

        legacy_labels = {"tool_name": "metric-legacy-tool", "status": "success"}
        before_legacy = REGISTRY.get_sample_value("tool_call_total", legacy_labels) or 0.0
        monkeypatch.setattr(ToolRegistry, "get_tool", classmethod(lambda cls, name: _Tool(name)))
        assert ToolRegistry.execute_tool("metric-legacy-tool", x=1) == 1
        assert sample("tool_call_total", legacy_labels) == before_legacy + 1

    @pytest.mark.asyncio
    async def test_rag_query_is_counted_from_the_retrieval_entry(self, monkeypatch):
        from app.api import rag_chat_api as R
        from app.rag import retrieval_strategies as S

        monkeypatch.setattr(R, "retrieve_with_mode", lambda *a, **k: ([{"content": "x"}], "bm25"))

        async def fake_apply(query, hits, top_k, strategy, recall, model, score_kind):
            return hits[:top_k], strategy, "已加工"

        monkeypatch.setattr(S, "apply_strategy", fake_apply)
        labels = {"mode": "bm25"}
        before = REGISTRY.get_sample_value("rag_query_total", labels) or 0.0

        hits, mode, applied, _note = await R.retrieve_with_strategy("问题", top_k=1)
        assert (len(hits), mode, applied) == (1, "bm25", "none")

        hits2, mode2, applied2, note2 = await R.retrieve_with_strategy("问题", top_k=1, strategy="mmr")
        assert (len(hits2), mode2, applied2, note2) == (1, "bm25", "mmr", "已加工")

        assert sample("rag_query_total", labels) == before + 2

    @pytest.mark.asyncio
    async def test_agent_run_is_counted_and_unknown_mode_is_normalized(self):
        from app.agents.runner import AgentRunner

        class _Agent:
            id = 1
            name = "编组"
            model = "m"
            temperature = 0.7
            agent_type = "multi"

            def to_dict(self):
                return {"members": [], "collaboration_mode": "bogus", "aggregate_mode": "summary"}

        labels = {"agent_type": "multi", "mode": "unknown"}
        before = REGISTRY.get_sample_value("agent_call_total", labels) or 0.0

        out = await AgentRunner.run(_Agent(), "问题")

        assert out["status"] == "error"
        assert sample("agent_call_total", labels) == before + 1
        assert REGISTRY.get_sample_value("agent_call_total", {"agent_type": "multi", "mode": "bogus"}) is None

