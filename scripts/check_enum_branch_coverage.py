#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""check_enum_branch_coverage.py —— 声明出来的枚举，**每个成员都得有分支或有一句理由**（W11 / B）。

第 114 轮新增。直接起因是第 113 轮的 W2：
``app/models/agent.py`` 的 ``COLLAB_MODES`` 声明 6 种协作模式（每种都带一句
「辩论：成员先各自给出观点，再互相质疑…」的界面文案），
而 ``app/agents/runner.py`` 只有 ``parallel`` / ``hierarchical`` / ``else sequential``
三条分支 —— ``debate`` / ``vote`` / ``pipeline`` **静默按 sequential 跑**：
不报错、不改响应、界面照常能选。门 C 与门 D 都抓不住（前者量的是取值链，
后者看的是页面有没有画出来）。

同类形态不止协作模式：``NODE_TYPES``、``AGGREGATE_MODES``、``AGENT_STRATEGIES``、
``RETRIEVAL_STRATEGIES``、``MODEL_KINDS``、各 ``*_SOURCES`` / ``*_KINDS``
都是「枚举声明 = 能力清单」，而清单里的每一项是否真的走到了代码分支，
**从来没被量过**。所以本轮把它做成尺子。

## 判据

1. **图没瞎**：可达模块数必须等于登记值（口径来自 ``_module_graph``）；
2. **读不出来的文件必须为 0**（第 45 轮的第三种状态）；
3. **每个成员必须有消费点**，两种形态都算：
   * *逐成员* —— 值出现在比较 / ``in (...)`` / ``case`` / ``.get("v")`` / ``["v"]`` /
     别的字典字面量的键位；枚举类成员还可算 ``.MEMBER`` 属性访问；
   * *整表* —— 常量名本身被用作**派发或白名单判定**：``HANDLERS[var]`` /
     ``HANDLERS.get(var)``，或 ``var in ALLOWED``（list/tuple/set）。
     这条**刻意不认** ``for k in CONST`` / ``CONST.items()`` / ``list(CONST)`` /
     原样转发 —— 那只是把清单读出来展示，``COLLAB_MODES.items()`` 生成下拉框
     就是这一类；也不认 dict 的 ``in``（``mode in COLLAB_MODES`` 只证明键存在，
     而 W2 的缺陷恰恰是「键存在、没有分支」）。判据走 AST，见 ``_container_consumption``；
4. **新出现的「无分支成员」必须为 0** —— 要留就得进 ``NO_BRANCH_OK`` 写清理由与出处；
5. **``NO_BRANCH_OK`` 不许腐烂** —— 成员补上分支后必须同轮撤条。

**范围**：只在**已接线**模块里判（``_module_graph`` 可达，且不在
``check_unwired_modules.REEXPORT_UNWIRED`` 里）。没接线的模块由 C 管 ——
在那儿判枚举分支只会把债记两遍。

用法：
    python scripts/check_enum_branch_coverage.py [--self-check] [--list]
退出码同共享尺子。
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import _module_graph as graph  # noqa: E402
from scripts._ui_ruler import Ruler  # noqa: E402
from scripts.check_unwired_modules import REEXPORT_UNWIRED  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"

