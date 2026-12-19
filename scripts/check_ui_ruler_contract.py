"""体检尺子自身的契约（第 34 轮）。

## 它查什么

18 个 ``verify_ui_*.py`` 原先各自抄了一份 ``check()``，收尾判定是三种之一：

    sys.exit(0 if passed == len(RESULTS) else 1)
    sys.exit(0 if all(RESULTS) else 1)
    return 1 if failed else 0

三种写法共同点是：**断言数为 0 时报绿**。``0 == 0`` 为真、``all([])`` 为真、
空列表 falsy——一把**一次都没量**的尺子，与一把量了 86 条全过的尺子输出相同。
第 34 轮把这 18 把尺子统一接到 ``scripts/_ui_ruler.py``，
由它把「断言数低于下限」判成独立的失败档（退出码 3，而不是 0）。

本脚本是那把统一动作的**守卫**：静态扫描 ``scripts/verify_ui_*.py``，
逐条确认

1. **已接入** —— 引了共享尺子 ``_ui_ruler``；
2. **声明了下限** —— ``Ruler("...", min_checks=<≥1 的整数>)``；
3. **有判定出口** —— 调用了 ``finish()``；
4. **没有「空即绿」收尾** —— 不得出现 ``all(RESULTS)`` / ``== len(RESULTS)`` /
   ``sum(RESULTS)`` / ``sys.exit(0 if`` / ``return 0 if`` /
   ``return 1 if xxx else 0`` 这类写法；
5. **至少有一处断言** —— 连 ``check(`` 都没有的脚本等于没量；
6. **调用点的参数顺序**（第 36 轮新增）—— ``check()`` 的**第一个实参不得是
   字符串字面量**。名字永远是字符串（或 f-string），而条件是表达式，
   所以「首参是字符串字面量」正好等价于「按老顺序写的」。

## 第 36 轮为什么把第 6 条加进来

第 34 轮发现 ``editor`` / ``ppt`` / ``tracing`` 三个脚本的 ``check()``
是**反的参数顺序**（``check(名字, 真假)``），与其余 15 个相反；
当时的处置是给它们套一个带 ``isinstance`` 检查的适配器，
把「静默恒真」变成响亮的 ``TypeError``。

但适配器只挡得住**参数类型不对**那一种写法。``check("名字", "另一个字符串")``
——两个都是字符串——适配器报不出来，仍然是静默恒真。
而且「同一族的复制品有两套接口」本身就是第 34 轮那条教训的温床。

第 36 轮把这 54 处调用点逐个对调、删掉适配器，
并把「参数顺序」从**约定**升级成**被检查的不变式**：
静态扫每一个 ``check()`` 调用点，首参是字符串字面量即判不合规。

实测：改之前 584 处调用里**恰好 54 处**违反（就是那三个脚本），
其余 15 个脚本 0 处违反 —— 这条判据在真实代码上是**精确**的，
不是「大概能抓到」。

## 退出码约定

    0  干净（且**扫到了脚本**）
    1  有可疑（会逐条打印）
    2  尺子自检失败 —— 此时上面的数字**不采信**

## 为什么「扫到 0 个脚本」要判成失败

这正是本轮要修的那类缺陷的镜像：**体检脚本扫不到东西时不能报「干净」**。
``glob`` 写错、目录改名、文件名规则变了——任何一种都会让扫描结果为空，
而空结果与「18 个脚本全合规」输出的是同一句话。
所以 ``scan()`` 把「一个都没扫到」当成问题，自检里也专门有一个场景钉住它。
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
# 第 144 轮（W75 残项）：本脚本是**唯一**会打印中文判定、却没经过共享尺子的入口，
# 于是它的输出编码跟着本机 locale 走（Windows 实测 gbk），而调用方按 UTF-8 读 ——
# 实测表现是「参数错误：未知参数」被读成乱码，测试判成没报错。
# import 共享尺子即把本进程 stdout/stderr 钉到 UTF-8（见 ``_ui_ruler._utf8_streams``）。
from scripts._ui_ruler import EXIT_FAIL, EXIT_OK, EXIT_SELF_CHECK_FAILED  # noqa: E402

SCRIPTS_DIR = Path(__file__).resolve().parent
GLOB = "verify_ui_*.py"

#: 「空即绿」的收尾写法：断言数为 0 时它们全都为真。
VACUOUS_PATTERNS: list[tuple[str, str]] = [
    ("all(RESULTS)", "all([]) 为真 → 一条断言都没量也报绿"),
    ("all(out)", "all([]) 为真 → 一条断言都没量也报绿"),
    ("== len(RESULTS)", "0 == 0 为真 → 一条断言都没量也报绿"),
    ("== len(out)", "0 == 0 为真 → 一条断言都没量也报绿"),
    ("sum(RESULTS)", "旧式的「数一数通过了几条」，本身不挡空断言"),
    ("sys.exit(0 if", "自拼收尾，绕开了尺子的非空性门"),
    ("return 0 if", "自拼收尾，绕开了尺子的非空性门"),
]

#: 「有失败才非零」的写法：空列表 falsy，于是空断言也报绿。
VACUOUS_FALSY_RE = re.compile(r"(?:return|sys\.exit\()\s*1 if \w+ else 0")

#: 下限声明：Ruler("<名字>", min_checks=<实参>)
#: 先试 ``len(常量)`` 这种带括号的，再退回到不含逗号/右括号的裸实参。
MIN_CHECKS_RE = re.compile(r"min_checks\s*=\s*(len\(\w+\)|[^,)\s]+)")

#: 模块级常量赋值 `NAME = [ ... ]`
#: 只支持「元素都是字符串字面量的扁平列表」——本仓库里用来当下限的就是它
#: （页面 id 清单），不追求通用。
_LIST_CONST_RE = r"^{name}\s*=\s*\[(.*?)\]"
_QUOTED_RE = re.compile(r"\"[^\"]*\"|'[^']*'")

LEVEL_OK = "ok"
LEVEL_WARN = "warn"
LEVELS = (LEVEL_OK, LEVEL_WARN)


def code_only(source: str) -> str:
    """去掉注释与 docstring，只留可执行代码（第 48 轮新增）。

    **为什么必须这么做**（第 48 轮实测）：本检查器原先在**原始源码**上做
    `needle in source` / `MIN_CHECKS_RE.search(source)`。于是：

    · `verify_ui_walk.py` 的 docstring 里为说明「这个写法是被禁的」而写了
      `min_checks=len(PAGES)`，检查器**把这个注释当成了声明**——
      报出来的下限是注释里的那个（33），而不是真代码里的 `MIN_CHECKS`（35）；
    · 同一份源码里的 `sys.exit(0 if …)` 出现在**注释**里也会被判成残留坏写法。

    这正是 `check_static_guard_teeth.py` 早就登记的那一族：
    **「token 只活在注释里」** —— 注释里写一句旧代码/一句说明，就能让
    静态检查得出与事实无关的结论。本检查器此前没有防这一手，本轮补上。

    实现用 `tokenize`：丢 COMMENT，丢自成一句的 STRING（docstring），
    **其余内容原样保留（含换行与缩进）**——于是 `re.M` 里 `^NAME = [...]`
    这种锚定仍然有效，`min_checks=len(PAGES)` 这类模式也逐字可搜，
    而注释里的同名片段不会被命中。

    报错行号仍取自 AST，不受影响。
    """
    import io
    import tokenize

    src = source
    try:
        toks = list(tokenize.generate_tokens(io.StringIO(src).readline))
    except tokenize.TokenError:
        return src
    drops: set[int] = set()
    prev_sig = tokenize.ENCODING
    for tok in toks:
        if tok.type == tokenize.COMMENT:
            for ln in range(tok.start[0], tok.end[0] + 1):
                drops.add(ln)
            continue
        if tok.type == tokenize.STRING and prev_sig in (
            tokenize.ENCODING, tokenize.NEWLINE, tokenize.INDENT,
            tokenize.DEDENT, tokenize.NL,
        ):
            for ln in range(tok.start[0], tok.end[0] + 1):
                drops.add(ln)
            prev_sig = tok.type
            continue
        # **NEWLINE/NL 也要更新 prev_sig**（第 48 轮实测踩过）：
        # 它们是「一条语句结束」的标记；若不更新，紧接着那条落单字符串
        # （即 docstring）的 prev_sig 会是上一句的 NAME，于是**不被删掉** ——
        # 于是注释/文档字符串又变回「能被匹配到」，本轮的修复就失效了。
        prev_sig = tok.type
    out: list[str] = []
    for i, line in enumerate(src.split("\n"), start=1):
        if i in drops:
            continue
        out.append(line)
    return "\n".join(out)


def resolve_min_checks(raw: str, source: str) -> tuple[str, int | None]:
    """把 ``min_checks`` 的实参解析成整数。

    允许三种写法：

    * **字面量整数** ``min_checks=31``；
    * **``len(本文件里的列表常量)``** ``min_checks=len(PAGES)``；
    * **本文件里的整数常量** ``min_checks=MIN_CHECKS``（第 48 轮新增）——
      `verify_ui_walk.py` 改用这种：常量本身写字面量，
      再配一条「清单/下限/附加条数」对账函数补回守卫。

    **第 48 轮更正**：这里原先的注释说「第二种存在是有理由的，
    `verify_ui_walk.py` 的断言数**就是** `PAGES` 的长度（一页一条）」——
    **这个理由不成立**，而且正是第 48 轮修掉的缺陷：

    * 写 `len(PAGES)` 时，下限与**被测对象**同源。把 `PAGES` 清空后
      `实测 == 下限 == 0`，非空性门空转 —— 实测输出
      `量了 0 条断言 · 0 通过 · 0 失败 · 下限 0 · 尺子判定：通过`；
    * walk 的断言数也**不再等于** `len(PAGES)`（第 48 轮多了 2 条非空性断言），
      所以那个「一页一条」的前提本身就是错的。

    现在**仍然允许** `len(常量)` 与整数常量两种写法，
    但新尺子一律写**字面量整数常量**，并用对账函数补回守卫。

    返回 ``(可读描述, 数值或 None)``；``None`` 表示解析不出来 → 判为不合规。
    """
    if raw.isdigit():
        return raw, int(raw)
    if raw.isidentifier():
        # 本文件里的整数常量：`MIN_CHECKS = 35`
        im = re.search(
            rf"^{re.escape(raw)}\s*=\s*(\d+)\s*$", source, re.S | re.M
        )
        if im:
            return f"{raw}={im.group(1)}", int(im.group(1))
    m = re.fullmatch(r"len\((\w+)\)", raw)
    if m:
        name = m.group(1)
        lm = re.search(_LIST_CONST_RE.format(name=re.escape(name)), source, re.S | re.M)
        if lm:
            n = len(_QUOTED_RE.findall(lm.group(1)))
            return f"len({name})={n}", n
    return raw, None


def iter_check_calls(source: str) -> list[ast.Call]:
    """取出源码里所有 ``check(...)`` 调用（按行号排序）。

    解析失败返回空列表 —— **调用方要能把「解析失败」与「没有调用点」分开**，
    否则一个语法错误会被显示成「一处断言都没有」（第 35 轮那条
    「把一种失败说成另一种失败」）。
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    out = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "check"
    ]
    return sorted(out, key=lambda n: (n.lineno, n.col_offset))


