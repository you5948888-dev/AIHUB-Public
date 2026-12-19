"""运行归属围栏（第 139 轮 W88）。

第 139 轮取证（真服务 + 真账号，两份普通用户 Token）：

    POST /api/runtime/run      （用户 A 跑出来的 run_id）        → 200
    POST /api/runtime/runs/{run_id}/cancel   （用户 B 打）        → **200 cancelled=true**
    POST /api/runtime/runs/{run_id}/resume   （用户 B 打）        → 404（仅因当时没有检查点）

``agent_runs`` 此前 16 列里**没有任何身份列**，于是「凭 run_id 就能停掉 / 劫持别人的
运行」是事实，而第 138 轮前端只是把按钮藏了起来。本文件钉住补齐后的四件事：

1. **归属有唯一来源**：只从已校验 Token 取；请求体里自称别人的 ``owner_id`` 无效。
2. **归属不丢**：写库、读回、恢复都不能把主人清成空（清了 = 谁都能动）。
3. **无主 ≠ 公有**：升级前的老运行、评测自跑出来的运行只允许管理员操作。
4. **围栏在动作之前**：先判归属，再碰 ``active``、再报 409/404 ——
   否则陌生人能从状态码里探出「这条运行还活着」。

第 140 轮把同一套归属推到**读取面**（W90：普通用户没有任何读自己运行的口）：
``GET /api/runtime/runs*`` 从「锁管理员」换成「按归属过滤」，于是这个文件还要钉
另外两件事——

5. **视野跟着归属走**：列表与统计**成对**过滤，管理员 ``scope=all``、
   普通用户 ``scope=mine``，鉴权关闭时不加条件（单机模式不许因为本轮变成故障）。
6. **读与控的错误码不一样**：控制面回 403 并说出主人是谁（用户需要一条出路），
   读取面回 **404**（403 会把「这条运行存在，但不是你的」泄露出去），
   而**读不出来**仍然是 500——既不许降级成 404，也不许算成 403。
"""

from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

ROOT = Path(__file__).resolve().parents[1]
RUNTIME_API_SOURCE = ROOT / "app" / "api" / "runtime_api.py"
RUNTIME_AGENT_SOURCE = ROOT / "app" / "runtime" / "agent.py"
AGENT_RUN_MODEL_SOURCE = ROOT / "app" / "models" / "agent_run.py"


def _account(client, prefix: str, *, is_admin: bool = False):
    """建一个**真实**账号并登录，返回 ``(username, user_id, token)``。

    Token 必须来自真实登录：中间件判定「是不是管理员」以库为准，
    自签一个 ``is_admin: true`` 早已不管用（第 29 轮）。
    """
    from app.core.auth import AuthService, invalidate_account_state
    from app.core.database import DatabaseFactory
    from app.models import User

    name = f"{prefix}{int(time.time() * 1000) % 100000000}"
    user = AuthService.register_user(name, "init-pass-123")
    assert user is not None, "测试账号没建起来"
    if is_admin:
        with DatabaseFactory.session_scope() as s:
            s.query(User).filter(User.id == user.id).first().is_admin = True
        # 直接改库绕过了接口，必须自己清缓存，否则一个 TTL 内仍被判成「不是管理员」
        invalidate_account_state(user.id)

    r = client.post("/api/auth/login", json={"username": name, "password": "init-pass-123"})
    assert r.status_code == 200, r.text[:200]
    return name, user.id, r.json()["data"]["access_token"]


def _headers(token: str) -> Dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def owned_app(tmp_path, monkeypatch):
    """独立临时库 + 打开鉴权 + 脚本模型运行时（零网络）。"""
    from fastapi.testclient import TestClient

    from app.api import runtime_api
    from app.core.config import ConfigFactory
    from app.core.database import DatabaseFactory
    from app.runtime import InMemoryCheckpointStore, ScriptedChatModel, build_default_runtime

    DatabaseFactory.close()
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{(tmp_path / 'owner.db').as_posix()}")

    runtime = build_default_runtime(strategy="react", checkpoint_store=InMemoryCheckpointStore())
    runtime.model = ScriptedChatModel(["脚本模型的回答。"] * 20)
    runtime_api.set_runtime(runtime)

    from app.main import app

    cfg = ConfigFactory()
    # 原值必须在**改写之前**取：事后 `cfg.get()` 拿到的已经是 True，
    # 还原就等于把鉴权永久打开——同会话后面 200+ 条用例全变 401（本轮实测）。
    previous_auth = cfg.get("auth.enabled")
    cfg.set("auth.enabled", True)
    app.middleware_stack = app.build_middleware_stack()
    try:
        with TestClient(app) as client:
            yield client
    finally:
        cfg.set("auth.enabled", previous_auth if previous_auth is not None else False)
        app.middleware_stack = app.build_middleware_stack()
        runtime_api.set_runtime(None)  # type: ignore[arg-type]
        DatabaseFactory.close()


