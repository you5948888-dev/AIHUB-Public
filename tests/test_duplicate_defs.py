"""重复定义尺子的守卫（第 59 轮）。

**为什么要有这把尺子**：第 58 轮实际发生了两起——
`templates/index.html` 里出现两份 `window.trBatch`（后者静默覆盖前者，
且其中一份会在「全部」页签下退化成操作 document）；
`app/api/knowledge_base_api.py` 里 `list_retrieval_strategies` 被逐字节
复制两遍（一份死代码，一份在跑）。

这类缺陷的形状是：**后一份静默生效，两边看起来都正常** ——
页面能开、按钮能点、`node --check` 也过。所以只能靠「数出现次数」来抓。

本组守卫的重点不是「尺子跑得通」，而是**尺子会不会漏报**：
① 注入真重复必须抓到；
② 注释/字符串里的提及**不许**当成定义（否则尺子会被自己的说明文字喂饱）；
③ 读不到目标文件要判负，不能静默跳过。
"""

from __future__ import annotations

import io
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from scripts import check_duplicate_defs as mod  # noqa: E402


class TestRulerCatchesRealDuplicates:
    """尺子必须抓到真重复。"""

    def test_python_duplicate_in_a_real_file(self, tmp_path, monkeypatch):
        """把一份真实模块复制成两份同名函数 —— 必须抓到。"""
        p = tmp_path / "dup_module.py"
        p.write_text(
            "def handler():\n    return 1\n\n\ndef handler():\n    return 2\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(mod, "ROOT", tmp_path)
        monkeypatch.setattr(mod, "PY_GLOBS", ["dup_module.py"])
        monkeypatch.setattr(mod, "INDEX_HTML", tmp_path / "missing.html")
        problems, _errors, _n, _m = mod.collect()
        assert any("handler" in x for x in problems), (
            f"没抓到真重复：{problems}"
        )

    def test_js_duplicate_in_a_real_file(self, tmp_path, monkeypatch):
        p = tmp_path / "index.html"
        p.write_text(
            "<script>\nwindow.foo=()=>1;\nwindow.foo=()=>2;\n</script>",
            encoding="utf-8",
        )
        monkeypatch.setattr(mod, "INDEX_HTML", p)
        monkeypatch.setattr(mod, "PY_GLOBS", [])
        problems, _errors, n_defs, _m = mod.collect()
        assert any("foo" in x for x in problems), f"没抓到 JS 真重复：{problems}"
        assert n_defs >= 1

    def test_async_function_duplicates_are_caught(self, tmp_path, monkeypatch):
        """第 85 轮：``async function`` 的重复也必须抓到。

        单文件前端里**绝大多数顶层函数都是 async**，而原判据只认裸
        ``^function`` —— 于是 ``async function trLoad`` 一对（运行追踪页 /
        回收站页）一直共存：后一份静默覆盖前一份，追踪页永远「加载中…」。
        尺子看不见的名字等于没数。
        """
        p = tmp_path / "index.html"
        p.write_text(
            "<script>\n"
            "async function loader(){ return 1; }\n"
            "async function loader(){ return 2; }\n"
            "</script>",
            encoding="utf-8",
        )
        monkeypatch.setattr(mod, "INDEX_HTML", p)
        monkeypatch.setattr(mod, "PY_GLOBS", [])
        problems, _errors, _n, _m = mod.collect()
        assert any("loader" in x for x in problems), (
            f"async function 的重复没被数到：{problems}"
        )

    def test_async_duplicate_is_caught_even_when_one_side_is_plain(self, tmp_path, monkeypatch):
        """``function x`` 与 ``async function x`` 同名，也是同一件事故。"""
        p = tmp_path / "index.html"
        p.write_text(
            "<script>\nasync function load(){ return 1; }\nfunction load(){ return 2; }\n</script>",
            encoding="utf-8",
        )
        monkeypatch.setattr(mod, "INDEX_HTML", p)
        monkeypatch.setattr(mod, "PY_GLOBS", [])
        problems, _errors, _n, _m = mod.collect()
        assert any("load" in x for x in problems), f"混合形态的同名没被数到：{problems}"

    def test_mentions_in_comments_and_strings_do_not_count(self, tmp_path, monkeypatch):
        """注释与字符串里的提及**不是**定义。

        这条是本尺子的命门：第 58 轮的提交信息里就写着「两份 trBatch 定义」，
        不去注释，尺子会把自己的说明文字当成缺陷 —— 报出一堆假问题，
        然后所有人都学会无视它（第 39 轮 `check_static_guard_teeth.py` 的同一个坑）。
        """
        p = tmp_path / "index.html"
        p.write_text(
            "<script>\n"
            "// window.bar=1;\n"
            "/* function bar() {} */\n"
            'var s = "window.bar=2; function bar(){}";\n'
            "window.baz=()=>1;\n"
            "</script>",
            encoding="utf-8",
        )
        monkeypatch.setattr(mod, "INDEX_HTML", p)
        monkeypatch.setattr(mod, "PY_GLOBS", [])
        problems, _errors, n_defs, _m = mod.collect()
        assert not any("bar" in x for x in problems), (
            f"把注释/字符串里的提及当成了定义：{problems}"
        )
        # 只剩两个**真**定义：`var s`（它本身是顶层定义）与 `window.baz`。
        # bar 的三次提及全部来自注释/字符串，一个都不该被数进来。
        assert n_defs == 2, f"该数出 s 与 baz 两个定义，实际 {n_defs}"
        # 还要**直接量剥离后的产物**：上面的结论只证明「本次样本没问题」，
        # 分不清「行注释被剥掉了」与「样本里恰好没有会被误数的行注释」。
        # 行注释里的 `window.ghost=` 必须在扫描前被移除，否则说明剥离逻辑瞎了。
        cleaned = mod.strip_js_noise(
            "window.real=1; // window.ghost=2;\n/* window.also=3; */\n"
        )
        assert "ghost" not in cleaned and "also" not in cleaned, (
            f"行注释里的提及没有被剥掉（扫描会把说明文字当成定义）：{cleaned!r}"
        )

    def test_indented_same_name_is_not_a_duplicate(self, tmp_path, monkeypatch):
        """函数体里的同名局部量不是重复定义 —— 误报会让尺子被无视。"""
        p = tmp_path / "index.html"
        p.write_text(
            "<script>\n"
            "function outer(){\n"
            "  const inner=1;\n"
            "  const inner=2;\n"  # 缩进：属于函数体，不是顶层
            "}\n"
            "const inner=3;\n"
            "</script>",
            encoding="utf-8",
        )
        monkeypatch.setattr(mod, "INDEX_HTML", p)
        monkeypatch.setattr(mod, "PY_GLOBS", [])
        problems, _errors, _n, _m = mod.collect()
        assert not problems, f"误报：{problems}"

    def test_unreadable_target_is_reported_not_skipped(self, tmp_path, monkeypatch):
        """目标读不出来必须报出来（第 47 轮：读不到 ≠ 没问题）。"""
        monkeypatch.setattr(mod, "INDEX_HTML", tmp_path / "nope.html")
        monkeypatch.setattr(mod, "PY_GLOBS", [])
        _problems, errors, _n, _m = mod.collect()
        assert errors, "目标文件不存在却没有报出来 —— 等于静默跳过"


class TestTheRulerIsHonestAboutItself:
    """尺子自己的判定与退出码（§5.14）。"""

    def test_self_check_probe_has_teeth(self):
        assert mod.self_check() is True

    def test_floor_matches_the_actual_record_count(self, monkeypatch, capsys):
        """下限必须是**实测值本身**（第 34 轮规矩：不留余量、不虚报）。"""
        monkeypatch.setattr(mod, "collect", lambda: ([], [], 500, 300))
        monkeypatch.setattr(mod, "self_check", lambda: True)
        rc = mod.main()
        out = capsys.readouterr().out
        assert "下限 5" in out, out
        assert "与下限相差 +0" in out, out
        assert rc == 0, f"全绿时退出码应为 0，实际 {rc}"

    def test_failures_return_one(self, monkeypatch, capsys):
        monkeypatch.setattr(
            mod, "collect", lambda: (["index.html 顶层 function 定义 `x` 出现 2 次"], [], 500, 300)
        )
        monkeypatch.setattr(mod, "self_check", lambda: True)
        rc = mod.main()
        out = capsys.readouterr().out
        assert rc == 1, f"有失败时退出码应为 1，实际 {rc}"
        assert "**失败**" in out

    def test_no_targets_at_all_is_not_green(self, tmp_path, monkeypatch):
        """一个模块都没扫到时不许报绿 —— 「没量」不等于「没问题」。"""
        monkeypatch.setattr(mod, "ROOT", tmp_path)
        monkeypatch.setattr(mod, "PY_GLOBS", [])
        monkeypatch.setattr(mod, "INDEX_HTML", tmp_path / "missing.html")
        problems, errors, n_defs, n_mods = mod.collect()
        assert errors, "没有可扫目标时 errors 必须非空"
        assert n_defs == 0 and n_mods == 0


class TestTheRealProjectIsClean:
    """真实仓库当前必须是干净的 —— 这把尺子的**业务结论**。"""

    def test_no_duplicate_definitions_in_the_repo(self):
        problems, errors, n_defs, n_mods = mod.collect()
        assert not errors, f"有读不到的目标：{errors}"
        assert not problems, "仓库里有重复定义：\n  " + "\n  ".join(problems)
        assert n_defs >= 100 and n_mods >= 100, (
            f"扫到的量太少（{n_defs} 定义 / {n_mods} 模块）—— 尺子可能瞎了"
        )

    def test_the_two_r58_regressions_stay_fixed(self):
        """第 58 轮的两起事故各自的回归断言（名字级，比总数更具体）。"""
        src = io.open(
            Path(__file__).parent.parent / "templates" / "index.html", encoding="utf-8"
        ).read()
        assert src.count("window.trBatch=async") == 1, "trBatch 又有第二份定义了"
        assert src.count("window.trCleanup=async") == 1, "trCleanup 定义数不是 1"

        kb = io.open(
            Path(__file__).parent.parent / "app" / "api" / "knowledge_base_api.py",
            encoding="utf-8",
        ).read()
        assert kb.count("def list_retrieval_strategies(") == 1, (
            "list_retrieval_strategies 又被复制了一份（OpenAPI 会出现重复 operationId）"
        )

    def test_the_r85_tracing_trash_collision_stays_fixed(self):
        """第 85 轮：两页共用一个顶层函数名，后者静默覆盖前者。

        「运行追踪」页的取数函数是 ``async function trLoad(append)``，
        「回收站」页原先是 ``async function trLoad()`` —— 同作用域两份顶层定义，
        后者把前者覆盖掉，追踪页从此永远停在「加载中…」（真浏览器实测：
        切过去**一个 ``/api/runtime/runs`` 请求都不发**、控制台无报错）。
        回收站页已改名 ``trashLoad``。
        """
        src = io.open(
            Path(__file__).parent.parent / "templates" / "index.html", encoding="utf-8"
        ).read()
        assert src.count("async function trLoad(") == 1, (
            "trLoad 又出现第二份定义了 —— 运行追踪页会被静默覆盖"
        )
        assert src.count("async function trashLoad(") == 1, "回收站页的 trashLoad 定义数不是 1"

    def test_openapi_builds_without_duplicate_operation_id_warning(self):
        """重复路由的可见症状是 OpenAPI 警告 —— 用 warning 当错误来守。"""
        import warnings

        import os

        os.environ.setdefault("DATABASE_URL", "sqlite:///./data/af_dupcheck.db")
        from app.main import app

        with warnings.catch_warnings():
            warnings.simplefilter("error")
            spec = app.openapi()  # 有重复 operationId 会抛
        assert len(spec["paths"]) > 100


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
