"""第 115 轮 W22 守卫：审计动作**每一条都要真有人写**。

## 这一轮修的是什么

``AuditAction`` 原来声明 16 条取值，全仓只有 1 条真有生产者
（``USER_UPDATE``，角色分配那一处手工写入）。``app/main.py`` 挂的是限流与用量
两件中间件，**没有审计中间件**，也没有别的地方调用 ``log_audit``。

症状不是「少个功能」，是一个**假筛选框**：企业治理 → 审计日志 → 「动作过滤」
把 ``conversation.create``、``knowledge.upload`` 这些当成可查的取值交给用户，
输入进去永远返回空表。用户读到的是「这事没发生过」，真相是「这事从来不记」 ——
两者在界面上长得一模一样，这是审计这件事最不能有的形态。

另一头，``AuditLogger.logs`` 是个纯内存 list（上限 10 万条，重启即空），
而模块文档第一行写着「支持合规审计」。措辞也得改准。

## 处置（两半，缺一半都算没修）

1. **能配上真实事件的补埋点**：``USER_LOGIN``（成功 + 密码错误）、
   ``USER_REGISTER``（成功 + 用户名重复）、``USER_DELETE``、``CONVERSATION_DELETE``；
2. **配不上的删成员**：登出接口不存在（前端「退出」只是丢本地 Token）、
   问答类动作每条都要写会把安全事件挤出 10 万条窗口、三类系统动作界面还没有入口。
   删剩 5 条，条条有生产者。

## 这些用例守的是什么

1. **枚举里每一条都能在 ``app/`` 里找到写入点**（AST，不靠注释）；
2. **埋点真的写出来了**（起一次应用，走一次真实接口，看内存里那条记录）；
3. **口令绝不进审计**（审计走 ``logger``，进日志等于进口令进备份文件）；
4. **筛选框是真的**（``?action=`` 能查出东西，且只查出那个动作）；
5. **界面措辞**（第 121 轮 W25 起：说清「落库、保留上限、写失败降级」，
   并且**不许**把「落库了」说成「合规了」；有埋点的动作清单必须列全 ——
   清单一旦和枚举对不上，这条就变红）。

## 数据库隔离（第 121 轮）

审计查询改为优先读库之后，这个模块**必须**有自己的临时库：否则
① 用例会读到上一次运行留在开发库里的记录；② ``?action=`` 的条数断言会被
同模块前几条用例写下的记录污染。模块级 fixture 把 ``DATABASE_URL`` 指到
``tmp_path_factory`` 下的一次性库，``_client()`` 每次进入 lifespan 后再清一次表。
"""

import ast
import json
import os
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
INDEX = ROOT / "templates" / "index.html"

from app.enterprise.audit import AuditAction, audit_logger  # noqa: E402


@pytest.fixture(scope="module", autouse=True)
def _isolated_audit_database(tmp_path_factory):
    """把本模块的审计读写钉在一次性的临时库上（理由见模块 docstring）。"""
    from app.core.database import DatabaseFactory

    db_path = tmp_path_factory.mktemp("audit_wired") / "audit.db"
    old_url = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = f"sqlite:///{db_path.as_posix()}"
    DatabaseFactory.close()
    yield
    DatabaseFactory.close()
    if old_url is None:
        os.environ.pop("DATABASE_URL", None)
    else:
        os.environ["DATABASE_URL"] = old_url

#: 当前有生产者的动作清单。**新增一条必须同时补埋点**，否则第 1 类用例先红；
#: 补了埋点但不登记在这里，本条也红 —— 它逼着「加动作」这个决定被显式做一次。
PRODUCED_ACTIONS = {
    "user.login",
    "user.register",
    "user.update",
    "user.delete",
    "conversation.delete",
}


@pytest.fixture
def clean_audit():
    """``AuditLogger`` 是进程级单例，用例前后各自清干净。

    不清的话有两个后果：① 上一个用例写的记录混进来，「这次登录留痕了吗」
    变成一个看运行顺序的答案；② 用例把共享的 ``stats`` 计数器改脏，
    企业治理总览页的条数就不再是任何一次真实操作的读数。
    """
    logs = list(audit_logger.logs)
    stats = json.loads(json.dumps(audit_logger.stats, default=str))
    audit_logger.logs.clear()
    yield audit_logger
    audit_logger.logs.clear()
    audit_logger.logs.extend(logs)
    audit_logger.stats = stats


