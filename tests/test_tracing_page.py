"""第 10 轮：「运行追踪」页的守卫。

本轮 §8 走查查出 6 个缺陷，这里逐条钉住。每条都做过变异检验
（把修复退回旧写法，确认守卫真的会失败）——见 ``scripts/check_guards_mutation.py``。

对应关系：

===========  ==========================================================
G45          运行记录「读不出来」被报成「运行不存在」（404）
G46          「运行次数」拿首屏 50 条当全量，与同页分页器的 320 矛盾
G47          列表加载失败时顶部统计卡保留旧值
G48          运行列表没有状态筛选 / 关键词搜索
G49          任务标题截断既无省略号也无全文提示
G50          未收录价目的模型把「不知道多少钱」显示成 ``$0.00000``
G52          从库还原的运行耗时按「现在」重算，长期 running 的记录耗时无限增长
===========  ==========================================================
"""

import json
import re
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

INDEX = Path(__file__).parent.parent / "templates" / "index.html"


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    """独立临时库的测试客户端。"""
    import os

    db_path = tmp_path_factory.mktemp("tracing_db") / "tracing.db"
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


def _seed_runs(n=120, *, statuses=("succeeded", "failed", "running")):
    """直接写库播种运行记录（不经过模型）。"""
    from app.core.database import DatabaseFactory
    from app.models import AgentRun

    now = time.time()
    with DatabaseFactory.session_scope() as s:
        s.query(AgentRun).delete()
        for i in range(n):
            status = statuses[i % len(statuses)]
            s.add(
                AgentRun(
                    run_id=f"t-{i:04d}",
                    task=f"任务 {i}：统计第 {i} 季度销售情况",
                    strategy="react",
                    model="Qwen3-32B-FP8",
                    status=status,
                    output="ok" if status == "succeeded" else None,
                    error="超时" if status == "failed" else None,
                    started_at=now - (n - i) * 10,
                    finished_at=now - (n - i) * 10 + 2 if status != "running" else None,
                    duration_ms=2000,
                    usage_json=json.dumps({"total_tokens": 100}),
                    tool_calls_json=json.dumps([{"name": "search"}]),
                    events_json=json.dumps(
                        [
                            {"type": "run_started", "run_id": f"t-{i:04d}", "seq": 0, "ts": now, "data": {}},
                        ]
                    ),
                )
            )


# --------------------------------------------------------------------------- #
# G45：读不出来 ≠ 不存在
# --------------------------------------------------------------------------- #
class TestUnreadableIsNotMissing:
    def test_missing_row_returns_none(self, client):
        """记录真的不存在时才返回 None。"""
        from app.api import runtime_api

        runtime = runtime_api.get_runtime()
        assert runtime.registry.get("根本不存在") is None

    def test_db_failure_raises_unreadable(self, client, monkeypatch):
        """库读不出来时必须抛 RunRecordUnreadable，不能悄悄返回 None。"""
        from app.api import runtime_api
        from app.core import database as db_module
        from app.runtime import RunRecordUnreadable

        runtime = runtime_api.get_runtime()
        runtime.registry.clear()

        def boom(*a, **kw):
            raise RuntimeError("数据库连接被重置")

        monkeypatch.setattr(db_module.DatabaseFactory, "session_scope", boom)
        with pytest.raises(RunRecordUnreadable):
            runtime.registry.get("t-0000")

    def test_api_reports_500_not_404(self, client, monkeypatch):
        """接口层面：读不出来必须是 500 + 说明原因，而不是 404「运行不存在」。"""
        from app.api import runtime_api
        from app.core import database as db_module

        runtime = runtime_api.get_runtime()
        runtime.registry.clear()

        def boom(*a, **kw):
            raise RuntimeError("数据库连接被重置")

        monkeypatch.setattr(db_module.DatabaseFactory, "session_scope", boom)
        resp = client.get("/api/runtime/runs/t-0000")
        assert resp.status_code == 500, f"读不出来却回了 {resp.status_code}：{resp.text[:200]}"
        body = resp.json()
        msg = body.get("message") or body.get("detail") or ""
        assert "读取失败" in msg, f"报错没说明是「读取失败」：{msg!r}"
        assert "不存在" not in msg, f"仍然把「读不出来」说成「不存在」：{msg!r}"

    def test_absent_id_still_404(self, client):
        """不存在的 id 仍然 404——两种失败不能混为一谈。"""
        resp = client.get("/api/runtime/runs/从来没有过的运行")
        assert resp.status_code == 404

    def test_events_without_run_id_are_repaired(self, client):
        """老版本写的事件没有 run_id：要补上，而不是让整条记录读不出来。"""
        from app.core.database import DatabaseFactory
        from app.models import AgentRun
        from app.runtime import RunRegistry

        with DatabaseFactory.session_scope() as s:
            s.query(AgentRun).delete()
            s.add(
                AgentRun(
                    run_id="legacy-1",
                    task="老记录",
                    strategy="react",
                    status="succeeded",
                    started_at=time.time() - 60,
                    finished_at=time.time() - 59,
                    duration_ms=1000,
                    events_json=json.dumps([{"type": "run_started", "seq": 0}]),  # 缺 run_id
                )
            )
        record = RunRegistry().get("legacy-1")
        assert record is not None, "老版本事件缺 run_id 就把整条记录读没了"
        assert [e.run_id for e in record.events] == ["legacy-1"]

    def test_garbage_events_are_skipped_with_warning(self, client, caplog):
        """事件 JSON 里混进非对象元素：跳过并留痕，不影响其余事件。"""
        from app.core.database import DatabaseFactory
        from app.models import AgentRun
        from app.runtime import RunRegistry

        with DatabaseFactory.session_scope() as s:
            s.query(AgentRun).delete()
            s.add(
                AgentRun(
                    run_id="garbage-1",
                    task="坏事件",
                    strategy="react",
                    status="succeeded",
                    started_at=time.time() - 60,
                    finished_at=time.time() - 59,
                    duration_ms=1000,
                    events_json=json.dumps([1, 2, "x", {"type": "ok", "run_id": "garbage-1", "seq": 3}]),
                )
            )
        record = RunRegistry().get("garbage-1")
        assert record is not None
        assert len(record.events) == 1 and record.events[0].seq == 3