#: 第 116 轮现场实测（与 C 同一口径，改动 app/ 后必须同轮回填）。
#: 209 / 177 → 156 / 156（第 115 轮删掉 32 个未接线模块连同 21 个再导出型死码）
#: → **155 / 155**（第 116 轮 W30 删 ``app/exceptions/`` 整包）
#: → **151 / 151**（第 118 轮 W27 删 qa_service 与 agents 的 base_agent/coordinator/router）
#: → **153 / 153**（第 122 轮新增 ``app/core/http_client.py`` 共享 HTTP 客户端）
#: → **154 / 154**（第 124 轮新增 ``app/core/file_lock.py`` 跨进程文件锁）。
#: → **155 / 155**（第 127 轮新增 ``app/core/shared_revision.py`` 共享版本号；
#:   第 128 轮复测时才发现这一处与 ``check_scanner_file_coverage.EXPECTED`` 一起漏了 ——
#:   「改动 app/ 后必须同轮回填」这条规矩，靠的正是这两把尺子自己报警）。
#: → **154 / 154**（第 129 轮删除 ``app/enterprise/rate_limiter.py`` 这份零调用方的
#:   第二套限流实现，全站只留 ``app/middleware/rate_limit.py``）。
#: → **151 / 151**（第 130 轮删除 ``enterprise/{database,cache,message_queue}.py``）。
#: → **152 / 152**（第 133 轮新增 ``app/core/vectorstore_settings.py``）。
#: → **153 / 153**（第 134 轮新增 ``app/runtime/run_signals.py``）。
#: → **154 / 154**（第 136 轮新增 ``app/runtime/run_lease.py`` 跨副本运行租约）。
#: → **155 / 155**（第 137 轮新增 ``app/core/cluster_stats.py`` 跨副本统计文件）。
#: → **156 / 156**（第 144 轮新增 ``app/core/captcha.py`` 登录验证码）。
#: → **159 / 159**（第 149 轮新增 ``models/ingest_task.py``、``services/ingest_queue.py``
#:   与独立进程入口 ``app/worker.py``；「可达」从**所有**生产入口算，
#:   见 ``_module_graph.EXTRA_ENTRIES``）。
#: 「app/ 里的模块」与「从生产入口可达的模块」是同一批 —— 这个相等就是「没有孤岛」的证据。
#: 第 236 轮：R220–R234 新增 `app/models/issue_feedback.py` 时漏回填，
#:   `app/` 实测 164（登记 163）。这里只改数字，不动判据 ——
#:   「多读一个就报」这条正是它该干的事，这次是它先喊的。
MEASURED_MODULES = 164
MEASURED_REACHABLE = 164

#: 本尺子的判定条数（``main()`` 里 check 的次数，先按设计值，跑通后回填实测）。
MIN_CHECKS = 6

#: **无分支成员登记表**（``(模块名, 常量名, 成员)`` → 理由与出处）。
#: 新增无分支成员 = 判失败；成员补上分支 = 判「清单腐烂」，必须同轮撤条。
NO_BRANCH_OK: dict[tuple[str, str, str], str] = {
    # —— 内容生成的选项清单（按设计无分支）——
    # 这两组是给前端下拉框用的**软参数取值**，值本身作为 ``{{语气}}`` / ``{{篇幅}}``
    # 变量拼进模板提示词（``app/content/templates.py`` 的 ``render_prompt``），
    # 由模型理解，不需要代码分支；``app/api/content_api.py:79-80`` 只把它们当选项输出。
    # 出处：第 114 轮 D21 的 W2 条目。
    **{
        ("app.content.templates", "TONE_PRESETS", v): "选项清单：取值作 {{语气}} 变量进提示词，按设计无分支（content_api 只输出选项）"
        for v in ("专业严谨", "亲切友好", "简洁干练", "活泼幽默", "正式公文")
    },
    **{
        ("app.content.templates", "LENGTH_PRESETS", v): "选项清单：取值作 {{篇幅}} 变量进提示词，按设计无分支（同上）"
        for v in ("简短（100 字内）", "适中（300 字左右）", "详细（600 字以上）")
    },
    # —— W22（第 114 轮登记、第 115 轮**埋点 + 删成员**后本段整体撤条）——
    # 原来登记的是 ``app.enterprise.audit.AuditAction`` 的 12 个成员：枚举声明 16 条，
    # 全仓只有 ``USER_UPDATE`` 一个写入点。后果不是「少功能」而是**假筛选框** ——
    # 审计页「动作过滤」把 ``conversation.create``、``knowledge.upload`` 当成可查的
    # 取值交出去，用户输进去永远查到空表，只能以为「这事没发生过」。
    #
    # 第 115 轮的处置是两半：能配得上真实事件的补埋点（``USER_LOGIN`` 成功与失败、
    # ``USER_REGISTER`` 成功与重名、``CONVERSATION_DELETE``、``USER_DELETE``），
    # 配不上的直接删成员（登出接口不存在、问答写满窗口会挤掉安全事件、
    # 三类系统动作界面还没入口）。删完剩 5 条，条条有生产者，
    # 由 ``tests/test_audit_wired.py`` 钉住「新增一条没有生产者的取值 = 变红」。
    #
    # —— W23（第 114 轮登记、第 115 轮**收缩**后本段整体撤条）——
    # 原来登记的是 ``app.models.agent.AGENT_STRATEGIES`` 的 5 个成员。
    # 处置不是「补分支」而是**把常量删掉**：`tool_first` / `cot` 全仓没有实现，
    # 剩下三条的实现住在 ``app/runtime/strategies``，由 runtime_api 按**每次运行**选；
    # 「智能体档案」这一侧没有任何链路读 ``agents.strategy``。
    # 于是界面下拉框、``/api/agents/options`` 的 ``strategies``、请求模型里的
    # ``strategy`` 字段与两处写入一并撤掉（DB 列保留，删列是不可逆迁移）。
    # 登记条目随常量消失而失去对象 —— 这正是本表要求的「同轮撤条」，
    # 留着反而会让尺子以为还有一个未处理的缺口。
}

