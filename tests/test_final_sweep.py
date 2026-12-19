"""收尾判据自身的守卫（第 67 轮）。

`scripts/final_sweep.py` 回答的是「这一轮迭代能不能收尾」。
它最容易犯的错**不是漏报缺陷，而是假装收尾成功**：

- 没起服务 / 用了 `--fast` / `--stages` 少选阶段时，**跳过的阶段不许算通过**
  （第 48 轮的账：只断「33/33 通过」的尺子，在空库走查时输出与真跑一模一样）；
- 「未执行」与「真失败」必须分开数并给**不同的退出码**（第 66 轮的账），
  否则「去补环境」与「去修缺陷」在退出码上同形。

## 本组守卫踩过的坑（值得记住）

第一版用**子进程**跑 `final_sweep.py --fast` 来测 —— 于是
`test_final_sweep` → `final_sweep` → `pytest tests/` → `test_final_sweep` → …
**无限递归**，机器被拖到 SIGTERM。

教训：**测试不许通过被测脚本再跑一遍整个测试套件**。
所以这里改成两种方式：
① **进程内打桩**（monkeypatch `run` / `server_is_up`）验证判定逻辑；
② 子进程只跑 `--stages=c`（横向尺子，不含 pytest），验证退出码。
"""

from __future__ import annotations

import io
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parent.parent
SCRIPT = ROOT / "scripts" / "final_sweep.py"
sys.path.insert(0, str(ROOT))

from scripts import final_sweep as FS  # noqa: E402


def _mutation_out(cmd) -> str:
    """变异框架输出桩：**按真实格式**给「实跑条数」与「锚点总数」。

    第 95 轮起门 B 按批跑，且要求「各批实跑之和 == 锚点总数」才算覆盖完整。
    桩里每批给 1 条、锚点总数给批次数 —— 既让覆盖校验能对上，也能被
    「某批少跑」的用例改成对不上（见 `test_partial_coverage_is_a_failure`）。
    """
    joined = " ".join(cmd)
    m = re.search(r"--only (\S+)", joined)
    scope = f"子集 {m.group(1)}" if m else "全量"
    return (f"锚点自检 通过（{len(FS.MUTATION_BATCHES)} 条变异的锚点都在）\n"
            f"本轮范围：{scope}（1 条）\n"
            f"1/1 条变异被守卫抓住（「没量成」不计入抓住；范围：{scope}）")


def _stub_run(rc_by_cmd: dict[str, int], out: str = ""):
    """把 FS.run 换掉：按命令行里的关键字决定返回码。

    ``strict_floor`` 必须照抄真签名（第 89 轮门 C 会带这个参数）——
    不接住它，门 C 的调用会在打桩下抛 TypeError。
    """

    def fake(cmd, timeout=1800, strict_floor=False):
        joined = " ".join(cmd)
        is_mut = "check_guards_mutation.py" in joined
        for key, rc in rc_by_cmd.items():
            if key in joined:
                if out:
                    return rc, out
                return rc, _mutation_out(cmd) if is_mut else f"{key} stub"
        return 0, out or (_mutation_out(cmd) if is_mut else "stub ok")

    return fake


