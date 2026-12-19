"""第 107 轮（H7）：生成式变异工具必须「只改一处、改完能还原、结果不混淆」。

## 为什么单独守这个工具

它会在**原文件上就地改写**再跑测试。如果出现以下任一情况，报告就是假的：

* 一次改了多处（存活/抓住无法归因到报告那一行）；
* 还原失败（把仓库留在变异状态）；
* `pytest rc=5（没收集到测试）` 被当成「抓住」（分母被污染）。

这里用临时模块 + 假 subprocess 验证这三点，不依赖任何真实测试。
"""

from __future__ import annotations

import ast
import difflib
import importlib.util
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "mutation_lab.py"

SAMPLE = """\
def f(x):
    if x < 3 and x is not None:
        return True
    return False
"""


def _load():
    spec = importlib.util.spec_from_file_location("mutation_lab", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    # 必须先进 sys.modules：脚本用了 `from __future__ import annotations`，
    # dataclasses 会按 `cls.__module__` 回去查这个模块，查不到就当场 AttributeError。
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _module_file(tmp_path: Path) -> Path:
    path = tmp_path / "sample_mod.py"
    path.write_text(SAMPLE, encoding="utf-8")
    return path


class TestMutantsAreSinglePointAndValid:
    def test_all_three_operators_are_generated(self, tmp_path):
        mod = _load()
        mutants = mod.generate_mutants(_module_file(tmp_path), "tests/fake.py", limit=None)
        ops = {m.op for m in mutants}
        assert {"compare-invert", "bool-flip", "boundary-pm1"} <= ops, ops

        inverted = {(m.old, m.new) for m in mutants if m.op == "compare-invert"}
        assert ("<", ">=") in inverted
        assert ("is not", "is") in inverted

        shifted = {(m.old, m.new) for m in mutants if m.op == "boundary-pm1"}
        assert ("3", "2") in shifted and ("3", "4") in shifted

        flipped = {(m.old, m.new) for m in mutants if m.op == "bool-flip"}
        assert ("True", "False") in flipped and ("False", "True") in flipped

    def test_each_mutant_compiles_and_changes_only_its_own_operator(self, tmp_path):
        mod = _load()
        path = _module_file(tmp_path)
        original = ast.dump(ast.parse(SAMPLE))
        for mutant in mod.generate_mutants(path, "tests/fake.py", limit=None):
            tree = ast.parse(mutant.source)
            dumped = ast.dump(tree)
            assert dumped != original, f"{mutant.op} 没有改变语法树"
            # 单点：AST 转储的差异恰好是一个 replace/insert 块。
            # 多点变异（例如把所有 `<` 都换了）会产出多个块。
            diff_blocks = [
                tag
                for tag, _i1, _i2, _j1, _j2 in difflib.SequenceMatcher(None, original, dumped).get_opcodes()
                if tag != "equal"
            ]
            assert len(diff_blocks) == 1, f"{mutant.op}@{mutant.line} 改了不止一处：{diff_blocks}"

    def test_limit_is_respected(self, tmp_path):
        mod = _load()
        mutants = mod.generate_mutants(_module_file(tmp_path), "tests/fake.py", limit=2)
        assert len(mutants) == 2

    def test_empty_module_is_not_measured_not_clean(self, tmp_path):
        mod = _load()
        path = tmp_path / "empty.py"
        path.write_text("x = 1\n", encoding="utf-8")
        assert mod.generate_mutants(path, "tests/fake.py", limit=None) == []


class TestRunningMutantsNeverLeavesTheRepoDirty:
    def _fake_run(self, monkeypatch, mod, returncode=None, timeout=False):
        def fake(*args, **kwargs):
            if timeout:
                raise subprocess.TimeoutExpired(cmd=args[0], timeout=1)
            return subprocess.CompletedProcess(args=args[0], returncode=returncode, stdout="", stderr="")

        monkeypatch.setattr(mod.subprocess, "run", fake)

    def test_survived_is_rc_zero(self, tmp_path, monkeypatch):
        mod = _load()
        path = _module_file(tmp_path)
        before = path.read_bytes()
        mutant = mod.generate_mutants(path, "tests/fake.py", limit=1)[0]
        self._fake_run(monkeypatch, mod, returncode=0)
        assert mod._run_mutant(path, mutant) == "survived"
        assert path.read_bytes() == before, "跑完没有还原原文件"

    def test_failed_test_is_killed(self, tmp_path, monkeypatch):
        mod = _load()
        path = _module_file(tmp_path)
        mutant = mod.generate_mutants(path, "tests/fake.py", limit=1)[0]
        self._fake_run(monkeypatch, mod, returncode=1)
        assert mod._run_mutant(path, mutant) == "killed"

    def test_no_tests_collected_is_not_measured(self, tmp_path, monkeypatch):
        mod = _load()
        path = _module_file(tmp_path)
        mutant = mod.generate_mutants(path, "tests/fake.py", limit=1)[0]
        self._fake_run(monkeypatch, mod, returncode=5)
        assert mod._run_mutant(path, mutant) == "not-measured"

    def test_timeout_is_not_measured_and_restores(self, tmp_path, monkeypatch):
        mod = _load()
        path = _module_file(tmp_path)
        before = path.read_bytes()
        mutant = mod.generate_mutants(path, "tests/fake.py", limit=1)[0]
        self._fake_run(monkeypatch, mod, timeout=True)
        assert mod._run_mutant(path, mutant) == "not-measured"
        assert path.read_bytes() == before
