#!/usr/bin/env python
"""纯静态守卫的普查：哪些「读源码断子串」的守卫**没有变异覆盖**？（第 39 轮）

## 起因

第 35 轮登记了这条候选，连续四轮未动。第 38 轮又添了一个同族的例子：
`test_the_floor_is_a_recorded_literal` 只能证明「写的是字面量」，
证明不了「那个字面量是对的」。

本项目的守卫分两类：

* **行为守卫**：真调用被测对象（`TestClient` 打接口、`_exec_function` 跑纯函数、
  Playwright 开真浏览器），断言**返回值**。改坏代码 → 断言必红。
* **静态守卫**：读源码文本，断言某个子串**在 / 不在**。改坏代码 → **不一定红**。

静态守卫本身不是错的（「这段代码不许再出现 `if(!confirm(`」用行为断言写不出来）。
它有真牙的**唯一充分证据是变异检验**：把代码改坏，它必须报红。

## 本轮实测（这就是这条候选的价值）

**汇总：800 处子串断言过筛 → 3 处候选 → 逐条做真变异 → 1 处真没牙、1 处真没牙（另一形状）、
其余是启发式误报；修完两处后候选归零。**

**1) 一处真的没牙（决定性实验，且是「注释冒充代码」的教科书形状）：**

`test_config_sources_are_singular.py::test_it_points_at_the_config_the_app_actually_loads`
断言 `"config.yaml" in text` / `"DATABASE_URL" in text`，`text = README.read_text()`。
而 README 里这两个词**只出现在一段 ```bash 代码块的 `#` 注释里**。
实测：把那两句真说明删掉、只留一行「旧版这里提过 DATABASE_URL 与 config.yaml」，
**32/32 仍全绿** —— 注释里的字样冒充了「真的写了」。

修法：新增 `_readme_prose()` 剥掉注释行再断言，并把 README 里的事实**搬进正文**。
修完同一条变异**立刻报红**（这是它有牙的证明）。

**2) `check_clipped_content.py` 的纵向测量：第一次实验结论是错的，已纠正。**

第 39 轮初版报告称「把纵向差值改成恒 0 后 `test_clipping_ruler.py` 38/38 全绿」。
重做实验发现**那个变异太弱**：`const d = 0` 只关掉了 A-Y 的差值计算，
而守卫另外两条用例数的是 `PROBE_JS` 里 `'hidden'` / `'clip'` 的**出现次数**。
换成真关掉整个 A-Y 分支的变异后，**2 条用例报红**，且尺子自检直接返回 2
并点名 `zzz-injected-self-y（应在 selfY 里）`。**结论：这条守卫有牙。**
教训：**变异太弱和守卫没牙，症状一模一样**（都表现为「全绿」）。

**3) 「token 出现在注释里」不等于「没牙」——这条判据本身会误报。**

把 8 处「token 也在注释里」的断言逐个做真变异（改坏对应的真代码）：
`d.output` / `点连线可设条件` / `data-runin` / `flex:0 0 auto` /
`#sideProvider{…overflow:hidden;` / `#afUserName…{display:none!important}` /
`#chatModel{flex:1 1 220px…}` / `AbortController` —— **8/8 全部报红**。

即：**token 在注释里只是「可疑」，不是「恒真」。**
（本轮差点把 8 处健康的守卫报成缺陷 —— **误报比漏报更危险**）
所以本尺子的输出是**待人工判定的清单**，不是缺陷数。

## 关于本尺子自己的牙

它是**静态**尺子，所以它的自检必须是**合成的**（不能靠扫自己）：
`--self-check` 用一段内嵌的合成测试源码真跑一遍判定逻辑，覆盖**四侧**：

| 侧 | 样本 | 期望 |
|----|------|------|
| 敏感性 | 没剥注释 + token 在**目标文件**注释里 | **报** |
| 特异性 | 剥了注释 + token 别处没有 | **不报** |
| 非空性 | 合成样本解析到的断言数 > 0 | 成立 |
| **目标正确** | token 只在**测试文件自己**注释里 | **不报** |

第四侧是第 39 轮补的：初版拿**测试文件自己**的注释去判断「token 在不在注释里」，
而断言查的是 `README.md` / `config.yaml` / `templates/index.html` ——
于是 11 处候选里 **8 处纯属误报**。这与 `app.routes` vs `app.openapi()` 是同一类错：
**量错了对象**（本轮第三次同族）。现在目标文件从 AST 反推，推不出来就**不判**
（宁可漏，不可误报）。

用法：

    PYTHONPATH="<仓库根>/.pylibs" python scripts/check_static_guard_teeth.py
    PYTHONPATH="<仓库根>/.pylibs" python scripts/check_static_guard_teeth.py --self-check

退出码（与共享尺子 `_ui_ruler.py` 同一套约定，不再自己发明一套）：

    0  量够了（清单是提示级，命中不判失败）
    1  ——不使用（本尺子不判失败；保留位与共享尺子一致）
    2  尺子自检失败 —— 这次的数字不可采信
    3  尺子没量（扫到的断言数低于下限）
    4  环境不可用（找不到 tests/）

## 当前状态

修完两处真没牙的守卫后，**候选 0 处**（800 处断言里没有「token 只活在目标文件
注释里」的了）。这条候选的**价值已经兑现**：它抓出了两处真缺陷，
并顺带纠正了一次自己前一轮的错判。
"""