class TestVerdictLogicInProcess:
    """进程内打桩：判定与退出码的逻辑。"""

    def _main(self, monkeypatch, stages, up, rc_by_cmd, argv=None, out=""):
        monkeypatch.setattr(FS, "server_is_up", lambda base: up)
        monkeypatch.setattr(FS, "run", _stub_run(rc_by_cmd, out))
        monkeypatch.setattr(sys, "argv", argv or ["final_sweep.py", "--stages", stages])
        return FS.main()

    def test_all_stages_green_says_done(self, monkeypatch, capsys):
        rc = self._main(monkeypatch, "abcd", True, {})
        out = capsys.readouterr().out
        assert rc == 0, f"全绿应为 0，实际 {rc}\n{out[-500:]}"
        assert "可以收尾" in out

    def test_skipped_stage_never_claims_done(self, monkeypatch, capsys):
        """少选阶段 + 其余全绿 → 必须报「证据不全」(4)，绝不能报 0。"""
        rc = self._main(monkeypatch, "c", True, {})
        out = capsys.readouterr().out
        assert rc == 4, f"少选阶段应为 4（证据不全），实际 {rc}\n{out[-500:]}"
        assert "证据不全" in out
        assert "**可以收尾**" not in out
        # 少选的阶段不仅要进 `not_run`（结论那句提示），还要**被记成一条判负断言**
        # （`ruler.check(False, "A 回归全绿（pytest）", …)` 会把这条回显出来）——
        # 第 87 轮：把那次 `check` 掏成 `pass` 时，上面三句仍成立（not_run 兜住了
        # 结论），「跳过即通过」于是无人发现；这条点名锁定那条记录。
        assert "A 回归全绿（pytest）" in out, (
            "未选的 A 阶段没被记成一条判负断言 —— 它只是清单里提了一句，"
            "尺子里对这条阶段什么都没记"
        )

    def test_unselected_gate_c_does_not_report_all_passed(self, monkeypatch, capsys):
        """没选 C 时那一行必须是 FAIL，且不能写「21 把全部通过」（W67）。"""
        rc = self._main(monkeypatch, "ab", False, {})
        out = capsys.readouterr().out
        assert rc == 4, f"少选阶段应为 4（证据不全），实际 {rc}\n{out[-600:]}"
        line = next(x for x in out.splitlines() if "C 横向尺子全部通过" in x)
        assert "[FAIL]" in line and "未选" in line, (
            "未选 C 时这一行仍在报绿 —— 「跳过即通过」换了个位置又回来了"
        )
        assert "把全部通过" not in line

    def test_real_failure_beats_not_run(self, monkeypatch, capsys):
        """有真失败时判「还不能收尾」(1)，而不是「证据不全」(4)。"""
        rc = self._main(monkeypatch, "c", True, {"check_duplicate_defs.py": 1})
        out = capsys.readouterr().out
        assert rc == 1, f"有真失败应为 1，实际 {rc}\n{out[-500:]}"
        assert "还不能收尾" in out

    def test_a_ruler_reporting_no_env_is_not_a_failure(self, monkeypatch, capsys):
        """横尺返回「无环境」(4) 是「没量成」，**不许**读成「还不能收尾」(1)。

        第 85 轮：`final_sweep` 是 `verify_ui_all.sh` 之外**另一个** 4 的消费端 ——
        浏览器栈不可用时横尺会返回 4，原先 `if rc != 0` 把它记成「真失败」，
        于是尺子明明在说「这次没量成」，汇总却报「有东西坏了」（修法同 R82 的 `record_rc`）。
        """
        rc = self._main(monkeypatch, "abcd", True, {"check_duplicate_defs.py": 4})
        out = capsys.readouterr().out
        assert rc == 4, f"横尺报无环境应为 4（证据不全），实际 {rc}\n{out[-600:]}"
        assert "证据不全" in out
        assert "还不能收尾" not in out

    def test_walk_reporting_no_env_is_not_a_failure(self, monkeypatch, capsys):
        """D 走查返回 4（浏览器栈不可用 / 没播种）同样只算「未执行」。"""
        rc = self._main(monkeypatch, "abcd", True, {"verify_ui_walk.py": 4})
        out = capsys.readouterr().out
        assert rc == 4, f"走查报无环境应为 4（证据不全），实际 {rc}\n{out[-600:]}"
        assert "证据不全" in out
        assert "还不能收尾" not in out

    def test_mutation_harness_reporting_no_env_is_not_a_failure(self, monkeypatch, capsys):
        """B 变异框架报「没量成」(4)（如解释器起不了 pytest）也只算「未执行」（第 85 轮）。"""
        rc = self._main(monkeypatch, "abcd", True, {"check_guards_mutation.py": 4})
        out = capsys.readouterr().out
        assert rc == 4, f"变异框架没量成应为 4（证据不全），实际 {rc}\n{out[-600:]}"
        assert "证据不全" in out
        assert "还不能收尾" not in out

    def test_server_down_marks_walk_as_not_run(self, monkeypatch, capsys):
        rc = self._main(monkeypatch, "abcd", False, {})
        out = capsys.readouterr().out
        assert rc == 4, f"服务没起应为 4，实际 {rc}\n{out[-500:]}"
        assert "D 浏览器走查" in out, "没把「走查未执行」列出来"
        assert "未执行" in out

    def test_needs_server_rulers_are_skipped_without_server(self, monkeypatch, capsys):
        self._main(monkeypatch, "c", False, {})
        out = capsys.readouterr().out
        for name in ("check_list_contract.py", "check_clipped_content.py", "check_table_ui.py"):
            assert name in out, f"{name} 没被标成「未执行」"
            # 第 87 轮：光「名字出现过」不算 —— 把存在性判据掏成 `if False` 时，
            # 这些脚本会**当真跑了**（桩返回 0）并在 `ok` 行里出现名字，上面那句
            # 仍成立。要判它所在的那一行**确实标着「未执行」**。
            line = next((ln for ln in out.splitlines() if name in ln), "")
            assert "未执行" in line, (
                f"{name} 没被标成「未执行」而是当真跑了：{line!r}"
            )

    def test_floor_matches_the_measured_record_count(self, monkeypatch, capsys):
        """下限必须等于运行时实测条数（第 37 轮：先量后设）。

        第一版按「A+B+C×2+D=6」**假设**着写了 6，全跑也报「没量」（rc=3）。
        """
        self._main(monkeypatch, "abcd", True, {})
        out = capsys.readouterr().out
        m = re.search(r"量了 (\d+) 条断言", out)
        assert m, f"没打印断言条数：\n{out[-400:]}"
        measured = int(m.group(1))
        assert FS.MIN_CHECKS == measured, (
            f"下限写的是 {FS.MIN_CHECKS}，实测 {measured} —— 必须逐字相等"
        )


