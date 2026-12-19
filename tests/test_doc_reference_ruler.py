"""第 115 轮守卫：**文档里写的文件路径与行号，必须真的存在**（门 C 第 20 把尺子的判据本身）。

第 115 轮把 W5–W21 那批死码删完之后做文档走查，用一次性脚本机械核了一遍，
**一次量出 56 处失效引用**。前 19 把尺子一把都抓不到它：文档不参与导入图（C 尺子看不见）、
不发请求（A 尺子看不见）、没有枚举分支（B 尺子看不见）、也不是界面（门 D 看不见）。
但它照样害人 —— `docs/学习指南.md` 是给新人的，他会照着那个路径去找代码，
找不到，再照着文档描述的（已删除的）行为去改系统。

其中还有一处是**文档自己编出来的文件名**：`app/api/workflow_versions_api.py` 从来没存在过。

本文件钉两件事：

==========  ==============================================================
R1          这把尺子确实接进了门 C（`final_sweep.HORIZONTAL`），不是写完放着好看
R2          **自检有牙**：注入一条假路径必须报错；带删除说明的必须放过；
            行号越界必须报；判不了必须报（「判不了」是第三种状态，不许混进通过）
R3          三类「看起来像文件」的东西**不许**被当成文件引用（方法调用 / 通配写法 / `x.py.mako`），
            以及 basename 索引**不许**吃进本地依赖目录（撞名的第三方文件会把「项目里没有」洗白）
R4          **现场读数为零**：活文档里 0 条失配、0 处越界行号、0 处判不了
R5          登记表（`UNRESOLVED`）为空 —— 本类的「暂不修」必须是显式登记过的
R6          **目录引用也判存在**（第 115 轮盲区：删完整包后架构文档的模块表还挂着它），
            但「运行时按需 mkdir 的目录」按代码事实放行，且这张表本身要能被证伪
R7          **无后缀引用也判存在**（第 135 轮 W53）：包目录 / 模块 / 模块限定名 /
            文档简写 `docs/README` / 中文全角括号截断，各自该报的报、该放的放
R8          **豁免窗口不许传染**（第 135 轮 W53）：表格行只认本行，正文只认紧邻一行；
            运行时按需创建的**文件**放行同样要指出代码事实
==========  ==============================================================
"""

import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from scripts import check_doc_file_references as RULER  # noqa: E402

ROOT = Path(__file__).parent.parent


def _fixture_root(tmp_path: Path) -> Path:
    """造一棵**最小可判**的合成仓库：两个真文件 + 两个真目录。"""
    (tmp_path / "app" / "core").mkdir(parents=True)
    (tmp_path / "app" / "api").mkdir(parents=True)
    (tmp_path / "app" / "core" / "config.py").write_text("a\nb\nc\n", encoding="utf-8")
    (tmp_path / "app" / "main.py").write_text("a\nb\nc\n", encoding="utf-8")
    (tmp_path / "templates").mkdir()
    (tmp_path / "templates" / "index.html").write_text("h\n", encoding="utf-8")
    return tmp_path


def _write_doc(root: Path, body: str) -> Path:
    p = root / "probe.md"
    p.write_text(body + "\n", encoding="utf-8")
    return p


def _tracked_in_repo(rel_dir: str) -> bool:
    """这个目录下的东西**进没进 git 索引**（= 新克隆里它在不在）。"""
    proc = subprocess.run(
        ["git", "ls-files", "--", f"{rel_dir}/"],
        cwd=str(ROOT), capture_output=True, text=True,
    )
    assert proc.returncode == 0, (
        f"判不了「{rel_dir} 是否入库」，git ls-files 退出 {proc.returncode}：{proc.stderr.strip()}"
    )
    return bool(proc.stdout.strip())


