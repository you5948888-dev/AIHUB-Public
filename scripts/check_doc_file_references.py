#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""check_doc_file_references.py —— 文档里写的**文件路径与行号**必须真的存在（第 115 轮，门 C 第 20 把）。

## 为什么立这把尺子

第 115 轮删完死码做文档走查时，用一次性脚本机械核了一遍全仓 .md，
**一次就量出 56 处失效引用**。它们的形态全都一样：文档写 ``app/agents/crew.py``、
``app/workflows/engine.py``、``app/api/workflow_versions_api.py`` ——
前两个是本轮删掉的，**第三个从来没存在过**（我照着 `workflow_api.py` 编了一个文件名）。

这类缺陷比「界面有、链路没有」更隐蔽，因为它**不影响任何测试**：
门 A 全绿、门 B 抓住、门 C 前 19 把尺子全部通过，文档照样能指着不存在的文件，
而 `docs/学习指南.md` 是给新人看的 —— 他会照着那个路径去找代码，找不到，
然后按文档描述的（已删除的）行为去改系统。**文档是链路的一部分，不是链路的装饰。**

更糟的是**行号**：`app/api/agent_api.py:367` 这种引用在文件被改过之后
会安静地指向另一段代码。文件不存在会被 `os.path.exists` 抓住，
行号越界则必须真去数一遍行数。

## 判据

1. **路径存在性**：文档正文里出现的仓库形状路径（`app/**`、`tests/**`、`scripts/**`、
   `templates/**`、根级 `*.md/.yaml/.txt/...`）必须在磁盘上存在；
2. **行号可解析**：`path:NN` / `path.py:NN-MM` 里的 `NN` 必须 ≤ 该文件实际行数，
   且 `MM` 也要在范围内；判不出行号形状的不算通过，算「判不了」；
3. **豁免必须是「说清楚了」而不是「看不见」**：同行或后 2 行有删除/历史标记
   （`删` / `~~` / `不再` / `历史` / `曾` / `原名`）才允许指向不存在的文件 ——
   这是给「第 115 轮删掉了 `app/x.py`」这类**必要的事后说明**留的口子，
   它自己就得能被读到；
4. **腐烂登记表双向核对**：`UNRESOLVED` 里登记的每一条必须**当场仍然量不到**，
   量到了就撤条（同 W11 三把尺子的口径）；新出现的失配不在登记表里一律判失败；
5. **扫描规模下限**：活文档份数与引用条数必须真量到（第 34 轮的老坑：
   「一条引用都没有」与「解析器挂了」在输出上同形）。

用法：
    python scripts/check_doc_file_references.py [--self-check] [--list] [--strict]

退出码同共享尺子：0 通过 / 1 有失败 / 2 自检失败 / 3 没量 / 4 无环境 / 5 下限陈旧。
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts._ui_ruler import PYLIBS, Ruler  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]

#: 视为「当前态文档」的范围：docs/ 与根目录。
DOC_GLOBS = ("*.md", "docs/*.md")

#: **历史快照白名单**：这些文件是当场取证记录，天生会引用后来删掉的东西。
#: 判据不是「让它们改」，而是「别把它们当现状读」—— 所以它们**整体豁免**。
HISTORY_ALLOW = {
    "docs/迭代记录-2026-10-08.md",
    "docs/生成式变异检验报告.md",
    "docs/踩坑记录.md",
    "docs/代码审计.md",
    "docs/并发容量报告.md",
    "docs/交接上下文.md",
}

#: **示意占位白名单**：教程/API 示例里用来当「你新建的文件叫什么」「示例载荷」的假名字。
#: 这些**不是**失效引用，把它们判失败只会逼人改成真实存在的路径 —— 那更糟（示例就该是假的）。
#: 每一条都要写清出处，否则这张表会变成垃圾桶。
PLACE_ALLOW = {
    "app/foo.py",              # 目录规范里的占位
    "app/x.py",
    "app/api/new_api.py",      # 开发指南「新建一个 API」示例
    "app/api/x_api.py",
    "tests/test_xxx.py",       # 测试指南「局部迭代」示例
    "tests/test_module.py",    # CONTRIBUTING 示例
    "tests/test_<模块>.py",
    "scripts/_one_off.py",
    "a.md",                    # API 示例载荷里的示例文件名
    "a.png",                   # 同上（OCR 接口的示例返回）
    "my_agent_eval.json",      # 智能体运行时「批量评测」示例里用户自造的输入
    "demo_function_calling.py",  # 历史演示脚本，两份演示文档开头都已声明「不在仓库」
    "Vue.js",                  # 技术名，不是文件（前端刻意保持原生 JS）
    "React.js",
    "requirements-dev.txt",    # CONTRIBUTING 里明确写「仓库没有这个文件」
    "data/uploads/培养方案.pdf",  # 上传接口示例载荷里的假文件名，不是仓库文件
}