class TestGateCStrictFloor:
    """第 89 轮：门 C 与横向验收(`verify_ui_all.sh`)**同口径**打开严格档。

    靶子（第 89 轮实测）：`verify_ui_all.sh` 一直 `export AF_UI_STRICT_FLOOR=1`，
    而 `final_sweep` 这个**另一个**消费端没开 —— 于是 `check_doc_env_contract`
    下限写 7、实测 9，在门 C 报「通过」，只在横向验收里才露成「下限陈旧(5)」。
    两个出口的口径不一致，必然漂移（判据同第 83/84 轮：一个语义只许有一个出口）。
    """

    def _recording_stub(self, seen: list, rc_by_cmd: dict[str, int] | None = None):
        rc_by_cmd = rc_by_cmd or {}

        def fake(cmd, timeout=1800, strict_floor=False):
            seen.append((" ".join(cmd), strict_floor))
            joined = " ".join(cmd)
            for key, rc in rc_by_cmd.items():
                if key in joined:
                    return rc, f"{key} stub"
            return 0, "stub ok"

        return fake

    def _main(self, monkeypatch, stages, up, rc_by_cmd=None, seen=None):
        monkeypatch.setattr(FS, "server_is_up", lambda base: up)
        monkeypatch.setattr(FS, "run", self._recording_stub(seen if seen is not None else [], rc_by_cmd))
        monkeypatch.setattr(sys, "argv", ["final_sweep.py", "--stages", stages])
        return FS.main()

    def test_gate_c_runs_rulers_with_the_strict_floor_on(self, monkeypatch, capsys):
        seen: list = []
        self._main(monkeypatch, "c", True, seen=seen)
        names = [n for n, _ in FS.HORIZONTAL]
        ruler_runs = [s for s in seen if any(n in s[0] for n in names)]
        assert len(ruler_runs) >= len(names), (
            f"门 C 只跑了 {len(ruler_runs)} 把横向尺子（应 {len(names)}）"
        )
        not_strict = [c for c, s in ruler_runs if not s]
        assert not not_strict, (
            "门 C 有尺子没带严格档 —— 「地板陈旧(5)」会与「通过」同形：\n  "
            + "\n  ".join(not_strict)
        )

    def test_only_gate_c_gets_the_strict_floor(self, monkeypatch, capsys):
        """门 A（pytest）与门 B 不该被严格档影响 —— 它只关乎尺子的下限。"""
        seen: list = []
        monkeypatch.setattr(FS, "server_is_up", lambda base: False)
        monkeypatch.setattr(FS, "run", self._recording_stub(seen))
        monkeypatch.setattr(sys, "argv", ["final_sweep.py", "--stages", "a"])
        FS.main()
        pytest_runs = [s for c, s in seen if "pytest" in c]
        assert pytest_runs, "门 A 没有真的跑 pytest"
        assert not any(pytest_runs), "门 A 不该带严格档（只有门 C 带）"

    def test_stale_floor_is_reported_as_such(self, monkeypatch, capsys):
        """尺子报「下限陈旧(5)」时必须**点名根因**，而不是混成「有毛病」。"""
        rc = self._main(monkeypatch, "c", True,
                        {"check_doc_env_contract.py": FS.EXIT_FLOOR_STALE})
        out = capsys.readouterr().out
        assert rc == 1, f"下限陈旧必须阻塞收尾(1)，实际 {rc}\n{out[-500:]}"
        assert "下限陈旧" in out, (
            "尺子报 rc=5 时汇总没说清「尺子抱着旧数字」—— 会被读成「被测对象有毛病」"
        )

    def test_the_strict_switch_name_has_one_source(self):
        """门 C 与横向验收必须用**同一个**开关名（`_ui_ruler.STRICT_FLOOR_ENV`）。"""
        from scripts import _ui_ruler as U

        src = io.open(SCRIPT, encoding="utf-8").read()
        assert 'child_env[STRICT_FLOOR_ENV] = "1"' in src, (
            "门 C 没走共享的严格档开关名（`_ui_ruler.STRICT_FLOOR_ENV`）—— "
            "自己写一个字符串就又成第二处来源"
        )
        shell = io.open(ROOT / "scripts" / "verify_ui_all.sh", encoding="utf-8").read()
        assert f"export {U.STRICT_FLOOR_ENV}=1" in shell, (
            f"横向验收的开关名与 `_ui_ruler.STRICT_FLOOR_ENV`（{U.STRICT_FLOOR_ENV}）不一致"
        )


class TestSubprocessExitCodes:
    """子进程只跑 `--stages=c`（不含 pytest，所以不会递归）。"""

    def _run(self, *extra: str) -> tuple[int, str]:
        # 依赖口径**照抄本进程那一份**（`child_pythonpath()`，第 81 轮）：
        # 原先这里写死 `ROOT/.pylibs`（cp313），在别的解释器上会让被测子进程
        # **在导入期就崩** —— 而崩掉会被读成「final_sweep 真的判了失败」，
        # 于是这条用例变成量自己的口径（R81 取证：门 A 的最后一个红点）。
        from scripts._ui_ruler import child_pythonpath

        env = dict(os.environ)
        env["PYTHONPATH"] = child_pythonpath()
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), "--stages", "c",
             "--base", "http://127.0.0.1:59997", *extra],
            cwd=str(ROOT), env=env, capture_output=True, text=True,
            timeout=600, encoding="utf-8", errors="replace",
        )
        return proc.returncode, (proc.stdout or "") + (proc.stderr or "")

    def test_no_server_gives_evidence_incomplete(self):
        rc, out = self._run()
        assert rc == 4, f"没服务应为 4，实际 {rc}\n{out[-600:]}"
        assert "证据不全" in out
        assert "可以收尾" not in out.replace("不能宣布收尾", "")

    def test_output_lists_every_unrun_stage(self):
        _rc, out = self._run()
        for name in ("A 回归", "B 变异检验", "D 浏览器走查"):
            assert name in out, f"未执行清单里没有 {name}"


class TestArgumentSurface:
    """参数面：查用法只读、拼错报错（第 123 轮 W64）。

    原先 ``--help`` 与拼错的选项都被静默忽略，而默认行为是跑全量：
    想查用法却触发了最重的写操作。这三条钉住「只读意图不写、未知参数不改跑法」。
    """

    def _run(self, *args: str) -> tuple[int, str]:
        from scripts._ui_ruler import child_pythonpath

        env = dict(os.environ)
        env["PYTHONPATH"] = child_pythonpath()
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            cwd=str(ROOT), env=env, capture_output=True, text=True,
            timeout=120, encoding="utf-8", errors="replace",
        )
        return proc.returncode, (proc.stdout or "") + (proc.stderr or "")

    def test_help_prints_usage_and_runs_no_stage(self):
        rc, out = self._run("--help")
        assert rc == 0, out[-400:]
        assert "用法：" in out
        assert "== A 回归 ==" not in out, "--help 又开跑阶段了"
        assert "尺子 final_sweep" not in out

    def test_short_help_behaves_the_same(self):
        rc, out = self._run("-h")
        assert rc == 0 and "用法：" in out, out[-400:]

    def test_misspelled_option_is_rejected_not_rewritten_to_full_run(self):
        rc, out = self._run("--stats=c")
        assert rc == 2, out[-400:]
        assert "参数错误" in out and "未知参数" in out
        assert "== A 回归 ==" not in out, "拼错的参数又把全量跑起来了"

    def test_stray_positional_argument_is_rejected(self):
        rc, out = self._run("c")
        assert rc == 2, out[-400:]
        assert "未知参数 c" in out