def _owner_column(run_id: str) -> Optional[int]:
    from app.core.database import DatabaseFactory
    from app.models import AgentRun

    with DatabaseFactory.session_scope() as s:
        row = s.query(AgentRun).filter(AgentRun.run_id == run_id).first()
        return None if row is None else row.owner_id


class TestOwnershipIsStampedAtStartup:
    def test_a_streamed_run_records_its_owner_too(self, owned_app):
        """SSE 是前端跑智能体的主路径；这条路径漏了身份，页面上跑的运行就全是无主。"""
        _name, uid, token = _account(owned_app, "streamA")
        r = owned_app.post(
            "/api/runtime/stream",
            headers=_headers(token),
            json={"task": "流式任务", "run_id": "own-run-stream"},
        )
        assert r.status_code == 200, r.text[:200]
        assert _owner_column("own-run-stream") == uid, "流式运行没记下主人"

    def test_a_run_started_by_a_user_records_that_user_as_the_owner(self, owned_app):
        _name, uid, token = _account(owned_app, "ownA")
        r = owned_app.post(
            "/api/runtime/run",
            headers=_headers(token),
            json={"task": "写一句问候", "run_id": "own-run-a"},
        )
        assert r.status_code == 200, r.text[:200]
        assert _owner_column("own-run-a") == uid, "运行没有记下主人"

    def test_a_owner_id_claimed_in_the_request_body_is_ignored(self, owned_app):
        """**归属的唯一来源是 Token**。

        如果请求体能指定 ``owner_id``，攻击者只需在跑运行时自称是别人，
        或者反过来：拿别人的身份把运行挂到别人名下，让别人替他背账。
        """
        _name, uid, token = _account(owned_app, "ownB")
        other = uid + 999
        r = owned_app.post(
            "/api/runtime/run",
            headers=_headers(token),
            json={"task": "写一句问候", "run_id": "own-run-b", "owner_id": other, "user_id": other},
        )
        assert r.status_code == 200, r.text[:200]
        assert _owner_column("own-run-b") == uid, f"主人被请求体改写成了 {other}"

    def test_a_run_without_identity_is_stored_unowned(self, owned_app):
        """没有身份就写「无主」，**不许编造一个主人**（评测与系统自跑都走这条路）。

        同时钉住「这一列必须可空」：改成 NOT NULL 后 ``_persist`` 会把插入失败
        咽进 warning，表现为**运行记录整条消失**，而不是报错。
        """
        from app.core.database import DatabaseFactory
        from app.models import AgentRun
        from app.runtime import RunRecord, RunRegistry

        RunRegistry._persist(RunRecord(run_id="open-run", task="无主运行", strategy="react", owner_id=None))
        with DatabaseFactory.session_scope() as db:
            row = db.query(AgentRun).filter(AgentRun.run_id == "open-run").first()
        assert row is not None, "无主运行的记录没写进去（_persist 把失败咽进了日志）"
        assert row.owner_id is None


def _insert_unowned_run(run_id: str, status: str = "running") -> None:
    """直接写一行**没有归属**的运行（升级前的老数据、评测自跑都是这种形状）。"""
    from app.core.database import DatabaseFactory
    from app.models import AgentRun

    with DatabaseFactory.session_scope() as s:
        s.add(AgentRun(run_id=run_id, task="升级前的老运行", strategy="react", status=status))


class TestControlIsRefusedAcrossUsers:
    def test_a_stranger_cannot_cancel_someone_elses_run(self, owned_app):
        _na, _ua, ta = _account(owned_app, "cancelA")
        _nb, _ub, tb = _account(owned_app, "cancelB")
        owned_app.post("/api/runtime/run", headers=_headers(ta), json={"task": "任务", "run_id": "x-cancel"})

        r = owned_app.post("/api/runtime/runs/x-cancel/cancel", headers=_headers(tb))
        body = r.text[:200]
        # 修复前这里是 200 且 cancelled=true —— 陌生人真的把别人的运行停了
        assert r.status_code == 403, f"陌生人取消了别人的运行：{r.status_code} {body}"

    def test_a_stranger_cannot_resume_someone_elses_run(self, owned_app):
        """恢复比取消更危险：那是拿别人的检查点接着跑别人的对话。"""
        _na, _ua, ta = _account(owned_app, "resA")
        _nb, _ub, tb = _account(owned_app, "resB")
        owned_app.post("/api/runtime/run", headers=_headers(ta), json={"task": "任务", "run_id": "x-resume"})

        r = owned_app.post("/api/runtime/runs/x-resume/resume", headers=_headers(tb), json={})
        assert r.status_code == 403, f"陌生人恢复了别人的运行：{r.status_code} {r.text[:200]}"

    def test_the_owner_may_cancel_and_resume_their_own_run(self, owned_app):
        _name, _uid, token = _account(owned_app, "mine")
        owned_app.post("/api/runtime/run", headers=_headers(token), json={"task": "任务", "run_id": "x-own"})

        r = owned_app.post("/api/runtime/runs/x-own/resume", headers=_headers(token), json={})
        assert r.status_code == 200, f"主人自己被拦住了：{r.status_code} {r.text[:200]}"
        assert _owner_column("x-own") == _uid, "恢复把主人改掉了（归属应在运行创建时定死）"

    def test_an_admin_may_control_any_run(self, owned_app):
        _na, _ua, ta = _account(owned_app, "admA")
        _nb, _ub, tb = _account(owned_app, "admRoot", is_admin=True)
        owned_app.post("/api/runtime/run", headers=_headers(ta), json={"task": "任务", "run_id": "x-admin"})

        r = owned_app.post("/api/runtime/runs/x-admin/cancel", headers=_headers(tb))
        assert r.status_code == 200, f"管理员救不了火：{r.status_code} {r.text[:200]}"

    def test_an_unknown_run_is_still_not_found_for_the_owner(self, owned_app):
        """围栏不许把「不存在」也变成 403 —— 那是给探测者一个假事实。"""
        _name, _uid, token = _account(owned_app, "ghost")
        r = owned_app.post("/api/runtime/runs/no-such-run/cancel", headers=_headers(token))
        assert r.status_code != 403, r.text[:200]


