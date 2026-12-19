#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""check_ruler_registry.py —— 两处「尺子清单」必须对得上账（H8）。

第 103 轮新增。收尾判据 `final_sweep.HORIZONTAL`（门 C）与浏览器横向验收
`verify_ui_all.sh` 各维护一份尺子清单。两份清单**都靠手抄**，于是漂移是
必然的：本轮取证发现 `verify_ui_async.py` 只在 `final_sweep` 里，浏览器
验收从来没跑过它 —— 这正是「清单少一处，整整一类缺陷静默合入」。

本尺子只回答一个问题：**清单里的每一把尺子，另一处有没有人跑？**
判据允许**声明豁免**，但豁免必须写明理由，且必须是「静态、不需要服务」的：
那类尺子由 CI 的 guards/security/eval/otlp job 跑，不该塞进浏览器验收。

判据：
1. `HORIZONTAL` 里每一把脚本都存在；
2. 每一把要么出现在 `verify_ui_all.sh` 的调用里，要么在 `STATIC_ONLY` 豁免表里；
3. `verify_ui_all.sh` 里调用的每一把 `check_*.py` 都登记在 `HORIZONTAL` 里
   （浏览器专用的 `verify_ui_*.py` 不在此列，它们只属于验收脚本）；
4. 豁免表不许腐烂：每条豁免都必须仍在 `HORIZONTAL`、且确实**没有**被 shell 调用；
5. 两侧清单都非空，且数量不低于本轮实测值。

用法：
    python scripts/check_ruler_registry.py [--self-check]
退出码同共享尺子（0 通过 / 1 有失败 / 2 自检失败 / 3 没量 / 4 无环境 / 5 下限陈旧）。
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts._ui_ruler import Ruler  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
FINAL_SWEEP = ROOT / "scripts" / "final_sweep.py"
UI_ALL = ROOT / "scripts" / "verify_ui_all.sh"

#: 只跑静态检查、不需要起服务的尺子。它们由 CI 的对应 job 跑，**不该**进浏览器验收。
#: 每条都要写明「谁跑它」，否则豁免会变成「没人跑」的遮羞布。
STATIC_ONLY = {
    "check_duplicate_defs.py": "CI guards job（python scripts/check_duplicate_defs.py）",
    "check_doc_env_contract.py": "CI 不含 docs；本地由 final_sweep 门 C 跑",
    "check_secret_scan.py": "CI security job（python scripts/check_secret_scan.py）",
    "check_eval_gate.py": "CI eval job（python scripts/check_eval_gate.py）",
    "check_otlp_export.py": "CI otlp job（python scripts/check_otlp_export.py）",
    # 第 114 轮（W11）三把「声明了但没被消费」尺子：纯 AST/静态，起服务无意义，
    # 浏览器验收里没有它们要验证的页面；本地由 final_sweep 门 C + CI guards job 跑。
    "check_request_field_consumption.py": "CI guards job + 本地 final_sweep 门 C",
    "check_enum_branch_coverage.py": "CI guards job + 本地 final_sweep 门 C",
    "check_unwired_modules.py": "CI guards job + 本地 final_sweep 门 C",
    # 第 115 轮：文档路径/行号对账。纯文件读，起服务无意义，浏览器验收也没有「文档页」。
    # **不进 CI**：docs/ 与 .iteration-refinement/ 都是 gitignore 的私有材料，
    # 干净克隆里根本没有这些文件，CI 跑它只会得到「扫描范围塌了」的假红。
    "check_doc_file_references.py": "本地 final_sweep 门 C（私有文档，CI 无 docs/）",
    # 第 116 轮（D24）：符号级死码尺子。纯 AST，起服务无意义；浏览器验收没有「谁调了这个方法」这回事。
    "check_unwired_symbols.py": "CI guards job + 本地 final_sweep 门 C",
}

#: 实测值（先量后设）：HORIZONTAL 21 条（16 把旧尺 + W11 三把 + 第 115 轮文档尺子 + 第 116 轮符号尺子）；
#: shell 侧 29 个脚本引用。
MIN_HORIZONTAL = 21
MIN_SHELL_SCRIPTS = 29
MIN_CHECKS = 6