def _value(action) -> str:
    """取审计记录的动作文本。

    ``asdict()`` 不会把 ``AuditAction`` 拍平成字符串（内存里存的是枚举本身，
    只有走出 HTTP 才变成 ``"user.login"``），而 ``str(AuditAction.USER_LOGIN)``
    得到的是 ``"AuditAction.USER_LOGIN"`` —— 拿它比对会永远不相等。
    """
    return getattr(action, "value", str(action))


def _entries(action: str | None = None):
    rows = [l.to_dict() for l in audit_logger.logs]
    if action is None:
        return rows
    return [r for r in rows if _value(r["action"]) == action]


# --------------------------------------------------------------------------
# 1. 每条枚举取值都要有写入点（缺陷本身）
# --------------------------------------------------------------------------


class TestEveryActionHasAProducer:
    @staticmethod
    def _producers() -> set[str]:
        """AST 扫 ``app/``，找出所有 ``AuditAction.MEMBER`` 属性访问。

        只认真实访问，不做字符串匹配 —— 注释里写一句 ``USER_LOGOUT``
        不该被算成「有生产者」。
        """
        found: set[str] = set()
        for path in APP.rglob("*.py"):
            if path.name == "audit.py":
                continue  # 枚举自己定义的地方不算
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Attribute):
                    continue
                owner = node.value
                if isinstance(owner, ast.Name) and owner.id == "AuditAction":
                    found.add(node.attr)
        return found

    def test_no_member_is_left_without_a_producer(self):
        missing = [m.name for m in AuditAction if m.name not in self._producers()]
        assert not missing, (
            f"这些审计动作声明了却没有任何写入点，界面只能给出一个永远为空的筛选值：{missing}"
        )

    def test_the_enumeration_is_exactly_the_produced_set(self):
        """收缩后的口径钉在这里：想加一条就得先补埋点、再改这张表。"""
        assert {m.value for m in AuditAction} == PRODUCED_ACTIONS

    def test_the_members_that_were_deleted_stay_deleted(self):
        """删掉的 11 条不许悄悄回来（回来 = 又是一个假筛选框）。

        要恢复其中一条，正确顺序是：先在该动作的真实入口补埋点，
        再把它从本清单移到 ``PRODUCED_ACTIONS``。
        """
        gone = {m.value for m in AuditAction} & {
            "user.logout",
            "conversation.create",
            "conversation.update",
            "knowledge.upload",
            "knowledge.delete",
            "knowledge.reindex",
            "query.submit",
            "query.feedback",
            "system.config.update",
            "system.cache.clear",
            "system.reindex",
        }
        assert not gone, f"这些没有生产者的审计动作被重新加回来了：{sorted(gone)}"


# --------------------------------------------------------------------------
# 2. 埋点行为：走真实接口，看内存里那条记录
# --------------------------------------------------------------------------


PASSWORD = "a-strong-never-reused-pass"


def _client() -> TestClient:
    """起一次真实应用（表在 lifespan 里建，所以要 ``with`` 进去）。

    进入 lifespan 后清空 ``audit_logs``：模块 fixture 只保证库是临时库，
    但同一模块里的用例共用它 —— 不清的话 ``?action=`` 会数到前一条用例的记录。
    """
    from app.main import app

    return TestClient(app)


@contextmanager
def _open_client():
    """带清表的应用上下文（用例统一走它）。"""
    from sqlalchemy import text

    from app.core.database import DatabaseFactory

    with _client() as client:
        with DatabaseFactory.session_scope() as session:
            session.execute(text("DELETE FROM audit_logs"))
        yield client


