#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""``_module_graph.py`` —— 「这个模块生产环境到底有没有被 import」的**唯一口径**（W11）。

第 114 轮新增。起因是第 113 轮的取证翻车：那一轮用「grep 符号名 + 零命中」
判死代码，**相对导入全部漏判**（``from ..core.security import x`` 里根本没有
``app.core.security`` 这个字符串；那个模块本身在第 115 轮作为死码删了，
但**翻车的原因与模块无关**，写法照旧说明问题）。同一件事在第 96 轮也翻过一次
（「亦无 OTLP 导出」的旧结论就是这么来的）。

所以这里把「谁 import 了谁」做成**一个**可复用、可自检的口径，
让 ``check_unwired_modules.py``（未接线清单）与 ``check_enum_branch_coverage.py``
（枚举分支覆盖，只在**已接线**模块里判）共用同一张图 ——
判据是老规矩：**一种语义只许有一个来源**，两处各解析一遍 import
迟早又漂成两种答案。

## 口径

* **节点** = ``app/`` 下的每个 ``.py``（``__init__.py`` 代表它所在的**包**）；
* **入口** = ``app.main``（``uvicorn app.main:app`` 与本仓所有启动脚本的唯一目标）；
* **边** = AST 里的 ``import`` / ``from ... import``，**含函数体内的延迟导入**
  （本项目大量用函数内 import 做可选依赖隔离，只看顶层会误判）；
* **相对导入**按调用方所在**包**解析成绝对模块名（第 113 轮的翻车点）；
* 一个模块可达 ⇒ 它的**所有祖先包**可达（import ``app.api.chat_api``
  必然先执行 ``app/__init__.py`` 与 ``app/api/__init__.py``）。

## 解析不出来怎么办（第 45 轮的第三种状态）

读不了的文件、解析不了的语法，一律记进 ``UNREAD`` 由调用方判「必须为 0」——
**绝不静默跳过**。「少读了一个文件」与「那个文件本来就没 import 任何东西」
在输出上必须**不同形**。