#: 常量名允许入表的两类形态：``UPPER_SNAKE`` 的 list/tuple/set/dict 字面量，
#: 以及 ``class X(Enum)``。其余（普通配置字典）不判，避免把噪声当缺陷。
_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{2,}$")
_METHODS = ("get", "post", "put", "patch", "delete")


def _str_members(node: ast.AST) -> list[str]:
    """从 list/tuple/set/dict 字面量里取全 str 成员；不满足返回 []。

    **dict 还要求值也是字符串**：`{"cover": ("封面页", "…")}` 这种是
    「能力清单 + 界面文案」，每个键都要有对应行为才算诚实（W2/W3 的形状）；
    而 `RENDERERS = {"cover": _render_cover, …}` 是**派发表** —— 键就是分发的入口，
    把它当枚举声明会连带抹掉别的枚举（``"cover"``）的消费证据。
    第 114 轮实测踩过：``SLIDE_LAYOUTS`` 的 cover/toc/two_col 明明有渲染函数，
    却因为 ``RENDERERS`` 的声明块被抹掉而报成「无分支」。
    """
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        vals = [e.value for e in node.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
        return vals if len(vals) == len(node.elts) and len(vals) >= 2 else []
    if isinstance(node, ast.Dict):
        if not all(isinstance(v, ast.Constant) and isinstance(v.value, str) for v in node.values):
            return []
        vals = [k.value for k in node.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)]
        return vals if len(vals) == len(node.keys) and len(vals) >= 2 else []
    return []


def enum_decls(app_dir: Path = APP):
    """返回 ``(声明列表, 读不出来的清单)``；``声明列表`` 元素见 ``_decl_from``。"""
    decls: list[dict] = []
    unread: list[tuple[str, str]] = []
    for py in sorted(app_dir.rglob("*.py")):
        try:
            tree = ast.parse(py.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, SyntaxError) as exc:
            unread.append((str(py), type(exc).__name__))
            continue
        for node in tree.body:
            d = _decl_from(node, py, app_dir)
            if d:
                decls.append(d)
    return decls, unread


def _decl_from(node: ast.AST, py: Path, app_dir: Path) -> dict | None:
    """把一个模块级节点解析成「枚举式声明」，不像就返回 None。"""
    rel = str(py.relative_to(app_dir.parent)).replace("\\", "/")
    mod = rel[: -len(".py")].replace("/", ".")
    if mod.endswith(".__init__"):
        mod = mod[: -len(".__init__")]
    if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
        name = node.targets[0].id
        if name == "__all__" or not _NAME_RE.match(name):
            return None
        members = _str_members(node.value)
        if not members:
            return None
        # dict 与 list/tuple/set 的「整表档」判据不同，见 _container_consumption
        container = "dict" if isinstance(node.value, ast.Dict) else "seq"
        return {"kind": "const", "container": container, "module": mod, "file": py, "name": name,
                "members": members, "lineno": node.lineno, "end": node.end_lineno or node.lineno}
    if isinstance(node, ast.ClassDef):
        if not any("Enum" in ast.unparse(b) for b in node.bases):
            return None
        members = []
        for stmt in node.body:
            if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
                if isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str):
                    members.append(stmt.targets[0].id)
        if not members:
            return None
        return {"kind": "enum", "container": "enum", "module": mod, "file": py, "name": node.name,
                "members": members, "lineno": node.lineno, "end": node.end_lineno or node.lineno}
    return None


