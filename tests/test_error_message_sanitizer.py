"""第 142 轮：异常正文下发面的守卫（W93 第一片：数据库异常这一类）。

现场：``app/api`` + ``app/core`` 里 **144 处** 把异常文本写进非日志行（可复跑：
``grep -rn "{exc}\\|str(exc)" app/api app/core --include=*.py | grep -vE "logger|logging"``），
其中 **110 处** 是 ``raise ExceptionFactory.database_error(f"…：{exc}")``。
SQLAlchemy 的异常正文长这样（本轮实测，不是推测）：

    (sqlite3.OperationalError) no such table: agent_runs
    [SQL: SELECT run_id, owner_id, task FROM agent_runs WHERE run_id=?]
    [parameters: ('x',)]
    (Background on this error at: https://sqlalche.me/e/20/e3q8)

——表名、列名、绑定参数连同数据值一起进了普通用户能看到的那一句 ``message``。

裁定 D53：净化放在**响应出口**（``BaseException.to_dict``），不逐条改 110 个调用点。
理由：调用点是 110 处而出口只有 1 处，逐点改写会让这一轮的 diff 大到没人能审，
而且下一个新加的 ``database_error`` 又会漏；出口拦的是**类**，新站点自动被覆盖。
日志侧不动——``exception_handler`` 打的仍是全文，另把 ``request_id`` 随响应下发，
页面被截断之后还能用这个号把完整原因从日志里捞回来。
"""

import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from app.core.exceptions import (  # noqa: E402
    PUBLIC_MESSAGE_NOTE,
    BaseException as DomainError,
    BusinessException,
    DatabaseException,
    ExceptionFactory,
    sanitize_public_message,
)

#: 本轮实测取回的异常正文（缺表 → OperationalError 的四行形状）。
SQL_ERROR_TEXT = (
    "(sqlite3.OperationalError) no such table: agent_runs\n"
    "[SQL: SELECT run_id, owner_id, task FROM agent_runs WHERE run_id=?]\n"
    "[parameters: ('x',)]\n"
    "(Background on this error at: https://sqlalche.me/e/20/e3q8)"
)


def _leaky_message() -> str:
    return f"运行记录 t-0001 读取失败：{SQL_ERROR_TEXT}"


class TestSanitizerShape:
    """净化函数本身的判据：切什么、留什么、什么时候不加注脚。"""

    def test_cuts_sql_body(self):
        out = sanitize_public_message(_leaky_message())
        assert "[SQL:" not in out and "SELECT" not in out, out

    def test_cuts_bound_parameters(self):
        out = sanitize_public_message(_leaky_message())
        assert "[parameters:" not in out and "'x'" not in out, out

    def test_cuts_driver_doc_link(self):
        out = sanitize_public_message(_leaky_message())
        assert "sqlalche.me" not in out and "Background on this error" not in out, out

    def test_cuts_at_the_driver_token(self):
        """``(sqlite3.OperationalError)`` 之后整段是驱动的话：连同它后面的「no such table: 表名」一起切掉。"""
        out = sanitize_public_message(_leaky_message())
        assert "sqlite3" not in out and "no such table" not in out and "agent_runs" not in out, out

    def test_collapses_to_one_line(self):
        assert "\n" not in sanitize_public_message(_leaky_message())

    def test_keeps_the_human_prefix(self):
        """净化只删技术正文，「读取失败」这句话必须留着——第 45/141 轮都靠它分辨读不出与不存在。"""
        assert "读取失败" in sanitize_public_message(_leaky_message())

    def test_caps_long_body(self):
        out = sanitize_public_message("读取失败：" + "详情" * 400)
        assert len(out) <= 200 + len(PUBLIC_MESSAGE_NOTE) + 1, len(out)
        assert out.endswith(PUBLIC_MESSAGE_NOTE)

    def test_cuts_sql_marker_even_without_driver_token(self):
        """没有驱动括号时，``[SQL:`` 这条底线也得独立生效——两条判据不能互相顶掉。"""
        out = sanitize_public_message("读取失败：database is locked\n[SQL: SELECT secret_value FROM api_keys]")
        assert "[SQL:" not in out and "api_keys" not in out, out
        assert "database is locked" in out, out

    def test_clean_message_passes_through_without_note(self):
        """本来就该给用户看的一句话不许被注脚污染（第 132 轮那条 ``先改口令`` 断言就靠这个）。"""
        assert sanitize_public_message("先改口令") == "先改口令"

    def test_parenthesised_urls_are_not_treated_as_driver_text(self):
        """切括号只认「点分的字母标识符」，URL 与中文括注都得留着——否则净化会把可用信息也吃掉。"""
        text = "无法连接（本地服务）：(https://api.example.com/v1) 不可达"
        assert sanitize_public_message(text) == text

    def test_no_dangling_separator_after_the_cut(self):
        """切完不能留个「：」在句尾——页面读到「读取失败：」比读到「读取失败」更像话没说完。"""
        out = sanitize_public_message(_leaky_message()).removesuffix(PUBLIC_MESSAGE_NOTE)
        assert not out.endswith(("：", ":", "，", ",", " ", "、")), repr(out)
        assert out == "运行记录 t-0001 读取失败", repr(out)

    def test_note_appears_once(self):
        out = sanitize_public_message(_leaky_message())
        assert out.count(PUBLIC_MESSAGE_NOTE) == 1