class TestUnownedRunIsNotPublicProperty:
    def _insert_legacy_run(self, run_id: str) -> None:
        _insert_unowned_run(run_id)

    def test_an_unowned_run_refuses_a_normal_user(self, owned_app):
        """``owner_id IS NULL`` 的意思是「不知道是谁的」，**不是**「谁的都不是」。

        把这列当成可空就放行，等于一次加字段把所有历史运行变成公共资源。
        """
        _name, _uid, token = _account(owned_app, "probe")
        self._insert_legacy_run("legacy-run")
        r = owned_app.post("/api/runtime/runs/legacy-run/cancel", headers=_headers(token))
        assert r.status_code == 403, f"无主运行对任何登录用户敞开：{r.status_code} {r.text[:200]}"

    def test_an_unowned_run_is_still_operable_by_an_admin(self, owned_app):
        _n, _u, token = _account(owned_app, "legacyRoot", is_admin=True)
        self._insert_legacy_run("legacy-run2")
        r = owned_app.post("/api/runtime/runs/legacy-run2/cancel", headers=_headers(token))
        assert r.status_code == 200, f"管理员动不了无主运行：{r.status_code} {r.text[:200]}"


class TestReadScopeFollowsOwnership:
    """第 140 轮 W90：普通用户**读**的视野由归属决定，而不是「这页给他看不给」。

    第 138 轮把这六条 GET 整片锁成管理员，取证时普通用户对
    ``GET /api/runtime/runs`` 与任何「我的运行」路径分别回 403 / 404 ——
    也就是说他连自己跑过什么都不知道。本轮换成按归属过滤，
    于是判据也要跟着换：不是「锁得够不够紧」，而是「**视野对不对**」。
    """

    def _two_runs(self, owned_app):
        """A、B 各跑一条，返回 ``(uid_a, tok_a, uid_b, tok_b)``。"""
        _na, ua, ta = _account(owned_app, "scopeA")
        _nb, ub, tb = _account(owned_app, "scopeB")
        owned_app.post(
            "/api/runtime/run", headers=_headers(ta), json={"task": "A 的任务", "run_id": "scope-run-a"}
        )
        owned_app.post(
            "/api/runtime/run", headers=_headers(tb), json={"task": "B 的任务", "run_id": "scope-run-b"}
        )
        return ua, ta, ub, tb

    def test_a_normal_users_list_contains_only_their_own_runs(self, owned_app):
        _ua, _ta, ub, tb = self._two_runs(owned_app)
        r = owned_app.get("/api/runtime/runs", headers=_headers(tb))
        assert r.status_code == 200, f"普通用户读不到自己的运行列表：{r.status_code} {r.text[:200]}"
        body = r.json()
        ids = {x["run_id"] for x in body["runs"]}
        assert ids == {"scope-run-b"}, f"列表里出现了别人的运行：{ids}"
        assert body["total"] == 1, f"总数没按归属算（{body['total']}）——分页条数会跟着骗人"
        assert body["scope"] == "mine" and body["owner_id"] == ub, (
            "响应没说清这是谁的视野：界面只能自己猜角色，口径就会和接口分家"
        )

    def test_an_admin_reading_the_same_route_sees_every_run(self, owned_app):
        """同一入口、两种视野：管理员没有第二条路径，也不需要。"""
        _ua, _ta, _ub, _tb = self._two_runs(owned_app)
        _n, _u, root = _account(owned_app, "scopeRoot", is_admin=True)
        body = owned_app.get("/api/runtime/runs", headers=_headers(root)).json()
        assert body["scope"] == "all" and body["owner_id"] is None
        assert {"scope-run-a", "scope-run-b"} <= {x["run_id"] for x in body["runs"]}

    def test_the_list_and_the_statistics_describe_the_same_set(self, owned_app):
        """**成对过滤**是本轮最容易只做一半的地方。

        只改列表不改统计，普通用户页顶上的「成功率 / 运行次数」仍是全站数字，
        而下方的列表只有他自己——屏幕上两个口径互相打脸，而用户读走的是数字。
        """
        _ua, _ta, _ub, tb = self._two_runs(owned_app)
        listed = owned_app.get("/api/runtime/runs", headers=_headers(tb)).json()
        stats = owned_app.get("/api/runtime/runs/stats", headers=_headers(tb)).json()
        assert stats["scope"] == listed["scope"] == "mine"
        assert stats["runs"] == listed["total"] == 1, (
            f"统计 {stats['runs']} 条 / 列表 {listed['total']} 条：同一屏两个口径"
        )

    def test_statistics_for_an_admin_count_every_run(self, owned_app):
        _ua, _ta, _ub, _tb = self._two_runs(owned_app)
        _n, _u, root = _account(owned_app, "statsRoot", is_admin=True)
        stats = owned_app.get("/api/runtime/runs/stats", headers=_headers(root)).json()
        assert stats["scope"] == "all"
        assert stats["runs"] >= 2, f"管理员的统计没算到全部运行：{stats['runs']}"

    def test_a_filter_narrows_the_same_owners_view_not_the_whole_site(self, owned_app):
        """筛选条件与归属**必须同时生效**：``q`` 命中别人的任务时不该漏出来。"""
        _ua, _ta, _ub, tb = self._two_runs(owned_app)
        body = owned_app.get("/api/runtime/runs?q=A 的任务", headers=_headers(tb)).json()
        assert body["total"] == 0 and body["runs"] == [], (
            f"普通用户用关键词读到了别人的运行：{[x['run_id'] for x in body['runs']]}"
        )

    def test_a_stranger_reads_someones_run_as_not_found(self, owned_app):
        """读取面用 **404**，控制面用 403 —— 差别是有理由的。

        403 会把「这条运行存在，但不是你的」告诉探测者（run_id 是可枚举的短串），
        而读取没有「出路」可言：找不到就是找不到。三条读路径都要一样。
        """
        _ua, _ta, _ub, tb = self._two_runs(owned_app)
        for path in ("scope-run-a", "scope-run-a/trace", "scope-run-a/events"):
            r = owned_app.get(f"/api/runtime/runs/{path}", headers=_headers(tb))
            assert r.status_code == 404, f"{path} 回 {r.status_code}（403 会泄露「这条运行存在」）"
        mine = owned_app.get("/api/runtime/runs/scope-run-b", headers=_headers(tb))
        assert mine.status_code == 200, "主人的详情也被拦住了"

    def test_an_unowned_run_is_invisible_to_a_normal_user_but_not_to_an_admin(self, owned_app):
        """``owner_id IS NULL`` 在读取面同样按「不知道是谁的」处理：不给普通用户看。"""
        _na, _ua, ta = _account(owned_app, "readLegacy")
        _insert_unowned_run("legacy-read")
        r = owned_app.get("/api/runtime/runs/legacy-read", headers=_headers(ta))
        assert r.status_code == 404, f"无主运行被当成公共资源：{r.status_code}"

        listed = owned_app.get("/api/runtime/runs", headers=_headers(ta)).json()
        assert "legacy-read" not in {x["run_id"] for x in listed["runs"]}, (
            "无主的历史运行混进了「我的运行」列表"
        )
        _n, _u, root = _account(owned_app, "readRoot", is_admin=True)
        assert owned_app.get("/api/runtime/runs/legacy-read", headers=_headers(root)).status_code == 200

    def test_the_stats_route_is_still_matched_before_the_detail_route(self, owned_app):
        """``/runs/stats`` 必须声明在 ``/runs/{run_id}`` **之前**。

        顺序一反，``stats`` 就被当成 run_id：本轮加了归属判定后它会回 404，
        而界面只显示「统计不可用」——一个纯路由问题被说成了数据问题。
        """
        _na, _ua, ta = _account(owned_app, "statsOrder")
        r = owned_app.get("/api/runtime/runs/stats", headers=_headers(ta))
        assert r.status_code == 200, f"/runs/stats 被 /runs/{'{run_id}'} 吃掉了：{r.status_code}"
        assert "scope" in r.json(), "统计响应没带视野口径"

    def test_reading_a_foreign_run_does_not_reveal_the_owner_in_the_status_code(self, owned_app):
        """无主 / 别人的 / 不存在，对普通用户必须是**同一个** 404 形状。"""
        _na, _ua, ta = _account(owned_app, "oracle")
        _insert_unowned_run("legacy-oracle")
        owned_app.post("/api/runtime/run", headers=_headers(ta), json={"task": "t", "run_id": "own-oracle"})
        _nb, _ub, tb = _account(owned_app, "oracleB")
        codes = {
            owned_app.get("/api/runtime/runs/own-oracle", headers=_headers(tb)).status_code,
            owned_app.get("/api/runtime/runs/legacy-oracle", headers=_headers(tb)).status_code,
            owned_app.get("/api/runtime/runs/never-existed", headers=_headers(tb)).status_code,
        }
        assert codes == {404}, f"三种情况给出了可区分的状态码：{sorted(codes)}"

    def test_the_read_plane_does_not_answer_forbidden(self, owned_app):
        """本轮把 403 留给控制面。读取面一旦回 403，用户会以为「要找管理员」，
        而真正的事实是「这条运行不是你的」——那更适合 404（不存在于你的视野）。"""
        _ua, _ta, _ub, tb = self._two_runs(owned_app)
        for path in ("scope-run-a", "scope-run-a/trace/otlp", "scope-run-a/events"):
            assert owned_app.get(f"/api/runtime/runs/{path}", headers=_headers(tb)).status_code != 403

    def test_exporting_a_trace_still_needs_an_admin(self, owned_app):
        """**把内容送出系统**的那一条不跟着放开：OTLP 推送的 endpoint 是运维配置的，
        普通用户触发它等于用自己的运行去灌别人的 collector。"""
        _ua, _ta, _ub, tb = self._two_runs(owned_app)
        r = owned_app.post("/api/runtime/runs/scope-run-b/trace/export", headers=_headers(tb))
        assert r.status_code == 403, f"普通用户能触发外送：{r.status_code} {r.text[:200]}"

    def test_the_list_returns_everything_when_auth_is_disabled(self, owned_app, monkeypatch):
        """单机 / 演示模式（鉴权关闭）不许因为本轮变成故障：不加归属条件。

        用真登记表、真筛选，只把 `auth_enabled` 改成 False ——
        换成替身就只剩「我写的假注册表同意我自己」，测不到条件有没有真的传下去。
        """
        from app.api import runtime_api

        _na, _ua, ta = _account(owned_app, "soloA")
        _nb, _ub, tb = _account(owned_app, "soloB")
        owned_app.post("/api/runtime/run", headers=_headers(ta), json={"task": "A", "run_id": "solo-run-a"})
        owned_app.post("/api/runtime/run", headers=_headers(tb), json={"task": "B", "run_id": "solo-run-b"})

        monkeypatch.setattr(runtime_api, "auth_enabled", lambda: False)
        body = runtime_api.list_runs(limit=50, offset=0, status=None, q=None, user=None)
        assert body["scope"] == "all" and body["owner_id"] is None
        assert {"solo-run-a", "solo-run-b"} <= {x["run_id"] for x in body["runs"]}, (
            "鉴权关闭时仍然按归属筛行——单机模式下的运行记录页会变成空表"
        )

    def test_a_logged_in_reader_never_gets_the_admin_scope(self, monkeypatch):
        """鉴权开着却没解析出用户 = 编程错误，宁可 401 也不给他 ``scope=all``。

        反过来（默认 all、只有认出管理员才收窄）就是本轮的靶子：
        任何一处忘记传 user 的调用点都会变成全站读取口。
        """
        from app.api import runtime_api

        monkeypatch.setattr(runtime_api, "auth_enabled", lambda: True)
        with pytest.raises(Exception) as exc:
            runtime_api._owner_scope(None)
        assert getattr(exc.value, "status_code", None) == 401

    def test_an_unreadable_record_is_still_a_database_error_on_the_read_plane(self, monkeypatch):
        """「读不出来」不许被本轮的 404 吞掉——那是数据故障，不是没权限。"""
        from app.api import runtime_api
        from app.runtime import RunRecordUnreadable

        class _Broken:
            def get(self, run_id):
                raise RunRecordUnreadable("字段不兼容")

        monkeypatch.setattr(runtime_api, "get_runtime", lambda: _StubRuntime(_Broken(), {}))
        monkeypatch.setattr(runtime_api, "auth_enabled", lambda: True)

        with pytest.raises(Exception) as exc:
            runtime_api._record_for_reader("r", _user(8))
        assert getattr(exc.value, "status_code", None) == 500, "「读不出来」被降级成了 404/403"


