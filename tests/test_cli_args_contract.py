"""命令行参数面的守卫（第 128 轮 W66）。

**要守的缺陷**：这些脚本原先只认自己关心的那个开关，**其余参数一律静默忽略**。
第 128 轮取证（``--self-chek`` 拼错）：

    $ python scripts/check_duplicate_defs.py --self-chek
    重复定义普查：JS 顶层定义 744 个 · Python 模块 287 个
    尺子判定：通过          ← rc=0，拼错的人拿到了绿读数

同一轮还查出一处**会真删数据**的：``scripts/cleanup_data.py`` 的
``DRY_RUN = "--dry-run" in sys.argv`` —— 写成 ``--dryrun`` 就被静默忽略，
想预览的人得到的是真删除。

修法（``scripts/_cli_guard.py``）：未知参数与多余的位置参数一律退出 2，
``--help`` 打印用法退 0。本文件守五件事：

1. ``validate`` / ``guard`` 的语义（含「拼错的开关不会被当成位置参数」）；
2. **端到端**：真的起一个子进程，退出码要落到 shell 上；
3. **每把脚本都接了这道门**，且 ``_ARGS`` 与登记表逐字一致（防止悄悄改回宽松）；
4. **没有新脚本再静默忽略参数**（读 ``sys.argv`` 的脚本必须出现在登记表里）；
5. ``cleanup_data`` 的 ``--dry-run`` 两处字面量必须一致（破坏性路径单独钉）。
"""

from __future__ import annotations

import ast
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
GUARD_SRC = SCRIPTS / "_cli_guard.py"

#: 登记表：脚本 → (允许的开关, 位置参数个数)。
#: **改这份表就是改契约**：新增脚本要登记，改参数面要在同一轮改这里。
EXPECTED: dict[str, tuple[tuple[str, ...], int]] = {
    # 门 C 尺子（--self-check 一族）
    "check_clipped_content.py": ((), 1),
    "check_list_contract.py": (("--self-check",), 1),
    "check_field_contract.py": (("--self-check",), 0),
    "check_static_guard_teeth.py": (("--self-check",), 0),
    "check_scanner_file_coverage.py": (("--self-check",), 0),
    "check_guard_targets_exist.py": (("--self-check",), 0),
    "check_table_ui.py": (("--self-check",), 0),
    "check_duplicate_defs.py": (("--self-check",), 0),
    "check_secret_scan.py": (("--self-check",), 0),
    "check_eval_gate.py": (("--self-check",), 0),
    "check_otlp_export.py": (("--self-check",), 0),
    "check_ruler_registry.py": (("--self-check",), 0),
    "check_history_secrets.py": (("--self-check",), 0),
    "check_doc_env_contract.py": ((), 0),
    "verify_db_sources.py": ((), 0),
    # 门 D 浏览器尺子（位置参数 BASE 一族）
    "verify_ui_agents.py": ((), 1),
    "verify_ui_async.py": ((), 1),
    "verify_ui_content.py": ((), 1),
    "verify_ui_editor.py": ((), 1),
    "verify_ui_models.py": ((), 1),
    "verify_ui_ppt.py": ((), 1),
    "verify_ui_tracing.py": ((), 1),
    "verify_ui_workflow.py": ((), 1),
    "verify_ui_walk.py": (("--self-check",), 1),
    # 这一族原先只读 `AF_BASE`，`verify_ui_all.sh` 传进来的位置参数被**静默忽略**
    # （今天两边值相同所以看不出问题）。第 128 轮统一成「位置参数优先，其次 AF_BASE」。
    "verify_ui_admin.py": ((), 1),
    "verify_ui_deeplink.py": ((), 1),
    "verify_ui_evaluation.py": ((), 1),
    "verify_ui_formats.py": ((), 1),
    "verify_ui_iq.py": ((), 1),
    "verify_ui_kb_refresh.py": ((), 1),
    "verify_ui_narrow.py": ((), 1),
    "verify_ui_reflection.py": ((), 1),
    # 工具脚本
    "cleanup_data.py": (("--dry-run",), 0),
    "apply_patch.py": ((), 1),
    "_module_graph.py": (("--self-check", "--summary"), 0),
    "_ui_ruler.py": (("--self-check",), 0),
}

#: 第 123 轮 W64/W65 已经自己做了严格校验的脚本（判据在各自文件里，本表只管其余）。
#: 新增脚本**不许**往这里塞 —— 应该接 `_cli_guard`（本表之外的名单会被下面的
#: 「没有新脚本再静默忽略参数」钉住）。
ALREADY_STRICT = {
    "check_doc_file_references.py",
    "check_enum_branch_coverage.py",
    "check_request_field_consumption.py",
    "check_ui_ruler_contract.py",
    "check_unwired_modules.py",
    "check_unwired_symbols.py",
    "check_guards_mutation.py",
    "final_sweep.py",
}


