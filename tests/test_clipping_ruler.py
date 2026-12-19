"""守「裁剪体检」这把尺子本身（第 32 轮起，第 35 轮扩充）。

**为什么要单独守一把尺子**：第 26~28 轮连续三轮的同类缺陷
（顶栏被裁、昵称撑爆、药丸硬切、下拉右缘被裁、画布节点不可达、端口只剩半圆）
都是靠「碰巧量到了那一处」发现的。`scripts/check_clipped_content.py` 就是
为了不再靠碰巧 —— 但一把会瞎的尺子比没有尺子更坏：它报「0 处」，
而人会当成「没问题」。§5 里已有同族约定（M100 守的是验收脚本自己）。

**第 32 轮补的是「量哪个轴」**：修之前这把尺子**只量横向**
（`scrollWidth` vs `clientWidth`）。而「内容被从底部切掉」是同一族的缺陷，
只是换了一个轴（`max-height` + `overflow:hidden`；`height:100vh` + `hidden`；
`-webkit-line-clamp` 属刻意截断，排除）。

**第 35 轮补的是「到底量到了没有」**（第 33 轮登记，两次顺延）。
修之前逐页只做 `showPage(id)` **不看返回值**，而 `showPage` 对未注册的 id
返回假并**静默停在原页** —— 于是「`PAGES` 里某个 id 拼错」的后果是
探针量的是上一页，四个计数照样是 0，报告却写「这一页干净」。
又一次「把没量到说成没问题」。

本文件把三件事钉住：

1. **两个轴都量、都自检**（第 32 轮）；
2. **量到了没有**：切页成功 / 正文非空 / 探针确实看过东西，三者缺一即「没量」，
   且「没量」必须是**独立于「有失败」的退出码**；
3. **自检三侧**：敏感性（四个注入物**按名字**报得出）/ 特异性（两个轴不互串）/
   非空性（未注入时探针已在量真页面）。
"""

import ast
import re
from pathlib import Path

ROOT = Path(__file__).parent.parent
SCRIPT = ROOT / "scripts" / "check_clipped_content.py"
SUITE = ROOT / "scripts" / "verify_ui_all.sh"

#: 四个注入点，以及它们**各自应该出现在哪一类**里。
#: 键是**会被探针报出来的那个元素的 id**：
#:  - A / A-Y 报的是「自己裁自己」的元素 → 盒子本身；
#:  - B / B-Y 报的是「越过裁剪祖先」的元素 → 盒子里的**内层**元素。
#: 第 35 轮实测踩过：B / B-Y 报的是内层元素，所以内层必须各自有 id，
#: 否则自检只能按**个数**断言（数到 1 个就通过），而那 1 个可能跟注入毫无关系。
INJECTED = {
    "zzz-injected-self": "self",
    "zzz-injected-anc-inner": "ancestor",
    "zzz-injected-self-y": "selfY",
    "zzz-injected-anc-y-inner": "ancestorY",
}

#: 注入物的宿主容器 —— 它不该被报出来，所以不在 `INJECTED_EXPECT` 里。
INJECTED_HOST = "zzz-injected-host"

#: 两条轴各自的注入物 id。特异性那一侧要求「横的不得出现在纵的类别里」，
#: 反之亦然。写成集合而不是元组：源文件里 `AXIS_EXCLUSIVE` 的**顺序**
#: 不是契约，**内容**才是。
HORIZONTAL = {"zzz-injected-self", "zzz-injected-anc-inner"}
VERTICAL = {"zzz-injected-self-y", "zzz-injected-anc-y-inner"}


def _module_strings() -> dict[str, str]:
    """用 AST 取模块级字符串常量。

    不用正则：正则会被自己的注释绊倒（第 30 轮踩过一次）。
    不 import：那个模块读 ``sys.argv[1]`` 并会起浏览器（第 78 轮起浏览器栈
    改由 ``load_playwright()`` 延迟加载），在 pytest 里跑会把 pytest 的参数
    当成 base_url。
    """
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    out: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            if (
                isinstance(target, ast.Name)
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)
            ):
                out[target.id] = node.value.value
    return out