class TestTheScriptItselfIsSane:
    def test_every_declared_ruler_exists(self):
        """清单里的脚本必须真的在文件系统上（第 44 轮的账）。"""
        missing = [n for n, _ in FS.HORIZONTAL if not (ROOT / "scripts" / n).exists()]
        assert not missing, f"清单里这些脚本不存在：{missing}"

    def test_needs_server_flags_are_declared(self):
        need = {n: s for n, s in FS.HORIZONTAL}
        assert len(need) >= 10, f"横向尺子清单只剩 {len(need)} 条"
        for name in ("check_list_contract.py", "check_clipped_content.py", "check_table_ui.py"):
            assert need.get(name) is True, f"{name} 没标成「需要服务」"

    def test_not_run_is_separated_from_real_failure(self):
        src = io.open(SCRIPT, encoding="utf-8").read()
        assert "stage_failures" in src, "没有单独跟踪「真失败」的阶段"
        assert "not_run" in src, "没有单独跟踪「未执行」的阶段"
        i = src.find("elif not_run:")
        assert i > 0, "没有 `elif not_run:` 分支"
        assert "mark_no_env(" in src[i : i + 400], (
            "「只有未执行」的分支里没有声明无环境 —— 会被读成「有缺陷」（rc=1）"
        )

    def test_the_no_env_four_is_split_in_gate_c_and_d(self):
        """C / D 两段都要把「无环境」(4) 与「有毛病」(1) 分开（第 85 轮）。

        `verify_ui_all.sh` 在 R82 走过同一个坑（`list_contract` 段），这里是
        `final_sweep` 里**另一处**同语义的消费点：浏览器栈不可用时横尺/走查返回 4，
        一律当失败就会报「还不能收尾」。
        """
        src = io.open(SCRIPT, encoding="utf-8").read()
        assert src.count("rc == EXIT_NO_ENV") >= 2, (
            "C 横尺段与 D 走查段都要判 `rc == EXIT_NO_ENV` —— 否则「无环境(4)」"
            "会被误报成「还不能收尾」(1)"
        )

    def test_horizontal_summary_tracks_the_live_list(self):
        """清单增减后，摘要必须随清单变，不能继续报旧的「10 把」（第 69 轮）。"""
        src = io.open(SCRIPT, encoding="utf-8").read()
        assert 'f"{len(HORIZONTAL)} 把全跑了"' in src, (
            "汇总文案没有从 HORIZONTAL 现场数 —— 新加验收尺子后会少报"
        )
        assert "10 把全跑了" not in src, "摘要里还写死旧数量"

    def test_it_does_not_fix_anything(self):
        """本脚本只回答「能不能收尾」，**不做修复**（职责单一）。"""
        src = io.open(SCRIPT, encoding="utf-8").read()
        for bad in ("open(", "write_text", "shutil.", "subprocess.run([\"git\""):
            assert bad not in src, f"收尾判据里出现了写操作：{bad}"


class TestIncrementalMutationMode:
    """第 94 轮：`--mutations` 把门 B 收敛到「本轮新增的那几条锚点」。

    全量 561 条约 40 分钟 —— 纯增量轮次没必要每回等。留空 `--mutations` = 全量，
    默认行为不变；范围必须**如实披露**，免得子集的绿被当成「全量已过」。
    """

    def _run(self, monkeypatch, capsys, argv):
        calls: list[str] = []

        def fake(cmd, timeout=1800, strict_floor=False):
            joined = " ".join(cmd)
            calls.append(joined)
            if "check_guards_mutation.py" in joined:
                return 0, _mutation_out(cmd)
            return 0, "stub ok"

        monkeypatch.setattr(FS, "server_is_up", lambda base: True)
        monkeypatch.setattr(FS, "run", fake)
        monkeypatch.setattr(sys, "argv", argv)
        rc = FS.main()
        return rc, capsys.readouterr().out, calls

    def test_it_passes_the_subset_to_the_harness(self, monkeypatch, capsys):
        _rc, out, calls = self._run(
            monkeypatch, capsys,
            ["final_sweep.py", "--stages", "b", "--mutations", "M554,M555,M556"])
        mut = [c for c in calls if "check_guards_mutation.py" in c]
        assert mut, f"门 B 没有跑变异框架：{calls}"
        assert "--only" in mut[0] and "M554,M555,M556" in mut[0], (
            f"`--mutations` 没被透传成 `--only` 给变异框架：{mut[0]}"
        )
        assert "子集 M554,M555,M556" in out, (
            "汇总没有如实披露门 B 本轮跑的是子集 —— 子集的绿会被当成「全量已过」"
        )

    def test_full_run_is_split_into_batches(self, monkeypatch, capsys):
        """第 95 轮：全量不再单进程长跑，按 `MUTATION_BATCHES` 分片。

        实测三次失败（OOM / 超时 / 静默死亡），故全量必须拆成独立进程的批；
        每批都要带 `--only`，否则分片只是换个说法的全量。
        """
        _rc, out, calls = self._run(monkeypatch, capsys, ["final_sweep.py", "--stages", "b"])
        mut = [c for c in calls if "check_guards_mutation.py" in c]
        n = len(FS.MUTATION_BATCHES)
        assert len(mut) == n, f"全量没有按 {n} 批跑：{calls}"
        for c in mut:
            assert "--only" in c, f"分片批次没带 --only：{c}"
        assert f"分 {n} 批" in out, "汇总没有如实披露门 B 是按批跑的"

    def test_partial_coverage_is_a_failure(self, monkeypatch, capsys):
        """各批实跑之和 ≠ 锚点总数 → **覆盖不全**，必须判失败。

        「分片的绿不等于全量的绿」：前缀分组漏了编号、或某批只跑了一部分时，
        退出码仍可能是 0；只有条数对得上才能采信。
        """
        def fake(cmd, timeout=1800, strict_floor=False):
            joined = " ".join(cmd)
            if "check_guards_mutation.py" in joined:
                return 0, ("锚点自检 通过（999 条变异的锚点都在）\n"
                           "1/1 条变异被守卫抓住（「没量成」不计入抓住；范围：子集 M1）")
            return 0, "stub ok"

        monkeypatch.setattr(FS, "server_is_up", lambda base: True)
        monkeypatch.setattr(FS, "run", fake)
        monkeypatch.setattr(sys, "argv", ["final_sweep.py", "--stages", "abcd"])
        rc = FS.main()
        out = capsys.readouterr().out
        assert rc == 1, f"覆盖不全应判失败，实际 {rc}\n{out[-600:]}"
        assert "覆盖不全" in out