class TestReadRoutesShareTheScopeHelper:
    """源码级判据：本轮放开的六条读路径必须**都**走同一套口径。

    行为用例只能覆盖「我测到的那条」；把 ``require_admin`` 挂在某一条上、
    或者某一条自己 ``registry.list()`` 不传 owner，最容易正好发生在我没测的那条。

    切片以**装饰器**为起点、下一个 ``@router.`` 为终点（第 140 轮实测：
    从 ``def`` 起切会把「门挂在哪条路由上」这件事整个切掉 —— ``require_admin``
    写在装饰器里，而下一条路由的装饰器就贴在上一条函数体的末尾，
    于是「哪条被锁了」完全问不出来）。
    """

    #: 本轮从「锁管理员」换成「按归属过滤」的读路由（装饰器前缀，含右引号以免误配）。
    _SCOPED_ROUTES = (
        '@router.get("/runs"',
        '@router.get("/runs/stats"',
        '@router.get("/runs/{run_id}"',
        '@router.get("/runs/{run_id}/trace"',
        '@router.get("/runs/{run_id}/trace/otlp"',
        '@router.get("/runs/{run_id}/events"',
    )
    #: 仍然锁管理员的那一条：把内容**推出去**，不是读。
    _EXPORT_ROUTE = '@router.post("/runs/{run_id}/trace/export"'

    @staticmethod
    def _route_block(decorator: str) -> str:
        source = RUNTIME_API_SOURCE.read_text(encoding="utf-8")
        idx = source.index(decorator)
        nxt = source.find("\n@router.", idx + 1)
        return source[idx : len(source) if nxt < 0 else nxt]

    def test_every_scoped_route_takes_a_user_dependency(self):
        for deco in self._SCOPED_ROUTES:
            assert "Depends(get_current_user)" in self._route_block(deco), f"{deco} 拿不到身份"

    def test_no_scoped_route_carries_the_admin_dependency(self):
        for deco in self._SCOPED_ROUTES:
            assert "require_admin" not in self._route_block(deco), f"{deco} 又挂回管理员门了"

    def test_list_and_stats_both_route_through_the_reader_scope(self):
        """列表与统计**必须成对**：只把其中一条接上 ``_reader_scope`` 是本轮的半修。"""
        for deco in ('@router.get("/runs"', '@router.get("/runs/stats"'):
            assert "_reader_scope(user)" in self._route_block(deco), (
                f"{deco} 不再与其他读接口共用同一套视野口径"
            )

    def test_single_run_reads_go_through_the_reader_gate(self):
        for deco in (
            '@router.get("/runs/{run_id}"',
            '@router.get("/runs/{run_id}/trace"',
            '@router.get("/runs/{run_id}/trace/otlp"',
            '@router.get("/runs/{run_id}/events"',
        ):
            assert "_record_for_reader(" in self._route_block(deco), f"{deco} 绕过归属直接读库"

    def test_the_export_route_keeps_its_admin_gate(self):
        assert "require_admin" in self._route_block(self._EXPORT_ROUTE), (
            "外送那条放开成了登录即可触发——那是把内容推给运维配置的 collector"
        )