#: 后缀面：只认真实代码/配置/文档后缀，避免把 `2.6` 之类小数当版本。
#: **必须按长度倒序拼进正则** —— 早期版本把 `js` 排在 `json` 前，
#: 于是 `resp.json()` 被读成文件 `resp.js`、`LoggerFactory.init()` 读成 `LoggerFactory.ini`，
#: 现场一次误报 400 处。一把误报成山的尺子只会被人当噪音关掉，比没有尺子更糟。
SUFFIXES = sorted(
    ("py", "html", "js", "ts", "css", "yaml", "yml", "json", "md", "txt",
     "sh", "ps1", "sql", "toml", "cfg", "ini", "example", "lock", "env",
     "log", "csv", "svg", "png", "woff", "woff2", "db"),
    key=len,
    reverse=True,
)

#: 仓库里**代码级**的顶层目录名。文档写 `app/ai_models/` 这种**目录引用**时，
#: 只要首段在这里，就按「这个目录现在还在不在」判 —— 第 115 轮的盲区：
#: 死码删除后 `docs/系统架构文档.md` 的模块表还挂着 `app/ai_models/`、`app/marketplace/`
#: 两行，只判文件的尺子一条也报不出来，靠人工走查才发现。
ROOT_DIRS = ("app", "tests", "scripts", "templates", "static", "docs", "data",
             "knowledge_base", "migrations", "skills", "security", ".iteration-refinement")

#: **运行时按需创建的目录**：文档写它不是「指向已有的东西」，而是「你跑了这段代码它就会出现」。
#: 每条都必须给出**创建它的代码位置** —— 位置一旦失效，这条放行就变成遮羞布，
#: 所以 `tests/test_doc_reference_ruler.py` 会逐条核这些代码事实还在。
RUNTIME_CREATED_DIRS = {
    "data/checkpoints": "app/runtime/checkpoint.py 的 FileCheckpointStore.__init__ 里 "
                        "`self.directory.mkdir(parents=True, exist_ok=True)`",
    # 第 134 轮：运行取消标记与短期记忆也改为共享目录，首次写入时创建。
    "data/run-cancels": "app/runtime/run_signals.py 的 request_cancel 里 "
                        "`path.parent.mkdir(parents=True, exist_ok=True)`",
    "data/memory": "app/memory/__init__.py 的 ShortTermMemory 构造里 "
                   "`self.path.parent.mkdir(parents=True, exist_ok=True)`",
    # 第 136 轮：跨副本运行租约同样是首次写入时创建。
    "data/run-leases": "app/runtime/run_lease.py 的 _write 里 "
                       "`path.parent.mkdir(parents=True, exist_ok=True)`",
    # 第 137 轮：集群统计目录由 SharedJsonFile.update 首次写入时创建。
    "data/cluster-stats": "app/core/cluster_stats.py 的 SharedJsonFile.update 里 "
                          "`self.directory.mkdir(parents=True, exist_ok=True)`",
    # 第 144 轮：图形验证码记录同样是首次取码时才创建（默认 data/captcha/）。
    "data/captcha": "app/core/captcha.py 的 create_captcha 里 "
                    "`directory.mkdir(parents=True, exist_ok=True)`",
}

#: **运行时按需创建的文件**（与目录同一哲学）：文档写它是「跑起来才有」，不是「仓库里已有」。
#: 每条必须给出创建它的代码位置；`tests/test_doc_reference_ruler.py` 会核这些代码事实。
RUNTIME_CREATED_FILES = {
    "data/aihub.db": "app/main.py 的 init_database_on_startup 里 `Path(\"data\").mkdir(...)`；"
                     "文件名由 app/core/database.py 的 `_DEFAULT_DB_FILENAME = \"aihub.db\"` 决定",
    # 第 137 轮：跨副本统计文件由共享 JSON 骨架首次落盘时创建（kind 决定文件名）。
    "data/cluster-stats/rate-limit.json": "文件名来自 app/middleware/rate_limit.py 传给 SharedJsonFile 的 kind=rate-limit；"
                                          "文件本体由 app/core/cluster_stats.py 的 SharedJsonFile.update 里 "
                                          "`self.directory.mkdir(parents=True, exist_ok=True)` 加 `_write` 建出",
    "data/cluster-stats/circuit-breakers.json": "文件名来自 app/enterprise/circuit_breaker.py 传给 SharedJsonFile 的 kind=circuit-breakers；"
                                                "文件本体由 app/core/cluster_stats.py 的 SharedJsonFile.update 里 "
                                                "`self.directory.mkdir(parents=True, exist_ok=True)` 加 `_write` 建出",
}

