"""`check_guard_targets_exist.py` 这把尺子自己有牙吗？（第 44 轮）

**为什么必须专门写一个文件来验它**：

它扫的是「别的测试去读文件时，那个文件到底在不在」。它的输出是
「读的目标不存在 N 处」，而 **N=0 既可能是「全都没问题」，也可能是
「解析器瞎了、一处也没解析到」**——这两者在本仓历史上反复同形
（§5.14 判据 1）。所以这里真调用它的判定函数，用**合成源码**喂它，四侧都要成立：

| 侧 | 造什么 | 期望 |
|----|--------|------|
| 敏感性 | 读一个**不存在**的文件（`ROOT / "app" / "ghost.py"`） | 必报 |
| 特异性 | 读一个**真实存在**的文件 | 不报 |
| 非空性 | 真仓库里解析到的读取目标数 ≥ 下限 | 成立 |
| 目标正确 | 相对字符串 `Path("app/rag/indexing.py")` 锚到**仓库根**而非 cwd | 不报 |

另加三条**静态契约**：
  · `min_checks`（`record()` 次数）必须 == 实际 record 调用数；
  · 解析率下限存在，且当解析器被弄瞎时会报警（决定性实验的静态版）；
  · 该尺子已接进 `verify_ui_all.sh`，且消费端只判 `rc == 0`。
"""

import ast
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from check_guard_targets_exist import (  # noqa: E402
    MAX_UNRESOLVED,
    MIN_FILES,
    MIN_READS,
    MIN_READS_MIN_CHECKS,
    MIN_RESOLVE_RATE,
    ROOT as RULER_ROOT,
    _scan_sample,
    _eval_path_expr,
    self_check,
)
import check_guard_targets_exist as GTE  # noqa: E402


# --------------------------------------------------------------------------
# 四侧：真调用判定函数，喂合成源码
# --------------------------------------------------------------------------


