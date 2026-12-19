"""前端取值链静态守卫（H8）：`$('id').value` 的 id 必须有来源。

第 90 轮守住了尺子里 `window.__` 与 DOM 探针的「有来源」，但**页面自己的取值链**
一直没守：把 `id="afTodoBody"` 改名或删掉，`$('afTodoBody').innerHTML=...` 仍在，
浏览器里只会在运行时抛 `Cannot set properties of null`，静态测试全绿。
本文件复用 R90 的判定思路（静态 id + 动态前缀），把这条链补上。
"""

import re
from pathlib import Path

INDEX = Path(__file__).resolve().parents[1] / "templates" / "index.html"

#: 实测值（先量后设）：index.html 里静态 id 664 个、取值点 646 处（第 190 轮重测）。
#: 取值点从「`.value` / `.innerHTML`」扩到「`.textContent`」：第 189 轮写计数行时
#: `$('tcCount').textContent=...` 这种写法同样会在 id 改名后运行时抛 null，
#: 而旧正则看不见它 —— 尺子看不见的名字就是白数。扩展前实测 141 处 textContent，
#: 无一例外都有来源（0 误报）。
#: 第 190 轮：训练数据集页改成卡片网格（新增 12 个静态 id：dsGrid_train / dsKw_train /
#: dsMeta_train / dsDetail_train / dsDT_train / dsDM_train / dsImp_train / dsSTb_train /
#: dsSMore_train / dsTrainAdd / dsNewName / dsNewDesc），重量 664 / 646。
#: 第 191 轮：评测数据集页改成「左 300px 类别面板 + 卡片网格」（新增 15 个静态 id：
#: evCatKw / evCatAdd / evCats / evKw / evAdd / evGrid / evMeta / evNewName / evNewDesc /
#: dsDetail_eval / dsDT_eval / dsDM_eval / dsImp_eval / dsSTb_eval / dsSMore_eval），
#: 实测 679 / 651（样本区写入点按表分叉后，dsSTb_eval / dsSMore_eval / dsDM_eval
#: 三处变成字面量写入，取值点 +5）。
#: 第 192 轮：问答对页改成参考站的问答对表（新增 18 个静态 id：qaKw / qaSourceType /
#: qaSource / qaGenBtn / qaSelBar / qaSelCount / qaSelAll / qaTb / qaPager / qaMeta /
#: qaAddDs / qaAddQ / qaAddA / qaAddBulk / qaDsName / qaDsDesc / qaModeOne / qaModeBatch），
#: 同时删掉 dsPageHtml 生成的模板 id（带 `${}`，本来就不计入静态 id）。实测 697 / 651：
#: 取值点没变 —— 新代码的读取走 `$('x')?.value`（可选链）与别名（`const tb=$('qaTb')`），
#: 这两种写法本正则都看不见，所以**它们不受这条守卫保护**（已知盲区，别当成已守）。
#: 第 193 轮：新增「登录日志」页（5 个静态 id：llAddress / llUser / llTb / llPager / llMeta），
#: 读取一律写成 `$('llAddress').value`（**不**用可选链），所以这条链真的被守住了。
#: 第 194 轮：PPT列表换版式 —— 删掉左栏模板树与 6 列表格的 id（ppTplTree / ppTplKw /
#: ppTplActs / ppTb / ppGenCard / ppGenOpen / ppTplKey 之外的 ppTpl* 等），新增
#: ppFiles / ppUploadBtn / ppKbBtn / ppKbBadge / ppAdvBtn / ppAdvPanel / ppGrid / ppListPane；
#: 模板列表页再删 ptKw / ptCats；另加知识库弹窗的「高级设置」按钮 id（kbeAdvBtn，
#: 跨页同名文本的定点）→ 实测 702 / 651。
#: 第 195 轮：主题配置页整页换掉（setMsg / setStats / setModels / setInfo 四个 id 与
#: setLoad 里十余处 innerHTML 写入一起删除，换成 thmPrimary / thmNav / thmLogoName /
#: thmHomeTitle / thmLogoNameN / thmHomeTitleN / thmRobots / thmPrev / thmNote / thmCal
#: 与两个色板容器）；问题反馈页把「推荐 / 相似问题 / 反馈统计 / 最近反馈」四段换成
#: 参考站的表单 + 反馈记录（fbTitle / fbBody / fbChars / fbSubmit / fbRecTb / fbRecMeta
#: 等，删掉 recList / simQ / simResult / fbStat / fbRecentTb）→ 实测 708 / 630。
#: 第 236 轮：重测 751 / 605。取值点比第 195 轮少 25 处，不是因为功能被删，而是
#: 这几轮改版把读取换成了**别名**（`const tb=$('qaTb')`）与**可选链**（`$('x')?.value`）——
#: 两种写法本正则都看不见（见第 192 轮那条已知盲区）。同一轮还删掉了三处对着
#: 已经不存在的 `#sideProvider` 的赋值：其中 loadProviders 的 catch 分支那处**没有守卫**，
#: 一进异常分支就抛 `Cannot set properties of null`，把「加载失败」的兜底一起打断。
#: 下限仍按「先量后设」：改成实测值。
MIN_IDS = 708
# 第 296 轮回填：第 293 轮删掉 #ttKw / #ttMeta 两处取值后没跟着改，本轮又新增
# #mpSearch / #mpBaseFilter 两处，真值 604。这是棘轮 —— 再掉就要有人解释。
# 第 297 轮：文件列表撤掉「业务」下拉（参考图没有该控件），少一处 `$('flBiz').innerHTML`。
MIN_USES = 603