class TestReadScopeFollowsOwnershipInternals:
    """筛选层的判据：``owner_id=None`` 与 ``owner_id=<值>`` 语义不同，且必须一致。"""

    def test_the_in_memory_and_database_predicates_agree_on_null(self):
        """内存里 ``record.owner_id != owner_id`` 与 SQL ``== owner_id`` 对 NULL 的处理
        必须都是「不命中」——一边把 NULL 算进来，列表和统计就会分叉。"""
        from app.runtime import RunRecord, RunRegistry

        assert RunRegistry._matches(RunRecord(run_id="x", task="t", strategy="react", owner_id=None), None, None, 7) is False
        assert RunRegistry._matches(RunRecord(run_id="x", task="t", strategy="react", owner_id=7), None, None, 7) is True

    def test_no_owner_argument_means_no_condition(self):
        from app.runtime import RunRecord, RunRegistry

        for uid in (None, 7):
            record = RunRecord(run_id="x", task="t", strategy="react", owner_id=uid)
            assert RunRegistry._matches(record, None, None, None) is True, "不传 owner 却筛掉了行"

    @staticmethod
    def _forward_calls(source: str, method: str) -> list[str]:
        """方法体里对筛选层的每一次调用（还原成文本，便于说明漏了什么）。

        用 AST 而不是正则：这些调用是**跨行**写的，正则按第一个右括号截断，
        会把 `session.query(AgentRun)` 当成一次「筛选层调用」（第 140 轮实测）。
        """
        import ast

        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.FunctionDef) and node.name == method:
                out: list[str] = []
                for call in ast.walk(node):
                    if not isinstance(call, ast.Call):
                        continue
                    name = getattr(call.func, "attr", None) or getattr(call.func, "id", None)
                    if name in {"_matches", "_apply_db_filters"}:
                        out.append(ast.unparse(call))
                return out
        raise AssertionError(f"app/runtime/agent.py 里找不到 {method}()——筛选层的入口被改名了")

    def test_the_registry_exposes_the_owner_condition_on_all_three_reads(self):
        """三个读方法（list / count / stats）都要把 owner_id **交到筛选层**。

        只看签名不算数：签名里有 ``owner_id`` 而调用时漏传，是本类缺陷最常见
        的形状（列表筛了、统计没筛 → 同一屏两个口径）。
        """
        source = RUNTIME_AGENT_SOURCE.read_text(encoding="utf-8")
        for method in ("list", "count", "stats"):
            calls = self._forward_calls(source, method)
            assert calls, f"{method}() 不再经过 _matches / _apply_db_filters，筛行逻辑被复制了一份"
            leaked = [c for c in calls if "owner_id" not in c]
            assert not leaked, f"{method}() 调用筛选层时没带 owner_id：{leaked}"

    def test_the_filter_layer_treats_no_owner_as_no_condition(self):
        """``owner_id=None`` 必须是「不加条件」，不是「筛 owner 为空的行」。

        写成 ``record.owner_id is None`` 或 SQL 的 ``AgentRun.owner_id.is_(None)``
        都会让鉴权关闭时的列表变成空表——而 ``scope`` 仍写着 ``all``，
        界面上一句「暂无运行记录」把故障说成了事实。
        """
        source = RUNTIME_AGENT_SOURCE.read_text(encoding="utf-8")
        for method in ("_matches", "_apply_db_filters"):
            idx = source.index(f"def {method}(")
            body = source[idx : idx + 1200]
            assert "owner_id is not None" in body, f"{method} 不再把 None 当成「不加条件」"


