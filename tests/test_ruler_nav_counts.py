"""第 85 轮：《页面清单》在尺子里只许有一个来源 —— 前端 `NAV`。

## 靶子（第 85 轮真浏览器实测）

`verify_ui_narrow.py` 把「这个站有多少页 / 多少分组」**写死在判据里**
（`33` / `7`），而 `NAV` 早已长到 **41 / 10**。实测读数：

    量了 64 条断言 · 57 通过 · 7 失败   →   退出码 1「失败」
    !! 宽屏 33 个标签全部可见   — 可见 41
    !! 宽屏 7 个分组名可见      — 实测 10
    !! 导航项 33 个             — 实测 41
    !! 逐页量覆盖了全部 33 页   — 实测 41 页
    !! 33 个文字标签全部可见    — 可见 41
    !! 7 个分组名全部可见       — 可见 10
    !! 33 个导航项都在 Tab 序列里且声明了 role

7 条全是**假失败**：页面一处毛病都没有，是**尺子抱着旧数字**。
这是第 66/78/79/80 轮同族判据的**另一个方向**：从「尺子瞎了报绿」变成
「尺子抱着旧数字报红」——两者都是「没量成」与「被测对象有毛病」同形。

## 本文件守四件事（判据同第 83/84 轮：一个语义只许有一个来源）

1. **接线** —— 要数页数的浏览器尺子，必须走
   `scripts/_ui_ruler.NAV_COUNT_JS` 这个**唯一出口**；
2. **不许写死** —— 不许再拿整数去比「某个清单的条数」（AST 判，
   剥掉注释与字符串：本轮的说明文字里就写着 `>= 33`，字符串匹配会把自己的
   注释当成缺陷 —— 第 45/47 轮的坑）；
3. **对账** —— 尺子里剩下的那几个**字面量地板**（`verify_ui_walk.MIN_PAGES`、
   `verify_ui_narrow.NAV_PAGES_FLOOR` / `NAV_GROUPS_FLOOR`、
   `verify_ui_deeplink.PAGES` 的条数）必须**逐字等于** `templates/index.html`
   里 `NAV` 实测的页数 / 分组数 —— 加页时它们一起改，只改一边就红。
   （地板本身不能删：只比「渲染 vs `NAV`」的话，**两边一起缩**也照样成立。）
4. **页面源码自己也不许抱旧数字**（第 91 轮）—— `index.html` 的**注释 / 说明**里
   复述站点规模的地方（`41 个页面` / `41 个入口`），必须等于 `NAV` 的实测页数。
   第 85 轮接的是**尺子里的地板**，页面源码自己的说明当时漏了（页数 33 → 41 后
   它们全成了旧数字，而**无人盯**）。历史叙述（「此前 33 个页面…」）不得保留裸数字 ——
   本判据把每处都当「当前事实」，改写成不带数字的说法即可（第 91 轮改写了四处）。

对账**不能靠 import** 那些模块：它们在**模块级**就会跑 `require_service()`
（服务没起即 `sys.exit(4)`）—— import 即退出。所以一律**读源码 + AST**。

## 读文件的位置也讲究（`check_guard_targets_exist.py` 盯着）

读取一律发生在**路径可静态解析**的地方：模块级的字面量路径
（`_WALK_SRC` / `_NARROW_SRC` / `_DEEPLINK_SRC` / `_CLIPPED`），或
`for p in SCRIPTS.glob("verify_ui_*.py")` 这种**文件名模式**循环里。
带参数的辅助函数一律**只收文本、不做 IO** —— 在参数路径上做 IO 会被那把关口
记成「判不了」，几处就把上限顶爆（第 81/85 轮同一个坑）。
"""

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INDEX = ROOT / "templates" / "index.html"
SCRIPTS = ROOT / "scripts"
#: 第 145 轮（W101）：权限尺子的「没给管理员口令」早退分支要能被静态读到。
_PERM_RULER = SCRIPTS / "verify_ui_permissions.py"