def is_swapped_call(node: ast.Call) -> bool:
    """这一个 ``check()`` 调用点是不是按老顺序（``check(名字, 真假)``）写的。

    **唯一的判据就在这里**，报告与计数都调它 ——
    否则「报告说 0 处、计数说 54 处」这种自相矛盾迟早出现。
    """
    return (
        bool(node.args)
        and isinstance(node.args[0], ast.Constant)
        and isinstance(node.args[0].value, str)
    )


def check_arg_order_problems(source: str) -> list[str]:
    """第 36 轮：``check()`` 的**第一个实参不得是字符串字面量**。

    名字永远是字符串（或 f-string），条件是表达式 —— 所以
    「首参是字符串字面量」正好等价于「按老顺序 ``check(名字, 真假)`` 写的」。

    为什么不用「第二个实参是不是 bool 表达式」来判：那需要类型推断，
    而这里只要一个**精确的**语法判据。实测（第 36 轮）：改之前 584 处调用里
    恰好 54 处违反、其余 15 个脚本 0 处违反 —— 判据在真实代码上没有误报。
    """
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return [
            f"源码无法解析（{exc.msg} @ 第 {exc.lineno} 行）—— "
            "调用点的参数顺序无从检查"
        ]
    problems: list[str] = []
    for node in iter_check_calls(source):
        if not node.args:
            problems.append(f"第 {node.lineno} 行 check() 一个实参都没有")
            continue
        if is_swapped_call(node):
            a0 = node.args[0]
            problems.append(
                f"第 {node.lineno} 行 check() 的第一个实参是字符串字面量 "
                f"{a0.value[:20]!r} —— 参数顺序反了（应为 check(真假, 名字, 说明)）"
            )
    return problems