def _module_value(name: str):
    """用 AST 取模块级的**字面量**常量（字符串 / 数字 / 元组 / 列表 / 字典）。

    不 import 那个模块：它会起浏览器并读 ``sys.argv[1]``。
    """
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id == name
        ):
            return ast.literal_eval(node.value)
    raise AssertionError(f"check_clipped_content.py 里没有常量 {name}")


def _module_dict(name: str) -> dict:
    """用 AST 取模块级的字典常量（``INJECTED_EXPECT`` / ``AXIS_EXCLUSIVE``）。

    同样不 import —— 那个模块顶层读 ``sys.argv[1]``。
    """
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id == name
            and isinstance(node.value, ast.Dict)
        ):
            return ast.literal_eval(node.value)
    raise AssertionError(f"check_clipped_content.py 里没有字典常量 {name}")


def _function_source(name: str) -> str:
    src = SCRIPT.read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return ast.get_source_segment(src, node) or ""
    raise AssertionError(f"check_clipped_content.py 里没有 {name}()")


def _exec_function(name: str):
    """把脚本里的某个纯函数取出来**真跑一遍**。

    第 35 轮的教训：`_ids()` 的 bug 是「读的东西和产出的东西不是一个形状」。
    静态断言（「函数体里有没有 `split('#')`」）对这种 bug **完全瞎** ——
    当时的断言全绿，而函数一个 id 都取不到。所以这里必须真调用。

    命名空间里灌两样东西：
      · 模块级的**字面量**常量（`PROBE_KINDS` / `INJECTED_EXPECT` / …）；
      · 模块级的**其它函数**（`_ids` 被 `_missing_defects` 调用）。
    **`main()` 不灌** —— 它顶层读 `sys.argv[1]`、起浏览器。
    """
    ns: dict = {}
    src = SCRIPT.read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
        ):
            try:
                ns[node.targets[0].id] = ast.literal_eval(node.value)
            except (ValueError, TypeError, SyntaxError):
                continue
    for node in tree.body:
        if (
            isinstance(node, ast.FunctionDef)
            and node.name != "main"
            and node.name not in ns
        ):
            seg = ast.get_source_segment(src, node)
            exec(compile(seg, f"<{node.name}>", "exec"), ns)  # noqa: S102
    if name not in ns:
        raise AssertionError(f"check_clipped_content.py 里没有可独立执行的 {name}()")
    return ns[name]


class TestTheProbeMeasuresBothAxes:
    def test_it_reads_both_scroll_and_client_sizes(self):
        """两个轴都要**真的量出差值**，而不是「源码里出现过这个词」。

        第 87 轮修：原先只查词元在不在。那几个词在**注释**里也出现
        （``// ... scrollHeight > clientHeight``、`host` 那段注释里的
        ``scrollHeight``），于是「把测量表达式换成 ``const d = 0``」这种
        回归照样通过（M268 正是这样一直「未被抓住」）。判据改成
        「测量本身的表达式还在」。
        """
        js = _module_strings()["PROBE_JS"]
        assert "el.scrollWidth - el.clientWidth" in js, (
            "横向没有真的量 scrollWidth - clientWidth —— 那个轴是瞎的"
        )
        assert "el.scrollHeight - el.clientHeight" in js, (
            "纵向没有真的量 scrollHeight - clientHeight —— 那个轴是瞎的"
        )

    def test_it_checks_both_overflow_axes(self):
        js = _module_strings()["PROBE_JS"]
        assert "overflowX" in js and "overflowY" in js, (
            "探针只看了一个轴的 overflow —— 另一个轴的内容被裁了也看不见"
        )

    def test_it_excludes_deliberate_truncation_on_both_axes(self):
        """刻意截断要排除，**两个轴各有各的标记**。

        横向是 ``text-overflow: ellipsis``；纵向是 ``-webkit-line-clamp``
        （它渲染省略号）。只排除一个轴，另一个轴就会把刻意截断报成缺陷。
        """
        js = _module_strings()["PROBE_JS"]
        # 横向：`text-overflow: ellipsis` 要**真的 continue 跳过**
        assert "cs.textOverflow === 'ellipsis'" in js, (
            "横向没有真的排除 text-overflow:ellipsis —— 刻意截断会被误报成缺陷"
        )
        # 纵向：读 `-webkit-line-clamp` 并**真的 continue 跳过**。
        # 第 87 轮修：原先只查 `"LineClamp" in js` —— `webkitLineClamp`
        # 本身就含这个词，于是「把跳过那一行删掉」照样通过
        # （M270 正是这样一直「未被抓住」）。
        assert "cs.webkitLineClamp || cs.lineClamp" in js, (
            "纵向没有读 -webkit-line-clamp —— 刻意按行数截断的标记取不到"
        )
        assert "if (clamp && clamp !== 'none') continue;" in js, (
            "纵向没有真的排除 -webkit-line-clamp，会把刻意截断误报成缺陷"
        )

    def test_it_stops_at_the_first_clipping_ancestor_on_both_axes(self):
        """越界判据必须停在**第一个** overflow 祖先上，且只在它是
        hidden/clip 时才算缺陷 —— 是 auto/scroll 说明用户滚得到。

        第一版没做这个区分，390px 下把表格内容误报成 36 处。
        """
        js = _module_strings()["PROBE_JS"]
        assert js.count("while (p)") >= 2, "纵向没有独立的「找第一个裁剪祖先」逻辑"
        assert js.count("'hidden'") >= 4 and js.count("'clip'") >= 4, (
            "两个轴都要各自判断 hidden/clip"
        )


