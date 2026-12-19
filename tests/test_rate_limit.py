"""限流守卫（缺口 G16 / G17 / G18）。

背景：限流本来只在「测试环境」被当成噪声处理——``conftest.py`` 直接把
判定打桩成恒放行。但真实产物侧一测就露馅：

    一次 33 个页面的完整浏览 → 247 次请求 → **57 次 429（占 23%）**，
    界面大片「加载失败」。

三个独立缺陷叠在一起：

1. **配额过紧且范围过宽**：默认 100 次 / 60 秒，按 IP 计。企业内网常整栋楼
   共用一个出口 IP，单个用户正常浏览就会超；页面与探针（``/``、``/health``、
   ``/metrics``）也被计入，既无防滥用价值，又会把界面挡在门外。
2. **配置写了不生效**：``config/config_enterprise.yaml`` 声明
   ``rate_limit.global/api/auth``，而中间件读的是 ``default_limit`` /
   ``path_limits``——**整块企业配置是死配置**。
3. **各层共用一个计数器**：``RateLimitStore`` 只按 key 计数，
   ``auth``（5 次 / 60 秒）会被普通接口的请求先耗光，
   用户刚打开页面再登录就会被 429 拒掉。

本文件用 ``@pytest.mark.real_rate_limit`` 保留真实限流实现（见 conftest）。
"""

from pathlib import Path

import pytest
import yaml
from fastapi import Body, FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from app.middleware.rate_limit import (
    _COUNT_FAILURES_ONLY,
    _DEFAULT_EXEMPT_PATHS,
    RateLimitMiddleware,
)

pytestmark = pytest.mark.real_rate_limit

# 中间件真正会读取的键。配置里出现其它键 = 死配置。
_CONSUMED_KEYS = {
    "enabled",
    "default_limit",
    "default_window",
    "global",
    "api",
    "auth",
    "stream",
    "path_limits",
    "exempt_paths",
    "exempt_prefixes",
    # 第 124 轮：副本数。计数器是进程内的，不摊就会随副本数放大（实测 2 副本 0 个 429）。
    "replicas",
}


def _app(config: dict) -> FastAPI:
    """搭一个最小应用，挂上真实限流中间件。"""
    a = FastAPI()

    @a.get("/")
    async def root():  # noqa: ANN202
        return {"ok": True}

    @a.get("/health")
    async def health():  # noqa: ANN202
        return {"ok": True}

    @a.get("/api/things")
    async def things():  # noqa: ANN202
        return {"ok": True}

    @a.post("/api/auth/login")
    async def login(payload: dict = Body(default=None)):  # noqa: ANN202
        # 只有带 ``wrong`` 口令的尝试才失败——用来模拟「猜口令」。
        # 防爆破层要数的是**失败的**尝试，所以测试端点必须能真的失败。
        if isinstance(payload, dict) and payload.get("password") == "wrong":
            return JSONResponse(status_code=401, content={"ok": False})
        return {"ok": True}

    @a.post("/api/auth/register")
    async def register():  # noqa: ANN202
        return {"ok": True}

    @a.get("/api/auth/status")
    async def auth_status():  # noqa: ANN202
        return {"ok": True}

    @a.get("/api/auth/me")
    async def auth_me():  # noqa: ANN202
        return {"ok": True}

    @a.get("/chat/stream")
    async def stream():  # noqa: ANN202
        return {"ok": True}

    a.add_middleware(RateLimitMiddleware, config=config)
    return a


def _login(c: TestClient, *, wrong: bool = False):
    """打一次登录：``wrong=True`` 模拟猜口令（返回 401）。"""
    return c.post(
        "/api/auth/login",
        json={"password": "wrong" if wrong else "right"},
    )


class TestExemptPaths:
    """页面与基础探针不参与限流。"""

    def test_page_and_probes_never_limited(self):
        cfg = {"enabled": True, "global": {"max_requests": 3, "window_seconds": 60}}
        with TestClient(_app(cfg)) as c:
            for _ in range(50):
                assert c.get("/").status_code == 200, "首页被限流——界面会直接打不开"
                assert c.get("/health").status_code == 200, "健康探针被限流——会误报故障"

    def test_default_exempt_covers_page_and_probes(self):
        for p in ("/", "/health", "/metrics"):
            assert p in _DEFAULT_EXEMPT_PATHS, f"{p} 应默认免限流"


