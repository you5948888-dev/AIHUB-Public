"""`check_static_guard_teeth.py` 这把尺子自己有牙吗？（第 39 轮）

**为什么必须专门写一个文件来验它**：

它是**静态**尺子 —— 扫的是别人的源码文本。它的输出是「哪条守卫可疑」，
而「尺子坏了」和「一屋子守卫都健康」在输出上**长得一模一样**（都是"候选 0 处"）。
这正是本仓反复栽过的那个坑（§5.14 判据 1：「尺子自己得先被量过」）。

所以这里真调用它的判定函数，用**合成源码**喂它，四侧都要成立：

| 侧 | 造什么 | 期望 |
|----|--------|------|
| 敏感性 | 没剥注释 + token 在**目标文件**注释里 | 必报 |
| 特异性 | 剥了注释 + token 别处没有 | 不报 |
| 非空性 | 解析到的断言数 > 0 | 成立 |
| 目标正确 | token 只在**测试文件自己**注释里 | 不报 |

第四侧是核心 —— 它是本尺子**唯一一次量错对象**的记录
（初版拿测试文件自己的注释当目标文件注释，11 处候选里 8 处是误报）。

另加两条**静态契约**：
  · `MIN_ASSERTIONS` 与 `MIN_CHECKS` 是**两个不同的下限**，不得混用；
  · 尺子的判定条数（`record()` 调用次数）必须 == `MIN_CHECKS`（下限先量后设）。
"""

import ast
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from check_static_guard_teeth import (  # noqa: E402
    MIN_ASSERTIONS,
    MIN_CHECKS,
    SELF_CHECK_SAMPLE,
    SELF_CHECK_TARGET,
    _comment_blob,
    _read_targets,
    _string_in_assertions,
    scan_assertion,
    self_check,
)


def _fns(source: str):
    tree = ast.parse(source)
    return [n for n in ast.walk(tree)
            if isinstance(n, ast.FunctionDef) and n.name.startswith("test")]


def _found(source: str, resolver):
    out = {}
    for f in _fns(source):
        for kind, lit, line, name in scan_assertion(f, source, resolver):
            out.setdefault(f.name, []).append(kind)
    return out


def _target_resolver(_key):
    """合成目标文件：`dirtyTokenHERE` 在注释里，别的不在。"""
    return _comment_blob(SELF_CHECK_TARGET)


# --------------------------------------------------------------------------
# 四侧
# --------------------------------------------------------------------------


class TestTheRulerHasTeeth:
    def test_sensitivity_unstripped_token_in_target_comment_is_reported(self):
        found = _found(SELF_CHECK_SAMPLE, _target_resolver)
        assert "test_no_strip" in found, (
            "敏感性失效：没剥注释、且 token 在目标注释里 —— 这条必须被报出来"
        )

    def test_sensitivity_holds_for_the_second_writing(self):
        found = _found(SELF_CHECK_SAMPLE, _target_resolver)
        assert "test_always_true" in found, (
            "敏感性失效：同一种毛病的另一种写法也必须被报出来"
        )

    def test_specificity_stripped_assertion_is_not_reported(self):
        found = _found(SELF_CHECK_SAMPLE, _target_resolver)
        assert "test_has_teeth" not in found, (
            "特异性失效：剥了注释的断言被误报 —— 它是有牙的，报它就是制造噪声"
        )

    def test_it_does_not_use_the_test_files_own_comments(self):
        """**核心**：token 只在测试文件自己的注释里 → 不得被报。

        这是本尺子唯一一次量错对象的复现。用一个「拿测试文件自己当目标」的
        坏 resolver 验证：它**会**误报 —— 证明确实有东西可被量错。
        """
        bad = lambda _key: _comment_blob(SELF_CHECK_SAMPLE)  # noqa: E731
        bad_found = _found(SELF_CHECK_SAMPLE, bad)
        assert "test_other_file" in bad_found, (
            "对照组失效：坏 resolver 本该误报，却没报 —— 这条用例证明不了任何事"
        )
        good_found = _found(SELF_CHECK_SAMPLE, _target_resolver)
        assert "test_other_file" not in good_found, (
            "量错对象：token 只在测试文件自己的注释里，却被算成了目标文件的注释"
        )
        # 真源头（第 87 轮）：上面两个 resolver 都是**合成**的，真解析器一次都没走到。
        # 把生产路径的 `_comments_of(_resolve_rel(rel))` 打偏成
        # `_comments_of(_REPO_ROOT/"tests"/rel)` 时，真 resolver 会去读 tests/
        # 下并不存在的目标 —— 必须在这里报红（否则这条用例对那个变异是哑的）。
        import check_static_guard_teeth as m

        saved = list(m.UNREAD_REFS)
        m.UNREAD_REFS.clear()
        try:
            res = m._make_resolver()
            blob = res("index.html")
            assert blob is not None, (
                "真 resolver 读不出 templates/index.html —— 目标被打偏到 tests/ 了"
            )
            assert not m.UNREAD_REFS, (
                f"真 resolver 去读了不存在的目标：{m.UNREAD_REFS}"
            )
        finally:
            m.UNREAD_REFS[:] = saved

    def test_non_emptiness_the_sample_parses(self):
        parsed = sum(len(_string_in_assertions(f)) for f in _fns(SELF_CHECK_SAMPLE))
        assert parsed > 0, "非空性失效：合成样本里一条断言都没解析到"

    def test_self_check_reports_no_problems(self):
        assert self_check() == [], f"尺子自检自带报错：{self_check()}"