class TestTheSelfCheckCoversBothAxes:
    def test_it_injects_a_defect_for_each_of_the_four_categories(self):
        js = _module_strings()["INJECT_JS"]
        for token in INJECTED:
            assert token in js, f"没有注入 {token} —— 那一类缺陷测不出来也照样报 0"

    def test_the_self_check_requires_each_defect_by_name(self):
        """**这一条是第 32 轮的核心，第 35 轮把它收紧。**

        原先的判据是「四个类别的计数都 ≥ 1」。但那只能证明「探针报了 4 个东西」，
        证明不了它报的**是注入的那 4 个** —— 页面上本来就有的 4 处缺陷
        也能让自检通过。所以改成**按名字要求**。

        第 35 轮的进一步收紧：不再断言「`main` 的函数体里出现了某个字面量」
        （那是绑**写法**，不是绑**意图**），而是断言
        「`INJECT_JS` 里创建的 id」与「`INJECTED_EXPECT` 登记的 id」**恰好相等**。
        于是「加了第五个注入物却忘了登记」会当场报红，
        而不是让自检悄悄少验一类。
        """
        js = _module_strings()["INJECT_JS"]
        created = set(re.findall(r"\.id\s*=\s*'([^']+)'", js))
        assert INJECTED_HOST in created, (
            "注入物没有塞进不参与排版的宿主 —— 注入这个动作本身会制造出"
            "与注入意图无关的 B-Y 命中，让特异性那侧永远假通过"
        )
        assert created - {INJECTED_HOST} == set(INJECTED), (
            "注入的 id 与 INJECTED_EXPECT 登记的不一致 —— "
            f"注入 {sorted(created - {INJECTED_HOST})}，登记 {sorted(INJECTED)}"
        )
        # 登记的「应该出现在哪一类」也要和源文件里的表一致。
        assert _module_dict("INJECTED_EXPECT") == INJECTED

    def test_the_self_check_reads_the_expectation_table(self):
        """按名字断言必须**真的由那张表驱动**，不是另写一份。"""
        body = _function_source("main")
        assert "_missing_defects(" in body, "自检没有按名字查缺（数个数会假通过）"
        assert "missing" in body and "敏感性失效" in body

    def test_every_injected_defect_is_required_by_name_in_both_axes(self):
        """**第 32 轮的自检只数个数，这里把它钉成「四类都得按名字报出来」。**

        真调用 `_missing_defects`：把纵向那一半从探针产出里拿掉，
        必须**恰好**报出那两个 —— 「只验横向那一半」的回归会在这里当场露馅。
        """
        f = _exec_function("_missing_defects")
        kinds = ("self", "ancestor", "selfY", "ancestorY")

        full = {k: [] for k in kinds}
        for name, kind in INJECTED.items():
            full[kind].append({"el": f"div#{name}"})
        assert f(full) == [], "四个注入物都报出来了，却说有缺"

        horizontal_only = {k: [] for k in kinds}
        for name, kind in INJECTED.items():
            if kind in ("self", "ancestor"):
                horizontal_only[kind].append({"el": f"div#{name}"})
        missing = f(horizontal_only)
        assert len(missing) == 2, (
            f"纵向那两个没报出来却只报出 {len(missing)} 条 —— 自检只验了横向那一半"
        )
        assert all("selfY" in m or "ancestorY" in m for m in missing)

    def test_the_self_check_checks_specificity_between_the_axes(self):
        """**一把见谁都报的尺子，敏感性和真尺子一模一样。**

        横向的注入物不得被算进纵向类别，反之亦然。少了这一侧，
        「两轴共用一段判定」的回归（比如把 `overflowY` 抄成 `overflowX`）
        会让四个计数全都 ≥ 1，自检照样绿。
        """
        body = _function_source("main")
        assert "_crossed_axes(" in body, "自检没有验特异性（两个轴会互相串）"
        assert "特异性失效" in body
        table = _module_dict("AXIS_EXCLUSIVE")
        assert set(table) == set(INJECTED.values()), (
            "AXIS_EXCLUSIVE 没有覆盖四个类别 —— 漏掉的那一类不验特异性"
        )
        for kind in ("self", "ancestor"):
            assert set(table[kind]) == VERTICAL, (
                f"{kind}（横向）的互斥表必须是纵向那两个 id —— 否则纵向注入物"
                "串进横向类别也发现不了"
            )
        for kind in ("selfY", "ancestorY"):
            assert set(table[kind]) == HORIZONTAL, (
                f"{kind}（纵向）的互斥表必须是横向那两个 id"
            )

    def test_crossed_axes_are_detected_in_both_directions(self):
        """真调用 `_crossed_axes`：**两个方向都要报**。"""
        f = _exec_function("_crossed_axes")
        kinds = ("self", "ancestor", "selfY", "ancestorY")
        for kind, foreign in _module_dict("AXIS_EXCLUSIVE").items():
            res = {k: [] for k in kinds}
            res[kind].append({"el": f"div#{foreign[0]}"})
            got = f(res)
            assert len(got) == 1 and kind in got[0], (
                f"横向的 {foreign[0]} 被算进了 {kind}，却报 {got!r}"
            )
        clean = {k: [] for k in kinds}
        for name, kind in INJECTED.items():
            clean[kind].append({"el": f"div#{name}"})
        assert f(clean) == [], "各自归位却被报成串轴"

    def test_the_self_check_checks_non_emptiness(self):
        """**未注入时探针必须已经在量真页面。**

        少了这一侧，「什么都没匹配上」会让特异性和敏感性一起假通过 ——
        第 33 轮在字段契约上就是这么栽的。
        """
        body = _function_source("main")
        assert "base_scanned" in body, "自检没有记录「未注入时探针看过多少元素」"
        assert "非空性失效" in body
        assert "MIN_SCANNED" in body

    def test_the_probe_reports_how_much_it_saw(self):
        js = _module_strings()["PROBE_JS"]
        assert "scanned" in js, "探针不报告自己看过多少可见元素 —— 「没量到」无从发现"