class TestQuotaIsUsable:
    """配额必须支撑正常的界面浏览。"""

    def test_normal_burst_is_allowed(self):
        """实测一次完整浏览约 165 请求/分钟；这里放 200 次，不应出现 429。"""
        cfg = {
            "enabled": True,
            "global": {"max_requests": 600, "window_seconds": 60},
            "api": {"max_requests": 600, "window_seconds": 60},
        }
        with TestClient(_app(cfg)) as c:
            codes = {c.get("/api/things").status_code for _ in range(200)}
        assert codes == {200}, f"正常浏览出现限流：{codes}"

    def test_configured_default_supports_browsing(self):
        """``config.yaml`` 的默认配额不能过紧。"""
        rl = yaml.safe_load(Path("config.yaml").read_text(encoding="utf-8"))["rate_limit"]
        assert rl["api"]["max_requests"] >= 300, "api 配额过紧，正常浏览会触发 429"
        assert rl["auth"]["max_requests"] <= 10, "登录接口必须保持严格以防爆破"


class TestAuthStaysStrict:
    """认证接口仍须严格——限流放宽不能把它一起放宽。"""

    def test_failed_logins_are_limited_after_five(self):
        """防爆破：**失败的**尝试累计到 5 次后，第 6 次直接拒绝。"""
        cfg = {"enabled": True, "auth": {"max_requests": 5, "window_seconds": 60}}
        with TestClient(_app(cfg)) as c:
            codes = [_login(c, wrong=True).status_code for _ in range(7)]
        assert codes[:5] == [401] * 5, f"前 5 次失败尝试应放行到业务层：{codes}"
        assert codes[5] == 429, f"第 6 次失败尝试应被限流：{codes}"

    def test_429_body_matches_the_shared_error_shape(self):
        """限流响应也走异常工厂：同一语义只有一套响应体。"""
        cfg = {"enabled": True, "auth": {"max_requests": 5, "window_seconds": 60}}
        with TestClient(_app(cfg)) as c:
            for _ in range(5):
                _login(c, wrong=True)
            r = _login(c, wrong=True)

        assert r.status_code == 429
        body = r.json()
        assert body["status"] == "error"
        assert body["code"] == 1005, "429 没有用 RATE_LIMITED 错误码"
        assert body["message"]
        assert r.headers["X-RateLimit-Remaining"] == "0"
        assert r.headers["Retry-After"] == r.headers["X-RateLimit-Reset"]

    def test_tiers_do_not_share_one_counter(self):
        """普通接口的流量不得消耗登录接口的配额（缺陷 3）。"""
        cfg = {
            "enabled": True,
            "global": {"max_requests": 1000, "window_seconds": 60},
            "api": {"max_requests": 1000, "window_seconds": 60},
            "auth": {"max_requests": 3, "window_seconds": 60},
        }
        with TestClient(_app(cfg)) as c:
            for _ in range(50):
                assert c.get("/api/things").status_code == 200
            codes = [_login(c, wrong=True).status_code for _ in range(4)]
        assert codes[:3] == [401, 401, 401], f"登录配额被其它请求耗光：{codes}"
        assert codes[3] == 429, f"登录接口自身的配额未生效：{codes}"


class TestBruteForceCountsFailuresNotRequests:
    """第 25 轮：防爆破层的计数单位是「失败」，不是「请求」。

    实测（真实服务 + 隔离库）：同一个出口 IP 在 60 秒内做**第 6 次登录**
    就被 429 拒掉。企业内网整栋楼共用一个出口 IP，于是「第 6 个上班的人
    登不进来」——而防爆破层要防的是「猜口令」，**成功登录不是攻击行为**。
    """

    def test_login_is_in_the_failures_only_group(self):
        assert (
            "/api/auth/login" in _COUNT_FAILURES_ONLY
        ), "登录接口若按「请求数」计数，内网共用出口 IP 时正常登录会被限流"

    def test_register_still_counts_every_request(self):
        """注册没有「失败尝试」的概念——建号本身就该有上限。"""
        assert "/api/auth/register" not in _COUNT_FAILURES_ONLY

    def test_successful_logins_never_consume_the_budget(self):
        cfg = {"enabled": True, "auth": {"max_requests": 5, "window_seconds": 60}}
        with TestClient(_app(cfg)) as c:
            codes = [_login(c).status_code for _ in range(30)]
        assert set(codes) == {200}, f"正常登录被限流：{codes}"

    def test_failures_are_still_counted_after_successes(self):
        """成功不计数，但失败照数——放宽不能把防爆破废掉。"""
        cfg = {"enabled": True, "auth": {"max_requests": 3, "window_seconds": 60}}
        with TestClient(_app(cfg)) as c:
            for _ in range(20):
                assert _login(c).status_code == 200
            codes = [_login(c, wrong=True).status_code for _ in range(4)]
        assert codes[:3] == [401, 401, 401], f"失败尝试未被计数：{codes}"
        assert codes[3] == 429, f"失败尝试累计后未触发限流：{codes}"

    def test_a_successful_login_does_not_drop_the_remaining_header(self):
        """成功的登录不该让 ``X-RateLimit-Remaining`` 往下掉。"""
        cfg = {"enabled": True, "auth": {"max_requests": 5, "window_seconds": 60}}
        with TestClient(_app(cfg)) as c:
            first = _login(c)
            second = _login(c)
        assert first.headers["X-RateLimit-Remaining"] == "5", f"成功登录消耗了防爆破配额：{dict(first.headers)}"
        assert second.headers["X-RateLimit-Remaining"] == "5"

    def test_register_is_request_counted(self):
        cfg = {"enabled": True, "auth": {"max_requests": 3, "window_seconds": 60}}
        with TestClient(_app(cfg)) as c:
            codes = [c.post("/api/auth/register").status_code for _ in range(4)]
        assert codes[:3] == [200, 200, 200], f"注册应「请求即计数」：{codes}"
        assert codes[3] == 429, f"注册未按请求计数：{codes}"