#: 路径形状：可选目录前缀 + 名字（允许中文段）+ 后缀。
#: 三条尾部否定各自挡掉一类**看起来像文件**的东西（第 115 轮现场各误报过一片）：
#: - `(?![\w])`：`LoggerFactory.ini`（其实是 `.initialize()`）、`.js`（其实是 `.json`）；
#: - `(?!\.\w)`：`script.py`（其实是 `script.py.mako`）；
#: - `(?![\w.]*\()`：`resp.json()`（其实是方法调用，不是文件）。
#: 开头的 `*` 也在否定回顾里：`*_api.py` 是**通配写法**，不是某个叫 `_api.py` 的文件。
#: 全角括号**不**放进字符类：`` `data/checkpoints/`（`AF_CHECKPOINT_DIR`）`` 这种正常排版
#: 会把后面的变量名吞进路径。带全角括号的文件名由 `_truncated_name_exists` 专门判。
PATH_RE = re.compile(
    r"(?<![\w./*-])"
    r"((?:" + "|".join(re.escape(d) for d in ROOT_DIRS) + r")/"
    r"[\w\u4e00-\u9fff./-]*"
    r"|[\w\u4e00-\u9fff][\w\u4e00-\u9fff-]*\.(?:" + "|".join(SUFFIXES) + r"))"
    r"(?![\w])(?!\.\w)(?![\w.]*\()"
)

#: 豁免标记：这行（或**紧邻一行**）在说「那个东西已经不在了 / 只是历史上在过」。
#: 往前也看一行，是因为清单写法常把说明放在上一句（`> 第 115 轮删掉了 X：` 接一行文件名）。
#: 第 135 轮把正文窗口从「前 1 / 后 2」收到「前 1 / 后 1」：再宽就会让邻近条目
#: 借别人的删除说明逃过检查（同一张表格更是逐行独立，见 `_exempt`）。
EXEMPT_MARKS = ("删", "~~", "不再", "历史", "原名", "曾", "已随", "改名为", "改名", "废弃")

#: 目录形状噪音：这些不是文件，别去数它们的行数。
DIR_NOISE = re.compile(r"[/\u3001]?(?:\*\.\w+|[\w.-]+/|\.\.\.|目录|整包|下|里|树)")

#: 建 basename 索引时**跳过**的目录：构建产物、第三方包、外部向量库数据。
#: 文档里大量只写 `main.py` / `conftest.py` / `env.py` 这种**省略目录的简写**，
#: 判据必须能按文件名在仓库里找到它，否则一把惩罚正常写法的尺子等于没有尺子。
#: **本地依赖目录的名字不许在这里再抄一份**：它由 `scripts/_ui_ruler.py` 的 `PYLIBS`
#: 独家定义（`tests/test_contract_rulers.py::TestTheChildPythonpathHasOneSource`
#: 就是查这个），抄一份等于给「依赖口径有几处来源」再添一处。
#: 不进索引的理由很实在：那是第三方包的树，文档里的 `main.py` 一旦在里面命中，
#: 尺子就会把**根本没在项目里**的路径判成「存在」。
INDEX_SKIP = {".git", "__pycache__", PYLIBS.name, "node_modules", ".venv", "venv",
              ".pytest_cache", ".idea", "vectorstore", "htmlcov", "dist", "build"}

#: 活文档份数的**实测**下限（第 115 轮量到 44 份；低于它说明扫描范围塌了）。
MIN_DOC_FILES = 40
#: 全文档引用条数的实测下限（第 115 轮量到 1641 条）。
MIN_REFS = 800
#: 本尺子的断言条数（`Ruler.min_checks` 数的是 `record()` 次数）。
#: 第 67 轮的教训：**下限必须是实测值的逐字快照**，留余量等于给未来的回归留藏身处。
#: 门 C 走严格档（`AF_UI_STRICT_FLOOR=1`），实测 > 下限同样判失败（退 5「下限陈旧」）——
#: 加断言不回填下限，在这里不是「宽松」而是「当场红」。
MIN_CHECKS = 6