# --------------------------------------------------------------------------
# 两个下限不得混用（第 39 轮踩过）
# --------------------------------------------------------------------------


class TestTheTwoFloorsAreNotConfused:
    def test_they_are_different_semantics(self):
        """`MIN_ASSERTIONS` 挡「一个测试文件都没扫到」，`MIN_CHECKS` 挡「清单被删光」。

        第 39 轮第一版把后者当成了前者，于是「量了 3 条、下限 500」直接判没量 ——
        **下限与它要挡的东西不同源。**
        """
        assert MIN_ASSERTIONS > MIN_CHECKS, (
            "两个下限数量级不同：断言数是几百，判定条数是个位数"
        )
        assert MIN_CHECKS >= 1

    def test_the_record_count_matches_the_floor(self):
        """下限**先量后设**：源码里 `record()` 的调用次数必须 == `MIN_CHECKS`。

        少了这条，「这轮多加了一条判定」或「清单被删光」都不会有人发现 ——
        而共享尺子恰恰是靠「低于下限」来判「没量」的。

        **第 47 轮修正**：本测试原先只数 `record(`，但第 47 轮新增的那条用的是
        `check(` —— 而 `check()` = `record()` + 回显，**两者共用同一份记录**
        （见 `_ui_ruler.Ruler` 的注释）。只数一种会把「用 check 写的判定」
        当成不存在，于是下限就比实际少算。所以这里两种都要数。
        """
        src = (ROOT / "scripts" / "check_static_guard_teeth.py").read_text(
            encoding="utf-8"
        )
        tree = ast.parse(src)
        count = 0
        for n in ast.walk(tree):
            if not isinstance(n, ast.Call):
                continue
            f = n.func
            # `record()` 与 `check()` 都会往同一份记录里加一条。
            if isinstance(f, ast.Attribute) and f.attr in ("record", "check"):
                count += 1
        assert count == MIN_CHECKS, (
            f"源码里有 {count} 次 record()/check()，而 MIN_CHECKS={MIN_CHECKS} —— "
            "下限与实际判定条数不一致，先量后设"
        )


# --------------------------------------------------------------------------
# 剥注释必须只剥注释
# --------------------------------------------------------------------------


class TestTheCommentBlobIsOnlyComments:
    def test_string_literals_are_not_treated_as_comments(self):
        """**不能把字符串字面量算进注释块** —— 否则每条断言命中自己，特异性当场失效。

        第 39 轮实测：`assert "overflowY" in src` 里的 `"overflowY"` 本身就是
        字符串常量，若把它算进「注释」，那「这个 token 出现在注释里」**恒真**。
        """
        src = 'x = "aTokenInAString"\n# aTokenInAComment\n'
        blob = _comment_blob(src)
        assert "aTokenInAComment" in blob
        assert "aTokenInAString" not in blob, (
            "字符串字面量被当成了注释 —— 特异性会当场失效"
        )

    def test_it_finds_hash_slash_and_block_comments(self):
        blob = _comment_blob("a = 1  # hashTok\n// slashTok\n/* blockTok */\n")
        for tok in ("hashTok", "slashTok", "blockTok"):
            assert tok in blob, f"漏了 {tok} 这种注释形态"


# --------------------------------------------------------------------------
# 目标文件反推：推不出来就不判
# --------------------------------------------------------------------------