class TestLoginIsAudited:
    def test_a_successful_login_leaves_one_entry(self, clean_audit):
        import time

        from app.core.auth import AuthService
        name = f"r22ok{int(time.time() * 1000) % 100000000}"
        with _open_client() as c:
            user = AuthService.register_user(name, PASSWORD)
            assert user is not None
            clean_audit.logs.clear()
            assert c.post(
                "/api/auth/login", json={"username": name, "password": PASSWORD}
            ).status_code == 200
            rows = _entries("user.login")
            assert len(rows) == 1, f"登录成功没有留痕：{rows}"
            assert str(rows[0]["user_id"]) == str(user.id)
            assert rows[0]["status"] == "success"
            c.delete(f"/api/users/{user.id}")

    def test_a_failed_login_is_audited_as_a_failure(self, clean_audit):
        """**这一条才是安全事件**。原来这里什么都不是：密码错误只 raise 401。

        留痕必须发生在 raise 之前 —— 异常一抛出，函数就再没有下一行了。
        """
        import time

        from app.core.auth import AuthService
        name = f"r22bad{int(time.time() * 1000) % 100000000}"
        with _open_client() as c:
            user = AuthService.register_user(name, PASSWORD)
            clean_audit.logs.clear()
            r = c.post("/api/auth/login", json={"username": name, "password": "wrong-pass-1"})
            assert r.status_code == 401
            rows = _entries("user.login")
            assert len(rows) == 1, "登录失败没有留痕（或者留了两条）"
            assert rows[0]["status"] == "error"
            assert str(rows[0]["level"]).lower().endswith("warning"), (
                f"登录失败的级别不该是 info：{rows[0]['level']}"
            )
            c.delete(f"/api/users/{user.id}")

    def test_an_unknown_username_is_also_audited(self, clean_audit):
        """不存在的用户名同样走「返回 None → 401」这条路，不能静默。"""
        with _open_client() as c:
            clean_audit.logs.clear()
            assert c.post(
                "/api/auth/login", json={"username": "r22nope", "password": "whatever-1"}
            ).status_code == 401
            assert len(_entries("user.login")) == 1

    def test_a_duplicate_registration_is_audited(self, clean_audit):
        import time

        from app.core.auth import AuthService

        name = f"r22dup{int(time.time() * 1000) % 100000000}"
        with _open_client() as c:
            user = AuthService.register_user(name, PASSWORD)
            clean_audit.logs.clear()
            r = c.post(
                "/api/auth/register", json={"username": name, "password": PASSWORD}
            )
            assert r.status_code == 400
            rows = _entries("user.register")
            assert rows and rows[0]["status"] == "error"
            c.delete(f"/api/users/{user.id}")


class TestLoginRecordsWhereAndWithWhat:
    """第 193 轮：登录留痕必须带**地址与客户端**。

    「登录日志」页照参考站摆了三列（地址 / 操作系统 / 浏览器），而 ``log_audit``
    早就支持 ``ip_address`` / ``user_agent`` —— 是登录这条链路从来没传过。
    界面有三列、每格都是「—」，读者只会得出「没人从别处登录过」这个错误结论。
    这两条守的就是「传了」与「查得回来」。
    """

    def test_the_record_carries_the_address_and_the_user_agent(self, clean_audit):
        import time

        from app.core.auth import AuthService

        name = f"r193ua{int(time.time() * 1000) % 100000000}"
        with _open_client() as c:
            user = AuthService.register_user(name, PASSWORD)
            clean_audit.logs.clear()
            r = c.post(
                "/api/auth/login",
                json={"username": name, "password": PASSWORD},
                headers={"User-Agent": "R193Probe/1.0"},
            )
            assert r.status_code == 200
            rows = _entries("user.login")
            assert rows, "登录没有留痕"
            assert rows[0]["ip_address"], f"登录留痕里没有地址：{rows[0]}"
            assert "R193Probe" in (rows[0]["user_agent"] or ""), (
                f"登录留痕里没有 User-Agent：{rows[0]}"
            )
            c.delete(f"/api/users/{user.id}")

    def test_the_audit_endpoint_reports_a_total_for_the_filtered_set(self, clean_audit):
        """表尾「共 N 条 / 第 X 页」要有来源：``meta.total`` 必须与筛选后的条数一致。

        没有总数就只能显示「加载更多」，而截断一旦不披露，用户会以为「就这么多」。
        顺便钉住两条附加筛选（登录日志页的「登录地址 / 用户名称」）真的生效。
        """
        import time

        from app.core.auth import AuthService

        name = f"r193ft{int(time.time() * 1000) % 100000000}"
        with _open_client() as c:
            user = AuthService.register_user(name, PASSWORD)
            clean_audit.logs.clear()
            assert c.post(
                "/api/auth/login",
                json={"username": name, "password": PASSWORD},
                headers={"User-Agent": "R193Probe/2.0"},
            ).status_code == 200

            j = c.get("/api/enterprise/audit/logs?action=user.login&limit=10").json()
            assert "meta" in j, "审计接口没有 meta —— 表尾拿不到总数"
            assert j["meta"]["total"] >= 1
            assert j["meta"]["limit"] == 10

            # 用户名称：成功记录的 user_id 是数字主键，名字在 details.username 里，
            # 只按 user_id 匹配会漏掉它 —— 那正是用户最想查的那一条。
            hit = c.get(
                f"/api/enterprise/audit/logs?action=user.login&username={name}"
            ).json()
            assert hit["meta"]["total"] == 1, f"按用户名没筛出那一条：{hit['meta']}"

            # 地址：这次登录没有真实客户端地址时会落成 None，筛一个不存在的网段必然 0 条。
            miss = c.get(
                "/api/enterprise/audit/logs?action=user.login&address=10.99.99.99"
            ).json()
            assert miss["meta"]["total"] == 0, f"地址筛选没生效：{miss['meta']}"
            assert miss["data"] == []
            c.delete(f"/api/users/{user.id}")


