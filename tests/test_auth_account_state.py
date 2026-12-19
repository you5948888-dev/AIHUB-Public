"""第 29 轮守卫：Token 说明「你是谁」，账号状态说明「你还能不能用」。

**修复前实测**（真实服务、鉴权开启、基线全部 200）：

    管理员停用某账号       → 对方旧 Token 打 4 个业务接口 全部 200
    管理员重置某人口令     → 同上，全部 200
    管理员降级另一个管理员 → 对方打管理接口 GET /api/users 仍然 200

三者同源：Token 里只有 ``sub`` / ``user_id`` / ``is_admin`` / ``mcp`` 四个声明，
而这三件事改的都是**库里的字段**。于是「停用」只挡住了「重新登录」，
「重置口令」只挡住了「下次登录」，「降级」则**完全没生效**——被撤权的管理员
还能自己把自己加回来。

安全动作按下去不生效，比没有这个按钮更糟：它让人以为已经处理完了。

本文件守四件事：

1. **中间件真的回库核对**（不是只看 Token 声明）；
2. **缓存不会让核对变成摆设**——TTL 语义正确，且写穿透失效真的接通了；
3. **查库失败是 fail-closed 且留痕**（不许静默放行，也不许静默踢人）；
4. **每一个改账号状态的地方都做了失效**（漏一个 = 那个动作要等 TTL 才生效）。

关于「数据源可以打桩」：``TestAccountStateCache`` 换掉的是
``_load_account_state``（取数那一步），判定逻辑一行没绕过——测缓存本来就该
给它一个假的取数器。真正**回库**那条路由
``TestIdentityIsTakenFromTheDatabase`` 端到端覆盖。
"""

import ast
import logging
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from app.core.auth import (
    AccountStateUnavailable,
    AuthService,
    account_state_ttl,
    get_account_state,
    invalidate_account_state,
)
from app.core.exceptions import ErrorCode

_ROOT = Path(__file__).resolve().parents[1]
_USER_API = _ROOT / "app" / "api" / "user_api.py"
_CORE_AUTH = _ROOT / "app" / "core" / "auth.py"
_MIDDLEWARE = _ROOT / "app" / "middleware" / "auth.py"

# 账号不存在 / 已停用时，中间件与 `/api/auth/me` 必须说同一句话。
# 两处各写一套说辞，迟早分叉成「一个说停用、一个说未登录」，
# 而界面会把它们原样显示给用户。
_SAME_REASON = "账号不存在或已停用"


# ============ 工具 ============


def _function_source(path: Path, name: str) -> str:
    """取某个函数（或方法）的源码片段。"""
    src = path.read_text(encoding="utf-8")
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return ast.get_source_segment(src, node) or ""
    raise AssertionError(f"{path} 里找不到函数 {name}")


@pytest.fixture
def ttl(monkeypatch):
    """改账号状态缓存 TTL，用完还原。"""

    def _set(seconds):
        from app.core.config import ConfigFactory

        cfg = ConfigFactory()
        old = cfg.get("auth.account_state_ttl_seconds")
        cfg.set("auth.account_state_ttl_seconds", seconds)
        return lambda: cfg.set("auth.account_state_ttl_seconds", old)

    return _set


def _app():
    from app.main import app as real_app

    return real_app


@pytest.fixture
def auth_on(ttl):
    """打开鉴权并重建中间件栈，**且把 TTL 设为 0（不缓存）**。

    这一档专门用来验「中间件到底有没有回库」：关掉缓存之后，
    库里的任何改动都应该在下一次请求上立刻可见——
    如果它没回库，这些用例会直接失败。
    """
    from app.core.config import ConfigFactory

    cfg = ConfigFactory()
    old = cfg.get("auth.enabled")
    cfg.set("auth.enabled", True)
    restore_ttl = ttl(0)
    app = _app()
    app.middleware_stack = app.build_middleware_stack()
    try:
        yield app
    finally:
        restore_ttl()
        cfg.set("auth.enabled", old if old is not None else False)
        app.middleware_stack = app.build_middleware_stack()


