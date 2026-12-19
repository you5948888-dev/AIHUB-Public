"""两把体检尺子的**自检**守卫：列表契约（`check_list_contract.py`）
与字段名契约（`check_field_contract.py`）。

第 33 轮。判据来自第 32 轮：

> **「尺子瞎了」与「页面干净」长得一模一样。**
> 任何体检尺子都必须自带「注入已知缺陷 → 看它报不报得出来」的自检，
> 且自检失败则整轮数字作废。

第 32 轮把这条补给了裁剪体检。这两个脚本当时只有静态检查：
它们报「失败 0」/「没有发现」时，无法区分「真的没问题」与「尺子不工作」。

本文件守四件事：

1. **尺子真的会验自己** —— `self_check()` 现在通过，且它覆盖尺子能吐出的
   **每一个级别**（ok / warn / fail），不是只验一个方向。
2. **自检有牙** —— 把尺子**故意改坏**（`classify` 恒返回 ok、
   `match_endpoint` 恒返回空 / 恒返回 None），`self_check()` 必须报失败。
   这一条比「自检通过」重要得多：只会说「通过」的自检等于没有自检。
3. **判定逻辑本身对** —— 逐条跑 `SELF_CHECK_CASES`，验 `classify()`
   的**敏感性**（已知缺陷报得出）与**特异性**（合规响应不误伤）。
4. **两个脚本的 `--self-check` 能独立跑**（退出码 0），
   这样横向验收与变异检验都能低成本地把它当尺子用。

第 38 轮补第 5、6 条：

5. **列表契约尺子不能「一项都没问过」就报「失败 0」** —— 它的收尾原先是
   `return 1 if fails else 0`，与第 34 轮那 18 把尺子、第 35 轮裁剪体检
   是**同一个缺陷**。现在接了共享尺子（非空性 + 字面量下限 + 统一退出码）。
6. **「不适用」不能冒充「合规」** —— `classify()` 原先把「非列表接口」
   判成 `ok`，于是「接口某天不再返回集合」这个真实回归会被显示成「合规」。
   第 38 轮把它单列成 `skip` 级。

这两个脚本没有重依赖（`httpx` 是 `main()` 里惰性导入），可以直接加载；
与 `test_clipping_ruler.py`（必须用 AST 读，因为会起浏览器）不同。
"""

from __future__ import annotations

import ast
import importlib.util
import io
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
#: 第 81 轮那几个「子进程依赖口径」的当事文件。
#: **放模块级而不是塞进测试方法里**：`check_guard_targets_exist.py` 会把
#: 方法内的拼路径读法记成「判不了」，而那个上限是「不许涨」的
#: —— 放模块级就不多不少，不必去动上限（第 78 轮同一处的做法）。
DB_SOURCES_RULER = SCRIPTS / "verify_db_sources.py"
FINAL_SWEEP_RULER = SCRIPTS / "final_sweep.py"
MUTATION_RULER = SCRIPTS / "check_guards_mutation.py"
UI_ALL_ENTRY = SCRIPTS / "verify_ui_all.sh"
PERM_E2E_ENTRY = SCRIPTS / "verify_permissions_e2e.sh"

sys.path.insert(0, str(ROOT))
from scripts._ui_ruler import child_pythonpath  # noqa: E402


def _load(filename: str):
    """按文件路径加载 scripts/ 下的脚本，不污染 sys.path。"""
    path = SCRIPTS / filename
    assert path.exists(), f"找不到脚本：{path}"
    spec = importlib.util.spec_from_file_location("_af_guard_" + path.stem, path)
    assert spec and spec.loader, f"无法加载：{path}"
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _code_only(source: str) -> str:
    """丢掉注释与自成一句的字符串（docstring），只留可执行的代码。

    第 48 轮确立（技能 L8）：静态判据若在**原始源码**上匹配，文档字符串里
    为说明「这个写法被禁」而举的反例会被当成违规。这里用 ``tokenize`` 精确剥离。

    **实现细节**：``NEWLINE`` / ``NL`` 也**必须**更新「上一个有效 token」——
    否则紧接着的落单字符串前面记的是上一句的 ``NAME``，
    于是 docstring 不被删掉，整个剥离静默失效（第 48 轮实测踩过）。
    """
    import io as _io
    import tokenize as _tok

    out: list[str] = []
    prev_sig = _tok.NEWLINE
    try:
        toks = list(_tok.generate_tokens(_io.StringIO(source).readline))
    except (_tok.TokenError, IndentationError):
        return source
    for tok in toks:
        if tok.type == _tok.COMMENT:
            continue
        if tok.type == _tok.STRING and prev_sig in (_tok.NEWLINE, _tok.NL, _tok.INDENT, _tok.DEDENT):
            prev_sig = tok.type
            continue
        out.append(tok.string)
        prev_sig = tok.type if tok.type not in (_tok.NEWLINE, _tok.NL) else _tok.NEWLINE
    return " ".join(out)


@pytest.fixture(scope="module")
def list_ruler():
    return _load("check_list_contract.py")


@pytest.fixture(scope="module")
def field_ruler():
    return _load("check_field_contract.py")


# --------------------------------------------------------------------------
# 列表契约尺子
# --------------------------------------------------------------------------


class TestTheListRulerProvesItself:
    def test_the_self_check_passes(self, list_ruler):
        ok, problems = list_ruler.self_check()
        assert ok, f"自检应当通过，实得问题：{problems}"

    def test_the_self_check_covers_every_level_the_ruler_can_emit(self, list_ruler):
        covered = {case[3] for case in list_ruler.SELF_CHECK_CASES}
        assert covered == set(list_ruler.LEVELS), (
            f"自检没有覆盖所有级别：覆盖了 {covered}，尺子能吐 {set(list_ruler.LEVELS)}。"
            " 只验一个方向的自检等于没验。"
        )

    def test_there_is_a_specificity_control(self, list_ruler):
        """必须有一个「完全合规」的对照样本 —— 见谁都报的尺子同样没用。"""
        compliant = [
            case for case in list_ruler.SELF_CHECK_CASES
            if case[3] == "ok" and isinstance(case[1], dict) and "has_more" in case[1]
        ]
        assert compliant, "自检里没有「完全合规」的对照样本，特异性没被验到"

    @pytest.mark.parametrize(
        "label,body,has_paging,expect",
        [
            ("有分页参数却缺 total", {"items": [1, 2, 3]}, True, "fail"),
            ("缺 has_more 且已到上限",
             {"items": list(range(10)), "total": 50, "limit": 10}, True, "fail"),
            ("顶层不是 dict 也不是 list", "oops", True, "fail"),
            ("未分页·全量返回", {"items": [1, 2, 3]}, False, "warn"),
            ("纯数组", [1, 2, 3], True, "warn"),
            ("列表键非 items", {"conversations": []}, True, "warn"),
            ("完全合规",
             {"items": [], "total": 0, "limit": 10, "offset": 0, "has_more": False},
             True, "ok"),
        ],
    )
    def test_the_rules_hold(self, list_ruler, label, body, has_paging, expect):
        got, msg = list_ruler.classify(body, has_paging)
        assert got == expect, f"{label}：期望 {expect}，实得 {got}（{msg}）"

    def test_the_self_check_fails_when_the_ruler_is_blind(self, list_ruler, monkeypatch):
        """**本文件最重要的一条。** 把尺子改成恒返回 ok，自检必须报失败。

        只会说「通过」的自检等于没有自检 —— 这一条专门验它有牙。
        """
        monkeypatch.setattr(list_ruler, "classify", lambda body, paging: ("ok", "什么都好"))
        ok, problems = list_ruler.self_check()
        assert not ok, "尺子恒返回 ok，自检却说通过 —— 这个自检是死的"
        assert problems, "自检报了失败却没给出任何原因"

    def test_the_self_check_fails_when_a_level_is_uncovered(self, list_ruler, monkeypatch):
        """只留 fail 用例，自检必须指出「warn/ok 没覆盖」。"""
        monkeypatch.setattr(
            list_ruler, "SELF_CHECK_CASES",
            [("只有一条", {"items": [1]}, True, "fail")],
        )
        ok, problems = list_ruler.self_check()
        assert not ok, "自检只覆盖一个级别却说通过 —— 覆盖度检查没生效"
        assert any("覆盖" in p or "级别" in p for p in problems), problems

    def test_it_refuses_to_conclude_when_the_self_check_fails(
        self, list_ruler, monkeypatch
    ):
        monkeypatch.setattr(list_ruler, "self_check", lambda: (False, ["尺子坏了"]))
        assert list_ruler.main() == 2, "自检失败时必须以 2 退出（结论作废），而不是照常出数"


# --------------------------------------------------------------------------
# 第 38 轮：列表契约尺子
# --------------------------------------------------------------------------


@pytest.fixture(scope="module")
def ui_ruler():
    return _load("_ui_ruler.py")