#: **腐烂登记表**：已裁定「暂时不修」的失配 → 理由。
#: 目标状态是**空表**。往里加条目必须写清是哪一轮、为什么留着（例如外部交付包里的
#: 截图说明改不动）。登记条目若在现场量不到了 —— 判失败，当场撤条。
UNRESOLVED: dict[str, str] = {}


def _line_count(path: Path) -> int:
    try:
        return len(path.read_text(encoding="utf-8", errors="replace").splitlines())
    except OSError:
        return -1


def _clean(raw: str) -> str:
    """把行内碎片去掉：结尾的中英文标点、`/`、`...`、括号。"""
    s = raw.strip().strip("`*")
    s = s.rstrip(".,;:!?)]（），。；！？、】")
    s = s.rstrip("/")
    return s


def _looks_like_a_file(seg: str) -> bool:
    """像「一个具体文件」才继续核**行数**：目录引用（`app/agents/`）只判存在、不数行。
    （目录的存在性由 `scan()` 里单独一支负责，别把它当噪音放掉。）"""
    if seg.endswith("/"):
        return False
    if "." not in seg.split("/")[-1]:
        return False
    suf = seg.rsplit(".", 1)[-1].lower()
    return suf in SUFFIXES


#: 模块限定名：`app/retrieval/advanced_retriever.HybridRetriever` 的最后一段是类/函数名。
_SYMBOL_TAIL = re.compile(r"^(.*)\.([A-Za-z_][A-Za-z0-9_]*)$")


def _module_or_dir_exists(seg: str, root: Path = ROOT) -> bool:
    """无后缀路径的三种真实含义（第 135 轮 W53）：

    * 目录（`app/enterprise`）；
    * 模块（`app/core/config` → `app/core/config.py`）；
    * 模块限定名（`app/retrieval/advanced_retriever.HybridRetriever` → 同目录 `.py`）。
    另外容忍文档简写 `docs/README` → `docs/README.md`（两侧都写全反而啰嗦）。
    """
    if (root / seg).is_dir():
        return True
    if (root / f"{seg}.py").is_file() or (root / f"{seg}.md").is_file():
        return True
    m = _SYMBOL_TAIL.match(seg)
    if m:
        base = m.group(1)
        if (root / base).is_dir():
            return True
        if (root / f"{base}.py").is_file() or (root / f"{base}.md").is_file():
            return True
    return False


def _truncated_name_exists(seg: str, next_char: str, root: Path = ROOT) -> bool:
    """路径在中文标点处被截断时，按唯一前缀找真实文件（第 135 轮 W53）。

    现场案例：`docs/项目亮点（面试专用）.md` —— 正则到 `（` 为止得到 `docs/项目亮点`，
    但目录里恰好只有一份以它开头的文件。**只在前缀唯一时放行**：多个候选说明引用本身
    有歧义，宁可报出来让人写全。
    """
    if next_char not in ("（", "("):
        return False
    if "/" in seg:
        parent_rel, name = seg.rsplit("/", 1)
        parent = root / parent_rel
    else:
        parent, name = root, seg
    if not parent.is_dir():
        return False
    hits = [p for p in parent.glob(name + "*") if p.is_file() and _looks_like_a_file(p.name)]
    return len(hits) == 1


def _basename_index(root: Path = ROOT) -> dict[str, list[str]]:
    """``文件名 → 仓库内相对路径列表``（整仓遍历，跳过构建产物与第三方包）。

    文档里大量写成 `main.py` / `conftest.py` / `env.py` 这种**只给文件名**的简写。
    按字面路径判存在性会把它们全判成失配（现场第一版误报 444 处），
    于是这条判据会被当成噪音忽略 —— 一把惩罚正常写法的尺子等于没有尺子。
    所以：短名先查索引，**索引里也没有**才算失配（`crew.py` 被删了，短名一样抓得住）。
    """
    idx: dict[str, list[str]] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        parts = Path(dirpath).parts
        if any(seg in INDEX_SKIP for seg in parts):
            dirnames[:] = []
            continue
        dirnames[:] = [d for d in dirnames if d not in INDEX_SKIP]
        for fn in filenames:
            if not _looks_like_a_file(fn):
                continue
            rel = (Path(dirpath) / fn).relative_to(root).as_posix()
            idx.setdefault(fn, []).append(rel)
    return idx


def _iter_doc_files(root: Path = ROOT) -> list[Path]:
    out: list[Path] = []
    for pat in DOC_GLOBS:
        for p in sorted(root.glob(pat)):
            if p.is_file() and p.name != "README-*.md":
                out.append(p)
    return out