#: 要「数页数」的浏览器尺子 —— 它们都必须走共享出口 `NAV_COUNT_JS`。
#: 这份名单是**登记表**（同 `verify_ui_walk.PAGES` 的性质）：新增一把就要登记。
RULERS_COUNTING_PAGES = [
    "verify_ui_narrow.py",
    "verify_ui_models.py",
    "verify_ui_auth.py",
    "verify_ui_permissions.py",
    "verify_ui_deeplink.py",
]

#: 需要读源码的三个尺子（路径是字面量 —— 让 `check_guard_targets_exist` 解析得出来）。
_WALK_SRC = (SCRIPTS / "verify_ui_walk.py").read_text(encoding="utf-8")
_NARROW_SRC = (SCRIPTS / "verify_ui_narrow.py").read_text(encoding="utf-8")
_DEEPLINK_SRC = (SCRIPTS / "verify_ui_deeplink.py").read_text(encoding="utf-8")
#: 另一把浏览器尺子（不叫 `verify_ui_*`，故不进口 glob 的扫描面）。
_CLIPPED = SCRIPTS / "check_clipped_content.py"

#: 「计数键」——这些下标取出来的值就是某个清单的条数。
_COUNT_KEYS = {"labels", "groups", "total", "sections", "alive", "pages"}

#: 「计数名」——包在 `len(...)` 里、或直接比较的就是条数。
_COUNT_NAMES = {"nav", "PAGES", "ids", "n_sections", "alive"}

#: 只把 ≥ 本数的字面量当「写死的页数」。小的（`== 0` 这种「必须为空」）
#: 是真判据，不是写死的事实（判据同第 70/73 轮：判「值」不判「形态」）。
_MIN_LITERAL = 5

#: 页面源码里**复述站点规模**的说法：`N 个页面 / 入口 / 标签 / 导航项`。
#: 这类数字的**唯一来源**是 `NAV` —— 第 85 轮把「尺子里的页数地板」接上了它，
#: 但**页面源码自己的说明**（`index.html` 注释里那句「33 个页面」「33 个入口」）
#: 当时没管：页数从 33 长到 41 后它们全成了旧数字，而**没有任何尺子盯着它们**
#: （第 91 轮补上）。只认 ≥ `_MIN_LITERAL` 的：`4 个入口`/`1 个入口`
#: （账号区按钮个数）是**局部计数**，与站点页数不是一回事（判据同 `_MIN_LITERAL`）。
_SCALE_RE = re.compile(r"(\d+)\s*个\s*(?:页面|入口|标签|导航项)")

#: 扫描面下限：`verify_ui_*.py` 至少这么多把 —— 恒定闸（防 glob 静默变宽/变窄）。
_MIN_RULER_FILES = 15


def _nav_counts_from_index() -> tuple[int, int]:
    """从 `templates/index.html` 的 `NAV` 里数出（页数, 分组数）。

    `NAV` 是**分组**的数组 —— 页数是各组 `items` 的总和，不是 `NAV.length`
    （第 85 轮实测踩过：把 `NAV.length` 当页数，拿到的是分组数 10）。
    这里数的是两个**逐条唯一的字段名**：`{id:'…'` 与 `{group:'…'`。
    """
    src = INDEX.read_text(encoding="utf-8")
    m = re.search(r"const NAV=\[(.*?)\n\];", src, re.S)
    assert m, "在 index.html 里找不到 `const NAV=[…\\n];` —— 本守卫的靶子不见了"
    block = m.group(1)
    pages = len(re.findall(r"\{id:'", block))
    groups = len(re.findall(r"\{group:'", block))
    return pages, groups


def _site_scale_claims(src: str) -> list[tuple[int, int]]:
    """页面源码里复述**站点规模**的地方 → `(行号, 数字)`（第 91 轮）。

    **刻意不剥注释** —— 本判据的靶子恰恰是**注释 / 说明**里那些「33 个页面」：
    它们和代码一样会随页数漂（第 85 轮修的是尺子里的地板，页面源码自己的说明
    当时漏了）。只认 ≥ `_MIN_LITERAL` 的：`4 个入口`/`1 个入口`（账号区按钮个数）
    是局部计数，不是站点规模（判据同 `_MIN_LITERAL`：判「值」不判「形态」）。

    **历史叙述不得保留裸数字**：本判据把每处都当「当前事实」要求等于 `NAV`，
    所以「此前 33 个页面…」那类要么改写成不带数字的说法（第 91 轮改写了四处），
    要么就会在这里被按旧数字报红 —— 那是**故意**的：读者不该猜哪个数是现在的。
    """
    out: list[tuple[int, int]] = []
    for m in _SCALE_RE.finditer(src):
        n = int(m.group(1))
        if n >= _MIN_LITERAL:
            out.append((src[: m.start()].count("\n") + 1, n))
    return out


