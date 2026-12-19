#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""check_duplicate_defs.py —— 「同名定义出现两次」得能被看见。

第 59 轮新增。起因是**第 58 轮实际发生的事故**：

`templates/index.html` 里出现了**两份 `window.trBatch`**（并发写入造成），
后一份静默覆盖前一份；而其中一份在「全部」页签下会退化成
`trKind||'document'` —— 于是「批量恢复」会作用在**文档**上，
用户以为自己在操作生成记录。**两份定义谁都不会报错**，
页面能开、按钮能点、语法检查也过。

同一轮还发现 `app/api/knowledge_base_api.py` 里
`list_retrieval_strategies` 被**逐字节复制了两遍**（连路由装饰器一起），
表现为 OpenAPI 的 `Duplicate Operation ID` 警告 —— 一份死代码，
一份在跑，谁也不知道该改哪份。

**这类缺陷的共同形状**：后一份静默生效，前一份变成死代码，
而**两边看起来都正常**。所以本尺子量的是「同名定义的出现次数」，
不是「代码能不能跑」。

三条判据（都对应一类会骗人的情形）：

1. **注释与字符串里的提及不算定义**。第 58 轮的提交信息里就写着
   「两份 trBatch 定义」——若不去注释，本尺子会把自己的说明文字当成缺陷
   （第 39 轮 `check_static_guard_teeth.py` 的同一个坑）。
2. **JS 只数「顶层」定义**。函数体内的同名局部变量、对象字面量的键
   都不是重复定义；误报会把尺子逼成「谁都不看」。
3. **Python 按模块独立计数**。不同模块里的同名函数完全正常
   （每个 API 模块都有自己的 `list_xxx`）。

**第 85 轮补的一条缝**：JS 的 `function` 判据原先只认裸 `function`，
**看不见 `async function`** —— 而单文件前端里绝大多数顶层函数都是 async。
于是 `async function trLoad` 一对（运行追踪页一份、回收站页一份）
一直在尺子眼皮底下共存：后一份静默覆盖前一份，追踪页的取数函数
从那一刻起就是死代码，点进去永远「加载中…」，而**两边谁都不报错**。
真浏览器实测（第 85 轮门 D）：切到追踪页后 **一个 `/api/runtime/runs`
请求都不发**、控制台无报错 —— 因为走的是回收站页的函数，
第一行 `$('trMeta').textContent` 就抛 TypeError（该页没有 `#trMeta`）。

用法：
    python scripts/check_duplicate_defs.py [--self-check]
