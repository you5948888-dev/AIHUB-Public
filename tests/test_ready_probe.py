"""就绪探针的守卫（第 99 轮）。

缺口来自一篇很常见的账：**存活探针与就绪探针合成一个出口**。
`/health` 原先无论依赖通不通都回 200（`app/api/monitor_api.py`），
而 `docker-compose.enterprise.yml` 的 healthcheck 探的是首页 `/` ——
编排系统看见「进程活着」就当成「能接流量」，数据库挂了也照样派流量，
用户看到的是 500 而不是 503，故障还会被读成「业务报错」。

两个探针问的是两个问题：
- `/health`（存活）：还要不要重启这个进程；
- `/ready`（就绪）：现在能不能给它派流量。
合成一个时，答案只能二选一，另一个语义必然被读错（判据同 R83/R84：
一个语义只许有一个出口；这次是**两个语义不许共用一个出口**）。

本组守卫钉住四件事：
1. 依赖健康时 `/ready` 200 且给出逐项 checks；
2. 依赖不通时 `/ready` **503**，且 `/health` 仍是 200（存活语义不被污染）；
3. `/ready` 是探针：免鉴权、也不吃限流配额（否则编排系统会被 401/429 挡住）；
4. compose 的 healthcheck 探的是 `/ready`，不是首页。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    """初始化完成的测试客户端（模块级共享一个临时库）。"""
    import os

    db_path = tmp_path_factory.mktemp("ready_db") / "test_ready.db"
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


class TestMonitorProbePathsAreCitedTruthfully:
    """监控探针的地址只能有一种写法（第 138 轮 W78）。

    取证：全仓 26 处文档/代码把探针写成「`/api` 下 `monitor` 目录里再套
    `health` / `ready` / `info` / `cache`」的四段地址，而
    `app/api/monitor_api.py` 的 `APIRouter()` **不带 prefix**、
    `app/main.py` 也是裸挂 —— 真实地址是 `/health`、`/ready`、`/metrics`、`/info`，
    且**根本没有** `cache` 这个端点（缓存读数在 `/metrics` 的 `cache` 分组里）。
    照文档抄的用户得到的是 404；照文档写的运维脚本探不到服务。

    这一组还是第 135 轮那条教训的第二次命中：**断言抄实现、不抄事实**。
    `tests/test_enterprise_surfaces.py` 以前正断言着那四个幻觉地址
    （`database_cache_probes == [那个假前缀 + health, …]`），
    所以文档、实现、测试三份口径**一起错**，任何一份单独改都会红。
    现在把口径钉在路由表上：地址由 `app.main` 的路由说了算。
    """

    #: 拼出来而不是写成字面量：写成字面量，本文件自己就成了命中（同 M487 的探针写法）。
    _PHANTOM = ("/api/" "monitor/" + "health")
    _CITED = "/api/" + "monitor/"

    def _files(self):
        """要扫的文件：显式列举，不用 rglob('*') 遍历整个仓库
        （`data/`、`logs/`、`.git/` 里可能有几 GB 的产物，那既慢又超出「引用」的范畴）。"""
        groups = [
            (sorted(ROOT.glob("*.md")), ".md"),
            (sorted((ROOT / "docs").glob("*.md")), ".md"),
            (sorted((ROOT / "app").rglob("*.py")), ".py"),
            (sorted((ROOT / "scripts").rglob("*.py")), ".py"),
            (sorted((ROOT / "tests").rglob("*.py")), ".py"),
            (sorted((ROOT / "templates").glob("*.html")), ".html"),
            (sorted((ROOT / "config").glob("*.yaml")), ".yaml"),
            ([ROOT / "config.yaml", ROOT / "docker-compose.enterprise.yml"], None),
        ]
        for files, _ext in groups:
            for p in files:
                if p.exists() and p.is_file():
                    yield p

    def _cited(self, text: str) -> bool:
        return self._CITED in text

    def _scan(self) -> list[str]:
        out = []
        for p in self._files():
            if self._cited(p.read_text(encoding="utf-8", errors="replace")):
                out.append(str(p.relative_to(ROOT)))
        return out

    def test_the_scanner_actually_recognises_a_phantom_citation(self):
        """先证明这把尺子**量得出东西**，再拿它去量全仓。

        没有这一条，`_CITED` 被改成一个永不命中的串（大小写、少个斜杠都算），
        上面那条「全仓干净」就成了空断言 —— 判据同第 135 轮：
        一把只会说「没问题」的尺子等于没有尺子。
        """
        assert self._cited('探针见 "…' + self._PHANTOM + '"')
        assert not self._cited("app/api/monitor_api.py 是**文件路径**，不是地址")
        assert self._CITED in self._PHANTOM, "样本地址与待扫前缀不是同一个串"

    def test_monitor_routes_are_mounted_at_the_root(self):
        from .test_permissions import _all_routes

        from app.main import app as real_app

        paths = {r.path for r in _all_routes(real_app)}
        missing = [p for p in ("/health", "/ready", "/metrics", "/info") if p not in paths]
        assert not missing, f"监控探针的四个根地址少了：{missing}"
        assert not [p for p in paths if p.startswith(self._CITED)], (
            "监控路由又多了 /api/monitor 前缀 —— 所有文档与运维脚本里的探针地址会集体失效，"
            "改代码的同时必须把本仓引用一并改掉"
        )

    def test_no_cache_endpoint_is_cited(self):
        """`/…/cache` 从来没有作为端点存在过：只有 `/metrics` 的 `cache` 分组。"""
        from .test_permissions import _all_routes

        from app.main import app as real_app

        phantom_cache = self._PHANTOM.replace("health", "cache")
        assert phantom_cache not in {r.path for r in _all_routes(real_app)}

    def test_the_phantom_prefix_is_gone_everywhere(self):
        hits = self._scan()
        assert not hits, (
            "这些地方还写着「`/api` 下 `monitor` 目录」那种探针地址（点了必 404）：\n  "
            + "\n  ".join(hits)
        )


class TestReadinessIsItsOwnProbe:
    def test_ready_is_200_with_per_dependency_checks(self, client):
        resp = client.get("/ready")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "ready"
        assert set(body["checks"]) == {"database", "cache"}, body["checks"]

    def test_ready_is_503_when_the_database_is_down(self, client, monkeypatch):
        from app.api import monitor_api as mon

        def boom(*a, **kw):
            raise RuntimeError("db is gone")

        monkeypatch.setattr(mon.DatabaseFactory, "session_scope", boom)
        resp = client.get("/ready")
        assert resp.status_code == 503, (
            f"依赖不通必须回 503（摘流量），实际 {resp.status_code}：{resp.text}"
        )
        body = resp.json()
        assert body["status"] == "not_ready"
        assert "db is gone" in body["checks"]["database"]

    def test_liveness_stays_200_when_dependencies_are_down(self, client, monkeypatch):
        """存活语义不许被就绪语义污染：依赖挂了也**不重启**进程。"""
        from app.api import monitor_api as mon

        def boom(*a, **kw):
            raise RuntimeError("db is gone")

        monkeypatch.setattr(mon.DatabaseFactory, "session_scope", boom)
        resp = client.get("/health")
        assert resp.status_code == 200, (
            "就绪失败把 /health 也拖成非 200 —— 编排系统会对一个修不好的进程反复重启"
        )
        assert resp.json()["status"] == "unhealthy"

    def test_ready_is_503_when_the_cache_is_down(self, client, monkeypatch):
        from app.api import monitor_api as mon

        def boom(*a, **kw):
            raise RuntimeError("cache is gone")

        monkeypatch.setattr(mon.CacheFactory, "get_cache", boom)
        resp = client.get("/ready")
        assert resp.status_code == 503, resp.text
        assert "cache is gone" in resp.json()["checks"]["cache"]


class TestReadinessIsReachableWithoutIdentity:
    """探针由监控/编排系统调用，它们不持有业务 Token。"""

    def test_ready_is_in_the_public_paths(self):
        from app.middleware.auth import _DEFAULT_PUBLIC_PATHS

        assert "/ready" in _DEFAULT_PUBLIC_PATHS, (
            "就绪探针要求凭据 → 编排系统只能看到 401，会把健康实例判成不健康"
        )

    def test_ready_is_exempt_from_rate_limit(self):
        from app.middleware.rate_limit import _DEFAULT_EXEMPT_PATHS

        assert "/ready" in _DEFAULT_EXEMPT_PATHS, (
            "就绪探针吃限流配额 → 高频探活会用完整桶额度，最终 429 误判成不健康"
        )

    def test_config_exempt_list_covers_ready(self):
        import yaml

        cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
        exempt = cfg["rate_limit"]["exempt_paths"]
        assert "/ready" in exempt, "config.yaml 的限流豁免清单漏了 /ready"


class TestOrchestratorProbesReadiness:
    def test_compose_healthcheck_uses_the_readiness_probe(self):
        import yaml

        compose = yaml.safe_load(
            (ROOT / "docker-compose.enterprise.yml").read_text(encoding="utf-8")
        )
        test = " ".join(compose["services"]["app"]["healthcheck"]["test"])
        assert "/ready" in test, (
            f"compose 的 healthcheck 还在探 {test!r} —— 数据库挂了容器照样报 healthy"
        )