def _probe_symbols_in_strings(src: str) -> tuple[set[str], set[str]]:
    """从**字符串字面量**里取出 `window.__X` 探针符号（引用集, 脚本自己赋值的集）。

    必须走 AST，不能整篇正则：本轮把「`window.__iqPage` 已在第 76 轮被删掉」
    写进了文件头的说明 —— 整篇正则会把**自己的说明**当成缺陷（第 45/47 轮的坑）。
    探针 JS 本身都活在字符串里，所以「只看非 docstring 的字符串常量」既精确又够用。
    """
    tree = ast.parse(src)
    # **docstring 也要排除**：它同样是 str 常量，而本轮恰恰在文件头的说明里
    # 写了「原先探的是 window.__iqPage」—— 不排除就会把**自己的说明**当成缺陷
    # （实测：第一版就是这么假红的）。
    docstrings: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef,
                             ast.ClassDef)):
            first = node.body[0] if node.body else None
            if (isinstance(first, ast.Expr)
                    and isinstance(first.value, ast.Constant)
                    and isinstance(first.value.value, str)):
                docstrings.add(id(first.value))
    used: set[str] = set()
    assigned: set[str] = set()
    for node in ast.walk(tree):
        if (isinstance(node, ast.Constant) and isinstance(node.value, str)
                and id(node) not in docstrings):
            chunk = node.value
            used |= set(re.findall(r"window\.(__[A-Za-z0-9_]+)", chunk))
            # `window.__X = …` 是**尺子自己造**的探针（可以）；`window.__X.y = …`
            # 不是 —— 它要求 `__X` 先存在（第 85 轮 `__iqPage` 就是这种写法）。
            assigned |= set(re.findall(r"window\.(__[A-Za-z0-9_]+)\s*=", chunk))
    return used, assigned


def _page_static_ids(src: str) -> set[str]:
    """`templates/index.html` 里**静态写死**的 `id="…"` 集合。

    排除含 `{` / `$` 的模板串（`id="${x}"` 那是**动态**拼的，静态扫不到）。
    """
    return set(re.findall(r"""id=["']([^"'{}<>$]+)["']""", src))


def _page_dynamic_id_prefixes(src: str) -> set[str]:
    """页面里**动态拼出来**的 id 前缀，如 `'fm_'+f.key` → `fm_`。

    这类 id 静态扫不到（实测 `fm_name` 就是 `'fm_'+f.key` 拼的），所以探针 id
    以某个动态前缀**开头**就算「有来源」—— 否则守卫会把**自己误伤的靶子**
    当成缺陷（这正是「尺子自己先量过」的另一面：判不了的要放过，不能假红）。
    """
    return set(re.findall(r"""['"]([A-Za-z0-9_]+_)['"]\s*\+""", src))