# --------------------------------------------------------------------------- #
# G52：历史耗时不许按「现在」重算
# --------------------------------------------------------------------------- #
class TestDurationIsNotRecomputed:
    def test_restored_duration_uses_stored_value(self, client):
        from app.core.database import DatabaseFactory
        from app.models import AgentRun
        from app.runtime import RunRegistry

        started = time.time() - 6 * 3600  # 六小时前开始，至今仍是 running
        with DatabaseFactory.session_scope() as s:
            s.query(AgentRun).delete()
            s.add(
                AgentRun(
                    run_id="stuck-1",
                    task="卡住的运行",
                    strategy="react",
                    status="running",
                    started_at=started,
                    finished_at=None,
                    duration_ms=2500,
                )
            )
        record = RunRegistry().get("stuck-1")
        assert record is not None
        assert record.to_dict()["duration_ms"] == 2500, "历史耗时被按「现在」重算，长期 running 的记录会无限变大"

    def test_in_memory_run_still_counts_live(self):
        """进程内运行中的记录仍按现算（耗时会自然增长），这是对的。"""
        from app.runtime import RunRecord

        rec = RunRecord(run_id="live", task="t", strategy="react", started_at=time.time() - 3)
        assert 2500 < rec.to_dict()["duration_ms"] < 6000