@pytest.fixture
def auth_on_cached(ttl):
    """打开鉴权，**TTL 设成一个很长的值**。

    这一档专门用来验「写穿透失效接通了没有」：缓存长期有效，于是
    只有真的调用了 ``invalidate_account_state``，改动才会立刻生效。
    漏掉失效的话，用例**必然**失败——这是它比 ``auth_on`` 强的地方。
    """
    from app.core.config import ConfigFactory

    cfg = ConfigFactory()
    old = cfg.get("auth.enabled")
    cfg.set("auth.enabled", True)
    restore_ttl = ttl(300)
    app = _app()
    app.middleware_stack = app.build_middleware_stack()
    try:
        yield app
    finally:
        restore_ttl()
        cfg.set("auth.enabled", old if old is not None else False)
        app.middleware_stack = app.build_middleware_stack()


def _register(prefix: str, is_admin: bool = False):
    """建一个**真实**账号，返回 ``(username, user_id)``。

    **必须在 TestClient 上下文里调用**：建表在应用的 lifespan 里。
    """
    import time

    from app.core.database import DatabaseFactory
    from app.models import User

    name = f"{prefix}{int(time.time() * 1000) % 100000000}"
    user = AuthService.register_user(name, "init-pass-123")
    assert user is not None, "测试账号没建起来"
    if is_admin:
        with DatabaseFactory.session_scope() as s:
            s.query(User).filter(User.id == user.id).first().is_admin = True
    invalidate_account_state(user.id)
    return name, user.id


def _drop(name: str) -> None:
    """删掉测试账号。**必须在 TestClient 上下文里调用**。"""
    from app.core.database import DatabaseFactory
    from app.models import User

    with DatabaseFactory.session_scope() as s:
        row = s.query(User).filter(User.username == name).first()
        if row is not None:
            invalidate_account_state(row.id)
            s.delete(row)


def _token(name: str, uid: int, is_admin: bool = True, **claims) -> str:
    payload = {"sub": name, "user_id": uid, "is_admin": is_admin, "mcp": False}
    payload.update(claims)
    return AuthService.create_access_token(payload)


def _set_field(uid: int, **fields) -> None:
    """直接改库（绕过接口），并清缓存。

    绕过接口是有意的：这些用例要验的是**中间件有没有回库**，
    不是接口有没有失效缓存——后者由 ``TestWriteThroughInvalidation`` 验。
    既然绕过了接口，失效就得自己来。
    """
    from app.core.database import DatabaseFactory
    from app.models import User

    with DatabaseFactory.session_scope() as s:
        row = s.query(User).filter(User.id == uid).first()
        for k, v in fields.items():
            setattr(row, k, v)
    invalidate_account_state(uid)


def _headers(token: str) -> dict:
    return {"Authorization": "Bearer " + token}


# ============ 一、缓存语义 ============


class TestAccountStateCache:
    """缓存是**优化**，不是判据。它错了两头都会出问题：

    - 该过期不过期 → 停用晚生效（本轮要修的就是这个）；
    - 该缓存不缓存 → 每请求一次查询（``get_profile`` 实测 0.442 ms）；
    - ``ttl=0`` 被当成「永不过期」→ 配了等于没配，而且是**反的**。
    """

    @pytest.fixture
    def counter(self, monkeypatch):
        """假的取数器，顺便记次数。"""
        from app.core import auth as core_auth

        calls: list = []
        state = {"found": True, "is_active": True, "is_admin": True, "must_change_password": False}

        def fake(user_id):  # noqa: ANN001
            calls.append(user_id)
            return dict(state) if state["found"] else None

        monkeypatch.setattr(core_auth, "_load_account_state", fake)
        return calls, state

    def test_a_missing_user_reads_as_none(self, counter):
        calls, state = counter
        state["found"] = False
        assert get_account_state(7) is None
        assert calls == [7]

    def test_the_second_call_does_not_hit_the_database(self, counter, ttl):
        calls, _ = counter
        ttl(300)
        get_account_state(7)
        get_account_state(7)
        assert len(calls) == 1, "缓存没生效——每个请求都在回库"

    def test_invalidate_forces_a_reload(self, counter, ttl):
        calls, _ = counter
        ttl(300)
        get_account_state(7)
        invalidate_account_state(7)
        get_account_state(7)
        assert len(calls) == 2, "清缓存之后没有重新取数"

    def test_ttl_zero_means_no_caching(self, counter, ttl):
        """``0`` 必须是「不缓存」。

        ``MemoryCache.set`` 在 ``ttl <= 0`` 时把 ``expires_at`` 置为 ``None``
        ——那是**永不过期**，正好是相反的意思。谁想「关掉缓存」而写下 0，
        实际得到的是「永远不刷新」，而且没有任何提示。
        """
        calls, _ = counter
        ttl(0)
        get_account_state(7)
        get_account_state(7)
        assert len(calls) == 2, "ttl=0 被当成了「永不过期」"

    def test_a_negative_ttl_is_also_no_caching(self, counter, ttl):
        calls, _ = counter
        ttl(-1)
        get_account_state(7)
        get_account_state(7)
        assert len(calls) == 2, "负数 TTL 被当成了「永不过期」"

    def test_a_bad_ttl_falls_back_to_the_default_and_says_so(self, counter, ttl, caplog):
        """配置写错不能静默按某个值跑——那是「写了不生效」的一种。"""
        ttl("五秒")
        with caplog.at_level(logging.WARNING):
            assert account_state_ttl() == 5
        assert "account_state_ttl_seconds" in caplog.text, "配置值非法却没有留下痕迹"

    def test_a_failed_lookup_is_not_the_same_as_a_missing_user(self, monkeypatch):
        """两者处置完全不同：一个 401，一个 401 + warning。

        混成一个 ``None`` 的话，数据库抖动会表现为「所有人莫名其妙被登出」，
        而日志里一条线索都没有——本项目的铁律是「降级必须留痕」。
        """
        from app.core import auth as core_auth

        def boom(user_id):  # noqa: ANN001
            raise core_auth.AccountStateUnavailable("库挂了")

        monkeypatch.setattr(core_auth, "_load_account_state", boom)
        with pytest.raises(AccountStateUnavailable):
            get_account_state(7)


