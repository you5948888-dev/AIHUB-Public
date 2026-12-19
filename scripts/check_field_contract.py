#!/usr/bin/env python
"""前端读的字段名，后端这个接口到底有没有？

第 18 轮新增。起因：「反思评估」页读 `r.score`，而后端返回的是 `quality_score`，
于是整块分数卡片**从来没有渲染过**——没有报错、没有空态，就是永远不出现。

这类缺陷（**前端读的字段名后端没有**）有三个特点，所以值得机械排查：
1. 静默——JS 读 `undefined` 不报错，只是条件恒假；
2. 局部——只影响那一个卡片，页面其余部分正常，人工走查很容易漏；
3. 面广——凡是「接口返回对象 → 界面取字段」的地方都可能中招。

## 为什么不能只查 OpenAPI

本项目绝大多数接口返回裸 dict（`{"status":..., "data":...}`），
OpenAPI 里响应 schema 是空的 `{}`，从它取不到字段名。

所以本脚本走**源码**这条路：

1. 扫 `app/api/*.py`，把 `@router.<method>("<path>")` 与其后的路由函数对上，
   函数体里的字典字面量键名就是该接口「可能返回的字段」；
2. 函数体里若调用了 `X.to_dict()`，把那个 `to_dict` 的键名也算进来
   （数据类的结果都从这里出）；
3. 扫 `templates/index.html` 里 `X = unwrap(await <verb>('<url>'))` 的赋值点，
   收集随后一小段里 `X.字段` 的读取；
4. 报出**该接口的键名集合里没有**的字段。

**这是启发式检查，命中即「可疑」而非「确诊」**：
动态拼出来的 URL、数组元素、嵌套更深的响应都会带来噪声，需要人工逐条判。

**第 33 轮补上尺子自检**（判据同第 32 轮）：这把尺子报「没有发现」时，
原先无法区分「真的没问题」与「这把尺子根本不工作」。
现在 ``load_endpoints()`` / ``scan()`` 都接受路径参数，自检在一个临时目录里
搭一份**合成的前端 + 合成接口**，同时验三件事——
**敏感性**（已知缺失的字段必须被报出来）、**特异性**（后端确实返回的字段
不能被误报）、**非空性**（这次读取必须真的对上了某个接口，
否则「特异性」会因为「什么都没匹配上」而假通过）。自检失败则整轮结论作废。

用法：
    python scripts/check_field_contract.py
    python scripts/check_field_contract.py --self-check

**退出码约定**（第 40 轮起接共享尺子 `scripts/_ui_ruler.py`，**不再自己发明一套**）：

- ``0`` = 量够了且无失败（可疑字段是**提示级**，不判失败）；
- ``1`` = 有失败（本尺子目前不产生「失败」档，保留位与共享尺子一致）；
- ``2`` = **尺子自检失败**，结论作废；
- ``3`` = **尺子没量**：扫到的字段读取处数低于 ``MIN_READS`` ——
  此时「可疑 0 处」与「一个字段都没扫到」不可分；
- ``4`` = 环境不可用。

## 第 40 轮：为什么必须接共享尺子

第 34 轮把 18 个 ``verify_ui_*.py`` 接到共享尺子，第 39 轮又接了
``check_static_guard_teeth.py``，但**本尺子一直自造判定**：

- 它的收尾是 ``return 1 if bad else 0`` —— **没有下限**。
  扫到的字段读取处数是 **251**（实测），若哪天正则失效、一处都扫不到，
  ``bad`` 也必然是 0，于是它**返回 0 报「干净」**。
  **「尺子瞎了」与「页面干净」输出完全相同**（第 34 轮踩过的同一个坑）。
- 「可疑 == 16」这个数字**活在 ``verify_ui_all.sh`` 里**，尺子自己不知道。
  runner 判的是「可疑数变没变」，于是**把「尺子坏了」显示成「数字变了」**——
  正是本项目反复吃亏的「把一种失败说成另一种失败」。

现在把「读取处数」写成 ``record()`` 的**下限锚点**（``MIN_READS``），
「可疑数」写成提示级记录。下限**先量后设**：251 是现场实测值。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts._ui_ruler import Ruler  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
INDEX = ROOT / "templates" / "index.html"
API_DIR = ROOT / "app" / "api"

#: 扫到的「前端字段读取」处数下限（第 40 轮现场实测 **251**，留余量取 240）。
#:
#: 为什么锚在**这个**数而不是「可疑数」：可疑数是启发式产物，它会因为
#: 接口多返回一个键、前端少读一个字段而自然涨落；而「扫到多少处读取」
#: 只反映**扫描器本身还活着没有**。下限锚在扫描量上，才挡得住「正则烂了」。
MIN_READS = 240

#: 尺子自身的判定条数（`record()` 调用次数），写成字面量。
#: 清单被删光时 `finish()` 会判「没量」（退出码 3）。
MIN_CHECKS = 4

#: 第 46 轮新增：**读不出来的文件**（`(路径, 异常名)`）。
#:
#: 为什么要有这个全局量：`_to_dict_keys()` / `_function_keys()` / `load_endpoints()`
#: 三处原本写的是 `except (OSError, UnicodeDecodeError): continue` ——
#: 也就是「这个文件读不了，就当它不存在，换下一个」。
#: 后果是**「读不到」与「没有可疑字段」长得一模一样**：实测把一个 API 文件
#: 移走，尺子照旧打印「尺子判定：通过」`rc=0`，扫到的处数一个不少。
#: 现在改成记进这里，由 `main()` 判「必须为 0」。
UNREAD_FILES: list = []

# 前端读到的这些「字段」是 JS 原生属性 / 常见工具字段，不算缺陷
WHITELIST = {
    "length", "map", "filter", "find", "forEach", "join", "slice", "indexOf",
    "includes", "push", "concat", "sort", "reduce", "some", "every", "split",
    "trim", "toLowerCase", "toUpperCase", "replace", "startsWith", "endsWith",
    "toString", "toFixed", "valueOf", "hasOwnProperty", "constructor",
    "then", "catch", "finally", "keys", "values", "entries", "flat", "pop",
    "shift", "unshift", "splice", "reverse", "repeat", "padStart", "padEnd",
    "name", "message", "stack", "status", "code", "detail", "data",
}

# 路由装饰器：@router.get("/x/{y}", ...) —— 变量名不一定是 router（还有 marketplace_router）
ROUTE = re.compile(
    r"""@(\w+)\.(get|post|put|delete|patch)\(\s*["']([^"']+)["']""",
    re.IGNORECASE,
)
# 路由器声明：router = APIRouter(prefix="/api/xxx", ...)
ROUTER_DECL = re.compile(r"""(\w+)\s*=\s*APIRouter\(([^)]*)\)""")
# 函数定义
DEF = re.compile(r"^(?:async\s+)?def\s+(\w+)\s*\(", re.MULTILINE)
# 字典字面量键名
DICT_KEY = re.compile(r"""["']([A-Za-z_][A-Za-z0-9_]*)["']\s*:""")
# 形如 result.to_dict()
TO_DICT = re.compile(r"(\w+)\.to_dict\(\)")


def _to_dict_keys() -> dict[str, set[str]]:
    """全仓所有 `def to_dict` 的返回键，按「类名.方法」不确定，用方法体近似。

    第 46 轮：读不出来的文件**不再静默跳过**——记进 `UNREAD_FILES`
    （模块级累加器），由 `main()` 作为一条判据报出来。
    原先 `except ...: continue` 会让「少读了一个文件」与「那个文件本来就没东西」
    在输出上完全同形。
    """
    keys: set[str] = set()
    for py in (ROOT / "app").rglob("*.py"):
        try:
            text = py.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            UNREAD_FILES.append((str(py), type(exc).__name__))
            continue
        for m in re.finditer(r"\n    def to_dict\(self\)[^\n]*:\n", text):
            start = m.end()
            # 到下一个同级 def 或文件末尾
            nxt = re.search(r"\n    def ", text[start:])
            body = text[start : start + (nxt.start() if nxt else 4000)]
            keys |= set(DICT_KEY.findall(body))
    return keys


FUNC_DEF = re.compile(r"^[ \t]*(?:async\s+)?def\s+(\w+)\s*\(", re.MULTILINE)
CALL = re.compile(r"\b(\w+)\s*\(")


def _function_keys() -> dict[str, set[str]]:
    """全仓每个函数的「返回的字典键名」近似值（按函数体里的字典字面量）。

    为什么需要它：很多路由自己不拼字典，而是调 `_doc_to_dict(doc)`、
    `list_response(...)` 之类的助手。不把助手的键算进来，
    就会把「界面读的字段」误报成「后端没有」。
    """
    out: dict[str, set[str]] = {}
    for py in (ROOT / "app").rglob("*.py"):
        try:
            text = py.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            UNREAD_FILES.append((str(py), type(exc).__name__))
            continue
        defs = list(FUNC_DEF.finditer(text))
        for i, d in enumerate(defs):
            end = defs[i + 1].start() if i + 1 < len(defs) else len(text)
            out.setdefault(d.group(1), set()).update(
                DICT_KEY.findall(text[d.end() : end])
            )
    return out


def load_endpoints(api_dir: Path | None = None) -> list[tuple[str, str, set[str]]]:
    """返回 [(method, 路径正则, 该接口的字段名集合)]。

    参数默认取 ``None`` 而不是直接写 ``= API_DIR``：
    **默认参数在函数定义时求值**，写成 ``= API_DIR`` 会把模块全局
    钉死在 import 那一刻，于是既有的 `monkeypatch.setattr(tool, "API_DIR", ...)`
    这条注入口就失效了（第 33 轮实测：同一个坑在 ``scan()`` 上
    直接打破了一条既有守卫 `test_scan_bounds_reads_by_statement`）。
    """
    api_dir = API_DIR if api_dir is None else api_dir
    shared = _to_dict_keys()
    func_keys = _function_keys()
    endpoints: list[tuple[str, str, set[str]]] = []
    for py in sorted(api_dir.glob("*.py")):
        try:
            text = py.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            UNREAD_FILES.append((str(py), type(exc).__name__))
            continue
        routes = list(ROUTE.finditer(text))
        defs = list(DEF.finditer(text))
        # 本文件里每个路由变量自己的前缀
        prefixes: dict[str, str] = {}
        for dm in ROUTER_DECL.finditer(text):
            var, args = dm.group(1), dm.group(2)
            pm = re.search(r"""prefix\s*=\s*["']([^"']*)["']""", args)
            prefixes[var] = pm.group(1) if pm else ""
        for i, rm in enumerate(routes):
            rvar, method, path = rm.group(1), rm.group(2).lower(), rm.group(3)
            full = prefixes.get(rvar, "") + path
            # 该路由对应的函数体：从装饰器之后的第一个 def 起，到下一个装饰器为止
            end = routes[i + 1].start() if i + 1 < len(routes) else len(text)
            nxt_def = next((d for d in defs if d.start() > rm.end()), None)
            if nxt_def is None or nxt_def.start() > end:
                continue
            body = text[nxt_def.start() : end]
            keys = set(DICT_KEY.findall(body))
            if TO_DICT.search(body):
                keys |= shared
            # 助手函数调用的键也算进来（一层足够，两层噪声会变大）
            for called in set(CALL.findall(body)):
                keys |= func_keys.get(called, set())
            # 把路径里的 {param} 变成可匹配任意段的模式
            pattern = re.escape(full)
            pattern = re.sub(r"\\\{[^}]+\\\}", "[^/]+", pattern)
            endpoints.append((method, "^" + pattern + "$", keys))
    return endpoints


ASSIGN = re.compile(
    r"""(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*unwrap\(\s*await\s+"""
    r"""(get|post|put|del|patch)\s*\(\s*[`'"]([^`'"]+)[`'"]""",
    re.IGNORECASE,
)

# 数组方法：读在这些回调里的 `.字段` 是**元素**的字段，不是响应的字段
ARRAY_METHODS = {
    "map", "filter", "forEach", "find", "findIndex", "some", "every",
    "reduce", "sort", "flatMap", "slice",
}


def _ident_before(text: str, i: int) -> str | None:
    """返回紧邻位置 i 之前的标识符（允许中间有空格），没有则 None。

    `foo(` / `foo (` / `.map(` 都要能认出 `foo` / `foo` / `map`。
    """
    j = i - 1
    while j >= 0 and text[j] in " \t":
        j -= 1
    k = j
    while k >= 0 and (text[k].isalnum() or text[k] in "_$"):
        k -= 1
    return text[k + 1 : j + 1] or None


def _array_method_depths(text: str) -> list[str | None]:
    """逐字符返回「当前位置最内层的数组方法名」（不在任何数组方法里则为 None）。

    用括号栈实现：遇到 `name(` 就把 name 压栈，遇到 `)` 弹栈。
    这样 `d.list.map(x => x.id)` 里的 `x.id` 就会被标成 `map`——它是元素字段。
    """
    out: list[str | None] = [None] * len(text)
    stack: list[str] = []
    for i, ch in enumerate(text):
        if ch == "(":
            stack.append(_ident_before(text, i) or "")
        elif ch == ")" and stack:
            stack.pop()
        out[i] = next((s for s in reversed(stack) if s in ARRAY_METHODS), None)
    return out


def _statement_bound(lines: list[str], i: int, window: int) -> int:
    """从第 i 行起，返回这条读取最多能看到哪一行（不含）。

    为什么需要它：同一段里常有多个变量重名（`const d=...` 到处都是），
    只看「后面 N 行」会把隔壁函数的 `d` 算进来，产生大量假阳性。
    本文件里函数与顶层语句都从第 0 列开始，所以「下一个第 0 列的行」
    就是天然的分界——比解析括号可靠得多。
    """
    cap = min(len(lines), i + window)
    for j in range(i + 1, cap):
        line = lines[j]
        if line and line[0] not in " \t":
            return j
    return cap


def scan(index_path: Path | None = None, window: int = 20) -> list[tuple[str, str, str, int, str]]:
    """返回 [(method, url, 变量, 行号, 字段名)]。

    ``index_path`` 默认取 ``None`` 而不是 ``= INDEX`` —— 理由见
    ``load_endpoints()``：默认参数在定义时求值，会切断
    `monkeypatch.setattr(tool, "INDEX", ...)` 这条既有的注入口。
    """
    index_path = INDEX if index_path is None else index_path
    raw = index_path.read_text(encoding="utf-8")
    lines = raw.split("\n")
    offsets, acc = [], 0
    for ln in lines:
        offsets.append(acc)
        acc += len(ln) + 1

    out: list[tuple[str, str, str, int, str]] = []
    for i, line in enumerate(lines):
        for m in ASSIGN.finditer(line):
            var, method, url = m.group(1), m.group(2), m.group(3)
            start = offsets[i]
            bound = _statement_bound(lines, i, window)
            # bound 可能等于 len(lines)（这条语句一直读到最后一行）——
            # 此时 offsets 里没有这一项，stop 应当是文件末尾。
            # 这是第 33 轮补自检时暴露的一个**潜伏缺陷**：原先直接
            # offsets[bound]，对「末尾 20 行内出现 unwrap 赋值」的文件会 IndexError。
            stop = offsets[bound] if bound < len(offsets) else len(raw)
            chunk = raw[start:stop]
            amap = _array_method_depths(chunk)
            read = re.compile(r"\b" + re.escape(var) + r"\.([A-Za-z_$][\w$]*)")
            for rm in read.finditer(chunk):
                field = rm.group(1)
                if field in WHITELIST:
                    continue
                if amap[rm.start()]:
                    continue  # 数组元素字段，不是响应字段
                lineno = raw.count("\n", 0, start + rm.start()) + 1
                out.append((method.lower(), url.split("?")[0], var, lineno, field))
    return out


def match_endpoint(endpoints, method: str, url: str) -> set[str] | None:
    m = "delete" if method.lower() == "del" else method.lower()
    for em, pattern, keys in endpoints:
        if em != m:
            continue
        if re.match(pattern, url):
            return keys
    return None


def self_check() -> tuple[bool, list[str]]:
    """注入一个已知的「前端读、后端没有」字段，看这把尺子报不报得出来。

    判据（第 32 轮确立、第 33 轮推广）：**尺子报「没有发现」时，
    无法区分「真的没问题」与「这把尺子根本不工作」。**
    三件事都要验，缺一不可：

    1. **敏感性** —— 已知缺失的字段必须被报出来；
    2. **特异性** —— 后端确实返回的字段**不能**被误报（见谁都报同样没用）；
    3. **非空性** —— 这次读取必须**真的对上了某个接口**。少了这一条，
       整段读取会落进「对不上接口（动态 URL）」那一堆，于是特异性
       会因为「什么都没匹配上」而**假通过**。
    """
    import tempfile

    problems: list[str] = []
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        api = root / "api"
        api.mkdir()
        (api / "fake_api.py").write_text(
            "from fastapi import APIRouter\n"
            'router = APIRouter(prefix="/api/fake")\n'
            "\n"
            '@router.get("/things")\n'
            "async def list_things():\n"
            '    return {"items": [], "total": 0}\n',
            encoding="utf-8",
        )
        index = root / "index.html"
        index.write_text(
            "const d = unwrap(await get('/api/fake/things'));\n"
            "  console.log(d.items);             // 后端有 → 不该报\n"
            "  console.log(d.zzz_missing_field); // 后端没有 → 必须报\n",
            encoding="utf-8",
        )

        endpoints = load_endpoints(api)
        hits = scan(index)
        matched = 0
        bad: set[str] = set()
        for method, url, _var, _lineno, field in hits:
            keys = match_endpoint(endpoints, method, url)
            if keys is None:
                continue
            matched += 1
            if field not in keys:
                bad.add(field)

    if not endpoints:
        problems.append("合成接口没有被解析出来（load_endpoints 返回空）")
    if matched == 0:
        problems.append("合成读取没有对上任何接口 —— 特异性会因为「没匹配上」而假通过")
    if "zzz_missing_field" not in bad:
        problems.append("敏感性失败：已知缺失的 zzz_missing_field 没有被报出来")
    if "items" in bad:
        problems.append("特异性失败：后端确实返回的 items 被误报成缺失")
    return (not problems), problems


def main() -> int:
    ruler = Ruler("field_contract", MIN_CHECKS)

    ok, problems = self_check()
    print("---- 尺子自检 ----")
    if ok:
        # 这一行的措辞是**给上层脚本 grep 的**（verify_ui_all.sh 会把它
        # 连同退出码一起报出来）。改措辞要同时改那边，否则「尺子坏了」
        # 会被显示成「数字变了」。
        print("  尺子自检 通过（敏感性 + 特异性 + 非空性都成立）")
    else:
        print("  尺子自检 失败")
        for p in problems:
            print(f"  **失败** {p}")
        print("  尺子自检失败 —— 下面的结论不可采信")
        return 2

    endpoints = load_endpoints()
    hits = scan()

    matched = 0
    unresolved: list[tuple[str, str, str, int, str]] = []
    bad: dict[str, list[str]] = {}

    for method, url, var, lineno, field in hits:
        keys = match_endpoint(endpoints, method, url)
        if keys is None:
            unresolved.append((method, url, var, lineno, field))
            continue
        matched += 1
        if field in keys:
            continue
        bad.setdefault(field, []).append(f"{method.upper()} {url}  ({var}.{field})  index.html:{lineno}")

    print(f"后端接口 {len(endpoints)} 个 · 前端 unwrap 赋值点 "
          f"{len(ASSIGN.findall(INDEX.read_text(encoding='utf-8')))} 个 · 字段读取 {len(hits)} 处")
    print(f"能对上接口的读取 {matched} 处 · 对不上接口（动态 URL 等）{len(unresolved)} 处")

    # ---- 三条记录 ----
    # ① **下限锚点**：扫描器还活着没有。低于下限即判「没量」（退出码 3），
    #    这样「可疑 0 处」与「一个字段都没扫到」不再同形。
    ruler.record(len(hits) >= MIN_READS,
                 "扫到的字段读取处数",
                 f"{len(hits)} 处（下限 {MIN_READS}）")
    # ② 非空性：至少有一处读取能对上接口 —— 否则整轮匹配都没发生，
    #    「没有可疑」是「什么都没比过」的同义词。
    ruler.record(matched > 0,
                 "能对上接口的读取处数",
                 f"{matched} 处")
    # ③ 可疑数：**提示级，永不判失败** —— 本尺子是启发式的，命中即需人工判。
    #    它的涨落是**给上层看的信号**（runner 与基线比对），不是失败。
    ruler.record(True, "可疑字段名数（提示级）", f"{len(bad)} 个")
    # ④ 第 46 轮新增：读不出来的文件必须为 0。
    #    「读不到」是第三态，既不是「读了没问题」也不是「扫到可疑」；
    #    静默跳过会让整轮数字偏小而看不出来（实测少一个 API 文件时处数只从
    #    251 掉到 246，远超下限 240，下限根本挡不住）。
    ok_read = ruler.check(not UNREAD_FILES,
                          "读不出来的文件数（必须为 0）",
                          f"{len(UNREAD_FILES)} 个" +
                          ("：" + "、".join(f"{p}({e})" for p, e in UNREAD_FILES[:5])
                           if UNREAD_FILES else ""))
    if not ok_read:
        print("\n[读不出来] 以下文件读不了，本轮扫描**不完整**：")
        for p, e in UNREAD_FILES:
            print(f"  · {p}   ({e})")

    if bad:
        print(f"\n[可疑] {len(bad)} 个字段名不在对应接口的返回键里：\n")
        for field in sorted(bad, key=lambda k: -len(bad[k])):
            print(f"  · {field}   （{len(bad[field])} 处）")
            for site in bad[field][:6]:
                print(f"      {site}")
        print("\n以上为启发式结果，需人工逐条确认（可能是数组元素或防御性兜底）。")
    else:
        print("\n[OK] 没有发现「前端读、该接口不返回」的字段名")

    return ruler.finish()


#: 命令行面（第 128 轮 W66）：拼错的开关必须当场报错，不能静默跑全量。
_ARGS = {"prog": "check_field_contract.py", "summary": "字段契约：前端取用的字段后端真的下发", "flags": ("--self-check",), "positional": 0}


if __name__ == "__main__":
    from _cli_guard import guard

    _rc = guard(sys.argv[1:], **_ARGS)
    if _rc is not None:
        sys.exit(_rc)
    if "--self-check" in sys.argv:
        _ok, _problems = self_check()
        for _p in _problems:
            print(f"**失败** {_p}")
        print("尺子自检 " + ("通过" if _ok else "失败"))
        sys.exit(0 if _ok else 2)
    sys.exit(main())