class TestWhichClassesGetSanitized:
    def test_database_exception_is_leak_prone(self):
        assert DatabaseException.leak_prone is True

    def test_business_exception_is_not(self):
        assert BusinessException.leak_prone is False

    def test_to_dict_sanitizes_database_but_keeps_attribute(self):
        """响应体净化，``.message`` 属性仍是原文——日志与 ``str(exc)`` 要用它。"""
        error = ExceptionFactory.database_error(_leaky_message())
        assert error.message == _leaky_message()
        assert "[SQL:" not in error.to_dict()["message"]

    def test_non_leaky_message_is_untouched_in_body(self):
        body = ExceptionFactory.business("先改口令").to_dict()
        assert body["message"] == "先改口令"

    def test_wrap_exception_marks_leak_prone(self):
        """``wrap_exception`` 的默认 message 与 detail 就是异常正文，同一类风险。"""
        wrapped = ExceptionFactory.wrap_exception(RuntimeError(SQL_ERROR_TEXT))
        assert wrapped.leak_prone is True
        body = wrapped.to_dict()
        assert "[SQL:" not in body["message"]
        assert "[SQL:" not in str(body.get("detail"))

    def test_detail_note_does_not_duplicate_the_message_note(self):
        body = ExceptionFactory.wrap_exception(RuntimeError(SQL_ERROR_TEXT)).to_dict()
        assert body["message"].endswith(PUBLIC_MESSAGE_NOTE)
        assert PUBLIC_MESSAGE_NOTE not in str(body.get("detail"))


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    """独立临时库的测试客户端（与运行追踪页同一套做法）。"""
    import os

    db_path = tmp_path_factory.mktemp("sanitize_db") / "sanitize.db"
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


class TestApiNoLongerLeaksSchema:
    """端到端：真的让库坏掉，看接口到底下发了什么。"""

    def _break_db(self, monkeypatch):
        from app.core import database as db_module

        def boom(*args, **kwargs):
            from sqlalchemy.exc import OperationalError

            raise OperationalError("SELECT run_id, owner_id, task FROM agent_runs", {}, SQL_ERROR_TEXT)

        monkeypatch.setattr(db_module.DatabaseFactory, "session_scope", boom)

    def test_detail_500_keeps_status_code_and_hides_schema(self, client, monkeypatch):
        self._break_db(monkeypatch)
        resp = client.get("/api/runtime/runs/t-leak-check")
        assert resp.status_code == 500, resp.text[:200]
        body = resp.json()
        assert "读取失败" in body["message"], body
        for leak in ("[SQL:", "SELECT", "agent_runs", "owner_id", "[parameters:"):
            assert leak not in resp.text, f"响应里仍然带着 {leak}：{resp.text[:200]}"

    def test_response_carries_request_id_for_log_correlation(self, client, monkeypatch):
        self._break_db(monkeypatch)
        resp = client.get("/api/runtime/runs/t-leak-check")
        rid = resp.json().get("request_id")
        assert isinstance(rid, str) and rid, f"没有下发请求号：{resp.text[:200]}"
        assert re.fullmatch(r"[A-Za-z0-9_-]+", rid), rid

    def test_history_error_shares_the_same_ruler(self, client, monkeypatch):
        """第 141 轮的降级字段与本轮的 500 用同一把尺子，否则一处截干净、另一处漏表名。"""
        self._break_db(monkeypatch)
        resp = client.get("/api/runtime/runs")
        assert resp.status_code == 200, resp.text[:200]
        body = resp.json()
        assert body.get("history_available") is False, body
        hint = body.get("history_error") or ""
        assert hint, "读不出来却没有原因字段"
        for leak in ("agent_runs", "sqlite3", "[SQL:", "no such table"):
            assert leak not in hint, f"history_error 里漏出 {leak}：{hint!r}"

    def test_request_id_is_written_into_the_visible_line(self, client, monkeypatch):
        """「完整原因在日志里」这句话，用户拿不到请求号就兑现不了——号要在那一行上。"""
        self._break_db(monkeypatch)
        resp = client.get("/api/runtime/runs/t-leak-check")
        body = resp.json()
        rid = body.get("request_id")
        assert rid and f"请求号 {rid}" in body["message"], body

    def test_server_log_still_has_the_full_reason(self, client, monkeypatch, caplog):
        """截断的代价必须用「日志里还找得回」补回来，否则这处改动只是让故障更难查。"""
        self._break_db(monkeypatch)
        with caplog.at_level("WARNING"):
            client.get("/api/runtime/runs/t-leak-check")
        text = "\n".join(r.getMessage() for r in caplog.records)
        assert "读取失败" in text, text[:400]
        assert "[SQL:" in text or "agent_runs" in text, "日志里也没有完整原因，页面的截断就没有依据"