class TestLoginBudgetIsNotEatenByPageLoads:
    """状态查询 / 令牌校验不能吃掉登录的防爆破配额（第 23 轮）。

    前端每次打开页面都会调一次 ``/api/auth/status``，带 Token 时还会调
    ``/api/auth/me``。它们和登录共用「5 次 / 60 秒」的桶时，用户刷新几次
    之后就**登不进去**。

    第 23 轮实测：一轮正常的前端验收脚本（注册 1 次 + 登录 2 次 + 三次
    开页面各带一次状态查询）刚好第 6 次撞上 429，界面提示
    「请求过于频繁，请稍后重试」——用户看到的就是「登录坏了」。

    判据不是「路径在不在 /api/auth/ 下」，而是「这个接口会不会拿用户输入的
    口令去比对」。只有 login / register 会。
    """

    def test_page_load_probes_do_not_consume_the_login_budget(self):
        cfg = {
            "enabled": True,
            "api": {"max_requests": 1000, "window_seconds": 60},
            "auth": {"max_requests": 3, "window_seconds": 60},
        }
        with TestClient(_app(cfg)) as c:
            for _ in range(10):
                assert c.get("/api/auth/status").status_code == 200
                assert c.get("/api/auth/me").status_code == 200
            codes = [_login(c, wrong=True).status_code for _ in range(4)]
        assert codes[:3] == [401, 401, 401], f"登录配额被「开页面」的请求耗光：{codes}"
        assert codes[3] == 429, f"登录接口自身的防爆破配额未生效：{codes}"

    @pytest.mark.parametrize("path", ["/api/auth/status", "/api/auth/me", "/api/auth/refresh"])
    def test_only_credential_verifying_paths_use_the_auth_tier(self, path):
        mw = RateLimitMiddleware(FastAPI(), config={"enabled": True})
        assert mw._resolve_limit("/api/auth/login")[0] == "auth:/api/auth/login"
        assert mw._resolve_limit("/api/auth/register")[0] == "auth:/api/auth/register"
        assert mw._resolve_limit(path)[0] == "api", f"{path} 不该吃防爆破配额——它每次开页面都会被调用，会把登录额度耗光"

    def test_login_and_register_do_not_share_one_bucket(self):
        """第 25 轮：两个计数单位不同的接口，不能共用一个计数器。

        `login` 只数失败、`register` 每请求都数。共用一个桶时，
        「一分钟内注册了 5 个账号」会把登录额度一起耗光——
        新同事注册完回到登录页，却被告知「请求过于频繁」。
        """
        cfg = {"enabled": True, "auth": {"max_requests": 3, "window_seconds": 60}}
        with TestClient(_app(cfg)) as c:
            for _ in range(3):
                assert c.post("/api/auth/register").status_code == 200
            assert c.post("/api/auth/register").status_code == 429, "注册自身的配额应生效"
            r = _login(c)
            assert r.status_code == 200, f"注册把登录额度耗光了：{r.status_code} {r.text[:80]}"