def _probe_dom_ids_in_strings(src: str) -> tuple[set[str], set[str]]:
    """从**字符串字面量**里取出探针用到的 DOM id（引用集, 脚本自建的集）。

    与 `_probe_symbols_in_strings` 同：必须走 AST —— 注释里就写着 `$('xx')`
    这类示例，整篇正则会**把自己的说明当成缺陷**（第 45/47 轮的坑，本守卫第一版
    就是这么假红的）。本项目探针取 DOM 的写法是 `$('id')` / `$('#id')` /
    `getElementById('id')`；`id="…"`（尺子自己造探针元素）算「有来源」。
    """
    tree = ast.parse(src)
    docstrings: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef,
                             ast.ClassDef)):
            first = node.body[0] if node.body else None
            if (isinstance(first, ast.Expr)
                    and isinstance(first.value, ast.Constant)
                    and isinstance(first.value.value, str)):
                docstrings.add(id(first.value))
    used: set[str] = set()
    assigned: set[str] = set()
    for node in ast.walk(tree):
        if (isinstance(node, ast.Constant) and isinstance(node.value, str)
                and id(node) not in docstrings):
            chunk = node.value
            used |= set(re.findall(r"""\$\(\s*['"]#?([A-Za-z_][\w-]*)['"]\s*\)""", chunk))
            used |= set(
                re.findall(r"""getElementById\(\s*['"]([A-Za-z_][\w-]*)['"]\s*\)""", chunk)
            )
            assigned |= set(re.findall(r"""\bid=["']([A-Za-z_][\w-]*)["']""", chunk))
    return used, assigned



def _module_int(src: str, where: str, name: str) -> int:
    """从**源码文本**里取模块级 `NAME = <字面量整数>`。"""
    tree = ast.parse(src)
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            tgt = node.targets[0]
            if isinstance(tgt, ast.Name) and tgt.id == name:
                assert isinstance(node.value, ast.Constant) and isinstance(
                    node.value.value, int
                ), f"{where} 的 {name} 不是字面量整数 —— 本守卫读不出来"
                return node.value.value
    raise AssertionError(f"{where} 里找不到模块级 `{name} = …`（登记表过期了？）")


def _nav_ids_from_index() -> tuple[set[str], int]:
    """从 `NAV` 里取出（页面 id 集合, 分组数）—— 按 id 对账，不按条数。"""
    src = INDEX.read_text(encoding="utf-8")
    m = re.search(r"const NAV=\[(.*?)\n\];", src, re.S)
    assert m, "在 index.html 里找不到 `const NAV=[…\n];` —— 本守卫的靶子不见了"
    block = m.group(1)
    ids = set(re.findall(r"\{id:'([\w-]+)'", block))
    assert ids, "NAV 里一个页面 id 都没解析出来 —— 解析器坏了"
    return ids, len(re.findall(r"\{group:'", block))


def _module_list(src: str, where: str, name: str) -> list[str]:
    """从**源码文本**里取模块级 `NAME = ["a", "b"]` 的字符串项。"""
    tree = ast.parse(src)
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            tgt = node.targets[0]
            if isinstance(tgt, ast.Name) and tgt.id == name:
                assert isinstance(node.value, ast.List), (
                    f"{where} 的 {name} 不是列表字面量 —— 本守卫读不出来"
                )
                return [e.value for e in node.value.elts if isinstance(e, ast.Constant)]
    raise AssertionError(f"{where} 里找不到模块级 `{name} = [...]`")


def _module_list_len(src: str, where: str, name: str) -> int:
    """从**源码文本**里取模块级 `NAME = [...]` 的条数。"""
    tree = ast.parse(src)
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            tgt = node.targets[0]
            if isinstance(tgt, ast.Name) and tgt.id == name:
                assert isinstance(node.value, ast.List), (
                    f"{where} 的 {name} 不是列表字面量 —— 本守卫读不出来"
                )
                return len(node.value.elts)
    raise AssertionError(f"{where} 里找不到模块级 `{name} = [...]`")


def _is_count_expr(node: ast.AST) -> bool:
    """这个表达式是不是「某个清单的条数」。"""
    if isinstance(node, ast.Subscript):
        return (
            isinstance(node.slice, ast.Constant)
            and node.slice.value in _COUNT_KEYS
        )
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        if node.func.id == "len" and len(node.args) == 1:
            arg = node.args[0]
            return isinstance(arg, ast.Name) and arg.id in _COUNT_NAMES
    if isinstance(node, ast.Name):
        return node.id in _COUNT_NAMES
    return False