退出码同共享尺子（0 通过 / 1 有失败 / 2 自检失败 / 3 没量 / 4 无环境）。
"""

from __future__ import annotations

import ast
import io
import re
import sys
import textwrap
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts._ui_ruler import Ruler  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]

INDEX_HTML = ROOT / "templates" / "index.html"

#: Python 扫描范围。**登记目录而不是文件清单**：
#: 新增文件要自动被扫到，否则「新文件里的重复」永远查不出来。
PY_GLOBS = ["app/**/*.py", "scripts/*.py", "tests/*.py"]

#: 允许重复的例外：`(文件, 名字, 理由)`。
#: 每一条都要能回答「为什么两份是合理的」；答不上来就是缺陷，别往这里加。
ALLOWED: set[tuple[str, str]] = set()

#: 本尺子的 record 条数（`Ruler.min_checks` 数的是 record() 次数）。
#: 实测值本身，不留余量（第 34 轮规矩）。
MIN_CHECKS = 5


def strip_js_noise(src: str) -> str:
    """去掉注释与字符串字面量。

    **必须先去掉**：注释里写着「两份 trBatch 定义」这类说明文字，
    不去掉就会被当成真的定义（第 39 轮踩过同一个坑）。
    字符串同理 —— 模板串里出现的 `window.X=` 只是文本。
    """
    s = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    s = re.sub(r"//[^\n]*", "", s)
    # 模板串先处理（可跨行），再处理普通引号
    s = re.sub(r"`(?:\\.|[^`\\])*`", "``", s, flags=re.S)
    s = re.sub(r"'(?:\\.|[^'\\\n])*'", '""', s)
    s = re.sub(r'"(?:\\.|[^"\\\n])*"', '""', s)
    return s


#: JS 顶层定义的三种形态。
#: 全部要求**行首无缩进** —— 顶层定义在单文件前端里都是顶格的，
#: 而函数体里的同名变量是缩进的。这一条把误报挡在门外。
#:
#: 第 85 轮：`function` 一条要**连 `async function` 一起认**。原先是裸的
#: `^function\s+` —— 于是两份顶层 `async function trLoad`（运行追踪页一份、
#: 回收站页一份）**一次都没被数到**，后一份照样静默覆盖前一份，
#: 追踪页从那一刻起永远停在「加载中…」。尺子看不见的名字 = 白数。
JS_PATTERNS = [
    ("window", re.compile(r"^window\.([A-Za-z_$][\w$]*)\s*=", re.M)),
    ("function", re.compile(r"^(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\(", re.M)),
    ("decl", re.compile(r"^(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=", re.M)),
]


def scan_js(path: Path) -> tuple[dict, int, str]:
    """扫描 HTML 里的内联脚本。返回 (定义表, 块数, 错误信息)。"""
    if not path.exists():
        return {}, 0, f"目标文件不存在：{path}"
    try:
        html = io.open(path, encoding="utf-8").read()
    except OSError as exc:
        # **读不出来要判负，不能静默跳过**（第 47 轮的规矩）：
        # 读不到就等于「本轮没查」，与「查了没问题」必须可区分。
        return {}, 0, f"读取失败：{exc}"

    blocks = re.findall(r"<script(?![^>]*src=)[^>]*>([\s\S]*?)</script>", html)
    if not blocks:
        return {}, 0, "没有找到任何内联 <script> 块"

    # 逐块扫描并记录**块序号**：同名定义落在不同块里同样是隐患
    # （后者覆盖前者，且报错时机取决于页面加载顺序）。
    found: dict[tuple[str, str], list[str]] = {}
    for bi, raw in enumerate(blocks):
        js = strip_js_noise(raw)
        for kind, pat in JS_PATTERNS:
            for m in pat.finditer(js):
                name = m.group(1)
                line = js[: m.start()].count("\n") + 1
                found.setdefault((kind, name), []).append(f"block{bi}:L{line}")
    return found, len(blocks), ""


def scan_py(path: Path) -> tuple[dict, str]:
    """扫描一个 Python 模块的顶层定义。返回 (定义表, 错误信息)。"""
    try:
        tree = ast.parse(io.open(path, encoding="utf-8").read())
    except (OSError, SyntaxError) as exc:
        return {}, f"解析失败：{exc}"
    found: dict[tuple[str, str], list[str]] = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            kind = "class" if isinstance(node, ast.ClassDef) else "def"
            found.setdefault((kind, node.name), []).append(f"L{node.lineno}")
    return found, ""


def collect() -> tuple[list, list, int, int]:
    """收集全部重复。返回 (问题列表, 扫描问题, JS 定义数, Python 模块数)。"""
    problems: list[str] = []
    scan_errors: list[str] = []

    js_defs, n_blocks, err = scan_js(INDEX_HTML)
    if err:
        scan_errors.append(f"index.html：{err}")
    for (kind, name), where in sorted(js_defs.items()):
        if len(where) > 1 and (str(INDEX_HTML), name) not in ALLOWED:
            problems.append(
                f"index.html 顶层 {kind} 定义 `{name}` 出现 {len(where)} 次"
                f"（{', '.join(where)}）—— 后一份静默覆盖前一份"
            )

    py_modules = 0
    for pattern in PY_GLOBS:
        for path in sorted(ROOT.glob(pattern)):
            py_modules += 1
            defs, perr = scan_py(path)
            if perr:
                scan_errors.append(f"{path.relative_to(ROOT)}：{perr}")
                continue
            for (kind, name), where in sorted(defs.items()):
                if len(where) > 1 and (str(path), name) not in ALLOWED:
                    problems.append(
                        f"{path.relative_to(ROOT)} 顶层 {kind} `{name}` 出现 {len(where)} 次"
                        f"（{', '.join(where)}）—— 前一份是死代码"
                    )

    return problems, scan_errors, len(js_defs), py_modules


def self_check() -> bool:
    """探针：注入一份重复定义，本尺子必须抓到。

    「尺子自己得先被量过」（§5.14）：不注入，就无法区分
    「真的没有重复」与「扫描逻辑早就瞎了」。

    **探针文本必须先 dedent**：判据要求定义顶格（行首无缩进），
    而写在源码里的三引号字符串自带缩进 —— 第一次跑这条自检就是红的，
    恰好证明这条自检有牙（它抓的是尺子自己）。

    第 85 轮又加一条：`async function` 的重复也必须抓到 ——
    原判据只认裸 `function`，放过了一对真实的 `async function trLoad`。
    """
    sample = textwrap.dedent(
        """
        <script>
        function probe() { return 1; }
        // 注释里提到 function probe() 不算定义
        var s = "function probe() {}";
        function probe() { return 2; }
        async function aprobe() { return 1; }
        async function aprobe() { return 2; }
        </script>
        """
    )
    js = strip_js_noise(re.findall(r"<script[^>]*>([\s\S]*?)</script>", sample)[0])
    hits = JS_PATTERNS[1][1].findall(js)
    n_probe = hits.count("probe")
    n_aprobe = hits.count("aprobe")
    # 注释与字符串里的提及必须被剥掉，否则这里会数出 4 个
    return n_probe == 2 and n_aprobe == 2


def main() -> int:
    ruler = Ruler("duplicate-defs", min_checks=MIN_CHECKS)

    if "--self-check" in sys.argv:
        ok = self_check()
        ruler.check(ok, "自检：注入的重复定义能被抓到（且注释/字符串不算）")
        return ruler.finish()

    problems, scan_errors, n_js_defs, n_py_modules = collect()

    ruler.check(not scan_errors, "扫描范围全部可读（读不出来要判负，不许静默跳过）",
                "; ".join(scan_errors) if scan_errors else
                f"{n_js_defs} 个 JS 顶层定义 / {n_py_modules} 个 Python 模块")
    ruler.check(n_js_defs >= 100, "量到了足够多的 JS 顶层定义（否则等于没扫）",
                f"{n_js_defs} 个（下限 100）")
    ruler.check(n_py_modules >= 100, "量到了足够多的 Python 模块",
                f"{n_py_modules} 个（下限 100）")
    ruler.check(self_check(), "自检：注入的重复定义能被抓到（且注释/字符串不算）")
    ruler.check(not problems, "重复定义数（必须为 0）", f"{len(problems)} 处")

    print(f"重复定义普查：JS 顶层定义 {n_js_defs} 个 · Python 模块 {n_py_modules} 个")
    if problems:
        print()
        for p in problems:
            print(f"  **失败** {p}")
        print()
        print("  处置：删掉多余的那一份（保留哪一份要能说出理由），")
        print("        或把「为什么两份合理」写进 ALLOWED。")
    return ruler.finish()


#: 命令行面（第 128 轮 W66）：拼错的开关必须当场报错，不能静默跑全量。
_ARGS = {"prog": "check_duplicate_defs.py", "summary": "重复定义普查（JS 顶层 / Python 模块）", "flags": ("--self-check",), "positional": 0}


if __name__ == "__main__":
    from _cli_guard import guard

    _rc = guard(sys.argv[1:], **_ARGS)
    if _rc is not None:
        sys.exit(_rc)
    sys.exit(main())