# --------------------------------------------------------------------------- #
# G46 / G48：筛选与全局统计
# --------------------------------------------------------------------------- #
class TestFiltersAndGlobalStats:
    def test_list_and_count_agree_on_filter(self, client):
        from app.api import runtime_api

        _seed_runs(120)
        registry = runtime_api.get_runtime().registry
        registry.clear()
        for status in ("succeeded", "failed", "running"):
            rows = registry.list(limit=200, status=status)
            total = registry.count(status=status)
            assert len(rows) == total == 40, f"{status}: list={len(rows)} count={total}"

    def test_keyword_filter_matches_task_and_id(self, client):
        from app.api import runtime_api

        _seed_runs(120)
        registry = runtime_api.get_runtime().registry
        registry.clear()
        assert registry.count(q="任务 7") == 11  # 任务 7 / 70~79
        assert registry.count(q="t-0007") == 1

    def test_stats_cover_all_runs_not_just_first_page(self, client):
        """核心：统计必须是全量，不能拿首屏 50 条充数。"""
        from app.api import runtime_api

        _seed_runs(120)
        registry = runtime_api.get_runtime().registry
        registry.clear()
        first_page = registry.list(limit=50)
        assert len(first_page) == 50, "前置条件：单页只拿得到 50 条"

        stats = registry.stats()
        assert stats["available"] is True
        assert stats["runs"] == 120, f"统计只覆盖了 {stats['runs']} 条，应为 120（全量）"
        assert stats["succeeded"] + stats["failed"] + stats["running"] == 120
        assert stats["success_rate"] == pytest.approx(40 / 120 * 100, abs=0.1)
        assert stats["total_tokens"] == 120 * 100
        assert stats["tool_calls"] == 120

    def test_stats_respects_filter(self, client):
        from app.api import runtime_api

        _seed_runs(120)
        registry = runtime_api.get_runtime().registry
        registry.clear()
        stats = registry.stats(status="failed")
        assert stats["runs"] == 40 and stats["failed"] == 40
        assert stats["success_rate"] == 0.0

    def test_stats_marks_unavailable_instead_of_zero(self, client, monkeypatch):
        """统计算不出来时必须是 available=False，不能把「不知道」报成 0。"""
        from app.api import runtime_api
        from app.core import database as db_module

        registry = runtime_api.get_runtime().registry
        registry.clear()

        def boom(*a, **kw):
            raise RuntimeError("库挂了")

        monkeypatch.setattr(db_module.DatabaseFactory, "session_scope", boom)
        stats = registry.stats()
        assert stats["available"] is False
        assert stats["success_rate"] is None and stats["avg_duration_ms"] is None

    def test_api_exposes_filter_params(self, client):
        _seed_runs(120)
        resp = client.get("/api/runtime/runs?limit=10&status=failed")
        assert resp.status_code == 200
        body = resp.json()
        assert body["total"] == 40
        assert all(r["status"] == "failed" for r in body["runs"])
        assert body["has_more"] is True and body["limit"] == 10

    def test_stats_endpoint_not_shadowed_by_run_id(self, client):
        """``/runs/stats`` 必须声明在 ``/runs/{run_id}`` 之前，否则会被当成 run_id。"""
        resp = client.get("/api/runtime/runs/stats")
        assert resp.status_code == 200
        assert "available" in resp.json()


# --------------------------------------------------------------------------- #
# W91（第 141 轮）：历史读不出来 ≠ 没有运行
# --------------------------------------------------------------------------- #
class TestUnreadableHistoryIsNotReportedAsEmpty:
    """库读不出来时，列表口必须把这件事**随结果**交回，而不是安静地少给几条。

    第 141 轮实测：删掉 ``agent_runs`` 表之后，同一条页面上的三个读法给出三种说法
    —— 明细 500（诚实）、统计 ``available=false``（诚实）、列表 200 + ``total=0``
    （谎）。列表那一份会让界面显示「你还没有运行记录」，把一次数据库故障
    说成了「这个人从没跑过」，正是本项目反复登记的「把一种失败说成另一种失败」。
    """

    @staticmethod
    def _boom(monkeypatch):
        from app.core import database as db_module

        def boom(*a, **kw):
            raise RuntimeError("库挂了")

        monkeypatch.setattr(db_module.DatabaseFactory, "session_scope", boom)

    def test_list_reports_the_failure_alongside_partial_rows(self, monkeypatch):
        """可用性优先：内存里的运行照常返回，但必须同时报出「历史读不出来」。"""
        from app.api import runtime_api
        from app.runtime.context import RunContext

        registry = runtime_api.get_runtime().registry
        registry.clear()
        # 走 start() 而不是直接塞 _records：列表读的是登记顺序 _order
        registry.start(RunContext(run_id="live-1", task="在跑的任务", strategy="react"))
        self._boom(monkeypatch)

        report: dict = {}
        rows = registry.list(limit=10, report=report)
        assert [r.run_id for r in rows] == ["live-1"], "读不出历史时仍应给出内存里那条运行"
        assert report.get("history_error"), "读不出历史却没有任何上报——界面会把不完整当成全部"

    def test_count_reports_the_failure_too(self, monkeypatch):
        """``count`` 是分页器上的「一共 N 条」，它读不出时同样必须说读不出。"""
        from app.api import runtime_api

        registry = runtime_api.get_runtime().registry
        registry.clear()
        self._boom(monkeypatch)

        report: dict = {}
        assert registry.count(report=report) == 0
        assert "库挂了" in report.get("history_error", ""), "总数读不出时没报原因，界面会显示「暂无运行记录」"

    def test_stats_failure_reason_reaches_the_report(self, monkeypatch):
        from app.api import runtime_api

        registry = runtime_api.get_runtime().registry
        registry.clear()
        self._boom(monkeypatch)

        report: dict = {}
        assert registry.stats(report=report)["available"] is False
        assert "库挂了" in report.get("history_error", "")

    def test_api_exposes_history_available_and_the_reason(self, client, monkeypatch):
        """接口口径：仍然是 200（可用性），但必须带 ``history_available=false`` 与原因。"""
        self._boom(monkeypatch)
        body = client.get("/api/runtime/runs").json()
        assert body["history_available"] is False
        assert "库挂了" in body["history_error"]

    def test_api_stats_carries_the_reason(self, client, monkeypatch):
        self._boom(monkeypatch)
        body = client.get("/api/runtime/runs/stats").json()
        assert body["available"] is False
        assert "库挂了" in body["history_error"], "统计只说不可用、不说为什么，用户与运维都无从判断"

    def test_healthy_read_reports_history_available(self, client):
        """特异性：库正常时不许报故障 —— 否则这个字段会被界面当成永久横幅。"""
        from app.api import runtime_api

        runtime_api.get_runtime().registry.clear()
        _seed_runs(3)
        body = client.get("/api/runtime/runs").json()
        assert body["history_available"] is True
        assert body["history_error"] is None
        assert body["total"] == 3

    def test_reported_reason_is_a_single_bounded_line(self, monkeypatch):
        """下发的原因只取第一行并截断 —— 驱动报错正文里有完整 SQL 与列名。

        这个字段会被渲染到普通用户的页面上，全文下发等于把库结构摊给他看；
        日志里仍然打全文（运维要的是全文，界面要的是「哪儿坏了」）。
        """
        from app.api import runtime_api

        registry = runtime_api.get_runtime().registry
        registry.clear()
        noisy = "no such table: agent_runs\n[SQL: SELECT agent_runs.run_id, agent_runs.owner_id FROM agent_runs]\n(Background on this error)"
        self._boom_message(monkeypatch, noisy)

        report: dict = {}
        registry.list(limit=5, report=report)
        reason = report["history_error"]
        assert "\n" not in reason, f"原因里带着换行 = 整段 SQL 下发到了界面：{reason!r}"
        assert "SELECT" not in reason and len(reason) <= 200, f"原因没截断：{reason!r}"

    @staticmethod
    def _boom_message(monkeypatch, message: str):
        from app.core import database as db_module

        def boom(*a, **kw):
            raise RuntimeError(message)

        monkeypatch.setattr(db_module.DatabaseFactory, "session_scope", boom)

    def test_registry_callers_that_do_not_pass_a_report_still_work(self, client):
        """``report`` 是可选出口：不传也要照常返回结果（评测与内部调用方按老签名调）。"""
        from app.api import runtime_api

        registry = runtime_api.get_runtime().registry
        registry.clear()
        rows = registry.list(limit=200)
        assert registry.count() >= len(rows), "不传 report 的调用方也要拿到正常结果"
        assert all(r.run_id for r in rows)