def _hardcoded_count_comparisons(src: str, where: str) -> list[str]:
    """找出「把清单条数写死成整数」的比较处（AST 判，剥掉注释与字符串）。

    为什么必须走 AST：本轮的**注释里就写着** `原先写死 >= 33` ——
    字符串匹配会把自己的说明当成缺陷（第 45/47 轮的坑）。
    """
    tree = ast.parse(src)
    hits: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Compare):
            continue
        operands = [node.left] + [c for c in node.comparators]
        for i, opener in enumerate(operands[:-1]):
            closer = operands[i + 1]
            a, b = opener, closer
            lit = a if isinstance(a, ast.Constant) and isinstance(a.value, int) else b
            other = b if lit is a else a
            if not isinstance(lit, ast.Constant) or not isinstance(lit.value, int):
                continue
            if lit.value < _MIN_LITERAL:
                continue
            if _is_count_expr(other):
                hits.append(f"{where}:{node.lineno} 与字面量 {lit.value} 比较")
    return hits


class TestNavCountHasOneSourceOfTruth:
    def test_index_nav_counts_are_non_empty(self):
        """非空性：解析出来的条数得像个样子（否则后面的对账是空转）。"""
        pages, groups = _nav_counts_from_index()
        # 第 179 轮：导航照参考站重排，8 个一级项 / 21 个页面（实测值）
        assert pages >= 21, f"只解析出 {pages} 页 —— 解析器坏了，不是「没问题」"
        assert groups >= 5, f"只解析出 {groups} 个分组 —— 同上"

    def test_every_page_count_ruler_goes_through_the_shared_nav_source(self):
        """接线：数页数的尺子必须 import 共享出口 `NAV_COUNT_JS`。"""
        assert RULERS_COUNTING_PAGES, "登记表为空 —— 这条判据会空转"
        found = set()
        for p in sorted(SCRIPTS.glob("verify_ui_*.py")):
            src = p.read_text(encoding="utf-8")
            if p.name in RULERS_COUNTING_PAGES and "NAV_COUNT_JS" in src:
                found.add(p.name)
        missing = sorted(set(RULERS_COUNTING_PAGES) - found)
        assert not missing, (
            f"这些尺子数页数却没走 scripts/_ui_ruler.NAV_COUNT_JS：{missing} —— "
            "各自写死的数字一定会漂（第 85 轮实测：写 33、事实 41）"
        )

    def test_no_page_count_ruler_hardcodes_the_count(self):
        """不许再把条数写死成整数（第 85 轮的 7 条假失败就是这个写法）。"""
        hits: list[str] = []
        scanned = 0
        for p in sorted(SCRIPTS.glob("verify_ui_*.py")):
            scanned += 1
            hits += _hardcoded_count_comparisons(
                p.read_text(encoding="utf-8"), p.name
            )
        hits += _hardcoded_count_comparisons(_CLIPPED.read_text(encoding="utf-8"),
                                             _CLIPPED.name)
        assert scanned >= _MIN_RULER_FILES, (
            f"只扫到 {scanned} 把浏览器尺子（下限 {_MIN_RULER_FILES}）—— "
            "扫描面静默缩了，这条判据的「没问题」不可信"
        )
        assert not hits, (
            "发现把清单条数写死的比较处（要改成问 `NAV_COUNT_JS`）：\n  "
            + "\n  ".join(hits)
        )

    def test_page_count_floors_match_the_nav(self):
        """对账：尺子里的字面量地板必须逐字等于 `NAV` 的实测条数。"""
        pages, groups = _nav_counts_from_index()
        assert _module_int(_WALK_SRC, "verify_ui_walk.py", "MIN_PAGES") == pages, (
            "verify_ui_walk.MIN_PAGES 与 index.html 的 NAV 页数对不上 —— "
            "加页时两边要一起改"
        )
        assert _module_list_len(_WALK_SRC, "verify_ui_walk.py", "PAGES") == pages
        assert _module_int(_NARROW_SRC, "verify_ui_narrow.py",
                           "NAV_PAGES_FLOOR") == pages
        assert _module_int(_NARROW_SRC, "verify_ui_narrow.py",
                           "NAV_GROUPS_FLOOR") == groups

    def test_deeplink_page_list_matches_the_nav(self):
        """对账：`verify_ui_deeplink.PAGES` 必须覆盖 NAV 的**全部**页面。

        第 85 轮顺带发现：这份清单停在上古的 33 页，另有 8 页一直**没被
        「URL 直达」量过** —— 「清单静默缩小」是「没量成」的另一种写法。
        """
        nav_ids, _ = _nav_ids_from_index()
        listed = set(_module_list(_DEEPLINK_SRC, "verify_ui_deeplink.py", "PAGES"))
        sub = set(_module_list(_DEEPLINK_SRC, "verify_ui_deeplink.py", "SUBPAGES"))
        # 清单 = NAV 的全部页面 + 页内子页（导航里撤下、但仍存在的页面）。
        # 两边都按集合对账：少一个 = 那页从没被 URL 直达量过。
        assert listed == nav_ids, (
            "verify_ui_deeplink.PAGES 与 NAV 对不上："
            f"缺 {sorted(nav_ids - listed)}，多 {sorted(listed - nav_ids)}"
        )
        # 页内子页：既不能混进 NAV 清单（它们不在导航里），也不能是空的
        # —— 空清单等于「这些页面从来没被 URL 直达量过」。
        assert sub and not (sub & nav_ids), (
            f"SUBPAGES 不对：{sorted(sub)}（应为导航外、但存在的页面）"
        )