def _is_table_row(line: str) -> bool:
    """表格行以 `|` 开头（允许前导空格）。"""
    return line.lstrip().startswith("|")


def _exempt(lines: list[str], idx: int) -> bool:
    """删除说明的豁免规则（第 135 轮 W53 收紧）：

    * **表格行只看本行**——同一张表里上一行写「第 129 轮删除」，
      不能替下一行的失效路径说话；每行是独立条目。
    * 正文允许**本行或紧邻一行**（前 1 / 后 1）：「路径一行、说明下一行」
      和「先写删除说明、下面列路径」都是正常写法，窗口再大就会误伤邻近条目。
    """
    if _is_table_row(lines[idx]):
        return any(m in lines[idx] for m in EXEMPT_MARKS)
    for j in range(max(0, idx - 1), min(len(lines), idx + 2)):
        if any(m in lines[j] for m in EXEMPT_MARKS):
            return True
    return False


def scan(doc_files: list[Path], root: Path = ROOT, name_index: dict[str, list[str]] | None = None) -> dict:
    """扫一遍文档，返回 ``{refs, missing, bad_lines, unclear, by_doc}``。

    ``missing``  元素为 ``"相对路径:行号 路径字符串"``；
    ``bad_lines`` 元素为 ``"相对路径:行号 文件#越界行号"``；
    ``unclear``  形状像 `path:NN` 却解析不出目标文件（判不了，第 45 轮的第三种状态）。
    """
    missing: list[str] = []
    bad_lines: list[str] = []
    unclear: list[str] = []
    refs = 0
    by_doc: dict[str, int] = {}
    name_index = _basename_index(root) if name_index is None else name_index

    for doc in doc_files:
        rel_doc = doc.relative_to(root).as_posix()
        try:
            text = doc.read_text(encoding="utf-8", errors="replace")
        except OSError:
            missing.append(f"{rel_doc}:0 **文档本身读不出来**")
            continue
        lines = text.splitlines()
        count_for_doc = 0

        for i, line in enumerate(lines):
            for m in PATH_RE.finditer(line):
                seg = _clean(m.group(1))
                if not seg or DIR_NOISE.fullmatch(seg.rsplit("/", 1)[-1]):
                    continue
                if seg in PLACE_ALLOW or rel_doc in HISTORY_ALLOW:
                    continue
                # 目录引用（`app/ai_models/`）：只判「这个目录还在不在」，不数行数。
                # 判据来自第 115 轮的盲区 —— 删完整包之后，架构文档的模块表还挂着它，
                # 而只判文件的版本一条也报不出来。
                if m.group(1).endswith("/") and seg.split("/", 1)[0] in ROOT_DIRS:
                    refs += 1
                    count_for_doc += 1
                    if (root / seg).is_dir() or seg in RUNTIME_CREATED_DIRS or _exempt(lines, i):
                        continue
                    missing.append(f"{rel_doc}:{i + 1} {seg}/ （目录已不在）")
                    continue
                # 通配前缀（`tests/test_*.py`）不是某个具体路径：后面的 `*` 说明这是模式。
                if m.end() < len(line) and line[m.end()] == "*":
                    continue
                if not _looks_like_a_file(seg):
                    # 第 135 轮 W53：无后缀引用也要判存在（包目录 / 模块 / 模块限定名）。
                    # 之前这里直接 `continue`，于是「`app/exceptions` 整包已删」这种引用
                    # 在文档里挂着也量不出来。
                    refs += 1
                    count_for_doc += 1
                    if (_module_or_dir_exists(seg, root)
                            or _truncated_name_exists(seg, line[m.end():m.end() + 1], root)
                            or seg in RUNTIME_CREATED_DIRS
                            or seg in RUNTIME_CREATED_FILES
                            or _exempt(lines, i)):
                        continue
                    missing.append(f"{rel_doc}:{i + 1} {seg}（包/模块已不在）")
                    continue
                refs += 1
                count_for_doc += 1
                if "/" in seg:
                    cands = [root / seg] if (root / seg).exists() else []
                else:
                    cands = [root / r for r in name_index.get(seg, [])]
                if not cands:
                    if seg in RUNTIME_CREATED_FILES or _exempt(lines, i):
                        continue
                    missing.append(f"{rel_doc}:{i + 1} {seg}")
                    continue
                # 路径在，才继续核行号。行号只跟**同一段引用**里的 `:NN` 绑。
                tail = line[m.end():]
                lm = re.match(r"\s*[:\uff1a]\s*(\d{1,5})(?:\s*[-~]\s*(\d{1,5}))?", tail)
                if not lm:
                    continue
                # 短名可能对应多个同名文件（`agent.py` 有 runtime/models 两份）：
                # 只要有**任何一个**候选文件装得下这段行号，就不算越界 —— 判据要抓的是
                # 「行号指到了一个根本没有那么长的文件」，不是「作者没写全路径」。
                totals = [t for t in (_line_count(p) for p in cands if not p.is_dir()) if t >= 0]
                if not totals:
                    unclear.append(f"{rel_doc}:{i + 1} {seg} 读不出行数（目录或不可读）")
                    continue
                n1 = int(lm.group(1))
                n2 = int(lm.group(2)) if lm.group(2) else None
                longest = max(totals)
                fits = any(t >= n1 and (n2 is None or (n1 <= n2 <= t)) for t in totals)
                if not fits:
                    bad_lines.append(
                        f"{rel_doc}:{i + 1} {seg}#{n1}{'-' + str(n2) if n2 else ''}"
                        f"（候选最长只有 {longest} 行）"
                    )
        by_doc[rel_doc] = count_for_doc

    return {"refs": refs, "missing": missing, "bad_lines": bad_lines,
            "unclear": unclear, "by_doc": by_doc}