class TestTheRulerProvesItself:
    def test_sensitivity_a_ghost_target_is_reported(self):
        """敏感性：读一个不存在的文件必须被报出来。"""
        src = (
            "def test_reads_a_ghost():\n"
            "    ROOT = Path(__file__).parent.parent\n"
            '    src = (ROOT / "app" / "this_file_does_not_exist_zzz.py").read_text()\n'
            '    assert "x" in src\n'
        )
        missing, _unres, _res, _temp = _scan_sample(src, ROOT)
        assert missing, "读一个不存在的文件没被报出来 —— 尺子瞎了"
        assert "this_file_does_not_exist_zzz" in missing[0]
        # 真源头（第 87 轮）：`_scan_sample` 只是 collect() 的**影子** —— 判据必须
        # 长在**生产路径** collect() 上。把 collect 里的存在性判据改成 `if False`
        # 时，只测影子的用例对那个变异是哑的。
        import tempfile
        import shutil

        tmp = Path(tempfile.mkdtemp())
        try:
            (tmp / "test_ghost.py").write_text(
                "from pathlib import Path\n"
                "ROOT = Path(__file__).parent.parent\n"
                "def test_x():\n"
                '    src = (ROOT / "app" / "this_file_does_not_exist_zzz.py").read_text()\n'
                '    assert "x" in src\n',
                encoding="utf-8",
            )
            _f, _fn, _t, _r, missing2, _u, _temp = GTE.collect(tmp)
            assert missing2, "生产路径 collect() 对幽灵目标一声不吭 —— 判据没有牙"
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_specificity_a_real_target_is_not_reported(self):
        """特异性：真实存在的文件不许被误报。"""
        src = (
            "def test_reads_a_real_file():\n"
            "    ROOT = Path(__file__).parent.parent\n"
            '    src = (ROOT / "templates" / "index.html").read_text()\n'
            '    assert "x" in src\n'
        )
        missing, _unres, resolvable, _temp = _scan_sample(src, ROOT)
        assert not missing, f"真文件被误报为缺失：{missing}"
        assert resolvable == 1, "合成的真文件样本没有解析到，非空性失败"

    def test_non_emptiness_the_real_repo_is_actually_scanned(self):
        """非空性：真仓库里必须真扫到读操作（否则「0 处缺失」不可信）。"""
        files, _funcs, total, resolvable, _missing, _unres, _temp = GTE.collect(GTE.TESTS)
        assert total >= MIN_READS or resolvable >= MIN_READS, (
            f"只扫到 {total} 处读取（其中可解析 {resolvable}）—— "
            "尺子已经量不到东西了，它报的「0 处缺失」不可信"
        )
        assert files >= MIN_FILES, f"只扫到 {files} 个测试文件（下限 {MIN_FILES}）"

    def test_target_correctness_relative_string_anchors_to_repo_root(self):
        """目标正确：`Path("app/rag/indexing.py")` 要锚到**仓库根**，不是 cwd。

        这是第 44 轮最容易错的一侧：相对路径若锚 cwd，`cd app && pytest`
        会在一个**空目录**里找文件 —— 于是同一份测试「单跑红、整套绿」。
        """
        node = ast.parse('Path("app/rag/indexing.py")').body[0].value
        got = _eval_path_expr(node, {})
        assert got is not None, "相对字符串路径没有解析出来"
        assert got.is_absolute(), "解析结果不是绝对路径"
        assert got == RULER_ROOT / "app" / "rag" / "indexing.py", (
            "相对路径没有锚到仓库根 —— 换 cwd 跑就会读错文件"
        )
        assert got.exists(), "锚出来的路径不是真文件"

    def test_module_file_attribute_is_resolved(self):
        """`Path(mod.__file__)` 要能解析（第 236 轮）。

        守卫里很常见的写法是

            from app.api import workflow_api
            src = Path(workflow_api.__file__).read_text(encoding="utf-8")

        它读的确实是仓库里的文件，旧解析器只认 `ROOT / "a" / "b"` 与 `Path(字面量)`，
        于是把它记成「判不了」。两处这样的写法就把上限从 38 顶到 40 ——
        **该跟上的是解析器，不是让写法迁就解析器**。
        """
        sample = (
            "from pathlib import Path\n"
            "def test_reads_module_source():\n"
            "    from app.api import workflow_api\n"
            "    src = Path(workflow_api.__file__).read_text(encoding='utf-8')\n"
            "    assert src\n"
        )
        missing, unresolved, resolvable, _temp = _scan_sample(sample, ROOT)
        assert resolvable == 1, "模块 `__file__` 的写法没被解析出来"
        assert not unresolved, f"仍被记成「判不了」：{unresolved}"
        assert not missing, f"解析到的目标不存在：{missing}"

    def test_a_module_that_does_not_exist_stays_unresolved(self):
        """认不出就照旧报「判不了」—— 不许拿猜测把「判不了」洗成「没问题」。"""
        sample = (
            "from pathlib import Path\n"
            "def test_x():\n"
            "    from app.api import no_such_module_zzz\n"
            "    src = Path(no_such_module_zzz.__file__).read_text()\n"
        )
        missing, unresolved, resolvable, _temp = _scan_sample(sample, ROOT)
        assert unresolved, "不存在的模块居然被解析成了真路径"
        assert not resolvable and not missing


# --------------------------------------------------------------------------
# 第 45 轮：「判不了」要报出来（不是不判）
# --------------------------------------------------------------------------