class TestRulerProbesReferenceRealSymbols:
    """尺子的探针不许引用**页面上不存在**的窗口符号（第 85 轮，同一主题的另一面）。

    `verify_ui_iq.py` ③④ 探的是 `window.__iqPage` —— 那符号在**第 76 轮**
    「表尾统一到共享 `pagerBar`」时就被删掉了。于是探针一跑就抛
    `Cannot set properties of undefined (setting 'offset')`：

      · 退出码是 1（「真的有毛病」），但真相是**尺子坏了** ——
        「没量成」与「被测对象有毛病」又一次同形；
      · 门 D 连跑 8 轮没抓到，因为本机那时跑不了浏览器
        （第 85 轮才发现**其实能跑**：托管解释器 + `.pylibs` + chromium 都在）。

    判据口径：只看 `window.__X` 这一类**显式挂上窗口的探针** ——
    页面源码里有它（定义或赋值），或**尺子自己**在字符串里 `window.__X = …` 造了它，
    两者都算「有来源」。`page.evaluate` 里用到的**词法全局**
    （`NAV` / `PAGER` / `curPageId` 这类顶层 `const`）不在此列，本守卫不去猜。
    """

    def test_window_probes_have_a_source(self):
        page = set(
            re.findall(r"window\.(__[A-Za-z0-9_]+)", INDEX.read_text(encoding="utf-8"))
        )
        assert page, "index.html 里一个 `window.__` 符号都没解析出来 —— 解析器坏了"
        hits: list[str] = []
        scanned = 0
        for p in sorted(SCRIPTS.glob("verify_ui_*.py")):
            scanned += 1
            used, assigned = _probe_symbols_in_strings(p.read_text(encoding="utf-8"))
            for name in sorted(used - assigned - page):
                hits.append(f"{p.name}: window.{name}")
        assert scanned >= _MIN_RULER_FILES, (
            f"只扫到 {scanned} 把浏览器尺子（下限 {_MIN_RULER_FILES}）—— 扫描面静默缩了"
        )
        assert not hits, (
            "这些探针引用了页面上**不存在**的窗口符号（多半是被删/改名了）—— "
            "脚本会红在「尺子坏了」上，而读起来像「被测对象有毛病」：\n  "
            + "\n  ".join(hits)
        )

    def test_dom_id_probes_have_a_source(self):
        """第 90 轮：`window.__` 那一半守住了，**DOM id 这一半还没有**。

        `$('trList')` 这类探针一旦踩空（元素被改名 / 删掉），`$()` 返回 `null`，
        紧跟的 `.value` / `.click()` 抛错 → 退出码 **1**「真的有毛病」，而真相是
        **尺子踩空** —— 与 R85 的 `window.__iqPage`、`$('crCat').value` 是同一个
        缺口的第三种写法。判据口径同 `test_window_probes_have_a_source`：
        页面上有它（静态 `id="…"`，或**动态前缀**如 `fm_`），或**尺子自己**造了它。
        """
        page_src = INDEX.read_text(encoding="utf-8")
        page_ids = _page_static_ids(page_src)
        assert page_ids, "index.html 里一个 `id=\"…\"` 都没解析出来 —— 解析器坏了"
        prefixes = _page_dynamic_id_prefixes(page_src)
        hits: list[str] = []
        scanned = 0
        for p in sorted(SCRIPTS.glob("verify_ui_*.py")):
            scanned += 1
            used, assigned = _probe_dom_ids_in_strings(p.read_text(encoding="utf-8"))
            for name in sorted(used - assigned - page_ids):
                if any(name.startswith(pre) for pre in prefixes):
                    continue
                hits.append(f"{p.name}: $('{name}')")
        assert scanned >= _MIN_RULER_FILES, (
            f"只扫到 {scanned} 把浏览器尺子（下限 {_MIN_RULER_FILES}）—— 扫描面静默缩了"
        )
        assert not hits, (
            "这些探针引用了页面上**不存在**的 DOM id（多半是被删/改名了）—— "
            "`$()` 会返回 null，脚本红在「尺子坏了」上、读起来却像「被测对象有毛病」：\n  "
            + "\n  ".join(hits)
        )