# --------------------------------------------------------------------------- #
# G50：未收录价目 ≠ 免费
# --------------------------------------------------------------------------- #
class TestCostHonesty:
    def test_unknown_model_is_not_priced(self):
        from app.runtime.tracing import is_priced

        assert is_priced("Qwen3-32B-FP8") is False
        assert is_priced("gpt-4o") is True

    def test_trace_exposes_cost_known(self):
        from app.runtime.tracing import TokenUsage, Trace

        t = Trace(run_id="r1", model="Qwen3-32B-FP8")
        t.add_usage(TokenUsage(prompt_tokens=10, completion_tokens=20, total_tokens=30))
        t.finish()
        data = t.to_dict()
        assert data["cost_known"] is False, "未收录的模型必须标出 cost_known=False"
        assert data["cost_usd"] == 0.0

        priced = Trace(run_id="r2", model="gpt-4o")
        priced.add_usage(TokenUsage(prompt_tokens=1000, completion_tokens=1000, total_tokens=2000))
        priced.finish()
        assert priced.to_dict()["cost_known"] is True
        assert priced.to_dict()["cost_usd"] > 0


# --------------------------------------------------------------------------- #
# 前端守卫（静态断言，指向「渲染结果」而不是「恰好出现的子串」）
# --------------------------------------------------------------------------- #
@pytest.fixture(scope="module")
def index_src():
    return INDEX.read_text(encoding="utf-8")


def _code_only(text):
    """剥掉 JS 注释与块注释，避免守到注释里的旧代码。"""
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"(?m)^\s*//.*$", "", text)


def _tracing_region(code):
    """只截取运行追踪页那一段（从 registerPage('tracing' 到下一页）。

    守卫要指向**本页**的行为。在整个文件里搜字符串会误伤别的页面——
    比如 ``api()`` 里的 ``res.statusText`` 是全局兜底，本来就该留着。
    """
    start = code.index("registerPage('tracing'")
    end = code.find("registerPage('logs'", start)
    return code[start : end if end > 0 else len(code)]