class TestLeakClassIsFrozen:
    """把「裸异常正文直下发」的剩余面积钉成常数：只许减，不许涨。"""

    def _scan(self):
        hits = []
        for path in list((ROOT / "app" / "api").rglob("*.py")) + list((ROOT / "app" / "core").rglob("*.py")):
            for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if re.search(r"logger|logging", line):
                    continue
                if "{exc}" in line or "str(exc)" in line:
                    hits.append((path.relative_to(ROOT).as_posix(), lineno, line.strip()))
        return hits

    def test_total_area_is_one_less_than_w93_registered(self):
        """第 141 轮收尾量到 144 处；第 142 轮把 ``evaluation_api`` 那处裸 500 归位到工厂，剩 143。

        第 149 轮新增入库任务详情接口，多出恰好一处
        （``knowledge_base_api.py`` 的「查询入库任务失败」，走 ``ExceptionFactory.database_error``），
        143 → **144**。涨的这一处不是裸下发：它同样经过响应出口净化。

        钉成常数而不是下限：**只许减不许涨**，涨一次就说明有人新写了一处裸下发。

        第 236 轮同步到 152（+8）。逐条看过，不是「凑数字」：
          · 7 处是 ``raise ExceptionFactory.database_error(...)`` —— 与 R149 那处同类，
            正文经工厂的统一出口净化；
          · 1 处 ``agent_api._tool_catalog`` 是**真的裸下发**（``tools_error`` 原样进响应、
            智能体表单还会显示出来）。同一轮已改成走 ``sanitize_public_message``，
            完整原因留在 ``logger.warning`` 里。
        所以这次涨的不是 8 处新债，是 7 处同型登记 + 1 处当场修掉。
        """
        hits = self._scan()
        assert len(hits) == 152, f"异常文本下发面变成 {len(hits)} 处，登记表需要同步：{hits[:5]}"

    def test_no_bare_http_500_carries_exception_text(self):
        """500 一律走异常工厂，页面才有单一的净化出口；409 那两处是自建文案，另议。"""
        hits = [h for h in self._scan() if "HTTPException" in h[2] and "500" in h[2]]
        assert hits == [], hits

    def test_every_database_site_goes_through_the_factory(self):
        """111 处 database_error 全靠出口净化，所以**不许**出现绕过工厂的裸 500。

        （第 149 轮 +1：入库任务详情的「查询入库任务失败」，同上一条的同一处。）
        （第 236 轮 +7：全部是 ``raise ExceptionFactory.database_error(...)``，
        见上一条的逐条说明；本断言同时要求每一处都以 ``raise ExceptionFactory.`` 开头，
        所以「多出来的都是走上工厂的」这件事是当场验过的，不是口头担保。）
        """
        hits = self._scan()
        database = [h for h in hits if "database_error" in h[2]]
        assert len(database) == 118, len(database)
        assert all("raise ExceptionFactory." in h[2] for h in database), [h for h in database if "raise ExceptionFactory." not in h[2]]

    def test_raw_detail_sites_are_only_the_two_lease_conflicts(self):
        """``detail=str(exc)`` 只剩两处 409 租约冲突：文案是自己写的，不含 SQL，裁定保留。"""
        hits = [h for h in self._scan() if "detail=str(exc)" in h[2]]
        assert len(hits) == 2, hits
        assert all("409" in h[2] for h in hits), hits