用法：作为库导入；本文件也可单独跑 ``--self-check`` 与 ``--summary``。
"""

from __future__ import annotations

import ast
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "app"

#: 生产入口（模块名）。API 的所有启动方式最终都要走到它。
ENTRY = "app.main"

#: **独立进程入口**（模块名末段，第 149 轮）：``app.worker`` 由部署侧用
#: ``python -m app.worker`` 在**另一个进程**里拉起，不经过 ``app.main`` 的 import。
#: 「可达 = 会被执行」—— 它确实会被执行，所以必须和 ``app.main`` 一样当根；
#: 只从 ``app.main`` 算可达会把一个真在跑的模块报成未接线（W103）。
EXTRA_ENTRIES = ("worker",)

#: 读不出来的 ``(路径, 异常名)``。**必须由调用方判 0**（见模块 docstring）。
UNREAD: list[tuple[str, str]] = []


def module_name(py: Path, base: Path) -> str:
    """文件 → 模块名（``__init__.py`` 归并为它所在的包）。"""
    parts = list(py.relative_to(base.parent).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def package_of(py: Path, base: Path) -> str:
    """文件所在**包**的模块名（``__init__.py`` 的包就是它自己）。"""
    parts = list(py.relative_to(base.parent).parts[:-1])
    return ".".join(parts)


def imported_tokens(py: Path, base: Path) -> set[str]:
    """一个文件里出现的全部 import 目标（原始点号路径，含相对导入还原后的绝对前缀）。

    ``from a.b import c`` 同时产出 ``a.b`` 与 ``a.b.c``：前者是包（可能正是
    ``__init__.py``），后者可能是子模块，也可能只是个类名 —— 由调用方按
    「仓库里真实存在的模块」过滤，两种都只命中其中一个。
    """
    try:
        text = py.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        UNREAD.append((str(py), type(exc).__name__))
        return set()
    try:
        tree = ast.parse(text)
    except SyntaxError as exc:
        UNREAD.append((str(py), f"SyntaxError({exc.lineno})"))
        return set()

    pkg = package_of(py, base)
    out: set[str] = set()
    for node in ast.walk(tree):  # **walk 而不是 body**：函数体内的延迟导入也要算
        if isinstance(node, ast.ImportFrom):
            if node.level:
                parts = pkg.split(".") if pkg else []
                parts = parts[: len(parts) - (node.level - 1)]
                prefix = ".".join(parts)
                if node.module:
                    prefix = f"{prefix}.{node.module}" if prefix else node.module
            else:
                prefix = node.module or ""
            if prefix:
                out.add(prefix)
            for alias in node.names:
                out.add(f"{prefix}.{alias.name}" if prefix else alias.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                out.add(alias.name)
    return {o for o in out if o}


def build_graph(app_dir: Path | None = None):
    """返回 ``(模块名 → 路径, 模块名 → 它 import 的模块名集合)``。

    ``app_dir`` 默认 ``None`` 取模块级 ``APP`` —— 不写成 ``= APP``：
    **默认参数在定义时求值**，会把全局钉死在 import 那一刻，
    ``monkeypatch.setattr(graph, "APP", ...)`` 这条注入口就失效了
    （第 33 轮在 ``check_field_contract`` 上踩过）。
    """
    app_dir = APP if app_dir is None else app_dir
    files = sorted(app_dir.rglob("*.py"))
    mod_files = {module_name(py, app_dir): py for py in files}
    # __init__ 归并后可能同名冲突（既包又模块）？本项目没有；有就报出来
    if len(mod_files) != len(files):
        UNREAD.append((str(app_dir), "模块名冲突（包 __init__ 与同名模块）"))
    edges: dict[str, set[str]] = {}
    for name, py in mod_files.items():
        targets: set[str] = set()
        for token in imported_tokens(py, app_dir):
            targets |= _resolve(token, mod_files)
        targets.discard(name)
        edges[name] = targets
    return mod_files, edges


def _resolve(token: str, mod_files: dict[str, Path]) -> set[str]:
    """把 import 路径逐段回退，命中**仓库里真实存在的模块名**。

    ``from app.models import Document`` → token 有 ``app.models``（包，命中）
    与 ``app.models.Document``（类名，不命中）；
    ``from app import rag`` → ``app.rag`` 也能经回退命中包。
    """
    hit: set[str] = set()
    if token in mod_files:
        hit.add(token)
    parent = token
    while "." in parent:
        parent = parent.rsplit(".", 1)[0]
        leaf = token[len(parent) + 1 :].split(".")[0]
        cand = f"{parent}.{leaf}"
        if cand in mod_files:
            hit.add(cand)
    return hit


def with_ancestors(names, mod_files=None) -> set[str]:
    """补上所有祖先包 —— import 子模块必然先执行父包的 ``__init__``。"""
    out: set[str] = set()
    for name in names:
        out.add(name)
        parent = name
        while "." in parent:
            parent = parent.rsplit(".", 1)[0]
            out.add(parent)
    return out


def reachable(mod_files, edges, entry: str = ENTRY) -> set[str]:
    """从入口出发的闭包，**并把祖先包也当入口去遍历**。

    第 114 轮自检抓到的坑：祖先包只在 BFS **结束后**补进结果集，
    于是「被父包 ``__init__`` 导入的模块」全部误判成死码 ——
    而 ``import app.main`` 确实会先执行 ``app/__init__.py``，
    它 import 的东西在生产里就是**会**被加载。判据是同一条：
    **可达 = 会被执行**，不是「被某条边指到」。
    """
    if entry not in mod_files:
        return set()
    seen: set[str] = set()
    frontier = sorted(with_ancestors({entry}, mod_files))
    while frontier:
        cur = frontier.pop()
        if cur in seen:
            continue
        seen.add(cur)
        frontier.extend(sorted(edges.get(cur, set()) - seen))
    return seen


def reachable_from_entrypoints(mod_files, edges, app_name: str = "app") -> set[str]:
    """从**所有**生产入口出发的可达闭包：``app.main`` + ``EXTRA_ENTRIES``。

    第 149 轮之前的唯一入口是 ``app.main``。独立进程 worker 出现后，只认一条根
    会把一个真的在生产里跑着的模块（``app.worker``）报成「未接线」——
    那正是本尺子要抓的形态的反面。根名对缺失的入口**不报错**：
    ``reachable()`` 找不到入口返回空集，合成树照旧能自检。
    """
    roots = [f"{app_name}.main"] + [f"{app_name}.{name}" for name in EXTRA_ENTRIES]
    out: set[str] = set()
    for root in roots:
        out |= reachable(mod_files, edges, root)
    return out


def self_check() -> list[str]:
    """合成一棵三层小树，验四侧：相对导入 / 延迟导入 / 祖先包 / 判不了要报。"""
    problems: list[str] = []
    global UNREAD
    saved_unread = UNREAD
    try:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app = root / "pkg"
            (app / "sub").mkdir(parents=True)
            (app / "__init__.py").write_text(
                "from .initonly import thing  # 只被父包 __init__ 导入：import pkg 就会执行它\n",
                encoding="utf-8",
            )
            (app / "initonly.py").write_text("thing = 7\n", encoding="utf-8")
            (app / "sub").joinpath("__init__.py").write_text(
                "from .leaf import leaf_fn  # 包再导出\n", encoding="utf-8"
            )
            (app / "sub").joinpath("leaf.py").write_text(
                "def leaf_fn():\n    return 1\n", encoding="utf-8"
            )
            # 入口：顶层绝对导入 + 函数体内相对延迟导入 + 一个二进制的孤儿
            (app / "entry.py").write_text(
                "import pkg.sub.leaf as L\n"
                "from .orphan_helper import helper\n"
                "def run():\n"
                "    from .sub.leaf import leaf_fn\n"
                "    return leaf_fn(), helper()\n",
                encoding="utf-8",
            )
            (app / "orphan_helper.py").write_text("def helper():\n    return 2\n", encoding="utf-8")
            (app / "dead.py").write_text("X = 1\n", encoding="utf-8")

            mod_files, edges = build_graph(app)
            names = set(mod_files)
            need = {"pkg", "pkg.entry", "pkg.sub", "pkg.sub.leaf", "pkg.orphan_helper",
                    "pkg.initonly", "pkg.dead"}
            if names != need:
                problems.append(f"合成树解析出的模块集合不对：{sorted(names)}")
            reach = reachable(mod_files, edges, "pkg.entry")
            for m in ("pkg.sub.leaf", "pkg.orphan_helper", "pkg.sub", "pkg", "pkg.initonly"):
                if m not in reach:
                    problems.append(f"敏感性失败：{m} 应当可达（"
                                    "绝对导入/相对导入/延迟导入/祖先包及其 __init__ 的导入 四类边有失效的）")
            if "pkg.dead" in reach:
                problems.append("特异性失败：无人引用的 pkg.dead 被判成可达")

            # 「判不了」必须是第三种状态：塞一个语法坏了的文件，必须进 UNREAD
            broken = app / "broken.py"
            broken.write_text("def (:\n", encoding="utf-8")
            UNREAD = []
            build_graph(app)
            if not any("broken" in p for p, _e in UNREAD):
                problems.append("敏感性失败：读不出来的文件没有记进 UNREAD（静默跳过）")

            # 模块名冲突（同名包与模块）也不能静默
            (app / "conflict").mkdir()
            (app / "conflict").joinpath("__init__.py").write_text("", encoding="utf-8")
            (app / "conflict.py").write_text("Y = 2\n", encoding="utf-8")
            UNREAD = []
            build_graph(app)
            if not any("冲突" in e for _p, e in UNREAD):
                problems.append("敏感性失败：包与同名模块并存时没有被报出来")
    finally:
        UNREAD = saved_unread
    return problems


def main() -> int:
    problems = self_check()
    if problems:
        print("import 图自检失败（任何基于它的结论都不可采信）：")
        for p in problems:
            print(f"  · {p}")
        return 2
    if "--self-check" in sys.argv:
        print("import 图自检 通过 · 相对/延迟/祖先包/判不了 四类口径都成立")
        return 0
    UNREAD.clear()
    mod_files, edges = build_graph()
    reach = reachable(mod_files, edges)
    print(f"app 模块 {len(mod_files)} 个 · 从 {ENTRY} 可达 {len(reach)} 个 · "
          f"不可达 {len(set(mod_files) - reach)} 个 · 读不出来 {len(UNREAD)} 个")
    if "--summary" not in sys.argv:
        for m in sorted(set(mod_files) - reach):
            print(f"  · {m}")
    return 0 if not UNREAD else 1


#: 命令行面（第 128 轮 W66）：拼错的开关必须当场报错，不能静默跑全量。
_ARGS = {"prog": "_module_graph.py", "summary": "app 模块导入图与从入口的可达性", "flags": ("--self-check", "--summary"), "positional": 0}


if __name__ == "__main__":
    from _cli_guard import guard

    _rc = guard(sys.argv[1:], **_ARGS)
    if _rc is not None:
        sys.exit(_rc)
    sys.exit(main())