# ============ 二、中间件真的回库 ============


class TestIdentityIsTakenFromTheDatabase:
    """``auth_on`` 这一档把 TTL 设为 0：库里改了什么，下一次请求就该看到什么。"""

    def test_an_active_account_passes(self, auth_on):
        """反向：正常账号不能被误伤。"""
        with TestClient(auth_on) as c:
            name, uid = _register("r29live", is_admin=True)
            try:
                assert c.get("/api/users", headers=_headers(_token(name, uid))).status_code == 200
            finally:
                _drop(name)

    def test_a_deactivated_account_is_rejected(self, auth_on):
        """症状 A：停用必须对**已经登录的人**生效。"""
        with TestClient(auth_on) as c:
            name, uid = _register("r29off", is_admin=True)
            try:
                tok = _token(name, uid)
                assert c.get("/api/users", headers=_headers(tok)).status_code == 200
                _set_field(uid, is_active=False)
                r = c.get("/api/users", headers=_headers(tok))
                assert r.status_code == 401, f"停用后旧 Token 还能用：{r.status_code}"
                assert _SAME_REASON in r.text, f"401 说不出原因：{r.text[:120]}"
            finally:
                _drop(name)

    def test_a_deleted_account_is_rejected(self, auth_on):
        """删号与停用同一个后果：手上那个 Token 立刻不是有效身份。"""
        with TestClient(auth_on) as c:
            name, uid = _register("r29gone", is_admin=True)
            tok = _token(name, uid)
            assert c.get("/api/users", headers=_headers(tok)).status_code == 200
            _drop(name)
            invalidate_account_state(uid)
            assert c.get("/api/users", headers=_headers(tok)).status_code == 401

    def test_a_demoted_admin_loses_admin_routes(self, auth_on):
        """症状 C：**本轮最重的一条**。

        被撤权的管理员如果还能打管理接口，他就能把自己加回来——
        「降级」这个动作等于没做。
        """
        with TestClient(auth_on) as c:
            name, uid = _register("r29demote", is_admin=True)
            try:
                tok = _token(name, uid)
                assert c.get("/api/users", headers=_headers(tok)).status_code == 200
                _set_field(uid, is_admin=False)
                r = c.get("/api/users", headers=_headers(tok))
                assert r.status_code == 403, f"降级后旧 Token 仍能打管理接口：{r.status_code}"
            finally:
                _drop(name)

    def test_an_admin_reset_blocks_the_existing_session(self, auth_on):
        """症状 B：管理员重置口令，必须把对方**当前会话**一起掐掉。

        否则「管理员知道这个人的口令」这件事对已登录的人等于没发生。
        """
        with TestClient(auth_on) as c:
            name, uid = _register("r29mcp", is_admin=False)
            try:
                tok = _token(name, uid, is_admin=False)
                assert c.get("/api/conversations", headers=_headers(tok)).status_code == 200
                _set_field(uid, must_change_password=True)
                r = c.get("/api/conversations", headers=_headers(tok))
                assert r.status_code == 403, f"重置口令后旧会话还能用：{r.status_code}"
                assert r.json().get("must_change_password") is True, "403 没告诉前端该去改口令"
                assert r.json().get("code") == ErrorCode.FORBIDDEN, (
                    "403 用了未授权码 —— 按 code 分类的脚本会把「禁止」读成「没登录」"
                )
            finally:
                _drop(name)

    def test_the_token_claim_cannot_override_the_database(self, auth_on):
        """Token 里写 `is_admin: true`，而库里不是 → 以库为准。

        这条是本轮改动的**判据本身**：声明只代表签发那一刻。
        """
        with TestClient(auth_on) as c:
            name, uid = _register("r29claim", is_admin=False)
            try:
                forged_claim = _token(name, uid, is_admin=True)
                assert c.get("/api/users", headers=_headers(forged_claim)).status_code == 403, (
                    "Token 里的 is_admin 声明压过了库——降级仍然不生效"
                )
            finally:
                _drop(name)

    def test_the_middleware_and_me_agree_on_the_reason(self, auth_on):
        """同一个语义不许两套说法：界面会把它们原样显示出来。"""
        with TestClient(auth_on) as c:
            name, uid = _register("r29say", is_admin=True)
            _set_field(uid, is_active=False)
            tok = _token(name, uid)
            from_middleware = c.get("/api/users", headers=_headers(tok))
            from_me = c.get("/api/auth/me", headers=_headers(tok))
            assert from_middleware.status_code == 401
            assert from_me.status_code == 401
            assert _SAME_REASON in from_middleware.text
            assert _SAME_REASON in from_me.text, f"/me 说的是另一套：{from_me.text[:120]}"

    def test_a_database_failure_fails_closed_and_leaves_a_trace(self, auth_on, monkeypatch, caplog):
        """查库失败 → 拒绝，且**留痕**。

        fail-open 会让「停用」在数据库抖动的窗口里静默失效——那正是本轮
        要修的那类缺陷。而数据库真挂了的话，业务接口本来也全跑不动，
        拒绝并不会额外损失什么。
        """
        from app.core import auth as core_auth

        def boom(user_id):  # noqa: ANN001
            raise core_auth.AccountStateUnavailable("模拟查库失败")

        with TestClient(auth_on) as c:
            name, uid = _register("r29boom", is_admin=True)
            try:
                monkeypatch.setattr(core_auth, "_load_account_state", boom)
                with caplog.at_level(logging.WARNING):
                    r = c.get("/api/users", headers=_headers(_token(name, uid)))
                assert r.status_code == 401, "查库失败时放行了"
                assert "保守拒绝" in caplog.text, "查库失败被静默吞掉了"
            finally:
                _drop(name)