class TestDefaultBaseHasOneSource:
    """第 97 轮：默认 base 的**端口只有一个来源** —— ``config.yaml`` 的 ``server.port``。

    修前 `scripts/final_sweep.py` 写死 `http://127.0.0.1:8098`，而配置默认端口是
    8090（`app/main.py` 也是按配置起服务）。同一语义两处来源必然漂移：默认跑法
    **连不上自己起的那台服务**，只能每次手工 `--base`；忘了就整轮记「未执行」，
    退出码 4 看起来还像「环境没配好」（判据同 R83/R84）。
    """

    def _pin_config(self, monkeypatch, config: dict) -> None:
        from app.core.config import ConfigFactory

        monkeypatch.setattr(ConfigFactory, "_config", config, raising=False)
        monkeypatch.setattr(ConfigFactory, "_loaded", True, raising=False)

    def test_default_base_reads_the_config_port(self, monkeypatch):
        self._pin_config(monkeypatch, {"server": {"port": 9123}})
        assert FS.default_base() == "http://127.0.0.1:9123", (
            "默认 base 没有取配置端口 —— 又写死了一个数字，与 config.yaml 漂移"
        )

    def test_the_default_matches_the_shipped_config(self, monkeypatch):
        """随仓库发布的那份配置：默认 base 的端口必须与它逐字相同。

        直接拿 YAML 里那一份当配置：改 ``config.yaml`` 的端口时默认值自动跟随
        （这才是「一个来源」）；而把端口写死回代码里，这条就会红。
        """
        data = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
        self._pin_config(monkeypatch, data)
        port = data["server"]["port"]
        assert FS.default_base() == f"http://127.0.0.1:{port}"

    def test_port_env_wins_like_the_app_does(self, monkeypatch):
        """`PORT` 环境变量优先 —— 与 `app/main.py` 起服务时的口径一致。

        否则「用 PORT=8098 起的验收服务」与「收尾默认连的地址」又是两处判断。
        """
        from app.core.config import ConfigFactory

        monkeypatch.setenv("PORT", "9124")
        monkeypatch.setattr(ConfigFactory, "_config", {}, raising=False)
        monkeypatch.setattr(ConfigFactory, "_loaded", False, raising=False)
        assert FS.default_base() == "http://127.0.0.1:9124"

    def test_explicit_base_overrides_the_default(self, monkeypatch):
        """显式 `--base` 仍然生效（覆盖默认，而不是被默认吞掉）。"""
        self._pin_config(monkeypatch, {"server": {"port": 9123}})
        bases: list[str] = []
        calls: list[str] = []

        def fake_run(cmd, timeout=1800, strict_floor=False):
            calls.append(" ".join(cmd))
            return 0, "stub ok"

        monkeypatch.setattr(FS, "server_is_up", lambda base: bases.append(base) or True)
        monkeypatch.setattr(FS, "run", fake_run)
        monkeypatch.setattr(sys, "argv", ["final_sweep.py", "--stages", "c",
                                         "--base", "http://127.0.0.1:59998"])
        FS.main()

        assert bases == ["http://127.0.0.1:59998"], f"服务探活用的不是 --base：{bases}"
        need_server = {n for n, s in FS.HORIZONTAL if s}
        ruler_calls = [c for c in calls if any(n in c for n in need_server)]
        assert ruler_calls, f"门 C 没有跑「需要服务」的尺子：{calls}"
        assert all("http://127.0.0.1:59998" in c for c in ruler_calls), (
            "有尺子没拿到 --base 指定的地址：\n  " + "\n  ".join(ruler_calls)
        )

    def test_no_base_flag_uses_the_config_port(self, monkeypatch):
        """不带 `--base` 时，探活与尺子都用配置端口（默认跑法能直接用）。"""
        self._pin_config(monkeypatch, {"server": {"port": 9125}})
        bases: list[str] = []
        calls: list[str] = []

        def fake_run(cmd, timeout=1800, strict_floor=False):
            joined = " ".join(cmd)
            calls.append(joined)
            return 0, _mutation_out(cmd) if "check_guards_mutation.py" in joined else "stub ok"

        monkeypatch.setattr(FS, "server_is_up", lambda base: bases.append(base) or True)
        monkeypatch.setattr(FS, "run", fake_run)
        monkeypatch.setattr(sys, "argv", ["final_sweep.py", "--stages", "c"])
        FS.main()

        assert bases == ["http://127.0.0.1:9125"], f"探活没用配置端口：{bases}"
        assert any("http://127.0.0.1:9125" in c for c in calls), (
            f"尺子没拿到配置端口起的服务地址：{calls}"
        )
        assert not any("8098" in c for c in calls), "默认跑法还在用写死的 8098"


