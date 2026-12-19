"""共享尺子（`scripts/_ui_ruler.py`）与它的契约守卫（`scripts/check_ui_ruler_contract.py`）。

第 34 轮。起因是一次全量取证：

    18 个 verify_ui_*.py，收尾判定是三种之一——
        sys.exit(0 if passed == len(RESULTS) else 1)
        sys.exit(0 if all(RESULTS) else 1)
        return 1 if failed else 0
    三种写法共同点是：**断言数为 0 时报绿**。
    0 == 0 为真、all([]) 为真、空列表 falsy。

也就是说，一把**一次都没量**的尺子，与一把量了 86 条全过的尺子输出完全相同。
这是第 32 轮那条教训（「尺子瞎了」与「页面干净」同形）的第三种形态：
前两种是「只量了一个方向」和「自己不会自检」，这一种是**可以什么都不量**。

本文件守八件事：

1. **共享尺子会验自己**，且三侧都成立：敏感性 / 特异性 / **非空性**；
   并覆盖它自己能吐出的**每一档**判定（通过 / 失败 / 没量）。
2. **非空性门真的有牙** —— 一条断言都不量时，`finish()` 必须给非零，
   且是**独立的一档**（3，不是 1）：「尺子没量」与「量了但有失败」必须分得开。
3. **契约尺子会验自己**，同样三侧；且它对合规样例**零误伤**。
4. **18 个 verify_ui_*.py 全都接了共享尺子** —— 静态扫描，逐条钉住
   「已接入 / 声明下限 / 有判定出口 / 无空即绿残留 / 至少一处断言」。
5. **契约尺子被横向验收真的调用了** —— 否则它只是仓库里的一个摆设。
6. **调用点的参数顺序**（第 36 轮）—— `check()` 的第一个实参不得是字符串字面量。
   这条把「两套签名」从**约定**升级成**被检查的不变式**：
   第 34 轮给三个互换签名的脚本套了带 `isinstance` 的适配器，
   但适配器挡不住 `check("名字", "另一个字符串")`（两个都是字符串）；
   第 36 轮把 54 处调用点逐个对调、删掉适配器，并加了这条静态判据。
7. **下限是「记录下来的实测值」**（第 37 轮）—— 非空性门只挡住了
   `实测 < 下限` 这一个方向；`实测 > 下限` 当时什么都不发生，含义是
   **闸门比记录时松了**。第 37 轮把它拆成两半：尺子**永远**打印
   `与下限相差 {+d}`（事实），严格档（`AF_UI_STRICT_FLOOR=1`）下
   正漂移判失败（退出码 5）。本文件守住这条判据的四个边界：
   恰等不误报 / 高一条报陈旧 / 低一条仍报没量 / 陈旧且带失败时陈旧优先。
"""

from __future__ import annotations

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


def _load(filename: str):
    """按文件路径加载 scripts/ 下的脚本，不污染 sys.path。"""
    path = SCRIPTS / filename
    assert path.exists(), f"找不到脚本：{path}"
    spec = importlib.util.spec_from_file_location("_af_guard_" + path.stem, path)
    assert spec and spec.loader, f"无法加载：{path}"
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def ruler():
    return _load("_ui_ruler.py")


@pytest.fixture(scope="module")
def contract():
    return _load("check_ui_ruler_contract.py")


def _verify_scripts() -> list[Path]:
    return sorted(SCRIPTS.glob("verify_ui_*.py"))


# --------------------------------------------------------------------------
# 一、共享尺子自己
# --------------------------------------------------------------------------


class TestTheSharedRulerProvesItself:
    def test_the_self_check_passes(self, ruler):
        ok, problems = ruler.self_check()
        assert ok, problems

    def test_the_self_check_covers_every_verdict(self, ruler):
        covered = {expected for _l, _r, _f, expected, _s in ruler.SELF_CHECK_CASES}
        for level in (
            ruler.VERDICT_PASS,
            ruler.VERDICT_FAIL,
            ruler.VERDICT_NOT_MEASURED,
            ruler.VERDICT_FLOOR_STALE,
        ):
            assert level in covered, f"自检没有覆盖判定档「{level}」"

    def test_the_self_check_covers_both_strict_values(self, ruler):
        """严格档的两个取值都要有场景 —— 只覆盖一边，另一边写错了也看不出来。"""
        flags = {s for _l, _r, _f, _e, s in ruler.SELF_CHECK_CASES}
        assert flags == {True, False}, f"自检只覆盖了 strict ∈ {flags}"

    def test_the_self_check_has_a_specificity_control(self, ruler):
        """有「够数且全过」的场景，才说明尺子不是一律报错。"""
        assert any(
            results and all(results) and floor <= len(results)
            for _l, results, floor, expected, _s in ruler.SELF_CHECK_CASES
            if expected == ruler.VERDICT_PASS
        )

    def test_the_self_check_has_a_boundary_case(self, ruler):
        """下限恰等于实测量：既不能误判成没量，也不能误判成通过。"""
        boundary = [
            (results, floor, expected)
            for _l, results, floor, expected, _s in ruler.SELF_CHECK_CASES
            if results and floor == len(results)
        ]
        assert boundary, "自检缺少「下限恰等于实测量」的边界场景"

    def test_a_blind_ruler_fails_its_own_self_check(self, ruler, monkeypatch):
        """把非空性门拆掉（一条都没量也判通过），自检必须报失败。"""
        monkeypatch.setattr(
            ruler, "SELF_CHECK_CASES", [("盲", [], 1, ruler.VERDICT_PASS, False)]
        )
        ok, problems = ruler.self_check()
        assert not ok, "自检对「一条都没量却判通过」的盲尺子视而不见"
        assert problems

    def test_an_uncovered_verdict_fails_the_self_check(self, ruler, monkeypatch):
        monkeypatch.setattr(
            ruler,
            "SELF_CHECK_CASES",
            [("只有通过", [True], 1, ruler.VERDICT_PASS, False)],
        )
        ok, problems = ruler.self_check()
        assert not ok
        assert any("覆盖" in p for p in problems)

    def test_self_check_failure_makes_main_return_2(self, ruler, monkeypatch):
        monkeypatch.setattr(ruler, "self_check", lambda: (False, ["坏的"]))
        assert ruler.main(["--self-check"]) == 2

    def test_the_self_check_notices_a_broken_non_emptiness_gate(self, ruler, monkeypatch):
        """把 finish() 改成永远返回 0（非空性门整个失效），自检必须报失败。

        这条与 `test_a_blind_ruler_fails_its_own_self_check` 不同：那条改的是
        **场景表**，这条改的是**被验的对象本身**。少了它，自检就可能变成
        「用一把坏尺子去量另一把坏尺子」。
        """
        monkeypatch.setattr(ruler.Ruler, "finish", lambda self: ruler.EXIT_OK)
        ok, problems = ruler.self_check()
        assert not ok, "自检没发现非空性门已经失效"
        # 第 87 轮修：光断言 `not ok` 不够 —— 把 finish() 打桩成恒返回 0 后，
        # SELF_CHECK_CASES 那一圈**本来就会**因退出码对不上而报一堆问题，
        # 于是「专门验非空性门的那一段被删掉」也能满足 `not ok`（M294 正是
        # 这样一直「未被抓住」）。必须断言问题里**确实有**那条非空性门的判定。
        assert any("非空性门失效" in p for p in problems), (
            f"自检问题里没有「非空性门失效」那一条 —— 非空性那一侧没被真验：{problems}"
        )

    def test_the_self_check_entry_point_runs_standalone(self):
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "_ui_ruler.py"), "--self-check"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=str(ROOT),
            timeout=60,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert "尺子自检 通过" in proc.stdout