def horizontal_scripts(path: Path = FINAL_SWEEP) -> list[str]:
    """读 `final_sweep.HORIZONTAL` 的脚本名（只认模块级字面量列表）。"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        if not (isinstance(node, ast.Assign) and len(node.targets) == 1):
            continue
        target = node.targets[0]
        if not (isinstance(target, ast.Name) and target.id == "HORIZONTAL"):
            continue
        if not isinstance(node.value, ast.List):
            raise AssertionError("final_sweep.HORIZONTAL 不是列表字面量 —— 本尺子读不出来")
        names = []
        for elt in node.value.elts:
            if not (isinstance(elt, ast.Tuple) and elt.elts):
                raise AssertionError("HORIZONTAL 的元素不是 (脚本名, 是否需要服务) 元组")
            first = elt.elts[0]
            if not (isinstance(first, ast.Constant) and isinstance(first.value, str)):
                raise AssertionError("HORIZONTAL 的元素里没有字面量脚本名")
            names.append(first.value)
        return names
    raise AssertionError("final_sweep.py 里找不到模块级 HORIZONTAL")


def shell_scripts(path: Path = UI_ALL) -> set[str]:
    """`verify_ui_all.sh` 代码里调用到的 `scripts/*.py`（整行注释先剥掉）。"""
    code = "\n".join(line.split("#", 1)[0] for line in path.read_text(encoding="utf-8").splitlines())
    names = set(re.findall(r"scripts/([A-Za-z0-9_]+\.py)", code))
    return {n for n in names if not n.startswith("_")}


def missing_from_shell(horizontal, shell, static_only) -> list[str]:
    """在 `HORIZONTAL` 里，却既没被 shell 调用、也没被声明豁免的尺子。"""
    return sorted(set(horizontal) - set(shell) - set(static_only))


def shell_checks_missing_from_horizontal(horizontal, shell) -> list[str]:
    """`verify_ui_all.sh` 里跑的 `check_*.py`，却没登记进 `HORIZONTAL`。"""
    return sorted(n for n in shell if n.startswith("check_") and n not in set(horizontal))


def stale_exemptions(horizontal, shell, static_only) -> list[str]:
    """豁免表里「已经不成立」的条目：脚本没了、不在 HORIZONTAL、或已经被 shell 跑了。"""
    bad = []
    for name in sorted(static_only):
        if name not in set(horizontal):
            bad.append(f"{name}（不在 HORIZONTAL）")
        elif name in shell:
            bad.append(f"{name}（shell 已调用，豁免过期）")
        elif not (ROOT / "scripts" / name).exists():
            bad.append(f"{name}（脚本不存在）")
    return bad


def self_check() -> list[str]:
    """三侧：敏感性（漏跑能抓）/ 特异性（齐了不红）/ 豁免不腐烂。"""
    problems = []
    demo = ["check_a.py", "check_b.py", "verify_c.py"]

    if missing_from_shell(demo, {"check_a.py", "verify_c.py"}, set()) != ["check_b.py"]:
        problems.append("敏感性失败：shell 漏跑的 check_b.py 没被报出来")
    if missing_from_shell(demo, {"check_a.py", "check_b.py", "verify_c.py"}, set()):
        problems.append("特异性失败：清单全齐时仍报了漏跑")
    if missing_from_shell(demo, {"check_a.py", "verify_c.py"}, {"check_b.py"}):
        problems.append("豁免失效：声明豁免后仍报漏跑")
    if shell_checks_missing_from_horizontal(["check_a.py"], {"check_a.py", "check_ghost.py", "verify_x.py"}) != [
        "check_ghost.py"
    ]:
        problems.append("敏感性失败：shell 多出的 check_ghost.py 没被报出来")
    if not stale_exemptions(["check_a.py"], {"check_a.py"}, {"check_a.py"}):
        problems.append("敏感性失败：已被 shell 调用的豁免没被判过期")
    return problems


def main() -> int:
    problems = self_check()
    if problems:
        print("尺子自检失败（这次的数字不可采信）：")
        for p in problems:
            print(f"  · {p}")
        return 2
    if "--self-check" in sys.argv:
        print("尺子自检 通过 · 敏感性 / 特异性 / 豁免不腐烂 都成立")
        return 0

    ruler = Ruler("ruler_registry", MIN_CHECKS)
    names = horizontal_scripts()
    shell = shell_scripts()

    missing_files = sorted(n for n in names if not (ROOT / "scripts" / n).exists())
    not_run = missing_from_shell(names, shell, STATIC_ONLY)
    extra_checks = shell_checks_missing_from_horizontal(names, shell)
    stale = stale_exemptions(names, shell, STATIC_ONLY)

    print(
        f"扫描范围：HORIZONTAL {len(names)} 把 · verify_ui_all.sh 调用 {len(shell)} 个脚本 · "
        f"静态豁免 {len(STATIC_ONLY)} 条"
    )
    print()

    ruler.check(
        len(names) >= MIN_HORIZONTAL, "HORIZONTAL 尺子条数（非空性）", f"{len(names)} 条（下限 {MIN_HORIZONTAL}）"
    )
    ruler.check(
        len(shell) >= MIN_SHELL_SCRIPTS,
        "verify_ui_all.sh 调用的脚本数（非空性）",
        f"{len(shell)} 个（下限 {MIN_SHELL_SCRIPTS}）",
    )
    ruler.check(
        not missing_files,
        "HORIZONTAL 指向不存在的脚本（必须为 0）",
        f"{len(missing_files)} 个" + (f"：{missing_files}" if missing_files else ""),
    )
    ruler.check(
        not not_run,
        "HORIZONTAL 有、但另一处没人跑且未豁免（必须为 0）",
        f"{len(not_run)} 个" + (f"：{not_run}" if not_run else ""),
    )
    ruler.check(
        not extra_checks,
        "shell 跑了 check_*、却没进 HORIZONTAL（必须为 0）",
        f"{len(extra_checks)} 个" + (f"：{extra_checks}" if extra_checks else ""),
    )
    ruler.check(not stale, "豁免表里的过期条目（必须为 0）", f"{len(stale)} 个" + (f"：{stale}" if stale else ""))

    if not not_run and not extra_checks:
        print("  两处清单对账一致；静态豁免均有明确 runner 与理由")
    return ruler.finish()


#: 命令行面（第 128 轮 W66）：拼错的开关必须当场报错，不能静默跑全量。
_ARGS = {"prog": "check_ruler_registry.py", "summary": "尺子清单对账（final_sweep.HORIZONTAL 与 verify_ui_all.sh）", "flags": ("--self-check",), "positional": 0}


if __name__ == "__main__":
    from _cli_guard import guard

    _rc = guard(sys.argv[1:], **_ARGS)
    if _rc is not None:
        sys.exit(_rc)
    sys.exit(main())