class TestBatchFailureKeepsTheReason:
    """第 98 轮：门 B 某批非 0 时，子进程给的诊断必须出现在收尾输出里。

    第 95 轮实测：门 B 报 rc=4（解释器是「存在但已损坏」的托管 Python，`Lib` 缺失），
    汇总只剩一行 `rc=4` 与「未执行：**不算通过**」—— 真正的原因**整个消失**，
    只能人肉把 `check_guards_mutation.py` 重跑一遍才看得见。
    判「证据不全」却不给证据，与第 48 轮「没量成与真跑同形」是同一类病。
    """

    def _main(self, monkeypatch, capsys, rc: int, out: str):
        def fake(cmd, timeout=1800, strict_floor=False):
            if "check_guards_mutation.py" in " ".join(cmd):
                return rc, out
            return 0, "stub ok"

        monkeypatch.setattr(FS, "server_is_up", lambda base: False)
        monkeypatch.setattr(FS, "run", fake)
        monkeypatch.setattr(sys, "argv", ["final_sweep.py", "--stages", "b"])
        return FS.main(), capsys.readouterr().out

    def test_no_env_reason_is_reported(self, monkeypatch, capsys):
        rc, out = self._main(
            monkeypatch, capsys, 4,
            "锚点自检 通过（581 条变异的锚点都在）\n"
            "**没量成**：本脚本的解释器起不了 pytest，所有变异都会被误判成「已抓住」。\n"
            "  解释器：C:/broken/python.exe\n"
            "  现象：No module named 'pytest'\n")
        assert rc == 4, f"无环境应为 4，实际 {rc}\n{out[-500:]}"
        assert "C:/broken/python.exe" in out, (
            "汇总只说「未执行」，没把子进程点名的解释器打出来"
        )
        assert "No module named 'pytest'" in out, (
            "汇总没把「现象」打出来 —— 「没量成」的原因又只能靠人肉重跑才看得见"
        )

    def test_other_failures_fall_back_to_the_child_tail(self, monkeypatch, capsys):
        """非 4 的失败（真红）也要留证据：没有那三行关键词时取子进程输出尾部。"""
        rc, out = self._main(
            monkeypatch, capsys, 1,
            "SETUP-FAIL M1 找不到要替换的片段\n"
            "0/1 条变异被守卫抓住（「没量成」不计入抓住；范围：全量）\n")
        assert rc == 1, f"真失败应为 1，实际 {rc}\n{out[-500:]}"
        assert "找不到要替换的片段" in out, "真失败时也没留下子进程的诊断"

    def test_a_surviving_mutation_is_named_by_id(self, monkeypatch, capsys):
        """第 115 轮：**变异存活必须点名编号**，不能只给尾部几行。

        实测：门 B 报 `111/112 条变异被守卫抓住`，而收尾的「失败原因」是子进程输出的
        **最后 6 行** —— 子进程按编号顺序逐条打印，存活那条（`M666 … 未被抓住 ✗`）
        埋在 112 行中间，尾部全是排在它后面的「已抓住 ✓」。结果这轮只能把整批复跑
        两遍（约 25 分钟 ×2）才知道是哪条锚点失去可观察性。
        「哪条守卫没牙」是门 B 最该留痕的信息，与第 95/98 轮同形：诊断在子进程边界上被吞掉。
        """
        body = "".join(f"  M{i} 某条变异 -> 已抓住 ✓  [1 failed]\n" for i in range(600, 666))
        body += "  M666 再导出转手改名被当成使用 -> 未被抓住 ✗  [1 passed]\n"
        body += "".join(f"  M{i} 某条变异 -> 已抓住 ✓  [1 failed]\n" for i in range(667, 690))
        body += "111/112 条变异被守卫抓住（「没量成」不计入抓住；范围：子集 M6,M7,M8,M9）\n"
        rc, out = self._main(monkeypatch, capsys, 1, body)
        assert rc == 1
        assert "M666" in out and "未被抓住" in out, (
            "存活的锚点没被点名 —— 只能人肉复跑整批才知道是哪条"
        )

    def test_the_tail_fallback_survives_when_nothing_is_named(self, monkeypatch, capsys):
        """反向：没有「未被抓住」这类点名词时，尾部兜底**不许**被新判据吃掉。"""
        body = "  M600 某条变异 -> 已抓住 ✓  [1 failed]\n" * 20
        rc, out = self._main(monkeypatch, capsys, 1, body + "某条行踪不明的诊断\n")
        assert rc == 1
        assert "某条行踪不明的诊断" in out, "点名判据把兜底挤掉了：真失败反而没证据"

    def test_a_not_measured_row_is_named_by_id(self, monkeypatch, capsys):
        """第 116 轮：点名判据把「没量成 ✗」漏在兜底里，整批白跑一遍。

        实测：全量门 B 第 4 批报 `109/111`，点名区打出来的却是四条「已抓住 ✓」
        —— 因为上一版只认「未被抓住」这**一个** verdict 文案，而「没量成 ✗」
        同样是没抓住。两者行内共用标记 `✗`，判据就该认标记而不是背文案。
        """
        body = "".join(f"  M{i} 某条变异 -> 已抓住 ✓  [1 failed]\n" for i in range(600, 660))
        body += ("  M446 /info 又写死旧应用名 -> 没量成 ✗"
                 "  [退码 1 但没看见用例失败 —— 可能没量成]\n")
        body += "".join(f"  M{i} 某条变异 -> 已抓住 ✓  [1 failed]\n" for i in range(447, 500))
        body += "110/111 条变异被守卫抓住（「没量成」不计入抓住；范围：子集 M4）\n"
        rc, out = self._main(monkeypatch, capsys, 1, body)
        assert rc == 1
        assert "M446" in out and "没量成 ✗" in out, (
            "「没量成」的锚点没被点名 —— 只能人肉复跑整批才知道是哪条"
        )


