"""鉴权守卫（第 23 轮）。

**修复前实测**（真实服务，PORT=8098，不带任何凭据）：

    GET /api/users                    → 200  直接列出用户名
    GET /api/apikeys                  → 200  直接列出密钥前缀
    GET /api/conversations            → 200  直接列出全部会话
    GET /api/enterprise/billing/usage → 200  直接列出用量

`require_auth` 只挂在 ``/api/auth/me`` 与 ``/api/auth/refresh`` 两个前端
从不调用的接口上，于是 JWT / RBAC / bcrypt 这一整套零件**从来没被真正执行过**。

同时，JWT 密钥取到的是**公开的默认值** ``your-secret-key-change-in-production``
（``config.yaml`` 里根本没有 ``auth`` 段），因此任何人都能自签一个
``{"sub": "forged", "is_admin": true}`` 的 Token 并通过 ``/api/auth/me``。

本文件守住两件事：

1. **密钥不可能等于一个公开值**（与开关无关，无条件成立）；
2. **白名单之外的一切都要凭据**，且白名单必须覆盖「还没有身份时就得能用」
   的路径（页面、探针、登录、状态查询）。
"""

import ast
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from app.core.auth import AuthService, get_user_from_token, resolve_secret_key
from app.core.exceptions import ErrorCode
from app.middleware.auth import (
    _DEFAULT_PUBLIC_PATHS,
    AuthMiddleware,
    auth_status,
    extract_bearer_token,
)

_ROOT = Path(__file__).resolve().parents[1]
_AUTH_PY = _ROOT / "app" / "core" / "auth.py"
_INDEX = _ROOT / "templates" / "index.html"
_RUNTIME = _ROOT / "templates" / "runtime.html"

# 公开的默认密钥：文档、示例、博客、StackOverflow 上到处都是。
# 只要它还能被当作签名密钥，任何人就能伪造管理员 Token。
_PUBLIC_DEFAULT = "your-secret-key-change-in-production"

# 中间件真正会读取的 auth 键。配置里出现别的 = 死配置（写了不生效）。
_CONSUMED_AUTH_KEYS = {
    "enabled",
    "secret_key",
    "algorithm",
    "expire_minutes",
    "account_state_ttl_seconds",
    "public_paths",
    "public_prefixes",
    "blocked_paths",
    "captcha",
}

# 允许免鉴权的 `/api/**`，一个不多一个不少。
# 判据：**用户还没有身份时就得能用**——登录、注册、以及「我该不该登录」。
_PUBLIC_API_ALLOWLIST = {
    "/api/auth/login",
    "/api/auth/register",
    "/api/auth/status",
    "/api/auth/captcha",
}


# ============ 工具 ============


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _code_only(src: str) -> str:
    """去掉注释后的源码。

    断言「某段代码不存在」时必须用它：修复说明里往往会引用旧写法
    （例如「原先是 location.hash」），直接在原文上断言会被自己的注释绊倒。
    """
    out = []
    i = 0
    n = len(src)
    while i < n:
        if src.startswith("/*", i):
            j = src.find("*/", i + 2)
            i = n if j == -1 else j + 2
        elif src.startswith("//", i):
            j = src.find("\n", i)
            i = n if j == -1 else j
        else:
            out.append(src[i])
            i += 1
    return "".join(out)


def _fn_body(src: str, header: str) -> str:
    """取一个函数体（从签名到行首的 ``}``）。"""
    start = src.index(header)
    end = src.find("\n}", start)
    return src[start:] if end == -1 else src[start:end]


def _call_span(src: str, start: int) -> str:
    """从 ``fetch(`` 起取到配对的右括号，用来判断这一次调用带没带凭据。"""
    i = src.index("(", start)
    depth = 0
    while i < len(src):
        if src[i] == "(":
            depth += 1
        elif src[i] == ")":
            depth -= 1
            if depth == 0:
                return src[start : i + 1]
        i += 1
    return src[start:]


def _fetches_missing(src: str, marker: str) -> list:
    """返回没带 ``marker`` 的 fetch 调用所在行号。"""
    bad = []
    i = src.find("fetch(")
    while i != -1:
        if marker not in _call_span(src, i):
            bad.append(src[:i].count("\n") + 1)
        i = src.find("fetch(", i + 1)
    return bad


def _app(config: dict) -> FastAPI:
    """搭一个最小应用，挂上真实鉴权中间件。"""
    a = FastAPI()

    @a.get("/")
    async def root():  # noqa: ANN202
        return {"ok": True}

    @a.get("/health")
    async def health():  # noqa: ANN202
        return {"ok": True}

    @a.get("/metrics")
    async def metrics():  # noqa: ANN202
        return {"ok": True}

    @a.get("/docs")
    async def docs():  # noqa: ANN202
        return {"ok": True}

    @a.get("/api/auth/status")
    async def status():  # noqa: ANN202
        return {"ok": True}

    @a.post("/api/auth/login")
    async def login():  # noqa: ANN202
        return {"ok": True}

    @a.get("/api/users")
    async def users():  # noqa: ANN202
        return {"ok": True}

    @a.post("/api/things")
    async def things():  # noqa: ANN202
        return {"ok": True}

    @a.get("/chat/stream")
    async def stream():  # noqa: ANN202
        return {"ok": True}

    a.add_middleware(AuthMiddleware, config=config)
    return a


def _token(**claims) -> str:
    payload = {"sub": "admin", "user_id": 1, "is_admin": True}
    payload.update(claims)
    return AuthService.create_access_token(payload)


@pytest.fixture
def active_account(monkeypatch):
    """给中间件一个「真实存在且启用」的账号，并记下它查了几次。

    **为什么可以换掉数据源**：本类测的是中间件的判定逻辑（白名单、401、
    OPTIONS、``request.state``），账号状态从哪来不是它的关注点。真正**回库**
    那条路由 ``tests/test_auth_account_state.py`` 端到端覆盖（真实 app +
    真实账号 + 真实停用 / 降级 / 重置）。

    替换的是 ``_load_account_state``（取数那一步），不是 ``check_identity``
    （判定那一步）——判定逻辑一行都没被绕过。

    返回的列表是调用记录：中间件若不再核对账号状态，用例里的
    ``assert active_account`` 会失败。所以这不是「把被测对象打没了」。
    """
    from app.core import auth as core_auth

    calls: list = []

    def fake(user_id):  # noqa: ANN001
        calls.append(user_id)
        return {
            "found": True,
            "is_active": True,
            "is_admin": True,
            "must_change_password": False,
        }

    monkeypatch.setattr(core_auth, "_load_account_state", fake)
    return calls