class TestUnresolvableTargetsAreReportedNotIgnored:
    """「判不了」与「没问题」在肉眼上完全同形 —— 唯一的区别是有没有人报它。

    第 44 轮它们被静默跳过了（`if target is None: continue`），
    于是解析器退化时，输出仍是「缺失 0 处」—— 与「全都没问题」一模一样。
    第 45 轮把它们**收进 unresolved 并列出**，还加了「不许涨」的上限。
    """

    def test_collect_reports_unresolvable_targets(self):
        files, _funcs, _total, _res, _missing, unresolved, _temp = GTE.collect(GTE.TESTS)
        assert unresolved, (
            "26 处判不出来的目标居然一个都没报 —— 它们被静默跳过了，"
            "「判不了」又变成了「没问题」"
        )

    def test_unresolved_is_bounded(self):
        """实测值必须 <= 上限；上限存在且是实测回填的。"""
        _f, _fn, _t, _r, _m, unresolved, _temp = GTE.collect(GTE.TESTS)
        assert len(unresolved) <= MAX_UNRESOLVED, (
            f"判不了的处数 {len(unresolved)} 涨过了上限 {MAX_UNRESOLVED}"
        )
        assert MAX_UNRESOLVED > 0, "上限为 0 会逼人为凑数字改测试，而不是改尺子"

    def test_a_regression_in_the_parser_is_caught(self, monkeypatch):
        """决定性实验的静态版：把类属性解析关掉（回到第 44 轮），自检必须报警。"""
        # 真源头（第 87 轮）：下面那句 monkeypatch 把整段函数替换掉了，于是
        # `_class_attr_paths` **内部**的退化（把 `inner = _module_path_constants(...)`
        # 写成 `inner = {}`）对这个用例是哑的 —— 先直接验一次**真解析器**。
        sample = (
            "ROOT = Path(__file__).parent.parent\n"
            "class T:\n"
            '    SRC = ROOT / "scripts" / "verify_db_sources.py"\n'
            "    def test_x(self):\n"
            '        s = self.SRC.read_text()\n'
        )
        _missing, _unres, resolvable, _temp = _scan_sample(sample, ROOT)
        assert resolvable == 1, (
            "真解析器没能解析 `self.SRC` —— `inner = {}` 那类回归又回来了"
        )
        monkeypatch.setattr(GTE, "_class_attr_paths", lambda *a, **k: {})
        problems = self_check()
        assert any("判不了" in p for p in problems), (
            "解析器退化了，但自检没有因为「判不了变多」报警 —— "
            "退化会被当成「没问题」"
        )

    def test_a_blind_parser_is_still_caught(self, monkeypatch):
        """解析器完全瞎掉时，解析率下限兜住。"""
        monkeypatch.setattr(GTE, "_resolve_raw_string_path", lambda s: None)
        problems = self_check()
        assert problems, "解析器瞎了却没报警"