class TestTheRulerIsRegistered:
    """R1：尺子得真的被跑。"""

    def test_the_ruler_is_in_the_horizontal_list(self):
        from scripts import final_sweep as FS

        names = [n for n, _ in FS.HORIZONTAL]
        assert "check_doc_file_references.py" in names, (
            "文档引用尺子没进 `final_sweep.HORIZONTAL` —— 本地收尾（门 C）不会跑它"
        )

    def test_the_ruler_is_exempted_from_browser_acceptance(self):
        """它不进 `verify_ui_all.sh`，所以**必须**在静态豁免表里有理由。

        豁免表里的每一条都要写清「谁跑它」，否则豁免就成了「没人跑」的遮羞布
        （`check_ruler_registry.py` 判据 4 也会抓腐烂的豁免）。
        """
        from scripts import check_ruler_registry as REG

        reason = REG.STATIC_ONLY.get("check_doc_file_references.py")
        assert reason, "既没进浏览器验收、又没登记豁免理由 —— 这把尺子等于没人跑"
        assert "门 C" in reason, f"豁免理由必须指出真正的 runner，现为：{reason}"


class TestSelfCheckHasTeeth:
    """R2：判据自己必须能被证伪。"""

    def test_the_shipped_self_check_passes(self):
        assert RULER.self_check() == [], f"尺子自检失败：{RULER.self_check()}"

    def test_a_reference_to_a_missing_file_is_caught(self, tmp_path):
        root = _fixture_root(tmp_path)
        doc = _write_doc(root, "改 `app/never/created.py` 里的第 3 行。")
        got = RULER.scan([doc], root)
        assert any("app/never/created.py" in m for m in got["missing"]), (
            "指向不存在文件的引用没被抓出来 —— 这条判据是空的"
        )

    def test_a_deletion_note_exempts_the_reference(self, tmp_path):
        """「第 115 轮删掉了 `app/x.py`」这类**必要的事后说明**不许判失败。

        否则文档只会把路径改写成模糊说法（「那个旧模块」），判据换来的是更差的文档。
        """
        root = _fixture_root(tmp_path)
        doc = _write_doc(root, "`app/gone/old.py`\n> 第 115 轮删掉了它。")
        got = RULER.scan([doc], root)
        assert got["missing"] == []

    def test_inline_strikethrough_exempts_it_too(self, tmp_path):
        root = _fixture_root(tmp_path)
        doc = _write_doc(root, "旧实现 ~~`app/gone/old.py`~~ 已随死码删除。")
        assert RULER.scan([doc], root)["missing"] == []

    def test_a_missing_directory_is_caught(self, tmp_path):
        """第 115 轮盲区：删完整包之后，架构文档的模块表还挂着 `app/ai_models/`。

        只判文件的版本对此**一条也报不出来**（目录没有后缀，被 `_looks_like_a_file` 放掉），
        全靠人工走查发现 —— 所以目录存在性必须是机械判据。
        """
        root = _fixture_root(tmp_path)
        doc = _write_doc(root, "| `app/gone/dir/` | 三个模块 |")
        got = RULER.scan([doc], root)
        assert any("app/gone/dir" in m for m in got["missing"]), (
            f"指向不存在目录的引用没被抓出来：{got}"
        )

    def test_an_existing_directory_passes_and_is_counted(self, tmp_path):
        root = _fixture_root(tmp_path)
        doc = _write_doc(root, "约定见 `app/api/` 与 `templates/`。")
        got = RULER.scan([doc], root)
        assert got["missing"] == [] and got["refs"] == 2, f"在用目录被误判：{got}"

    def test_a_deletion_note_exempts_a_missing_directory(self, tmp_path):
        root = _fixture_root(tmp_path)
        doc = _write_doc(root, "`app/gone/dir/`\n> 第 115 轮整包删除。")
        assert RULER.scan([doc], root)["missing"] == []

    def test_a_runtime_created_directory_is_allowed(self, tmp_path):
        """`data/checkpoints/` 由 `FileCheckpointStore.__init__` 按需 mkdir —— 文档写它是对的。

        这条放行只在**代码里真有 mkdir** 时成立，由
        `test_every_runtime_dir_allowance_is_backed_by_code` 逐条核。
        """
        root = _fixture_root(tmp_path)
        doc = _write_doc(root, "检查点落 `data/checkpoints/`。")
        assert RULER.scan([doc], root)["missing"] == []

    def test_the_exemption_window_cannot_be_abuse_wide(self, tmp_path):
        """**反向**：窗口外的「删」不许把失配吞掉。

        没有这条，豁免窗口就会随着每次误报被越拉越大，最后整条判据名存实亡。
        """
        root = _fixture_root(tmp_path)
        doc = _write_doc(root, "`app/gone/a.py`\n\n\n\n\n删掉了一些东西\n")
        got = RULER.scan([doc], root)
        assert any("app/gone/a.py" in m for m in got["missing"]), "豁免窗口失控（隔了 5 行还在豁免）"

    def test_an_out_of_range_line_number_is_caught(self, tmp_path):
        root = _fixture_root(tmp_path)
        doc = _write_doc(root, "入口在 `app/main.py:999999`。")
        got = RULER.scan([doc], root)
        assert len(got["bad_lines"]) == 1, f"越界行号没抓住：{got}"

    def test_a_reversed_line_range_is_caught(self, tmp_path):
        root = _fixture_root(tmp_path)
        doc = _write_doc(root, "见 `app/main.py:5-2`。")
        assert len(RULER.scan([doc], root)["bad_lines"]) == 1

    def test_an_in_range_line_number_passes(self, tmp_path):
        root = _fixture_root(tmp_path)
        doc = _write_doc(root, "见 `app/core/config.py:2-3`。")
        got = RULER.scan([doc], root)
        assert got["bad_lines"] == [] and got["missing"] == []