def count_calls(scripts_dir: Path | None = None) -> tuple[int, int]:
    """返回 ``(check() 调用点总数, 其中参数顺序反了的处数)``。

    报告里要同时打这两个数字 —— 只有「0 处反了」而没有「一共扫了多少处」，
    与「扫描坏了」是同一句话（第 34/35 轮那条）。
    """
    base = SCRIPTS_DIR if scripts_dir is None else scripts_dir
    total = swapped = 0
    for path in sorted(base.glob(GLOB)):
        for node in iter_check_calls(path.read_text(encoding="utf-8")):
            total += 1
            if is_swapped_call(node):
                swapped += 1
    return total, swapped


def classify(source: str) -> list[str]:
    """纯函数：读一个体检脚本的源码，返回它违反的契约条目。

    抽成纯函数是为了让自检能用合成源码直接喂进来——
    尺子的自检不该依赖「仓库里恰好有一个坏脚本」。

    **第 48 轮**：所有 pattern/正则匹配都改到 `code_only(source)` 上做。
    原先在原始源码上匹配，于是**注释里的片段会被当成声明**——
    实测：`verify_ui_walk.py` 的 docstring 里为说明「这个写法被禁」而写了
    `min_checks=len(PAGES)`，检查器把**注释**当成了声明（报出下限 33 而非 35）。
    """
    problems: list[str] = []
    code = code_only(source)

    if "_ui_ruler" not in source:
        problems.append("未接入共享尺子（找不到 _ui_ruler）")

    if not MIN_CHECKS_RE.search(code):
        problems.append("没有声明 min_checks 下限（空尺子会报绿）")
    else:
        raw = MIN_CHECKS_RE.search(code).group(1)  # type: ignore[union-attr]
        described, value = resolve_min_checks(raw, code)
        if value is None:
            problems.append(
                f"min_checks={raw} 解析不出下限（只接受字面量整数，"
                "或 len(本文件里定义的列表常量)）"
            )
        elif value < 1:
            problems.append(f"min_checks={described} 起不到非空性门的作用（应 ≥ 1）")

    if ".finish()" not in code:
        problems.append("没有调用尺子的 finish()，判定出口不明")

    for needle, why in VACUOUS_PATTERNS:
        if needle in code:
            problems.append(f"残留「空即绿」写法 {needle!r}：{why}")

    hit = VACUOUS_FALSY_RE.search(code)
    if hit:
        problems.append(f"残留「空即绿」写法 {hit.group(0)!r}：空列表 falsy → 空断言也报绿")

    if "check(" not in code:
        problems.append("一处断言都没有（尺子等于没量）")

    problems.extend(check_arg_order_problems(source))

    return problems