# --------------------------------------------------------------------------- #
# 自检：判据自己得能被证伪
# --------------------------------------------------------------------------- #

#: 合成文档树 —— 不用真仓库，这样自检与现场读数互不干扰。
_FIXTURES = [
    # 文件名, 正文, 期望（missing 命中数, bad_lines 命中数, unclear 命中数）
    ("good.md", "看 `app/core/config.py:1-2` 与 `scripts/check_doc_file_references.py`。", (0, 0, 0)),
    ("ghost.md", "该逻辑在 `app/does/not_exist.py`，改它即可。", (1, 0, 0)),
    ("ghost_ok.md", "`app/does/not_exist.py`\n> 第 115 轮删掉了这个文件。", (0, 0, 0)),
    ("ghost_ok2.md", "~~`app/gone/x.py`~~ 已随死码删除。", (0, 0, 0)),
    ("oob.md", "入口在 `app/main.py:999999`。", (0, 1, 0)),
    ("inrange.md", "入口在 `app/main.py:1`。", (0, 0, 0)),
    ("range_bad.md", "见 `app/main.py:2-999999`。", (0, 1, 0)),
    ("reversed.md", "见 `app/main.py:5-2`。", (0, 1, 0)),
    ("placeholder.md", "新建 `app/api/new_api.py` 并注册路由。", (0, 0, 0)),
    ("dirref.md", "目录约定见 `app/api/` 与 `tests/`。", (0, 0, 0)),
    # 目录引用也判存在性（第 115 轮盲区：删完整包后架构文档的模块表还挂着它）。
    ("ghost_dir.md", "`app/never/` 里那三个模块改了签名，照它改即可。", (1, 0, 0)),
    ("ghost_dir_ok.md", "`app/never2/`\n> 第 115 轮整包删除。", (0, 0, 0)),
    ("decimal.md", "版本 2.6 与 1.5 不是文件引用。", (0, 0, 0)),
    ("chinese.md", "界面文案见 `templates/index.html:1`。", (0, 0, 0)),
    # 下面四条钉住「不要把非文件的东西读成文件」 —— 每条都对应现场真误报过的一类：
    ("method.md", '断言 `resp.json()["code"] == 1001`', (0, 0, 0)),
    ("mako.md", "模板文件是 `script.py.mako`。", (0, 0, 0)),
    ("glob.md", "接口测试写作 `test_*_api.py` 与 `*_api.py`。", (0, 0, 0)),
    ("short.md", "`main.py` 是入口。", (0, 0, 0)),
    ("dotshort.md", "编排见 `docker-compose.yml` / `.enterprise.yml`。", (0, 0, 0)),
    # 第 135 轮 W53：无后缀引用也判存在（包 / 模块 / 模块限定名 / 文档简写）。
    ("pkg_missing.md", "异常都在 `app/neverpkg` 里定义。", (1, 0, 0)),
    ("pkg_dir.md", "核心目录 `app/core` 是唯一配置源。", (0, 0, 0)),
    ("module_ok.md", "唯一解析在 `app/core/config`。", (0, 0, 0)),
    ("module_missing.md", "旧入口 `app/core/settings` 已换。", (1, 0, 0)),
    ("qualified_ok.md", "字段定义在 `app/core/config.Settings`。", (0, 0, 0)),
    ("qualified_missing.md", "参考实现 `app/core/gone.Thing` 如今没人引。", (1, 0, 0)),
    ("shorthand.md", "索引见 `docs/README`。", (0, 0, 0)),
    ("truncated_ok.md", "见 `docs/项目亮点（面试专用）`。", (0, 0, 0)),
    ("truncated_ambiguous.md", "见 `docs/dup（x）`。", (1, 0, 0)),
    ("w53_glob_prefix.md", "测试写作 `tests/test_*.py` 与 `scripts/*.py`。", (0, 0, 0)),
    # 运行时按需创建的文件：文档写它是「跑起来才有」，不是仓库里已有。
    ("runtime_file_ok.md", "首次启动生成 `data/aihub.db`。", (0, 0, 0)),
    ("runtime_file_missing.md", "首次启动生成 `data/never.db`。", (1, 0, 0)),
    # 豁免窗口：正文只认紧邻一行（前 1 / 后 1），表格行只认本行。
    ("marker_prev.md", "第 115 轮删掉了下面这个包：\n`app/neverpkg5` 的异常类。", (0, 0, 0)),
    ("marker_next.md", "逻辑在 `app/neverpkg6`。\n> 该包已删。", (0, 0, 0)),
    ("marker_far.md", "`app/neverpkg7`\n\n删\n", (1, 0, 0)),
    ("table_leak.md", "| `app/neverpkg8` | 旧包 |\n| 第 129 轮删除 | 说明 |", (1, 0, 0)),
    ("table_ok.md", "| `app/neverpkg9`（第 115 轮删除） | 旧包 |\n| `app/core/config.py` | 正常 |", (0, 0, 0)),
]