class TestTheListRulerCannotReportZeroFailuresOnAnEmptyScan:
    """「失败 0」与「一项都没问过」必须分得开（第 38 轮）。

    收尾原先是 ``return 1 if fails else 0``：分类到 0 个接口时同样报「全绿」。
    这与第 34 轮那 18 把尺子（``0 == len(RESULTS)`` / ``all([])``）、
    第 35 轮裁剪体检（``showPage`` 静默失败）是**同一个缺陷**。
    """

    def test_the_ruler_uses_the_shared_verdict(self, list_ruler):
        """接共享尺子 = 拿到非空性门 + 下限判据 + **唯一一份**退出码约定。"""
        src = (SCRIPTS / "check_list_contract.py").read_text(encoding="utf-8")
        assert "from scripts._ui_ruler import" in src, "没有接共享尺子"
        assert ".finish()" in src, "没有走共享尺子的判定出口"
        # 判据必须看**代码**，不能看整份源码：模块 docstring 里就举着
        # 「原先收尾是 return 1 if fails else 0」这个反例，
        # 用 `not in src` 会被自己的文档误伤（第 33 轮那条教训）。
        tree = ast.parse(src)
        vacuous = [
            node.lineno
            for node in ast.walk(tree)
            if isinstance(node, ast.Return)
            and isinstance(node.value, ast.IfExp)
            and isinstance(node.value.test, ast.Name)
            and node.value.test.id in {"fails", "RESULTS", "results", "failed"}
        ]
        assert not vacuous, (
            f"第 {vacuous} 行还留着「空即绿」的收尾 —— 0 个接口时会报「失败 0」"
        )

    def test_the_floor_is_a_recorded_literal(self, list_ruler):
        """下限必须是**记录下来的字面量**，不能写成 ``len(ENDPOINTS)``。

        写成 ``len(ENDPOINTS)`` 时下限与实测量**同源**：清单被清空，
        两边一起变成 0，判据空转。第 37 轮在 ``verify_ui_walk.py``
        上记下过这条（它的下限就是 ``len(PAGES)``）。
        """
        src = (SCRIPTS / "check_list_contract.py").read_text(encoding="utf-8")
        assert re.search(r"^MIN_CHECKS = \d+$", src, re.M), "下限不是字面量"
        assert "min_checks=len(" not in src, "下限与实测量同源，判据会空转"

    def test_clearing_the_endpoint_list_is_caught_by_the_literal_floor(self, list_ruler, ui_ruler):
        """两条判据是**互补**的，缺一条就有一个洞。

        清单被清空时 ``measured == declared == 0``，非空性函数看不出问题
        （``0 == 0``）—— 那一半由尺子的字面量下限兜住。这条把两半都钉住。
        """
        assert list_ruler.non_emptiness_problems(0, 0) == [], (
            "非空性函数在 0/0 时本就该沉默 —— 它挡的是「清单项数与记录数不一致」"
        )
        empty = ui_ruler.Ruler("空", min_checks=list_ruler.MIN_CHECKS, stream=io.StringIO())
        assert empty.finish() == ui_ruler.EXIT_NOT_MEASURED, (
            "清单被清空（0 条记录）时，字面量下限没有把它判成「尺子没量」"
        )

    def test_the_non_emptiness_predicate_has_teeth(self, list_ruler):
        """纯函数能被**真调用** —— 这正是第 35/36 轮那条教训。"""
        assert list_ruler.non_emptiness_problems(24, 25), "少一条记录没被报出来"
        assert list_ruler.non_emptiness_problems(26, 25), "多一条记录没被报出来"
        assert list_ruler.non_emptiness_problems(25, 25) == [], "全对上却报了问题"


class TestTheRulerDoesNotSilentlyChangeItsOwnCriterion:
    """第 49 轮：`has_paging` 的**输入来源**读不到时，判据会静默漂移。

    `classify(body, has_paging)` 的第二个参数会改变判定结果。它来自
    `/openapi.json`。原先读不到它时，`except` 里只 `print` 一行、`paged` 留空，
    下游 `paged.get(path, True)` 对**每一个**接口都返回 `True` ——
    判据从「按接口自己的声明」漂移成「一律有分页」，**方向永远是「更严」**。
    而这件事**不进任何 `record()`**：提示行不是判据（第 48 轮那条）。
    """

    def test_the_paging_reader_is_a_pure_function(self, list_ruler):
        """它必须能脱离网络被真调用 —— 否则没法自检、没法守卫。"""
        assert callable(list_ruler.paged_from_spec)

    def test_it_reads_paging_declarations_correctly(self, list_ruler):
        """敏感性：声明了 limit/page_size 的读成 True，没声明的读成 False。"""
        got = list_ruler.paged_from_spec({
            "paths": {
                "/a": {"get": {"parameters": [{"name": "limit"}]}},
                "/b": {"get": {"parameters": [{"name": "q"}]}},
                "/c": {"get": {}},
            }
        })
        assert got["/a"] is True, "声明了 limit 却没被读成「有分页」"
        assert got["/b"] is False, "没声明分页参数却被读成「有分页」"
        assert got["/c"] is False, "缺 parameters 时被误判成「有分页」"

    def test_unreadable_spec_yields_empty_not_all_true(self, list_ruler):
        """非空性：读不出来时返回**空 dict**。

        这是本轮的核心 —— 旧的 `paged.get(path, True)` 让「读不出」
        等价于「全部有分页」，那正是判据漂移本身。空 dict 才是「读不出」。
        """
        assert list_ruler.paged_from_spec({"paths": {}}) == {}
        assert list_ruler.paged_from_spec(None) == {}
        assert list_ruler.paged_from_spec("oops") == {}
        assert list_ruler.paged_from_spec({}) == {}

    def test_the_input_source_is_a_judged_record_not_a_print(self, list_ruler):
        """读不到 OpenAPI 必须进尺子的判定项（`check()`/`record()`），不能只是 `print`。

        第 49 轮订正：这条**必须用 `check()` 回显**，不能只 `record()` ——
        `record()` 是「只记录不打印」，本脚本的逐条接口断言用它是对的
        （自带分组报告格式），但这条判据**没有别的回显路径**，
        上层脚本（`verify_ui_all.sh` 的 grep）就无从断言它。
        实测：用 `record()` 时那行断言在横向验收里**先报红**。
        """
        src = (SCRIPTS / "check_list_contract.py").read_text(encoding="utf-8")
        # 字符串字面量会被 `_code_only()` 剥掉，所以这条用**原始源码**匹配。
        assert '"OpenAPI 可读' in src, "OpenAPI 可读性没有被记成判定项"
        code = _code_only(src)
        assert "spec_error" in code, "没有把「读不出来」这件事捕获成变量"
        # `_code_only` 会在 token 之间插空格（`ruler . check (`），故用正则。
        assert re.search(r"ruler\s*\.\s*check\s*\(", code), (
            "这条判据用了 `record()`（只记不打印）—— 上层脚本 grep 不到，"
            "横向验收会先报红。它没有别的回显路径，必须用 `check()`"
        )
        # 而且**读不到 OpenAPI 的那一支**（`False`）必须走 `check()` 回显 ——
        # 第 87 轮：把 `ruler.check(` 换成 `print(` 时，上面那句「存在任意
        # `ruler.check(`」仍成立（别处还有），于是「OpenAPI 可读」不再是判定项，
        # 上层脚本 grep 不到、无从判负。所以这里要点名锁定那个分支。
        assert re.search(r'ruler\s*\.\s*check\(\s*False,\s*"OpenAPI 可读', src), (
            "读不到 OpenAPI 的分支把判定退化成了 print —— 判据漂移无人判负"
        )
        # 旧的兜底写法（读不到就一律按有分页）必须已被删除
        assert "分页参数一律按「有」处理" not in code, (
            "还留着「读不到就一律按有分页」的静默兜底 —— 那就是判据漂移"
        )

    def test_the_paging_default_is_no_longer_used_for_the_verdict(self, list_ruler):
        """逐条接口时不得再退回 `paged.get(path, True)` 这个隐藏默认值。"""
        src = (SCRIPTS / "check_list_contract.py").read_text(encoding="utf-8")
        code = _code_only(src)
        # `_code_only` 在 token 之间插空格（`paged . get ( path , True )`），
        # 直接搜子串是**恒真**的 —— 第 87 轮实测：把 `hp = paged.get(path)` 改回
        # `paged.get(path, True)` 后，原先那句子串断言仍然通过。必须用正则。
        assert not re.search(r"paged\s*\.\s*get\s*\(\s*path\s*,\s*True\s*\)", code), (
            "逐条接口仍在用 `paged.get(path, True)` —— 读不出时会把全部接口当成有分页"
        )

    def test_the_decayed_criterion_is_visible_in_the_message(self, list_ruler):
        """判负的那条消息要说清**后果**，不能只说「读不到」。"""
        src = (SCRIPTS / "check_list_contract.py").read_text(encoding="utf-8")
        assert "退化成" in src, "消息没说清「判据已退化」这个后果"

    def test_the_self_check_has_teeth_for_the_paging_reader(self, list_ruler, monkeypatch):
        """把 `paged_from_spec` 改成「恒返回全部 True」，自检必须报失败。"""
        monkeypatch.setattr(
            list_ruler, "paged_from_spec",
            lambda spec: {p: True for p in ((spec or {}).get("paths") or {})}
            if isinstance(spec, dict) else {},
        )
        ok, problems = list_ruler.self_check()
        assert not ok, "自检对「分页声明恒为有」视而不见"
        assert any("特异性" in p or "非空性" in p for p in problems), problems

    def test_the_extra_record_count_is_reconciled_with_the_floor(self, list_ruler):
        """`MIN_CHECKS == len(ENDPOINTS) + EXTRA_RECORDS` —— 字面量下限的对账。"""
        assert list_ruler.EXTRA_RECORDS >= 1, "新增了附加记录却没登记"
        assert list_ruler._floor_reconciles() == [], list_ruler._floor_reconciles()

    def test_an_out_of_sync_floor_is_caught(self, list_ruler, monkeypatch):
        """对账函数要有牙：把下限改错，必须报出来。"""
        monkeypatch.setattr(list_ruler, "MIN_CHECKS", 1)
        problems = list_ruler._floor_reconciles()
        assert problems, "下限对不上却没被报出来"
        assert any("对账失败" in p for p in problems), problems

    def test_the_scan_line_reports_both_numbers(self, list_ruler):
        """报告里必须**同时**有「量到多少」与「清单多长」—— 只有一个数字时，
        「量到 0」与「清单为 0」看不出区别。

        第 49 轮：报的是**接口记录数**（`interface_records` = 总记录数 − 附加记录数），
        因为新增的「OpenAPI 可读」那条记录**不属于「接口」**——直接把
        `ruler.total`（= 接口数 + 1）灌进这一行会变成 `量到 26/25`。
        """
        src = (SCRIPTS / "check_list_contract.py").read_text(encoding="utf-8")
        assert "量到 {interface_records}/{declared} 个接口" in src, "报告里看不到扫描规模"
        assert "跳过 {len(buckets['skip'])}" in src, "报告里看不到跳过数"
        # 数字从哪来也要钉住：`interface_records` 必须**减掉**附加记录 ——
        # 第 87 轮：把 `= measured - EXTRA_RECORDS` 改回 `= measured` 时，
        # 上面那两句（只查格式串）仍成立，于是「OpenAPI 可读」那条会被算成接口，
        # 报告变成 `量到 26/25`。
        code = _code_only(src)
        assert re.search(
            r"interface_records\s*=\s*measured\s*-\s*EXTRA_RECORDS", code
        ), (
            "接口记录数没有减掉附加记录 —— 会把「OpenAPI 可读」那条算成「接口」，"
            "报告变成「量到 26/25」"
        )

    def test_a_blank_line_is_printed_when_the_counts_disagree(self, list_ruler):
        """不一致时必须打一行 `!!` 说明 —— 只靠退出码不够，
        「为什么是 3」要能直接从日志里读出来。"""
        src = (SCRIPTS / "check_list_contract.py").read_text(encoding="utf-8")
        assert 'print(f"!! {p}")' in src, "记录数不一致时没有可读的提示行"

    def test_the_self_check_notices_a_broken_emptiness_predicate(
        self, list_ruler, monkeypatch
    ):
        """把非空性判据改成恒返回空，自检必须报失败 —— 否则这一条没人守。"""
        monkeypatch.setattr(list_ruler, "non_emptiness_problems", lambda _m, _d: [])
        ok, problems = list_ruler.self_check()
        assert not ok, "自检对「非空性判据恒返回空」视而不见"
        assert any("非空性判据" in p for p in problems), problems