def non_emptiness_problems(n_files: int, n_calls: int) -> list[str]:
    """「什么都没扫到」必须报出来，而不是报「干净」。

    抽成纯函数有两个理由：

    1. 自检可以直接喂合成数字，**不必在临时目录里造文件** ——
       而「在临时目录里造文件」这件事本身会绊到本环境的沙箱：
       脚本会整个跑不起来（第 36 轮实测，报一条与资源主体有关的内部错误）。
    2. 「空扫描 = 干净」是本项目反复吃亏的那一类缺陷（第 34/35 轮），
       它的判据值得被单独真调用，而不是埋在 `scan()` 里靠读代码确认。
    """
    out: list[str] = []
    if n_files == 0:
        out.append(f"按 {GLOB} 一个脚本都没扫到 —— 「干净」不可采信")
    elif n_calls == 0:
        # 第 36 轮新增判据的非空性：脚本在、调用点却一个都没有时，
        # 「参数顺序都对」与「扫描坏了」必须分得开。
        out.append(
            f"扫到 {n_files} 个脚本却一个 check() 调用点都没有 —— "
            "「参数顺序都对」不可采信"
        )
    return out


def scan(scripts_dir: Path | None = None) -> tuple[dict[str, list[str]], list[str]]:
    """返回 ``({文件名: 问题列表}, 全局问题列表)``。"""
    base = SCRIPTS_DIR if scripts_dir is None else scripts_dir
    files = sorted(base.glob(GLOB))

    per_file: dict[str, list[str]] = {}
    total_calls = 0
    for path in files:
        src = path.read_text(encoding="utf-8")
        total_calls += len(iter_check_calls(src))
        found = classify(src)
        if found:
            per_file[path.name] = found

    return per_file, non_emptiness_problems(len(files), total_calls)