def self_check(root: Path = ROOT) -> list[str]:
    """在合成文档树上跑两遍判据：**该报的必须报、该放的必须放**。

    第 113 轮的教训在这里同样适用 —— 一把只会「通过」的尺子和一把解析失败的尺子
    输出完全同形。所以自检要求**每个 fixture 的三类计数与期望逐项相等**，
    并且额外要求 `refs` 真的数到了东西（一条都没数到 = 正则塌了）。
    """
    import tempfile

    problems: list[str] = []
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        for d in ("app", "app/core", "app/api", "scripts", "templates", "tests", "docs"):
            (tmp / d).mkdir(parents=True, exist_ok=True)
        (tmp / "app" / "core" / "config.py").write_text("a\nb\nc\n", encoding="utf-8")
        (tmp / "app" / "main.py").write_text("a\nb\nc\n", encoding="utf-8")
        (tmp / "scripts" / "check_doc_file_references.py").write_text("x\n", encoding="utf-8")
        (tmp / "templates" / "index.html").write_text("h\n", encoding="utf-8")
        (tmp / "docker-compose.yml").write_text("services:\n", encoding="utf-8")
        # 文档简写与中文全角括号截断要核的「真实文件」（第 135 轮 W53）。
        (tmp / "docs" / "README.md").write_text("r\n", encoding="utf-8")
        (tmp / "docs" / "项目亮点（面试专用）.md").write_text("p\n", encoding="utf-8")
        # 前缀不唯一时必须报出来，不能按「最像的那份」蒙混过关。
        (tmp / "docs" / "dup（a）.md").write_text("a\n", encoding="utf-8")
        (tmp / "docs" / "dup（b）.md").write_text("b\n", encoding="utf-8")

        docs = []
        for name, body, _exp in _FIXTURES:
            (tmp / name).write_text(body + "\n", encoding="utf-8")
            docs.append(tmp / name)

        got = scan(docs, tmp)
        for name, _body, (exp_missing, exp_lines, exp_unclear) in _FIXTURES:
            miss = sum(1 for k in got["missing"] if k.startswith(f"{name}:"))
            bad = sum(1 for k in got["bad_lines"] if k.startswith(f"{name}:"))
            unc = sum(1 for k in got["unclear"] if k.startswith(f"{name}:"))
            if (miss, bad, unc) != (exp_missing, exp_lines, exp_unclear):
                problems.append(
                    f"自检 fixture {name} 期望 missing/越界/判不了 = "
                    f"{exp_missing}/{exp_lines}/{exp_unclear}，实测 {miss}/{bad}/{unc}"
                )
        if got["refs"] < 5:
            problems.append(f"自检只数到 {got['refs']} 条引用，判据可能整体失效")

        # 反向：把真实存在的路径写成「删」标记旁，也必须放过（防止豁免规则过严）。
        (tmp / "exempt_dir.md").write_text("`app/never/`\n> 该目录已删除。\n", encoding="utf-8")
        g2 = scan([tmp / "exempt_dir.md"], tmp)
        if g2["missing"]:
            problems.append(f"目录引用被误判成失配：{g2['missing']}")

        # 豁免标记**不能**传染给下一段无关内容：隔 4 行的失配仍须报出来。
        (tmp / "far.md").write_text("`app/never/gone.py`\n\n\n\n删\n", encoding="utf-8")
        g3 = scan([tmp / "far.md"], tmp)
        if len(g3["missing"]) != 1:
            problems.append("豁免窗口失控：4 行之后的「删」把失配吞掉了")

        # 历史快照白名单必须生效：取证记录（`docs/代码审计.md` 那一类）**天生**会引用
        # 后来删掉的东西，判它失败只会逼人在历史记录上打补丁，反而丢掉取证价值。
        hist = tmp / "docs" / "代码审计.md"
        hist.write_text("`app/retrieval/retrieval_cache.py:124-128` 定义了五个缓存桶\n", encoding="utf-8")
        g4 = scan([hist], tmp)
        if g4["missing"] or g4["bad_lines"]:
            problems.append(f"历史快照没被豁免：{g4['missing'] + g4['bad_lines']}")

    return problems