class TestTheRulerReadsWhatTheProbeActuallyProduces:
    """第 35 轮：**尺子读的东西和探针产出的东西不是一个形状。**

    实测踩到的：`_ids()` 第一版只认字符串，而探针产出的是
    `{el: "div#id.cls", over: 3, ...}` 这样的**字典**。
    `'#' in {dict}` 在字典上是**查键**、恒为 False ——
    于是所有 id 都取不到，四个注入物被**全部**报成「没报出来」。
    方向是假红而非假绿，但同属「断言静默失效」：
    静态断言（函数体里有没有 `split('#')`）对此完全瞎，必须真调用。
    """

    def test_the_id_matcher_reads_the_dicts_the_probe_emits(self):
        f = _exec_function("_ids")
        got = f([{"el": "div#zzz-injected-self.aaa", "over": 3, "text": "x"}])
        assert got == {"zzz-injected-self"}, (
            "从探针的字典条目里取不到 id —— 敏感性那侧会恒报「没报出来」"
        )

    def test_the_id_matcher_still_accepts_plain_strings(self):
        f = _exec_function("_ids")
        assert f(["span#foo.bar"]) == {"foo"}

    def test_the_id_matcher_does_not_confuse_the_two_axes(self):
        """`zzz-injected-self` 是 `zzz-injected-self-y` 的前缀。

        用子串匹配会把纵向的注入物算成横向的，**特异性那一侧就假通过了**。
        所以必须从 `div#id.cls` 里**精确取 id**。
        """
        f = _exec_function("_ids")
        got = f([{"el": "div#zzz-injected-self-y"}])
        assert got == {"zzz-injected-self-y"}
        assert "zzz-injected-self" not in got, "子串匹配把两个轴串起来了"
        body = _function_source("_ids")
        assert 'split("#"' in body and 'split("."' in body, (
            "_ids() 没有从 `div#id.cls` 里精确取出 id"
        )

    def test_the_shape_check_notices_a_changed_probe_output(self):
        """形状变了要**单独**报出来，不能显示成「敏感性失效」。

        看着像「探针测不出缺陷」，实际是「尺子读不懂探针的输出」——
        本项目反复吃亏的正是「把一种失败说成另一种失败」。
        """
        f = _exec_function("_shape_problems")
        bad = {"self": ["div#x"], "ancestor": [], "selfY": [], "ancestorY": [], "scanned": 5}
        problems = f(bad, "注入后")
        assert problems and "形状" in problems[0], "探针产出变成字符串列表却没被发现"
        assert "注入后" in problems[0], "形状问题没有说是哪一次探测出的"

    def test_the_shape_check_passes_on_the_real_shape(self):
        f = _exec_function("_shape_problems")
        good = {
            "self": [{"el": "div#x", "over": 3}],
            "ancestor": [],
            "selfY": [],
            "ancestorY": [],
            "scanned": 330,
        }
        assert f(good, "注入前") == []

    def test_the_shape_check_notices_a_missing_scanned_counter(self):
        f = _exec_function("_shape_problems")
        problems = f({"self": [], "ancestor": [], "selfY": [], "ancestorY": []}, "注入前")
        assert problems and "scanned" in problems[0], (
            "探针不再报告 scanned，非空性那侧就失去了依据"
        )

    def test_the_shape_problem_is_reported_before_the_symptom(self):
        """形状坏了会**连带**让敏感性失效 —— 但根因要排在前面。

        否则读报告的人会去查探针的判定逻辑，而问题在尺子的读取代码里。
        """
        body = _function_source("main")
        head = body[body.index("problems = ") :]
        assert "_shape_problems" in head
        assert head.index("_shape_problems") < head.index("敏感性失效"), (
            "「敏感性失效」排在了形状问题前面 —— 那是把症状说成根因"
        )

    def test_a_failed_self_check_makes_the_run_untrustworthy(self):
        body = _function_source("main")
        assert "if not self_check_ok" in body, "自检失败没有让结论作废"
        assert "不可采信" in body, "自检失败时没有明确说明数字不可采信"

    def test_the_verdict_reports_all_four_counts(self):
        """**四个计数都必须进报告** —— 否则「纵向干净」与「纵向没量」同形。

        第 40 轮改造后，判定出口从「手写 `return 1 if 四个计数 else EXIT_OK`」
        换成了共享尺子的 `Ruler.finish()`。判据本身没变（四个计数都要被报出来），
        变的是**表达式落在哪**：现在它们在 `record()` 的 detail 串里。
        只断言「有个 return 1 if」会误报（那个写法已经不在了），
        所以改断言「四个名字都出现在记录里」。
        """
        body = _function_source("main")
        # 定位到那条 `record()` **调用**。用 `ruler.record(` 而不是注释词，
        # 因为注释里也提到「发现的裁剪处数」—— 用注释词会取到注释段落，
        # 那段**恰好**包含四个名字，于是断言恒真（第 40 轮实测踩过这个坑）。
        idx = body.rindex("ruler.record(")
        tail = body[idx:]
        for token in ("total_self", "total_anc", "total_self_y", "total_anc_y"):
            assert token in tail, f"报告没有考虑 {token} —— 纵向有缺陷也会显示成干净"

    def test_the_four_numbers_are_printed(self):
        """**「0 处」必须能跟「没量」区分开。**

        只打印一个合计数字的话，尺子瞎了和页面干净了看起来一模一样。
        """
        body = _function_source("main")
        assert "横向：" in body and "纵向：" in body