# --------------------------------------------------------------------------
# 尺子自检
# --------------------------------------------------------------------------

_GOOD = '''import sys

from scripts._ui_ruler import Ruler

_RULER = Ruler("good", min_checks=3)
check = _RULER.check

check(True, "a")
check(True, "b")
check(True, "c")
sys.exit(_RULER.finish())
'''

_BAD_SWAPPED_CALL = '''import sys

from scripts._ui_ruler import Ruler

_RULER = Ruler("swapped", min_checks=2)


def check(name, ok, detail=""):
    if not isinstance(ok, bool):
        raise TypeError("必须是 bool")
    return _RULER.check(ok, name, detail)


check("a", True)
sys.exit(_RULER.finish())
'''

_GOOD_AFTER_FLIP = '''import sys

from scripts._ui_ruler import Ruler

_RULER = Ruler("flipped", min_checks=2)
check = _RULER.check

check(True, "a")
check(page.title() == "x", "b", f"实得 {page.title()!r}")
sys.exit(_RULER.finish())
'''

_BAD_ONE_CALL_SWAPPED = '''import sys

from scripts._ui_ruler import Ruler

_RULER = Ruler("mostly-ok", min_checks=2)
check = _RULER.check

check(True, "a")
check("b", page.title() == "x")
sys.exit(_RULER.finish())
'''

_BAD_ALL = '''import sys

from scripts._ui_ruler import Ruler

_RULER = Ruler("bad", min_checks=1)
check = _RULER.check
check(True, "a")
sys.exit(0 if all(RESULTS) else 1)
'''

_BAD_LEN = '''import sys

from scripts._ui_ruler import Ruler

_RULER = Ruler("bad", min_checks=1)
check = _RULER.check
check(True, "a")
return 0 if passed == len(RESULTS) else 1
'''

_BAD_FALSY = '''import sys

from scripts._ui_ruler import Ruler

_RULER = Ruler("bad", min_checks=1)
check = _RULER.check
check(True, "a")
return 1 if failed else 0
'''

_BAD_NO_FLOOR = '''import sys

from scripts._ui_ruler import Ruler

_RULER = Ruler("bad")
check = _RULER.check
check(True, "a")
sys.exit(_RULER.finish())
'''

_BAD_ZERO_FLOOR = '''import sys

from scripts._ui_ruler import Ruler

_RULER = Ruler("bad", min_checks=0)
check = _RULER.check
check(True, "a")
sys.exit(_RULER.finish())
'''

_BAD_NO_FINISH = '''import sys

from scripts._ui_ruler import Ruler

_RULER = Ruler("bad", min_checks=1)
check = _RULER.check
check(True, "a")
sys.exit(0)
'''

_BAD_NO_CHECK = '''import sys

from scripts._ui_ruler import Ruler

_RULER = Ruler("bad", min_checks=1)
sys.exit(_RULER.finish())
'''

_GOOD_LEN_CONST = '''import sys

from scripts._ui_ruler import Ruler

PAGES = ["a", "b", "c"]

_RULER = Ruler("good", min_checks=len(PAGES))
check = _RULER.check
check(True, "a")
sys.exit(_RULER.finish())
'''