class TestNonFilesAreNotCountedAsReferences:
    """R3：三类「看起来像文件」的写法**不许**进判据。

    每一条都对应第 115 轮现场真误报过的一类。误报成山的尺子会被当噪音关掉，
    比没有尺子更糟 —— 所以这三条不是宽容，是判据的可信度。
    """

    def test_method_call_is_not_a_file(self, tmp_path):
        root = _fixture_root(tmp_path)
        doc = _write_doc(root, '断言 `resp.json()["code"] == 1001`')
        assert RULER.scan([doc], root)["missing"] == []

    def test_glob_pattern_is_not_a_file(self, tmp_path):
        root = _fixture_root(tmp_path)
        doc = _write_doc(root, "接口测试写作 `test_*_api.py` 与 `*_api.py`。")
        assert RULER.scan([doc], root)["missing"] == []

    def test_dotfile_suffix_is_not_a_file(self, tmp_path):
        """`script.py.mako` 不许被切成 `script.py`（它不存在，模板文件才存在）。"""
        root = _fixture_root(tmp_path)
        (root / "script.py.mako").write_text("x\n", encoding="utf-8")
        doc = _write_doc(root, "模板是 `script.py.mako`。")
        assert RULER.scan([doc], root)["missing"] == []

    def test_bare_filename_resolves_against_the_repo(self, tmp_path):
        """文档常只写 `main.py` 这种**省略目录的简写** —— 按文件名能找到就不算失配。"""
        root = _fixture_root(tmp_path)
        doc = _write_doc(root, "`main.py` 是入口，`index.html` 是前端。")
        assert RULER.scan([doc], root)["missing"] == []

    def test_the_local_dependency_tree_is_never_indexed(self, tmp_path):
        """`.pylibs` 那种**第三方包的树**不许进 basename 索引。

        索引按文件名兜底，是为了认得 `main.py` 这类简写；但它兜底的对象必须只有
        本项目。否则文档写一个项目里并不存在的名字，恰好在 vendored 包里撞名，
        尺子就会把「项目里没有」判成「文件存在」—— 那是把尺子指反。
        """
        root = _fixture_root(tmp_path)
        vendored = root / RULER.PYLIBS.name / "site-packages"
        vendored.mkdir(parents=True)
        (vendored / "ghost_helper.py").write_text("x\n", encoding="utf-8")
        doc = _write_doc(root, "`ghost_helper.py` 里有个工具函数。")
        assert any("ghost_helper.py" in m for m in RULER.scan([doc], root)["missing"]), (
            "依赖目录被索引了：项目里没有的文件名被第三方包洗白"
        )


