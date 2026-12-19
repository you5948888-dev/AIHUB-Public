"""企业页「死表面」的回归守卫（第 129 轮 W47/W73，第 130 轮 W46/W48）。

背景：
- ``/api/enterprise/rate-limiters/stats`` 原来读 ``app/enterprise/rate_limiter.py``，
  那份实现全仓零调用方，页面永远是 0；真正挡请求的是
  ``app/middleware/rate_limit.py``。
- ``/api/enterprise/circuit-breakers`` 只有查看/重置两个接口，没有任何调用方，
  页面永远为空；现在熔断器接在模型调用（``app/runtime/llm.py``）上。
- 第 130 轮：``enterprise/{database,cache,message_queue}.py`` 三套实现
  ``initialize()/start()`` 从未调用，企业页的数据库查询数、Redis 命中率、
  队列条数恒为 0，``/api/enterprise/health`` 还在顶层报 ``healthy``。
  三个模块整族删除，健康/指标只报告真实在跑的审计、限流、熔断、台账。

本文件钉住：统计来自真实流量、第二套限流已删、熔断会因连续失败打开并快速失败、
健康检查不许在组件降级时兜底成 healthy。
"""

import importlib.util
import json
import time
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.cluster_stats import PRUNE_AFTER_SECONDS, STALE_SECONDS, SharedJsonFile
from app.enterprise.audit import audit_logger
from app.enterprise.circuit_breaker import (
    CircuitBreaker,
    CircuitBreakerConfig,
    aggregate_breaker_snapshots,
    circuit_manager,
    publish_breaker_snapshot,
)
from app.middleware.rate_limit import RateLimitMetrics, rate_limit_metrics
from app.runtime.errors import ModelInvocationError
from app.runtime.llm import ChatMessage, OpenAICompatibleChatModel

LIMITER_SYMBOLS = ("rate_limiter", "RateLimiter", "create_rate_limiter", "is_rate_limited", "RateLimitStrategy")

ROOT = Path(__file__).resolve().parents[1]

#: 本文件要量真实限流（conftest 默认把 store 打桩成「永远放行」）。
pytestmark = pytest.mark.real_rate_limit


@pytest.fixture(autouse=True)
def _isolate_process_state():
    """限流计数与熔断器都是进程单例，用例之间必须互不污染。"""
    rate_limit_metrics.reset()
    breakers_before = set(circuit_manager.breakers)
    yield
    rate_limit_metrics.reset()
    for name in list(circuit_manager.breakers):
        if name not in breakers_before:
            circuit_manager.breakers.pop(name, None)


@pytest.fixture
def breaker_config(monkeypatch):
    """把 ``llm.circuit_breaker`` 换成测试参数（``_breaker()`` 每次调用都会读配置）。"""

    def apply(**overrides):
        block = {
            "enabled": True,
            "failure_threshold": 3,
            "success_threshold": 2,
            "timeout_seconds": 60,
            "half_open_max_calls": 2,
        }
        block.update(overrides)

        def fake_get_config(key, default=None):
            if key == "llm":
                return {"circuit_breaker": block}
            return default

        monkeypatch.setattr("app.core.get_config", fake_get_config)
        return block

    return apply


def _enterprise_client() -> TestClient:
    from app.api.enterprise_api import router

    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def _model(provider: str, model: str, handler) -> OpenAICompatibleChatModel:
    return OpenAICompatibleChatModel(
        base="http://example.invalid",
        model=model,
        provider=provider,
        transport=httpx.MockTransport(handler),
        timeout=5,
    )