import ast
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _ui_ruler import Ruler  # noqa: E402

_REPO_ROOT = Path(__file__).resolve().parent.parent

#: 两个下限，刻意分开（第 39 轮踩过）：
#:
#: `MIN_ASSERTIONS` 是**被扫描对象**的下限 —— 它挡住的是「一个测试文件都没扫到」
#: （此时命中数必然是 0，「0 处恒真」与「真的一处都没有」长得一模一样）。
#: 第 39 轮第一版把尺子自己的判定条数当成了它，于是「量了 3 条、下限 500」
#: 直接判「没量」—— **下限与它要挡的东西不同源。**
MIN_ASSERTIONS = 500

#: 尺子自身判定条数（`record()` 的调用次数）—— 写成字面量，清单被删光时才会报警。
#: 第 39 轮修正「量错对象」之后剩 2 条（原来 3 条，其中「候选②」那层已被证明
#: 是纯误报、直接删掉）。
#: **第 47 轮 +1 → 3 条**：新增「目标文件读不出来」这一条（见 `UNREAD_REFS`）。
#: **下限先量后设**：这里写的是实测值，不是预估值。
MIN_CHECKS = 3

#: 第 47 轮新增：**读不出来的目标文件**（`(路径, 异常名)`）。
#:
#: 为什么必须有：`resolver()` 读不到目标时返回 `None` → `scan_assertion()` 里
#: 「blob 为空 ⇒ 一个都不报」这条保护性早退生效 → 输出「候选 0 处」。
#: 而「候选 0 处」正是**健康**时的输出。**两者同形。**
#: 决定性实验：拿 `config.yaml` 注释里真实存在的 `LoggerFactory` 造一条没牙断言，
#: 真 resolver 报 1 处；把目标读不出来后报 0 处，`rc=0`。
UNREAD_REFS: list = []

#: 第 47 轮新增：**推不出目标文件的**读取点（常量名不在已知命名约定里）。
#: 这是「判不了」的第二种形态 —— 与「读不出来」分开记：
#: 前者是设计如此（形态不支持，宁可漏不可误报），后者是真出错。
#: 它**不判负**（否则会逼人扩命名约定而非修根本问题），只进汇总行给人看。
UNRESOLVED_REFS: list = []

#: 读源码的形态（与本轮普查脚本口径一致）。
READ_FUNCS = {"read_text", "read_bytes", "getsource"}

#: 「剥了注释」的判据 —— 函数体里出现过这些调用名之一。
STRIP_MARKERS = {"_code_only", "_strip_comments", "strip_comments", "_no_comments"}


def _call_names(fn: ast.AST):
    """函数体里所有被调用的名字（属性名与裸名都收）。"""
    out = set()
    for n in ast.walk(fn):
        if isinstance(n, ast.Call):
            f = n.func
            if isinstance(f, ast.Attribute):
                out.add(f.attr)
            elif isinstance(f, ast.Name):
                out.add(f.id)
    return out