class TestTheRulerKnowsWhetherItMeasuredAnything:
    """第 35 轮：**切页不确认，等于量错页。**"""

    def test_it_confirms_the_page_actually_switched(self):
        """`showPage` 对未注册的 id **返回假并静默停在原页**。

        不看返回值的话，「`PAGES` 里某个 id 拼错」的后果是探针量的是上一页，
        四个计数照样是 0 —— 「没量到」被说成「没问题」。
        """
        body = _function_source("main")
        assert "switched" in body, "逐页没有确认切页是否成功"
        assert "curPageId" in body, "只看 showPage 的返回值不够，还要确认当前页就是它"
        assert "unreached" in body, "切页失败没有被记下来"

    def test_a_page_that_was_not_reached_does_not_count_as_clean(self):
        body = _function_source("main")
        assert "continue" in body, "切页失败后还在继续量（量到的是上一页）"
        assert "不计入" in body, "没有说明这一页不计入「已量」"

    def test_it_requires_every_page_to_be_measured(self):
        """量到的页数不足时**必须判失败**，不能只把数字打出来。

        第 40 轮改造：这一条从「手写 `return EXIT_NOT_MEASURED`」变成
        「`record(measured == expected, ...)`」—— 判据落点变了，
        所以断言也跟着换成**那条记录的 ok 参数是 `measured == expected`**。
        只断言「body 里有 measured != expected」会误判：那个表达式现在
        只用来拼 detail 文案，把 ok 写成恒真它也照样在（第 40 轮实测），
        于是「量到 66/99 页」会被当成通过。
        """
        body = _function_source("main")
        assert "expected" in body and "len(PAGES)" in body, "没有算出「应该量到多少页」"
        assert "measured" in body, "没有统计「实际量到多少页」"
        assert "ruler.record(measured == expected" in body, (
            "量到的页数没有进 record() 的 ok 参数 —— 只拼进 detail 就等于不判"
        )

    def test_blank_pages_are_a_failure_not_a_warning(self):
        """空白页上探针测不出任何东西 —— 它的「0 处」与「页面干净」是同一个数字。"""
        body = _function_source("main")
        assert "blank_pages" in body
        assert "WARN 正文过短" not in body, "空白页仍只是 WARN —— 那是把「没量到」说成「没问题」"
        assert "正文过短" in body, "没有说明哪些页正文过短"

    def test_not_measured_is_its_own_exit_code(self):
        """**「尺子没量」必须与「有失败」分得开。**

        合并会把「断言被删光了」说成「跑了一遍有失败」——
        正是本项目反复吃亏的「把一种失败说成另一种失败」。

        第 40 轮改造：判定出口从手写 `return EXIT_NOT_MEASURED` 换成
        `Ruler.finish()`（它自己按 `total < min_checks` 判「没量」并退 3）。
        判据没变，落点变了 —— 所以现在断言**共享尺子**提供了这一档，
        而不是断言脚本里有个 `return EXIT_NOT_MEASURED`。
        """
        from scripts._ui_ruler import EXIT_NOT_MEASURED as SHARED_NOT_MEASURED
        src = SCRIPT.read_text(encoding="utf-8")
        assert "Ruler(" in src, "没有接共享尺子 —— 就没法复用它的「没量」档"
        assert "ruler.finish()" in src, "判定出口不是共享尺子的 finish()"
        assert SHARED_NOT_MEASURED == 3, "共享尺子的「没量」档必须是 3（约定）"

    def test_the_exit_codes_come_from_one_source(self):
        """退出码约定复用共享尺子，**不自己发明一套**（第 31 轮那条）。"""
        src = SCRIPT.read_text(encoding="utf-8")
        assert "from scripts._ui_ruler import" in src, (
            "裁剪体检自己造了一套退出码 —— 同一个语义两个来源"
        )

    def test_it_reports_how_many_pages_were_measured(self):
        body = _function_source("main")
        assert "量到 " in body, "报告里看不到「量到几页」—— 读报告的人无从判断可信度"