class TestOnlyFailCountsAsAFailure:
    """第 38 轮：``warn`` / ``skip`` 都不是失败。

    「22 处 WARN 是这把尺子的常态」这个事实必须有**唯一的编码处** ——
    一旦有人把 ``!= "fail"`` 写成 ``== "ok"``，22 处 WARN 会全部变成失败，
    尺子当场失去意义（而界面上只会显示「失败 22」，看不出是判据写错了）。
    """

    @pytest.mark.parametrize(
        "level,expected",
        [("ok", False), ("warn", False), ("skip", False), ("fail", True)],
    )
    def test_only_fail_is_a_failure(self, list_ruler, level, expected):
        assert list_ruler.is_failure(level) is expected

    def test_the_scan_uses_that_predicate(self, list_ruler):
        """判据必须被**真的用上**，不能只是躺在那里。"""
        src = (SCRIPTS / "check_list_contract.py").read_text(encoding="utf-8")
        assert "is_failure(level)" in src, "扫描没有用 is_failure() 判成败"


class TestNotApplicableIsNotCompliant:
    """第 38 轮：「不适用」冒充「合规」是一类**错误事实**（第 7 轮那族）。"""

    def test_a_non_collection_response_is_skipped_not_ok(self, list_ruler):
        level, msg = list_ruler.classify({"status": "ok"}, True)
        assert level == "skip", f"非列表接口被判成 {level} —— 它会冒充「合规」"
        assert level != "ok"

    def test_the_skip_level_exists_and_is_covered(self, list_ruler):
        assert "skip" in list_ruler.LEVELS, "尺子没有「跳过」这一级"
        assert any(c[3] == "skip" for c in list_ruler.SELF_CHECK_CASES), (
            "自检没有覆盖 skip 级 —— 那一档没被验过"
        )

    def test_the_self_check_still_covers_every_level(self, list_ruler):
        ok, problems = list_ruler.self_check()
        assert ok, problems
        covered = {c[3] for c in list_ruler.SELF_CHECK_CASES}
        assert covered == set(list_ruler.LEVELS), (covered, list_ruler.LEVELS)

    def test_a_collection_under_a_non_standard_key_is_still_warn(self, list_ruler):
        """有列表就不是「不适用」—— 别把两类混成一个级别。"""
        level, _msg = list_ruler.classify({"conversations": []}, True)
        assert level == "warn"

    def test_the_list_contains_no_non_collection_endpoint(self, list_ruler):
        """``/api/models/list`` 返回 ``{current_provider, provider_name, config}``
        （``app/api/model_api.py:266``）—— 没有列表，违反清单自己的注释。
        第 38 轮把它删掉了；这条钉住「别再加回来」。

        通用判据在运行时：横向验收断言 ``跳过 0``。
        """
        paths = [p for p, _label in list_ruler.ENDPOINTS]
        assert "/api/models/list" not in paths, (
            "/api/models/list 不是集合接口，不该出现在「只列返回集合的接口」的清单里"
        )
        assert len(paths) == len(set(paths)), "清单里有重复路径（会被问两遍）"
        # 第 49 轮：下限 = 接口数 + 附加记录数，别直接跟 MIN_CHECKS 比。
        assert list_ruler._floor_reconciles() == [], (
            f"清单 {len(paths)} 项 + 附加 {list_ruler.EXTRA_RECORDS} 条 ≠ 下限 "
            f"{list_ruler.MIN_CHECKS} —— 增删接口/附加记录时要同时改下限"
        )

    def test_the_horizontal_runner_asserts_the_skip_count(self):
        """「跳过 0」必须被上层断言 —— 否则 skip 变了也没人知道。"""
        src = (SCRIPTS / "verify_ui_all.sh").read_text(encoding="utf-8")
        assert re.search(r'LC_SKIP[^\n]*\|\|[^\n]*FAILED\+=', src), (
            "横向验收没有把「跳过数不为 0」判成失败"
        )
        assert re.search(r'"\$\{LC_SKIP:-x\}" = "跳过 0"', src), (
            "横向验收没有断言「跳过 0」这个具体值"
        )

    def test_the_horizontal_runner_asserts_the_openapi_readability(self):
        """第 49 轮：OpenAPI 读不到 → 分页判据漂移，必须被上层判负。

        判据是那条 `[PASS] OpenAPI 可读` 的 grep —— 它存在即「判据没漂」的证据。
        """
        src = (SCRIPTS / "verify_ui_all.sh").read_text(encoding="utf-8")
        assert "grep -a -q" in src and "OpenAPI 可读" in src, (
            "横向验收没有断言「OpenAPI 可读」—— 判据漂移会混过去"
        )
        assert "OpenAPI 不可读" in src and "FAILED+=" in src, (
            "没有把「OpenAPI 不可读」判成失败"
        )

    def test_the_horizontal_runner_judges_the_exit_code(self):
        """退出码要判：非空性（3）与下限陈旧（5）都是失败，「没量成」(4) 另记。

        **第 82 轮修正**：`check_list_contract.py` 有「连不上服务 → 无环境(4)」
        通路（第 66 轮），于是 `list_contract` 段的判定从手写的
        `[ "$LC_RC" -eq 0 ] || FAILED+=…` 收口到共享的 `record_rc()` ——
        后者把 4 记进 `NO_ENV`、其余非 0 记进 `FAILED`（同第 80 轮那批尺子）。
        判据随之从「有没有一个 `-eq 0` 字面量」改成「有没有走 `record_rc`」：
        原判据只钉了「判过退出码」，钉不住「4 与 1 分开了没有」。
        """
        src = (SCRIPTS / "verify_ui_all.sh").read_text(encoding="utf-8")
        assert re.search(r'record_rc "list_contract\(exit=\$LC_RC\)" "\$LC_RC"', src), (
            "横向验收没有判列表契约的退出码（非空性会退 3、无环境会退 4）"
        )

    def test_the_horizontal_runner_judges_the_static_guard_candidates(self):
        """静态守卫尺子（第 39 轮）必须接进横向验收，且**候选数不许涨过基线**。

        两件事都要钉住：
          · 没接线 —— 这把尺子跑不跑都没人知道；
          · 接了但把判定放宽成「>= 0」/ 干脆不判 —— 新写一条没剥注释的守卫
            （实证过会漏报的真缺陷形状）就无人发现。

        **第 47 轮修正**：判据由「必须为 0」改为「不许涨过基线 `SGT_CAND_BASELINE`」。
        为什么不用 0：第 47 轮修好了这把尺子**路径解析丢目录**的真 bug，
        于是 `runtime.html` 里的断言**第一次**被真正量到，冒出 3 处候选。
        那 3 处经逐条核对都是真没牙的假象（token 在真代码里都有），
        但「从来没有被量过」本身才是缺陷 —— 用「必须为 0」会把这 3 处
        **正确的发现**判成回归、逼人回去把路径改坏。
        （候选数是提示级信号：尺子自己的注释写明「本尺子不判恒真，
        要确认某条候选真没牙，唯一办法是给它补一条变异看它红不红」。）
        """
        src = (SCRIPTS / "verify_ui_all.sh").read_text(encoding="utf-8")
        assert "check_static_guard_teeth.py" in src, (
            "横向验收没有调用静态守卫尺子 —— 它跑不跑都没人知道"
        )
        assert re.search(r'SGT_CAND[^\n]*\|\|[^\n]*FAILED\+=', src), (
            "横向验收没有把「候选数涨过基线」判成失败"
        )
        m_base = re.search(r'SGT_CAND_BASELINE=(\d+)', src)
        assert m_base, "横向验收没有登记候选数基线（涨过即失败）"
        # 第 87 轮：基线必须是**正数** —— 写成 0 等于把判据退回「必须为 0」，
        # 会把修好路径后新增的**正确**候选判成回归（第 47 轮的原意）。
        assert int(m_base.group(1)) > 0, (
            f"候选数基线被写成 {m_base.group(1)} —— 判据退回「必须为 0」，"
            "会把第 47 轮修好路径后新增的正确候选判成回归"
        )
        assert re.search(r'"\$\{SGT_CAND:-999\}" -le "\$SGT_CAND_BASELINE"', src), (
            "横向验收没有把候选数与基线做比较"
        )
        # 反面：不许回退成「必须为 0」（那会把第 47 轮的正确发现判成回归）
        assert not re.search(r'"\$\{SGT_CAND:-x\}" = "0"', src), (
            "候选数judgement 回退到了「必须为 0」—— 会把修好路径后新增的正确候选判成回归"
        )

    def test_every_ruler_block_treats_only_zero_as_success(self):
        """**第 42 轮修正**：原先这里断言 `-ge 2`，并写着「0/1 才是尺子本身没问题」。

        **这句话是错的。** `_ui_ruler.py` 的契约是：`0` 成功 / `1` **有失败** /
        `2` 自检失败 / `3` 没量 / `4` 无环境 / `5` 下限陈旧。
        退出码 1 就是失败，而且是静态守卫尺子唯一能表达「扫到的断言数低于下限」的方式。

        实证：把 `MIN_ASSERTIONS` 改成 999999（模拟扫描器坏掉）后，尺子打印
        `尺子判定：失败`、退 **1**，而 `尺子自检 通过`、`候选 0 处` ——
        原判据（`-ge 2` + 候选数 + 自检行）三条全过，**汇总行会写「全部通过」**。

        判据：**手写「哪些退出码算失败」的枚举，两个方向都会错**
        （`-ge 2` 放过 1、`-le 1` 接受 1）。统一成「只有 0 是成功」。
        """
        src = (SCRIPTS / "verify_ui_all.sh").read_text(encoding="utf-8")
        # 反例：不该再出现「放过 1」或「接受 1」的写法
        assert not re.search(r'\[ "\$SGT_RC" -ge 2 \]', src), (
            "static_guard_teeth 又用回了 `-ge 2` —— 退出码 1（真失败）会被放过"
        )
        assert not re.search(r'\[ "\$UC_RC" -le 1 \]', src), (
            "ui_ruler_contract 又用回了 `-le 1` —— 退出码 1（真失败）会被接受"
        )
        assert not re.search(r'\[ "\$FC_RC" -ge 2 \]', src), (
            "field_contract 又用回了 `-ge 2` —— 退出码 1（真失败）会被放过"
        )
        # 正例：三处都要判 `-ne 0`
        for var in ("SGT_RC", "UC_RC", "FC_RC"):
            assert re.search(r'\[ "\$' + var + r'" -ne 0 \]', src), (
                f"{var} 没有统一判 `-ne 0`（只有 0 是成功）"
            )

    def test_the_runner_checks_the_ui_ruler_contract_global_problems(self):
        """`global_problems`（`[可疑] <文本>`）原先无人检查。

        它是「per_file 为空、尺子却仍判失败」的唯一出口 ——
        本轮实测：把 `GLOB` 改成匹配不到任何文件后，脚本退 **1**，
        `未达契约 0` 与 `尺子自检 通过` 都成立，只有 `[可疑] 按 ... 一个脚本都没扫到`
        这一行说出了真相。原判据（`-le 1`）把它放过了。
        """
        src = (SCRIPTS / "verify_ui_all.sh").read_text(encoding="utf-8")
        assert re.search(r'UC_SUSPECT=', src), (
            "横向验收没有统计 ui_ruler_contract 的全局可疑条数"
        )
        assert re.search(r'\$\{UC_SUSPECT:-0\}" = "0"', src), (
            "横向验收没有把「全局可疑条数不为 0」判成失败"
        )
        # 同一段的**退出码**判据也要有牙（第 87 轮）：上面两句只查 `UC_SUSPECT`，
        # 于是把 `[ "$UC_RC" -ne 0 ] && FAILED+=…` 改成 `[ "$UC_RC" -le 1 ] || …`
        # （退出码 1 被放过）时，这条用例仍通过。这里点名锁定它。
        assert re.search(r'\[ "\$UC_RC" -ne 0 \]', src), (
            "ui_ruler_contract 段的退出码没有判成「只有 0 是成功」"
        )
        assert not re.search(r'\[ "\$UC_RC" -le 1 \]', src), (
            "ui_ruler_contract 段的退出码用了 `-le 1` —— 真失败 1 被放过"
        )