class _Req:
    """只为 extract_bearer_token 服务的极简 Request 替身（它只用 .headers）。"""

    def __init__(self, value=None):
        self.headers = {"Authorization": value} if value is not None else {}


# ============ 一、密钥来源 ============


class TestSecretIsNeverAPublicDefault:
    """核心：公开的默认密钥必须**不可能**成为签名密钥。"""

    def test_the_public_default_appears_only_in_the_blacklist(self):
        """它只允许作为黑名单成员存在，不允许出现在任何取值路径上。

        用 AST 而不是字符串计数：注释与文档里**引用**它是应该的
        （那是在解释为什么禁用它），只有出现在**别的字符串字面量**里
        才是危险——那意味着它可能被当成返回值。
        """
        tree = ast.parse(_read(_AUTH_PY))
        blacklist = None
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "_LEAKED_SECRETS" for t in node.targets
            ):
                blacklist = node.value
                break
        assert blacklist is not None, "找不到 _LEAKED_SECRETS，这个用例已失效"

        allowed = {id(n) for n in ast.walk(blacklist)}
        hits = [
            n.lineno
            for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and n.value == _PUBLIC_DEFAULT and id(n) not in allowed
        ]
        assert not hits, (
            f"公开默认密钥出现在第 {hits} 行的字符串字面量里。"
            "它只允许作为黑名单成员存在——出现在任何返回值上，"
            "任何人都能自签一个 is_admin=true 的 Token。"
        )
        assert any(
            isinstance(n, ast.Constant) and n.value == _PUBLIC_DEFAULT for n in ast.walk(blacklist)
        ), "黑名单里必须有它，否则会被当成合法密钥"

    def test_unconfigured_secret_is_random_not_a_default(self, monkeypatch):
        monkeypatch.delenv("AF_JWT_SECRET", raising=False)
        monkeypatch.setattr("app.core.auth.get_config", lambda k, d=None: "" if k == "auth.secret_key" else d)
        key, source = resolve_secret_key()
        assert source == "ephemeral:generated"
        assert key != _PUBLIC_DEFAULT
        assert len(key) >= 32, "随机密钥太短，可被穷举"

    def test_ephemeral_secret_is_stable_within_one_process(self, monkeypatch):
        """不缓存的话，每次调用都生成新密钥，刚签发的 Token 立刻验不过。"""
        monkeypatch.delenv("AF_JWT_SECRET", raising=False)
        monkeypatch.setattr("app.core.auth.get_config", lambda k, d=None: "" if k == "auth.secret_key" else d)
        first, _ = resolve_secret_key()
        second, _ = resolve_secret_key()
        assert first == second, "临时密钥没有缓存——签发的 Token 在同一进程里都验不过"

    def test_env_secret_wins_over_config(self, monkeypatch):
        monkeypatch.setenv("AF_JWT_SECRET", "from-env-abcdefghijklmnopqrst")
        monkeypatch.setattr(
            "app.core.auth.get_config", lambda k, d=None: "from-config" if k == "auth.secret_key" else d
        )
        key, source = resolve_secret_key()
        assert source == "env:AF_JWT_SECRET"
        assert key == "from-env-abcdefghijklmnopqrst"

    def test_config_secret_used_when_env_absent(self, monkeypatch):
        monkeypatch.delenv("AF_JWT_SECRET", raising=False)
        monkeypatch.setattr(
            "app.core.auth.get_config",
            lambda k, d=None: "from-config-abcdefghijklmnop" if k == "auth.secret_key" else d,
        )
        key, source = resolve_secret_key()
        assert source == "config:auth.secret_key"
        assert key == "from-config-abcdefghijklmnop"

    @pytest.mark.parametrize(
        "leaked",
        [_PUBLIC_DEFAULT, "your-secret-key", "secret", "changeme", "change-me", "  Your-Secret-Key  "],
    )
    def test_leaked_secret_is_refused_from_env(self, monkeypatch, leaked):
        """写进环境变量也不能让它生效——否则「换掉默认值」只是换个写法。"""
        monkeypatch.setenv("AF_JWT_SECRET", leaked)
        key, source = resolve_secret_key()
        assert source != "env:AF_JWT_SECRET", f"{leaked!r} 被当成合法密钥接受了"
        assert key.strip().lower() != leaked.strip().lower()

    def test_leaked_secret_is_refused_from_config(self, monkeypatch):
        monkeypatch.delenv("AF_JWT_SECRET", raising=False)
        monkeypatch.setattr(
            "app.core.auth.get_config", lambda k, d=None: _PUBLIC_DEFAULT if k == "auth.secret_key" else d
        )
        key, source = resolve_secret_key()
        assert source != "config:auth.secret_key"
        assert key != _PUBLIC_DEFAULT

    def test_token_forged_with_the_public_default_is_rejected(self, monkeypatch):
        """**修复前的原始症状**：这样造出来的 Token 能通过 /api/auth/me。"""
        import jwt

        monkeypatch.delenv("AF_JWT_SECRET", raising=False)
        monkeypatch.setattr("app.core.auth.get_config", lambda k, d=None: "" if k == "auth.secret_key" else d)
        forged = jwt.encode({"sub": "forged", "user_id": 999, "is_admin": True}, _PUBLIC_DEFAULT, algorithm="HS256")
        assert get_user_from_token(forged) is None, "公开默认密钥仍能伪造出管理员 Token"