# ============ 三、写穿透失效 ============


class TestWriteThroughInvalidation:
    """``auth_on_cached`` 这一档 TTL=300 秒。

    所以这些用例**只有**在「改完之后真的清了缓存」时才会通过。
    漏掉任何一处失效，用例必然失败——这正是它存在的意义。
    """

    def test_deactivating_through_the_api_takes_effect_immediately(self, auth_on_cached):
        """管理员点「停用」→ 对方**立刻**失效，不是「最多 5 秒后」。

        同进程内靠写穿透失效做到；跨进程靠 TTL 兜底（那条不在本用例范围）。
        """
        with TestClient(auth_on_cached) as c:
            actor_name, actor_id = _register("r29act", is_admin=True)
            victim_name, victim_id = _register("r29vic", is_admin=True)
            try:
                actor = _headers(_token(actor_name, actor_id))
                victim = _headers(_token(victim_name, victim_id))
                # 先打一次，把「这个账号还活着」写进缓存
                assert c.get("/api/users", headers=victim).status_code == 200
                r = c.put(f"/api/users/{victim_id}", headers=actor, json={"is_active": False})
                assert r.status_code == 200, r.text[:200]
                assert c.get("/api/users", headers=victim).status_code == 401, (
                    "停用后旧 Token 仍能打管理接口——写穿透失效没接通"
                )
            finally:
                _drop(victim_name)
                _drop(actor_name)

    def test_demoting_through_the_api_takes_effect_immediately(self, auth_on_cached):
        with TestClient(auth_on_cached) as c:
            actor_name, actor_id = _register("r29act2", is_admin=True)
            victim_name, victim_id = _register("r29vic2", is_admin=True)
            try:
                actor = _headers(_token(actor_name, actor_id))
                victim = _headers(_token(victim_name, victim_id))
                assert c.get("/api/users", headers=victim).status_code == 200
                assert c.put(
                    f"/api/users/{victim_id}", headers=actor, json={"is_admin": False}
                ).status_code == 200
                assert c.get("/api/users", headers=victim).status_code == 403, (
                    "降级后旧 Token 仍能打管理接口——写穿透失效没接通"
                )
            finally:
                _drop(victim_name)
                _drop(actor_name)

    def test_self_service_password_change_clears_the_forced_flag(self, auth_on_cached):
        """改完口令必须**马上**能用，否则用户会卡在自己刚换来的 Token 上。

        这是失效漏掉时最刺眼的一种后果：用户照着提示改了口令，
        拿回一个新 Token，然后被 403 告知「请先修改口令」。
        """
        with TestClient(auth_on_cached) as c:
            name, uid = _register("r29self", is_admin=False)
            try:
                tok = _token(name, uid, is_admin=False)
                # 先让它进入「必须先改口令」状态，并写进缓存
                _set_field(uid, must_change_password=True)
                assert c.get("/api/conversations", headers=_headers(tok)).status_code == 403

                r = c.post(
                    "/api/auth/password",
                    headers=_headers(tok),
                    json={"old_password": "init-pass-123", "new_password": "brand-new-456"},
                )
                assert r.status_code == 200, r.text[:200]
                fresh = r.json()["data"]["access_token"]
                assert c.get("/api/conversations", headers=_headers(fresh)).status_code == 200, (
                    "改完口令仍被「必须先改口令」拦住——AuthService.change_password 没有清缓存"
                )
            finally:
                _drop(name)