def _ok_response(request: httpx.Request) -> httpx.Response:
    return httpx.Response(
        200,
        json={"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]},
        request=request,
    )


# --------------------------------------------------------------------------- #
# 限流：只留一套，统计来自真流量
# --------------------------------------------------------------------------- #
class TestRateLimitSurface:
    def test_metrics_follow_real_middleware_traffic(self):
        from app.middleware.rate_limit import RateLimitMiddleware

        app = FastAPI()

        @app.get("/api/probe")
        def probe():  # noqa: ANN202
            return {"ok": True}

        @app.get("/health")
        def health():  # noqa: ANN202
            return {"ok": True}

        app.add_middleware(
            RateLimitMiddleware,
            config={"enabled": True, "api": {"limit": 1, "window_seconds": 60}},
        )

        with TestClient(app) as client:
            assert client.get("/api/probe").status_code == 200
            assert client.get("/api/probe").status_code == 429
            assert client.get("/health").status_code == 200

        snapshot = rate_limit_metrics.snapshot()
        assert snapshot["total_requests"] == 2, snapshot
        assert snapshot["allowed_requests"] == 1, snapshot
        assert snapshot["rejected_requests"] == 1, snapshot
        assert snapshot["exempt_requests"] == 1, snapshot
        assert snapshot["by_scope"]["api"] == {
            "total_requests": 2,
            "allowed_requests": 1,
            "rejected_requests": 1,
        }
        assert snapshot["shared"] is False and snapshot["scope"] == "process"

    def test_enterprise_endpoints_read_the_middleware_source(self):
        with _enterprise_client() as client:
            first = client.get("/api/enterprise/rate-limiters/stats").json()["data"]
            assert first["source"] == "app/middleware/rate_limit.py", first
            assert first["enabled"] is True, first
            # 第 137 轮：面板读的是跨副本合计，不是本进程那一份。
            assert first["shared"] is True and first["scope"] == "cluster", first
            assert first["replicas_seen"] >= 1, first

            before = {key: first[key] for key in ("total_requests", "allowed_requests", "rejected_requests")}
            before_api = dict(first["by_scope"].get("api") or {"allowed_requests": 0})
            before_auth = dict(
                first["by_scope"].get("auth:/api/auth/login") or {"rejected_requests": 0}
            )

            rate_limit_metrics.record_allowed("api")
            rate_limit_metrics.record_rejected("auth:/api/auth/login")

            second = client.get("/api/enterprise/rate-limiters/stats").json()["data"]
            assert second["total_requests"] == before["total_requests"] + 2, second
            assert second["allowed_requests"] == before["allowed_requests"] + 1, second
            assert second["rejected_requests"] == before["rejected_requests"] + 1, second
            assert (
                second["by_scope"]["api"]["allowed_requests"]
                == before_api["allowed_requests"] + 1
            ), second
            assert (
                second["by_scope"]["auth:/api/auth/login"]["rejected_requests"]
                == before_auth["rejected_requests"] + 1
            ), second

            metrics = client.get("/api/enterprise/metrics").json()
            assert metrics["rate_limiter"]["source"] == "app/middleware/rate_limit.py"
            assert metrics["rate_limiter"]["total_requests"] == second["total_requests"]

    def test_second_limiter_implementation_is_gone(self):
        assert importlib.util.find_spec("app.enterprise.rate_limiter") is None
        import app.enterprise as enterprise

        for name in LIMITER_SYMBOLS:
            assert not hasattr(enterprise, name), f"app.enterprise 仍导出第二套限流符号 {name}"

    def test_ui_reads_the_keys_the_apis_actually_return(self):
        """企业页两处字段名必须与后端输出对齐（第 129 轮修掉「失败/成功永远 —」）。"""
        from app.enterprise.circuit_breaker import CircuitBreaker

        stats_keys = set(CircuitBreaker("ui-probe").get_stats())
        assert {"failed_calls", "successful_calls"} <= stats_keys

        source = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
        cb_body = source[source.index("window.entCb=") : source.index("window.resetCb=")]
        assert "b.failed_calls" in cb_body and "b.successful_calls" in cb_body, (
            "字段名必须从 get_stats() 的真实键取，不能只靠注释里写着"
        )
        # 第 137 轮：熔断表读的是跨副本合并视图，重置只作用于当前副本，界面必须说清。
        assert "resp.cluster" in cb_body and "replicas_seen" in cb_body, cb_body
        assert "重置只作用于当前副本" in cb_body, cb_body

        rl_body = source[source.index("window.entRl=") : source.index("window.entBill=")]
        for key in ("by_scope", "exempt_requests", "shared", "enabled", "replicas_seen"):
            assert key in rl_body, f"限流页没读 {key}：界面会漏掉这些真实字段"
        assert "全站合计" in rl_body, "界面必须交代「跨副本合计」的口径"
        assert "秒心跳" in rl_body, "界面必须说明读数最多滞后一个心跳周期"


# --------------------------------------------------------------------------- #
# 第 130 轮：未初始化的企业栈已删，健康/指标只报告真实组件
# --------------------------------------------------------------------------- #
class TestEnterpriseStacksAreReal:
    def test_uninitialized_stacks_and_helpers_are_gone(self):
        """三个模块与实际从未被调用的便捷函数一起删除，不许漂回来。"""
        import app.core as core
        import app.core.database as core_database
        import app.enterprise as enterprise

        for module in (
            "app.enterprise.database",
            "app.enterprise.cache",
            "app.enterprise.message_queue",
        ):
            assert importlib.util.find_spec(module) is None, f"{module} 又回来了：它从未被初始化过"

        for name in (
            "DatabaseManager",
            "db_manager",
            "get_read_session",
            "get_write_session",
            "RedisManager",
            "redis_manager",
            "MessageQueue",
            "message_queue",
            "publish_event",
            "publish_task",
        ):
            assert not hasattr(enterprise, name), f"app.enterprise 仍导出已删除的 {name}"

        assert not hasattr(core, "get_db_session")
        assert not hasattr(core_database, "get_db_session"), "零消费的一行转手又回来了"

    def test_health_only_lists_live_components(self):
        with _enterprise_client() as client:
            body = client.get("/api/enterprise/health").json()

        assert set(body["components"]) == {"audit", "rate_limiter", "circuit_breaker"}, body
        for fake in ("database", "redis", "message_queue"):
            assert fake not in body["components"], f"{fake} 重新冒充企业组件"
        assert body["message_queue"] == {
            "enabled": False,
            "reason": "没有异步事件链路；不提供恒为 0 的队列统计",
        }, body["message_queue"]
        assert body["database_cache_probes"] == ["/health", "/ready"]
        assert body["status"] == "healthy" and body["degraded"] == [], body

    def test_the_cited_probe_paths_are_real_routes(self):
        """健康检查里指出去的探针地址，必须真能在路由表上命中。

        第 138 轮取证：这个字段以前写的是「`/api` 下 `monitor` 目录里的
        `health` 与 `ready`」—— 而 monitor 路由挂在**应用根**上，没有
        `/api` 前缀（`app/api/monitor_api.py` 的 `APIRouter()` 不带 prefix）。
        也就是说企业健康检查把用户指向两个必然 404 的地址，而这条幻觉一直被
        上面那句同样的幻觉断言钉着：**断言抄的是实现，不是路由表**。
        现在改成对表核对，路由名再变就会红（同 `tests/test_ready_probe.py`
        的 `TestMonitorProbePathsAreCitedTruthfully`，那里还钉着全仓不许再出现那个假前缀）。
        """
        from .test_permissions import _all_routes

        from app.main import app as real_app

        paths = {r.path for r in _all_routes(real_app)}
        with _enterprise_client() as client:
            probes = client.get("/api/enterprise/health").json()["database_cache_probes"]
        missing = [p for p in probes if p not in paths]
        assert not missing, f"健康检查指向了不存在的地址：{missing}"
        for p in probes:
            assert p in {"/health", "/ready", "/metrics", "/info"}, f"{p} 不是监控探针"

    def test_health_degrades_when_a_breaker_is_open(self):
        """熔断打开是**真实**的降级信号；顶层不许继续报 healthy。"""
        breaker = CircuitBreaker("ui-health-probe", CircuitBreakerConfig(failure_threshold=1))
        breaker.record_failure()
        circuit_manager.breakers[breaker.name] = breaker

        with _enterprise_client() as client:
            body = client.get("/api/enterprise/health").json()

        assert body["components"]["circuit_breaker"]["status"] == "degraded", body
        assert body["components"]["circuit_breaker"]["open_names"] == ["ui-health-probe"], body
        assert body["status"] == "degraded", body
        assert body["degraded"] == ["circuit_breaker"], body

    def test_health_degrades_when_audit_persistence_fails(self):
        before = audit_logger.stats["persist_failures"]
        audit_logger.stats["persist_failures"] = before + 1
        try:
            with _enterprise_client() as client:
                body = client.get("/api/enterprise/health").json()
        finally:
            audit_logger.stats["persist_failures"] = before

        assert body["components"]["audit"]["status"] == "degraded", body
        assert body["status"] == "degraded" and body["degraded"] == ["audit"], body

    def test_metrics_lists_only_live_sources(self):
        with _enterprise_client() as client:
            body = client.get("/api/enterprise/metrics").json()

        assert set(body) == {"audit", "rate_limiter", "circuit_breakers", "billing"}, body
        for fake in ("database", "redis", "message_queue"):
            assert fake not in body, f"指标又读回已删除的 {fake} 实现"

    def test_overview_cards_read_only_live_keys(self):
        source = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
        body = source[source.index("window.entOverview=") : source.index("window.entRbac=")]
        for label in ("审计日志", "用量台账", "限流请求", "熔断器"):
            assert label in body, f"总览卡片缺 {label}"
        for fake in ("数据库查询", "Redis 命中率", "消息队列"):
            assert fake not in body, f"总览又显示恒为 0 的 {fake} 卡片"


# --------------------------------------------------------------------------- #
# 熔断：接在模型调用上，失败会打开、打开后快速失败
# --------------------------------------------------------------------------- #
class TestLlmCircuitBreaker:
    @pytest.mark.asyncio
    async def test_breaker_trips_and_fast_fails_without_more_upstream_calls(self, breaker_config):
        breaker_config(failure_threshold=3)
        name = "llm:pytest-trip:model-trip"
        calls: list[int] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(1)
            return httpx.Response(500, text="boom", request=request)

        model = _model("pytest-trip", "model-trip", handler)
        for _ in range(3):
            with pytest.raises(ModelInvocationError):
                await model.acomplete([ChatMessage(role="user", content="hi")])

        breaker = circuit_manager.breakers[name]
        assert breaker.get_stats()["state"] == "open"
        assert breaker.get_stats()["failed_calls"] == 3

        with pytest.raises(ModelInvocationError) as excinfo:
            await model.acomplete([ChatMessage(role="user", content="hi")])
        assert "熔断" in str(excinfo.value)
        assert len(calls) == 3, "打开之后不许再打上游"

        # 企业页的熔断器列表读的是同一个管理器：入口与能力必须对得上。
        with _enterprise_client() as client:
            stats = client.get("/api/enterprise/metrics").json()["circuit_breakers"]
        assert stats[name]["state"] == "open"
        assert stats[name]["failed_calls"] == 3

    @pytest.mark.asyncio
    async def test_success_resets_failure_count(self, breaker_config):
        breaker_config(failure_threshold=3)
        state = {"fail": True}

        def handler(request: httpx.Request) -> httpx.Response:
            if state["fail"]:
                return httpx.Response(500, text="boom", request=request)
            return _ok_response(request)

        model = _model("pytest-success", "model-success", handler)
        with pytest.raises(ModelInvocationError):
            await model.acomplete([ChatMessage(role="user", content="hi")])

        breaker = circuit_manager.breakers["llm:pytest-success:model-success"]
        assert breaker.failure_count == 1
        assert breaker.get_stats()["state"] == "closed"

        state["fail"] = False
        response = await model.acomplete([ChatMessage(role="user", content="hi")])
        assert response.content == "ok"
        assert breaker.failure_count == 0, "一次成功必须把连续失败计数清零"
        assert breaker.get_stats()["successful_calls"] == 1

    @pytest.mark.asyncio
    async def test_client_errors_do_not_trip_the_breaker(self, breaker_config):
        breaker_config(failure_threshold=2)
        calls: list[int] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(1)
            return httpx.Response(400, text="bad request", request=request)

        model = _model("pytest-4xx", "model-4xx", handler)
        for _ in range(4):
            with pytest.raises(ModelInvocationError):
                await model.acomplete([ChatMessage(role="user", content="hi")])

        assert len(calls) == 4, "4xx 不该被熔断挡住"
        stats = circuit_manager.breakers["llm:pytest-4xx:model-4xx"].get_stats()
        assert stats["state"] == "closed"
        assert stats["failed_calls"] == 0

    @pytest.mark.asyncio
    async def test_disabled_config_keeps_calling_upstream(self, breaker_config):
        breaker_config(enabled=False, failure_threshold=1)
        calls: list[int] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(1)
            return httpx.Response(503, text="down", request=request)

        model = _model("pytest-off", "model-off", handler)
        for _ in range(3):
            with pytest.raises(ModelInvocationError):
                await model.acomplete([ChatMessage(role="user", content="hi")])

        assert len(calls) == 3
        assert "llm:pytest-off:model-off" not in circuit_manager.breakers

    @pytest.mark.asyncio
    async def test_breaker_opens_only_for_the_same_provider_and_model(self, breaker_config):
        breaker_config(failure_threshold=1)

        def failing(request: httpx.Request) -> httpx.Response:
            return httpx.Response(502, text="bad gateway", request=request)

        bad = _model("pytest-scope", "model-bad", failing)
        good = _model("pytest-scope", "model-good", _ok_response)

        with pytest.raises(ModelInvocationError):
            await bad.acomplete([ChatMessage(role="user", content="hi")])
        assert circuit_manager.breakers["llm:pytest-scope:model-bad"].get_stats()["state"] == "open"

        response = await good.acomplete([ChatMessage(role="user", content="hi")])
        assert response.content == "ok", "别的模型不该被同一条上游的故障牵连"


# --------------------------------------------------------------------------- #
# 第 137 轮：限流/熔断读数的跨副本合计（W72 最后残项）
# --------------------------------------------------------------------------- #
class TestClusterStatsAreShared:
    """计数按**增量**合并进共享文件，面板读全站；心跳只影响「几个副本在报数」。"""

    def test_rate_limit_counts_merge_across_instances(self, tmp_path):
        a = RateLimitMetrics(directory=tmp_path, instance="replica-a", flush_interval=3600)
        b = RateLimitMetrics(directory=tmp_path, instance="replica-b", flush_interval=3600)
        for _ in range(10):
            a.record_allowed("api")
        for _ in range(5):
            b.record_allowed("api")
        for _ in range(2):
            b.record_rejected("auth:/api/auth/login")

        assert a.flush() is True and b.flush() is True
        view = b.snapshot_cluster()
        assert (view["total_requests"], view["allowed_requests"], view["rejected_requests"]) == (17, 15, 2)
        assert view["by_scope"]["api"]["allowed_requests"] == 15, view
        assert view["by_scope"]["auth:/api/auth/login"]["rejected_requests"] == 2, view
        assert view["replicas_seen"] == 2, view
        assert view["shared"] is True and view["scope"] == "cluster", view
        assert [row["instance"] for row in view["instances"]] == ["replica-a", "replica-b"], view

    def test_unflushed_counts_survive_a_failed_write_without_double_counting(self, tmp_path):
        metrics = RateLimitMetrics(directory=tmp_path, instance="replica-a", flush_interval=3600)
        metrics.record_allowed("api")
        real_update = metrics._shared.update
        metrics._shared.update = lambda mutate: None  # type: ignore[method-assign]
        try:
            assert metrics.flush() is False
            # 写失败时增量放回待写队列：本次读数仍是 1，不能变成 0。
            assert metrics.snapshot_cluster()["total_requests"] == 1
        finally:
            metrics._shared.update = real_update  # type: ignore[method-assign]
        assert metrics.flush() is True
        # 重试成功后只记一次，不能把重放当第二笔。
        assert metrics.snapshot_cluster()["total_requests"] == 1

    def test_corrupt_shared_file_is_repaired_not_fatal(self, tmp_path):
        metrics = RateLimitMetrics(directory=tmp_path, instance="replica-a", flush_interval=3600)
        (tmp_path / "rate-limit.json").write_text("{not json", encoding="utf-8")
        metrics.record_allowed("api")
        view = metrics.snapshot_cluster()
        assert view["total_requests"] == 1, view
        payload = json.loads((tmp_path / "rate-limit.json").read_text(encoding="utf-8"))
        assert payload["totals"]["total_requests"] == 1, payload

    def test_stale_instance_drops_out_of_replica_count_but_keeps_its_counts(self, tmp_path):
        metrics = RateLimitMetrics(directory=tmp_path, instance="replica-a", flush_interval=3600)
        for _ in range(3):
            metrics.record_allowed("api")
        metrics.flush()

        payload = json.loads((tmp_path / "rate-limit.json").read_text(encoding="utf-8"))
        payload["instances"]["replica-a"]["updated_at"] = time.time() - STALE_SECONDS * 2
        (tmp_path / "rate-limit.json").write_text(json.dumps(payload), encoding="utf-8")

        # 换一个实例来读：读数方自己会登记心跳，不能拿 replica-a 读它自己的过期心跳。
        reader = RateLimitMetrics(directory=tmp_path, instance="reader", flush_interval=3600)
        view = reader.snapshot_cluster()
        assert [row["instance"] for row in view["instances"]] == ["reader"], view
        assert view["total_requests"] == 3, "副本心跳过期不等于它记过的账作废"

    def test_old_heartbeat_rows_are_pruned_on_publish(self, tmp_path):
        metrics = RateLimitMetrics(directory=tmp_path, instance="replica-a", flush_interval=3600)
        metrics.record_allowed("api")
        metrics.flush()

        payload = json.loads((tmp_path / "rate-limit.json").read_text(encoding="utf-8"))
        payload["instances"]["ghost"] = {
            "pid": 1,
            "updated_at": time.time() - PRUNE_AFTER_SECONDS - 5,
        }
        (tmp_path / "rate-limit.json").write_text(json.dumps(payload), encoding="utf-8")

        metrics.record_allowed("api")
        metrics.flush()
        payload = json.loads((tmp_path / "rate-limit.json").read_text(encoding="utf-8"))
        assert "ghost" not in payload["instances"], payload["instances"]
        assert "replica-a" in payload["instances"], payload["instances"]

    def test_breaker_snapshots_sum_counts_and_report_the_worst_state(self, tmp_path):
        shared = SharedJsonFile("circuit-breakers", tmp_path)
        assert publish_breaker_snapshot(
            shared,
            "replica-a",
            {
                "llm:x": {
                    "state": "closed",
                    "total_calls": 5,
                    "successful_calls": 3,
                    "failed_calls": 2,
                    "rejected_calls": 0,
                    "state_changes": 0,
                }
            },
        ) is not None
        assert publish_breaker_snapshot(
            shared,
            "replica-b",
            {
                "llm:x": {
                    "state": "open",
                    "total_calls": 4,
                    "successful_calls": 0,
                    "failed_calls": 4,
                    "rejected_calls": 1,
                    "state_changes": 1,
                }
            },
        ) is not None

        merged, live = aggregate_breaker_snapshots(shared.read())
        row = merged["llm:x"]
        assert row["state"] == "open", "任一副本打开就必须报 open，不能按多数票写 closed"
        assert row["open_instances"] == 1, row
        assert (row["total_calls"], row["failed_calls"], row["rejected_calls"]) == (9, 6, 1), row
        assert row["instances"] == {"replica-a": "closed", "replica-b": "open"}, row
        assert len(live) == 2, live

    def test_cluster_endpoints_report_the_shared_view(self):
        breaker = CircuitBreaker("cluster-api-probe", CircuitBreakerConfig(failure_threshold=99))
        breaker.record_failure()
        circuit_manager.breakers[breaker.name] = breaker
        try:
            with _enterprise_client() as client:
                payload = client.get("/api/enterprise/circuit-breakers").json()
                assert payload["cluster"]["scope"] == "cluster", payload
                assert payload["cluster"]["replicas_seen"] >= 1, payload
                row = payload["data"]["cluster-api-probe"]
                assert row["failed_calls"] == 1, row
                assert row["instances"], "合并视图必须保留各副本自己的状态"

                metrics = client.get("/api/enterprise/metrics").json()
                assert metrics["circuit_breakers"]["cluster-api-probe"]["failed_calls"] == 1
        finally:
            circuit_manager.breakers.pop(breaker.name, None)