class TestTokenParsing:
    def test_valid_token_round_trips(self):
        user = get_user_from_token(_token())
        assert user == {
            "username": "admin",
            "user_id": 1,
            "is_admin": True,
            "must_change_password": False,
        }

    def test_token_carries_the_must_change_password_flag(self):
        """「必须先改口令」要随 Token 走，中间件才拦得住。

        只放在库里不行：中间件在每个请求上跑，加一次查库等于给全部接口加延迟。
        """
        assert get_user_from_token(_token(mcp=True))["must_change_password"] is True

    @pytest.mark.parametrize("bad", [None, "", "garbage", "a.b.c"])
    def test_bad_token_returns_none(self, bad):
        assert get_user_from_token(bad) is None

    def test_token_without_subject_is_not_a_user(self):
        assert get_user_from_token(AuthService.create_access_token({"user_id": 1})) is None

    @pytest.mark.parametrize(
        "header,expected",
        [
            ("Bearer abc", "abc"),
            ("bearer abc", "abc"),
            ("BEARER abc", "abc"),
            ("Bearer   abc  ", "abc"),
            ("Basic abc", None),
            ("Bearer", None),
            ("Bearer ", None),
            (None, None),
        ],
    )
    def test_bearer_extraction(self, header, expected):
        assert extract_bearer_token(_Req(header)) == expected


# ============ 二、中间件 ============


class TestSwitchOffStillSaysSo:
    """显式关掉鉴权时，行为与上报必须一致（D-23-2 留下的「关着要说出来」仍然有效）。

    出厂默认已改为**开启**（第 143 轮 D54），但 `AF_AUTH_ENABLED=false`
    依旧是受支持的本机自用模式：关着可以，**静默关着不行**。
    """

    def test_default_config_leaves_the_app_open(self):
        with TestClient(_app({})) as c:
            assert c.get("/api/users").status_code == 200

    def test_status_reports_off(self, monkeypatch):
        from app.core.config import ConfigFactory

        cfg = ConfigFactory()
        old = cfg.get("auth.enabled")
        try:
            cfg.set("auth.enabled", False)
            assert auth_status()["enabled"] is False
        finally:
            cfg.set("auth.enabled", old if old is not None else False)

    def test_status_and_middleware_read_the_same_switch(self, monkeypatch):
        """两处各读一次配置，迟早分叉成「一个说开着、一个说关着」。"""
        from app.core.config import ConfigFactory

        cfg = ConfigFactory()
        old = cfg.get("auth.enabled")
        try:
            cfg.set("auth.enabled", True)
            assert auth_status()["enabled"] is True
            assert AuthMiddleware(FastAPI()).enabled is True
        finally:
            cfg.set("auth.enabled", old if old is not None else False)

    def test_status_never_leaks_the_secret(self):
        st = auth_status()
        assert set(st) == {"enabled", "secret_source", "secret_is_ephemeral"}
        assert AuthService.get_secret_key() not in json.dumps(st)


class TestEnabledMiddleware:
    def test_business_endpoints_require_credentials(self):
        with TestClient(_app({"enabled": True})) as c:
            for method, path in (
                ("get", "/api/users"),
                ("post", "/api/things"),
                ("get", "/chat/stream"),
            ):
                r = getattr(c, method)(path)
                assert r.status_code == 401, f"{method.upper()} {path} 未鉴权却放行了"

    def test_whitelist_stays_reachable_without_identity(self):
        """白名单里的东西必须「还没有身份时」就能用，否则连登录的机会都没有。"""
        with TestClient(_app({"enabled": True})) as c:
            for path in ("/", "/health", "/metrics", "/api/auth/status", "/docs"):
                assert c.get(path).status_code != 401, f"{path} 被挡住了"
            assert c.post("/api/auth/login").status_code != 401

    def test_valid_token_passes(self, active_account):
        with TestClient(_app({"enabled": True})) as c:
            r = c.get("/api/users", headers={"Authorization": "Bearer " + _token()})
            assert r.status_code == 200
        assert active_account, "中间件没有核对账号状态——Token 里的声明被当成了唯一判据"

    @pytest.mark.parametrize("header", [None, "garbage", "Bearer", "Bearer ", "Basic abc"])
    def test_malformed_credentials_are_rejected(self, header):
        headers = {"Authorization": header} if header is not None else {}
        with TestClient(_app({"enabled": True})) as c:
            assert c.get("/api/users", headers=headers).status_code == 401

    def test_forged_token_with_public_default_is_rejected(self):
        import jwt

        forged = jwt.encode({"sub": "forged", "is_admin": True}, _PUBLIC_DEFAULT, algorithm="HS256")
        with TestClient(_app({"enabled": True})) as c:
            assert c.get("/api/users", headers={"Authorization": "Bearer " + forged}).status_code == 401

    def test_401_body_can_be_shown_to_the_user(self):
        """前端读 message / detail。两个都没有 = 用户只看到「Unauthorized」。"""
        with TestClient(_app({"enabled": True})) as c:
            r = c.get("/api/users")
            assert r.status_code == 401
            assert r.json().get("message"), "401 响应没有 message，界面说不出原因"
            assert r.json().get("code") == ErrorCode.UNAUTHORIZED, (
                "401 用了别的错误码 —— 外部脚本按 code 分类时会把它读成参数错误"
            )
            assert r.headers.get("WWW-Authenticate") == "Bearer"

    def test_options_preflight_is_not_blocked(self):
        """预检请求按规范不带凭据，拦了会让浏览器端直接失败。"""
        with TestClient(_app({"enabled": True})) as c:
            assert c.options("/api/users").status_code != 401

    def test_user_is_exposed_to_downstream(self, active_account):
        a = FastAPI()

        @a.get("/api/whoami")
        async def whoami(request: Request):  # noqa: ANN202
            return {"user": getattr(request.state, "user", None)}

        a.add_middleware(AuthMiddleware, config={"enabled": True})
        with TestClient(a) as c:
            r = c.get("/api/whoami", headers={"Authorization": "Bearer " + _token()})
            assert r.json()["user"]["username"] == "admin"


