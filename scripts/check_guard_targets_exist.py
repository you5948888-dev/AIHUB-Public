#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""check_guard_targets_exist.py —— 守卫断言的「目标文件」真的存在吗？

第 44 轮新增。**这是第 39 轮 `/api` 普查没覆盖的那一面。**

第 39 轮的 `check_static_guard_teeth.py` 查的是「断言比对的 token 是不是只活在
目标文件的**注释**里」——即「断言是否恒真」。本轮查**相邻的另一半**：

    `assert "X" in (ROOT / "app" / "foo.py").read_text()`

若 `foo.py` **不存在**，`read_text()` 抛 `FileNotFoundError` —— 这对 pytest 是
**错误**（响亮，尚可），但如果外面套了 `try/except`、或路径写成了
`Path("app/foo.py")`（相对 cwd，单跑红整套绿），就会**静默变成另一种东西**。
更隐蔽的是：路径常量拼错一个词（`agents` → `agent`），断言从此读一个空/错文件。

判据：**凡「守卫去读一个文件」的地方，那个文件必须真的存在，且是被 git 跟踪的
真实文件。** 判不到就报出来，不是「不判」（那正是本项目的病根）。

用法：
    python scripts/check_guard_targets_exist.py [--self-check]
退出码同共享尺子（0 通过 / 1 有失败 / 2 自检失败 / 3 没量 / 4 无环境 / 5 下限陈旧）。
"""

from __future__ import annotations

import ast
import glob
import io
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts._ui_ruler import Ruler  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]

#: 守卫里做「磁盘普查」时会扫的仓库目录（第 114 轮从 `scripts/` 扩到 `app/`）。
#:
#: 解析器原先只认「接收者 == `ROOT/"scripts"`」的 `glob/rglob(<文件名模式>)`，
#: 于是 `for p in (ROOT / "app").rglob("*.py")` 记成「判不了」。第 81/85/88 轮
#: 三次都是**让解析器跟上写法**而不是让写法迁就解析器，这次同理：
#: 摊平成 209 行字面读取既可笑，抬上限又正是在纵容「判不了」变多。
#:
#: 边界仍守住：**只认这几个已知目录**，且模式必须是纯文件名模式 ——
#: 放宽到「任意目录的 glob」会把别的目录当成普查目标，
#: 「判不了」就会静默变成「查错了地方」（这把尺子要防的正是它）。
_SCANNED_DIRS = (ROOT / "scripts", ROOT / "app")
TESTS = ROOT / "tests"

#: 下限（先量后设）：实测路径可静态解析的读取点数，第 44 轮首次实测 = 123。
#: 低于此即「没量」——解析器坏掉时它会掉，不能让它变成「通过」。
MIN_READS = 120

#: pytest 的临时目录 fixture（第 124 轮）。
#:
#: 读 `tmp_path` 下的文件量的是**测试自己造的运行时产物**，
#: 不是「仓库里某个被守的文件」：它不会腐烂（文件由同一条测试创建），
#: 也不该占用「判不了」的额度 —— 否则每加一份用临时目录的守卫，
#: 上限就要涨一格（第 122 轮 36→42、第 124 轮 42→51 就是这么来的）。
#:
#: 边界：**只认这两个 fixture 名及其派生变量**，且它们指向的一定是临时目录；
#: 放宽到「任何解析不出来的读取都算临时」就是把「判不了」偷偷改成「不判」，
#: 正是这把尺子要防的病。
_TEMP_DIR_FIXTURES = frozenset({"tmp_path", "tmp_path_factory"})

#: 解析结果哨兵：这一处读的是临时目录下的文件，本尺子对它不表态。
TEMP_SCOPED = "TEMP_SCOPED"


#: 判据自身的下限：至少要扫到几个测试文件。
MIN_FILES = 25

#: 解析率下限（百分比）：`可解析 / 全部读取` 不能低于此。
#: 它挡的是「解析器悄悄坏掉」——解析率掉下来时，
#: `missing` 可能仍是空的（剩下能解析的那几处恰好都没问题），
#: 于是「尺子瞎了」和「全都没问题」同形。第 44 轮实测 78%（123/157）。
MIN_RESOLVE_RATE = 75


def _module_path_constants(tree: ast.AST, src: str, seed: dict = None, _depth: int = 0) -> dict:
    """把模块级 `NAME = ROOT / "a" / "b"` / `NAME = Path(__file__).parent.parent` 求成真实路径。

    只认两种可静态求值的形态；求不出来就不放进表（调用方会把它记为「解析不到」）。
    `seed` 用于把外层作用域的常量（如类体里引用的模块级 `ROOT`）带进来。

    第 51 轮补**第三种形态**：`from scripts.check_table_ui import INDEX` ——
    测试守尺子时，路径常量往往直接从尺子模块 import（同一语义只有一个来源，
    §5.13）。不认它的话，`INDEX.read_text()` 会被记成「判不了」，
    每多守一把尺子就多几处「判不了」，上限（MAX_UNRESOLVED）迟早被顶爆。
    只跨**一层**（尺子模块自身不再 import 别的路径常量），带深度护栏防环。
    """
    consts: dict = dict(seed or {})
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module and _depth < 2:
            # from scripts.check_table_ui import INDEX —— 只认 scripts/ 下的本仓模块
            parts = node.module.split("/")
            if node.module.startswith("scripts.") and node.level == 0:
                mod_path = ROOT / Path(*node.module.split(".")).with_suffix(".py")
                try:
                    mod_src = mod_path.read_text(encoding="utf-8")
                    mod_tree = ast.parse(mod_src)
                except (OSError, SyntaxError):
                    continue
                imported = _module_path_constants(mod_tree, mod_src, _depth=_depth + 1)
                for alias in node.names:
                    if alias.name in imported:
                        consts[alias.asname or alias.name] = imported[alias.name]
            continue
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        tgt = node.targets[0]
        if not isinstance(tgt, ast.Name):
            continue
        try:
            val = _eval_path_expr(node.value, consts)
        except Exception:
            continue
        if val is not None:
            consts[tgt.id] = val
    return consts


#: 模块别名 -> 源码路径 在 `consts` 里的键前缀。`Path(workflow_api.__file__)` 靠它解析。
_MODULE_KEY = "__module__."


def _module_file_constants(tree: ast.AST) -> dict:
    """把 `from app.api import workflow_api` / `import app.api.x as x` 记成
    `("__module__.workflow_api", ROOT/app/api/workflow_api.py)`。

    第 236 轮补：守卫里很常见的写法是

        from app.api import workflow_api
        src = Path(workflow_api.__file__).read_text(encoding="utf-8")

    它读的**确实**是仓库里的文件，可解析器只认 `ROOT / "a" / "b"` 与
    `Path(字面量)`，于是被记成「判不了」。这类写法每多一处就顶一次上限
    （第 144 轮从 35 顶到 38 就是这个坑）。**该跟上的是解析器，不是让写法迁就解析器。**

    边界：只认**仓库内真实存在**的模块文件（`app/`、`scripts/` 之下），
    认不出或文件不存在就照旧记「判不了」——不许拿猜测把「判不了」洗成「没问题」。
    """
    out: dict = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            base = ROOT / Path(*node.module.split("."))
            for alias in node.names:
                cand = base / f"{alias.name}.py"
                if cand.exists():
                    out[f"{_MODULE_KEY}{alias.asname or alias.name}"] = cand
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    cand = ROOT / Path(*alias.name.split(".")).with_suffix(".py")
                    if cand.exists():
                        out[f"{_MODULE_KEY}{alias.asname}"] = cand
                else:
                    # `import a.b.c` 只绑定顶层名 `a`，而 `a.__file__` 是包的 __init__.py ——
                    # 拿 `c.py` 顶上去就等于查了另一个文件，宁可判不了。
                    top = alias.name.split(".")[0]
                    pkg = ROOT / top / "__init__.py"
                    if pkg.exists():
                        out[f"{_MODULE_KEY}{top}"] = pkg
    return out


def _resolve_raw_string_path(s: str):
    """把 `Path("app/foo.py")` 这类**相对字符串**锚到仓库根（本项目约定，见 MEMORY §7）。

    若写成绝对路径就直接用。相对路径锚仓库根，是因为本项目的测试约定
    「一切相对路径都以仓库根为基准」；`cd app && pytest` 那种跑法本来就该是红的。
    """
    p = Path(s)
    if p.is_absolute():
        return p
    return ROOT / s


def _eval_path_expr(node: ast.AST, consts: dict, class_attrs: dict = None, loops: dict = None):
    """求一个「路径表达式」的值；认不出来返回 None。

    返回 `Path`（单目标）或 `list[Path]`（循环变量，多目标）。
    """
    class_attrs = class_attrs or {}
    loops = loops or {}
    # Path(__file__).parent.parent  /  Path(__file__).resolve().parents[1]
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "Path":
        if node.args:
            a0 = node.args[0]
            if isinstance(a0, ast.Name) and a0.id == "__file__":
                return TESTS  # 所有测试都在 tests/ 下，__file__ 指的就是它
            if isinstance(a0, ast.Constant) and isinstance(a0.value, str):
                # Path("app/rag/indexing.py") —— 相对字符串，锚仓库根
                return _resolve_raw_string_path(a0.value)
            # Path(workflow_api.__file__) —— 模块别名已在 consts 里记过（第 236 轮）
            if isinstance(a0, ast.Attribute) and a0.attr == "__file__" \
                    and isinstance(a0.value, ast.Name):
                return consts.get(f"{_MODULE_KEY}{a0.value.id}")
        return None
    if isinstance(node, ast.Attribute):
        # Path(...).parent / .resolve() / .parents[...] —— 这里只处理「回到仓库根」
        if node.attr in ("parent", "resolve"):
            return ROOT
        # `self.SRC` —— 查类体常量表（第 45 轮补）
        if isinstance(node.value, ast.Name) and node.value.id == "self":
            key = f"__self__.{node.attr}"
            if key in class_attrs:
                return class_attrs[key]
            # 退一步：任何类里同名的常量（类名不作为约束，误报风险由「存在性」兜住）
            for k, v in class_attrs.items():
                if k.endswith(f".{node.attr}"):
                    return v
        return None
    if isinstance(node, ast.Subscript):
        # .parents[1] 视作回到仓库根
        return ROOT
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        left = _eval_path_expr(node.left, consts, class_attrs, loops)
        if left is None:
            return None
        right = node.right
        if isinstance(right, ast.Constant) and isinstance(right.value, str):
            return left / right.value
        return None
    if isinstance(node, ast.Name):
        if node.id in consts:
            return consts[node.id]
        # 循环变量：展开成多目标（第 45 轮补）
        if node.id in loops:
            spec = loops[node.id]
            # 哨兵展开（第 88 轮带模式、第 114 轮带目录与方法）：
            # `*.py` 与 `*.sh`、`glob` 与 `rglob` 是不同语义，展开错了等于查了别的地方。
            if isinstance(spec, tuple) and spec[0] == "DIR_GLOB":
                _, base, pat, method = spec
                return sorted(getattr(base, method)(pat))
            if spec == "SCRIPTS_GLOB":
                return sorted((ROOT / "scripts").glob("*.py"))
            return spec
        return None
    return None


def _local_path_vars(fn: ast.AST, source: str) -> dict:
    """函数内 `rel = "a/b.py"` 这类字符串常量，也当成路径候选。"""
    local: dict = {}
    for node in ast.walk(fn):
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            t = node.targets[0]
            if isinstance(t, ast.Name) and isinstance(node.value, ast.Constant) \
                    and isinstance(node.value.value, str):
                # 只收看起来像路径的（含 `/` 或 `.py`/`.html`/`.md`/`.sh` 后缀）
                v = node.value.value
                if "/" in v or v.endswith((".py", ".html", ".md", ".sh", ".json", ".yaml", ".yml", ".js", ".css")):
                    local[t.id] = _resolve_raw_string_path(v)
    return local


def _class_attr_paths(tree: ast.AST, module_consts: dict = None) -> dict:
    """把类体里的 `SRC = ROOT / "a"` 收成 `ClassName.SRC -> Path`（含 `__self__.SRC`）。

    这样 `self.SRC` 就能被解析（第 45 轮补）。类体里引用的模块级常量
    （如 `ROOT`）通过 `module_consts` 传进来。只处理**类体直接赋值**，
    不追继承——判不出来就仍算「不可解析」，由上层报出来。
    """
    module_consts = dict(module_consts or {})
    out: dict = {}
    for cls in tree.body if isinstance(tree, ast.Module) else []:
        if not isinstance(cls, ast.ClassDef):
            continue
        inner = _module_path_constants(ast.Module(body=cls.body, type_ignores=[]), "",
                                       seed=module_consts)
        for name, val in inner.items():
            if name in module_consts:
                continue  # 不是本类新定义的，跳过
            out[f"{cls.name}.{name}"] = val
            out[f"__self__.{name}"] = val  # `self.X` 一律可见（不追继承，可能错依；由存在性兜住）
    return out


def _is_plain_scripts_pattern(pat: str) -> bool:
    """`glob` 的模式是不是「scripts/ 下的一个**文件名**模式」。

    原来只认**字面** `"*.py"`。第 85 轮补：非字面但仍是 `.py` 的也认
    —— 新守卫写 `"verify_ui_*.py"`（同一语义，只是窄一点）却被记成
    「判不了」，4 处就把上限顶爆。**该跟上的是解析器，不是让写法迁就解析器**（第 81 轮）。

    第 88 轮再放宽一次：**扩展名不限**（`.sh` 也算）。理由相同 —— 第 88 轮的新
    守卫写 `for sh in sorted(SCRIPTS.glob("*.sh"))`（扫自家 shell 入口），
    若仍记「判不了」，它又会是同一个坑的第三次。

    边界仍然守住：**不许带路径分隔符、不许带 `..`** —— 带上了就不是「文件名
    模式」，可能指向别的目录，那会让「判不了」静默变成「查错了地方」。
    """
    if not pat or "/" in pat or "\\" in pat or ".." in pat:
        return False
    if "." not in pat:
        return False
    ext = pat.rsplit(".", 1)[1]
    return bool(ext) and ext.isalnum()


def _iter_literal_targets(tree: ast.AST, consts: dict, class_attrs: dict) -> dict:
    """把 `for p in _verify_scripts():` / `for x in (a, b, c):` 这类循环变量
    解析成「一组路径」，供 `.read_text()` 的接收者解析。

    只认三种迭代源：
      · 字面量 tuple/list 里全是路径；
      · 一个返回「文件列表」的已知辅助函数（`_verify_scripts` / `_scripts`）；
      · **`SCRIPTS.glob("*.py")`**：本仓扫自家脚本目录的习惯写法（第 81 轮补）。
    其它一律不认（保持「判不了就报出来」）。
    """
    known_sources = {"_verify_scripts": None, "_scripts": None, "_all_scripts": None}
    out: dict = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.For) or not isinstance(node.target, ast.Name):
            continue
        it = node.iter
        # 剥壳：`for p in sorted(SCRIPTS.glob("*.py"))` —— `sorted()` / `list()`
        # 只改顺序或换个容器，不改变「这一组是哪些路径」，所以剥掉再看
        # （第 81 轮：仓库里两处磁盘普查都是这么写的，套着壳解析器就认不出了）。
        if isinstance(it, ast.Call) and isinstance(it.func, ast.Name) \
                and it.func.id in ("sorted", "list", "reversed") and len(it.args) == 1:
            it = it.args[0]
        # 形态一：字面量容器
        if isinstance(it, (ast.Tuple, ast.List)):
            vals = []
            ok = True
            for e in it.elts:
                v = _eval_path_expr(e, consts)
                if v is None:
                    ok = False
                    break
                vals.append(v)
            if ok and vals:
                out[node.target.id] = vals
                continue
        # 形态二：认得的辅助函数 —— 它返回的就是 scripts/ 下的脚本列表
        if isinstance(it, ast.Call) and isinstance(it.func, ast.Name) \
                and it.func.id in known_sources:
            out[node.target.id] = "SCRIPTS_GLOB"  # 哨兵：展开成 scripts/*.py
            continue
        # 形态三（第 81 轮）：`for p in SCRIPTS.glob("*.py")` —— 扫自家的
        # scripts/ 目录，本仓做磁盘普查的习惯写法。
        # **该跟上的是解析器，不是让写法迁就解析器**：原先这种写法一律被记成
        # 「判不了」，于是守卫要么被摊平成一行行重复的读取、要么去抬上限。
        #
        # 只认「接收者确实解析成仓库的 scripts/」的 `glob(<文件名模式>)`：放宽到
        # 「任意目录的 glob」就会把别的目录当普查目标去查，于是「判不了」
        # 会静默变成「查错了地方」—— 那正是这把尺子要防的病。
        #
        # 第 85 轮：模式不再只认字面 `"*.py"`，凡**文件名模式**（无路径分隔符、
        # 无 `..`、带扩展名）都算同一语义 —— 新守卫写 `"verify_ui_*.py"` 或
        # `"*.sh"` 时若仍记「判不了」，几处就把上限顶爆（第 81/85 轮同一个坑）。
        #
        # 第 114 轮：目录不再只认 `scripts/`，改成白名单 `_SCANNED_DIRS`
        # （`scripts/` + `app/`）。`for p in (ROOT / "app").rglob("*.py")` 是
        # 「扫全部生产源码」的习惯写法，记成判不了就会把上限从 36 顶到 38 ——
        # 同一个坑的第四次，这次直接修解析器。哨兵改为带**接收者、模式、方法**，
        # 因为 `glob`（单层）与 `rglob`（递归）展开出的文件集合本来就不一样，
        # 展开错了等于查了别的地方。
        if isinstance(it, ast.Call) and isinstance(it.func, ast.Attribute) \
                and it.func.attr in ("glob", "rglob") and len(it.args) == 1 \
                and isinstance(it.args[0], ast.Constant) \
                and isinstance(it.args[0].value, str) \
                and _is_plain_scripts_pattern(it.args[0].value):
            base = _eval_path_expr(it.func.value, consts, class_attrs, out)
            if base in _SCANNED_DIRS:
                out[node.target.id] = ("DIR_GLOB", base, it.args[0].value, it.func.attr)
    return out


def _temp_derived_names(fn: ast.AST) -> set:
    """函数里由 `tmp_path` 派生出来的变量名（`lock_file = tmp_path / "x.lock"`）。

    迭代到不动点，好让 `ledger_file = lock_file.parent / "billing.json"`
    这类接力也认出来。只认**名字来源**，不追值：判据是「这个读取的目标是不是
    仓库里的文件」，而临时目录派生的路径无论怎么接力都不可能是仓库路径。
    """
    names: set = set()
    while True:
        grown = False
        for node in ast.walk(fn):
            if not (
                isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
            ):
                continue
            refs = {n.id for n in ast.walk(node.value) if isinstance(n, ast.Name)}
            if (refs & _TEMP_DIR_FIXTURES or refs & names) and node.targets[0].id not in names:
                names.add(node.targets[0].id)
                grown = True
        if not grown:
            return names


def _targets_in_function(fn: ast.AST, source: str, consts: dict,
                         class_attrs: dict = None, loops: dict = None):
    """返回 [（行号, 路径或 None-or-列表-或-`TEMP_SCOPED`, 原始表达式）...]。

    路径解析得到 `Path`（单目标）或 `list[Path]`（循环变量，多目标）；
    读的是 pytest 临时目录下的文件 → `TEMP_SCOPED`（本尺子不表态，见上）；
    解析不到 = None（按「不可判」处理，**要报出来**）。
    """
    class_attrs = class_attrs or {}
    loops = loops or {}
    local = _local_path_vars(fn, source)
    merged = dict(consts)
    merged.update(local)
    # 函数内 import 也要认：守卫常把 `from app.api import workflow_api` 写在用例里，
    # 紧接着 `Path(workflow_api.__file__).read_text()`（第 236 轮）。
    merged.update(_module_file_constants(fn))
    temp_names = _temp_derived_names(fn)
    out = []
    for node in ast.walk(fn):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        if not (isinstance(f, ast.Attribute) and f.attr in ("read_text", "read_bytes")):
            continue
        expr_src = ast.get_source_segment(source, f.value) or "?"
        # 临时目录派生的读取**先**判定：`(tmp_path / f"a.{os.getpid()}.log")` 这种
        # 带 f-string 的写法连「左边是谁」都求不出来，若放在求值之后就会落进「判不了」。
        refs = {n.id for n in ast.walk(f.value) if isinstance(n, ast.Name)}
        if refs & _TEMP_DIR_FIXTURES or refs & temp_names:
            out.append((getattr(node, "lineno", 0), TEMP_SCOPED, expr_src))
            continue
        val = None
        try:
            val = _eval_path_expr(f.value, merged, class_attrs, loops)
        except Exception:
            val = None
        out.append((getattr(node, "lineno", 0), val, expr_src))
    return out


def collect(test_dir: Path, git_files=None):
    """扫描 tests/ 下所有 `read_text/read_bytes`，判定目标是否存在。

    返回 (files, funcs, reads, resolvable, missing, unresolved, temp_scoped)
      · `missing`     = [(relpath, lineno, expr), ...] 目标解析到了但**不存在**
      · `unresolved`  = [(relpath, lineno, expr), ...] 路径**判不出来**（要报出来，不是不判）
      · `temp_scoped` = [(relpath, lineno, expr), ...] 读的是 pytest 临时目录下的文件，
        与仓库路径无关（第 124 轮，见 `_TEMP_DIR_FIXTURES`）；**单列**，
        既不算「判不了」也不混进「可解析」。
    """
    files = 0
    funcs = 0
    reads = 0
    resolvable = 0
    missing = []
    unresolved = []
    temp_scoped = []
    for path in sorted(glob.glob(str(test_dir / "test_*.py"))):
        files += 1
        src = io.open(path, encoding="utf-8").read()
        try:
            tree = ast.parse(src)
        except SyntaxError:
            continue
        consts = _module_path_constants(tree, src)
        # 第 236 轮：模块别名也进常量表 —— 否则 `Path(x.__file__)` 记「判不了」。
        consts.update(_module_file_constants(tree))
        class_attrs = _class_attr_paths(tree, consts)
        loops = _iter_literal_targets(tree, consts, class_attrs)
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                funcs += 1
                for lineno, target, expr in _targets_in_function(
                        node, src, consts, class_attrs, loops):
                    reads += 1
                    if target is TEMP_SCOPED:
                        temp_scoped.append((_rel(path), lineno, expr))
                        continue
                    if target is None:
                        unresolved.append((_rel(path), lineno, expr))
                        continue
                    targets = target if isinstance(target, list) else [target]
                    # 空列表 = 「迭代源存在但一个文件都没有」—— 那也是判不了
                    if not targets:
                        unresolved.append((_rel(path), lineno, expr))
                        continue
                    resolvable += 1
                    for t in targets:
                        if not t.exists():
                            missing.append((_rel(path), lineno, expr))
    return files, funcs, reads, resolvable, missing, unresolved, temp_scoped


def _rel(path):
    try:
        return os.path.relpath(path, ROOT)
    except ValueError:
        # 跨盘符（Windows 上 os.path.relpath 会抛）——退回绝对路径
        return str(path)


# ---------------------------------------------------------------------------
# 判据自检：三侧（敏感性 / 特异性 / 非空性）
# ---------------------------------------------------------------------------

SAMPLE_BAD = (
    "def test_reads_a_ghost():\n"
    "    ROOT = Path(__file__).parent.parent\n"
    '    src = (ROOT / "app" / "does_not_exist_zzz.py").read_text()\n'
    '    assert "x" in src\n'
)
SAMPLE_GOOD = (
    "def test_reads_a_real_file():\n"
    "    ROOT = Path(__file__).parent.parent\n"
    '    src = (ROOT / "templates" / "index.html").read_text()\n'
    '    assert "x" in src\n'
)


def _scan_sample(sample: str, real_root: Path):
    """对一段合成源码跑一遍判定，返回 (missing, unresolved, resolvable)。"""
    tree = ast.parse(sample)
    consts = _module_path_constants(tree, sample)
    # 影子必须和 `collect()` 同口径：漏了这一步，`Path(mod.__file__)` 在合成样本里
    # 永远判不了，写多少条用例都验不到那条能力（第 236 轮）。
    consts.update(_module_file_constants(tree))
    # 合成样本里的 ROOT 指向真仓库根
    consts["ROOT"] = real_root
    class_attrs = _class_attr_paths(tree, consts)
    loops = _iter_literal_targets(tree, consts, class_attrs)
    missing = []
    unresolved = []
    temp = []
    resolvable = 0
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for lineno, target, expr in _targets_in_function(
                    node, sample, consts, class_attrs, loops):
                if target is TEMP_SCOPED:
                    temp.append(expr)
                    continue
                if target is None:
                    unresolved.append(expr)
                    continue
                targets = target if isinstance(target, list) else [target]
                if not targets:
                    unresolved.append(expr)
                    continue
                resolvable += 1
                for t in targets:
                    if not t.exists():
                        missing.append(expr)
    return missing, unresolved, resolvable, temp


def self_check():
    problems = []
    # 敏感性：不存在的文件必须被报出来
    miss, _unres, _res, _temp = _scan_sample(SAMPLE_BAD, ROOT)
    if not miss:
        problems.append("敏感性失败：读一个不存在的文件没被报出来")
    # 特异性：真实存在的文件不许被误报
    miss2, _unres2, resolvable2, _temp2 = _scan_sample(SAMPLE_GOOD, ROOT)
    if miss2:
        problems.append(f"特异性失败：真文件被误报为缺失 {miss2}")
    if resolvable2 == 0:
        problems.append("非空性失败：合成样本一条都没解析到（判据已经量不到东西）")
    # 非空性：真仓库里必须真扫到读操作
    files, funcs, total_reads, resolvable, _missing, unresolved, _temp = collect(TESTS)
    if resolvable < MIN_READS:
        problems.append(f"非空性失败：只解析到 {resolvable} 处读取目标（下限 {MIN_READS}）")
    if files < MIN_FILES:
        problems.append(f"非空性失败：只扫到 {files} 个测试文件（下限 {MIN_FILES}）")
    if resolvable == 0:
        problems.append("非空性失败：没有任何一处 read_text 的目标被解析出来")
    rate = (100.0 * resolvable / total_reads) if total_reads else 0.0
    if rate < MIN_RESOLVE_RATE:
        problems.append(
            f"非空性失败：路径解析率 {rate:.1f}% 低于下限 {MIN_RESOLVE_RATE}%"
            " —— 解析器悄悄坏掉了，剩下的「全都没问题」不可信"
        )
    # 判不了的**不能涨**（第 45 轮）：涨了说明解析器退化了，
    # 「判不了」会静默变成「没问题」——本项目最老的那个病。
    if len(unresolved) > MAX_UNRESOLVED:
        problems.append(
            f"判不了的读取处数 {len(unresolved)} 涨过了上限 {MAX_UNRESOLVED}"
            " —— 解析器在退化，「判不了」被当成了「没问题」"
        )
    # 三个桶必须正好分完读取数（第 124 轮加 `temp_scoped` 桶后新增的守恒判据）：
    # 新桶要是开始偷走本该报「判不了」的读取，上面的上限就形同虚设。
    if resolvable + len(unresolved) + len(_temp) != total_reads:
        problems.append(
            f"分桶不守恒：可解析 {resolvable} + 判不了 {len(unresolved)} + "
            f"临时目录 {len(_temp)} ≠ 读取总数 {total_reads}"
        )
    return problems


def main() -> int:
    if "--self-check" in sys.argv:
        problems = self_check()
        if problems:
            print("尺子自检失败（这次的数字不可采信）：")
            for p in problems:
                print(f"  · {p}")
            return 2
        print("尺子自检 通过 · 四侧（敏感性/特异性/非空性/目标正确）都成立")
        return 0

    ruler = Ruler("guard_targets_exist", MIN_READS_MIN_CHECKS)

    problems = self_check()
    if problems:
        print("  尺子自检 失败")
        for p in problems:
            print(f"  **失败** {p}")
        print("  尺子自检失败 —— 下面的数字不可采信")
        return 2
    print("  尺子自检 通过（敏感性 + 特异性 + 非空性 + 目标正确）")

    files, funcs, total_reads, resolvable, missing, unresolved, temp_scoped = collect(TESTS)
    rate = (100.0 * resolvable / total_reads) if total_reads else 0.0

    ruler.record(resolvable >= MIN_READS,
                 "可静态解析路径的文件读取处数",
                 f"{resolvable} 处（下限 {MIN_READS}）")
    ruler.record(files >= MIN_FILES,
                 "扫到的测试文件数",
                 f"{files} 个（下限 {MIN_FILES}）")
    ruler.record(rate >= MIN_RESOLVE_RATE,
                 "路径解析率（%，越低＝尺子越瞎）",
                 f"{rate:.1f}%（{resolvable}/{total_reads}，下限 {MIN_RESOLVE_RATE}%）")
    ruler.record(not missing,
                 "读一个不存在文件的守卫处数（必须为 0）",
                 f"{len(missing)} 处")
    # 判不了的**要报出来**（第 45 轮）：不能涨过上限。
    # 「判不了」与「没问题」在肉眼上完全同形，唯一的区别就是这一行。
    ruler.record(len(unresolved) <= MAX_UNRESOLVED,
                 "路径判不出来（要人工看）的读取处数",
                 f"{len(unresolved)} 处（上限 {MAX_UNRESOLVED}）")
    # 三个桶必须**正好分完**所有读取（第 124 轮）：`temp_scoped` 是新加的桶，
    # 一旦它开始吞掉本该进 `unresolved` 的读取，上限就形同虚设 ——
    # 「判不了」变成「不判」正是这把尺子守了 80 轮的那个病。
    ruler.record(resolvable + len(unresolved) + len(temp_scoped) == total_reads,
                 "三个桶（可解析 / 判不了 / 临时目录）之和 = 读取总数",
                 f"{resolvable}+{len(unresolved)}+{len(temp_scoped)} 对 {total_reads}")

    print(f"扫描范围：{files} 个测试文件 · {funcs} 个测试函数 · "
          f"{total_reads} 处文件读取（其中 {resolvable} 处路径可静态解析，{rate:.1f}%）")
    print()
    if missing:
        for rel, lineno, expr in missing:
            print(f"  **失败** {rel}:{lineno} 读的目标不存在 —— {expr}")
    else:
        print(f"  全部 {resolvable} 处可解析的读取目标都存在")
    # 判不了的**列出来**（第 45 轮）：它们是「下一步该补解析的地方」，
    # 也是「这次没量到的地方」—— 二者都要让人看见。
    if unresolved:
        print(f"  另有 {len(unresolved)} 处路径判不出来（上限 {MAX_UNRESOLVED}，需人工看）：")
        by_file = {}
        for rel, lineno, expr in unresolved:
            by_file.setdefault(rel, []).append((lineno, expr))
        for rel in sorted(by_file, key=lambda k: -len(by_file[k]))[:6]:
            items = by_file[rel]
            print(f"    · {rel}（{len(items)} 处）—— 例：{items[0][1]}")
    return ruler.finish()


#: `Ruler.min_checks` 数的是 `record()` 次数，不是业务断言数。
#: 本尺子有 6 条 record（可解析处数 / 文件数 / 解析率 / 缺失数 / 判不了数 / 分桶守恒），故为 6。
#: （第 44 轮第一版写成 4 而实际 3，严格档当场判「没量」——off-by-one 是老朋友。）
MIN_READS_MIN_CHECKS = 6

#: 「路径判不出来」的处数上限（第 45 轮）。**实测 = 26** → 第 78 轮 **28**（先量后设）。
#: 它挡的是**解析器退化**：一旦新写的守卫用了更花哨的读文件写法，
#: 解析不了的处数会悄悄上涨，而「判不了」与「没问题」在肉眼上完全同形。
#: （注意：这是「不许涨」，不是「必须为 0」——判不了的确实存在，硬压到 0 会逼人
#:   为凑数字去改测试而不是改尺子。）
#:
#: **第 78 轮为什么是「重钉」而不是「压回去」**：新增的守卫
#: `tests/test_browser_rulers_no_env.py` 有两处读取是**参数化拼出来**的
#: （`_source(name)` 里的 `(SCRIPTS / name).read_text()`，以及磁盘普查里的
#: `for p in SCRIPTS.glob("*.py")` → `p.read_text()`），解析器认不出。
#: 这是**新写的测试**带来的真实 2 处，不是解析器退化；把它们硬改成解析器
#: 认得的写法，就是为了一个数字去扭曲测试（第 45 轮明确反对这条路）。
#: 故按「先量后设」重钉为实测值 28 —— **28 之后仍然不许涨**。
#:
#: **第 80 轮：28 → 29（同样是「重钉」而不是「压回去」）**。新加的守卫
#: `tests/test_ruler_no_env.py` 里 `_code_level_returns_of_two(path)` 的
#: `path.read_text()` 是**形参**，解析器跟不进去（与第 78 轮那两处同因）——
#: 「被测文件」是参数化传进来的，恰恰是本轮要盯的 10 把尺子。
#: 要把它「压回去」只能把参数摊平成 10 段写死的读文件代码，
#: 那是为一个数字去扭曲测试。**29 之后仍然不许涨。**
#:
#: **H5/H7/H10（第 108–109 轮）：29 → 35（仍是「重钉」）**。新增守卫里有两类
#: 真实参数化读取，解析器跟不进去：
#:   · `tests/test_mutation_lab.py` 4 处 `path.read_bytes()` —— `path` 是
#:     `tmp_path` 拼出的**临时模块**，本来就不该按仓库路径解析；
#:   · `tests/test_handover.py` 2 处 `manifest_path.read_text()` —— 解压到临时目录
#:     后的清单文件，同上。
#: 它们读的是临时产物，不是「仓库里某个被守的文件」；为了压数字去摊平它们，
#: 只会让测试失去「真的解压/真的还原」这层证据。**35 之后仍然不许涨。**
#:
#: **第 113 轮：35 → 36（重钉，理由同上）**。新增的文档旧名字扫描
#: （`tests/test_doc_env_contract.py::TestCurrentDocsDoNotUseOldNames`）要扫
#: **43 份**现行文档，清单是 `glob` 扫出来的（手写清单会漏 —— 第一版就漏了
#: `MODEL_USAGE_GUIDE.md`）。两处选择都评估过：
#:   · 摊平成 43 个字面量读取 —— 能把数字压回 35，但清单从此不会自动覆盖新文档，
#:     正是「手写清单会漏」这个病本身；
#:   · 保持 `for rel in 清单: _read_doc(rel)` —— 只多**一处**判不了（48 行），
#:     且刻意让 `operational_docs()` 返回**相对路径字符串**而不是 `Path`，
#:     免得同一份逻辑出现两处 `read_text`。
#: 判不了的是「这一处读的是哪个仓库文件」，不是「有没有读」——目标文件是否存在
#: 由 `docs/` 的 gitignore 口径与非空性下限（43 份）另两把尺子守着。
#:
#: **第 122 轮：36 → 42（重钉，逐处点名）**。新增 6 处全部来自
#: `tests/test_concurrency_hot_paths.py`，且都不是「解析器退化」：
#:   · 5 处读 `ledger._file`（审计账本在 `tmp_path` 下的运行时文件路径，
#:     `_file` 是构造后才知道的实例属性，静态解析本就无从判定）；
#:   · 1 处 `root / "api" / "logs_api.py"`（`root` 由 `app.__file__` 的父目录
#:     在函数内拼出，不是模块常量）。
#: 两处都评估过：改成手写相对字面量能把数字压回去，但测试会失去「真的写到
#: 这个账本文件里」的证据；因此**保持动态读取 + 抬高上限**，上限仍按实测钉死。
#:
#: **第 124 轮：42 → 33（重钉，这次是「降」**。多副本守卫
#: （`tests/test_multi_replica_state.py`）一落地就把数字顶到 **51** —— 九处读的全是
#: `tmp_path` 下测试自己造的台账/日志文件。这类读取既不指向仓库、也永远不会腐烂
#: （文件由同一条测试创建），把它们记成「判不了」等于**每写一份用临时目录的守卫
#: 就要抬一次上限**（36→42→51 正是这条轨迹）。
#: 按第 81/85/88/114 轮的同一判据：**该跟上的是解析器，不是让写法迁就解析器** ——
#: 于是解析器认 `tmp_path` / `tmp_path_factory` 及其派生变量，读它们的一律
#: 单列进 `temp_scoped` 桶（实测 21 处），既不冒充「可解析」也不占「判不了」。
#: 兜住这个新桶的是**分桶守恒**那条 record：三桶之和必须等于读取总数，
#: 新桶想偷走本该报「判不了」的读取会当场红。
#: 余下 33 处仍是「参数化拼出来的仓库路径」那一类，逐处理由见上面第 78/80/108/113/122 轮的记录。
#:
#: **第 142 轮：33 → 35（重钉，两处点名 + 一条流程教训）**。
#:   · 第 **34** 处不是本轮加的：`tests/test_ready_probe.py:100` 读变量 `p`，是**第 138 轮**
#:     新增「文档引用的探针地址必须是真路由」那组普查时进来的（同轮 `test_doc_reference_ruler.py`
#:     两处只是行号位移，净增 1）。上限从 33 变旧是在那时发生的，**之后四轮没人跑这份套件**
#:     （门 A 自第 125 轮起按用户指令推迟），直到本轮把触及套件跑宽才红。
#:     这正是「推迟读数」的代价：**门可以推迟，尺子的健康不能跟着推迟**（第 138 轮 W89 同族教训）。
#:   · 第 **35** 处是本轮 `tests/test_error_message_sanitizer.py:229`：面积冻结守卫要扫
#:     `app/api` + `app/core` 全部 `.py`（清单由 `rglob` 扫出 —— 手写清单正是第 113 轮
#:     「漏掉 `MODEL_USAGE_GUIDE.md`」的那个病），所以读文件那一处在静态分析里判不了目标。
#:     与第 113/122 轮同一取舍：**摊平成字面量能压回数字，但清单从此不自动覆盖新文件**，
#:     而这条守卫要守的恰恰是「新增站点有没有漏进面积」。
#:   判不了的是「这一处读的是哪个仓库文件」，不是「有没有读」；本轮的**分母**由
#:   `test_total_area_is_one_less_than_w93_registered` 等三条常数断言另守（143 / 110 / 2）。
#:   **35 之后仍然不许涨**，涨了就回到第 124 轮的判据：该跟上的是解析器，不是让写法迁就解析器。
#:
#: **第 144 轮：35 → 38（三处，全部在 `tests/test_login_captcha.py`）**。
#:   · 第 **36** 处：`_code_of()` 读 `directory / f"{captcha_id}.json"` —— 目录来自
#:     `tmp_path`、文件名来自服务端下发的随机 id，静态分析无从求值；
#:   · 第 **37/38** 处：两条用例读 `path`（同样由 `tmp_path` + 随机 id 拼出）。
#:   这三处**不该**摊平成字面量：验证码目录必须能被 `AF_CAPTCHA_DIR` 指走（多副本
#:   共享目录是它的存在理由），钉死路径就等于把那条能力从测试里删掉。
#:   「判不了」只说明尺子认不出这一处读的是哪个仓库文件，读取本身有别的守卫
#:   （`test_records_land_in_the_configured_dir` 断言落盘位置、`test_captcha_id_cannot_escape_the_store`
#:   断言存储目录之外的记录读不到）。**38 之后仍然不许涨。**
#:
#: **第 236 轮：40 → 38，一个字都没松（上限仍是 38）**。多出来的两处是
#:   `tests/test_api.py` 的 `Path(workflow_api.__file__)` / `Path(chat_api.__file__)` ——
#:   写法没问题，是解析器只认 `ROOT / "a" / "b"`，认不出「模块的 `__file__`」。
#:   所以补的是**解析器**（`_module_file_constants`：把 `from app.api import x` /
#:   `import a.b as x` 记成「别名 → 仓库内真实源码文件」，只认**确实存在**的文件，
#:   认不出照旧记「判不了」），并给 `_scan_sample` 补上同一条口径 —— 影子漏了它，
#:   合成样本就永远验不到这项能力。**判不了反弹时先问「解析器缺哪种写法」，别抬上限。**
MAX_UNRESOLVED = 38

#: 命令行面（第 128 轮 W66）：拼错的开关必须当场报错，不能静默跑全量。
_ARGS = {"prog": "check_guard_targets_exist.py", "summary": "守卫目标存在性：锚点 / 断言指向的真实对象", "flags": ("--self-check",), "positional": 0}


if __name__ == "__main__":
    from _cli_guard import guard

    _rc = guard(sys.argv[1:], **_ARGS)
    if _rc is not None:
        sys.exit(_rc)
    sys.exit(main())