class TestOwnershipSurvivesTheRoundTrip:
    def test_a_record_loaded_from_the_database_keeps_its_owner(self, owned_app):
        """跨副本取消读的是**库**：还原时丢掉 owner_id，围栏就会把真主人当陌生人拦下。"""
        from app.runtime import RunRegistry

        _name, uid, token = _account(owned_app, "reload")
        owned_app.post("/api/runtime/run", headers=_headers(token), json={"task": "任务", "run_id": "db-owner"})

        # 换一个空登记表 = 另一个副本的进程
        record = RunRegistry().get("db-owner")
        assert record is not None, "库里的运行读不回来"
        assert record.owner_id == uid, "从库还原时丢了归属"

    def test_finishing_without_identity_does_not_erase_the_owner(self, owned_app):
        """恢复/收尾这一路 ``record.owner_id`` 可能为空，绝不能顺手把主人写成空。"""
        import time as _time

        from app.runtime import RunRecord, RunRegistry

        _name, uid, token = _account(owned_app, "keep")
        owned_app.post("/api/runtime/run", headers=_headers(token), json={"task": "任务", "run_id": "keep-owner"})

        orphan = RunRecord(run_id="keep-owner", task="别的副本收尾", strategy="react", owner_id=None)
        orphan.finished_at = _time.time()
        RunRegistry._persist(orphan)
        assert _owner_column("keep-owner") == uid, "无身份的收尾把主人清掉了"

    def test_a_replica_that_takes_over_without_identity_still_knows_the_owner(self, owned_app):
        """**别的副本**接手恢复时不带身份，内存记录必须从库里认出原主人。

        认不出就变成「无主」，真主人回头取消自己的运行会被管理员专属拦下
        ——第 139 轮设计时实测到的这条回归。
        """
        from app.runtime import RunRegistry
        from app.runtime.context import RunContext

        _name, uid, token = _account(owned_app, "takeover")
        owned_app.post(
            "/api/runtime/run", headers=_headers(token), json={"task": "任务", "run_id": "takeover-run"}
        )

        other_replica = RunRegistry()
        record = other_replica.start(RunContext(task="接管恢复", run_id="takeover-run", owner_id=None))
        assert record.owner_id == uid, "接手执行的副本把主人的信息弄丢了"

    def test_the_run_list_carries_the_owner(self, owned_app):
        """列表页（管理员）也要能说出归属——只在详情里带等于筛不出来。"""
        from app.runtime import RunRegistry

        _name, uid, token = _account(owned_app, "listed")
        owned_app.post(
            "/api/runtime/run", headers=_headers(token), json={"task": "任务", "run_id": "listed-owner"}
        )

        fresh = RunRegistry()
        match = [r for r in fresh.list(limit=200) if r.run_id == "listed-owner"]
        assert match and match[0].owner_id == uid, "列表还原时丢了归属"

    def test_the_run_serialisation_exposes_the_owner(self, owned_app):
        """界面/审计要能说出「这是谁的运行」；查不到主人的列表就是没做完的列表。"""
        from app.runtime import RunRegistry

        _name, uid, token = _account(owned_app, "shown")
        owned_app.post("/api/runtime/run", headers=_headers(token), json={"task": "任务", "run_id": "shown-owner"})

        record = RunRegistry().get("shown-owner")
        assert record.to_dict()["owner_id"] == uid
        assert record.owner_id == uid, "RunRecord.owner_id 是读不出来那个字段"