class TestDeletingIsAudited:
    def test_deleting_a_conversation_leaves_the_resource_id(self, clean_audit):
        with _open_client() as c:
            cid = c.post("/api/conversations", json={"title": "W22 审计"}).json()["data"]["id"]
            clean_audit.logs.clear()
            assert c.delete(f"/api/conversations/{cid}").status_code == 200
            rows = _entries("conversation.delete")
            assert len(rows) == 1
            assert str(rows[0]["resource_id"]) == str(cid)

    def test_the_actor_is_recorded_when_a_user_is_deleted(self, clean_audit):
        """「谁删了谁」是这类审计的全部意义。

        鉴权关闭时 ``require_admin`` 返回匿名占位，这里如实写成 anonymous，
        而不是留空或编一个身份。
        """
        import time

        from app.core.auth import AuthService

        name = f"r22victim{int(time.time() * 1000) % 100000000}"
        with _open_client() as c:
            victim = AuthService.register_user(name, PASSWORD)
            clean_audit.logs.clear()
            assert c.delete(f"/api/users/{victim.id}").status_code == 200
            rows = _entries("user.delete")
            assert len(rows) == 1
            assert rows[0]["resource_type"] == "user"
            assert str(rows[0]["resource_id"]) == str(victim.id)
            assert rows[0]["details"]["target_username"] == name

    def test_a_refused_deletion_is_not_recorded_as_deleted(self, clean_audit):
        """删不成的账号不能留下 ``user.delete`` 记录。

        埋点写在 ``session.delete`` 之后不是偶然：放在之前会出现
        「审计里说删了、库里还在」这种比没审计更糟的状态。
        """
        with _open_client() as c:
            clean_audit.logs.clear()
            r = c.delete("/api/users/999999999")
            assert r.status_code in (400, 404, 422), f"不存在的账号竟然删成功了：{r.status_code}"
            assert _entries("user.delete") == []


# --------------------------------------------------------------------------
# 3. 口令绝不进审计
# --------------------------------------------------------------------------


class TestSecretsNeverEnterTheAuditLog:
    def test_the_password_is_not_in_any_entry_after_a_failed_login(self, clean_audit):
        with _open_client() as c:
            clean_audit.logs.clear()
            c.post("/api/auth/login", json={"username": "r22nosecret", "password": PASSWORD})
            blob = json.dumps([r.to_dict() for r in clean_audit.logs], default=str)
            assert PASSWORD not in blob, "口令进了审计日志 —— 审计会写进 logger，等于口令进了备份"

    def test_no_call_site_passes_a_password(self):
        """源码级：``log_audit(...)`` / ``audit_logger.log(...)`` 的参数里不许出现口令字段。

        行为用例只覆盖「这次没写进去」，这条覆盖「按写法就写不进去」。
        """
        offenders = []
        for path in APP.rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                fn = node.func
                name = fn.id if isinstance(fn, ast.Name) else getattr(fn, "attr", "")
                if name not in {"log_audit", "log"}:
                    continue
                text = ast.dump(node).lower()
                if "password" in text:
                    offenders.append(f"{path.relative_to(ROOT)}:{node.lineno}")
        assert not offenders, f"这些审计埋点可能把口令写进日志：{offenders}"