class TestTheNonEmptinessGateHasTeeth:
    """「尺子没量」必须与「量了但有失败」分得开，且都非零。"""

    def _run(self, ruler, results, floor):
        sink = io.StringIO()
        r = ruler.Ruler("单测", min_checks=floor, stream=sink)
        for i, ok in enumerate(results):
            r.check(ok, f"断言 {i}")
        return r.finish(), sink.getvalue()

    def test_nothing_measured_is_not_green(self, ruler):
        rc, out = self._run(ruler, [], 3)
        assert rc != 0, "一条断言都没量却报绿"
        assert rc == ruler.EXIT_NOT_MEASURED
        assert "尺子没量" in out
        assert f"尺子判定：{ruler.VERDICT_NOT_MEASURED}" in out

    def test_not_measured_is_distinct_from_failed(self, ruler):
        rc_empty, _ = self._run(ruler, [], 3)
        rc_failed, _ = self._run(ruler, [True, False, True], 3)
        assert rc_empty != rc_failed, "「尺子没量」与「有失败」必须给不同的退出码"

    def test_measured_and_green_is_green(self, ruler):
        rc, out = self._run(ruler, [True, True, True], 3)
        assert rc == 0
        assert f"尺子判定：{ruler.VERDICT_PASS}" in out

    def test_below_floor_is_not_green(self, ruler):
        rc, out = self._run(ruler, [True, True], 5)
        assert rc == ruler.EXIT_NOT_MEASURED
        assert "尺子没量" in out

    def test_the_summary_line_is_greppable(self, ruler):
        _rc, out = self._run(ruler, [True, False], 2)
        assert re.search(r"量了 2 条断言", out), out
        assert "尺子判定：" in out


class TestTheRecordEntryPointDoesNotEcho:
    """第 38 轮：``record()`` 只记录不打印，``check()`` = ``record()`` + 回显。

    为什么需要它：``check_list_contract.py`` **自带报告格式**
    （按 ok / WARN / SKIP / FAIL 分组对齐着打），逐条回显就重了；
    但它照样要拿非空性门、下限判据与统一退出码。
    与其让它自己再写一遍计数与判定（那正是第 37 轮刚收敛掉的东西），
    不如给尺子开一个「只记录」的入口。
    """

    def test_record_does_not_print(self, ruler):
        sink = io.StringIO()
        r = ruler.Ruler("单测", min_checks=1, stream=sink)
        r.record(True, "a", "d")
        assert sink.getvalue() == "", f"record() 打印了：{sink.getvalue()!r}"
        assert r.total == 1, "record() 没有记进断言"

    def test_check_echoes_and_records(self, ruler):
        sink = io.StringIO()
        r = ruler.Ruler("单测", min_checks=1, stream=sink)
        r.check(True, "a", "d")
        out = sink.getvalue()
        assert "[PASS] a" in out and "d" in out, out
        assert r.total == 1

    def test_the_two_entry_points_share_one_record(self, ruler):
        """两条路径必须记进**同一份**记录 —— 否则「记录了多少条」会有两个答案。"""
        s1, s2 = io.StringIO(), io.StringIO()
        a = ruler.Ruler("甲", min_checks=1, stream=s1)
        a.record(True, "n", "d")
        b = ruler.Ruler("乙", min_checks=1, stream=s2)
        b.check(True, "n", "d")
        assert a.records == b.records

    def test_both_entry_points_return_the_boolean(self, ruler):
        r = ruler.Ruler("单测", min_checks=1, stream=io.StringIO())
        assert r.record(1, "真值非 bool") is True
        assert r.record(0, "假值非 bool") is False

    def test_a_record_only_ruler_still_gets_the_full_verdict(self, ruler):
        """只记录不打印，**判定档一点不少** —— 非空性 / 陈旧 / 失败都要有。"""
        sink = io.StringIO()
        r = ruler.Ruler("单测", min_checks=3, stream=sink, strict=True)
        r.record(True, "a")
        assert r.finish() == ruler.EXIT_NOT_MEASURED, "只记录的尺子丢了非空性门"
        assert "量了 1 条断言" in sink.getvalue(), sink.getvalue()