class TestTheRulerResolvesTheNewForms:
    """补齐的解析形态必须真的解析出来（否则等于没补）。"""

    def test_the_scripts_sh_glob_is_resolved(self):
        """第 88 轮：`SCRIPTS.glob("*.sh")`（**非 `.py`**）也要解析成真实文件。

        第 88 轮的新守卫 `tests/test_ci_walk_job.py` 正是这么扫 shell 入口的。
        识别若被收窄回「只认 `.py`」，这里会被记成「判不了」、把 29 顶爆 ——
        M542 守的就是这条。
        """
        src = (
            "ROOT = Path(__file__).parent.parent\n"
            'SCRIPTS = ROOT / "scripts"\n'
            "def test_x():\n"
            '    for sh in sorted(SCRIPTS.glob("*.sh")):\n'
            '        s = sh.read_text(encoding="utf-8")\n'
        )
        missing, unresolved, resolvable, _temp = _scan_sample(src, ROOT)
        assert not unresolved, (
            f'`SCRIPTS.glob("*.sh")` 被记成「判不了」：{unresolved} —— '
            "同一语义（扫自家 scripts/ 目录）不该因扩展名不同就判不了"
        )
        assert resolvable == 1, '`SCRIPTS.glob("*.sh")` 没解析出来'
        assert not missing, "scripts/*.sh 一个都不存在？不可能"

    def test_self_class_attribute_is_resolved(self):
        """`self.SRC`（类体里的 `SRC = ROOT / "scripts" / "x.py"`）要能解析。"""
        src = (
            "ROOT = Path(__file__).parent.parent\n"
            "class T:\n"
            '    SRC = ROOT / "scripts" / "verify_db_sources.py"\n'
            "    def test_x(self):\n"
            '        s = self.SRC.read_text()\n'
        )
        missing, unresolved, resolvable, _temp = _scan_sample(src, ROOT)
        assert resolvable == 1, "`self.SRC` 没被解析出来"
        assert not unresolved, "`self.SRC` 被判成「判不了」"
        assert not missing, "`self.SRC` 指向的真文件被误报为缺失"

    def test_a_loop_over_a_script_list_is_resolved(self):
        """`for p in _verify_scripts(): p.read_text()` 要能解析成 scripts/*.py。"""
        src = (
            "def _verify_scripts():\n"
            "    return []\n"
            "def test_x():\n"
            "    for p in _verify_scripts():\n"
            "        s = p.read_text()\n"
        )
        missing, unresolved, resolvable, _temp = _scan_sample(src, ROOT)
        assert resolvable == 1, "`for p in _verify_scripts()` 没被解析出来"
        assert not unresolved, "循环变量被判成「判不了」"
        assert not missing, "scripts/*.py 一个都不存在？不可能"

    def test_the_app_rglob_sweep_is_resolved(self):
        """第 114 轮：`(ROOT / "app").rglob("*.py")`（扫全部生产源码）也要解析出来。

        `tests/test_dispatch_parity.py` 就这么扫「声明面删了、链路里还留着引用」。
        识别若还锁死在 `scripts/`，它会被记成「判不了」、把上限从 36 顶到 38 ——
        M660 守的就是这条（同一语义：扫自家某个已知目录）。
        """
        src = (
            "ROOT = Path(__file__).parent.parent\n"
            "def test_x():\n"
            '    for p in (ROOT / "app").rglob("*.py"):\n'
            '        s = p.read_text(encoding="utf-8")\n'
        )
        missing, unresolved, resolvable, _temp = _scan_sample(src, ROOT)
        assert not unresolved, f"`app/` 的递归普查被判成「判不了」：{unresolved}"
        assert resolvable == 1, "`(ROOT / \"app\").rglob(\"*.py\")` 没解析出来"
        assert not missing, "app/**/*.py 一个都不存在？不可能"

    def test_an_unknown_directory_sweep_is_still_unresolvable(self):
        """白名单不许退化成「任意目录都认」——那会把「判不了」变成「查错了地方」。"""
        src = (
            "ROOT = Path(__file__).parent.parent\n"
            "def test_x():\n"
            '    for p in (ROOT / "something_else").rglob("*.py"):\n'
            "        s = p.read_text()\n"
        )
        _missing, unresolved, resolvable, _temp = _scan_sample(src, ROOT)
        assert unresolved, "任意目录都被当成普查目标 → 目标正确性不再成立"
        assert not resolvable, "白名单外的目录被算成「已解析」"

    def test_the_empty_iterable_is_unresolvable_not_clean(self):
        """迭代源解析出来是**空列表**时，要判「判不了」，不是「没问题」。"""
        src = (
            "def test_x():\n"
            "    for p in ():\n"
            "        s = p.read_text()\n"
        )
        _missing, unresolved, resolvable, _temp = _scan_sample(src, ROOT)
        assert not resolvable, "空迭代器不该被算成「已解析」"
        assert unresolved, "空迭代器被静默当成「没问题」—— 正是本族缺陷"


# --------------------------------------------------------------------------
# 第 124 轮：pytest 临时目录桶
# --------------------------------------------------------------------------