_STATIC_ID_RE = re.compile(r"""id=["']([^"'{}<>$\s]+)["']""")
#: 动态拼出来的 id 前缀：`'fm_'+f.key`（JS）或 `id="fm_${…}"`（模板串）。
_DYNAMIC_PREFIX_RES = (
    re.compile(r"""['"]([A-Za-z0-9_]+_)['"]\s*\+"""),
    re.compile(r"""id=["']([A-Za-z0-9_]+_)\$\{"""),
)
_USE_RES = (
    re.compile(r"""\$\('#?([A-Za-z_][\w-]*)'\)\s*\.\s*(value|innerHTML|textContent)"""),
    re.compile(
        r"""getElementById\(['"]([A-Za-z_][\w-]*)['"]\)\s*\.\s*(value|innerHTML|textContent)"""
    ),
)


def static_ids(src: str) -> set[str]:
    return set(_STATIC_ID_RE.findall(src))


def dynamic_prefixes(src: str) -> set[str]:
    out = set()
    for pattern in _DYNAMIC_PREFIX_RES:
        out |= set(pattern.findall(src))
    return out


def value_uses(src: str) -> list[tuple[str, int]]:
    """[(id, 行号)] —— 只看 `.value` / `.innerHTML` / `.textContent` 三种写操作。"""
    out = []
    for pattern in _USE_RES:
        for m in pattern.finditer(src):
            out.append((m.group(1), src.count("\n", 0, m.start()) + 1))
    return out


def unsourced(src: str) -> list[tuple[str, int]]:
    ids = static_ids(src)
    prefixes = dynamic_prefixes(src)
    return [
        (dom_id, line)
        for dom_id, line in value_uses(src)
        if dom_id not in ids and not any(dom_id.startswith(p) for p in prefixes)
    ]


class TestValueChainHasASource:
    def test_the_page_source_is_non_empty(self):
        src = INDEX.read_text(encoding="utf-8")

        assert (
            len(static_ids(src)) >= MIN_IDS
        ), f"只读到 {len(static_ids(src))} 个静态 id（下限 {MIN_IDS}）—— 扫描器可能瞎了"
        assert (
            len(value_uses(src)) >= MIN_USES
        ), f"只读到 {len(value_uses(src))} 处取值（下限 {MIN_USES}）—— 扫描器可能瞎了"

    def test_every_value_use_has_a_source(self):
        src = INDEX.read_text(encoding="utf-8")
        bad = unsourced(src)

        assert not bad, "这些取值点的 DOM id 在页面里没有来源（改名/删除后会在运行时抛 null）：\n" + "\n".join(
            f"  {dom_id}（index.html:{line}）" for dom_id, line in bad
        )

    def test_a_known_static_id_is_recognised(self):
        src = INDEX.read_text(encoding="utf-8")
        uses = value_uses(src)

        # 行号随无关改动漂移，别钉死绝对行号：找到那处取值，再核对它被认出来。
        line = next(i for i, x in enumerate(src.splitlines(), 1) if "$('afTodoBody').innerHTML" in x)
        assert ("afTodoBody", line) in uses, "预期中的 $('afTodoBody').innerHTML 取值点没被找到（行号或写法变了）"
        assert unsourced(src) == []