class TestTheFloorIsGuardedInStrictMode:
    """第 37 轮：下限是「记录下来的实测值」，所以**正漂移**也要报出来。

    第 34 轮只挡住了 `实测 < 下限`（判「尺子没量」）。`实测 > 下限` 当时
    什么都不发生 —— 含义是**闸门比记录时松了**（有人把 `min_checks` 改小，
    或者加了断言却没重新记录）。这一档就是补上它。
    """

    def _run(self, ruler, results, floor, strict):
        sink = io.StringIO()
        r = ruler.Ruler("单测", min_checks=floor, stream=sink, strict=strict)
        for i, ok in enumerate(results):
            r.check(ok, f"断言 {i}")
        return r.finish(), sink.getvalue()

    # ---- 非严格档：行为必须**不变** ----

    def test_positive_drift_is_still_green_by_default(self, ruler):
        rc, out = self._run(ruler, [True, True, True], 2, strict=False)
        assert rc == ruler.EXIT_OK, "非严格档下正漂移不该判失败（旧行为不能变）"
        assert f"尺子判定：{ruler.VERDICT_PASS}" in out

    def test_the_delta_is_printed_even_when_green(self, ruler):
        """差值是**事实**：非严格档下它是唯一的提示，不能被吞掉。"""
        _rc, out = self._run(ruler, [True, True, True], 2, strict=False)
        assert "与下限相差 +1" in out, out

    def test_a_negative_delta_is_printed_too(self, ruler):
        _rc, out = self._run(ruler, [True, True], 5, strict=False)
        assert "与下限相差 -3" in out, out

    # ---- 严格档：正漂移判失败 ----

    def test_positive_drift_fails_in_strict_mode(self, ruler):
        rc, out = self._run(ruler, [True, True, True], 2, strict=True)
        assert rc == ruler.EXIT_FLOOR_STALE, f"严格档没有把正漂移判失败：exit={rc}"
        assert f"尺子判定：{ruler.VERDICT_FLOOR_STALE}" in out
        assert "下限陈旧" in out, "没有说明为什么判失败"

    def test_the_stale_message_agrees_with_the_summary(self, ruler):
        """提示语里的数字必须与汇总行的差值**同号且同值**。

        第一版写成 `多 {-delta} 条`：delta 在这里恒为正，
        于是提示语变成「比记录的下限 2 **多 -1** 条」—— 一个词与一个数自相矛盾。
        静态断言与「有没有报陈旧」都看不出这种毛病，只能靠把数字钉住。
        """
        _rc, out = self._run(ruler, [True, True, True], 2, strict=True)
        assert "与下限相差 +1" in out, out
        assert "比记录的下限 2 多 1 条" in out, f"提示语的数字与汇总行不一致：{out}"
        assert "多 -" not in out, f"提示语里出现了负数与「多」并存：{out}"

    def test_the_stale_verdict_is_not_the_failure_verdict(self, ruler):
        """「下限陈旧」必须与「有失败」分得开 —— 退出码 5 ≠ 1。"""
        rc_stale, _ = self._run(ruler, [True, True, True], 2, strict=True)
        rc_fail, _ = self._run(ruler, [True, False], 2, strict=False)
        assert rc_stale != rc_fail
        assert (rc_stale, rc_fail) == (ruler.EXIT_FLOOR_STALE, ruler.EXIT_FAIL)

    def test_exactly_equal_is_not_stale(self, ruler):
        """判据是**严格大于**。写成 `>=` 时「恰等」会误报，所以单独钉住。"""
        rc, out = self._run(ruler, [True, True], 2, strict=True)
        assert rc == ruler.EXIT_OK, out
        assert "与下限相差 +0" in out, out
        assert "下限陈旧" not in out, "把「实测恰等于下限」误判成了下限陈旧"

    def test_below_floor_still_reports_not_measured(self, ruler):
        """低一条仍报「没量」（3），不能因为开了严格档就改报「陈旧」（5）。"""
        rc, out = self._run(ruler, [True], 2, strict=True)
        assert rc == ruler.EXIT_NOT_MEASURED, out
        assert "尺子没量" in out

    def test_failures_are_still_printed_when_the_floor_is_stale(self, ruler):
        """判定档换了，失败条目也不能被吞 —— 那是两条独立的事实。"""
        rc, out = self._run(ruler, [True, False, True], 2, strict=True)
        assert rc == ruler.EXIT_FLOOR_STALE
        assert "!! 失败：断言 1" in out, "下限陈旧把失败清单吞掉了"

    def test_the_exit_code_table_is_the_single_source(self, ruler):
        """判定档 → 退出码只应有一张表，否则「判定说通过、退出码 1」迟早出现。"""
        table = ruler.EXIT_FOR_VERDICT
        assert table[ruler.VERDICT_PASS] == ruler.EXIT_OK
        assert table[ruler.VERDICT_FAIL] == ruler.EXIT_FAIL
        assert table[ruler.VERDICT_NOT_MEASURED] == ruler.EXIT_NOT_MEASURED
        assert table[ruler.VERDICT_FLOOR_STALE] == ruler.EXIT_FLOOR_STALE
        assert len(set(table.values())) == len(table), "两档判定共用了同一个退出码"
        # 自检里也必须读这张表，不能自己再拼一遍
        src = (SCRIPTS / "_ui_ruler.py").read_text(encoding="utf-8")
        assert "_EXPECTED_EXIT" not in src, "还留着一份与 EXIT_FOR_VERDICT 重复的映射"

    # ---- 环境变量 ----

    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("1", True),
            ("true", True),
            ("TRUE", True),
            ("yes", True),
            ("on", True),
            ("", False),
            ("0", False),
            ("false", False),
            ("no", False),
            ("  ", False),
        ],
    )
    def test_the_env_var_decides_strict_mode(self, ruler, monkeypatch, raw, expected):
        monkeypatch.setenv(ruler.STRICT_FLOOR_ENV, raw)
        assert ruler.strict_floor_from_env() is expected, raw

    def test_the_env_var_is_off_when_unset(self, ruler, monkeypatch):
        monkeypatch.delenv(ruler.STRICT_FLOOR_ENV, raising=False)
        assert ruler.strict_floor_from_env() is False

    def test_the_env_var_reaches_the_ruler_by_default(self, ruler, monkeypatch):
        monkeypatch.setenv(ruler.STRICT_FLOOR_ENV, "1")
        sink = io.StringIO()
        r = ruler.Ruler("单测", min_checks=1, stream=sink)
        r.check(True, "a")
        r.check(True, "b")
        assert r.finish() == ruler.EXIT_FLOOR_STALE, "环境变量没有把严格档传进尺子"

    def test_an_explicit_flag_wins_over_the_env_var(self, ruler, monkeypatch):
        """自检必须能**不受环境干扰**地验两种档 —— 所以显式实参优先。"""
        monkeypatch.setenv(ruler.STRICT_FLOOR_ENV, "1")
        sink = io.StringIO()
        r = ruler.Ruler("单测", min_checks=1, stream=sink, strict=False)
        r.check(True, "a")
        r.check(True, "b")
        assert r.finish() == ruler.EXIT_OK

    # ---- 自检必须能发现「这一档被拆掉」 ----

    def test_a_ruler_that_never_reports_stale_fails_its_self_check(self, ruler, monkeypatch):
        """把「正漂移判陈旧」拆掉，自检必须报失败 —— 否则这一档没人守。"""
        real = ruler.Ruler.verdict

        def no_stale(self):
            got = real(self)
            return ruler.VERDICT_PASS if got == ruler.VERDICT_FLOOR_STALE else got

        monkeypatch.setattr(ruler.Ruler, "verdict", no_stale)
        ok, problems = ruler.self_check()
        assert not ok, "自检对「永远不报下限陈旧」的尺子视而不见"
        assert problems

    def test_a_ruler_that_always_reports_stale_fails_its_self_check(self, ruler, monkeypatch):
        """反向：一律报陈旧也必须被自检抓到（否则特异性没了）。"""
        monkeypatch.setattr(ruler.Ruler, "verdict", lambda self: ruler.VERDICT_FLOOR_STALE)
        ok, problems = ruler.self_check()
        assert not ok, "自检对「一律报下限陈旧」的尺子视而不见"
        assert problems

    def test_the_self_check_notices_a_missing_delta(self, ruler, monkeypatch):
        """差值行被吞掉时自检必须报出来 —— 否则「永远打印」只是一句口号。"""
        real_emit = ruler.Ruler._emit

        def swallow_delta(self, line: str) -> None:
            # 把差值行换成空行：等价于「这一行没打出来」。
            # 写成条件表达式而不是 `if ...: return` —— 守卫
            # `test_no_test_returns_early_to_skip_assertions` 会把
            # 测试函数里任何「嵌在 if 中的裸 return」判成「自己把自己跳过」。
            real_emit(self, "" if "与下限相差" in line else line)

        monkeypatch.setattr(ruler.Ruler, "_emit", swallow_delta)
        ok, problems = ruler.self_check()
        assert not ok, "自检没发现汇总行里的差值被吞了"
        assert any("与下限相差" in p for p in problems), problems

    def test_the_self_check_requires_both_strict_values(self, ruler, monkeypatch):
        """只覆盖严格档（或只覆盖非严格档）都必须报出来。"""
        only_strict = [c for c in ruler.SELF_CHECK_CASES if c[4]]
        assert only_strict, "场景表里一个严格档场景都没有"
        monkeypatch.setattr(ruler, "SELF_CHECK_CASES", only_strict)
        ok, problems = ruler.self_check()
        assert not ok
        assert any("非严格档" in p for p in problems), problems