# --------------------------------------------------------------------------- #
# 主流程
# --------------------------------------------------------------------------- #

def main() -> int:
    problems = self_check()
    if problems:
        for p in problems:
            print(f"**自检失败** {p}")
        print("尺子自检失败 —— 本次读数不可采信")
        return 2

    ruler = Ruler("文档路径与行号引用（第 115 轮）", min_checks=MIN_CHECKS)
    docs = _iter_doc_files()
    result = scan(docs)
    missing, bad_lines, unclear = result["missing"], result["bad_lines"], result["unclear"]

    ruler.check(
        len(docs) >= MIN_DOC_FILES,
        "扫描到的活文档份数",
        f"{len(docs)} 份（下限 {MIN_DOC_FILES}）",
    )
    ruler.check(
        result["refs"] >= MIN_REFS,
        "解析出的文件引用条数",
        f"{result['refs']} 条（下限 {MIN_REFS}）",
    )

    live_missing = [m for m in missing if m not in UNRESOLVED]
    stale = [k for k in UNRESOLVED if not any(m.startswith(k + " ") for m in missing)]
    ruler.check(
        not live_missing,
        "新出现的「文档指向不存在文件」（登记表外，必须为 0）",
        f"{len(live_missing)} 处" + ("：" + "；".join(live_missing[:10]) if live_missing else ""),
    )
    ruler.check(
        not stale,
        "登记表里已失效的条目（清单腐烂，必须为 0）",
        f"{len(stale)} 条" + ("：" + "；".join(stale[:10]) if stale else ""),
    )
    ruler.check(
        not bad_lines,
        "越界 / 倒序的行号引用（必须为 0）",
        f"{len(bad_lines)} 处" + ("：" + "；".join(bad_lines[:10]) if bad_lines else ""),
    )
    ruler.check(
        not unclear,
        "判不了的行号引用（必须为 0，判不了就是第三种状态）",
        f"{len(unclear)} 处" + ("：" + "；".join(unclear[:10]) if unclear else ""),
    )

    if "--list" in sys.argv:
        top = sorted(result["by_doc"].items(), key=lambda kv: -kv[1])[:12]
        print("\n[引用最多的文档]")
        for name, n in top:
            print(f"  {n:5d}  {name}")

    if len(sys.argv) > 1 and not {"--list", "--strict"} & set(sys.argv):
        print("用法：check_doc_file_references.py [--self-check] [--list] [--strict]")

    return ruler.finish()


if __name__ == "__main__":
    # 拼错的开关必须当场报错：只打一行用法再照常跑完，会让调用方读到 0（绿）。
    _unknown = [a for a in sys.argv[1:] if a not in ("--self-check", "--list", "--strict")]
    if _unknown:
        print(f"参数错误：未知参数 {_unknown[0]}（用法：{Path(__file__).name} [--self-check] [--list] [--strict]）")
        sys.exit(2)
    if "--self-check" in sys.argv and len(sys.argv) == 2:
        _p = self_check()
        for _x in _p:
            print(f"**失败** {_x}")
        print("尺子自检 " + ("通过" if not _p else "失败"))
        sys.exit(0 if not _p else 2)
    sys.exit(main())