def _load_guard():
    spec = importlib.util.spec_from_file_location("_af_cli_guard", GUARD_SRC)
    assert spec and spec.loader, f"无法加载 {GUARD_SRC}"
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def cli_guard():
    return _load_guard()


def _argv_reads(path: Path) -> bool:
    """源码里是否真的读了 ``sys.argv``（AST 判据；注释/docstring 里的不算）。"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and node.attr == "argv"
            and isinstance(node.value, ast.Name)
            and node.value.id == "sys"
        ):
            return True
    return False


def _args_literal(path: Path) -> dict:
    """取出模块顶层的 ``_ARGS = {...}`` 字面量。"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "_ARGS" for t in node.targets
        ):
            return ast.literal_eval(node.value)
    raise AssertionError(f"{path.name} 没有顶层的 `_ARGS = {{...}}`，命令行面没有登记")


def _main_block(path: Path) -> ast.If:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.If) and ast.unparse(node.test) == "__name__ == '__main__'":
            return node
    raise AssertionError(f"{path.name} 没有 `if __name__ == \"__main__\":` 块")


def _guard_call_index(block: ast.If) -> int:
    for i, stmt in enumerate(block.body):
        for node in ast.walk(stmt):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "guard"
            ):
                return i
    return -1


_EXIT_CALLS = {"require_service", "mark_no_env"}


def _module_level_nodes(node: ast.AST):
    """遍历模块级语句里的节点，但不进函数/类体（函数里的 ``sys.exit`` 不算提前退出）。"""
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        stack.extend(ast.iter_child_nodes(current))


def _is_exit_call(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Attribute):
        if func.attr in _EXIT_CALLS:
            return True
        return (
            func.attr == "exit"
            and isinstance(func.value, ast.Name)
            and func.value.id == "sys"
        )
    return isinstance(func, ast.Name) and func.id in _EXIT_CALLS


def _exits_before_guard(source: str, name: str = "<probe>") -> list[int]:
    """模块级「无浏览器 / 服务未就绪」退出排在参数门之前的行号。

    第 128 轮查出的第二类缺陷：门本身接上了，但接在 ``require_service(...)`` 之后 ——
    服务没起时 ``--help`` 和拼错的开关先撞上退出码 4，把「参数错了」伪装成「没量成」。
    """
    tree = ast.parse(source)
    guard_at = -1
    for i, node in enumerate(tree.body):
        if isinstance(node, ast.If) and ast.unparse(node.test) == "__name__ == '__main__'":
            if _guard_call_index(node) >= 0:
                guard_at = i
                break
    if guard_at < 0:
        return []
    bad = []
    for stmt in tree.body[:guard_at]:
        for sub in _module_level_nodes(stmt):
            if _is_exit_call(sub):
                bad.append(getattr(sub, "lineno", 0))
                break
    return bad


def _first_call_index(block: ast.If, names: set[str]) -> int:
    for i, stmt in enumerate(block.body):
        for node in ast.walk(stmt):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in names:
                return i
    return -1


# --------------------------------------------------------------------------
# 1. 判据本身
# --------------------------------------------------------------------------


class TestValidate:
    def test_an_unknown_flag_is_rejected(self, cli_guard):
        problem = cli_guard.validate(["--self-chek"], flags=("--self-check",))
        assert problem and "--self-chek" in problem

    def test_a_mistyped_flag_is_not_mistaken_for_a_positional(self, cli_guard):
        """``--self-check=1`` 与 ``--self-chek`` 都以 ``-`` 开头 —— 不许落到位置参数里。"""
        assert cli_guard.validate(["--self-check=1"], flags=("--self-check",)) is not None

    def test_a_declared_flag_is_accepted(self, cli_guard):
        assert cli_guard.validate(["--self-check"], flags=("--self-check",)) is None

    def test_the_declared_number_of_positionals_is_accepted(self, cli_guard):
        assert cli_guard.validate(["http://127.0.0.1:8123"], positional=1) is None
        assert cli_guard.validate(["http://127.0.0.1:8123", "--self-check"], flags=("--self-check",), positional=1) is None

    def test_a_second_positional_argument_is_rejected(self, cli_guard):
        problem = cli_guard.validate(["a", "b"], positional=1)
        assert problem and "b" in problem

    def test_a_positional_is_rejected_where_none_is_declared(self, cli_guard):
        assert cli_guard.validate(["stray"]) is not None

    def test_help_is_never_an_unknown_argument(self, cli_guard):
        assert cli_guard.validate(["--help"]) is None
        assert cli_guard.validate(["-h"]) is None

    def test_guard_returns_none_only_when_the_invocation_is_valid(self, cli_guard, capsys):
        assert cli_guard.guard(["--self-check"], "x.py", "说明", flags=("--self-check",)) is None
        assert capsys.readouterr().out == ""

    def test_guard_exits_two_on_an_unknown_flag(self, cli_guard, capsys):
        rc = cli_guard.guard(["--nope"], "x.py", "说明")
        out = capsys.readouterr().out
        assert rc == 2
        assert "参数错误" in out and "--nope" in out
        assert "用法：python scripts/x.py" in out

    def test_guard_exits_zero_for_help_and_shows_the_declared_surface(self, cli_guard, capsys):
        rc = cli_guard.guard(["--help"], "x.py", "说明", flags=("--self-check",), positional=1)
        out = capsys.readouterr().out
        assert rc == 0
        assert "--self-check" in out and "[BASE]" in out