# --------------------------------------------------------------------------
# 字段名契约尺子
# --------------------------------------------------------------------------


def _write_synthetic(tmp: Path) -> tuple[Path, Path]:
    """搭一份「合成前端 + 合成接口」，带一个已知缺失的字段。

    接口里那个 ``zzz_synthetic_key`` 是**刻意取的、真 app 不可能有的键名** ——
    这样「注入的目录到底有没有生效」就能被断言钉住，而不是靠
    `items`/`total` 这种真 app 里也有的键碰巧通过。

    返回 (api 目录, index.html 路径)。
    """
    api = tmp / "api"
    api.mkdir()
    (api / "fake_api.py").write_text(
        "from fastapi import APIRouter\n"
        'router = APIRouter(prefix="/api/fake")\n'
        "\n"
        '@router.get("/things")\n'
        "async def list_things():\n"
        '    return {"items": [], "total": 0, "zzz_synthetic_key": 1}\n',
        encoding="utf-8",
    )
    index = tmp / "index.html"
    index.write_text(
        "const d = unwrap(await get('/api/fake/things'));\n"
        "  console.log(d.items);             // 后端有 → 不该报\n"
        "  console.log(d.zzz_missing_field); // 后端没有 → 必须报\n",
        encoding="utf-8",
    )
    return api, index


class TestTheFieldRulerProvesItself:
    def test_the_self_check_passes(self, field_ruler):
        ok, problems = field_ruler.self_check()
        assert ok, f"自检应当通过，实得问题：{problems}"

    def test_it_reads_endpoints_from_the_directory_it_is_given(
        self, field_ruler, tmp_path
    ):
        api, _ = _write_synthetic(tmp_path)
        endpoints = field_ruler.load_endpoints(api)
        assert endpoints, "合成接口没有被解析出来"
        keysets = [k for _m, _p, k in endpoints]
        assert any("zzz_synthetic_key" in ks for ks in keysets), (
            f"传入的 api 目录没生效（真 app 的接口被读到了）：{keysets}"
        )

    def test_it_scans_the_index_it_is_given(self, field_ruler, tmp_path):
        _, index = _write_synthetic(tmp_path)
        hits = field_ruler.scan(index)
        fields = {h[4] for h in hits}
        assert {"items", "zzz_missing_field"} <= fields, f"合成前端没被读全：{fields}"

    def test_it_resolves_the_synthetic_url(self, field_ruler, tmp_path):
        api, index = _write_synthetic(tmp_path)
        endpoints = field_ruler.load_endpoints(api)
        hits = field_ruler.scan(index)
        resolved = {
            h[4] for h in hits
            if field_ruler.match_endpoint(endpoints, h[0], h[1]) is not None
        }
        assert resolved == {"items", "zzz_missing_field"}, (
            f"合成读取没被解析到接口上：{resolved}"
        )

    def test_it_does_not_crash_when_the_last_statement_runs_to_eof(
        self, field_ruler, tmp_path
    ):
        """回归守卫：`_statement_bound` 可能返回 `len(lines)`，
        此时 `offsets[bound]` 越界。

        这是第 33 轮补自检时**暴露出来的一个潜伏缺陷**：原先直接
        `offsets[bound]`，对「末尾 20 行内出现 unwrap 赋值」的文件会
        IndexError。真实 index.html 恰好在末尾没有这种赋值，所以一直没触发。
        """
        index = tmp_path / "index.html"
        index.write_text(
            "const a = 1;\n"
            "const d = unwrap(await get('/api/fake/things'));\n"
            "  console.log(d.items);\n",
            encoding="utf-8",
        )
        hits = field_ruler.scan(index)  # 不得抛 IndexError
        assert any(h[4] == "items" for h in hits), f"末尾那条语句没被读到：{hits}"

    def test_the_self_check_fails_when_the_ruler_flags_everything(
        self, field_ruler, monkeypatch
    ):
        """特异性失效（见谁都报）时，自检必须报失败。"""
        monkeypatch.setattr(field_ruler, "match_endpoint", lambda eps, m, u: set())
        ok, problems = field_ruler.self_check()
        assert not ok, "尺子把什么都报成缺失，自检却说通过 —— 特异性没被验到"
        assert any("特异性" in p for p in problems), problems

    def test_the_self_check_catches_a_ruler_that_never_flags(
        self, field_ruler, monkeypatch
    ):
        """敏感性失效（漏报）时，自检必须报失败。"""
        monkeypatch.setattr(
            field_ruler, "match_endpoint",
            lambda eps, m, u: {"items", "zzz_missing_field"},
        )
        ok, problems = field_ruler.self_check()
        assert not ok, "尺子什么都不报，自检却说通过 —— 敏感性没被验到"
        assert any("敏感性" in p for p in problems), problems

    def test_the_self_check_fails_when_nothing_matches(self, field_ruler, monkeypatch):
        """非空性失效（什么都没匹配上）时，自检必须报失败。

        少了这一条，「特异性」会因为「什么都没匹配上」而**假通过**。
        """
        monkeypatch.setattr(field_ruler, "match_endpoint", lambda eps, m, u: None)
        ok, problems = field_ruler.self_check()
        assert not ok, "尺子什么都没匹配上，自检却说通过 —— 非空性没被验到"
        assert any("对上" in p or "匹配" in p for p in problems), problems

    def test_it_refuses_to_conclude_when_the_self_check_fails(
        self, field_ruler, monkeypatch
    ):
        monkeypatch.setattr(field_ruler, "self_check", lambda: (False, ["尺子坏了"]))
        assert field_ruler.main() == 2, "自检失败时必须以 2 退出（结论作废）"


class TestAddingAParameterDidNotBreakTheOldInjectionPoints:
    """第 33 轮：把写死的路径改成参数时，**默认值不能写成模块全局**。

    默认参数在函数**定义时**求值。写成 ``= INDEX`` 会把模块全局钉死在
    import 那一刻，于是既有的 `monkeypatch.setattr(tool, "INDEX", ...)`
    这条注入口就失效了。实测代价：直接打破了一条既有守卫
    `tests/test_field_contract.py::test_scan_bounds_reads_by_statement`。

    修法是默认取 ``None``、在函数体里再回落（``INDEX if index_path is None``）。
    这两条守卫钉住「两条路都还在」：既有的模块全局注入，与新的显式参数。
    """

    def test_index_can_still_be_injected_via_the_module_global(
        self, field_ruler, tmp_path, monkeypatch
    ):
        fake = tmp_path / "index.html"
        fake.write_text(
            "const d = unwrap(await get('/api/x'));\n  use(d.zzz_only_here);\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(field_ruler, "INDEX", fake)
        fields = {h[4] for h in field_ruler.scan()}
        assert "zzz_only_here" in fields, "模块全局 INDEX 这条注入口失效了"

    def test_api_dir_can_still_be_injected_via_the_module_global(
        self, field_ruler, tmp_path, monkeypatch
    ):
        api, _ = _write_synthetic(tmp_path)
        monkeypatch.setattr(field_ruler, "API_DIR", api)
        keysets = [k for _m, _p, k in field_ruler.load_endpoints()]
        assert any("zzz_synthetic_key" in ks for ks in keysets), (
            f"模块全局 API_DIR 这条注入口失效了：{keysets}"
        )


# --------------------------------------------------------------------------
# 两把尺子都要能独立跑自检
# --------------------------------------------------------------------------


class TestBothRulersExposeASelfCheckEntryPoint:
    @pytest.mark.parametrize(
        "script",
        ["check_list_contract.py", "check_field_contract.py"],
    )
    def test_the_self_check_cli_exits_zero(self, script):
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / script), "--self-check"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
        assert proc.returncode == 0, (
            f"{script} --self-check 退出码 {proc.returncode}\n"
            f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
        )
        assert "通过" in proc.stdout, proc.stdout