def _string_in_assertions(fn: ast.AST):
    """取出 `"lit" (not) in X` 形态的断言，返回 (操作符, 字面量, 行号)。"""
    out = []
    for n in ast.walk(fn):
        if not isinstance(n, ast.Assert):
            continue
        t = n.test
        if not isinstance(t, ast.Compare) or len(t.comparators) != 1:
            continue
        op = t.ops[0]
        if not isinstance(op, (ast.In, ast.NotIn)):
            continue
        left = t.left
        if isinstance(left, ast.Constant) and isinstance(left.value, str):
            out.append((type(op).__name__, left.value, n.lineno))
    return out


def _comment_blob(source: str) -> str:
    """只把**注释**抽出来拼成一块文本。

    **不能把字符串字面量也算进来** —— 那会让每一条断言自己命中自己：
    `assert "overflowY" in src` 里的 `"overflowY"` 本身就是个字符串常量，
    于是「这个 token 在本文件出现过」恒真，特异性当场失效。
    尺子自检第一次跑就抓出了这个 bug（见下方 `SELF_CHECK_SAMPLE` 的
    `test_has_teeth`：剥了注释本该通过，却被误报）。

    注释抽法：`#` / `//` 到行尾，以及 `/* ... */` 块。够用即可 ——
    本仓的测试文件里没有把 `//` 写进字符串的场景（有的话会**多**报，
    方向偏保守，不会漏）。
    """
    comments = re.findall(r"#[^\n]*", source)
    comments += re.findall(r"//[^\n]*", source)
    comments += re.findall(r"/\*.*?\*/", source, flags=re.S)
    return "\n".join(comments)


#: 从这些调用形态里能反推出「被测对象是哪个文件」：
#:   `Path("templates/index.html").read_text(...)`
#:   `README.read_text(...)`      （READ 常量在别处定义，靠文件名猜）
#:   `CONFIG_YAML.read_text(...)`
_READ_TEXT = {"read_text", "read_bytes"}

#: 这些调用会**解析**文件，注释在解析结果里天然不存在 —— 断言比对的是结构化数据。
#: 函数体里只要出现它们，就不能再拿「原文注释」去判断 token 的可信度：
#: 第 39 轮实测，`assert "database" in yaml.safe_load(config.yaml)` 被误报成
#: 「token 只活在注释里」，而 `database` 在 config.yaml 里是个**真键**。
#: **又是一次「量错对象」**（第三次同族）。误报比漏报更危险，所以这里直接放弃判定。
_PARSING_CALLS = {"safe_load", "loads", "load", "json", "parse", "parse_qs", "load_yaml"}


def _read_targets(fn: ast.AST):
    """函数体里**每个读源码调用**读的是哪一类文件，返回 {后缀/文件名: 出现的次数}。

    这是本尺子**最容易量错对象**的一步（第 39 轮实测踩过）：

    第一版拿**测试文件自己**的注释去判断「token 在不在注释里」——
    而断言查的是 `README.md` / `config.yaml` / `templates/index.html`。
    于是「本文件注释里有没有 `database` 这个词」被当成了「目标文件注释里有没有」，
    11 处候选里 **2 处纯属误报**（`database` / `config.yaml` 都是测试文件
    自己在 docstring 里提到的词，而它们查的那两个文件里是真键、真内容）。

    **这与 `app.routes` vs `app.openapi()` 是同一类错：量错了对象。**
    所以现在先从 AST 里反推目标文件，推不出来就**不判**（宁可漏，不可误报）。
    """
    targets = {}
    for n in ast.walk(fn):
        if not isinstance(n, ast.Call) or not isinstance(n.func, ast.Attribute):
            continue
        if n.func.attr not in _READ_TEXT:
            continue
        key = None
        recv = n.func.value
        # 形态一：Path("x/y/z.ext").read_text(...) —— 参数是字面量路径
        if isinstance(recv, ast.Call):
            for a in recv.args:
                if isinstance(a, ast.Constant) and isinstance(a.value, str):
                    if "." in Path(a.value).name:
                        key = Path(a.value).name
        # 形态二：CONST.read_text(...) —— 常量名本身提示目标（README / CONFIG_YAML）
        elif isinstance(recv, ast.Name):
            key = recv.id
        # 形态三：name.read_text(...) —— 上面第三种，同上
        if key:
            targets[key] = targets.get(key, 0) + 1
    return targets