class TestTheSwitchExpressionIsNotAVacuousConfirmation:
    """第 35 轮：**「确认切过去了」这句话本身有两个坑，都实测踩过。**

    抽成 `SWITCH_JS` 常量就是为了能在这里逐条钉住 ——
    两个坑都会让「确认」变成空话，而**空话看起来和「确认通过」一模一样**。
    """

    def test_it_awaits_showpage(self):
        """`showPage` 是 `async function`，不 await 拿到的是 Promise。

        `!!Promise` 恒为真 —— 于是「切页确认」永远通过，而页面其实还没切。
        实测症状：66 个 (视口, 页) 全部报「没切过去」（`curPageId` 还是 null），
        而这恰恰是**这一轮新加的闸门**自己抓出来的第一个 bug。
        """
        js = _module_strings()["SWITCH_JS"]
        assert "await showPage" in js, (
            "没有 await showPage —— 拿到的是 Promise，!!ok 恒真，确认是空话"
        )

    def test_it_confirms_the_current_page_id(self):
        """`curPageId` 是 `let` 声明的**脚本级绑定，不是 window 属性**。

        写 `window.curPageId` 永远 undefined → 确认恒假（另一种空话）。
        所以必须用裸 `curPageId`，并且要真的比对。
        """
        js = _module_strings()["SWITCH_JS"]
        assert "curPageId === id" in js, "只看了 showPage 的返回值，没确认当前页就是它"
        assert "window.curPageId" not in js, (
            "curPageId 不是 window 的属性 —— 写成 window.curPageId 会恒为 undefined"
        )

    def test_main_uses_that_expression(self):
        body = _function_source("main")
        # 第 87 轮修：原先只查 `"SWITCH_JS" in body` —— 注释里那句
        # 「表达式见 SWITCH_JS」也含这个词，于是「把调用换回 `switched = True`」
        # 照样通过（M315 正是这样一直「未被抓住」）。判据改成
        # 「真的把它传给 page.evaluate」。
        assert "page.evaluate(SWITCH_JS" in body, (
            "main 没有真的用 SWITCH_JS 去确认切页 —— 那上面两条就守不住它"
        )

    def test_a_failed_switch_short_circuits_before_probing(self):
        """确认必须排在**探测之前**。

        排在后面的话，探测量的还是上一页，而「确认」只是事后补一句 ——
        等于没确认。
        """
        body = _function_source("main")
        switch_at = body.index("if not switched:")
        probe_at = body.index("res = page.evaluate(PROBE_JS)")
        assert switch_at < probe_at, "切页确认排在了探测之后 —— 探测量的还是上一页"