class TestMainPrintsAGreppableSelfCheckLine:
    """上层脚本靠 grep 这一行来区分「尺子坏了」与「数字变了」。

    所以自检的**结论必须出现在 stdout 上**，不能只在退出码里。
    """

    @pytest.mark.parametrize(
        "script",
        ["check_list_contract.py", "check_field_contract.py"],
    )
    def test_the_failing_line_is_printed_and_the_exit_code_is_two(
        self, script, capsys, monkeypatch
    ):
        mod = _load(script)
        monkeypatch.setattr(mod, "self_check", lambda: (False, ["尺子坏了"]))
        assert mod.main() == 2, "自检失败必须以 2 退出"
        out = capsys.readouterr().out
        assert "尺子自检 失败" in out, f"没有打印可 grep 的失败行：\n{out}"

    def test_the_passing_line_is_printed(self, field_ruler, capsys):
        # field_contract 是纯静态的，跑得很快；退出码 1 是它的常态（有可疑）。
        assert field_ruler.main() in (0, 1)
        out = capsys.readouterr().out
        assert "尺子自检 通过" in out, f"没有打印可 grep 的通过行：\n{out}"


class TestTheMutationHarnessChecksItsOwnAnchors:
    """变异清单里的锚点必须还在 —— **烂掉的锚点等于失效的守卫**。

    这类问题只会以 `SETUP-FAIL` 的形式在**全量跑**时露头；子集跑
    （`M28`）根本走不到它。实测：M145 的锚点从**第 29 轮**起就烂了
    （中间件改走 `check_identity`），而中间几轮报的「N/N 全绿」
    都是**子集跑**的数字 —— **子集的「全绿」不是全量的「全绿」**。
    """

    def test_every_mutation_anchor_still_exists(self):
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "check_guards_mutation.py"), "--check-anchors"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
        )
        assert proc.returncode == 0, (
            "变异清单里有锚点已经烂掉（那些守卫不再有效）：\n"
            f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
        )
        assert "锚点自检 通过" in proc.stdout, proc.stdout

    def test_the_anchor_check_proves_it_can_detect_a_bad_anchor(self):
        """锚点自检自带探针：**先证明它能报出坏锚点，再采信它的「全都在」**。

        判据同第 32/33 轮。少了这条，把 `check_anchors()` 改成恒返回空
        也能让上面那条守卫通过。
        """
        src = (SCRIPTS / "check_guards_mutation.py").read_text(encoding="utf-8")
        assert "_ANCHOR_PROBE" in src, "锚点自检没有探针"
        assert "锚点自检失效" in src, "锚点自检没有「探针没被报出来」这条自检"
        # 探针文字必须是**运行时拼出来的**，否则它就出现在本文件里、
        # patch() 会匹配到它自己，探针永远「找得到」。
        # （实测踩过一次：探针的后半段被另一条变异的 old 字符串带进了文件。）
        assert '_ANCHOR_PROBE_TEXT = "__AF-" + "ANCHOR-" + "PROBE-"' in src, (
            "探针锚点被写成了字面量（或拼得不完整）—— 它会匹配到自己，等于没有探针"
        )

    def test_every_anchor_can_be_selected_from_the_pool(self):
        """锚点的 `-k` 选择式必须真能在 `TEST_FILES` 里选到用例（第 116 轮）。

        M710 第一次报「没量成」，就是因为守的 `tests/test_helpers.py` **不在这个池里**。
        `--check-anchors` 原先只验「要替换的片段还在不在」，验不到「选不选得中」，
        于是这类锚点可以烂很多轮，每次结果都只是「不算抓住」。
        """
        mod = _load("check_guards_mutation.py")
        bad = mod.unselectable_anchors()
        assert bad == [], "这些锚点在 `-k` 池里选不到用例：\n" + "\n".join(bad)

    def test_the_selectability_check_can_report_a_missing_pool_entry(self, monkeypatch):
        """判据自带反证：把 `test_helpers.py` 摘出池，它必须点名 M710 —— 否则「空列表」没意义。"""
        mod = _load("check_guards_mutation.py")
        monkeypatch.setattr(
            mod, "TEST_FILES",
            [p for p in mod.TEST_FILES if p != "tests/test_helpers.py"],
        )
        bad = mod.unselectable_anchors()
        assert any("M710" in b for b in bad), (
            "摘掉池里一个文件，选中性判据却没报出对应的锚点（它等于没有判据）"
        )


class TestTheMutationHarnessCountsHonestly:
    """「已抓住」必须证明**至少有一条用例真的跑了并失败**（第 85 轮）。

    旧判据只看 `returncode != 0`，于是两种「没量成」被记成「已抓住 ✓」：
      ① `-k` 选不中用例时 pytest 退 **5**（不是断言失败）；
      ② 解释器**起不了 pytest**（托管解释器没配 `.pylibs`）时**每条**变异都非 0
         —— 全量报 N/N 而一条测试都没跑（本轮实测的假绿）。
    框架现在还要**先证明自己的解释器能起 pytest**，否则报「没量成」(4)。
    """

    @staticmethod
    def _stub(monkeypatch, rc: int, stdout: str, stderr: str = ""):
        """把框架里的 `subprocess` 换成一个**只会吐固定结果**的替身。"""
        from types import SimpleNamespace

        mod = _load("check_guards_mutation.py")
        proc = SimpleNamespace(returncode=rc, stdout=stdout, stderr=stderr)
        monkeypatch.setattr(mod, "subprocess", SimpleNamespace(run=lambda *a, **k: proc))
        return mod

    def test_a_real_failure_counts_as_caught(self, monkeypatch):
        mod = self._stub(monkeypatch, 1, "1 failed, 15 deselected in 1.04s\n")
        verdict, _ = mod.run_tests("whatever")
        assert verdict == "caught", "有用例真的失败了，却不算「抓住」"

    def test_running_no_tests_is_not_a_catch(self, monkeypatch):
        mod = self._stub(monkeypatch, 5, "no tests ran in 0.01s\n")
        verdict, _ = mod.run_tests("whatever")
        assert verdict == "notmeasured", "pytest 退 5（没选到用例）被当成了「已抓住」"

    def test_a_broken_interpreter_is_not_a_catch(self, monkeypatch):
        mod = self._stub(monkeypatch, 1, "", "ModuleNotFoundError: No module named 'pytest'\n")
        verdict, _ = mod.run_tests("whatever")
        assert verdict == "notmeasured", "解释器起不了 pytest 时不可当成「已抓住」"

    def test_a_not_measured_verdict_keeps_the_child_output(self, monkeypatch):
        """第 116 轮：判「没量成」必须把 pytest 自己打的最后一行带上。

        实测：M446 两次偶发「退码 1 但没看见用例失败」，结论只有这一句，
        pytest 的实际输出被扔掉 —— 只能单跑复现才知道发生了什么。
        没量成的结论不给证据，与第 95/98/115 轮同一条规矩。
        """
        mod = self._stub(monkeypatch, 1, "Fatal Python error: init_fs_encoding\n")
        verdict, summary = mod.run_tests("whatever")
        assert verdict == "notmeasured"
        assert "init_fs_encoding" in summary, "「没量成」没带 pytest 的最后一行输出"

    def test_main_reports_no_env_when_pytest_is_unavailable(self, monkeypatch):
        """解释器起不了 pytest 时 `main()` 必须报 4，而不是全量「已抓住」。"""
        mod = self._stub(monkeypatch, 1, "", "No module named 'pytest'\n")
        assert mod.main() == mod.EXIT_NO_ENV, (
            "变异框架的解释器起不了 pytest 时没有报「没量成」(4) —— "
            "那会让全量变异都被误判成「已抓住」"
        )


class TestTheHarnessRejectsUnknownArguments:
    """第 123 轮 W64：拼错参数不许静默变成全量。

    实测事故：把 `final_sweep` 的 `--mutations M577` 传给本脚本，旧实现忽略未知
    参数、直接开跑全量；`--only` 不带值时同理。两条都在子进程里钉死。
    """

    def _run(self, *args: str) -> tuple[int, str]:
        env = dict(os.environ)
        env["PYTHONPATH"] = child_pythonpath()
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "check_guards_mutation.py"), *args],
            cwd=str(ROOT), env=env, capture_output=True, text=True,
            timeout=120, encoding="utf-8", errors="replace",
        )
        return proc.returncode, (proc.stdout or "") + (proc.stderr or "")

    def test_a_foreign_flag_is_rejected_not_rewritten_to_full_run(self):
        rc, out = self._run("--mutations", "M1")
        assert rc == 2, out[-400:]
        assert "参数错误" in out and "未知参数 --mutations" in out
        assert "本轮范围" not in out, "未知参数又触发了全量"

    def test_only_without_a_value_is_rejected(self):
        rc, out = self._run("--only")
        assert rc == 2, out[-400:]
        assert "--only 后面没有值" in out
        assert "本轮范围" not in out