class TestReadTargetResolution:
    def test_it_reads_a_literal_path(self):
        src = 'def test_x():\n    s = Path("templates/index.html").read_text()\n'
        f = _fns(src)[0]
        assert "index.html" in _read_targets(f)

    def test_it_reads_a_named_constant(self):
        src = "def test_x():\n    s = CONFIG_YAML.read_text()\n"
        f = _fns(src)[0]
        assert "CONFIG_YAML" in _read_targets(f)

    def test_unknown_target_is_not_judged(self):
        """推不出目标时**一个都不报** —— 宁可漏，不可误报（误报比漏报危险）。"""
        src = (
            "def test_x():\n"
            "    s = _mystery_helper()\n"
            '    assert "dirtyTokenHERE" in s\n'
        )
        f = _fns(src)[0]
        assert _read_targets(f) == {}, "不该反推出目标"
        assert scan_assertion(f, src, _target_resolver) == [], (
            "推不出目标却还是报了 —— 这就是制造噪声的那种误报"
        )

    def test_parsed_data_is_not_judged(self):
        """`yaml.safe_load` 之后注释已经不存在了，不能拿原文注释去判。

        第 39 轮实测：`assert "database" in yaml.safe_load(config.yaml)` 被误报，
        而 `database` 在 config.yaml 里是个**真键**。
        """
        src = (
            "def test_x():\n"
            "    data = yaml.safe_load(CONFIG_YAML.read_text())\n"
            '    assert "database" in data\n'
        )
        f = _fns(src)[0]
        # 第 87 轮：目标注释里**放上** `database`（config.yaml 里它是个真键）。
        # 这样「解析调用早退」一旦被拆掉（`if _call_names(fn) & _PARSING_CALLS:`
        # → `if False:`），就会拿注释去判这个真键，用例才有牙。原先用
        # `_target_resolver`（注释里**没有** `database`）时，那条早退即使被拆掉
        # 也报不出来 —— 对那个变异是哑的。
        with_database = lambda _key: _comment_blob("# database 是真键\n")  # noqa: E731
        assert scan_assertion(f, src, with_database) == [], (
            "解析过的数据没有注释可言，判它就是误报"
        )


# --------------------------------------------------------------------------
# 短 token 与 NotIn 的两条过滤
# --------------------------------------------------------------------------


class TestTheFiltersAreReal:
    @pytest.mark.parametrize("lit", ["id", "||", "px"])
    def test_short_literals_are_skipped(self, lit):
        src = f'def test_x():\n    s = Path("a.html").read_text()\n    assert "{lit}" in s\n'
        f = _fns(src)[0]
        assert scan_assertion(f, src, _target_resolver) == []

    def test_not_in_is_skipped(self):
        src = (
            "def test_x():\n"
            '    s = Path("a.html").read_text()\n'
            '    assert "dirtyTokenHERE" not in s\n'
        )
        f = _fns(src)[0]
        assert scan_assertion(f, src, _target_resolver) == [], (
            "「不许出现」类断言：token 只在注释里本来就该通过，不是问题"
        )


# --------------------------------------------------------------------------
# 恒真指纹：真去扫本仓的两个测试文件，断言数必须够多
# --------------------------------------------------------------------------


class TestTheFilterCatchesRealGuards:
    def test_a_known_toothless_shape_is_caught(self):
        """造一个与「真实历史缺陷」同形的样本，必须被报出来。

        第 39 轮的真实缺陷长这样（README 守卫）：断言读的是含注释的原文，
        而 token 只在注释里。这条用例保证那种形状**永远**会被尺子抓到。
        """
        src = (
            "def test_readme_says_where_config_is():\n"
            '    text = Path("README.md").read_text(encoding="utf-8")\n'
            '    assert "config.yaml" in text\n'
        )
        f = _fns(src)[0]
        resolver = lambda key: _comment_blob("# config.yaml 是配置\n")  # noqa: E731
        hits = scan_assertion(f, src, resolver)
        assert hits, "历史缺陷同形的样本却没被报出来 —— 尺子瞎了"
        assert hits[0][1] == "config.yaml"


# --------------------------------------------------------------------------
# 第 47 轮：目标文件**读不出来**时，不许与「那里确实没有」同形
# --------------------------------------------------------------------------