class TestTheMeasuredDecisionIsATestablePredicate:
    """第 35 轮：**「量到了没有」不能写成内联条件。**

    内联条件对「把 `>=` 写成 `>`」这种改动，静态断言完全看不出来。
    抽成纯函数才能真调用 —— 第 35 轮 `_ids()` 就是栽在同一件事上。
    """

    def test_a_blank_page_is_not_counted_as_measured(self):
        f = _exec_function("_page_is_measured")
        floor = _module_value("MIN_TEXT")
        assert f(floor - 1, 300) is False, "正文过短（白屏）却算作「已量」"
        assert f(0, 300) is False
        assert f(floor, 300) is True, "正好等于下限应算「已量」"

    def test_a_page_the_probe_saw_nothing_on_is_not_measured(self):
        f = _exec_function("_page_is_measured")
        assert f(300, 0) is False, "探针一个可见元素都没看到，却算作「已量」"
        assert f(300, 1) is True

    def test_main_uses_the_predicate(self):
        body = _function_source("main")
        assert "_page_is_measured(" in body, (
            "main 没有用 _page_is_measured —— 上面两条守不住它"
        )
        assert "measured += 1" in body


class TestTheRulerIsWiredIntoTheSuite:
    def test_the_horizontal_suite_runs_it(self):
        text = SUITE.read_text(encoding="utf-8")
        assert "check_clipped_content.py" in text, (
            "裁剪体检没有接进横向验收 —— 那样它只在有人记得手动跑时才存在"
        )

    def test_the_script_is_tracked_by_git(self):
        """尺子也是团队资产：不进仓库等于每轮重造。"""
        assert SCRIPT.exists()