class TestEndToEnd:
    """真的起子进程：退出码必须是 shell 能看见的那一个。"""

    def _script(self, tmp_path: Path) -> Path:
        path = tmp_path / "probe.py"
        path.write_text(
            "import sys\n"
            f"sys.path.insert(0, {str(SCRIPTS)!r})\n"
            "from _cli_guard import guard\n"
            "\n"
            '_ARGS = {"prog": "probe.py", "summary": "探针", "flags": ("--self-check",), "positional": 0}\n'
            "\n"
            'if __name__ == "__main__":\n'
            "    _rc = guard(sys.argv[1:], **_ARGS)\n"
            "    if _rc is not None:\n"
            "        sys.exit(_rc)\n"
            '    print("RAN")\n',
            encoding="utf-8",
        )
        return path

    def _run(self, path: Path, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(path), *args],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=120,
            encoding="utf-8",
            errors="replace",
        )

    def test_a_mistyped_flag_reaches_the_shell_as_two(self, tmp_path):
        proc = self._run(self._script(tmp_path), "--self-chek")
        out = (proc.stdout or "") + (proc.stderr or "")
        assert proc.returncode == 2, out[-400:]
        assert "参数错误" in out
        assert "RAN" not in out, "参数错误之后仍然跑完了主路径"

    def test_help_reaches_the_shell_as_zero(self, tmp_path):
        proc = self._run(self._script(tmp_path), "--help")
        assert proc.returncode == 0, (proc.stdout or "") + (proc.stderr or "")
        assert "用法" in proc.stdout
        assert "RAN" not in proc.stdout

    def test_a_valid_invocation_still_runs(self, tmp_path):
        proc = self._run(self._script(tmp_path), "--self-check")
        assert proc.returncode == 0, (proc.stdout or "") + (proc.stderr or "")
        assert "RAN" in proc.stdout

    def test_the_usage_text_survives_a_non_utf8_locale(self, tmp_path):
        """第 144 轮（W75 残项）：用法说明是给**另一个进程**读的，编码不能跟着本机 locale 走。

        现场造条件（`PYTHONIOENCODING=gbk` + `PYTHONUTF8=0`），再按 UTF-8 **严格**解码。
        不钉住时本机 gbk 下的字节按 UTF-8 解不开 —— 这不是「断言挑字符」，
        而是「父进程能不能读出子进程说的话」。
        """
        proc = subprocess.run(
            [sys.executable, str(self._script(tmp_path)), "--self-chek"],
            cwd=str(ROOT),
            capture_output=True,
            env={**os.environ, "PYTHONIOENCODING": "gbk", "PYTHONUTF8": "0"},
            timeout=120,
        )
        assert proc.returncode == 2, proc.stdout[-400:]
        try:
            text = proc.stdout.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise AssertionError(
                f"`_cli_guard.guard()` 在 gbk 环境下没有把 stdout 钉到 UTF-8（{exc}）"
            ) from exc
        assert "参数错误" in text and "用法" in text, text[-400:]


# --------------------------------------------------------------------------
# 2. 每把脚本都接了这道门
# --------------------------------------------------------------------------


@pytest.mark.parametrize("script", sorted(EXPECTED), ids=sorted(EXPECTED))
def test_each_script_declares_and_calls_the_guard(script):
    path = SCRIPTS / script
    assert path.exists(), f"登记表里的 {script} 已不存在（清单腐烂）"
    flags, positional = EXPECTED[script]

    declared = _args_literal(path)
    assert declared.get("prog") == script, f"{script} 的 _ARGS.prog 与文件名不一致"
    assert declared.get("summary"), f"{script} 的 _ARGS 没有说明"
    assert tuple(declared.get("flags", ())) == flags, (
        f"{script} 的 _ARGS.flags 与登记表不一致：{declared.get('flags')} ≠ {flags}"
    )
    assert declared.get("positional") == positional, (
        f"{script} 的 _ARGS.positional 与登记表不一致：{declared.get('positional')} ≠ {positional}"
    )

    block = _main_block(path)
    idx = _guard_call_index(block)
    assert idx >= 0, f"{script} 的 __main__ 块没有调用 guard —— 参数面又成了摆设"
    main_idx = _first_call_index(block, {"main", "self_check"})
    assert main_idx == -1 or idx < main_idx, (
        f"{script} 先跑了主路径 / 自检才校验参数 —— 拼错的开关仍会跑完全量"
    )