class TestTheHorizontalRunnerTurnsOnStrictMode:
    """严格档只有在**验收环境**里打开才有意义 —— 否则没人会去打开它。"""

    def test_the_runner_exports_the_flag(self):
        src = (SCRIPTS / "verify_ui_all.sh").read_text(encoding="utf-8")
        assert re.search(r"export\s+AF_UI_STRICT_FLOOR=1", src), (
            "横向验收没有打开严格档 —— 那么「实测 > 下限」永远没人管"
        )

    def test_the_flag_is_exported_not_merely_set(self):
        """必须 `export`：各脚本是子进程，只设 shell 变量传不过去。"""
        src = (SCRIPTS / "verify_ui_all.sh").read_text(encoding="utf-8")
        line = next(
            (ln for ln in src.splitlines() if "AF_UI_STRICT_FLOOR" in ln), ""
        )
        assert line.strip().startswith("export "), f"没有 export：{line!r}"

    def test_the_runner_fails_on_the_stale_exit_code(self):
        """退出码 5（下限陈旧）必须被 run_one 当成失败。

        **第 80 轮改**：run_one 的判定从内联的 `[ "$rc" -eq 0 ] || FAILED+=`
        收进 `record_rc()` —— 因为**退出码 4（没量成）必须与 1（有失败）分开记**。
        判据随之**重新指向新代码**：认「退出码接进了统一判定」这件事，
        不再认那个旧字面量（锚点失效要改指新代码，不是删条目）。
        """
        src = (SCRIPTS / "verify_ui_all.sh").read_text(encoding="utf-8")
        assert re.search(r'record_rc\s+"\$name"\s+"\$rc"', src), (
            "run_one 没有把退出码接进统一判定 —— 非零退出码（含下限陈旧的 5）会被漏判"
        )


# --------------------------------------------------------------------------
# 二、契约尺子
# --------------------------------------------------------------------------