class TestTracingFrontendGuards:
    def test_stats_come_from_the_stats_endpoint(self, index_src):
        """G46：统计必须取自服务端聚合接口。"""
        code = _code_only(index_src)
        assert "/api/runtime/runs/stats" in code, "顶部统计没有走服务端聚合接口"
        assert "trStatsRuns" not in code, "仍在用首屏那一批当全量统计"

    def test_failure_covers_the_stats_area(self, index_src):
        """G47：列表失败时统计卡必须一起进入失败态。"""
        code = _code_only(index_src)
        # 在 trLoad 的 catch 里必须能看到统计的失败处理
        match = re.search(r"async function trLoad\(append\)\{(.*?)\n\}", code, re.S)
        assert match, "找不到 trLoad"
        body = match.group(1)
        assert "catch" in body and "trStatsFail" in body, "trLoad 失败时没有处理统计卡，旧数字会留在屏幕上"

    def test_filters_exist_and_are_passed_to_both_requests(self, index_src):
        """G48：筛选条件要同时作用于列表与统计。"""
        code = _code_only(index_src)
        assert 'id="trStatus"' in code, "没有状态筛选"
        assert 'id="trQ"' in code, "没有关键词搜索"
        assert "trFilterQuery" in code, "筛选条件没有统一生成"
        region = _tracing_region(code)
        # 两个请求都要带同一套条件
        assert re.search(r"/api/runtime/runs\?limit=.*?qs", region), "列表请求没带筛选条件"
        assert re.search(r"/api/runtime/runs/stats.*?qs", region), "统计请求没带筛选条件"

    def test_task_title_has_ellipsis_and_tooltip(self, index_src):
        """G49：截断要留省略号，并给出全文提示。"""
        code = _code_only(index_src)
        assert re.search(r"title=\"\$\{esc\(full\)\}\"", code), "任务标题没有 title 提示"
        assert "TR_TITLE_MAX" in code and "'…'" in code, "截断没有省略号"

    def test_cost_uses_cost_known(self, index_src):
        """G50：成本要区分「未收录」与「0 元」，且必须 fail-closed。"""
        code = _code_only(index_src)
        assert "trCostHtml" in code, "成本没有走统一渲染"
        assert "cost_known" in code, "成本没有区分未收录价目"
        assert "未收录价目" in code, "未收录价目时没有给用户可读的说明"
        # 只有明确 true 才报金额：老记录没有该字段，按「缺失 = 已收录」处理会永远显示 $0.00000
        assert re.search(r"cost_known\s*!==\s*true", code), "成本没有 fail-closed，缺失字段会被当成 0 元"

    def test_no_statusText_fallback_in_tracing(self, index_src):
        """运行追踪页不得回退到 ``statusText``（后端两种错误形状都要读）。

        只查本页：``api()`` 里的 ``res.statusText`` 是全局最后兜底，本来就该留着。
        """
        region = _code_only(_tracing_region(_code_only(index_src)))
        assert "trStatsFail" in region
        assert "statusText" not in region

    def test_unreadable_history_is_not_shown_as_empty(self, index_src):
        """W91：读不出历史时显示「读不出来 + 原因 + 重试」，不许显示空态。"""
        region = _code_only(_tracing_region(_code_only(index_src)))
        assert "history_available" in region, "前端没有读服务端的「历史是否读得出」，故障会被当成没有运行"
        assert "历史运行读不出来" in region, "没有把「读不出」讲成一句用户能懂的话"
        assert "trHistErr" in region, "读不出状态没有存下来，下一次渲染又回到空态"
        # 空态必须只在「不是读不出」时出现，否则同屏同时出现「读不出来」和「你还没有运行记录」
        assert re.search(r"histBox\?\s*''\s*:\s*`<div class=\"empty\"", region), (
            "读不出历史时空态没有被排除，用户会同时看到「读不出来」和「你还没有运行记录」两种互相矛盾的说法"
        )

    def test_pager_is_withheld_when_history_is_partial(self, index_src):
        """W91：历史读不出时「已显示 N / N」是假的全量，宁可不显示分页器。"""
        region = _code_only(_tracing_region(_code_only(index_src)))
        assert re.search(r"trHistErr\s*\?\s*''\s*:\s*pagerBar", region), (
            "不完整清单仍然带着分页器，把「内存里这几条」显示成「一共这几条」"
        )

    def test_stats_unavailable_shows_the_reason(self, index_src):
        """W91：统计不可用要说清为什么，光说「暂不可用」用户只能反复刷新。"""
        region = _code_only(_tracing_region(_code_only(index_src)))
        assert re.search(r"统计暂不可用\$\{s\.history_error", region), "统计不可用时没有带出服务端原因"