class TestWhitelistConfigSemantics:
    """白名单只能「追加」或「剔除」，不能整体覆盖。"""

    def test_public_paths_appends_rather_than_replaces(self):
        """覆盖语义下，写一个自定义路径会连带把首页和登录接口一起关掉。"""
        mw = AuthMiddleware(FastAPI(), config={"enabled": True, "public_paths": ["/api/custom"]})
        assert mw.is_public("/api/custom")
        assert mw.is_public("/"), "写一个自定义路径不该把首页也关掉"
        assert mw.is_public("/api/auth/login"), "写一个自定义路径不该把登录接口也关掉"

    def test_blocked_paths_can_tighten(self):
        mw = AuthMiddleware(FastAPI(), config={"enabled": True, "blocked_paths": ["/metrics"]})
        assert not mw.is_public("/metrics"), "blocked_paths 必须能关掉内置白名单项"
        assert mw.is_public("/health"), "剔除一个不该影响其它白名单项"

    def test_public_prefixes_appends(self):
        mw = AuthMiddleware(FastAPI(), config={"enabled": True, "public_prefixes": ["/media/"]})
        assert mw.is_public("/media/a.png")
        assert mw.is_public("/static/app.js"), "追加前缀不该顶掉内置前缀"

    def test_ui_assets_prefix_is_public(self):
        """``/ui-assets/`` 是纯前端设计资源，必须免鉴权。

        这类文件只能由 ``<img src>`` 取，而图片请求**带不了 Authorization 头**；
        放进鉴权后面就是「图片全 401」——页面不报错、只在控制台留几行 401，
        界面上看起来是「问答页少东西了，比如图片」（第 227 轮实测 6 张图 naturalWidth 全 0）。
        """
        mw = AuthMiddleware(FastAPI(), config={"enabled": True})
        for p in ("/ui-assets/chat-robot.png", "/ui-assets/chat-bg.jpg", "/ui-assets/chip-upload.png"):
            assert mw.is_public(p), f"{p} 是静态图片，必须免鉴权"
        assert not mw.is_public("/api/analysis/files"), "放开图片不等于放开业务接口"

    def test_default_whitelist_covers_the_no_identity_yet_paths(self):
        for p in (
            "/",
            "/runtime",
            "/health",
            "/metrics",
            "/api/auth/login",
            "/api/auth/register",
            "/api/auth/status",
            "/api/auth/captcha",
        ):
            assert p in _DEFAULT_PUBLIC_PATHS, f"{p} 应默认免鉴权"


# ============ 三、真实应用上的路由覆盖 ============


class TestEveryBusinessRouteIsProtected:
    """枚举真实路由：白名单之外的 /api/** 一律 401。"""

    @pytest.fixture
    def auth_on(self):
        from app.core.config import ConfigFactory
        from app.main import app as real_app

        cfg = ConfigFactory()
        old = cfg.get("auth.enabled")
        cfg.set("auth.enabled", True)
        # 中间件栈是首次启动时构建并缓存的，改了配置必须重建，
        # 否则这个用例会拿着旧的（关闭状态）栈跑，静默变成空断言。
        real_app.middleware_stack = real_app.build_middleware_stack()
        try:
            yield real_app
        finally:
            cfg.set("auth.enabled", old if old is not None else False)
            real_app.middleware_stack = real_app.build_middleware_stack()

    def test_no_business_api_route_is_whitelisted(self, auth_on):
        """用 OpenAPI schema 枚举真实路径。

        **不能用 ``app.routes``**：这个 FastAPI 版本把 ``include_router``
        的结果包成 ``_IncludedRouter`` 惰性对象，``app.routes`` 里直接
        数只有 5 条（实测），看起来「没有路由」——一个静默失效的空断言。
        schema 是路由的最终形态，跨版本稳定。

        允许公开的 ``/api/**`` 只有这四个（登录 / 注册 / 状态查询 / 验证码），
        且必须逐个写出来：新增任何一个都会让本用例失败，逼出一次显式决策。
        """
        mw = AuthMiddleware(FastAPI(), config={"enabled": True})
        paths = sorted(p for p in auth_on.openapi()["paths"] if p.startswith("/api/"))
        assert len(paths) > 150, f"只枚举到 {len(paths)} 个 /api 路径，这个用例可能已经失效"

        leaked = [p for p in paths if mw.is_public(p) and p not in _PUBLIC_API_ALLOWLIST]
        assert not leaked, f"这些业务接口在白名单里，任何人都能读：{leaked}"

        for p in _PUBLIC_API_ALLOWLIST:
            assert mw.is_public(p), f"{p} 应保持免鉴权（登录 / 注册 / 状态查询 / 验证码）"

    def test_the_leaks_found_before_the_fix_are_now_401(self, auth_on):
        """修复前实测这五个接口无凭据即 200。"""
        with TestClient(auth_on) as c:
            for p in (
                "/api/users",
                "/api/agents",
                "/api/knowledge-base/bases",
                "/api/apikeys",
                "/api/conversations",
            ):
                assert c.get(p).status_code == 401, f"{p} 无凭据仍可访问"

    def test_pages_and_probes_still_load(self, auth_on):
        with TestClient(auth_on) as c:
            assert c.get("/").status_code == 200
            assert c.get("/health").status_code == 200
            assert c.get("/api/auth/status").status_code == 200


class TestMeTellsTheSameIdentityAsLogin:
    """``/api/auth/login`` 与 ``/api/auth/me`` 必须是同一个身份形状。

    ``/me`` 原先直接把 Token 里的声明原样返回（只有 ``sub``/``user_id``/
    ``is_admin``，**没有昵称**），而登录响应里有 ``nickname``。于是
    同一个用户在「刚登录」和「刷新之后」显示的名字不一样 ——
    端到端实测：登录后顶栏是「验收账号」，刷新一次变成用户名。
    同一个语义两个来源，迟早对不上。
    """

    @staticmethod
    def _client():
        from fastapi.testclient import TestClient

        from app.main import app as real_app

        return TestClient(real_app)

    def test_me_includes_the_display_name(self):
        # 先起客户端：建表在 lifespan 里，不进去就还没有库可用。
        with self._client() as c:
            uname = f"mecheck{int(time.time() * 1000) % 100000000}"
            created = AuthService.register_user(uname, "pass-123456", nickname="显示名")
            assert created is not None and created.id, "测试账号没建起来"
            token = AuthService.create_access_token({"sub": uname, "user_id": created.id, "is_admin": False})
            r = c.get("/api/auth/me", headers={"Authorization": "Bearer " + token})
            assert r.status_code == 200, r.text[:200]
            data = r.json()["data"]
            assert data.get("nickname") == "显示名", "刷新后拿不到昵称——顶栏会从「显示名」变成用户名"
            assert data.get("username") == uname
            assert data.get("is_admin") is False

    def test_me_rejects_a_token_for_an_account_that_no_longer_exists(self):
        """Token 指向一个不存在的账号时，它就不是一个有效身份。"""
        token = AuthService.create_access_token({"sub": "ghost", "user_id": 999999999, "is_admin": False})
        with self._client() as c:
            r = c.get("/api/auth/me", headers={"Authorization": "Bearer " + token})
        assert r.status_code == 401, f"幽灵账号的 Token 被当成有效身份：{r.status_code}"