class TestASlowStageKeepsItsDiagnosis:
    """第 116 轮：门 D 挂死 1800s 时收尾直接 traceback，子进程的逐页输出整段丢失。

    实测：干净全量四道门跑到 D，`subprocess.TimeoutExpired` 从 `run()` 里抛穿
    `main()`，日志只剩 traceback —— 而走查脚本是**逐页**打印的，那几行恰好是
    「卡在哪一页」的唯一证据。与第 95/98/115 轮同一条规矩：诊断不许在子进程
    边界上被吞掉。
    """

    def _main(self, monkeypatch, stages, up, rc_by_cmd, argv=None, out=""):
        monkeypatch.setattr(FS, "server_is_up", lambda base: up)
        monkeypatch.setattr(FS, "run", _stub_run(rc_by_cmd, out))
        monkeypatch.setattr(sys, "argv", argv or ["final_sweep.py", "--stages", stages])
        return FS.main()

    def test_a_timed_out_child_keeps_what_it_printed(self):
        rc, out = FS.run(
            [sys.executable, "-c",
             "import time; print('  -> brain', flush=True); time.sleep(30)"],
            timeout=1,
        )
        assert rc == FS.EXIT_TIMEOUT, f"超时必须单列一档（{FS.EXIT_TIMEOUT}），实际 {rc}"
        assert "-> brain" in out, "超时时把子进程已打印的定位信息丢了"

    def test_the_walk_gets_a_bounded_timeout_and_reports_where_it_stuck(self, monkeypatch, capsys):
        seen: dict[str, int] = {}

        def fake(cmd, timeout=1800, strict_floor=False):
            joined = " ".join(cmd)
            if "verify_ui_walk.py" in joined:
                seen["timeout"] = timeout
                return FS.EXIT_TIMEOUT, "  ok   chat\n  -> brain\n**超时**：900s 内没跑完"
            if "check_guards_mutation.py" in joined:
                return 0, _mutation_out(cmd)
            return 0, "stub ok"

        monkeypatch.setattr(FS, "server_is_up", lambda base: True)
        monkeypatch.setattr(FS, "run", fake)
        monkeypatch.setattr(sys, "argv", ["final_sweep.py", "--stages", "d"])
        rc = FS.main()
        out = capsys.readouterr().out
        assert seen.get("timeout") == FS.WALK_TIMEOUT, (
            "门 D 没用自己的上限：挂死时又给 1800s 白等"
        )
        assert FS.WALK_TIMEOUT < 1800
        assert rc != 0, "走查超时却报通过"
        assert "-> brain" in out, "超时时没把子进程最后打印的页面带回来"

    def test_a_failed_walk_names_the_failing_assertion(self, monkeypatch, capsys):
        """门 D 失败时要点名失败断言，不能只留「0/41」与「判定：失败」。

        第 119 轮实测：没带 ``DATABASE_URL`` 时走查的失败断言是
        ``[FAIL] 播种已执行``，但收尾只打印最后两行 —— 汇总仍是「0/41 页有问题」，
        读起来像页面全好、脚本自己坏了。与门 B 同一修法：先按失败标记点名。
        """
        walk_out = (
            "================ 汇总：0 / 41 个页面有问题 ================\n"
            "  [FAIL] 播种已执行（空库走查看不出数据量相关的缺陷）  — **没播种**\n"
            "尺子判定：失败"
        )
        rc = self._main(
            monkeypatch, "d", True, {"verify_ui_walk.py": 1},
            argv=["final_sweep.py", "--stages", "d"], out=walk_out,
        )
        captured = capsys.readouterr().out
        assert rc == 1
        assert "播种已执行" in captured, "门 D 失败只报了汇总，真正的失败断言被吞掉"
        assert "没播种" in captured

    def test_a_failed_walk_without_markers_falls_back_to_the_tail(self, monkeypatch, capsys):
        """没有任何失败标记时退回尾部，不能因为「点不出名」就把输出丢光。"""
        rc = self._main(
            monkeypatch, "d", True, {"verify_ui_walk.py": 1},
            argv=["final_sweep.py", "--stages", "d"],
            out="第一行\n第二行\n浏览器栈崩了：最后一行",
        )
        captured = capsys.readouterr().out
        assert rc == 1
        assert "浏览器栈崩了：最后一行" in captured


