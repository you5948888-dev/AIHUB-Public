"""守「全站页面走查」这把尺子本身（第 48 轮新增）。

**为什么要单独守它**：`scripts/verify_ui_walk.py` 是全站 33 页的走查，
也是全站 23 把尺子里**最后一把没有自检、且下限与实测量同源**的。
第 48 轮实测出三个洞，本文件逐个钉住：

1. **「跳过播种」被当作「走查完成」** —— 空库 + 不带 `DATABASE_URL` 时，
   汇总行与种子化运行**逐字相同**（`33/33 通过 · 尺子判定：通过`，退出码 0）。
   而 `verify_ui_all.sh` 的注释早就写明「空库走查等于没走查，33/33 全绿是假的」
   —— 那句话**此前无人执行**。修法：播种做成判定项。
2. **下限与实测量同源** —— `min_checks=len(PAGES)` 时，把 `PAGES` 清空
   会得到 `量了 0 条断言 · 下限 0 · 尺子判定：通过`。修法：下限写字面量，
   再加一条「清单/下限/附加条数」三常量对账。
3. **没有自检** —— 补两侧（敏感性 / 特异性）。

本文件不 import 那个模块（它顶层 `import playwright` 并读 `sys.argv[1]`），
一律用 AST 取值 + `exec` 纯函数，与 `test_clipping_ruler.py` 同一做法。
"""

import ast
from pathlib import Path

ROOT = Path(__file__).parent.parent
SCRIPT = ROOT / "scripts" / "verify_ui_walk.py"
SUITE = ROOT / "scripts" / "verify_ui_all.sh"


def _src() -> str:
    return SCRIPT.read_text(encoding="utf-8")


def _code_only() -> str:
    """源码去掉**所有 docstring 与注释**，只留可执行代码，且**去掉 token 间的空白**。

    **第 48 轮实测踩过**：本文件最初的断言直接在整份源码上做子串匹配，
    于是 `assert "min_checks=len(PAGES)" not in src` 被**我自己的 docstring**
    打红 —— 那段 docstring 正要解释「这个写法是被禁的」。
    同一个坑 `check_static_guard_teeth.py` 早已登记（「token 只活在注释里」），
    这里用同一把尺子量自己：**断言只许看代码，不许看注释**。

    实现用 `tokenize`（不用正则 —— 正则会被字符串字面量里的引号绊倒）：
    · 丢掉 COMMENT；
    · 丢掉**落单的 STRING 语句**（即 docstring）—— 判据是「该 STRING 前面
      最近的有效 token 是 NEWLINE/INDENT/DEDENT/ENCODING」，即它自成一句；
    · 其余 token 原样拼接，**不加空白** —— 于是 `min_checks=MIN_CHECKS`
      在归一化文本里逐字可搜（原始源码里有没有空格都不影响）。
    """
    import io
    import tokenize

    src = _src()
    keep: list[str] = []
    prev_significant = tokenize.ENCODING
    try:
        toks = list(tokenize.generate_tokens(io.StringIO(src).readline))
    except tokenize.TokenError:
        return src
    for tok in toks:
        if tok.type == tokenize.COMMENT:
            continue
        if tok.type == tokenize.STRING and prev_significant in (
            tokenize.ENCODING, tokenize.NEWLINE, tokenize.INDENT,
            tokenize.DEDENT, tokenize.NL,
        ):
            # 自成一句的字符串 = docstring，丢掉
            prev_significant = tok.type
            continue
        if tok.type in (tokenize.NEWLINE, tokenize.NL, tokenize.INDENT, tokenize.DEDENT):
            prev_significant = tok.type
            continue
        keep.append(tok.string)
        prev_significant = tok.type
    return "".join(keep)