# ============ 四、前端接线 ============
class TestFrontendCarriesCredentials:
    def test_api_attaches_the_token(self):
        src = _code_only(_read(_INDEX))
        body = _fn_body(src, "function afAuthHeaders")
        assert "Authorization" in body and "Bearer" in body, "afAuthHeaders 没写 Authorization"
        assert "afToken()" in body
        assert "afAuthHeaders(" in _fn_body(
            src, "async function api("
        ), "api() 没走 afAuthHeaders —— 凭据有两个拼法就迟早漏一个"

    def test_every_raw_fetch_carries_credentials(self):
        """流式 / 上传走原生 fetch，绕过了 api()。少带一处，那处就 401。"""
        bad = _fetches_missing(_read(_INDEX), "afAuthHeaders(")
        assert not bad, f"index.html 第 {bad} 行的 fetch 没带凭据，开启鉴权后会 401"

    def test_runtime_page_carries_credentials(self):
        bad = _fetches_missing(_read(_RUNTIME), "authHeaders(")
        assert not bad, f"runtime.html 第 {bad} 行的 fetch 没带凭据，开启鉴权后会 401"

    def test_401_goes_to_login_instead_of_a_generic_error(self):
        src = _code_only(_read(_INDEX))
        assert "res.status===401" in src, "401 被当成普通错误了"
        assert "afOn401()" in src
        assert "function afOn401" in src

    def test_the_login_request_itself_does_not_re_trigger_the_login_box(self):
        """否则登录失败时会自己套自己，永远关不掉。"""
        assert "__noAuthRetry" in _code_only(_read(_INDEX))

    def test_token_survives_a_reload(self):
        src = _read(_INDEX)
        assert "af-token" in src, "Token 没落到 localStorage——刷新一次就掉登录"
        assert "localStorage" in _code_only(src)

    def test_logout_is_reachable_from_the_ui(self):
        raw = _read(_INDEX)
        assert "afLogout" in _code_only(raw)
        assert 'id="afLogoutBtn"' in raw, "登录了却没有退出入口"