class TestTheLiveReadingIsClean:
    """R4：本仓**当前态文档**必须一条失配都没有（私有文档缺失的环境里显式跳过，不算通过）。"""

    docs = None

    @pytest.fixture(autouse=True)
    def _load(self):
        if not (ROOT / "docs").is_dir():
            pytest.skip("docs/ 是 gitignore 的私有材料，本环境没有 —— 这条判不了（不是通过）")
        self.docs = RULER._iter_doc_files()

    def test_the_scan_really_read_something(self):
        result = RULER.scan(self.docs)
        assert len(self.docs) >= RULER.MIN_DOC_FILES, (
            f"只扫到 {len(self.docs)} 份文档，低于登记下限 {RULER.MIN_DOC_FILES} —— 扫描范围塌了"
        )
        assert result["refs"] >= RULER.MIN_REFS, (
            f"只解析出 {result['refs']} 条引用，低于下限 {RULER.MIN_REFS} —— 判据可能整体失效"
        )

    def test_no_document_points_at_a_file_that_does_not_exist(self):
        result = RULER.scan(self.docs)
        assert result["missing"] == [], "文档指向不存在的文件：" + "；".join(result["missing"][:12])

    def test_no_line_reference_is_out_of_range(self):
        result = RULER.scan(self.docs)
        assert result["bad_lines"] == [], "行号越界：" + "；".join(result["bad_lines"][:12])

    def test_nothing_is_left_unjudgeable(self):
        result = RULER.scan(self.docs)
        assert result["unclear"] == [], "判不了的引用：" + "；".join(result["unclear"][:12])

    def test_the_rot_registry_is_empty(self):
        """登记表为空 = 这一类**没有**「知道但不修」的条目。要加必须写清轮次与理由。"""
        assert RULER.UNRESOLVED == {}, f"暂不修的条目必须逐条写理由，现为：{RULER.UNRESOLVED}"

    def test_every_runtime_dir_allowance_is_backed_by_code(self):
        """`RUNTIME_CREATED_DIRS` 的每条放行必须**指出创建它的代码**，且那段代码里真有 mkdir。

        这张表的腐烂方式和占位白名单一样：代码改了、目录不再自动创建，文档却还在承诺。
        """
        for rel, reason in RULER.RUNTIME_CREATED_DIRS.items():
            src = next((p for p in reason.split() if p.endswith(".py")), None)
            assert src is not None, f"{rel} 的放行理由没给出代码位置：{reason}"
            path = ROOT / src
            assert path.is_file(), f"{rel} 的放行理由指向不存在的 {src}"
            assert "mkdir" in path.read_text(encoding="utf-8"), (
                f"{src} 里已经没有 mkdir —— {rel} 的放行理由过期了，必须撤条"
            )

    def test_no_runtime_dir_allowance_is_already_stale(self):
        """目录要是**真进了仓库**，这条放行就该撤 —— 新克隆里它就在，文档指得上去。

        第 138 轮改判据本身：原先看「本机磁盘上这个目录在不在」。`data/` 整棵是 gitignore
        的产物目录，任何跑过应用或跑过一次真两进程探针的本机都会把它建出来 ——
        第 137 轮的集群统计探针落地 `data/cluster-stats` 之后，这条守卫量的是**本机产物**
        而不是仓库事实，于是永久报红（同 §30「尺子抱着旧世界」，只是这次烂在判据口径上）。
        """
        in_repo = [rel for rel in RULER.RUNTIME_CREATED_DIRS if _tracked_in_repo(rel)]
        assert not in_repo, (
            f"这些目录已在 git 索引里，放行理由过期，必须从 RUNTIME_CREATED_DIRS 撤条：{in_repo}"
        )

    def test_the_staleness_predicate_joins_the_repo_not_the_local_disk(self):
        """判据方向自检：在库里的要说得出在库里，本地产物的不许算入库。

        两头都要钉：判据反向 → 撤条永远不会触发，放行表变成遮羞布；
        判据把本地产物当入库 → 每条运行时放行都会被判过期，守卫在正常机器上长红。
        """
        assert _tracked_in_repo("app/core"), "仓库里的主目录被判成「没入库」—— 判据反向"
        assert not _tracked_in_repo("data/never-created-by-anything"), (
            "本地产物/不存在的目录被判成入库 —— 任何运行时放行都会被误判过期"
        )