def _module_namespace() -> dict:
    """把脚本里**能独立求值的**模块级常量都求出来，放进一个命名空间。

    `ast.literal_eval` 只能吃字面量，而脚本里 `SELF_CHECK_CASES` 含
    `MIN_CHARS - 1` 这类 `BinOp`（第 48 轮实测：literal_eval 直接抛
    `malformed node`）。所以这里改成：按源码顺序**真 exec** 每个赋值语句，
    字面量求不出来的就跳过（它们多半引用 IO/ORM）。

    这样 `SELF_CHECK_CASES` 能正确求出，且 `MIN_CHARS` 这类被它引用的
    常量必须**先**被求值 —— 源码顺序天然满足。
    """
    ns: dict = {}
    src = _src()
    tree = ast.parse(src)
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            if not isinstance(target, ast.Name):
                continue
            seg = ast.get_source_segment(src, node)
            try:
                exec(compile(seg, f"<{target.id}>", "exec"), ns)  # noqa: S102
            except Exception:  # noqa: BLE001
                continue
    return ns


def _module_value(name: str):
    """AST 取模块级常量（不 import）。

    先试字面量（快、且能验出「不是纯字面量」这件事），
    失败再走 `_module_namespace()` 真求值（吃 `BinOp` 这类表达式）。
    """
    tree = ast.parse(_src())
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id == name
        ):
            try:
                return ast.literal_eval(node.value)
            except (ValueError, TypeError, SyntaxError, RecursionError):
                break
    ns = _module_namespace()
    if name not in ns:
        raise AssertionError(f"verify_ui_walk.py 里没有常量 {name}")
    return ns[name]


def _function_source(name: str) -> str:
    src = _src()
    tree = ast.parse(src)
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return ast.get_source_segment(src, node) or ""
    raise AssertionError(f"verify_ui_walk.py 里没有 {name}()")


def _exec_function(name: str):
    """把脚本里的某个纯函数取出来**真跑**（命名空间灌模块级常量 + 其它纯函数）。

    `main()` 不灌：它读 `sys.argv[1]`、起浏览器、连服务。
    `seed()` 也不灌：它要 `DATABASE_URL` 与 ORM。
    """
    ns = _module_namespace()
    src = _src()
    tree = ast.parse(src)
    for node in tree.body:
        if (
            isinstance(node, ast.FunctionDef)
            and node.name not in ("main", "seed")
            and node.name not in ns
        ):
            seg = ast.get_source_segment(src, node)
            exec(compile(seg, f"<{node.name}>", "exec"), ns)  # noqa: S102
    if name not in ns:
        raise AssertionError(f"verify_ui_walk.py 里没有可独立执行的 {name}()")
    return ns[name]


def _namespace_with_functions() -> dict:
    """常量 + 全部非 main/seed 纯函数 —— 给「改一个常量再验判据」用。"""
    ns = _module_namespace()
    src = _src()
    tree = ast.parse(src)
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name not in ("main", "seed"):
            seg = ast.get_source_segment(src, node)
            exec(compile(seg, f"<{node.name}>", "exec"), ns)  # noqa: S102
    return ns