def _per_member_pattern(member: str) -> str:
    """逐成员消费点的正则（值本身；枚举类成员名由调用方另加一条）。"""
    v = re.escape(member)
    return (
        rf"(?:==|!=)\s*[\"']{v}[\"']"
        rf"|[\"']{v}[\"']\s*(?:==|!=)"
        rf"|\bin\s*[([][^)\]]*[\"']{v}[\"']"
        rf"|case\s+[\"']{v}[\"']"
        rf"|\.get\(\s*[\"']{v}[\"']"
        rf"|\[\s*[\"']{v}[\"']\s*\]"
        rf"|[\"']{v}[\"']\s*:"  # 别的字典字面量的键位 = 派发表
    )


def coverage(app_dir: Path = APP, scope: set[str] | None = None):
    """返回 ``(violations, 范围内声明数, 范围内成员数, unread)``。

    ``scope`` = 参与判定的模块名集合；默认取「可达且不在再导出死码表里」。
    语料里**先把声明块抹成空行** —— ``"debate": "辩论…"`` 是声明不是分支，
    不抹掉的话「文案写得越细，越像已经被实现了」，正是 W2 的翻车方式。
    """
    decls, unread = enum_decls(app_dir)
    if scope is None:
        mod_files, edges = graph.build_graph(app_dir)
        reach = graph.reachable_from_entrypoints(mod_files, edges, app_dir.name)
        scope = set(reach) - set(REEXPORT_UNWIRED)

    by_file: dict[Path, list[dict]] = {}
    for d in decls:
        by_file.setdefault(d["file"], []).append(d)

    corpus_parts: list[str] = []
    in_scope: list[Path] = []
    for py in sorted(app_dir.rglob("*.py")):
        if _module_of(py, app_dir) not in scope:
            continue
        in_scope.append(py)
        try:
            lines = py.read_text(encoding="utf-8").split("\n")
        except (OSError, UnicodeDecodeError) as exc:
            unread.append((str(py), type(exc).__name__))
            continue
        for d in by_file.get(py, []):
            for i in range(d["lineno"] - 1, d["end"]):
                if 0 <= i < len(lines):
                    lines[i] = ""
        corpus_parts.append("\n".join(lines))
    corpus = "\n".join(corpus_parts)
    kinds: dict[str, str] = {}
    for d in decls:
        # 同名常量只要有一处是 list/tuple/set，`x in 名字` 就按白名单判定算数
        kinds[d["name"]] = "seq" if d["container"] != "dict" else kinds.get(d["name"], "dict")
    dispatched = _container_consumption(in_scope, kinds, unread)

    violations = []
    n_decl = 0
    members_total = 0
    for d in decls:
        if d["module"] not in scope:
            continue
        n_decl += 1
        for member in d["members"]:
            members_total += 1
            pats = [_per_member_pattern(member)]
            if d["kind"] == "enum":
                pats.append(rf"\.\s*{re.escape(member)}\b")  # AgentRole.QA 这类属性访问
            if any(re.search(pat, corpus) for pat in pats):
                continue
            if d["name"] in dispatched:
                continue  # 整表派发 / 白名单判定（`x in ALLOWED_SUFFIXES`）也算消费
            violations.append((d["module"], d["name"], member))
    return violations, n_decl, members_total, unread