_BAD_LEN_UNKNOWN = '''import sys

from scripts._ui_ruler import Ruler

_RULER = Ruler("bad", min_checks=len(SOMETHING_NOT_IN_THIS_FILE))
check = _RULER.check
check(True, "a")
sys.exit(_RULER.finish())
'''

#: 第 48 轮：整数常量写法必须能解析出下限。
_GOOD_INT_CONST = '''import sys

from scripts._ui_ruler import Ruler

MIN_CHECKS = 35

_RULER = Ruler("good", min_checks=MIN_CHECKS)
check = _RULER.check
check(True, "a")
sys.exit(_RULER.finish())
'''

#: 第 48 轮：**注释里的**坏写法不算坏写法（检查器原先会误报）。
#: 真代码是合规的，只是 docstring 里为了说明「这个写法被禁」而引用了它。
_GOOD_WITH_BAD_IN_COMMENT = '''import sys

from scripts._ui_ruler import Ruler

# 下面这种是坏写法，本脚本**没有**用它：sys.exit(0 if all(RESULTS) else 1)
# 下限的坏例子是 min_checks=len(PAGES)
MIN_CHECKS = 7

_RULER = Ruler("good", min_checks=MIN_CHECKS)
check = _RULER.check
check(True, "a")
sys.exit(_RULER.finish())
'''

#: 第 48 轮（敏感性）：**注释里的** `min_checks=` 不能冒充声明。
#: 真代码一处 `min_checks=` 都没有，只在注释里提了一句 —— 必须报「没声明下限」。
_BAD_FLOOR_ONLY_IN_COMMENT = '''import sys

from scripts._ui_ruler import Ruler

# 说明：别的脚本用 min_checks=len(PAGES) 声明下限

_RULER = Ruler("bad")
check = _RULER.check
check(True, "a")
sys.exit(_RULER.finish())
'''

#: (场景名, 源码, 期望「是否被点出问题」)
SELF_CHECK_CASES: list[tuple[str, str, bool]] = [
    ("合规：直接别名", _GOOD, False),
    ("合规：翻正后的调用点（真假在前、名字在后）", _GOOD_AFTER_FLIP, False),
    ("合规：下限用 len(本文件常量)", _GOOD_LEN_CONST, False),
    ("合规：下限用本文件整数常量（第 48 轮）", _GOOD_INT_CONST, False),
    ("合规：坏写法只出现在注释里（第 48 轮，注释不算）", _GOOD_WITH_BAD_IN_COMMENT, False),
    ("敏感性：all(RESULTS) 收尾", _BAD_ALL, True),
    ("敏感性：== len(RESULTS) 收尾", _BAD_LEN, True),
    ("敏感性：if failed else 0 收尾", _BAD_FALSY, True),
    ("敏感性：没声明下限", _BAD_NO_FLOOR, True),
    ("敏感性：下限只在注释里（第 48 轮，注释不能冒充声明）", _BAD_FLOOR_ONLY_IN_COMMENT, True),
    ("敏感性：下限写 0", _BAD_ZERO_FLOOR, True),
    ("敏感性：下限指向本文件不存在的常量", _BAD_LEN_UNKNOWN, True),
    ("敏感性：没有 finish()", _BAD_NO_FINISH, True),
    ("敏感性：一处断言都没有", _BAD_NO_CHECK, True),
    # 第 36 轮：适配器不再算合规 —— 它只挡「参数类型不对」那一种写法。
    ("敏感性：互换签名的适配器（第 36 轮起判不合规）", _BAD_SWAPPED_CALL, True),
    ("敏感性：一大片调用里混进一处老顺序", _BAD_ONE_CALL_SWAPPED, True),
]