# --------------------------------------------------------------------------- #
# 洞（一）：「跳过播种」不许被当作「走查完成」
# --------------------------------------------------------------------------- #
class TestSkippingTheSeedIsNotAWalk:
    def test_seed_reports_whether_it_actually_ran(self):
        """`seed()` 必须**返回**「播了没有」—— 调用方原先无从区分。

        只看源码：`seed()` 依赖 `DATABASE_URL` 与 ORM，无法独立 exec。
        """
        src = _function_source("seed")
        assert "-> bool" in src, "seed() 的返回类型没声明成 bool"
        assert "return True" in src, "seed() 没有把「播了」作为返回值报出来"
        # 签名的返回值部分不含 -> bool 才算「没返回」
        head = src.split("\n")[0]
        assert "-> bool" in head, f"seed() 的签名没有声明返回 bool：{head!r}"

    def test_main_treats_seed_result_as_a_recorded_assertion(self):
        """「没播种」必须是**记进尺子的断言**，不是提示行。

        改造前只有 `print("  未设置 DATABASE_URL，跳过播种（页面级检查仍然有效…）")`
        —— 那句括号里的话是未经证实的断言（第 48 轮实测反证了它），
        而汇总行照样打印「通过」、退出码 0。
        """
        src = _function_source("main")
        assert "seeded" in src, "main() 没有跟踪播种结果"
        # 必须搜**带引号的字符串字面量**，不能搜裸字样：`main()` 的 source segment
        # 里有一行注释写着「② 播种已执行」，搜裸字样是**恒真**的 ——
        # 第 87 轮实测：把那条断言的措辞改成「（已停用）」、真实断言名消失后，
        # 原断言（搜含注释的片段）仍然通过；注释里没有引号，所以这张判别式才能钉住它。
        assert '"播种已执行' in src, (
            "没有把「播种」记成一条断言（注释里的字样不算代码，带引号的字面量才算）"
        )
        # 提示行必须**删掉**那句自我开脱的措辞（只看代码，不看注释 ——
        # 注释里会引用这句话来说明它为什么不在了）
        code = _code_only()
        assert "页面级检查仍然有效" not in code, (
            "「页面级检查仍然有效」这句未经证实的断言还在 —— "
            "第 48 轮实测：空库下数据量相关的路径根本不执行，它不「仍然有效」"
        )

    def test_unseeded_run_is_not_green(self):
        """未播种 → 那条断言必须判负。

        静态钉法：`seeded` 出现在 `record(` 的第一个参数位置。
        （真跑要起服务+浏览器，放在横向验收里 —— 那时空库必须退 1。）
        """
        src = _function_source("main")
        # 形如：ruler.record(\n        seeded,\n        "播种已执行…
        idx = src.index('"播种已执行')
        head = src[max(0, idx - 200):idx]
        assert "seeded," in head, "「播种已执行」那条记录没有把 seeded 当判据"

    def test_service_down_goes_through_the_shared_entry(self):
        """服务未就绪必须走共享的 `require_service()`（第 80 轮），不再自己写退出码。

        第 48 轮这里钉的是「必须出现 `EXIT_NO_ENV`、不许出现 `return 2`」——
        退出码是对的，但那段代码**绕过了尺子**（不 `mark_no_env`、不打汇总行），
        「没量成」没被**声明**出来。第 80 轮把「服务没起」这层语义收进
        `_ui_ruler.require_service()` 之后，判据**重新指向新代码**：
        认那个调用，而不是认那个常量（锚点失效要改指新代码，不是删条目）。
        """
        code = _code_only()
        assert "require_service(ruler,BASE)" in code, (
            "服务未就绪没有走共享的 require_service() —— 退出码与判定档又多了一处来源"
        )
        assert "return 2" not in code, "还在自己写「服务未就绪 = 2」这个自造退出码"


# --------------------------------------------------------------------------- #
# 洞（二）：下限必须与实测量分处两个来源
# --------------------------------------------------------------------------- #
class TestTheFloorIsNotSameSourcedAsTheMeasurement:
    def test_min_checks_is_a_literal_not_len_pages(self):
        code = _code_only()
        assert "min_checks=len(PAGES)" not in code, (
            "下限又写回 `len(PAGES)` 了 —— 与实测量同源，"
            "清单被清空时 `实测 == 下限 == 0`，判据空转"
        )
        assert "min_checks=MIN_CHECKS" in code, "Ruler 没有用字面量下限 MIN_CHECKS"

    def test_the_three_constants_reconcile(self):
        """`MIN_CHECKS == MIN_PAGES + EXTRA_RECORDS` 且 `len(PAGES) == MIN_PAGES`。"""
        fn = _exec_function("_page_list_matches_floor")
        assert fn() == [], "常量对账函数在**当前**源码上就报错（说明改漏了）"

        pages = _module_value("PAGES")
        min_pages = _module_value("MIN_PAGES")
        extra = _module_value("EXTRA_RECORDS")
        min_checks = _module_value("MIN_CHECKS")
        assert len(pages) == min_pages, "MIN_PAGES 与 len(PAGES) 对不上"
        assert min_checks == min_pages + extra, "MIN_CHECKS ≠ MIN_PAGES + EXTRA_RECORDS"

    def test_the_reconciliation_catches_an_emptied_list(self):
        """清单被清空时，对账函数必须报出来（真喂合成输入验它）。"""
        ns = _namespace_with_functions()
        reconcile = ns["_page_list_matches_floor"]
        ns["PAGES"] = []
        assert reconcile() != [], "清单清空后对账函数没报出来（同源缺陷会复发）"
        ns["PAGES"] = ["a"] * 100
        assert reconcile() != [], "清单被撑大后对账函数没报出来"

    def test_the_reconciliation_catches_a_missing_extra_record(self):
        """附加断言被删却没改下限 → 对账必须报出来。"""
        ns = _namespace_with_functions()
        reconcile = ns["_page_list_matches_floor"]
        ns["EXTRA_RECORDS"] = 0
        assert reconcile() != [], "附加条数改成 0 后对账函数没报出来"

    def test_pages_has_no_duplicates(self):
        """清单里有重复项会让「量了 N 条」虚高（对账函数会报）。"""
        pages = _module_value("PAGES")
        assert len(set(pages)) == len(pages), f"PAGES 有重复项：{pages}"