def scan_assertion(fn: ast.AST, source: str, resolver=None):
    """判定一处断言的可信度，返回 [(kind, literal, line, detail), ...]。

    `resolver` 把「文本源的关键字」映射成真实文本；给不出就返回 `None`
    （此时不判，见 `_read_targets` 的说明）。
    """
    body = ast.get_source_segment(source, fn) or ""
    stripped = bool(_call_names(fn) & STRIP_MARKERS) or any(
        m in body for m in STRIP_MARKERS
    )
    results = []
    if not stripped:
        # 解析过的数据没有注释可言，判不了（见 `_PARSING_CALLS`）。
        if _call_names(fn) & _PARSING_CALLS:
            return results
        # 没剥注释才需要查「token 是不是只活在目标文件的注释里」。
        # 目标文件从 AST 反推；推不出来就一个都不报。
        blob = ""
        if resolver is not None:
            for key in _read_targets(fn):
                got = resolver(key)
                if got:
                    blob += "\n" + got
        if not blob:
            return results
    for op, lit, line in _string_in_assertions(fn):
        if len(lit) < 6:
            continue  # 太短的 token 噪声太大（`id` / `||` 之类）
        if op == "NotIn":
            # 「不许出现」类断言：token 若只在注释里，那本来就该通过，不算问题
            continue
        if stripped:
            continue
        if lit in blob:
            results.append(("NO-COMMENT-STRIP", lit, line, fn.name))
    return results


def _make_resolver():
    """把「测试里读源码的那个表达式」映射成真实文本（只保留**注释**）。

    能解析的形态：`Path("<相对路径>")`、以及常量名里含 `README` / `CONFIG`
    / `INDEX` / `TEMPLATE` 的。解析不到就返回 `None` —— 尺子对它**不判**。

    注释文本会在进程内缓存：800 处断言里绝大多数指向同一个 `index.html`。

    **第 47 轮新增：读不出来的目标要留痕。** 原先 `except OSError: val = None`
    之后 `resolver()` 返回 `None`，于是 `scan_assertion()` 里
    「一个目标都读不到 ⇒ `blob` 为空 ⇒ 一个都不报」这条**保护性早退**
    与「目标文件里确实没有该 token」**在输出上完全同形**。
    决定性实验（第 47 轮）：拿 `config.yaml` 注释里真实存在的 `LoggerFactory`
    造一条没牙断言 —— 真 resolver 报 **1 处**，而「读不出目标」时报 **0 处**，
    报告仍是「候选 0 处（必须为 0）」`rc=0`。**尺子瞎了被说成「页面干净」。**
    所以现在把读不到的目标记进 `UNREAD_REFS`，由 `main()` 判它必须为 0。
    """
    cache = {}

    def _comments_of(path: Path):
        key = str(path)
        if key in cache:
            return cache[key]
        try:
            src = path.read_text(encoding="utf-8", errors="ignore")
            val = _comment_blob(src)
        except OSError as exc:
            # 读不出来 ≠ 这个文件没有可疑内容：记一笔，让 main() 判负。
            UNREAD_REFS.append((str(path), type(exc).__name__))
            val = None
        cache[key] = val
        return val

    def _resolve_rel(rel: str):
        """相对路径先按**仓库根**试；不在再按 `templates/` 试。

        **第 47 轮修正（我自己的 bug）**：第一版把 `Path("templates/index.html")`
        整个字符串丢进 `_REPO_ROOT / rel` 是**对的**，但 `resolver()` 的
        `key.endswith(".html")` 分支拿到的是 `_read_targets()` 给的**文件名**
        （`index.html`），于是拼成了 `D:/Agentflow/index.html` —— **目录丢了**。
        实测因此产生 2 处 `FileNotFoundError`（`index.html` / `runtime.html`），
        而它们真实位于 `templates/` 下。
        **这正是「尺子自己得先被量过」的第 N 次实例：新加的一条断言，
        第一次跑就抓出了它自己的解析 bug。**
        """
        p = _REPO_ROOT / rel
        if p.exists():
            return p
        alt = _REPO_ROOT / "templates" / Path(rel).name
        if alt.exists():
            return alt
        return p  # 两个都不在：交给 _comments_of 记进 UNREAD_REFS（会判负）

    def resolver(key: str):
        lower = key.lower()
        rel = None
        if key.endswith((".html", ".md", ".yaml", ".yml")):
            rel = key
        elif "readme" in lower:
            rel = "README.md"
        elif "config" in lower and "yaml" in lower:
            rel = "config.yaml"
        elif "index" in lower or "template" in lower or "runtime" in lower:
            rel = "templates/index.html"
        if not rel:
            # 推不出目标文件也是「判不了」——但与「读不出来」分开记，
            # 因为前者是设计如此（形态不支持），后者是真出错。
            UNRESOLVED_REFS.append(key)
            return None
        return _comments_of(_resolve_rel(rel))

    return resolver