class TestTheContractRulerProvesItself:
    def test_the_self_check_passes(self, contract):
        ok, problems = contract.self_check()
        assert ok, problems

    def test_it_does_not_flag_a_compliant_script(self, contract):
        assert contract.classify(contract._GOOD) == []

    def test_it_does_not_flag_the_flipped_call_order(self, contract):
        """第 36 轮翻正后的写法（真假在前、名字在后）必须零误报。"""
        assert contract.classify(contract._GOOD_AFTER_FLIP) == []

    def test_it_flags_the_swapped_signature_adapter(self, contract):
        """**第 36 轮起，适配器不再算合规。**

        第 34 轮把「互换签名的适配器」当成合规样例（它带 `isinstance` 检查，
        把静默恒真变成了响亮的 TypeError）。但适配器只挡得住
        **参数类型不对**那一种写法 —— `check("名字", "另一个字符串")`
        两个都是字符串，它报不出来。
        第 36 轮把 54 处调用点逐个对调、删掉适配器，
        并把「参数顺序」升级成被检查的不变式。
        """
        found = contract.classify(contract._BAD_SWAPPED_CALL)
        assert found, "互换签名的调用点没有被判不合规"
        assert any("参数顺序反了" in p for p in found), found

    def test_it_flags_one_swapped_call_among_many(self, contract):
        """**一处**混进老顺序也要报出来 —— 这是逐调用点判据的意义所在。"""
        found = contract.classify(contract._BAD_ONE_CALL_SWAPPED)
        assert found, "一大片合规调用里混进一处老顺序，却没被发现"
        assert sum("参数顺序反了" in p for p in found) == 1, found

    @pytest.mark.parametrize(
        "cond",
        [
            "page.title() == 'x'",
            "len(rows) > 3",
            "not missing",
            "True",
            "x is None",
            "rows[0].get('id') == 7",
        ],
    )
    def test_it_does_not_flag_any_reasonable_condition(self, contract, cond):
        """特异性：条件表达式写成什么样都不该被误判（判据只看「是不是字符串字面量」）。"""
        src = contract._GOOD.replace("check(True, \"a\")", f"check({cond}, \"a\")")
        assert contract.classify(src) == [], cond

    def test_the_swapped_detector_is_the_single_source(self, contract):
        """报告与计数必须用**同一个**判据。

        否则「报告说 0 处、计数说 54 处」这种自相矛盾迟早出现。
        """
        src = (SCRIPTS / "check_ui_ruler_contract.py").read_text(encoding="utf-8")
        assert "def is_swapped_call(" in src, "没有一个单一的「这个调用点顺序反了吗」判据"
        assert src.count("is_swapped_call(") >= 3, (
            "is_swapped_call 没有被 classify 与计数共用"
        )

    @pytest.mark.parametrize(
        "tail",
        [
            "sys.exit(0 if all(RESULTS) else 1)",
            "sys.exit(0 if passed == len(RESULTS) else 1)",
            "sys.exit(0 if sum(RESULTS) == len(RESULTS) else 1)",
            "sys.exit(0 if all(out) else 1)",
            "return 0 if passed == total else 1",
        ],
    )
    def test_it_flags_every_vacuous_tail_form(self, contract, tail):
        src = contract._GOOD.replace("sys.exit(_RULER.finish())", tail)
        found = contract.classify(src)
        assert found, (tail, found)
        assert any("空即绿" in p for p in found), (tail, found)

    def test_it_flags_the_falsy_list_form(self, contract):
        found = contract.classify(contract._BAD_FALSY)
        assert any("空即绿" in p for p in found), found

    def test_it_flags_a_missing_floor(self, contract):
        found = contract.classify(contract._BAD_NO_FLOOR)
        assert any("min_checks" in p for p in found), found

    def test_it_flags_a_zero_floor(self, contract):
        found = contract.classify(contract._BAD_ZERO_FLOOR)
        assert any("min_checks" in p for p in found), found

    def test_it_flags_a_floor_pointing_at_an_unknown_constant(self, contract):
        found = contract.classify(contract._BAD_LEN_UNKNOWN)
        assert any("解析不出下限" in p for p in found), found

    def test_it_flags_a_script_with_no_assertion(self, contract):
        found = contract.classify(contract._BAD_NO_CHECK)
        assert any("一处断言都没有" in p for p in found), found

    def test_a_blind_contract_ruler_fails_its_own_self_check(self, contract, monkeypatch):
        """把 classify 改成恒返回空（什么也查不出来），自检必须报失败。"""
        monkeypatch.setattr(contract, "classify", lambda _src: [])
        ok, problems = contract.self_check()
        assert not ok, "自检对「什么也查不出来」的盲尺子视而不见"
        assert problems

    def test_an_empty_scan_is_not_reported_as_clean(self, contract, tmp_path):
        per_file, global_problems = contract.scan(tmp_path)
        assert per_file == {}
        assert global_problems, "扫到 0 个脚本却报「干净」—— 这正是本轮要修的那类缺陷"

    def test_self_check_failure_makes_main_return_2(self, contract, monkeypatch):
        monkeypatch.setattr(contract, "self_check", lambda: (False, ["坏的"]))
        assert contract.main([]) == 2

    def test_the_self_check_entry_point_runs_standalone(self):
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "check_ui_ruler_contract.py"), "--self-check"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=str(ROOT),
            timeout=60,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert "尺子自检 通过" in proc.stdout


class TestResolvingTheFloor:
    def test_a_literal_is_resolved(self, contract):
        described, value = contract.resolve_min_checks("31", "x = 1")
        assert (described, value) == ("31", 31)

    def test_len_of_a_local_list_constant_is_resolved(self, contract):
        src = 'PAGES = [\n    "a", "b",\n    "c",\n]\n'
        described, value = contract.resolve_min_checks("len(PAGES)", src)
        assert value == 3, described

    def test_len_of_an_unknown_constant_is_rejected(self, contract):
        _described, value = contract.resolve_min_checks("len(NOPE)", "x = 1")
        assert value is None

    def test_a_bare_name_is_rejected(self, contract):
        _described, value = contract.resolve_min_checks("SOME_VAR", "x = 1")
        assert value is None

    def test_an_integer_constant_is_resolved(self, contract):
        """第 48 轮：`min_checks=MIN_CHECKS` 这种整数常量要能解析出下限。"""
        described, value = contract.resolve_min_checks("MIN_CHECKS", "MIN_CHECKS = 35\n")
        assert value == 35, described

    def test_an_integer_constant_that_is_missing_is_rejected(self, contract):
        _described, value = contract.resolve_min_checks("MIN_CHECKS", "x = 1\n")
        assert value is None