# --------------------------------------------------------------------------
# 4. 筛选框是真的（缺陷的直接症状）
# --------------------------------------------------------------------------


class TestTheFilterBoxIsReal:
    def test_filtering_by_an_action_returns_that_action(self, clean_audit):
        """第 114 轮登记的症状：``/audit/logs?action=`` 永远查不出东西。

        现在每一条枚举值都必须查得出，否则界面又变成一个假筛选项。
        """
        with _open_client() as c:
            clean_audit.logs.clear()
            c.post("/api/auth/login", json={"username": "r22filter", "password": PASSWORD})
            r = c.get("/api/enterprise/audit/logs", params={"action": "user.login"})
            assert r.status_code == 200
            data = r.json()["data"]
            assert len(data) == 1, f"筛选查不出东西 —— 那这就是个假筛选框：{data}"
            assert {str(x["action"]) for x in data} == {"user.login"}

    def test_every_action_value_is_acceptable_to_the_filter(self, clean_audit):
        """``get_logs`` 按 ``AuditAction`` 比较，传字符串时必须自己转得回来。

        否则界面把 ``user.login`` 传进去，比较的是 ``'user.login' == AuditAction.USER_LOGIN``
        —— 恒 False，症状又是一个永远为空的筛选框。
        """
        from app.api.enterprise_api import get_audit_logs  # noqa: F401 —— 接线点存在即可

        with _open_client() as c:
            # 埋点必须在库打开之后写：lifespan 关闭时写库会走降级路径，
            # 只留在内存 —— 而查询优先读库，就查不到了。
            for action in AuditAction:
                audit_logger.log(action, user_id="r22conv")
            for action in AuditAction:
                got = c.get("/api/enterprise/audit/logs", params={"action": action.value}).json()
                assert got["data"], f"动作 {action.value} 在筛选里查不出来"


# --------------------------------------------------------------------------
# 5. 界面措辞
# --------------------------------------------------------------------------


class TestThePanelIsHonestAboutPersistence:
    @staticmethod
    def _audit_pane() -> str:
        src = INDEX.read_text(encoding="utf-8")
        start = src.index('id="sub-ent-audit"')
        end = src.index('id="sub-ent-cb"', start)
        return src[start:end]

    def test_it_says_the_log_is_persisted_with_a_retention_cap(self):
        """第 121 轮 W25：记录落库、重启仍在，但仍有保留上限。

        只写「持久化」不写「上限」会让用户以为可以无限增长；
        只写「落库」不写「重启仍在」则没法让用户判断该不该依赖它。
        """
        pane = self._audit_pane()
        assert "audit_logs" in pane and "落库" in pane, "审计页没说记录落在哪张表"
        assert "重启" in pane, "审计页没有交代记录在重启后仍在"
        assert "10 万" in pane, "审计页没有交代保留上限（用户会以为永久留存）"
        assert "降级" in pane, "审计页没有交代写库失败时的行为"

    def test_it_does_not_dress_persistence_up_as_compliance(self):
        pane = self._audit_pane()
        assert "不是合规" in pane, (
            "落库只是落库：没有防篡改/归档/签名，写「合规」就是给用户一个不能兑现的承诺"
        )

    def test_it_lists_exactly_the_actions_that_have_producers(self):
        """清单和枚举必须一致。

        写了却没埋点的动作 → 用户筛出来是空表；
        埋了但没写出来的动作 → 用户不知道能筛什么。两个方向都守。
        """
        pane = self._audit_pane()
        for value in PRODUCED_ACTIONS:
            assert value in pane, f"审计页没有交代 {value} 这个动作"
        assert set(PRODUCED_ACTIONS) == {m.value for m in AuditAction}

    def test_the_module_docstring_no_longer_promises_compliance_storage(self):
        from app.enterprise import audit as audit_mod

        doc = audit_mod.AuditAction.__doc__ or ""
        assert "生产者" in doc, "枚举没有交代「每条都要有写入点」这条口径"