# --------------------------------------------------------------------------- #
# 洞（三）：这把尺子也得有自检
# --------------------------------------------------------------------------- #
class TestTheRulerHasASelfCheck:
    def test_self_check_exists_and_is_wired_into_main(self):
        src = _function_source("main")
        assert "self_check()" in src, "main() 没先跑尺子自检"
        assert "EXIT_SELF_CHECK_FAILED" in src, "自检失败没有用共享尺子的退出码 2"
        assert "self_check" in _src(), "脚本里没有 self_check 函数"

    def test_self_check_runs_and_reports_problems(self):
        """真跑自检 —— 它在**当前**源码上必须通过。"""
        fn = _exec_function("self_check")
        ok, problems = fn()
        assert ok, f"尺子自检在当前源码上就失败：{problems}"
        assert problems == []

    def test_self_check_has_both_sides(self):
        """敏感性 + 特异性两侧都必须有场景 —— 少了非空性那一半会假通过。"""
        cases = _module_value("SELF_CHECK_CASES")
        expects = [c[3] for c in cases]
        assert any(e is False for e in expects), "自检没有「没量到」那一侧（敏感性没验）"
        assert any(e is True for e in expects), "自检没有「量到了」那一侧（特异性没验）"

    def test_the_measured_predicate_is_a_real_function(self):
        """判据抽成纯函数，才能被自检**真调用**（而不是静态断言字符串）。"""
        fn = _exec_function("page_is_measured")
        min_chars = _module_value("MIN_CHARS")
        # 敏感性：白屏 / 过短 / 没容器
        assert fn(0, True) is False, "白屏被判成「量到了」"
        assert fn(min_chars - 1, True) is False, "过短正文被判成「量到了」"
        assert fn(500, False) is False, "没有正文容器却被判成「量到了」"
        # 特异性：边界与正常
        assert fn(min_chars, True) is True, "恰在下限被误判成「没量到」"
        assert fn(500, True) is True, "正常页面被误判成「没量到」"


# --------------------------------------------------------------------------- #
# 「量到没量到」必须是独立于「有失败」的事实
# --------------------------------------------------------------------------- #
class TestMeasurementIsNotConflatedWithFailure:
    def test_report_records_whether_each_page_was_measured(self):
        src = _function_source("main")
        assert '"measured"' in src, "报告里没有逐页记录「量到了没有」"

    def test_unmeasured_pages_are_listed(self):
        src = _function_source("main")
        assert "unmeasured" in src, "没有把「没量到」的页收集起来（无从核对）"

    def test_the_summary_line_is_greppable(self):
        """汇总行要能被 runner/人抓到「量到几页」。"""
        src = _function_source("main")
        assert "量到内容" in src, "汇总行没有打出「量到内容 N/M 页」"


# --------------------------------------------------------------------------- #
# 上限：这几个常量/函数的存在本身
# --------------------------------------------------------------------------- #
class TestTheSuiteKnowsAboutThisRuler:
    def test_suite_runs_the_walk(self):
        suite = SUITE.read_text(encoding="utf-8")
        assert "verify_ui_walk.py" in suite, "横向验收没有跑 walk"
        assert "AF_VIEW=390x844" in suite, "横向验收没有跑窄屏 walk"