# --------------------------------------------------------------------------
# 第 48 轮：只许看代码，不许看注释
# --------------------------------------------------------------------------
class TestTheContractRulerReadsCodeNotComments:
    def test_the_code_only_helper_exists(self, contract):
        assert hasattr(contract, "code_only"), "契约尺子没有 code_only（注释会被当成声明）"

    def test_a_bad_form_in_a_comment_is_not_flagged(self, contract):
        """docstring 里为说明「这个写法被禁」而引用坏例子 → **不能**被判违规。"""
        src = (
            "import sys\n"
            "from scripts._ui_ruler import Ruler\n"
            "'''下面这种是坏写法：sys.exit(0 if all(RESULTS) else 1)'''\n"
            "# 下限的坏例子是 min_checks=len(PAGES)\n"
            "MIN_CHECKS = 7\n"
            'R = Ruler("x", min_checks=MIN_CHECKS)\n'
            'R.check(True, "a")\n'
            "sys.exit(R.finish())\n"
        )
        assert contract.classify(src) == [], contract.classify(src)

    def test_a_floor_only_in_a_comment_does_not_count_as_declared(self, contract):
        """真代码没声明下限、只在注释里提了一句 → 必须报「没声明下限」。"""
        src = (
            "import sys\n"
            "from scripts._ui_ruler import Ruler\n"
            "# 说明：别的脚本用 min_checks=len(PAGES) 声明下限\n"
            'R = Ruler("x")\n'
            'R.check(True, "a")\n'
            "sys.exit(R.finish())\n"
        )
        problems = contract.classify(src)
        assert any("没有声明 min_checks 下限" in p for p in problems), problems


# --------------------------------------------------------------------------
# 三、18 个体检脚本的接入情况
# --------------------------------------------------------------------------


class TestEveryVerifyScriptIsWiredToTheSharedRuler:
    def test_there_are_scripts_to_check(self):
        """先钉住样本非空——否则下面每条断言都会「全过」。"""
        assert len(_verify_scripts()) >= 18, [p.name for p in _verify_scripts()]

    def test_every_script_imports_the_shared_ruler(self):
        missing = [
            p.name
            for p in _verify_scripts()
            if "_ui_ruler" not in p.read_text(encoding="utf-8")
        ]
        assert not missing, f"这些脚本没有接入共享尺子：{missing}"

    def test_every_script_declares_a_resolvable_floor(self, contract):
        bad = []
        for p in _verify_scripts():
            src = p.read_text(encoding="utf-8")
            m = contract.MIN_CHECKS_RE.search(src)
            if not m:
                bad.append(f"{p.name} 没声明 min_checks")
                continue
            _described, value = contract.resolve_min_checks(m.group(1), src)
            if value is None or value < 1:
                bad.append(f"{p.name} 的下限解析不出来：{m.group(1)}")
        assert not bad, bad

    def test_no_script_keeps_a_vacuous_tail(self, contract):
        bad = []
        for p in _verify_scripts():
            src = p.read_text(encoding="utf-8")
            for needle, _why in contract.VACUOUS_PATTERNS:
                if needle in src:
                    bad.append(f"{p.name}: {needle}")
            hit = contract.VACUOUS_FALSY_RE.search(src)
            if hit:
                bad.append(f"{p.name}: {hit.group(0)}")
        assert not bad, bad

    def test_every_script_has_a_judgement_exit(self):
        missing = [
            p.name
            for p in _verify_scripts()
            if ".finish()" not in p.read_text(encoding="utf-8")
        ]
        assert not missing, f"这些脚本没有走尺子的 finish()：{missing}"

    def test_the_scan_agrees_with_the_guards(self, contract):
        per_file, global_problems = contract.scan(SCRIPTS)
        assert not global_problems, global_problems
        assert per_file == {}, per_file

    def test_no_script_uses_the_old_argument_order(self, contract):
        """**第 36 轮的核心不变式：`check()` 的第一个实参不得是字符串字面量。**

        名字永远是字符串（或 f-string），条件是表达式 —— 所以
        「首参是字符串字面量」正好等价于「按老顺序 `check(名字, 真假)` 写的」。

        这条断言直接扫真脚本（不是扫合成样例），并且**同时要求两个数字**：
        「扫到多少处调用」与「其中多少处反了」。只要求后者的话，
        「扫描坏了、一处都没扫到」会与「全对」同形（第 34/35 轮那条）。
        """
        total, swapped = contract.count_calls()
        assert total >= 500, f"只扫到 {total} 处 check() 调用 —— 扫描坏了，结论不可采信"
        assert swapped == 0, f"{swapped} 处 check() 调用点仍是老顺序（应为 0）"

    def test_the_three_former_reversed_scripts_use_the_shared_signature(self):
        """三把历史互换签名的尺子：适配器已删，改用与其余 15 个一致的别名。

        第 34 轮的做法（带 `isinstance` 的适配器）只能把「参数类型不对」
        变成响亮的异常；两个都是字符串时它报不出来。
        第 36 轮改成「调用点翻正 + 静态不变式」——
        适配器不再需要，也不该留下。
        """
        for name in ("verify_ui_editor.py", "verify_ui_ppt.py", "verify_ui_tracing.py"):
            src = (SCRIPTS / name).read_text(encoding="utf-8")
            assert "check = _RULER.check" in src, f"{name} 没有改用共享尺子的别名"
            assert "def check(" not in src, f"{name} 还留着本地 check() 适配器"
            assert "raise TypeError" not in src, f"{name} 还留着适配器的类型检查"

    def test_the_two_numbers_are_printed(self):
        """报告里必须**同时**打出「扫了多少处」与「多少处反了」。"""
        src = (SCRIPTS / "check_ui_ruler_contract.py").read_text(encoding="utf-8")
        assert "check() 调用点：共扫到" in src, "报告里看不到扫描规模"
        assert "参数顺序反了" in src, "报告里看不到「多少处反了」"