class TestGateCRulersRejectUnknownArguments:
    """第 123 轮 W65：门 C 尺子拼错开关不许「打一行用法再报绿」。

    取证：这六把尺子在 `main()` 末尾发现多余参数时只 `print("用法：…")`，
    随后仍 `return ruler.finish()`（全过时 = 0）。把 `--self-check` 拼成
    `--self-chek`，尺子会照常跑完并给出「绿」——调用方看不出自己拼错了。
    """

    RULERS = (
        ("check_request_field_consumption.py", ("--self-check", "--list")),
        ("check_enum_branch_coverage.py", ("--self-check", "--list")),
        ("check_unwired_modules.py", ("--self-check", "--list")),
        ("check_doc_file_references.py", ("--self-check", "--list", "--strict")),
        ("check_unwired_symbols.py", ("--self-check", "--list")),
        ("check_ui_ruler_contract.py", ("--self-check",)),
    )

    @pytest.mark.parametrize("script,allowed", RULERS, ids=[r[0] for r in RULERS])
    def test_a_mistyped_flag_is_an_error_not_a_green_run(self, script, allowed):
        env = dict(os.environ)
        env["PYTHONPATH"] = child_pythonpath()
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / script), "--self-chek"],
            cwd=str(ROOT), env=env, capture_output=True, text=True,
            timeout=120, encoding="utf-8", errors="replace",
        )
        out = (proc.stdout or "") + (proc.stderr or "")
        assert proc.returncode == 2, out[-400:]
        assert "参数错误" in out and "--self-chek" in out, out[-400:]
        assert "尺子自检 通过" not in out, "参数错误之后仍然跑完了自检/全量"
        for flag in allowed:
            assert flag in out, f"用法行没告诉调用方 {flag} 是合法的"


class TestTheMutationHarnessNeverTruncatesTheSource:
    """第 121 轮：门 B 就地改写业务源码，中止时不允许留下 0 字节文件。

    实测事故：第 5 批跑 `templates/index.html` 的变异时进程被终止，旧写法
    ``io.open(path, "w").write(...)`` 已经截断、还没来得及写，页面文件成了
    0 字节，随后门 C 的六条「失败」全是这个残留造成的假象。
    """

    def test_a_failed_replace_leaves_the_original_byte_for_byte(self, tmp_path, monkeypatch):
        mod = _load("check_guards_mutation.py")
        path = tmp_path / "sample.py"
        path.write_text("def f():\n    return 1\n", encoding="utf-8")
        before = path.read_bytes()

        def boom(*_args, **_kwargs):
            raise OSError("模拟进程在替换前被杀")

        monkeypatch.setattr(mod.os, "replace", boom)
        with pytest.raises(OSError):
            mod._atomic_write(path, b"def f():\n    return 2\n")

        assert path.read_bytes() == before, "替换失败时原文件被截断/改写了"
        assert not list(tmp_path.glob("*.af-mutation-tmp")), "失败后临时文件没清掉"

    def test_a_successful_write_replaces_atomically_and_cleans_up(self, tmp_path):
        mod = _load("check_guards_mutation.py")
        path = tmp_path / "sample.py"
        path.write_text("old\n", encoding="utf-8")

        mod._atomic_write(path, b"new\n")

        assert path.read_bytes() == b"new\n"
        assert not list(tmp_path.glob("*.af-mutation-tmp")), "临时文件没被 os.replace 消费掉"
        # 就地改写点必须走原子写；留一处 `io.open(path, "w")` 就等于事故还能复发。
        src = (SCRIPTS / "check_guards_mutation.py").read_text(encoding="utf-8")
        assert 'io.open(path, "w"' not in src, "变异写入又回到了先截断后写的旧路径"
        assert "path.write_bytes(raw)" not in src, "还原路径又回到了非原子的 write_bytes"


class TestTheMutationHarnessSurvivesATransientLock:
    """第 124 轮 W77：Windows 的瞬时占用不许把整批变异报成「代码有毛病」。

    实测事故：门 B 第 1 批在 `_atomic_write` 的 `os.replace` 上撞
    `PermissionError: [WinError 5] 拒绝访问。: 'templates\\.index.html.af-mutation-tmp'
    -> 'templates\\index.html'` —— 变异文件当场被 `finally` 还原、仓库没脏，
    但整批 111 条**一条没量**，退码 1 按约定读作「量够了，但有失败」，
    `final_sweep` 汇总成「还不能收尾 —— 这些阶段真的失败了：B 变异检验」。
    杀毒/索引器扫到新写入的文件时就会这样，**重试两次即过**。
    """

    def test_a_locked_replace_is_retried_and_still_lands(self, tmp_path, monkeypatch):
        mod = _load("check_guards_mutation.py")
        path = tmp_path / "sample.py"
        path.write_text("old\n", encoding="utf-8")
        real_replace = mod.os.replace
        state = {"calls": 0, "slept": []}

        def flaky(src, dst):
            state["calls"] += 1
            if state["calls"] < 3:
                raise PermissionError(5, "拒绝访问（模拟占用）")
            real_replace(src, dst)

        monkeypatch.setattr(mod.os, "replace", flaky)
        monkeypatch.setattr(mod, "_sleep", lambda seconds: state["slept"].append(seconds))

        mod._atomic_write(path, b"new\n")

        assert path.read_bytes() == b"new\n", "替换被瞬时占用挡下后没有重试，写入丢了"
        assert state["calls"] == 3, f"重试次数不对：{state['calls']}"
        assert state["slept"], "重试之间没等就直接再撞同一把锁"
        assert not list(tmp_path.glob("*.af-mutation-tmp")), "重试成功后临时文件没清掉"

    def test_a_permanently_locked_replace_still_raises_without_residue(
        self, tmp_path, monkeypatch
    ):
        mod = _load("check_guards_mutation.py")
        path = tmp_path / "sample.py"
        path.write_bytes(b"old\n")

        def always_locked(*_args, **_kwargs):
            raise PermissionError(5, "拒绝访问（模拟一直占用）")

        monkeypatch.setattr(mod.os, "replace", always_locked)
        monkeypatch.setattr(mod, "_sleep", lambda seconds: None)
        with pytest.raises(PermissionError):
            mod._atomic_write(path, b"new\n")

        assert path.read_bytes() == b"old\n", "重试耗尽后原文件被动过"
        assert not list(tmp_path.glob("*.af-mutation-tmp")), "失败后临时文件留在业务目录里"

    def test_main_reports_no_env_when_the_mutant_cannot_be_written(self, monkeypatch):
        """写不进 = **没量成**（4），不是「有毛病」（1）。

        这条判据把 W77 现场那个读数（整批退 1、汇总说「真的失败了」）改成
        「尺子这一条没量成」—— 与「解释器起不了 pytest」同一种处理。
        """
        from types import SimpleNamespace

        mod = _load("check_guards_mutation.py")
        proc = SimpleNamespace(returncode=0, stdout="pytest 9.1.1\n", stderr="")
        monkeypatch.setattr(mod, "subprocess", SimpleNamespace(run=lambda *a, **k: proc))

        def locked(path, data):
            # 只有「写入的内容与现场不同」才算变异写入；`finally` 的还原调用放行。
            if path.read_bytes() != data:
                raise PermissionError(5, "拒绝访问（模拟占用）")

        monkeypatch.setattr(mod, "_atomic_write", locked)
        assert mod.main() == mod.EXIT_NO_ENV, (
            "变异写不进去时门 B 报了「有毛病」(1) —— "
            "原文件一个字没改，真相是这一条没量成"
        )


class TestTheHorizontalRunnerSurfacesTheSelfCheck:
    """`verify_ui_all.sh` 必须把尺子自检的状态报出来，且自检失败要算失败。

    否则「尺子坏了」会被显示成「数字变了」—— 本项目反复吃亏的
    「把一种失败说成另一种失败」。
    """

    def test_the_field_contract_block_reports_the_self_check(self):
        text = (ROOT / "scripts" / "verify_ui_all.sh").read_text(encoding="utf-8")
        assert "尺子自检 (通过|失败)" in text, "横向脚本没有把字段契约的自检状态报出来"
        assert "FC_RC" in text, "横向脚本没有单独判字段契约的退出码"

    def test_the_field_contract_block_accepts_the_normal_exit_code(self):
        """第 40 轮起这把尺子接了共享尺子，**常态退出码是 0**。

        改造前它的收尾是 `return 1 if bad else 0`，于是「可疑 16 处」这个
        **常态**被表达成退出码 1，runner 只能写 `-le 1` 让步。
        接共享尺子后「可疑」是**提示级 record**（不判失败），退出码 1 只剩
        「有失败」一个含义。

        **第 42 轮修正**：第 40 轮这里原写「runner 判 `>= 2` 为失败，
        0/1 都是尺子本身可信」—— **后半句是错的**。「1 = 有失败」是共享尺子的
        契约，本尺子目前虽不产生它，但判据不该替它假设；统一成「只有 0 是成功」
        才不会有方向性错误。
        """
        text = (ROOT / "scripts" / "verify_ui_all.sh").read_text(encoding="utf-8")
        assert '[ "$FC_RC" -ne 0 ]' in text, (
            "退出码判定应统一成「只有 0 是成功」（`-ne 0`）"
        )
        assert '"$FC_RC" -ge 2' not in text, (
            "旧的 `-ge 2` 判定还在 —— 它放过退出码 1（有失败）"
        )
        assert '"$FC_RC" -le 1' not in text, (
            "旧的 `-le 1` 判定还在 —— 它接受退出码 1（有失败）"
        )

    def test_the_field_contract_block_judges_the_scan_volume(self):
        """**第 40 轮的核心**：runner 必须判「扫到了多少处字段读取」。

        改造前这把尺子**没有下限**，扫到 0 处时 `bad` 也是 0，
        于是它返回 0 报「干净」—— 「尺子瞎了」与「页面干净」输出完全相同。
        现在下限（`MIN_READS`）锚在脚本里，runner 这层也要把实测值判一遍，
        否则脚本被改坏（下限归零）而 runner 看不出来。
        """
        text = (ROOT / "scripts" / "verify_ui_all.sh").read_text(encoding="utf-8")
        assert "FC_READS" in text, "横向脚本没有把「扫到的字段读取处数」报出来"
        assert re.search(r'FC_READS[^\n]*-ge 240[^\n]*\|\|[^\n]*FAILED\+=', text), (
            "横向脚本没有判「扫到的读取处数 >= 240」—— 扫描坏掉时会被显示成「干净」"
        )

    def test_the_script_itself_has_a_scan_volume_floor(self):
        """下限必须**写在尺子里**，不能只写在 runner 里。

        只写 runner 的话，`python scripts/check_field_contract.py` 单独跑时
        仍然是「扫到 0 处 → 返回 0 报干净」；而单跑正是人排查时的第一动作。
        """
        mod = _load("check_field_contract.py")
        assert hasattr(mod, "MIN_READS"), "尺子里没有下限常量 MIN_READS"
        assert mod.MIN_READS >= 200, (
            f"MIN_READS={mod.MIN_READS} 太小，挡不住「正则烂了、只扫到个位数」"
        )