def self_check() -> tuple[bool, list[str]]:
    """三侧都要成立：敏感性 / 特异性 / 非空性。"""
    problems: list[str] = []

    for label, src, should_flag in SELF_CHECK_CASES:
        flagged = bool(classify(src))
        if flagged != should_flag:
            want = "点出问题" if should_flag else "不点出问题"
            got = "点出了" if flagged else "没点出"
            problems.append(f"{label}：期望{want}，实得{got} —— {classify(src)}")

    # 特异性：合规样例必须真的**零**问题（不能「一律报有问题」）
    if classify(_GOOD):
        problems.append("特异性失效：合规样例被判成有问题")

    # 非空性：扫到 0 个脚本时必须报问题，不能报「干净」
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        empty = Path(tmp)
        per_file, global_problems = scan(empty)
        if per_file or not global_problems:
            problems.append("非空性失效：空目录下 scan() 没有报出「一个脚本都没扫到」")

    # 非空性（第 36 轮新增的那条判据）：脚本在、却一个 check() 调用点都没有时，
    # 「参数顺序都对」与「扫描坏了」必须分得开。
    # 直接喂合成数字 —— 在临时目录里造文件会绊到本环境的沙箱（见函数 docstring）。
    if not non_emptiness_problems(18, 0):
        problems.append("非空性失效：脚本存在但一个 check() 调用点都没有，却报「干净」")
    if non_emptiness_problems(18, 584):
        problems.append("特异性失效：18 个脚本 584 处调用点被判成「什么都没扫到」")
    if non_emptiness_problems(0, 0) == non_emptiness_problems(18, 0):
        problems.append("两种空扫描没有区分开（没有脚本 / 有脚本但没调用点）")

    # 解析失败必须与「没有调用点」分得开（「把一种失败说成另一种失败」）
    if not check_arg_order_problems("def broken(:\n"):
        problems.append("解析失败的源码没有报出「无法解析」—— 会被显示成「没有调用点」")

    # 覆盖每一档：目前只有 ok / warn 两档，至少要都被场景覆盖
    covered = {LEVEL_OK if not flag else LEVEL_WARN for _l, _s, flag in SELF_CHECK_CASES}
    for level in LEVELS:
        if level not in covered:
            problems.append(f"自检场景没有覆盖判定档「{level}」")

    return (not problems), problems


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)

    ok, problems = self_check()
    if not ok:
        print("尺子自检 失败")
        for p in problems:
            print(f"  - {p}")
        return EXIT_SELF_CHECK_FAILED
    print(
        f"尺子自检 通过（{len(SELF_CHECK_CASES)} 个场景：敏感性 + 特异性 + 非空性都成立）"
    )
    if "--self-check" in argv:
        return EXIT_OK

    per_file, global_problems = scan()
    total = len(per_file)
    for name, found in per_file.items():
        print(f"[可疑] {name}")
        for f in found:
            print(f"    - {f}")
    for g in global_problems:
        print(f"[可疑] {g}")

    files = sorted(SCRIPTS_DIR.glob(GLOB))
    # 把每把尺子的下限打出来：报告里看得到数字，才谈得上「凭什么信」
    print()
    print("各尺子声明的断言数下限：")
    for path in files:
        src = path.read_text(encoding="utf-8")
        # 第 48 轮：在 code_only 上匹配 —— 注释里的 `min_checks=…`
        # 不是声明（实测：walk 的 docstring 里就有一处，曾被当成声明）。
        code = code_only(src)
        m = MIN_CHECKS_RE.search(code)
        described, value = resolve_min_checks(m.group(1), code) if m else ("未声明", None)
        mark = "ok " if (value is not None and value >= 1) else "?? "
        print(f"  {mark} {path.name:<30} 下限 {described}")

    # 第 36 轮：调用点的参数顺序。**两个数字都要打** ——
    # 只报「0 处反了」而不报「一共扫了多少处」，与「扫描坏了」同形。
    calls, swapped = count_calls()
    print()
    print(f"check() 调用点：共扫到 {calls} 处，其中 {swapped} 处参数顺序反了（必须为 0）")
    if calls == 0:
        print("!! 一个调用点都没扫到 —— 「顺序都对」不可采信")

    print()
    print(f"扫描 {len(files)} 个体检脚本，其中 {total} 个未达契约")
    if total or global_problems:
        print("契约未达成 —— 上面逐条列出了原因")
        return EXIT_FAIL
    print("契约全部达成")
    return EXIT_OK


if __name__ == "__main__":
    # 拼错的开关必须当场报错：静默忽略会跑完一整套契约扫描再报绿。
    _unknown = [a for a in sys.argv[1:] if a != "--self-check"]
    if _unknown:
        print(f"参数错误：未知参数 {_unknown[0]}（用法：{Path(__file__).name} [--self-check]）")
        sys.exit(2)
    sys.exit(main())