class TestStrictArgumentParsing:
    """第 100 轮：**给了却给坏的参数**必须报错，不许静默换成另一种跑法。

    实测缺口：`--stages` 放末尾 → 保持默认 `"abcd"`（想缩范围却跑了全量）；
    `--stages=c` 等号写法 → 整个被忽略（同样跑全量）。两者都**没有任何提示**。
    判据同「一个语义只许有一个出口」：用户显式给的参数不能被静默替换。
    """

    def _main(self, monkeypatch, argv, seen=None):
        seen = seen if seen is not None else []
        monkeypatch.setattr(FS, "server_is_up", lambda base: True)
        monkeypatch.setattr(FS, "run", _stub_run({}))
        # 记录是否真的跑过阶段：参数错误时**一个子进程都不许起**。
        real_run = FS.run

        def spy(cmd, timeout=1800, strict_floor=False):
            seen.append(" ".join(cmd))
            return real_run(cmd, timeout=timeout, strict_floor=strict_floor)

        monkeypatch.setattr(FS, "run", spy)
        monkeypatch.setattr(sys, "argv", argv)
        return FS.main(), seen

    def test_stages_without_a_value_is_an_error(self, monkeypatch, capsys):
        rc, seen = self._main(monkeypatch, ["final_sweep.py", "--stages"])
        out = capsys.readouterr().out
        assert rc == 2, f"缺值必须报错(2)，实际 {rc}\n{out[-400:]}"
        assert "参数错误" in out
        assert not seen, "参数错误时还起了子进程 —— 静默回落成了全量"

    def test_unknown_stage_is_an_error(self, monkeypatch, capsys):
        rc, seen = self._main(monkeypatch, ["final_sweep.py", "--stages", "ae"])
        out = capsys.readouterr().out
        assert rc == 2, f"未知阶段必须报错(2)，实际 {rc}\n{out[-400:]}"
        assert "未知阶段" in out and "e" in out
        assert not seen, "未知阶段被静默忽略后照样跑了阶段"

    def test_equals_form_is_honored(self, monkeypatch, capsys):
        rc, seen = self._main(monkeypatch, ["final_sweep.py", "--stages=c"])
        out = capsys.readouterr().out
        assert rc == 4, f"只选 c 应因「证据不全」回 4，实际 {rc}\n{out[-400:]}"
        assert "== C 横向尺子 ==" in out, "等号写法没生效（C 没跑）"
        assert "== A 回归 ==" not in out, "等号写法被忽略，A 也被跑了"

    def test_duplicate_option_is_an_error(self, monkeypatch, capsys):
        rc, seen = self._main(
            monkeypatch, ["final_sweep.py", "--stages=c", "--stages", "a"])
        out = capsys.readouterr().out
        assert rc == 2, f"重复给参数必须报错(2)，实际 {rc}\n{out[-400:]}"
        assert "只许给一次" in out
        assert not seen

    def test_comma_separated_stages_is_honored(self, monkeypatch, capsys):
        """用法文档写「逗号分隔」，实现就必须真吃 —— 第 114 轮实测 `--stages=b,c`
        被逗号顶成「未知阶段 ,」并退 2（文档承诺的写法链路里不存在）。"""
        rc, seen = self._main(monkeypatch, ["final_sweep.py", "--stages=b,c"])
        out = capsys.readouterr().out
        assert rc == 4, f"B+C 应因「A/D 未跑」回 4，实际 {rc}\n{out[-400:]}"
        assert "== B 变异 ==" in out and "== C 横向尺子 ==" in out, (
            f"逗号分隔没被拆开，B/C 没跑\n{out[-400:]}"
        )
        assert "== A 回归 ==" not in out, "逗号没拆开导致跑了不想要的阶段"

    def test_separator_only_value_is_an_error(self, monkeypatch, capsys):
        """只有分隔符（如 `--stages=,`）不许静默回落成全跑。"""
        rc, seen = self._main(monkeypatch, ["final_sweep.py", "--stages=,"])
        out = capsys.readouterr().out
        assert rc == 2, f"空阶段必须报错(2)，实际 {rc}\n{out[-400:]}"
        assert "只有分隔符" in out
        assert not seen


class TestBatchFailureReportsCoverage:
    """第 100 轮：门 B 提前 break 时，汇总必须如实说「跑了几批」。

    实测缺口：失败时标签仍写 `全抓住（分 6 批，共 111 条）`——挂在一条**失败**断言上，
    既谎报「全抓住」，又谎报「分 6 批」；覆盖校验只在 `rc == 0` 时执行，
    于是「只跑了 1/6 批」在汇总里完全看不见。
    """

    def _main(self, monkeypatch, capsys, rc_by_cmd):
        monkeypatch.setattr(FS, "server_is_up", lambda base: True)
        monkeypatch.setattr(FS, "run", _stub_run(rc_by_cmd))
        monkeypatch.setattr(sys, "argv", ["final_sweep.py", "--stages", "b"])
        return FS.main(), capsys.readouterr().out

    def test_failure_label_says_how_many_batches_ran(self, monkeypatch, capsys):
        rc, out = self._main(monkeypatch, capsys, {"check_guards_mutation.py": 1})
        line = next((ln for ln in out.splitlines() if "B 变异检验" in ln), "")
        assert rc == 1, f"真失败应为 1，实际 {rc}\n{out[-500:]}"
        assert "已跑 1/" in line, f"失败标签没写已跑批数：{line!r}"
        assert "全抓住" not in line, (
            f"失败断言还在说自己「全抓住」——汇总撒谎：{line!r}"
        )
        assert "未跑完" in out, "没有报告「剩下的批没有被量」"

    def test_all_green_still_says_all_caught(self, monkeypatch, capsys):
        rc, out = self._main(monkeypatch, capsys, {})
        line = next((ln for ln in out.splitlines() if "B 变异检验" in ln), "")
        # 只选 b → 其余阶段未跑，整体仍是「证据不全」(4)；这里只看 **B 自己**那句标签
        # 有没有因为本轮改动把「全抓住」写丢（全绿时它必须还在）。
        assert rc == 4, f"只选 b 应因「证据不全」回 4，实际 {rc}\n{out[-500:]}"
        assert "全抓住" in line and f"分 {len(FS.MUTATION_BATCHES)} 批" in line


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