class TestTheGateRunsBeforeTheAction:
    """围栏顺序的用例：越权请求不许产生任何副作用，也不许泄露状态。"""

    def test_a_refused_cancel_does_not_touch_the_active_context(self, monkeypatch):
        from app.api import runtime_api
        from app.runtime.context import RunContext

        ctx = RunContext(task="正在跑", owner_id=7)
        registry = _StubRegistry({"live-run": _StubRecord(owner_id=7)})
        _use_fake_runtime(monkeypatch, runtime_api, registry=registry, active={"live-run": ctx})

        with pytest.raises(Exception) as exc:
            runtime_api.cancel_run("live-run", _user(8))
        assert getattr(exc.value, "status_code", None) == 403
        assert ctx.cancelled is False, "被拒的取消请求仍然停掉了别人的运行"

    def test_a_refused_resume_does_not_report_the_local_conflict(self, monkeypatch):
        """先判归属再报 409：否则陌生人能用状态码探出「这条运行还活着」。"""
        from app.api import runtime_api
        from app.runtime.context import RunContext

        registry = _StubRegistry({"live-run": _StubRecord(owner_id=7)})
        _use_fake_runtime(
            monkeypatch, runtime_api, registry=registry, active={"live-run": RunContext(task="t", owner_id=7)}
        )

        import asyncio

        with pytest.raises(Exception) as exc:
            asyncio.run(runtime_api.resume_run("live-run", runtime_api.RuntimeResumeRequest(), user=_user(8)))
        assert getattr(exc.value, "status_code", None) == 403, "越权恢复被报成 409（泄露了运行状态）"

    def test_the_gate_is_open_when_auth_is_disabled(self, monkeypatch):
        """默认配置（鉴权关闭）不能因为这次修复变成故障。

        带的是一个「主人为 7、请求者是 8」的组合：鉴权关闭时**连身份都不该参与判定**，
        否则一个残留 Token 会让单机模式里的人被自己的运行拒之门外。
        """
        from app.api import runtime_api

        registry = _StubRegistry({"any-run": _StubRecord(owner_id=7)})
        _use_fake_runtime(monkeypatch, runtime_api, registry=registry, active={})
        monkeypatch.setattr(runtime_api, "auth_enabled", lambda: False)

        runtime_api._require_run_control("any-run", _user(8))  # 不许抛

    def test_an_unreadable_record_reports_a_database_error_not_forbidden(self, monkeypatch):
        from app.api import runtime_api
        from app.runtime import RunRecordUnreadable

        class _Broken:
            def get(self, run_id):
                raise RunRecordUnreadable("字段不兼容")

        _use_fake_runtime(monkeypatch, runtime_api, registry=_Broken(), active={})
        monkeypatch.setattr(runtime_api, "auth_enabled", lambda: True)

        with pytest.raises(Exception) as exc:
            runtime_api._require_run_control("r", _user(8))
        assert getattr(exc.value, "status_code", None) == 500, "「读不出」被混成了「不属于你」"

    def test_a_missing_record_is_not_a_forbidden(self, monkeypatch):
        from app.api import runtime_api

        _use_fake_runtime(monkeypatch, runtime_api, registry=_StubRegistry({}), active={})
        monkeypatch.setattr(runtime_api, "auth_enabled", lambda: True)
        runtime_api._require_run_control("nope", _user(8))  # 不许抛：由各接口自己报「不存在」