class TestTempScopedReads:
    """读 `tmp_path` 下文件的守卫要单列一桶，既不冒充「已解析」也不占「判不了」。

    第 124 轮的 `tests/test_multi_replica_state.py` 大量用 `tmp_path` 造锁文件与
    台账；那些读取目标**永远不在仓库里**，按老判据只能落进「判不了」，上限就被
    这种正当写法顶爆（逼人改测试而不是改尺子）。所以新加一桶 —— 但新桶必须
    只吃临时目录，**不许**把仓库路径也吞成「不表态」。
    """

    def test_a_tmp_path_derived_read_lands_in_the_temp_bucket(self):
        src = (
            "def test_x(tmp_path):\n"
            '    ledger = tmp_path / "ledger.json"\n'
            "    s = ledger.read_text()\n"
        )
        missing, unresolved, resolvable, temp = _scan_sample(src, ROOT)
        assert temp, "`tmp_path` 派生的读取没进临时目录桶"
        assert not unresolved, f"临时目录读取被判成「判不了」：{unresolved}"
        assert not resolvable, "临时目录读取冒充了「已解析」"
        assert not missing, "临时目录里的文件不该被报成缺失"

    def test_an_fstring_tmp_path_read_is_also_recognised(self):
        """`(tmp_path / f"a.{pid}.log")` 连左边都求不出来，必须**先**按名字判定。"""
        src = (
            "def test_x(tmp_path):\n"
            '    p = tmp_path / f"a.{os.getpid()}.log"\n'
            "    q = (tmp_path / 'b.log').read_bytes()\n"
            "    s = p.read_text()\n"
        )
        _missing, unresolved, _resolvable, temp = _scan_sample(src, ROOT)
        assert len(temp) == 2, f"两处临时目录读取应都进桶，实得 {temp}"
        assert not unresolved, f"带 f-string 的临时目录读取漏进「判不了」：{unresolved}"

    def test_the_temp_bucket_never_excuses_a_repo_target(self):
        """特异性：同函数里既有临时读取又有仓库幽灵路径，幽灵必须照报。"""
        src = (
            "ROOT = Path(__file__).parent.parent\n"
            "def test_x(tmp_path):\n"
            '    p = tmp_path / "lock"\n'
            "    a = p.read_text()\n"
            '    b = (ROOT / "app" / "ghost_zzz.py").read_text()\n'
        )
        missing, _unresolved, _resolvable, temp = _scan_sample(src, ROOT)
        assert len(temp) == 1, f"临时目录桶吃多了/少了：{temp}"
        assert missing, "仓库幽灵路径被临时目录桶吞了 —— 尺子当场失明"
        assert "ghost_zzz" in missing[0]

    def test_the_production_path_splits_the_three_buckets(self, tmp_path):
        """`collect()`（生产路径）也要把三桶分干净，影子 `_scan_sample` 不算数。"""
        d = tmp_path
        (d / "test_bucket.py").write_text(
            "def test_a(tmp_path):\n"
            '    p = tmp_path / "x.json"\n'
            "    p.read_text()\n"
            "def test_b():\n"
            "    unknown.thing.read_text()\n",
            encoding="utf-8",
        )
        _f, _fn, reads, resolvable, missing, unresolved, temp = GTE.collect(d)
        assert reads == 2, f"样本应有 2 处读取，实得 {reads}"
        assert len(temp) == 1, f"临时桶应 1 处：{temp}"
        assert len(unresolved) == 1, f"判不了桶应 1 处：{unresolved}"
        assert not missing, f"不该有缺失：{missing}"
        assert resolvable + len(unresolved) + len(temp) == reads, "三桶没分完读取数"

    def test_the_three_buckets_partition_every_read_in_the_real_suite(self):
        """守恒判据的独立侧：真 tests/ 上三桶之和必须等于读取总数。"""
        _f, _fn, reads, resolvable, _missing, unresolved, temp = GTE.collect(GTE.TESTS)
        assert resolvable + len(unresolved) + len(temp) == reads, (
            f"可解析 {resolvable} + 判不了 {len(unresolved)} + 临时 {len(temp)} "
            f"≠ 读取总数 {reads} —— 有读取被重复计数或凭空消失"
        )
        assert temp, "真套件里一处临时目录读取都没认出来 —— 桶是死的"

    def test_the_conservation_judgement_itself_has_teeth(self, monkeypatch):
        """决定性实验：让三桶之和少一处，自检必须报「分桶不守恒」。

        没有这一侧，守恒判据只是一行永远为真的代码 —— 新桶要是开始吞掉本该报
        「判不了」的读取，上面那个 `MAX_UNRESOLVED` 上限就形同虚设。
        """
        # 实测读数（75 文件 / 312 处读取 / 258 可解析 / 33 判不了 / 20 临时）人为差一处：
        # 其余判据都恰好成立，报出来的必须**只有**守恒这一条。
        fake = (75, 300, 312, 258, [], [f"u{i}" for i in range(33)], [f"t{i}" for i in range(20)])
        monkeypatch.setattr(GTE, "collect", lambda *a, **k: fake)
        problems = self_check()
        assert any("分桶不守恒" in p for p in problems), (
            f"人为把分桶之和差出一处，自检却没报守恒：{problems} —— 守恒判据没有牙"
        )


# --------------------------------------------------------------------------
# 自检入口本身
# --------------------------------------------------------------------------