class TestConfigIsConsumed:
    """配置与代码必须自洽（缺口 G17）。"""

    def test_tiers_parsed_from_config(self):
        mw = RateLimitMiddleware(
            FastAPI(),
            config={
                "enabled": True,
                "global": {"max_requests": 11, "window_seconds": 22},
                "api": {"max_requests": 33, "window_seconds": 44},
                "auth": {"max_requests": 55, "window_seconds": 66},
                "stream": {"max_requests": 77, "window_seconds": 88},
            },
        )
        assert mw.tiers["global"] == {"limit": 11, "window": 22}
        assert mw.tiers["api"] == {"limit": 33, "window": 44}
        assert mw.tiers["auth"] == {"limit": 55, "window": 66}
        assert mw.tiers["stream"] == {"limit": 77, "window": 88}

    def test_path_routing_picks_most_specific_tier(self):
        mw = RateLimitMiddleware(
            FastAPI(),
            config={
                "global": {"max_requests": 1, "window_seconds": 1},
                "api": {"max_requests": 2, "window_seconds": 2},
                "auth": {"max_requests": 3, "window_seconds": 3},
                "stream": {"max_requests": 4, "window_seconds": 4},
            },
        )
        assert mw._resolve_limit("/api/things")[0] == "api"
        assert mw._resolve_limit("/api/auth/login")[0] == "auth:/api/auth/login"
        assert mw._resolve_limit("/chat/stream")[0] == "stream"
        assert mw._resolve_limit("/metrics")[0] == "global"

    def test_legacy_flat_keys_still_supported(self):
        """旧写法不能因为改版而失效。"""
        mw = RateLimitMiddleware(FastAPI(), config={"default_limit": 7, "default_window": 9})
        assert mw.tiers["global"] == {"limit": 7, "window": 9}
        assert mw.tiers["api"] == {"limit": 7, "window": 9}

    @pytest.mark.parametrize("path", ["config.yaml", "config/config_enterprise.yaml"])
    def test_no_dead_keys_in_config(self, path):
        """配置里不能出现中间件不读取的键——那等于写了不生效。

        ``rate_limit`` 段**必须存在**：早先这里写的是「没有该段就 return」，
        于是把整段配置删掉反而让用例通过——守卫被自己的兜底绕过去了。
        """
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
        block = data.get("rate_limit")
        assert block, f"{path} 缺少 rate_limit 段：整段限流配置丢了，但没有任何地方会报错"
        unknown = set(block) - _CONSUMED_KEYS
        assert not unknown, f"{path} 的 rate_limit 含死配置（中间件不读取）：{sorted(unknown)}"
        for tier in ("global", "api", "auth"):
            assert tier in block, f"{path} 缺少 {tier} 层配置"

    def test_the_consumed_whitelist_itself_is_not_a_dead_claim(self):
        """``_CONSUMED_KEYS`` 是手写的，它自己也会腐烂。

        白名单里多写一个键名 = 「这键写了不生效」这条守卫永远不会红 ——
        与被它守着的 bug 正好是镜像面。逐名回到中间件源码里核一遍。
        """
        source = Path("app/middleware/rate_limit.py").read_text(encoding="utf-8")
        dead = [
            key
            for key in sorted(_CONSUMED_KEYS)
            if f'config.get("{key}"' not in source and f'_tier(config, "{key}"' not in source
        ]
        assert not dead, f"白名单声称这些键被读取，但中间件源码里没有对应的读取：{dead}"


def _rate_request(headers: dict[str, str] | None = None):
    """构造一个最小 Starlette Request，用来直接验证限流键。"""
    from starlette.requests import Request

    raw = [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in (headers or {}).items()]
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/api/things",
            "query_string": b"",
            "headers": raw,
            "client": ("127.0.0.1", 12345),
            "server": ("testserver", 80),
            "scheme": "http",
        }
    )


class TestRateLimitKey:
    """限流键必须区分用户。

    回归背景：原先取 ``Authorization`` 的前 13 个字符，而所有 JWT 的头部
    （``{"alg":"HS256"...}``）完全相同，等于全站登录用户共用一个桶。
    实测 16 并发时 SSE 请求被同桶额度打成 429。
    """

    def test_different_users_do_not_share_a_bucket(self):
        first = _rate_request()
        first.state.user = {"user_id": 1, "username": "alice"}
        second = _rate_request()
        second.state.user = {"user_id": 2, "username": "bob"}

        first_key = RateLimitMiddleware._get_rate_limit_key(first)
        second_key = RateLimitMiddleware._get_rate_limit_key(second)

        assert first_key == "user:1"
        assert second_key == "user:2"
        assert first_key != second_key

    def test_anonymous_request_uses_forwarded_for_first_hop(self):
        request = _rate_request({"X-Forwarded-For": "203.0.113.9, 10.0.0.1"})
        assert RateLimitMiddleware._get_rate_limit_key(request) == "ip:203.0.113.9"

    def test_anonymous_request_without_forwarded_header_uses_client_ip(self):
        request = _rate_request()
        assert RateLimitMiddleware._get_rate_limit_key(request) == "ip:127.0.0.1"