class TestPageSourceFactsMatchNav:
    """页面源码**自己**复述的站点规模，也必须是 `NAV` 的单一来源（第 91 轮）。

    第 85 轮把「尺子里的页数地板」接上了 `NAV`（写 33、事实 41 → 7 条假失败）。
    但**页面源码自己的说明**（`index.html` 注释里那句「33 个页面」「33 个入口」）
    当时没管 —— 同一语义的第二处来源：页数从 33 长到 41 后它们全成了旧数字，
    而**没有任何尺子盯着它们**（读者照注释理解，会以为这个站只有 33 个页面）。
    """

    def test_page_source_scale_claims_match_the_nav(self):
        pages, _groups = _nav_counts_from_index()
        claims = _site_scale_claims(INDEX.read_text(encoding="utf-8"))
        assert len(claims) >= 8, (
            f"只扫到 {len(claims)} 处站点规模复述 —— 扫描面静默缩了，"
            "这条判据的「没问题」不可信"
        )
        bad = [f"第 {ln} 行 写着 {n}" for ln, n in claims if n != pages]
        assert not bad, (
            f"页面源码里有 {len(bad)} 处站点规模与 `NAV` 的 {pages} 页对不上"
            "（加页时这里要一起改，别让注释抱着旧数字）：\n  " + "\n  ".join(bad)
        )