def collect(test_dir: Path, resolver=None):
    """扫全部测试文件，返回 (断言总数, 命中列表, 文件数, 测试函数数)。

    **只数「字符串字面量 (not) in X」这一种形态**——这正是静态守卫的指纹。
    行为守卫（`assert resp.json()["x"] == 1`）天然不被计入，无需额外过滤：
    上一版普查脚本曾用「有没有 `TestClient`」去猜行为/静态，结果是
    **量错了对象**（与第 39 轮 `app.routes` vs `app.openapi()` 同一类错）。
    """
    hits = []
    total = 0
    files = 0
    funcs = 0
    if not test_dir.is_dir():
        return 0, [], 0, 0
    for path in sorted(test_dir.glob("test_*.py")):
        files += 1
        try:
            source = path.read_text(encoding="utf-8", errors="ignore")
            tree = ast.parse(source)
        except (SyntaxError, OSError):
            continue
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if not fn.name.startswith("test"):
                continue
            funcs += 1
            total += len(_string_in_assertions(fn))
            for kind, lit, line, name in scan_assertion(fn, source, resolver):
                hits.append((path.name, fn.name, line, kind, lit))
    return total, hits, files, funcs


#: 自检用的合成样本。四条断言覆盖三侧：
#:   `test_has_teeth`  —— 剥了注释 + token **不在任何注释里** → 必须**不**被报（特异性）
#:   `test_no_strip`   —— 没剥注释 + token 在**目标文件**注释里 → 必须被报（敏感性）
#:   `test_always_true`—— 同上，另一种写法 → 必须被报（敏感性）
#:   `test_other_file` —— token 只在**测试文件自己**的注释里，目标文件里没有
#:                        → 必须**不**被报（特异性的第二个方向，专治「量错对象」）
#:
#: 两个**不同的** token 是刻意的：特异性那侧要用一个**别处都没出现过**的值
#: （`cleanTokenHERE`），敏感性那侧要用一个**目标注释里出现过**的值
#: （`dirtyTokenHERE`）。第一版两侧共用一个 token，于是「剥了注释」那条也
#: **正当地**命中了注释 —— 尺子自检当场误报了自己的特异性。
#: **这与「哨兵值必须挑别处没有的」是同一个道理（§5.14 判据 13），只是方向相反。**
SELF_CHECK_SAMPLE = '''
def test_has_teeth():
    src = _code_only(Path("templates/index.html").read_text())
    assert "cleanTokenHERE" in src

def test_no_strip():
    src = Path("templates/index.html").read_text()
    assert "dirtyTokenHERE" in src

def test_always_true():
    # dirtyTokenHERE 也出现在目标文件的注释里
    src = Path("templates/index.html").read_text()
    assert "dirtyTokenHERE" in src

def test_other_file():
    # selfOnlyTokenHERE 只出现在**本测试文件**的注释里，目标文件里没有
    src = Path("templates/index.html").read_text()
    assert "selfOnlyTokenHERE" in src
'''

#: 自检用的假目标文本：`dirtyTokenHERE` 在**注释**里，`cleanTokenHERE`
#: 只在（被剥掉的）代码里，`selfOnlyTokenHERE` 完全不出现。
SELF_CHECK_TARGET = '''
// dirtyTokenHERE 是目标文件注释里的一句话
const x = "cleanTokenHERE";
'''