# --------------------------------------------------------------------------
# 四、横向验收必须真的调用契约尺子
# --------------------------------------------------------------------------


class TestTheHorizontalRunnerCallsTheContractRuler:
    def test_the_runner_invokes_it(self):
        src = (SCRIPTS / "verify_ui_all.sh").read_text(encoding="utf-8")
        assert "check_ui_ruler_contract.py" in src

    def test_the_runner_surfaces_the_self_check_and_the_count(self):
        src = (SCRIPTS / "verify_ui_all.sh").read_text(encoding="utf-8")
        assert "尺子自检" in src, "横向验收没有把契约尺子的自检状态打出来"
        assert "未达契约" in src, "横向验收没有把「未达契约的脚本数」打出来"

    def test_the_runner_parses_the_count_out_of_the_log(self):
        src = (SCRIPTS / "verify_ui_all.sh").read_text(encoding="utf-8")
        assert re.search(r"UC_BAD=\$\(grep", src), "横向验收没有从日志里解析「未达契约」的数量"

    def test_the_runner_requires_the_count_to_be_zero(self):
        """判据是**意图**而不是写法：凡是对 UC_BAD 的非零判负都要接进 FAILED。"""
        src = (SCRIPTS / "verify_ui_all.sh").read_text(encoding="utf-8")
        assert re.search(r"UC_BAD[^\n]*\|\|[^\n]*FAILED\+=", src), (
            "横向验收没有把「未达契约数不为 0」判成失败"
        )

    def test_the_runner_also_requires_the_exit_code_to_be_acceptable(self):
        """第 42 轮：契约尺子退 1（有失败）也是失败，不能只判 `<=1` 就放过。

        原来的断言只要求「有一处非零判定接进 FAILED」，但写的是 `||`，
        于是 `[ "$UC_RC" -le 1 ] || FAILED+=` 这种「真失败 1 被放过」的写法
        也能通过——判据本身就没咬住。改成要求**恰好**是 `-ne 0`。
        """
        src = (SCRIPTS / "verify_ui_all.sh").read_text(encoding="utf-8")
        assert re.search(r'\[ "\$UC_RC" -ne 0 \]', src), (
            "横向验收没有把契约尺子的退出码判成「只有 0 才合格」（自检失败 / 有失败 / 没量都要判负）"
        )
        assert not re.search(r'\[ "\$UC_RC" -le 1 \]', src), (
            "横向验收还在用 `-le 1` 判契约尺子的退出码——那会放过真失败 1"
        )


# --------------------------------------------------------------------------
# 五、尺子要按「用户真能按到的入口」输入（第 85 轮）
# --------------------------------------------------------------------------


class TestRulersDriveRealInputPaths:
    """第 85 轮：同一轮里撞了两次「尺子在探一个已经被搬走的机制」。

    · ``verify_ui_content.py`` 用 ``$('crCat').value='__probe__'`` 去换分类 ——
      第 54 轮起分类筛选的权威来源是数据态 ``window.__crCat``：写 DOM 等于没说，
      筛选没生效，读到的却是**全部记录**，后面三条「按分类筛选 / 批量删除后…」
      全红在一个**假前提**上；
    · ``verify_ui_iq.py`` 探 ``window.__iqPage`` —— 第 76 轮随自制分页一起删了。

    两种红都不是「被测对象有毛病」，而是**尺子踩空**。最坏的后果是它红得毫无道理，
    于是被当成噪音无视掉。所以这里把「输入走真入口」钉成不变式。

    断言只做**正向**（要求真入口在），不做「旧写法不在」的字符串否定 ——
    本模块的说明文字与目标脚本的 docstring 里都写着那串旧写法，
    字符串匹配会把自己的注释当成缺陷（第 45/47 轮的坑）。撤销修复会让
    正向断言直接落空，牙一样在。
    """

    # 第 218 轮：``test_content_ruler_filters_through_the_real_handler`` 已删。
    # 第 186 轮把「我的报告」列表改成参考站的三列（标题 / 最近编辑 / 操作），
    # 连同「按分类筛选 / 勾选跨重渲染 / 批量删除」三条断言一起撤掉，尺子里
    # 不再设 ``__probe__`` 分类——这条「必须走 crCatSet」的守卫随之失去对象
    # （对应的 M532 变异当时已删，只剩这条测试孤儿，跑 nine-suite 时会红）。
    # 「清空筛选连数据态一起清」那条仍然成立，保留在下面。

    def test_content_ruler_clears_the_filter_data_state_too(self):
        """清空筛选的两处必须**连数据态一起清**。

        只清 <select> 的话，``window.__crCat`` 还停在上一步设的 ``__probe__``，
        空态文案会走「该分类下暂无记录」那一支 —— 下面那条「空态文案明确」
        就量错了东西（量成了非空态的文案，红得没有道理）。
        """
        src = (SCRIPTS / "verify_ui_content.py").read_text(encoding="utf-8")
        assert src.count("window.__crCat=''") >= 2, (
            "清空筛选的地方没有连数据态一起清，空态断言会量错分支"
        )