class TestTheSelfCheckLineIsGreppable:
    """**自检那一行必须可 grep，且「未打印」必须算失败**（第 40 轮）。

    第 40 轮横向运行实测：`static_guard_teeth -> 尺子自检 未打印 · 候选 0 处`
    —— 而判定**照样通过**。根因有两层：

    ① 那把尺子**主路径只在自检失败时打印**，正常跑时报告里没有「尺子自检」
       四个字，runner 的 grep 取到空值；
    ② runner 对「未打印」不做判定，只判候选数。

    合起来的后果：**自检失败时报告写「未打印」，而判定通过** ——
    正是本项目反复吃亏的「把一种失败说成另一种失败」。

    这两条对**每一把**接进来的尺子都成立，所以做成通用检查。
    """

    def test_every_engine_reports_its_self_check_on_the_main_path(self):
        """主路径必须打印可 grep 的自检结论行（成功也要打）。

        **第 87 轮修**：原先查的是裸词元 ``"尺子自检 通过"``。但那句话在
        ``--self-check`` 模式里也有（如 ``"尺子自检 通过 · 五侧…"``，注意
        **没有**前导空格），于是「把主路径那一行删掉」照样通过
        （M288d 正是这样一直「未被抓住」）。全项目各把尺子的约定是：
        **主路径**用 ``"  尺子自检 通过（…"``（两个前导空格），
        ``--self-check`` 模式用 ``"尺子自检 通过 · …"``。判据按主路径形态来。
        """
        for name in ("check_static_guard_teeth.py", "check_field_contract.py"):
            src = (ROOT / "scripts" / name).read_text(encoding="utf-8")
            # 「尺子自检」这个措辞是 runner grep 的锚点，两个方向都要有，
            # 且必须是**主路径**那一版（两个前导空格）。
            assert '"  尺子自检 通过' in src, (
                f"{name} 的主路径没有打印「尺子自检 通过」—— runner 会写「未打印」"
            )
            assert '"  尺子自检 失败' in src, (
                f"{name} 的主路径没有打印「尺子自检 失败」"
            )

    def test_the_runner_fails_when_the_self_check_is_not_printed(self):
        """runner 对「未打印」必须判失败，不能只打出来。"""
        text = (ROOT / "scripts" / "verify_ui_all.sh").read_text(encoding="utf-8")
        for var in ("SGT_SELF", "FC_SELF", "UC_SELF"):
            # 实际写法是 `[ "$FC_SELF" = "尺子自检 通过" ] || FAILED+=(`
            # —— 变量在**比较**里用的是裸 `$VAR`（不是 `${VAR}`），
            # 花括号只出现在后面的失败消息里。
            pattern = (
                r'\[ "\$' + var + r'" = "尺子自检 通过" \]'
                r"[^\n]*\|\|[^\n]*FAILED\+="
            )
            assert re.search(pattern, text), (
                f"横向脚本对 {var} 没判「必须等于『尺子自检 通过』」—— "
                "自检未打印时会被显示成通过"
            )


# --------------------------------------------------------------------------
# verify_db_sources.py（第 41 轮接入共享尺子）
# --------------------------------------------------------------------------


class TestDbSourcesUsesTheSharedRuler:
    """`scripts/verify_db_sources.py` 第 41 轮前是**横向验收里最后一把自造判定的尺子**。

    它的收尾原先是 ``return 0 if sum(RESULTS) == len(RESULTS) else 1`` ——
    ``RESULTS`` 为空时 ``0 == 0`` 为真，**一条断言都没跑也报「全绿」**。
    这与第 34 轮那 18 把尺子、第 38 轮列表契约、第 40 轮字段契约是同一族缺陷。

    本脚本的 `main()` 会起真服务，不能在单测里跑；因此这里用 **AST / 源码检查**
    （判据是「判定出口是谁」，不是「跑起来的数字是多少」），
    并额外真跑一次 `--` 无（该脚本无 `--self-check` 模式，故只做静态约束）。
    """

    SRC = ROOT / "scripts" / "verify_db_sources.py"

    def test_it_imports_the_shared_ruler(self):
        src = self.SRC.read_text(encoding="utf-8")
        assert "from scripts._ui_ruler import Ruler" in src, (
            "verify_db_sources 没有接入共享尺子 —— 它会重新长出一套自造判定"
        )

    def test_its_verdict_goes_through_ruler_finish(self):
        src = self.SRC.read_text(encoding="utf-8")
        assert "ruler.finish()" in src, "判定出口不是 ruler.finish()"
        assert "return 0 if sum(RESULTS) == len(RESULTS) else 1" not in src, (
            "自造判定又回来了：RESULTS 为空时报绿（0 == 0），正是本轮修的缺陷"
        )

    def test_it_has_a_measured_floor(self):
        """下限必须是实测回填的正整数，且 `Ruler` 收到它（+1 给那条下限记录）。"""
        tree = ast.parse(self.SRC.read_text(encoding="utf-8"))
        floor = None
        for node in tree.body:
            if isinstance(node, ast.Assign):
                for t in node.targets:
                    if isinstance(t, ast.Name) and t.id == "MIN_CHECKS":
                        floor = ast.literal_eval(node.value)
        assert floor is not None, "没有 MIN_CHECKS 下限"
        assert floor > 0, (
            f"MIN_CHECKS = {floor} —— 下限归零后「一条都没量到」也会判通过"
        )
        src = self.SRC.read_text(encoding="utf-8")
        assert "Ruler(\"db_sources\", MIN_CHECKS + 1)" in src, (
            "Ruler 没有拿到下限（或没算上那条「断言数达到下限」的记录）"
        )


class TestTheHorizontalRunnerSurfacesDbSources:
    """第 41 轮：`verify_ui_all.sh` 对 `db_sources` 要单判「退出码 + 量了多少条」。

    原先它走通用 `run_one`，只看退出码；而退出码 3（尺子没量）与 2（自检失败）
    在不接共享尺子时根本不会出现。接入后，runner 必须把非 0 一律当失败，
    并把「量了 N 条断言」打进汇总行（否则「23/23」与「0/0」同形）。
    """

    def test_the_runner_judges_db_sources_exit_code(self):
        text = (ROOT / "scripts" / "verify_ui_all.sh").read_text(encoding="utf-8")
        assert '[ "$DB_RC" -eq 0 ] || FAILED+=("db_sources(exit=$DB_RC)")' in text, (
            "横向脚本不再判 db_sources 的退出码 —— 它退 3（没量）时会被放过"
        )

    def test_the_runner_reports_the_assertion_count(self):
        text = (ROOT / "scripts" / "verify_ui_all.sh").read_text(encoding="utf-8")
        assert "量了 [0-9]+ 条断言" in text, (
            "横向脚本没有从 db_sources 的日志里抓「量了 N 条断言」——"
            "「23/23 通过」与「0/0 通过」在汇总行里会长得一样"
        )