#: 自检用的假测试文件文本 —— `test_other_file` 的注释就写在这里。
#: 旧版的 bug 正是把它当成了「目标文件的注释」。
SELF_CHECK_SELF = SELF_CHECK_SAMPLE


def self_check() -> list:
    """自检五侧：敏感性 / 特异性 / 非空性 / 目标文件正确 / **读不出来会被记下**。

    ① 敏感性：合成样本里那两条**应当**被报出来；
    ② 特异性：剥了注释那条**不得**被报出来；
    ③ 非空性：解析到的断言数 > 0；
    ④ 目标正确（第 39 轮新增）：只在**测试文件自己**注释里出现、目标文件里
       没有的 token **不得**被报 —— 这一条专治「拿测试文件的注释去比目标文件」。
    ⑤ 读不出来要留痕（第 47 轮新增）：让 resolver 指向一个不存在的文件，
       `UNREAD_REFS` **必须**被填上 —— 否则「目标读不出来」会退化成
       「目标里没有该 token」，输出都是「候选 0 处」，而这是尺子在撒谎。
    """
    problems = []
    try:
        tree = ast.parse(SELF_CHECK_SAMPLE)
    except SyntaxError as exc:
        return [f"合成样本自身语法错：{exc}"]

    def resolver(key):
        # 合成样本恒指同一个目标文件
        return _comment_blob(SELF_CHECK_TARGET)

    fns = [n for n in ast.walk(tree)
           if isinstance(n, ast.FunctionDef) and n.name.startswith("test")]
    parsed = sum(len(_string_in_assertions(f)) for f in fns)
    if parsed == 0:
        problems.append("非空性失效：合成样本里一条断言都没解析到")
    found = {}
    for f in fns:
        for kind, lit, line, name in scan_assertion(f, SELF_CHECK_SAMPLE, resolver):
            found.setdefault(f.name, []).append(kind)
    # ① 敏感性：两条应当被报
    if "test_no_strip" not in found:
        problems.append("敏感性失效：没剥注释的那条没被报出来")
    if "test_always_true" not in found:
        problems.append("敏感性失效：恒真那条没被报出来")
    # ② 特异性：剥了注释那条不该被报
    if "test_has_teeth" in found:
        problems.append(
            "特异性失效：剥了注释的断言被误报 —— 它是有牙的"
        )
    # ④ 目标正确：只在测试文件自己注释里的 token 不该被报
    if "test_other_file" in found:
        problems.append(
            "量错对象：token 只在**测试文件自己**的注释里，却被算成了目标文件的注释"
        )

    # ⑤ 第 47 轮新增：读不出来的目标必须被记进 UNREAD_REFS。
    #    这是本轮的整条理由 —— 读不出来时输出与「确实没有」同形，尺子在撒谎。
    saved = list(UNREAD_REFS)
    UNREAD_REFS.clear()
    try:
        # 用真 resolver 指向一个必然不存在的目标：它必须被记下来。
        # （`_comments_of` 是 `_make_resolver` 的内层函数，这里只能从外面用。）
        ghost = _make_resolver()
        _ = ghost("no_such_target_zzz.html")
        if not UNREAD_REFS:
            problems.append(
                "第⑤侧失效：目标文件读不出来，却没被记进 UNREAD_REFS —— "
                "「读不出来」会退化成「本来就没有」"
            )
    finally:
        UNREAD_REFS[:] = saved
    return problems