# ============ 四、源头守卫 ============


class TestEveryMutationPointInvalidates:
    """「改了账号状态却没清缓存」是一种**漏一个就复发**的缺陷。

    行为用例只能覆盖到已经想到的那几条路；这一组直接从源码上要求：
    每一个改状态的地方都必须在同一个函数里调用失效。
    """

    @pytest.mark.parametrize("func", ["create_user", "update_user", "delete_user"])
    def test_user_api_mutations_invalidate(self, func):
        body = _function_source(_USER_API, func)
        assert "invalidate_account_state" in body, (
            f"user_api.{func} 改了账号状态却没清缓存——那个动作要等一个 TTL 才生效"
        )

    def test_self_service_password_change_invalidates(self):
        """放在 ``AuthService`` 里而不是路由里：这是「口令/标记变了」的唯一出口，
        离改动最近才不会被漏掉（新增调用方也不会绕过它）。"""
        body = _function_source(_CORE_AUTH, "change_password")
        assert "invalidate_account_state" in body

    def test_the_middleware_consults_the_account_state(self):
        """中间件必须走 ``check_identity``，而不是只解码 Token。

        这条是**拼写**层面的守卫（行为层面的守卫在
        ``TestIdentityIsTakenFromTheDatabase``）。留着它是因为删掉这一步
        会让 33 个页面全部静默退回「只看声明」，而那种失败没有任何症状。
        """
        src = _MIDDLEWARE.read_text(encoding="utf-8")
        assert "check_identity(" in src
        assert "get_user_from_token(" not in src.split("def extract_bearer_token")[1].split("def auth_status")[0], (
            "中间件又回到了「只解码不核对」的写法"
        )


class TestTheTtlConfigIsReal:
    """配置里出现的键，必须是代码真正读取的键。"""

    @pytest.mark.parametrize("path", ["config.yaml", "config/config_enterprise.yaml"])
    def test_the_key_exists_in_every_auth_block(self, path):
        block = yaml.safe_load(Path(path).read_text(encoding="utf-8"))["auth"]
        assert "account_state_ttl_seconds" in block, f"{path} 的 auth 段缺少账号状态 TTL"

    def test_the_code_reads_exactly_that_key(self, monkeypatch):
        from app.core.config import ConfigFactory

        cfg = ConfigFactory()
        old = cfg.get("auth.account_state_ttl_seconds")
        try:
            cfg.set("auth.account_state_ttl_seconds", 42)
            assert account_state_ttl() == 42, "代码读的不是配置里那个键——写了不生效"
        finally:
            cfg.set("auth.account_state_ttl_seconds", old)