class TestTheChildPythonpathHasOneSource:
    """第 81 轮：子进程的**依赖口径**不许每处自己拼。

    `.pylibs` 里是 cp313 二进制，只配套托管解释器 —— 第 77 轮已经把这条写在
    `check_guards_mutation.py` 的注释里，**但只有那一家照做**：另外 4 处（
    `verify_db_sources.py` 的探针环境、`final_sweep.py` 的每个阶段子进程、
    以及两处测试的子进程环境）无条件把它掺进 `PYTHONPATH`。

    换了解释器（本机替代口径的 conda 3.12、CI 的 `python`）以后，子进程在
    **导入期**就崩（`pydantic_core._pydantic_core`），而**这次崩溃被记成
    rc=1「真有毛病」**。实测：`verify_db_sources.py` 的探针就这么崩，
    `final_sweep` 于是判 1 而不是 4 —— **门 A 的最后一个红点，长在尺子自己的
    口径里**（与 R78/R79/R80 那三处「没量成被报成有毛病」是同一族）。

    判据两层：**行为**（拼出来的是「仓库根 + 调用方那一份」）与
    **静态**（`scripts/*.py` 里只有共享模块准提这个字面量）。
    """

    def test_it_carries_the_repo_root(self):
        """子进程至少要能 `import scripts.*`（否则尺子连被测对象都找不到）。"""
        assert str(ROOT) in child_pythonpath().split(os.pathsep)

    def test_it_does_not_invent_pylibs(self, monkeypatch):
        """调用方没给 `.pylibs`，它**不许自己补** —— 补上就是在猜口径。"""
        monkeypatch.delenv("PYTHONPATH", raising=False)
        assert ".pylibs" not in child_pythonpath()

    def test_it_inherits_whatever_the_caller_gave(self, monkeypatch):
        user, site = "/tmp/caller-lib", "/tmp/caller-site"
        monkeypatch.setenv("PYTHONPATH", os.pathsep.join([user, site]))
        parts = child_pythonpath().split(os.pathsep)
        assert user in parts and site in parts, "没有把调用方的 PYTHONPATH 带过去"

    def test_duplicate_parts_are_not_piled_up(self, monkeypatch):
        """父进程已经把仓库根给过了（final_sweep → 尺子 → 探针 三层）时不许堆叠。"""
        monkeypatch.setenv("PYTHONPATH", str(ROOT))
        assert child_pythonpath().count(str(ROOT)) == 1

    @staticmethod
    def _code_literals(src: str) -> list[str]:
        """源码里出现在**代码**中的字符串常量（**不含文档串**）。

        收的是**源码文本**而不是路径：这样读文件的动作只留在测试方法里，
        `check_guard_targets_exist.py` 认得出来（它跟着 `for p in
        SCRIPTS.glob("*.py")` 走），不会多出一处「判不了」。

        判据必须只看代码：十几把尺子的 docstring 里写着
        `PYTHONPATH="<仓库根>/.pylibs" python scripts/...` 这种**用法示例** ——
        那是在告诉用户「托管解释器该怎么跑」，**不是自己在拼路径**。
        按整篇文本搜会把它们全部判成缺陷（第 78 轮踩过同一个坑：
        字符串判据被别处的原文引用误伤）。
        """
        tree = ast.parse(src)
        docstrings = {
            id(node.body[0].value)
            for node in ast.walk(tree)
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef,
                                 ast.AsyncFunctionDef))
            and node.body
            and isinstance(node.body[0], ast.Expr)
            and isinstance(node.body[0].value, ast.Constant)
            and isinstance(node.body[0].value.value, str)
        }
        return [
            n.value
            for n in ast.walk(tree)
            if isinstance(n, ast.Constant)
            and isinstance(n.value, str)
            and id(n) not in docstrings
        ]

    @staticmethod
    def _is_the_local_libs_path(literal: str) -> bool:
        """这个字符串常量是不是**本地依赖目录本身**（`.pylibs` 作为一整段路径）。

        只看「整段相等」而不是「包含」：变异目录 `check_guards_mutation.py` 的
        `new` 字符串里会**引用**这段路径（`str(ROOT / ".pylibs")`），
        按包含判会把变异目录自己误判成凶手（第 79 轮踩过这个坑）。
        整段判也能挡住 `".../.pylibs"` 这种，且放过 `x = ".pylibs.bak"`。
        """
        return ".pylibs" in literal.replace("\\", "/").split("/")

    def test_only_the_shared_module_owns_the_path(self):
        """`scripts/*.py` 的**代码**里只有 `_ui_ruler.py` 准拼这条路径。"""
        guilty = []
        for p in sorted(SCRIPTS.glob("*.py")):
            if p.name == "_ui_ruler.py":
                continue
            lits = self._code_literals(p.read_text(encoding="utf-8"))
            if any(self._is_the_local_libs_path(lit) for lit in lits):
                guilty.append(p.name)
        assert guilty == [], (
            f"这些脚本自己在代码里拼依赖路径（应改走 child_pythonpath()）：{guilty}"
        )

    def test_the_callers_actually_go_through_it(self):
        """点名那几处：光把字面量删掉不算修 —— 还得真的接上共享入口。"""
        for path in (DB_SOURCES_RULER, FINAL_SWEEP_RULER, MUTATION_RULER):
            assert "child_pythonpath()" in path.read_text(encoding="utf-8"), (
                f"{path.name} 没接共享入口（字面量删了也没用）"
            )

    def test_the_shell_entries_pair_it_with_the_managed_interpreter(self):
        """两个 shell 入口：`AF_PY` 覆盖了解释器时**不许**再 export 这份依赖目录。

        第 77 轮给 `verify_ui_all.sh` 加了 `AF_PY` 逃生口（CI 就是
        `AF_PY=python` + 已装的 site-packages）。可它下面还无条件
        `export PYTHONPATH=.../.pylibs` —— 实测：非托管解释器带着这份路径跑
        `verify_db_sources.py`，探针在**导入期**崩（`pydantic_core._pydantic_core`）
        → rc=1 → 在横向汇总里长成 `db_sources(exit=1)` 的**假失败**。
        「cp313 二进制」与「别的解释器」这两句话不能同时成立。
        """
        rule = '[ -n "${AF_PY:-}" ] || export PYTHONPATH="$AF_ROOT/.pylibs"'
        assert rule in UI_ALL_ENTRY.read_text(encoding="utf-8"), (
            "verify_ui_all.sh 又无条件 export 了本地依赖目录（cp313）—— 用 AF_PY "
            "换解释器时，脚本的子进程会在导入期崩，而崩掉会被记成「真的有毛病」"
        )
        assert rule in PERM_E2E_ENTRY.read_text(encoding="utf-8"), (
            "verify_permissions_e2e.sh 同上（理由见 verify_ui_all.sh 里那段注释）"
        )


class TestTheHorizontalRunnerNeverEnumeratesExitCodeTiers:
    """第 43 轮：把「判成功要写 `== 0`」升级成**不变式**，不再逐个 block 盯。

    共享 `Ruler` 的契约只有一条：**成功 = 0**，其余 `1/2/3/4/5` 一律不许放过
    （见 `scripts/_ui_ruler.py` 的 `EXIT_*`）。而「不是某几个失败值」这种写法
    （`-ge 2` / `-le 1` / `-gt 1` / `-lt 0`）**在任何一个方向上都会判错**：
      - `-ge 2` 把真失败 1 当合格（第 42 轮的 static_guard_teeth）；
      - `-le 1` 把真失败 1 当合格（第 42 轮的 ui_ruler_contract）；
      - `-gt 1` 同上；`-lt 0` 永远为假（等于完全不判）。
    所以横向验收里**不允许出现任何 `$X_RC` 的 `-ge/-le/-gt/-lt` 比较**，
    只允许 `-eq 0`（成功）或 `-ne 0`（失败）。
    """

    # 判据本身要能报警：下面这几行必须被判负才算「有牙」。
    BAD = [
        '[ "$FOO_RC" -ge 2 ] || FAILED+=("x")',
        '[ "$FOO_RC" -le 1 ] || FAILED+=("x")',
        'if [ "$FOO_RC" -gt 1 ]; then',
        '[ "$FOO_RC" -lt 0 ] || FAILED+=("x")',
    ]
    GOOD = [
        '[ "$FOO_RC" -eq 0 ] || FAILED+=("x")',
        'if [ "$FOO_RC" -ne 0 ]; then',
    ]

    @staticmethod
    def _bad_comparisons(text: str):
        """返回所有「用区间比较判退出码」的行（`-eq` / `-ne` 不算）。"""
        hits = []
        for line in text.splitlines():
            if line.lstrip().startswith("#"):
                continue
            if re.search(r'\$[A-Za-z_][A-Za-z0-9_]*_?RC[A-Za-z0-9_]*"?\s+-(ge|le|gt|lt)\b', line):
                hits.append(line.strip())
        return hits

    def test_the_rule_itself_has_teeth(self):
        """非空性 + 敏感性：坏写法必须被抓、好写法必须不被抓。"""
        for bad in self.BAD:
            assert self._bad_comparisons(bad), f"判据对这个坏写法瞎了：{bad}"
        for good in self.GOOD:
            assert not self._bad_comparisons(good), f"判据把好写法误报成坏写法：{good}"

    def test_it_actually_scans_something(self):
        """非空性：一个退出码判据都没扫到，说明正则已经烂了（「尺子瞎了」）。"""
        text = (ROOT / "scripts" / "verify_ui_all.sh").read_text(encoding="utf-8")
        all_rc = re.findall(r'\$[A-Za-z_][A-Za-z0-9_]*RC[A-Za-z0-9_]*', text)
        assert len(all_rc) >= 5, (
            f"只扫到 {len(all_rc)} 处退出码引用（应 ≥5）——正则或变量名约定变了，"
            "这条守卫已经量不到东西了"
        )

    def test_the_horizontal_runner_never_enumerates_exit_code_tiers(self):
        text = (ROOT / "scripts" / "verify_ui_all.sh").read_text(encoding="utf-8")
        hits = self._bad_comparisons(text)
        assert not hits, (
            "横向验收里又出现了「用区间比较判退出码」的写法——"
            "成功只有 0 一种，应写 `-eq 0` 或 `-ne 0`：\n  " + "\n  ".join(hits)
        )


class TestTheMutationHarnessCanRunASubset:
    """第 94 轮：让「只跑本轮新增锚点」成为**一等入口**（全量 561 条约 40 分钟）。

    纯增量轮次（只新增尺子/测试/锚点，没动现有锚点的目标文件）没必要每回等全量。
    新入口是 `--only M554,M555`（多前缀）+ `final_sweep --mutations …` 透传。

    为什么要有本条守卫：把 `select_mutations` 掏成「恒返回全量」时，
    `--only` 会**静默失效**——依旧跑全量、依旧全绿，没有任何东西会说话
    （「汇总漂亮 ≠ 每一类都被量到」的老账）。
    """

    def test_only_prefix_selects_exactly_those_mutations(self):
        mod = _load("check_guards_mutation.py")
        all_names = [m[0] for m in mod.active_mutations()]
        picked = [m[0] for m in mod.select_mutations(mod.active_mutations(), ["M554"])]
        assert picked, "`select_mutations` 一条都没选中 —— 过滤把清单整个吞掉了"
        assert all(n.startswith("M554") for n in picked), (
            f"`--only M554` 选到了别的东西：{picked}"
        )
        assert len(picked) < len(all_names), (
            "`--only M554` 选中的条数与全量相同 —— 过滤没有生效（跑的还是全量）"
        )

    def test_an_empty_filter_means_the_full_set(self):
        mod = _load("check_guards_mutation.py")
        all_names = [m[0] for m in mod.active_mutations()]
        assert [m[0] for m in mod.select_mutations(mod.active_mutations(), [])] == all_names, (
            "空过滤没有回落成全量 —— 默认行为被改了"
        )

    def test_bare_prefix_stays_compatible(self):
        """旧的裸前缀写法（`M55`）必须仍然只跑 M55x，且不被 pytest 参数带偏。"""
        mod = _load("check_guards_mutation.py")
        assert mod.parse_only(["check_guards_mutation.py", "M55"]) == ["M55"], (
            "裸位置参数 `M55` 不再被识别"
        )
        assert mod.parse_only(["pytest", "tests/foo", "-q"]) == [], (
            "把 pytest 自己的参数（tests/…）当成了变异前缀 —— 会悄悄改变选中的集合"
        )
        assert mod.parse_only(["x.py", "--only", "M554, M555"]) == ["M554", "M555"], (
            "`--only` 的多前缀解析失败"
        )