class TestExtensionlessReferencesAreJudged:
    """R7：第 135 轮 W53 —— 无后缀引用（包 / 模块 / 限定名 / 简写）也要判存在。

    修改前的代码在 `_looks_like_a_file` 为假时直接 `continue`，于是
    「`app/exceptions` 整包已删」这种引用在文档里挂着也**永远量不出来**。
    """

    def test_a_missing_package_is_caught(self, tmp_path):
        root = _fixture_root(tmp_path)
        doc = _write_doc(root, "异常都在 `app/neverpkg` 里定义。")
        got = RULER.scan([doc], root)
        assert any("app/neverpkg" in m for m in got["missing"]), (
            f"指向不存在包的引用没被抓出来：{got}"
        )

    def test_an_existing_directory_without_trailing_slash_passes(self, tmp_path):
        root = _fixture_root(tmp_path)
        doc = _write_doc(root, "核心目录 `app/core` 是唯一配置源。")
        got = RULER.scan([doc], root)
        assert got["missing"] == [] and got["refs"] == 1, f"在用目录被误判：{got}"

    def test_a_module_name_resolves_to_its_py_file(self, tmp_path):
        root = _fixture_root(tmp_path)
        doc = _write_doc(root, "唯一解析在 `app/core/config`。")
        assert RULER.scan([doc], root)["missing"] == []

    def test_a_missing_module_name_is_caught(self, tmp_path):
        root = _fixture_root(tmp_path)
        doc = _write_doc(root, "旧入口 `app/core/settings` 已换。")
        assert any("app/core/settings" in m for m in RULER.scan([doc], root)["missing"])

    def test_a_module_qualified_name_resolves(self, tmp_path):
        """`app/core/config.Settings` 的最后一段是类名，不是文件后缀。"""
        root = _fixture_root(tmp_path)
        doc = _write_doc(root, "字段定义在 `app/core/config.Settings`。")
        assert RULER.scan([doc], root)["missing"] == []

    def test_a_missing_module_qualified_name_is_caught(self, tmp_path):
        root = _fixture_root(tmp_path)
        doc = _write_doc(root, "参考实现 `app/core/gone.Thing` 如今没人引。")
        assert any("app/core/gone" in m for m in RULER.scan([doc], root)["missing"])

    def test_doc_shorthand_resolves_to_the_md_file(self, tmp_path):
        root = _fixture_root(tmp_path)
        (root / "docs").mkdir()
        (root / "docs" / "README.md").write_text("r\n", encoding="utf-8")
        doc = _write_doc(root, "索引见 `docs/README`。")
        assert RULER.scan([doc], root)["missing"] == []

    def test_a_glob_prefix_is_not_a_concrete_path(self, tmp_path):
        """`tests/test_*.py` 是**模式**，不该被当成 `tests/test_` 这个路径去核。"""
        root = _fixture_root(tmp_path)
        doc = _write_doc(root, "测试写作 `tests/test_*.py`。")
        got = RULER.scan([doc], root)
        assert got["missing"] == [], f"通配前缀被当成具体路径：{got}"

    def test_a_name_truncated_by_fullwidth_paren_is_resolved_by_unique_prefix(self, tmp_path):
        """现场案例：`docs/项目亮点（面试专用）.md` 正则只到 `（`，按唯一前缀认回来。"""
        root = _fixture_root(tmp_path)
        (root / "docs").mkdir()
        (root / "docs" / "项目亮点（面试专用）.md").write_text("p\n", encoding="utf-8")
        doc = _write_doc(root, "见 `docs/项目亮点（面试专用）`。")
        assert RULER.scan([doc], root)["missing"] == []

    def test_an_ambiguous_prefix_is_reported_instead_of_guessed(self, tmp_path):
        """前缀对应多份文件时不许挑一份蒙混 —— 那会让判据变成猜测。"""
        root = _fixture_root(tmp_path)
        (root / "docs").mkdir()
        (root / "docs" / "dup（a）.md").write_text("a\n", encoding="utf-8")
        (root / "docs" / "dup（b）.md").write_text("b\n", encoding="utf-8")
        doc = _write_doc(root, "见 `docs/dup（x）`。")
        assert any("docs/dup" in m for m in RULER.scan([doc], root)["missing"])