class TestRulerOutputEncodingHasTeeth:
    """第 124 轮 W75：尺子的**输出面**坏了，读数就不可采信。

    取证：不带 `PYTHONUTF8=1` 直接跑 `check_guards_mutation.py --only M549`，
    `sys.stdout.encoding` 是 gbk（本机实测），于是**第一行进度 print** 上的
    `✓` 抛 `UnicodeEncodeError` 把进程带走 —— 变异文件已在 `finally` 里还原，
    但整份报告没了，退码 1 又按约定读作「量够了，但有失败」。
    这跟「0 条断言也报绿」是同一类病：读数指向代码有毛病，真相是环境/输出面。
    """

    def test_verdict_marks_survive_a_non_utf8_stdout(self):
        """把 stdout 钉成 gbk 起一个子进程，导入尺子库后仍要能打印 ✓。

        用 `PYTHONIOENCODING=gbk` 现场造出崩的条件，而不是依赖本机 locale ——
        换台机器（或 CI）默认 UTF-8 时，这条判据不能变成空转。
        """
        probe = (
            "import sys; import scripts._ui_ruler;"
            " print('tick \u2713'); print('enc=' + sys.stdout.encoding)"
        )
        proc = subprocess.run(
            [sys.executable, "-c", probe],
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env={**os.environ, "PYTHONIOENCODING": "gbk"},
        )
        assert "tick \u2713" in proc.stdout, (
            "导入 `scripts/_ui_ruler` 之后仍然打印不出 ✓ —— "
            f"rc={proc.returncode}，stderr={proc.stderr[-400:]}"
        )
        assert "enc=utf-8" in proc.stdout, (
            "尺子库没有在 import 期把 stdout 钉到 UTF-8（gbk 环境下迟早崩在打印判定文案上）"
        )

    def test_unencodable_text_degrades_instead_of_killing_the_ruler(self):
        """`errors="replace"` 那一半也要有可观测的差别，否则它就是一句注释。

        UTF-8 之下 `replace` 与 `strict` 对正常文案**完全同形**（实测：M774 第一版
        挂在前一条判据上「未被抓住」）—— 真正分得出两者的是**不可编码的字符**：
        代理对残留（`\\udcff`，日志里真会出现，来自被截断的字节流）在 strict 下
        抛 `UnicodeEncodeError` 把进程带走，在 replace 下退化成一个 `?`。
        判据是「尺子量完之后还能把尾巴报出来」，不是「那个字符打得对不对」。
        """
        probe = (
            "import scripts._ui_ruler;"
            " print('lone surrogate \\udcff'); print('the-tail-still-prints')"
        )
        proc = subprocess.run(
            [sys.executable, "-c", probe],
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env={**os.environ, "PYTHONIOENCODING": "gbk"},
        )
        assert "the-tail-still-prints" in proc.stdout, (
            "打印到不可编码字符就把进程带走了，收尾的结果表没了 —— "
            f"rc={proc.returncode}，stderr={proc.stderr[-400:]}"
        )

    def test_every_verdict_printing_script_imports_the_library(self):
        """钉住 `_utf8_streams()` 那句注释里的**前提**：会打印判定文案的脚本都要经过这把伞。

        正向断言（要 import）而不是「别自己 print」（注释里就写着 ✓/✗ 这些字符，
        字符串否定会把自己的说明文字当成缺陷 —— 第 45/47 轮的坑）。

        第 144 轮扩了一次判据：原先只认 ✓/✗ 两个字符，于是
        `check_ui_ruler_contract.py` 与 `check_dependency_audit.py`（只打中文判定、
        不带 ✓/✗）从这条判据底下漏了过去 —— 它们的输出编码跟着本机 locale 走，
        调用方按 UTF-8 读时，「参数错误」变成乱码、断言读不到关键字。判据改成
        「`check_*` / `verify_ui_*` / `_cli_guard.py` 的源码里出现中文」，就是不再
        依赖某个特定字符。`_cli_guard.py` 是**被别的脚本 import 的**用法打印机
        （`guard()` 打「参数错误」与用法），同样是另一个进程按 UTF-8 读的东西。
        `_ui_ruler.py` 自己定义这把伞，排除。
        """
        offenders = []
        for path in sorted(SCRIPTS.glob("*.py")):
            if path.name == "_ui_ruler.py":
                continue
            if not (
                path.name.startswith("check_")
                or path.name.startswith("verify_ui_")
                or path.name == "_cli_guard.py"
            ):
                continue
            src = path.read_text(encoding="utf-8")
            prints_chinese = bool(re.search(r"[\u4e00-\u9fff]", src))
            if not prints_chinese and "\u2713" not in src and "\u2717" not in src:
                continue
            if "_ui_ruler" not in src:
                offenders.append(path.name)
        assert not offenders, (
            f"这些尺子脚本会打印中文/✓✗ 判定，却没 import 共享尺子库：{offenders} —— "
            "它们绕开了 `_utf8_streams()`，在非 UTF-8 的 stdout 上会崩在收尾打印，"
            "或者让按 UTF-8 读的调用方读到乱码"
        )

    @pytest.mark.parametrize(
        "script",
        ["_ui_ruler.py", "check_ui_ruler_contract.py", "check_dependency_audit.py"],
    )
    def test_that_umbrella_holds_for_the_rulers_that_print_only_chinese(self, script):
        """第 144 轮取证的两个漏网之鱼：`PYTHONIOENCODING=gbk` 下 stdout 必须是 UTF-8。

        上一轮的那条静态判据只查「有没有 import」；这里补一条**运行时**判据：
        起子进程、把编码钉成 gbk，再按 UTF-8 严格解码子进程的字节。
        `check_dependency_audit.py` 用 `--self-check`（不碰网络、不跑 pip-audit）；
        另外两把的自检同理。
        """
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / script), "--self-check"],
            cwd=str(ROOT),
            capture_output=True,
            env={**os.environ, "PYTHONIOENCODING": "gbk", "PYTHONUTF8": "0"},
            timeout=120,
        )
        assert proc.returncode == 0, (
            f"{script} --self-check 在 gbk stdout 下退出码 {proc.returncode}：\n"
            f"{proc.stdout[-600:]!r}\n{proc.stderr[-600:]!r}"
        )
        try:
            text = proc.stdout.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise AssertionError(
                f"{script} 在 gbk 环境下没有把 stdout 钉到 UTF-8（{exc}）；"
                "按 UTF-8 读的调用方会读到乱码"
            ) from exc
        assert "\u901a\u8fc7" in text, f"{script} 没打印「通过」：{text[-400:]!r}"