class TestUiLoginUsesTheLoginGate:
    """要在 UI 里登录的尺子，登录入口只能是**登录墙**（第 138 轮）。

    取证（第 138 轮单跑 `verify_ui_permissions.py`）：它在 ⑧ 的第一步就崩 ——
    ``reset_session()`` 清掉 Token 后 reload，然后等「``curPageId`` 已有值」。
    那是**第 126 轮之前**的首屏：应用先画完 41 个页面骨架，再由 401 弹模态登录框。
    第 126 轮把登录换成全屏 ``#afLoginGate``（应用启动前不渲染任何页面、
    ``curPageId`` 恒为空），于是这个等待必然 30 秒超时，整把尺子退码 **1**
    ——「真的有毛病」，而真相是**尺子还停在旧世界里**。门 D 自第 125 轮起
    按用户指令推迟，这一路烂了 12 轮没人发现。

    与第 85/90 轮同族，但方向不同：那不是「id 不存在」（``afLU`` Today 仍在页面里，
    它是会话中途 401 的模态框），而是**「首屏根本走不到那个状态」**。
    所以判据是**顺序**，不是存在性：墙上的提交动作必须先于任何「应用已启动」的等待。
    """

    #: `#afGateUser/afGatePass/afGateGo` 是登录墙；`#afLU/afLP/afLGo` 是应用运行中的模态框。
    _GATE_FILL = re.compile(r'page\d?\.fill\("#afGate(?:User|Pass)"')
    _MODAL_FILL = re.compile(r'page\d?\.fill\("#afL(?:U|P|Go)"')
    _BOOT_WAIT = re.compile(r"""wait_for_function\(\s*"\(\) => typeof curPageId""")

    def _login_rulers(self) -> list[Path]:
        files = [p for p in sorted(SCRIPTS.glob("verify_ui_*.py"))
                 if self._GATE_FILL.search(p.read_text(encoding="utf-8"))]
        assert len(files) >= 2, (
            f"只扫到 {len(files)} 把「在 UI 里登录」的尺子（下限 2：auth + permissions）—— "
            "扫描面静默缩了，本条判据的「没问题」不可信"
        )
        return files

    def test_no_ruler_logs_in_through_the_mid_session_modal(self):
        """首屏唯一入口是墙；填 ``#afLU/#afLP`` 当首屏登录的写法一律算坏。"""
        bad = []
        for p in self._login_rulers():
            src = p.read_text(encoding="utf-8")
            for m in self._MODAL_FILL.finditer(src):
                bad.append(f"{p.name}: {m.group(0)}")
        assert not bad, (
            "这些尺子把「会话中途 401 的模态框」当成首屏登录入口——"
            "登录墙之前应用根本不启动，等待必然超时、整把尺子退 1：\n  " + "\n  ".join(bad)
        )

    def test_the_boot_wait_comes_after_the_gate_submit(self):
        """「应用已启动」的等待必须排在登录提交**之后**（同一函数里的先后关系）。"""
        bad = []
        for p in self._login_rulers():
            src = p.read_text(encoding="utf-8")
            submit = src.find("#afGateGo")
            boot = self._BOOT_WAIT.search(src)
            if boot and (submit < 0 or boot.start() < submit):
                bad.append(f"{p.name}: 等 curPageId 在提交登录之前")
        assert not bad, (
            "这些尺子在登录之前就等「应用已启动」——第 126 轮的登录墙之前"
            "根本没有页面被激活，这条等待只能超时：\n  " + "\n  ".join(bad)
        )

    def test_the_gate_ids_are_real_on_the_page(self):
        """墙的三个 id 必须真的在页面上（尺子与页面同一个来源，第 90 轮的口径）。"""
        page_src = INDEX.read_text(encoding="utf-8")
        ids = _page_static_ids(page_src)
        for name in ("afLoginGate", "afGateUser", "afGatePass", "afGateGo"):
            assert name in ids, f"页面上没有 id「{name}」—— 登录墙改名了，尺子与本判据要一起跟着改"


class TestMissingAdminPasswordIsNoEnv:
    """第 145 轮收 W101：缺 `AF_ADMIN_PASSWORD` 时退 4，不许崩成 1。

    第 144 轮现场：服务起来了、但启动命令没给口令 → 登录 422 → token 为空 →
    请求头成了 ``Bearer `` → ``httpx.LocalProtocolError`` → 退出码 **1**。
    而退出码约定是 4 = 没量成、1 = 量到了缺陷；两者的修法完全相反
    （补环境 vs 修页面），崩在中间就两种都不是。

    这一条只能静态判：真跑要起服务 + 浏览器，而门 D 按用户指令推迟。
    判据看**早退分支存在**且**排在第一次登录之前** —— 只判存在不够，
    分支写在登录之后照样会先崩。
    """

    def test_the_branch_exists(self):
        src = _PERM_RULER.read_text(encoding="utf-8")
        assert re.search(r"if not ADMIN_PASSWORD:\s*\n\s*_RULER\.mark_no_env\(", src), (
            "权限尺子缺口令时没有走 mark_no_env —— 会崩成退出码 1（与「量到缺陷」同形）"
        )

    def test_the_branch_precedes_the_first_login(self):
        src = _PERM_RULER.read_text(encoding="utf-8")
        guard = src.find("if not ADMIN_PASSWORD:")
        assert guard >= 0, "找不到缺口令的早退分支"
        login = src.find('client.post("/api/auth/login"')
        assert login >= 0, "找不到第一次登录调用"
        assert guard < login, (
            "缺口令的早退排在第一次登录之后 —— 422 → 空 token 的崩溃会先发生"
        )