class TestTheSelfCheckEntryPoint:
    def test_the_self_check_passes_on_the_real_repo(self):
        assert self_check() == [], (
            "尺子在真仓库上自检没过 —— 它报的数字全不可采信"
        )

    def test_becoming_blind_is_caught(self, monkeypatch):
        """决定性实验的静态版：把解析器弄瞎，自检必须报警。

        弄瞎后「缺失 0 处」仍可能成立（剩下的能解析的恰好都没问题），
        所以必须靠**解析率下限**抓住 —— 否则「尺子瞎了」与「全都没问题」同形。
        """
        monkeypatch.setattr(GTE, "_resolve_raw_string_path", lambda s: None)
        problems = self_check()
        assert problems, "解析器被弄瞎了，自检却没报警 —— 「尺子瞎了」被当成了「全都没问题」"
        assert any("解析率" in p for p in problems), (
            "弄瞎后**解析率下限**没报警 —— 把 MIN_RESOLVE_RATE 改成 0 时这一侧就"
            "不再有牙（剩下的「判不了」「解析到 N 处」都只是别的兜底），"
            "「尺子瞎了」又会与「全都没问题」同形"
        )

    def test_a_missing_file_is_caught_by_collect(self, monkeypatch):
        """把某个测试文件的真实读取目标改成幽灵路径，collect 必须报出来。"""
        import tempfile
        import shutil

        tmp = Path(tempfile.mkdtemp())
        try:
            (tmp / "test_ghost.py").write_text(
                "from pathlib import Path\n"
                "ROOT = Path(__file__).parent.parent\n"
                "def test_x():\n"
                '    src = (ROOT / "app" / "ghost_zzz.py").read_text()\n'
                '    assert "x" in src\n',
                encoding="utf-8",
            )
            _files, _funcs, _total, _resolvable, missing, _u, _temp = GTE.collect(tmp)
            assert missing, "collect 对幽灵目标一声不吭 —— 这把尺子没有牙"
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


# --------------------------------------------------------------------------
# 静态契约：下限与接线
# --------------------------------------------------------------------------


class TestTheRulerIsWiredIntoSomethingThatJudgesIt:
    def test_the_floor_matches_the_number_of_records(self):
        """`min_checks` 数的是 `record()` 次数，必须与实际条数相等。

        第 44 轮第一版写成 4（实际 3 条），严格档当场判「没量」——
        off-by-one 是这族缺陷的常客，用一条静态断言钉死。
        """
        src = (ROOT / "scripts" / "check_guard_targets_exist.py").read_text(encoding="utf-8")
        n_records = len(re.findall(r"\bruler\.record\(", src))
        assert n_records == MIN_READS_MIN_CHECKS, (
            f"实际 {n_records} 条 record，但 min_checks={MIN_READS_MIN_CHECKS} —— "
            "下限与实测条数不一致（少了会误报「没量」，多了会漏判漂移）"
        )

    def test_there_is_a_resolve_rate_floor(self):
        """必须有一条「解析率下限」——它挡的是「解析器悄悄坏掉」。"""
        assert 0 < MIN_RESOLVE_RATE <= 100, "解析率下限不在合理区间"
        src = (ROOT / "scripts" / "check_guard_targets_exist.py").read_text(encoding="utf-8")
        assert "MIN_RESOLVE_RATE" in src and "rate" in src, "没有把解析率纳入判定"

    def test_the_horizontal_runner_calls_it_and_judges_the_exit_code(self):
        src = (ROOT / "scripts" / "verify_ui_all.sh").read_text(encoding="utf-8")
        assert "check_guard_targets_exist.py" in src, (
            "横向验收没有调用这把尺子"
        )
        assert re.search(r'\[ "\$GTE_RC" -ne 0 \]', src), (
            "横向验收没有把 guard_targets_exist 的退出码判成「只有 0 才合格」"
        )
        assert not re.search(r'\[ "\$GTE_RC" -le 1 \]', src), (
            "横向验收用 `-le 1` 判它的退出码 —— 会放过真失败 1"
        )

    def test_the_runner_judges_the_missing_count_separately(self):
        """缺失数要**单独**判一次，不能只靠退出码。"""
        src = (ROOT / "scripts" / "verify_ui_all.sh").read_text(encoding="utf-8")
        assert "读的目标不存在" in src, (
            "横向验收没有单独钉「读的目标不存在 N 处」——退出码 1 可能是别的失败"
        )