class TestReadingTheTargetFailureIsRecorded:
    """第 47 轮的核心。

    取证：`resolver()` 读不到目标时返回 `None` → `scan_assertion()` 里
    「blob 为空 ⇒ 一个都不报」的保护性早退生效 → 输出「候选 0 处」。
    而「候选 0 处」正是**健康**时的输出。**两者同形。**

    决定性实验（写在这条注释里，供复核）：拿 `config.yaml` 注释里真实存在的
    `LoggerFactory` 造一条没牙断言 —— 真 resolver 报 **1 处**；
    把目标读不出来后报 **0 处**，且报告仍是「候选 0 处（必须为 0）」`rc=0`。
    """

    def test_reading_the_target_failure_is_recorded(self):
        """读不出来的目标必须被记进 `UNREAD_REFS`（而不是静默变 None）。"""
        import check_static_guard_teeth as m

        saved = list(m.UNREAD_REFS)
        m.UNREAD_REFS.clear()
        try:
            res = m._make_resolver()
            got = res("no_such_target_zzz.html")
            assert got is None, "读不出来就该给 None（保持原契约）"
            assert m.UNREAD_REFS, (
                "目标读不出来却没被记进 UNREAD_REFS —— "
                "「读不出来」会静默退化成「本来就没有」"
            )
            assert "no_such_target_zzz.html" in m.UNREAD_REFS[0][0]
        finally:
            m.UNREAD_REFS[:] = saved

    def test_the_new_record_actually_judges(self):
        """光收集不行，必须有一条**会判负**的断言（收集≠判）。"""
        src = (ROOT / "scripts" / "check_static_guard_teeth.py").read_text(
            encoding="utf-8"
        )
        assert "读不出来的目标文件数（必须为 0）" in src
        assert "ruler.check(not UNREAD_REFS," in src

    def test_unread_is_not_the_same_as_absent(self):
        """两种情况的**输出形状**必须不同。

        这是本轮的判据本身：造一个「目标读不出来」的调用，
        `UNREAD_REFS` 非空 ⇒ `record` 会判负。
        """
        import check_static_guard_teeth as m

        saved = list(m.UNREAD_REFS)
        m.UNREAD_REFS.clear()
        try:
            res = m._make_resolver()
            res("no_such_target_zzz.html")          # 读不出来
            bad_unread = bool(m.UNREAD_REFS)

            m.UNREAD_REFS.clear()
            # 真实存在、但里面**没有**那个 token —— 这是合法的「确实没有」
            res2 = m._make_resolver()
            res2("README.md")
            bad_absent = bool(m.UNREAD_REFS)

            assert bad_unread is True
            assert bad_absent is False, "读得出来的目标不该被记进 UNREAD_REFS"
        finally:
            m.UNREAD_REFS[:] = saved


class TestTemplatesRelativePathsResolve:
    """第 47 轮顺带抓出的**我自己**的 bug。

    第一版 `resolver()` 的 `.html` 分支拿到的是 `_read_targets()` 给的**文件名**
    （`index.html`），于是拼成 `D:/Agentflow/index.html` —— **目录丢了**。
    实测产生 2 处 `FileNotFoundError`，而它们真实位于 `templates/` 下。
    """

    def test_templates_relative_paths_resolve(self):
        """带目录的相对路径必须能解析到真文件。"""
        import check_static_guard_teeth as m

        # `_resolve_rel` 是 `_make_resolver` 的内层函数；用真 resolver 间接验。
        saved = list(m.UNREAD_REFS)
        m.UNREAD_REFS.clear()
        try:
            res = m._make_resolver()
            # 两个真实存在的模板：都必须读得出来（不记 UNREAD_REFS）
            for name in ("index.html", "runtime.html"):
                blob = res(name)
                assert blob is not None, f"{name} 读不出来 —— 路径解析又丢了目录"
                assert isinstance(blob, str)
            assert not m.UNREAD_REFS, (
                f"真实存在的模板被当成读不出来：{m.UNREAD_REFS}"
            )
        finally:
            m.UNREAD_REFS[:] = saved

    def test_the_whole_ruler_is_green_on_the_real_repo(self):
        """真跑一遍：必须是 rc=0（否则是把守卫写成了一直红）。"""
        import subprocess

        p = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "check_static_guard_teeth.py")],
            cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=180,
        )
        assert p.returncode == 0, p.stdout[-2000:] + p.stderr[-1000:]
        assert "读不出来的目标文件数（必须为 0）  — 0 个" in p.stdout


class TestTheSelfCheckCoversTheUnreadCase:
    def test_the_self_check_covers_the_unread_case(self):
        """自检必须覆盖「读不出来要留痕」这一侧（第五侧）。"""
        src = (ROOT / "scripts" / "check_static_guard_teeth.py").read_text(
            encoding="utf-8"
        )
        assert "第⑤侧失效" in src
        assert "UNREAD_REFS" in src

    def test_the_self_check_still_passes(self):
        """五侧齐全时自检必须通过。"""
        assert self_check() == []

    def test_the_self_check_has_teeth(self):
        """把「读不出来留痕」这一侧拆掉，自检必须报失败。

        少了这条，「自检恒返回通过」的变异对它是**哑的**。
        """
        import check_static_guard_teeth as m

        saved_fn = m._make_resolver

        def broken_resolver():
            def r(key):
                return None          # 既不读、也不记
            return r

        m._make_resolver = broken_resolver
        try:
            problems = m.self_check()
            assert problems, "自检的第五侧没牙：读不出来不留痕，它却说通过"
        finally:
            m._make_resolver = saved_fn