class TestOwnershipIsNotSourcedFromTheBody:
    """源码级判据：行为用例覆盖不到的「以后被人改回去」。"""

    def test_the_request_models_carry_no_identity_field(self):
        from app.api.runtime_api import RuntimeResumeRequest, RuntimeRunRequest

        for model in (RuntimeRunRequest, RuntimeResumeRequest):
            leaked = {f for f in model.model_fields if f in {"owner_id", "user_id", "is_admin"}}
            assert not leaked, f"{model.__name__} 又能从请求体收身份了：{leaked}"

    def test_the_runtime_takes_the_owner_only_as_an_explicit_argument(self):
        """``app/runtime`` 不解析身份（它没有 Token 可用），身份由 API 层注入。"""
        source = RUNTIME_AGENT_SOURCE.read_text(encoding="utf-8")
        assert "owner_id=_actor_id(user)" not in source, "运行时自己去取请求身份了"
        assert "def arun" in source and "owner_id: Optional[int] = None" in source

    def test_the_control_endpoints_call_the_gate(self):
        source = RUNTIME_API_SOURCE.read_text(encoding="utf-8")
        for marker in ("cancel_run", "resume_run"):
            idx = source.index(f"def {marker}(")
            body = source[idx : idx + 3000]
            assert "_require_run_control(run_id, user)" in body, f"{marker} 不再验归属了"
            assert "Depends(get_current_user)" in body, f"{marker} 拿不到身份"


class TestTheColumnExistsEverywhereItIsNeeded:
    def test_the_model_declares_an_indexed_nullable_owner(self):
        from app.models import AgentRun

        column = AgentRun.__table__.c.owner_id
        assert column.nullable is True, "无主运行（老数据 / 评测自跑）会被插入失败"
        assert column.index is True, "按主人筛运行没有索引可用"

    def test_the_serialisation_from_the_model_exposes_the_owner(self):
        source = AGENT_RUN_MODEL_SOURCE.read_text(encoding="utf-8")
        assert '"owner_id": self.owner_id' in source, "AgentRun.to_dict 漏了归属（读回时主人会变 None）"


# --------------------------- 测试替身 --------------------------- #
class _StubRecord:
    def __init__(self, owner_id: Optional[int]) -> None:
        self.owner_id = owner_id
        self.status = "running"


class _StubRegistry:
    def __init__(self, records: Dict[str, _StubRecord]) -> None:
        self._records = records

    def get(self, run_id: str) -> Optional[_StubRecord]:
        return self._records.get(run_id)


class _StubRuntime:
    def __init__(self, registry: Any, active: Dict[str, Any]) -> None:
        self.registry = registry
        self.active = active


def _use_fake_runtime(monkeypatch, module, *, registry: Any, active: Dict[str, Any]) -> None:
    monkeypatch.setattr(module, "get_runtime", lambda: _StubRuntime(registry, active))
    monkeypatch.setattr(module, "auth_enabled", lambda: True)


def _user(user_id: int, is_admin: bool = False) -> Dict[str, Any]:
    return {"user_id": user_id, "is_admin": is_admin}