class TestFrontendAuthStates:
    def test_user_area_hidden_when_auth_is_off(self):
        """没开鉴权时摆一个点不动的登录入口，只会让人以为是坏的。"""
        body = _fn_body(_code_only(_read(_INDEX)), "function afRenderUser")
        assert "if(!afAuthEnabled)" in body.replace(" ", "")
        assert "display='none'" in body.replace(" ", "")

    def test_unknown_status_does_not_claim_auth_is_on(self):
        """**拿不到答案 ≠ 答案是「开着」。**

        这里曾经写成「拿不到就当已启用」，理由是「宁可多显示一个登录入口」。
        实测打脸：离线 / 内网受限时状态接口本来就取不到，于是登录墙盖到
        正在渲染的页面上，chat 页 init 抛 TypeError，首屏一片空白——
        比不鉴权还糟。第 126 轮起登录页也一样：状态未知时 boot 继续渲染应用，
        真正的 401 会兜底；登录页只负责如实说明「没问到状态」。
        """
        body = _fn_body(_code_only(_read(_INDEX)), "async function afAuthInit").replace(" ", "")
        assert "afAuthEnabled=false" in body, "状态未知时不能断言鉴权已启用"
        assert "afAuthKnown=false" in body, "状态未知必须留痕（登录页要区分「关着」与「没问到」）"
        assert "afShowLoginGate()" not in body, "afAuthInit 不能直接写登录页——它和 showPage 并发"

    def test_a_401_is_treated_as_proof_that_auth_is_on(self):
        """状态接口可能拿不到，但 401 是服务器亲口说的。"""
        body = _fn_body(_code_only(_read(_INDEX)), "function afOn401").replace(" ", "")
        assert "afAuthEnabled=true" in body, "收到 401 却没把登录入口显示出来"
        assert "afAuthKnown=true" in body, "401 也证明了状态是已知的"

    def test_stale_credentials_are_cleared(self):
        body = _fn_body(_code_only(_read(_INDEX)), "async function afAuthInit")
        assert "afSetToken('')" in body, "失效凭据没清掉，每个请求都会白跑一趟"

    def test_the_login_page_keeps_the_app_rebuildable(self):
        """登录页会盖住应用，所以退出时必须把当前页标记成「未初始化」。

        页面的 DOM 仍在文档里（登录页是 .app 的兄弟节点，不写 #content），
        但用户在登录页上看不到它；重新登录后 showPage 必须重新 init。
        """
        body = _fn_body(_code_only(_read(_INDEX)), "window.afLogout").replace(" ", "")
        assert "p.inited=false" in body, "登录页盖住应用后没标记未初始化，再进这一页会毫无反应"
        assert "afShowLoginGate('已退出登录','info')" in body, "退出登录没有回到登录页"
        assert "toast('已退出登录')" not in body, (
            "退出登录同时又弹 toast：与登录页上的提示重复，还会盖住品牌区"
        )

    def test_there_is_a_full_login_page_not_only_a_modal(self):
        """第 126 轮：用户报告「前端没有做登录界面」。

        原先只有 401 后的弹窗与内容区登录墙——首次访问先看到应用骨架，
        关掉弹窗就只剩加载失败。现在必须有一个**独立的全屏登录页**。
        """
        raw = _read(_INDEX)
        src = _code_only(raw)
        assert 'id="afLoginGate"' in raw, "没有全屏登录页的 DOM"
        assert "afShowLoginGate(" in src, "登录页没有出口函数"
        assert "function afHideLoginGate" in src, "登录页没有关闭路径"
        assert "afLoginShown" in src, "原弹窗仍要保留（会话中途失效时用）"

    def test_the_login_page_is_not_inside_the_content_host(self):
        """登录页必须是 .app 的兄弟节点。#content 是 41 个页面的宿主，
        往里放整页登录会重演第 24 轮「退出登录把应用拆掉」的事故。"""
        raw = _read(_INDEX)
        gate_at = raw.index('id="afLoginGate"')
        app_at = raw.index('<div class="app">')
        assert gate_at < app_at, "登录页被放进了应用骨架里（应在其前面作为兄弟节点）"
        assert 'id="afLoginGate"' not in raw[app_at:], "登录页出现在 .app 内部"

    def test_boot_shows_the_login_page_before_rendering_the_app(self):
        """鉴权开着且未登录时，boot 必须停在登录页：不渲染页面、不发业务请求。"""
        body = _fn_body(_code_only(_read(_INDEX)), "async function boot")
        assert "await afAuthInit()" in body, "boot 没有等鉴权状态——登录页会晚于应用骨架出现"
        assert "afShowLoginGate()" in body, "未登录时 boot 没有显示登录页"
        assert "afStartApp()" in body, "登录成功后没有接续启动应用"
        assert body.index("afShowLoginGate()") < body.index("afStartApp()"), (
            "顺序反了：登录页必须在启动应用之前判断"
        )

    def test_login_page_submits_without_reentering_itself(self):
        body = _fn_body(_code_only(_read(_INDEX)), "window.afGateSubmit")
        assert "/api/auth/login" in body
        assert "__noAuthRetry" in body, "登录请求自己 401 时不能再去弹登录框（自己套自己）"
        assert "afSetToken(" in body, "登录成功没有保存 Token"

    def test_the_login_page_never_stores_the_password(self):
        """「记住密码」也不许把口令明文落盘（第 148 轮改了口径，这条没松）。"""
        src = _code_only(_read(_INDEX))
        assert "AF_REMEMBER_KEY" in src
        assert "afRememberUser(u," in src, "没有把用户名写进「记住」"
        bad = [
            ln.strip()
            for ln in src.split("\n")
            if "localStorage.setItem" in ln and ("pass" in ln.lower() or "口令" in ln)
        ]
        assert not bad, "有口令被写进 localStorage：\n" + "\n".join(bad)

    def test_remember_password_is_kept_as_ciphertext_with_a_non_extractable_key(self):
        """用户要求复选框改成「记住密码」，但口令仍不能以明文躺在 localStorage。

        做法可核对：``af-saved-login`` 里是 AES-GCM 密文，密钥
        ``generateKey(..., false, ...)`` 生成（extractable=false，导不出字节），
        存在 IndexedDB 里；登录成功按勾选状态加密保存 / 清除。
        """
        src = _code_only(_read(_INDEX))
        assert "记住密码" in src, "复选框没有改成「记住密码」"
        assert "记住用户名" not in src, "旧的「记住用户名」字样还在"
        assert "const AF_VAULT_KEY='af-saved-login'" in src, "密文没有固定的存储键"
        assert "generateKey({name:'AES-GCM',length:256},false" in src, (
            "AES-GCM 密钥必须是不可导出的（extractable=false），否则密钥跟着密文一起落盘"
        )
        assert "crypto.subtle.encrypt(" in src and "crypto.subtle.decrypt(" in src, (
            "没有真正加解密，口令只是换了个地方放"
        )
        assert "afRememberLogin(u,p,remember)" in src, "登录成功没有按勾选状态保管口令"

    def test_the_login_page_is_a_real_route(self):
        """`#/login` 必须是登录页自己的地址，而不是「页面不存在」。"""
        src = _code_only(_read(_INDEX))
        assert "if(id==='login')" in src, "hashchange 没有把 #/login 当成登录页"
        assert "wantHash!=='login'" in src, "首屏会把 #/login 当成未知页面 id"

    def test_the_password_can_be_revealed_and_hidden(self):
        src = _code_only(_read(_INDEX))
        assert "window.afGateTogglePass=" in src
        body = _fn_body(src, "window.afGateTogglePass")
        assert "type=" in body and ("'text'" in body or '"text"' in body)
        assert "aria-pressed" in body, "口令可见性按钮没有可读状态"

    def test_login_refetches_the_page_that_had_401ed(self):
        src = _code_only(_read(_INDEX))
        assert "window.afReloadPage" in src
        assert "afReloadPage()" in src, "登录成功后没有重取页面，界面会一直停在空状态"


# ============ 五、配置一致性（§4 门 A） ============


