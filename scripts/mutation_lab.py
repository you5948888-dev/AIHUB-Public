#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""mutation_lab.py —— 生成式变异检验：让「测试够不够硬」有个可算的存活率（第 107 轮，H7）。

## 与 `check_guards_mutation.py` 的分工（两者不互相替代）

* `check_guards_mutation.py` 是**手写锚点**：每条变异都钉在一条具体断言上，
  跑的是「这条守卫还在不在」。它是**门 B**，必须全抓。
* 本脚本是**生成式**：对一个模块做 AST 批量变异（比较符反转 / 布尔常量翻转 /
  边界 ±1），跑该模块的测试子集，统计 **存活率 + 存活清单**。
  它不进门 B，也不替换任何手写锚点 —— 手写锚点守的是「已知的坑」，
  生成式变异找的是「还没想到的坑」。

## 为什么用 `ast.unparse` 而不是字符串替换

生成式变异要改的是**语法结构**（`<` → `>=`、`True` → `False`），
字符串替换会误伤注释与字符串字面量，而本项目的历史教训（第 45/47 轮）
正是「把说明文字当成代码」。AST 只认真实的语法节点。

## 存活 ≠ 缺陷

等价变异（例如把 `a <= b` 改成 `a < b`，而测试只覆盖严格小于）会存活，
这是**测试缺口**还是**等价**，必须逐条裁定。报告里两种都列，不自动宣布「有 bug」。

## 安全边界

* 每个变异体都在**原文件就地写入**、在 `finally` 里按字节还原，并校验 sha256；
* 一次只跑一个变异体（不并行），避免「A 的变异被 B 的测试抓到」的假象；
* 超时 / 无测试收集 / pytest 自己崩 => **没量成**，不计入存活率分母。

用法：
    python scripts/mutation_lab.py                       # 默认 5 个核心模块
    python scripts/mutation_lab.py --limit 20            # 每个模块最多 20 个变异体
    python scripts/mutation_lab.py --module app/core/cache.py --selector tests/test_core_cache.py
