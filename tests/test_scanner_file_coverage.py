# -*- coding: utf-8 -*-
"""第 46 轮：`check_scanner_file_coverage.py` 这把尺子的守卫。

被守护的判断只有一条，但它是**这一轮的核心**：

    「读不到」是第三种状态 —— 既不是「读了没问题」，也不是「扫到可疑」。
    扫描器把读不出来的文件静默跳过，于是「少读了一个文件」与
    「那个文件本来就没东西」在输出上完全同形。

第 45 轮已经在 `check_guard_targets_exist.py` 里为「判不了的路径」立过一次规矩，
这一轮把同一条规矩推广到「读不出来的文件」，并且**跨脚本**地量（不止一把尺子）。
"""

from __future__ import annotations

import ast
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_scanner_file_coverage.py"
RUNNER = ROOT / "scripts" / "verify_ui_all.sh"
FIELD = ROOT / "scripts" / "check_field_contract.py"

PY = sys.executable


def _run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [PY, str(SCRIPT), *args],
        cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=180,
    )


def _load_mod():
    """以模块方式载入尺子，供单元级测试直接调用其内部函数。"""
    import importlib.util

    spec = importlib.util.spec_from_file_location("_sfc_under_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# 一、尺子自己得先被量过（敏感性 / 特异性 / 非空性 / 目标正确）
# ---------------------------------------------------------------------------

class TestTheRulerProvesItself:
    def test_self_check_passes(self):
        p = _run("--self-check")
        assert p.returncode == 0, p.stdout + p.stderr
        assert "尺子自检 通过" in p.stdout

    def test_it_is_sensitive_to_a_missing_dir(self):
        """敏感性：不存在的目录必须被数成 -1（而不是 0）。

        「0 个 .py」与「目录不存在」如果同形，那么把整个目录删掉
        也只会看到「扫了 0 个文件，没有可疑」。
        """
        mod = _load_mod()
        assert mod._count_py(ROOT / "app" / "definitely_no_such_dir_zzz") == -1

    def test_it_is_specific_to_a_real_dir(self):
        """特异性：真实存在的目录必须数出正数。"""
        mod = _load_mod()
        assert mod._count_py(ROOT / "app") > 0

    def test_self_check_catches_a_lowered_floor(self):
        """敏感性（对阈值）：把下限抬到不可能的值，必须报警。

        少了这一侧，「什么都没匹配上」会让上一条特异性假通过。
        """
        mod = _load_mod()
        saved = mod.MIN_FILES
        try:
            mod.MIN_FILES = 10 ** 9
            _entries, problems = mod.collect()
            assert problems, "把下限抬到不可能的值，却没有任何报警"
        finally:
            mod.MIN_FILES = saved

    def test_expected_table_is_keyed_by_real_dirs(self):
        """目标正确：EXPECTED 里的每个键都得指向**真的存在**的目录 + 真的在 SCANNERS 里。

        否则「登记值」会变成一条永远匹配不上的空条目 —— 表里看起来有人管，
        实际上谁都没被量。
        """
        mod = _load_mod()
        names = {n for n, _pat in mod.SCANNERS}
        for (name, rel), expected in mod.EXPECTED.items():
            assert name in names, f"EXPECTED 里的 {name} 不在 SCANNERS 中"
            assert (ROOT / rel).is_dir(), f"EXPECTED 里的目录不存在：{rel}"
            assert isinstance(expected, int) and expected > 0


# ---------------------------------------------------------------------------
# 二、决定性实验：少读一个文件，必须让数字变化
# ---------------------------------------------------------------------------

class TestItCatchesASilentlyDroppedFile:
    def test_counting_is_exact_not_a_floor(self):
        """抓「少读」用的是**精确相等**，不是「≥ 某数」。

        如果写成下限，「少读 1 个」就藏在余量里看不见了 ——
        这正是第 46 轮取证时实测到的：少一个 API 文件，字段读取只从
        251 掉到 246，而下限是 240，**下限根本挡不住**。
        """
        src = SCRIPT.read_text(encoding="utf-8")
        assert "n != exp" in src, "判定必须用 != 精确比较"
        assert re.search(r"MIN_FILES\s*=\s*20\b", src)

    def test_dropping_a_file_is_reported(self, tmp_path):
        """模拟「少读一个文件」：直接调 collect() 的判定逻辑。

        构造一份临时的 EXPECTED（登记值比实际多 1），`collect()` 必须报出来。
        """
        mod = _load_mod()
        saved = dict(mod.EXPECTED)
        try:
            # 挑一个真实条目，把登记值 +1 → 等价于「少读了一个」
            key = ("check_field_contract.py", "app/api")
            assert key in mod.EXPECTED
            mod.EXPECTED[key] = mod.EXPECTED[key] + 1
            _entries, problems = mod.collect()
            joined = "\n".join(problems)
            assert "少读了 1 个" in joined, joined
        finally:
            mod.EXPECTED.clear()
            mod.EXPECTED.update(saved)

    def test_reading_more_than_registered_is_also_reported(self):
        """多读同样要报：扫描范围的变化必须有人过目，不能默默变大。"""
        mod = _load_mod()
        saved = dict(mod.EXPECTED)
        try:
            key = ("check_field_contract.py", "app/api")
            mod.EXPECTED[key] = max(1, mod.EXPECTED[key] - 1)
            _entries, problems = mod.collect()
            assert "多读了" in "\n".join(problems)
        finally:
            mod.EXPECTED.clear()
            mod.EXPECTED.update(saved)


# ---------------------------------------------------------------------------
# 三、「读不出来」不再是静默跳过 —— 在真正出问题的那把尺子上
# ---------------------------------------------------------------------------

class TestTheFieldContractRulerNoLongerSkipsSilently:
    def test_it_no_longer_has_a_bare_continue_on_unreadable_files(self):
        """`except (OSError, UnicodeDecodeError): continue` 这三处必须改掉。

        第 46 轮取证：正是这三处让「移走一个 API 文件」变成完全不可见。
        """
        src = FIELD.read_text(encoding="utf-8")
        bare = re.findall(
            r"except\s*\(\s*OSError\s*,\s*UnicodeDecodeError\s*\)\s*:\s*\n\s*continue",
            src,
        )
        assert not bare, f"还有 {len(bare)} 处「读不出来就 continue」的静默跳过"
        assert "UNREAD_FILES.append" in src
        assert src.count("UNREAD_FILES.append") >= 3

    def test_it_records_an_assertion_and_judges_it(self):
        """光收集不行，要有一条**会判负**的断言。"""
        src = FIELD.read_text(encoding="utf-8")
        assert "读不出来的文件数" in src
        assert "ruler.check(not UNREAD_FILES" in src

    def test_the_floor_counts_the_new_assertion(self):
        """MIN_CHECKS 必须跟着涨，否则严格档会把新断言当「多出来的」。"""
        src = FIELD.read_text(encoding="utf-8")
        m = re.search(r"^MIN_CHECKS\s*=\s*(\d+)", src, re.MULTILINE)
        assert m, "找不到 MIN_CHECKS"
        assert int(m.group(1)) == 4

    def test_normal_run_is_still_green(self):
        """正常运行时，这一条必须是通过的（否则是把守卫写成了一直红）。"""
        p = subprocess.run(
            [PY, str(FIELD)], cwd=str(ROOT), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=300,
        )
        assert p.returncode == 0, p.stdout[-2000:] + p.stderr[-1000:]
        assert "读不出来的文件数（必须为 0）" in p.stdout or "读不出来" in p.stdout


# ---------------------------------------------------------------------------
# 四、它被接进了会判它的那个东西里
# ---------------------------------------------------------------------------

class TestTheRulerIsWiredIntoTheRunner:
    def test_runner_runs_it_and_judges_only_zero(self):
        src = RUNNER.read_text(encoding="utf-8")
        assert "check_scanner_file_coverage.py" in src
        assert '[ "$SFC_RC" -ne 0 ]' in src, "必须只把 rc != 0 判负"
        # 反面：不许出现「只把某个更差的档位判负」
        assert not re.search(r'SFC_RC"\s*-g[et]\s', src)

    def test_runner_requires_its_self_check_line(self):
        src = RUNNER.read_text(encoding="utf-8")
        assert '[ "$SFC_SELF" = "尺子自检 通过" ]' in src

    def test_runner_surfaces_the_count_in_the_summary(self):
        """「少读」的处数要进汇总行，不能只躺在日志里（第 45 轮的教训）。"""
        src = RUNNER.read_text(encoding="utf-8")
        assert "SFC_BAD_N" in src
        assert "scanner_file_coverage(少读/读不到" in src

    def test_runner_still_exits_zero_on_success(self):
        src = RUNNER.read_text(encoding="utf-8")
        assert 'echo "横向验收全部通过"' in src
        assert "exit 0" in src


# ---------------------------------------------------------------------------
# 五、脚本本身得是合法 Python（防止写入时被截断）
# ---------------------------------------------------------------------------

def test_the_script_parses():
    src = SCRIPT.read_text(encoding="utf-8")
    ast.parse(src)  # 语法错就直接抛


def test_the_script_defines_the_two_records():
    src = SCRIPT.read_text(encoding="utf-8")
    assert src.count("ruler.record(") == 2
    assert re.search(r"^MIN_CHECKS\s*=\s*2\b", src, re.MULTILINE)