class TestAuthConfigHasNoDeadKeys:
    @pytest.mark.parametrize("path", ["config.yaml", "config/config_enterprise.yaml"])
    def test_auth_block_only_has_consumed_keys(self, path):
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
        block = data.get("auth")
        assert block, f"{path} 缺少 auth 段"
        unknown = set(block) - _CONSUMED_AUTH_KEYS
        assert not unknown, f"{path} 的 auth 含死配置（中间件不读取）：{sorted(unknown)}"

    @pytest.mark.parametrize("path", ["config.yaml", "config/config_enterprise.yaml"])
    def test_jwt_secret_has_exactly_one_home(self, path):
        """``security.jwt`` 之类是死配置：写了不生效，却让人以为改这里有用。"""
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
        sec = data.get("security") or {}
        assert "jwt" not in sec, f"{path} 里还有一份没人读的 security.jwt"

    def test_default_is_on(self):
        """出厂默认必须是**开启**（第 143 轮 D54）。

        旧口径「默认关闭」当初的依据是「引导管理员口令不公开、前端没有登录页」；
        前端自第 126 轮起已有独立登录页，第 148 轮又按用户要求把管理员出厂
        口令固定成 admin/admin123。关闭时界面上连登录入口都不显示，用户会
        以为系统没有登录（第 143 轮的取证正是这个），所以默认为开。
        """
        block = yaml.safe_load(Path("config.yaml").read_text(encoding="utf-8"))["auth"]
        assert block["enabled"] is True, "登录默认被关掉了：启动后没有任何登录入口"

    def test_the_switch_can_be_set_from_the_environment(self, monkeypatch):
        """开关必须能从环境变量设，否则每台机器都得去改仓库里的 config.yaml。"""
        from app.core.config import ConfigFactory

        cfg = ConfigFactory()
        try:
            monkeypatch.setenv("AF_AUTH_ENABLED", "false")
            cfg.reload()
            assert cfg.get("auth.enabled") is False
            monkeypatch.delenv("AF_AUTH_ENABLED", raising=False)
            cfg.reload()
            assert cfg.get("auth.enabled") is True, "撤掉环境变量后没有回到出厂的「开启」"
        finally:
            # 进程级配置是单例：本用例把它 reload 成出厂的「开启」之后若就这么走，
            # 后面所有不发 Token 的 TestClient 套件会集体 401（第 143 轮实测）。
            # 所以先还原 env（回到 conftest 声明的测试前提），再让单例跟着还原。
            monkeypatch.undo()
            cfg.reload()
            assert cfg.get("auth.enabled") is False, (
                "测试前提没有还原：鉴权仍开着，后续 TestClient 会静默 401"
            )


class TestShippedAuthDefaultsAgreeWithEachOther:
    """出厂默认、`.env.example`、测试前提**三处必须说同一件事**（第 143 轮）。

    第 143 轮的现场：`config.yaml` 关着、`.env.example` 也关着、测试从不声明前提 ——
    三处「一致地错」，启动后没有任何登录入口。三处里任意一处单独改回去，
    用户看到的姿态就又和文档不一样了，所以每一处都单独钉一条。
    """

    def _env_example(self) -> dict:
        text = (_ROOT / ".env.example").read_text(encoding="utf-8")
        values = {}
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            values[key.strip()] = value.strip()
        return values

    def test_env_example_ships_the_same_default(self):
        assert self._env_example().get("AF_AUTH_ENABLED") == "true", (
            ".env.example 与 config.yaml 的出厂默认不一致："
            "照着样例启动会得到与出厂不同的安全姿态"
        )

    def test_tests_declare_their_own_premise(self):
        """测试不发 Token；不显式关掉鉴权，27 份 TestClient 套件会整体 401。"""
        src = (_ROOT / "tests" / "conftest.py").read_text(encoding="utf-8")
        assert 'os.environ.setdefault("AF_AUTH_ENABLED", "false")' in src, (
            "conftest 没有在导入 app 之前显式关掉鉴权"
        )


# ============ 六、配置文件真的被读进来了吗 ============


class TestConfigFileIsActuallyRead:
    """第 23 轮查出的更大问题：``config.yaml`` 从来**没有被加载过**。

    ``ConfigFactory.load()`` 全仓只有一处调用，在 ``scripts/init_db.py``，
    而且指向一个不存在的 ``config/config.yaml``。于是
    ``ConfigFactory._config`` 一直是空字典，每一个
    ``get_config("任意键", 默认值)`` 都**静默**返回默认值 ——
    整份 ``config.yaml`` 是死配置：改了不生效，也没有任何地方报错。

    实测（修复前）：``ConfigFactory().to_dict()`` → ``{}``，
    ``get_config("llm.model")`` → ``None``。

    这不是「顺手改一下」：本轮新增的 ``auth`` 段同样读不到，
    开关根本打不开——不修它，本轮的功能就是一份写了不生效的配置。
    """

    def test_a_fresh_process_reads_the_file_without_an_explicit_load(self):
        """用子进程跑。

        同进程里别的用例可能已经触发过加载，那样即使惰性加载被删掉，
        本用例也会因为「别人先加载过」而通过——守卫就废了。
        """
        # **只走 ``get_config()``（= ``get()``），不许再顺手调 ``to_dict()``。**
        # ``to_dict()`` 自己也会 ``_ensure_loaded()``，于是「把 ``get()`` 里的
        # 惰性加载删掉」这件事会被它盖过去 —— 守卫看着是绿的，其实没守住
        # 这条用例声称要守的东西（第 87 轮实测：M154 因此一直「未被抓住」）。
        code = "from app.core.config import get_config;" "print(get_config('server.port'), get_config('llm.model'))"
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(_ROOT),
            env={**os.environ},
            capture_output=True,
            text=True,
            timeout=180,
            encoding="utf-8",
            errors="replace",
        )
        assert proc.returncode == 0, f"新进程里读配置就报错：{proc.stderr[-400:]}"
        parts = proc.stdout.split()
        assert parts, f"子进程没有输出：{proc.stdout!r} {proc.stderr[-200:]!r}"
        assert parts[0] != "None", (
            "新进程里 ``get()`` 没有触发惰性加载（server.port 退回代码默认值）——"
            "config.yaml 又变回一份改了不生效的死配置"
        )
        assert parts[1] != "None", "llm.model 读不到，说明文件没被解析"

    def test_default_paths_do_not_depend_on_the_working_directory(self):
        """以前默认值是裸的 "config.yaml"，从别的目录启动就找不到。"""
        from app.core.config import _DEFAULT_CONFIG_PATH, _DEFAULT_ENV_PATH

        assert Path(_DEFAULT_CONFIG_PATH).is_absolute()
        assert Path(_DEFAULT_CONFIG_PATH).exists(), "默认配置路径指向一个不存在的文件"
        assert Path(_DEFAULT_ENV_PATH).is_absolute()

    def test_a_missing_config_file_says_so(self):
        """找不到配置时不能一声不吭——那正是这次踩坑的原因。

        **断言的是「意图」，不是某一种写法**（第 31 轮修）。
        原先这里钉的是源码里的字面串 ``if instance._config_path.exists()``，
        于是把「状态写在类上还是实例上」这种**与意图无关**的改动也算成失败
        —— 第 31 轮修 ``ConfigFactory`` 的类/实例分叉时，这条守卫就误报了一次。
        同族教训见 §5.27：守卫应断言「有二次确认，且确认先于删除」，
        而不是某个函数名。
        """
        src = _read(_ROOT / "app" / "core" / "config.py")
        body = src[src.index("def load(") :]
        body = body[: body.index("return instance")]

        assert "配置文件不存在" in body, "load() 里没有「配置文件不存在」这条报错"
        head = body[: body.index("配置文件不存在")]
        assert ".exists()" in head, "报错之前没有检查过文件是否存在（无条件报错？）"
        assert "logger" in head and "error" in head, (
            "配置文件不存在时没有打日志——" "「读不到配置」会伪装成「配置就是这些默认值」"
        )