退出码：0 完成 / 1 有存活（报告已写）/ 2 参数错误 / 3 没量成 / 4 环境不可用。
"""

from __future__ import annotations

import argparse
import ast
import copy
import hashlib
import json
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPORT_JSON = ROOT / "logs" / "mutation-lab.json"
REPORT_MD = ROOT / "logs" / "mutation-lab.md"

#: 默认目标：核心且测试较快的 5 个模块（3–5 个核心模块的报告口径）。
#: selector 是该模块的**定点测试**：生成式变异跑全量 pytest 会把一次检验拖成几小时。
#:
#: 第 115 轮换过一次血：原来 5 条里有 4 条（``core/security``、
#: ``retrieval/context_compression``、``workflows/engine``、``scheduler``）
#: 指的是「界面有、链路没有」的那一代死码 —— 模块删掉之后，
#: 「默认目标」会直接指向不存在的文件，报告变成「一个都跑不了」。
#: 现在这 5 条全是**在生产链路上**的：缓存工厂、鉴权中间件、限流中间件、
#: 检索压缩器（``advanced_retriever`` 里那一份，不是被删的简版）、LangGraph 引擎。
#: 第 129 轮把「限流器」那一行从 ``app/enterprise/rate_limiter.py``（零调用方的
#: 第二实现，已删）换成 ``app/middleware/rate_limit.py`` —— 真正挡请求的那套。
DEFAULT_TARGETS: tuple[tuple[str, str], ...] = (
    ("app/core/cache.py", "tests/test_core_cache.py"),
    ("app/middleware/auth.py", "tests/test_auth.py"),
    ("app/middleware/rate_limit.py", "tests/test_rate_limit.py"),
    ("app/retrieval/advanced_retriever.py", "tests/test_retrieval.py"),
    ("app/workflows/langgraph_engine.py", "tests/test_workflow_versions.py"),
)

#: 单条变异的 pytest 超时（秒）。超时 = 没量成，不是「活下来了」。
MUTANT_TIMEOUT = 240

_OP_INVERSE = {
    ast.Eq: ast.NotEq,
    ast.NotEq: ast.Eq,
    ast.Lt: ast.GtE,
    ast.LtE: ast.Gt,
    ast.Gt: ast.LtE,
    ast.GtE: ast.Lt,
    ast.Is: ast.IsNot,
    ast.IsNot: ast.Is,
    ast.In: ast.NotIn,
    ast.NotIn: ast.In,
}


@dataclass(frozen=True)
class Mutant:
    module: str
    line: int
    op: str
    old: str
    new: str
    source: str
    selector: str


def _op_name(op: ast.AST) -> str:
    return {
        ast.Eq: "==",
        ast.NotEq: "!=",
        ast.Lt: "<",
        ast.LtE: "<=",
        ast.Gt: ">",
        ast.GtE: ">=",
        ast.Is: "is",
        ast.IsNot: "is not",
        ast.In: "in",
        ast.NotIn: "not in",
    }.get(type(op), type(op).__name__)


def _new_tree_with(source: str, transform) -> str:
    tree = ast.parse(source)
    transform(tree)
    ast.fix_missing_locations(tree)
    return ast.unparse(tree) + "\n"


def generate_mutants(module_path: Path, selector: str, limit: int | None = None) -> list[Mutant]:
    """生成变异体清单（确定性顺序：按行号，再按算子名）。"""
    source = module_path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    try:
        rel = str(module_path.resolve().relative_to(ROOT)).replace("\\", "/")
    except ValueError:
        # 自检/测试里的临时模块在仓库外；报告只需要一个可读标识，不必是仓库相对路径。
        rel = module_path.name
    found: list[tuple[int, str, str, str, str]] = []  # line, op, old, new, mutant_source

    def add(line: int, op: str, old: str, new: str, transform) -> None:
        found.append((line, op, old, new, _new_tree_with(source, transform)))

    def targeted(kind, line: int, col: int, apply):
        """只改**一个**节点：按 (类型, lineno, col_offset) 定位。

        `ast.walk` 顺序不保证，且同一个文件里可能有多个 `True`/多个 `<`；
        按值改会把整份文件里同值的节点一起改掉，产出的是**多点变异**，
        存活/抓住都无法归因到报告里那一行。
        """

        def transform(t):
            for n in ast.walk(t):
                if isinstance(n, kind) and getattr(n, "lineno", None) == line and getattr(n, "col_offset", None) == col:
                    apply(n)
                    return

        return transform

    for node in ast.walk(tree):
        if isinstance(node, ast.Compare):
            for i, op in enumerate(node.ops):
                inverse = _OP_INVERSE.get(type(op))
                if inverse is None:
                    continue

                def invert(n, idx=i, inv=inverse):
                    n.ops[idx] = inv()

                add(
                    node.lineno,
                    "compare-invert",
                    _op_name(op),
                    _op_name(inverse()),
                    targeted(ast.Compare, node.lineno, node.col_offset, invert),
                )
        if isinstance(node, ast.Constant) and isinstance(node.value, bool):

            def flip(n):
                n.value = not n.value

            add(
                node.lineno,
                "bool-flip",
                str(node.value),
                str(not node.value),
                targeted(ast.Constant, node.lineno, node.col_offset, flip),
            )
        if isinstance(node, ast.Compare):
            for operand in [node.left, *node.comparators]:
                if (
                    isinstance(operand, ast.Constant)
                    and isinstance(operand.value, int)
                    and not isinstance(operand.value, bool)
                    and abs(operand.value) <= 10
                ):
                    for delta in (-1, 1):

                        def shift(n, d=delta):
                            n.value = n.value + d

                        add(
                            node.lineno,
                            "boundary-pm1",
                            str(operand.value),
                            str(operand.value + delta),
                            targeted(ast.Constant, operand.lineno, operand.col_offset, shift),
                        )

    # 去重：同一个 (line, op, old, new) 只留一份（嵌套 Compare 会重复产出）
    seen: set[tuple[int, str, str, str]] = set()
    out: list[Mutant] = []
    for line, op, old, new, src in sorted(found, key=lambda x: (x[0], x[1], x[2], x[3])):
        key = (line, op, old, new)
        if key in seen:
            continue
        seen.add(key)
        out.append(Mutant(rel, line, op, old, new, src, selector))
        if limit and len(out) >= limit:
            break
    return out


def _pytest_available() -> tuple[bool, str]:
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", "--version"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, repr(exc)
    if proc.returncode != 0:
        return False, (proc.stderr or proc.stdout).strip()[:300]
    return True, proc.stdout.strip()


def _run_mutant(module_path: Path, mutant: Mutant) -> str:
    """返回 killed / survived / not-measured。**任何异常都必须还原文件。**"""
    raw = module_path.read_bytes()
    before = hashlib.sha256(raw).hexdigest()
    try:
        module_path.write_text(mutant.source, encoding="utf-8")
        try:
            proc = subprocess.run(
                [sys.executable, "-m", "pytest", mutant.selector, "-x", "-q", "--no-cov", "-p", "no:cacheprovider"],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                timeout=MUTANT_TIMEOUT,
            )
        except subprocess.TimeoutExpired:
            return "not-measured"
        # pytest: 0 全过 / 1 有失败 / 5 没收集到测试；其余（2/3/4）是它自己出错
        if proc.returncode == 0:
            return "survived"
        if proc.returncode == 1:
            return "killed"
        return "not-measured"
    finally:
        module_path.write_bytes(raw)
        after = hashlib.sha256(module_path.read_bytes()).hexdigest()
        if after != before:
            raise RuntimeError(f"还原失败：{module_path} 的 sha256 变了（{before} → {after}）")


def _write_reports(results: list[dict], elapsed: float) -> None:
    REPORT_JSON.parent.mkdir(parents=True, exist_ok=True)
    REPORT_JSON.write_text(
        json.dumps({"elapsed_s": round(elapsed, 1), "results": results}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    lines = [
        "# 生成式变异检验报告",
        "",
        f"总耗时 {elapsed:.1f}s。存活率只统计「已量成」的变异体。",
        "",
        "| 模块 | 算子 | 行 | 原值 → 变异 | 结果 |",
        "|------|------|----|-------------|------|",
    ]
    for r in results:
        lines.append(
            f"| `{r['module']}` | {r['op']} | {r['line']} | " f"`{r['old']}` → `{r['new']}` | {r['verdict']} |"
        )
    lines += [
        "",
        "## 汇总",
        "",
        "| 模块 | 总数 | 抓住 | 存活 | 没量成 | 存活率 |",
        "|------|------|------|------|--------|--------|",
    ]
    by_module: dict[str, dict[str, int]] = {}
    for r in results:
        row = by_module.setdefault(r["module"], {"total": 0, "killed": 0, "survived": 0, "nm": 0})
        row["total"] += 1
        if r["verdict"] == "killed":
            row["killed"] += 1
        elif r["verdict"] == "survived":
            row["survived"] += 1
        else:
            row["nm"] += 1
    for module, row in by_module.items():
        measured = row["killed"] + row["survived"]
        rate = (100.0 * row["survived"] / measured) if measured else float("nan")
        lines.append(
            f"| `{module}` | {row['total']} | {row['killed']} | " f"{row['survived']} | {row['nm']} | {rate:.1f}% |"
        )
    REPORT_MD.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成式 AST 变异检验")
    parser.add_argument("--module", action="append", default=None, help="目标模块（可多次；需搭配 --selector）")
    parser.add_argument("--selector", action="append", default=None, help="pytest 选择器（与 --module 一一对应）")
    parser.add_argument("--limit", type=int, default=25, help="每个模块最多生成多少个变异体（默认 25，控制耗时）")
    args = parser.parse_args(argv)

    if args.module or args.selector:
        if not args.module or not args.selector or len(args.module) != len(args.selector):
            print("参数错误：--module 与 --selector 必须成对且数量一致")
            return 2
        targets = list(zip(args.module, args.selector))
    else:
        targets = list(DEFAULT_TARGETS)

    ok, why = _pytest_available()
    if not ok:
        print(f"**没量成**：{sys.executable} 起不了 pytest（{why}）")
        return 4

    results: list[dict] = []
    started = time.time()
    for rel, selector in targets:
        path = ROOT / rel
        if not path.is_file():
            print(f"**没量成**：目标模块不存在 {rel}")
            return 3
        mutants = generate_mutants(path, selector, limit=args.limit)
        print(f"\n=== {rel}（{len(mutants)} 个变异体，选择器 {selector}）===", flush=True)
        if not mutants:
            print("  **没量成**：一个变异体都没生成 —— 解析器坏了，不是「没有可变异处」")
            return 3
        for m in mutants:
            verdict = _run_mutant(path, m)
            results.append(
                {
                    "module": m.module,
                    "line": m.line,
                    "op": m.op,
                    "old": m.old,
                    "new": m.new,
                    "verdict": verdict,
                }
            )
            print(f"  {m.line:>5} {m.op:<14} {m.old} → {m.new:<8} {verdict}", flush=True)

    elapsed = time.time() - started
    _write_reports(results, elapsed)
    killed = sum(1 for r in results if r["verdict"] == "killed")
    survived = sum(1 for r in results if r["verdict"] == "survived")
    nm = sum(1 for r in results if r["verdict"] == "not-measured")
    measured = killed + survived
    rate = (100.0 * survived / measured) if measured else float("nan")
    print(
        f"\n=== 汇总 ===\n{killed + survived + nm} 个变异体 · 抓住 {killed} · 存活 {survived} · "
        f"没量成 {nm} · 存活率 {rate:.1f}%"
    )
    print(f"报告：{REPORT_MD}（逐条清单） / {REPORT_JSON}")
    if nm:
        print("  注意：没量成的变异体**不计入**存活率分母（不是被抓住）。")
    return 1 if survived else 0


if __name__ == "__main__":
    sys.exit(main())