class TestExemptionWindowDoesNotLeak:
    """R8：第 135 轮 W53 —— 删除说明只替**同一条目**说话。

    修改前正文看「前 1 / 后 2」，表格行也借邻行的说明：同一张表里上一行写
    「第 129 轮删除」，下一行的失效路径就自动变白。
    """

    def test_a_prose_marker_two_lines_away_does_not_exempt(self, tmp_path):
        root = _fixture_root(tmp_path)
        doc = _write_doc(root, "`app/gone/a.py`\n\n删掉了一些东西\n")
        assert any("app/gone/a.py" in m for m in RULER.scan([doc], root)["missing"]), (
            "正文豁免窗口被放宽到 2 行 —— 邻近条目会借别人的删除说明逃过检查"
        )

    def test_a_prose_marker_on_the_adjacent_line_still_exempts(self, tmp_path):
        root = _fixture_root(tmp_path)
        doc = _write_doc(root, "`app/gone/a.py`\n> 第 115 轮删掉了它。")
        assert RULER.scan([doc], root)["missing"] == []

    def test_a_table_row_marker_does_not_exempt_the_next_row(self, tmp_path):
        root = _fixture_root(tmp_path)
        doc = _write_doc(root, "| `app/neverpkg` | 旧包 |\n| 第 129 轮删除 | 说明 |")
        assert any("app/neverpkg" in m for m in RULER.scan([doc], root)["missing"]), (
            "表格行借了邻行的删除说明 —— 每一行都是独立条目，必须只看本行"
        )

    def test_a_table_row_with_an_inline_marker_passes(self, tmp_path):
        root = _fixture_root(tmp_path)
        doc = _write_doc(root, "| `app/neverpkg`（第 115 轮删除） | 旧包 |")
        assert RULER.scan([doc], root)["missing"] == []

    def test_a_runtime_created_file_is_allowed(self, tmp_path):
        root = _fixture_root(tmp_path)
        doc = _write_doc(root, "首次启动生成 `data/aihub.db`。")
        assert RULER.scan([doc], root)["missing"] == []

    def test_a_never_created_runtime_file_is_still_caught(self, tmp_path):
        root = _fixture_root(tmp_path)
        doc = _write_doc(root, "首次启动生成 `data/never.db`。")
        assert any("data/never.db" in m for m in RULER.scan([doc], root)["missing"])

    def test_every_runtime_file_allowance_is_backed_by_code(self):
        """`RUNTIME_CREATED_FILES` 的每条放行必须指出**真的创建它**的代码。

        与目录放行同一腐烂方式：代码不再生成这个文件、文档却还在承诺它。
        """
        for rel, reason in RULER.RUNTIME_CREATED_FILES.items():
            srcs = [t.strip("`，。；、") for t in reason.split() if t.strip("`，。；、").endswith(".py")]
            assert srcs, f"{rel} 的放行理由没给出代码位置：{reason}"
            contents = []
            for src in srcs:
                path = ROOT / src
                assert path.is_file(), f"{rel} 的放行理由指向不存在的 {src}"
                contents.append(path.read_text(encoding="utf-8"))
            joined = "\n".join(contents)
            assert any("mkdir" in c for c in contents), (
                f"{rel} 的放行理由里没有一处 mkdir —— 目录/文件不会自动出现，必须撤条"
            )
            name = rel.rsplit("/", 1)[-1]
            assert name in joined, (
                f"{rel} 的放行理由里，被引用的代码都不提 {name} —— 文件名的来源无法核对"
            )