class TestTokenIntegrity:
    """令牌**完整性**：签名 / 过期 / 算法都不该被绕过（第 75 轮）。

    盲区：此前只有「密钥不是公开值」「用公开默认密钥伪造的 Token 被拒」两组，
    走的都是**换密钥**这一条路。而拿不到密钥的攻击者会先试另外三招 ——
    改 payload 不重签、用过期的、换个密钥签 —— 这三条**一条都没测过**。
    """

    def _must_be_rejected(self, token: str) -> None:
        assert AuthService.decode_token(token) is None, "这个 Token 不该验过"
        assert get_user_from_token(token) is None

    def test_tampered_payload_is_rejected(self):
        """改 payload 的 is_admin、签名段原样保留 → 必须验不过。"""
        a = AuthService.create_access_token({"sub": "u", "user_id": 2, "is_admin": False})
        b = AuthService.create_access_token({"sub": "u", "user_id": 2, "is_admin": True})
        head, payload_a, sig = a.split(".")
        payload_b = b.split(".")[1]
        assert payload_b != payload_a, "两次签发的 payload 相同，用例失效"
        self._must_be_rejected(f"{head}.{payload_b}.{sig}")

    def test_expired_token_is_rejected(self):
        from datetime import timedelta

        tok = AuthService.create_access_token(
            {"sub": "u", "user_id": 2, "is_admin": False},
            expires_delta=timedelta(seconds=-5),
        )
        self._must_be_rejected(tok)

    def test_token_signed_with_a_different_key_is_rejected(self):
        import jwt as _jwt

        tok = _jwt.encode(
            {"sub": "u", "user_id": 2, "is_admin": True, "exp": 4102444800},
            "an-attackers-key",
            algorithm=AuthService.get_algorithm(),
        )
        self._must_be_rejected(tok)

    def test_alg_none_is_rejected(self):
        """``alg: none``（无签名）是最老的一招 —— 解码必须钉死算法白名单。"""
        import base64
        import json as _json

        def seg(obj):
            return base64.urlsafe_b64encode(_json.dumps(obj).encode()).rstrip(b"=").decode()

        tok = f"{seg({'alg': 'none', 'typ': 'JWT'})}.{seg({'sub': 'u', 'user_id': 2, 'is_admin': True})}."
        self._must_be_rejected(tok)

    def test_a_tampered_token_is_401_at_the_middleware(self):
        """解码层过了不算数：中间件必须把篡改的 Token 判成 401。"""
        from app.core.config import ConfigFactory
        from app.main import app as real_app

        cfg = ConfigFactory()
        old = cfg.get("auth.enabled")
        cfg.set("auth.enabled", True)
        real_app.middleware_stack = real_app.build_middleware_stack()
        try:
            a = AuthService.create_access_token({"sub": "u", "user_id": 2, "is_admin": False})
            b = AuthService.create_access_token({"sub": "u", "user_id": 2, "is_admin": True})
            head, _, sig = a.split(".")
            tampered = f"{head}.{b.split('.')[1]}.{sig}"
            with TestClient(real_app) as c:
                r = c.get("/api/conversations", headers={"Authorization": "Bearer " + tampered})
            assert r.status_code == 401, f"篡改的 Token 被放行了：{r.status_code}"
        finally:
            cfg.set("auth.enabled", old if old is not None else False)
            real_app.middleware_stack = real_app.build_middleware_stack()


class TestBlockingAuthEndpoints:
    """口令哈希/校验是阻塞调用，不能放在事件循环里。

    回归背景：H3 压测实测 16 并发登录 P50 3.25s，几乎正好是单次 bcrypt
    耗时（≈300ms）× 并发数 —— 请求在事件循环上排队，数据库换成 PostgreSQL
    也一样。判据：登录 / 注册 / 改密必须是同步 ``def``，由 FastAPI 调度到
    线程池；改回 ``async def`` 会重新堵住所有请求。
    """

    def test_password_endpoints_are_sync_functions(self):
        import inspect

        from app.api import auth_api

        for name in ("login", "register", "change_password"):
            fn = getattr(auth_api, name)
            assert not inspect.iscoroutinefunction(
                fn
            ), f"auth_api.{name} 又变回了 async def：bcrypt / 回库会阻塞事件循环"


class TestTokenResponseIsTheSingleShape:
    """W32：三个 Token 出口必须共用同一个 ``response_model``。

    修前 ``TokenResponse`` 定义了却没人用，登录/刷新/改密各自手拼 dict ——
    字段增删靠三处代码自觉，OpenAPI 里也没有响应结构。现在三处都挂
    ``TokenEnvelope``（``data`` 是 ``TokenResponse``，``user`` 可选）。
    """

    def test_the_three_token_routes_share_the_envelope(self):
        from app.api import auth_api

        by_path = {r.path: r for r in auth_api.router.routes}
        for path in ("/api/auth/login", "/api/auth/refresh", "/api/auth/password"):
            route = by_path[path]
            assert route.response_model is auth_api.TokenEnvelope, (
                f"{path} 没挂 TokenEnvelope：Token 响应又回到「手拼 dict」"
            )

    def test_refresh_may_omit_the_user_block(self):
        from app.api import auth_api

        fields = auth_api.TokenResponse.model_fields
        assert "access_token" in fields and "expires_in" in fields
        assert "user" in fields and fields["user"].is_required() is False

    def test_the_envelope_wraps_the_token(self):
        from app.api import auth_api

        assert auth_api.TokenEnvelope.model_fields["data"].annotation is auth_api.TokenResponse