def _module_of(py: Path, app_dir: Path) -> str:
    rel = str(py.relative_to(app_dir.parent)).replace("\\", "/")[: -len(".py")]
    mod = rel.replace("/", ".")
    return mod[: -len(".__init__")] if mod.endswith(".__init__") else mod


def _container_membership(const: str, corpus: str) -> bool:
    """保留给自检的**旧口径**参照（正则版整表档）。生产判定走 ``_container_consumption``。

    第 114 轮先用它跑出「35 个无分支成员」，再把 ``COLLAB_MODES`` 一条一条对到源码上，
    才发现 ``for k, v in COLLAB_MODES.items()`` 也被 ``\\bin\\s+CONST`` 认成了判定 ——
    于是 W2 被这把尺子自己洗白。**留着它**是为了让自检能量出两把口径的差，
    而不是让后人再抄一次同一个正则。
    """
    c = re.escape(const)
    return bool(
        re.search(rf"\bin\s+{c}\b", corpus)
        or re.search(rf"{c}\[\s*(?!\"|')[A-Za-z_][\w.\[\]()'\" ]*\]", corpus)
        or re.search(rf"{c}\.get\(\s*(?!\"|')[A-Za-z_]", corpus)
    )


def _ref_name(node: ast.AST) -> str | None:
    """``COLLAB_MODES`` 与 ``agent.COLLAB_MODES`` 都取到 ``COLLAB_MODES``。"""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _container_consumption(paths: list[Path], kinds: dict[str, str],
                           unread: list[tuple[str, str]]) -> set[str]:
    """返回「被**整体**用作派发或白名单判定」的常量名集合。

    认两种形态（都要求键 / 被比较的是**变量**而不是字面量）：
      * ``CONST[var]`` / ``CONST.get(var)`` / ``CONST.pop(var)`` —— 按值查表派发，
        表里每个成员都真的对应一段行为；
      * ``var in CONST``（含 ``not in``）—— 白名单式判定，**只认 list/tuple/set**。

    **为什么不认 dict 的 ``in``**：``if mode in COLLAB_MODES`` 只说明「这个键存在」，
    而 W2 的缺陷恰恰是「键存在、但没有对应分支」。dict 声明的语义是
    「每个键 → 一种行为」，键的存在性因此不能当作消费的证据。

    **刻意不认**：``for k in CONST`` / ``CONST.items()`` / ``list(CONST)`` /
    把 CONST 原样塞进响应 —— 那只是「读出来展示或转发」
    （``COLLAB_MODES.items()`` 生成下拉框正是这一类），成员一个都没走进分支。
    这类展示型消费要留，就得进 ``NO_BRANCH_OK`` 写清理由。

    走 AST 而不是正则的理由见 ``_container_membership`` 的 docstring。
    """
    hits: set[str] = set()
    for py in paths:
        try:
            tree = ast.parse(py.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, SyntaxError) as exc:
            unread.append((str(py), type(exc).__name__))
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Compare):
                for op, right in zip(node.ops, node.comparators):
                    if not isinstance(op, (ast.In, ast.NotIn)):
                        continue
                    name = _ref_name(right)
                    if name in kinds and kinds[name] != "dict":
                        hits.add(name)
            elif isinstance(node, ast.Subscript):
                name = _ref_name(node.value)
                if name in kinds and not isinstance(node.slice, ast.Constant):
                    hits.add(name)
            elif isinstance(node, ast.Call):
                f = node.func
                if isinstance(f, ast.Attribute) and f.attr in ("get", "pop", "setdefault"):
                    name = _ref_name(f.value)
                    if name in kinds and node.args and not isinstance(node.args[0], ast.Constant):
                        hits.add(name)
    return hits