class TestTheGuardHasTeeth:
    def test_unknown_id_is_reported_with_line(self):
        sample = "<div id=\"real\"></div>\n<script>\n$('ghost').innerHTML='x';\n</script>"

        assert unsourced(sample) == [("ghost", 3)]

    def test_static_id_and_dynamic_prefix_are_accepted(self):
        sample = (
            '<div id="real"></div>\n'
            '<div id="fm_${f.key}"></div>\n'
            "<script>\n"
            "$('real').value='a';\n"
            "$('fm_abc').innerHTML='b';\n"
            "getElementById('real').value='c';\n"
            "</script>"
        )

        assert unsourced(sample) == []

    def test_get_element_by_id_is_covered(self):
        sample = "<script>document.getElementById('ghost').value = 1;</script>"

        assert unsourced(sample) == [("ghost", 1)]

    def test_removing_a_real_page_id_points_at_the_use(self):
        """删掉页面里真实存在的 id，守卫必须指回取值处（而不是只对样例有效）。"""
        src = INDEX.read_text(encoding="utf-8")
        broken = src.replace('id="afTodoBody"', 'id="afTodoBodyRenamed"', 1)
        assert broken != src, "页面里找不到 afTodoBody 的 id —— 这个用例的前提已经过期"
        line = next(i for i, x in enumerate(src.splitlines(), 1) if "$('afTodoBody').innerHTML" in x)
        assert ("afTodoBody", line) in unsourced(broken)


#: 「软参数」控件 → 模板变量名。ctGenerate 会用这些控件的值**覆盖**同名的模板变量，
#: 所以 ctSelect 的去重名单必须用这些**变量名**，否则会多渲染一套敲了不算的输入。
_SOFT_MAP_RE = re.compile(r"\[\['ct\w+','([^']+)'\]")
_FIXED_RE = re.compile(r"const fixed=\{([^}]*)\}")
_FIXED_KEY_RE = re.compile(r"'([^']+)'\s*:\s*1")


def soft_param_names(src: str) -> set[str]:
    return set(_SOFT_MAP_RE.findall(src))


def fixed_variable_names(src: str) -> set[str]:
    match = _FIXED_RE.search(src)
    assert match, "找不到 ctSelect 里的 `const fixed={...}` 去重名单"
    return set(_FIXED_KEY_RE.findall(match.group(1)))


def missing_from_fixed(src: str) -> set[str]:
    return soft_param_names(src) - fixed_variable_names(src)


class TestSoftParamDedupeUsesVariableNames:
    """第 128 轮修：去重名单写的是控件标签「语言风格」，而变量名是「语气」。

    结果 social_post / marketing_copy 多渲染一个 `[data-v="语气"]` 文本框，
    而 ctGenerate 又用 #ctTone 覆盖 `values['语气']` —— 敲进去的字被无声丢掉，
    还因为覆盖后为空而提示「请填写：语气」。
    """

    def test_the_scan_finds_both_sides(self):
        src = INDEX.read_text(encoding="utf-8")

        assert soft_param_names(src), "没扫到软参数映射（写法变了？）"
        assert fixed_variable_names(src), "没扫到固定项去重名单（写法变了？）"

    def test_every_soft_control_variable_is_deduped(self):
        src = INDEX.read_text(encoding="utf-8")

        assert not missing_from_fixed(src), (
            "这些模板变量有专门的控件（ctGenerate 会用控件值覆盖它），"
            "却没进去重名单 —— 页面会多渲染一套被丢弃的输入："
            + "、".join(sorted(missing_from_fixed(src)))
        )

    def test_a_label_name_instead_of_the_variable_name_is_caught(self):
        sample = (
            "const fixed={'标题':1,'写作要点':1,'语言风格':1,'篇幅':1};\n"
            "[['ctTone','语气'],['ctChars','篇幅']].forEach(()=>{});\n"
        )

        assert missing_from_fixed(sample) == {"语气"}