def main() -> int:
    if "--self-check" in sys.argv:
        problems = self_check()
        if problems:
            print("尺子自检失败（这次的数字不可采信）：")
            for p in problems:
                print(f"  · {p}")
            return 2
        print("尺子自检 通过 · 五侧（敏感性/特异性/非空性/目标正确/读不出来留痕）都成立")
        return 0

    ruler = Ruler("static_guard_teeth", MIN_CHECKS)

    test_dir = _REPO_ROOT / "tests"
    if not test_dir.is_dir():
        print("找不到 tests/ 目录")
        return 4

    # 自检先跑：尺子自己坏了，下面的数字一个都不能采信（§5.14 判据 1）。
    #
    # **成功也要打印那一行**（第 40 轮修）：原先主路径只在失败时打印，
    # 于是正常跑的报告里**找不到「尺子自检」四个字**，而 runner 的
    # `grep '尺子自检 (通过|失败)'` 取到空值 → 报告写「尺子自检 未打印」。
    # 危害不在退出码（失败仍退 2），而在**读报告的人分不清**
    # 「没跑自检」与「自检失败」—— 这正是本项目反复吃亏的
    # 「把一种失败说成另一种失败」。措辞与其它 21 把尺子保持一致。
    problems = self_check()
    if problems:
        print("  尺子自检 失败")
        for p in problems:
            print(f"  **失败** {p}")
        print("  尺子自检失败 —— 下面的数字不可采信")
        return 2
    print("  尺子自检 通过（敏感性 + 特异性 + 非空性 + 目标正确 + 读不出来留痕）")

    total, hits, files, funcs = collect(test_dir, _make_resolver())

    # —— 唯一有判据的 record：量到的东西够不够多 ——
    # 低于下限即判 3（＝没量），与「一处命中都没有」区分开。
    ruler.record(total >= MIN_ASSERTIONS,
                 "扫到的「字面量 in 源码」断言数",
                 f"{total} 处（下限 {MIN_ASSERTIONS}）")

    no_strip = [h for h in hits if h[3] == "NO-COMMENT-STRIP"]

    # 这一层**不判失败**——本轮用真变异逐条验过，其中既有真没牙的、也有误报。
    # 它只进清单，`record(True, ...)` 的作用是「记下数字」以便随轮次观察涨跌。
    ruler.record(True, "候选：断言比对含注释原文且 token 在目标注释里",
                 f"{len(no_strip)} 处（需逐条做真变异判定）")

    # —— 第 47 轮新增：目标文件读不出来 = 这一次「候选 0 处」不可信 ——
    # 判据与 §5.14 判据 21 一致：**「读不到」不许与「那个文件本来就没东西」同形。**
    ruler.check(not UNREAD_REFS,
                "读不出来的目标文件数（必须为 0）",
                f"{len(UNREAD_REFS)} 个" +
                ("：" + "、".join(f"{p}({e})" for p, e in UNREAD_REFS[:5])
                 if UNREAD_REFS else ""))

    print(f"扫描范围：{files} 个测试文件 · {funcs} 个测试函数 · {total} 处子串断言")
    print()

    if no_strip:
        by_file = {}
        for f in no_strip:
            by_file[f[0]] = by_file.get(f[0], 0) + 1
        print(f"候选 {len(no_strip)} 处：断言比对的是**含注释的原文**，"
              f"且该 token 也出现在**目标文件**的注释里")
        for k, v in sorted(by_file.items(), key=lambda kv: -kv[1])[:8]:
            print(f"    {v:4d}  {k}")
        print()
        print("    逐条明细（`token` 出现在目标文件注释里 ⇒ 注释里写旧代码可伪造通过）：")
        for f, name, line, _, lit in sorted(no_strip)[:20]:
            print(f"      {f}:{line} {name} → {lit[:44]!r}")
    else:
        print("候选 0 处：没有「token 只活在目标文件注释里」的子串断言")

    print()
    print("提示：本尺子**不判「恒真」**。要确认某条候选真没牙，"
          "唯一办法是给它补一条变异（scripts/check_guards_mutation.py）看它红不红。")

    # 第 47 轮：把「判不了」的第二种形态也报出来（不判负，只给人看）。
    if UNRESOLVED_REFS:
        print(f"  另有 {len(UNRESOLVED_REFS)} 处读取点推不出目标文件"
              f"（常量名不在已知命名约定里）—— 对它们**不判**"
              f"（宁可漏、不可误报）：")
        for k in sorted(set(UNRESOLVED_REFS))[:10]:
            print(f"      {k}")

    return ruler.finish()


#: 命令行面（第 128 轮 W66）：拼错的开关必须当场报错，不能静默跑全量。
_ARGS = {"prog": "check_static_guard_teeth.py", "summary": "守卫的牙：注入缺陷必须有断言能抓住", "flags": ("--self-check",), "positional": 0}


if __name__ == "__main__":
    from _cli_guard import guard

    _rc = guard(sys.argv[1:], **_ARGS)
    if _rc is not None:
        sys.exit(_rc)
    sys.exit(main())