def self_check() -> list[str]:
    """合成小树：四侧都要成立（敏感性 / 特异性 / 整表档 / 非空性）。"""
    problems: list[str] = []
    with __import__("tempfile").TemporaryDirectory() as td:
        root = Path(td)
        app = root / "app"
        app.mkdir()
        (app / "__init__.py").write_text("", encoding="utf-8")
        (app / "main.py").write_text(
            "from .modes import COLLAB_MODES, ALLOWED, RENDERERS, TaskState\n"
            "def run(mode, suffix, st, kind):\n"
            "    if mode == 'parallel':\n        return 'p'\n"
            "    if suffix in ALLOWED:\n        return 'a'\n"
            "    if st == TaskState.DONE:\n        return 'd'\n"
            "    labels = [{'value': k} for k, v in COLLAB_MODES.items()]  # 下拉框：不算分支\n"
            "    return labels, RENDERERS.get(kind)\n",
            encoding="utf-8",
        )
        (app / "modes.py").write_text(
            'COLLAB_MODES = {\n    "parallel": "并行",\n    "debate": "辩论",\n}\n'
            'ALLOWED = [".jpg", ".png"]\n'
            'RENDERERS = {"cover": "封面", "toc": "目录"}\n'
            "class TaskState(str, __import__('enum').Enum):\n"
            '    DONE = "done"\n    BLOCKED = "blocked"\n'
            'RENDERERS = {"cover": _cover, "toc": _toc}\n'
            "def _cover():\n    return 1\n\ndef _toc():\n    return 2\n",
            encoding="utf-8",
        )
        (app / "orphan.py").write_text('DEAD = ["a", "b"]\n', encoding="utf-8")

        mod_files, edges = graph.build_graph(app)
        reach = graph.reachable(mod_files, edges, "app.main")
        scope = set(reach) - set(REEXPORT_UNWIRED)
        if "app.orphan" in scope:
            problems.append("自检失败：未接线的 app.orphan 没有出范围（范围判据失效）")
        viols, n_decl, n_members, unread = coverage(app, scope=scope)
        got = {(m, c, x) for m, c, x in viols}
        if ("app.modes", "COLLAB_MODES", "debate") not in got:
            problems.append(f"自检失败：只被 .items() 读出来展示、无分支的 debate 没被报出来"
                            f"（敏感性，W2 的判据本体）：{sorted(got)}")
        # 派发表（键 → 函数）不是「能力清单 + 文案」，不该被当成枚举声明抹掉：
        # 抹掉的话，别的枚举里 `"cover"` 这种消费证据也跟着消失（第 114 轮实测踩过）。
        if any(c == "RENDERERS" for _m, c, _x in got):
            problems.append(f"自检失败：键→函数的派发表被当成枚举声明判了成员：{sorted(got)}")
        if ("app.modes", "COLLAB_MODES", "parallel") in got:
            problems.append("自检失败：有分支的 parallel 被误报（特异性）")
        if any(c == "ALLOWED" for _m, c, _x in got):
            problems.append("自检失败：整表判定（suffix in ALLOWED）没被认作消费（特异性）")
        if any(c == "RENDERERS" for _m, c, _x in got):
            problems.append("自检失败：按变量查表派发（RENDERERS.get(kind)）没被认作消费（特异性）")
        if ("app.modes", "TaskState", "BLOCKED") not in got:
            problems.append("自检失败：无人访问的枚举成员 BLOCKED 没被报出来（敏感性）")
        if ("app.modes", "TaskState", "DONE") in got:
            problems.append("自检失败：被 TaskState.DONE 用到的成员被误报（特异性）")
        # 两把口径必须**有差别**，否则「换成 AST」这件事本身没带来任何东西：
        # 旧正则把 `for k, v in COLLAB_MODES.items()` 里的 `in COLLAB_MODES` 当成判定，
        # 于是 W2 被洗白；新 AST 档只认 list/tuple/set 的 membership 与按变量的派发。
        main_py = app / "main.py"
        text = main_py.read_text(encoding="utf-8")
        if not _container_membership("COLLAB_MODES", text):
            problems.append("自检失败：旧正则口径没能复现「.items() 被 in 洗白」这个缺陷（对照失效）")
        ast_hits = _container_consumption([main_py], {"COLLAB_MODES": "dict", "ALLOWED": "seq",
                                                       "RENDERERS": "dict"}, [])
        if "COLLAB_MODES" in ast_hits:
            problems.append("自检失败：AST 口径仍把展示型 .items() 迭代当成消费（W2 会被洗白）")
        if "ALLOWED" not in ast_hits or "RENDERERS" not in ast_hits:
            problems.append(f"自检失败：AST 口径漏掉了白名单判定或按变量派发（实得 {sorted(ast_hits)}）")
        if n_decl < 3 or n_members < 6:
            problems.append(f"自检失败：合成树的声明/成员计数非空性不成立（{n_decl} 声明 / {n_members} 成员）")
        if unread:
            problems.append(f"自检失败：合成树不该有读不出来的文件：{unread}")
    return problems