@pytest.mark.parametrize("script", sorted(EXPECTED))
def test_no_early_exit_runs_before_the_guard(script):
    """「无浏览器 / 服务未就绪」的退出码 4 不许抢在参数门前面。

    第 128 轮复查 ``--help`` 时抓到：``verify_ui_formats`` / ``verify_ui_deeplink``
    的 guard 写在文件底部的 ``__main__`` 块里，而模块级的 ``require_service(...)``
    早就把 ``--help`` 送进了退出码 4 —— 参数门「接上了」却基本没生效。
    """
    path = SCRIPTS / script
    lines = _exits_before_guard(path.read_text(encoding="utf-8"), script)
    assert not lines, (
        f"{script} 第 {lines} 行的提前退出早于参数门 —— 拼错的开关会拿到退出码 4"
        "（伪装成「没量成」），而不是 2"
    )


def test_the_early_exit_check_has_teeth():
    good = (
        "import sys\n"
        "if __name__ == '__main__':\n"
        "    from _cli_guard import guard\n"
        "    _rc = guard(sys.argv[1:])\n"
        "    if _rc is not None:\n"
        "        sys.exit(_rc)\n"
        "require_service(ruler, base)\n"
    )
    bad = (
        "import sys\n"
        "require_service(ruler, base)\n"
        "if __name__ == '__main__':\n"
        "    from _cli_guard import guard\n"
        "    _rc = guard(sys.argv[1:])\n"
        "    if _rc is not None:\n"
        "        sys.exit(_rc)\n"
    )
    assert _exits_before_guard(good, "good.py") == []
    assert _exits_before_guard(bad, "bad.py") == [2]


def test_no_new_script_silently_ignores_its_arguments():
    """任何读 ``sys.argv`` 的脚本，都必须在登记表或「已严格」名单里。

    这一条防的是**新增脚本**：库里再出现一把自造参数面的尺子，它会被点名，
    而不是等下一轮有人拿 ``--self-chek`` 换回一个绿读数才发现。
    """
    silent = []
    for path in sorted(SCRIPTS.glob("*.py")):
        if path.name in EXPECTED or path.name in ALREADY_STRICT:
            continue
        if _argv_reads(path):
            silent.append(path.name)
    assert not silent, (
        "这些脚本读 sys.argv 却没有接参数门（也没有在 ALREADY_STRICT 里登记理由）："
        + "、".join(silent)
    )


def test_the_strict_list_has_no_rot():
    for name in ALREADY_STRICT:
        assert (SCRIPTS / name).exists(), f"ALREADY_STRICT 里的 {name} 已不存在"
    for name in ALREADY_STRICT:
        assert name not in EXPECTED, f"{name} 同时出现在两份名单里"


# --------------------------------------------------------------------------
# 3. 破坏性脚本单独钉：--dry-run 的两处字面量必须一致
# --------------------------------------------------------------------------


class TestCleanupDataCannotSilentlyDelete:
    """``cleanup_data.py`` 会真删数据：``--dryrun`` 拼错必须当场报错。

    只钉 guard 的登记还不够 —— ``DRY_RUN = "--dry-run" in sys.argv`` 这一行
    如果换成 ``--dryrun``，guard 放行 ``--dry-run`` 而 ``DRY_RUN`` 恒假，
    想预览的人就会得到一次**真删除**。两处字面量必须是同一个。
    """

    SRC = SCRIPTS / "cleanup_data.py"

    def test_the_guard_accepts_exactly_the_flag_the_script_honors(self):
        flags, _ = EXPECTED["cleanup_data.py"]
        assert "--dry-run" in flags
        src = self.SRC.read_text(encoding="utf-8")
        line = next(
            (ln for ln in src.splitlines() if ln.startswith("DRY_RUN")),
            "",
        )
        assert "--dry-run" in line and "sys.argv" in line, (
            f"DRY_RUN 的判据与 guard 不一致（实际：{line!r}）—— 预览模式可能悄悄失效"
        )

    def test_a_typo_cannot_reach_main(self):
        """静态：guard 的调用必须排在 `main()` 之前（本脚本没有 __main__ 之外的挡板）。"""
        block = _main_block(self.SRC)
        idx = _guard_call_index(block)
        assert idx >= 0
        main_idx = _first_call_index(block, {"main"})
        assert main_idx > idx, "cleanup_data 先删数据才校验参数"