def main() -> int:
    ruler = Ruler("enum_branch_coverage", MIN_CHECKS)
    problems = self_check()
    if problems:
        print("  尺子自检 失败")
        for p in problems:
            print(f"  **失败** {p}")
        print("  尺子自检失败 —— 下面的结论不可采信")
        return 2
    print("  尺子自检 通过（敏感性 + 特异性 + 整表档 + 非空性）")

    graph.UNREAD.clear()
    mod_files, edges = graph.build_graph(APP)
    reach = graph.reachable_from_entrypoints(mod_files, edges, "app")
    scope = set(reach) - set(REEXPORT_UNWIRED)
    violations, n_decl, n_members, unread = coverage(APP, scope=scope)

    names = {k for k in NO_BRANCH_OK}
    new_bad = sorted(set(violations) - names)
    stale = sorted(names - set(violations))

    print(f"扫描范围：已接线模块 {len(scope)} 个 · 枚举式声明 {n_decl} 处 · 成员 {n_members} 个 · "
          f"无分支 {len(violations)} 个（登记表 {len(NO_BRANCH_OK)} 条）")

    ruler.check(len(mod_files) == MEASURED_MODULES, "app/ 模块总数（登记值）",
                f"{len(mod_files)} 个（登记 {MEASURED_MODULES}）")
    ruler.check(len(reach) == MEASURED_REACHABLE, "从生产入口可达的模块数（登记值）",
                f"{len(reach)} 个（登记 {MEASURED_REACHABLE}）")
    ruler.check(not unread and not graph.UNREAD, "读不出来的文件数（必须为 0）",
                f"{len(unread) + len(graph.UNREAD)} 个")
    ruler.check(n_members > 0, "量到的枚举成员数（非空性）", f"{n_members} 个")
    ruler.check(not new_bad, "新的「声明了却没有分支」成员（不在登记表，必须为 0）",
                f"{len(new_bad)} 个" + ("：" + "、".join(f"{m}::{c}[{x}]" for m, c, x in new_bad[:12]) if new_bad else ""))
    ruler.check(not stale, "登记表里已失效的条目（清单腐烂，必须为 0）",
                f"{len(stale)} 个" + ("：" + "、".join(f"{m}::{c}[{x}]" for m, c, x in stale[:12]) if stale else ""))

    if "--list" in sys.argv:
        print("\n[逐条无分支成员]")
        for m, c, x in sorted(violations):
            print(f"  · {m}::{c}[{x!r}]  {NO_BRANCH_OK.get((m, c, x), '**未登记**')}")

    if len(sys.argv) > 1 and "--list" not in sys.argv:
        print("用法：check_enum_branch_coverage.py [--self-check] [--list]")

    return ruler.finish()


if __name__ == "__main__":
    # 拼错的开关必须当场报错：只打一行用法再照常跑完，会让调用方读到 0（绿）。
    _unknown = [a for a in sys.argv[1:] if a not in ("--self-check", "--list")]
    if _unknown:
        print(f"参数错误：未知参数 {_unknown[0]}（用法：{Path(__file__).name} [--self-check] [--list]）")
        sys.exit(2)
    if "--self-check" in sys.argv and len(sys.argv) == 2:
        _p = self_check()
        for _x in _p:
            print(f"**失败** {_x}")
        print("尺子自检 " + ("通过" if not _p else "失败"))
        sys.exit(0 if not _p else 2)
    sys.exit(main())
