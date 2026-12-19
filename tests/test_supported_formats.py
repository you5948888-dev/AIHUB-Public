"""第 30 轮守卫：「支持的文档格式」只能有一个来源。

## 修之前：一个事实，四处声明

| # | 位置 | 值 | 谁在用 |
|---|------|-----|--------|
| 1 | ``config.yaml`` → ``supported_extensions`` | 8 个 | **没有任何代码读** |
| 2 | ``app/rag/indexing.py`` → ``SUPPORTED_EXTENSIONS`` | 8 个 | 后端校验 + 错误提示 |
| 3 | ``templates/index.html`` → ``<input accept="…">`` | 8 个 | 文件选择框过滤 |
| 4 | ``templates/index.html`` → 上传卡片说明文字 | **7 个** | **用户读的那句话** |

四处「几乎一致」，但那是靠人肉同步维持的，而且 **④ 已经错了**：
界面上写着「支持 pdf/txt/md/doc/docx/xls/xlsx」，而 ``.markdown`` 实际支持 ——
**界面在陈述一个错误的事实**。①更微妙：它看上去是配置项，改它什么都不会发生。

判据：**同一份事实如果能在两个地方被读到，就必须显式指定哪个是权威，
并且只保留一处实现。**

现在：``config.yaml`` 是权威源 → ``core.supported_formats`` 是唯一实现 →
后端校验、OpenAPI 描述、前端 ``accept`` 与说明文字全部从它派生。
"""

import ast
import re
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).parent.parent))

from app.core import supported_formats as sf

ROOT = Path(__file__).parent.parent
INDEX_HTML = ROOT / "templates" / "index.html"
INDEXING = ROOT / "app" / "rag" / "indexing.py"


@pytest.fixture(autouse=True)
def _clear_format_cache():
    """缓存是模块级的，不清会让下一个用例读到上一个的值。"""
    sf.reset_cache()
    yield
    sf.reset_cache()


def _with_config(monkeypatch, value, present=True):
    """把 ``get_config("supported_extensions")`` 换成给定值。

    必须打在 ``supported_formats`` 模块自己的名字上 ——
    它用的是 ``from .config import get_config``（模块级绑定），
    打在 ``app.core.config`` 上是没用的。
    """

    def fake(key, default=None):
        if key == "supported_extensions":
            return value if present else default
        return default

    monkeypatch.setattr(sf, "get_config", fake)


# --------------------------------------------------------------------------
# 1. config.yaml 是权威源
# --------------------------------------------------------------------------


class TestTheConfigIsTheAuthority:
    def test_the_default_matches_the_shipped_config(self):
        """代码里的兜底清单必须与 ``config.yaml`` 写的一致。

        不一致时，「配置读不到」与「配置正常」会给出两套不同的格式清单 ——
        一个只在故障时才出现的第二来源，最难查。
        """
        data = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
        assert sf.supported_formats() == data["supported_extensions"]

    def test_changing_the_config_changes_the_answer(self, monkeypatch):
        """**这条是本轮的核心**：改配置必须真的生效。

        修之前 ``supported_extensions`` 没有任何读取点，改它不生效；
        而「不生效」的表现是**界面纹丝不动**，没有任何报错。
        """
        _with_config(monkeypatch, [".pdf", ".csv"])
        # .csv 没有解析分支，会被剔除（见下一组用例），所以这里只验 .pdf 还在、
        # 且结果确实来自配置而不是兜底常量。
        assert sf.supported_formats() == [".pdf"]

    def test_the_config_order_is_kept(self, monkeypatch):
        """顺序也是语义的一部分：界面上的说明文字按这个顺序念给用户。"""
        _with_config(monkeypatch, [".md", ".pdf", ".txt"])
        assert sf.supported_formats() == [".md", ".pdf", ".txt"]

    def test_entries_are_normalized(self, monkeypatch):
        """``"PDF"`` / ``"pdf"`` / ``".PDF"`` 都应该能用。

        写错一个点就静默失效，是配置项最难查的失败方式 ——
        所以这里刻意宽容。
        """
        _with_config(monkeypatch, ["PDF", "pdf", ".TXT", " .md "])
        assert sf.supported_formats() == [".pdf", ".txt", ".md"]

    def test_duplicates_are_removed(self, monkeypatch):
        _with_config(monkeypatch, [".pdf", ".pdf", ".txt"])
        assert sf.supported_formats() == [".pdf", ".txt"]


class TestDegradesAndLeavesATrace:
    def test_missing_key_falls_back_and_warns(self, monkeypatch, caplog):
        _with_config(monkeypatch, None, present=False)
        with caplog.at_level("WARNING"):
            assert sf.supported_formats() == sf.DEFAULT_SUPPORTED_FORMATS
        assert "supported_extensions" in caplog.text, "配置缺失被静默吞掉了"

    def test_empty_list_falls_back_and_warns(self, monkeypatch, caplog):
        _with_config(monkeypatch, [])
        with caplog.at_level("WARNING"):
            assert sf.supported_formats() == sf.DEFAULT_SUPPORTED_FORMATS
        assert "supported_extensions" in caplog.text

    def test_wrong_type_falls_back_and_warns(self, monkeypatch, caplog):
        _with_config(monkeypatch, "pdf,txt")
        with caplog.at_level("WARNING"):
            assert sf.supported_formats() == sf.DEFAULT_SUPPORTED_FORMATS
        assert "supported_extensions" in caplog.text

    def test_non_string_entries_are_skipped_with_a_warning(self, monkeypatch, caplog):
        _with_config(monkeypatch, [".pdf", 123, None, ".txt"])
        with caplog.at_level("WARNING"):
            assert sf.supported_formats() == [".pdf", ".txt"]
        assert "不是字符串" in caplog.text, "非法条目被静默丢掉了"


# --------------------------------------------------------------------------
# 2. 不能宣称解析器做不到的事
# --------------------------------------------------------------------------


class TestNeverAdvertiseWhatTheParserCannotDo:
    """把 ``supported_extensions`` 接线之后出现的新风险。

    配置成了「宣称支持什么」的权威源，但解析器只有固定几条分支。
    若运维往配置里加 ``.csv``：上传被放行 → 入库在解析时炸
    「不支持的文档类型: .csv」，而界面**刚刚承诺过**支持 csv ——
    那就又变成了「界面在说一个错误的事实」，只不过换了个地方长出来。

    所以对外宣称的清单 = **配置 ∩ 解析器真的认识**，差集逐个留痕。
    """

    def test_an_unparseable_format_is_dropped(self, monkeypatch):
        _with_config(monkeypatch, [".pdf", ".csv", ".txt"])
        assert sf.supported_formats() == [".pdf", ".txt"]

    def test_an_unparseable_format_leaves_a_trace(self, monkeypatch, caplog):
        _with_config(monkeypatch, [".pdf", ".csv"])
        with caplog.at_level("WARNING"):
            sf.supported_formats()
        assert ".csv" in caplog.text, (
            "被剔除的格式没有留下痕迹 —— 运维会一直以为自己配的那个生效了"
        )

    def test_a_list_of_only_unparseable_formats_falls_back(self, monkeypatch, caplog):
        """全是解析不了的格式时不能返回空清单：空清单会让上传接口
        拒绝一切文件，而界面上「支持 」后面什么都没有。"""
        _with_config(monkeypatch, [".csv", ".json"])
        with caplog.at_level("WARNING"):
            assert sf.supported_formats() == sf.DEFAULT_SUPPORTED_FORMATS

    def test_parser_extensions_match_the_real_dispatch(self):
        """``PARSER_EXTENSIONS`` 与 ``indexing`` 的分支必须一致。

        只在一边加格式会让**测试红**，而不是让线上悄悄不支持。
        用 AST 从 ``load_via_langchain_loader`` 里抽出所有以点开头的
        字符串常量（那就是它的分支），再加上 ``parse_file`` 里单独处理的
        ``.pdf``。
        """
        tree = ast.parse(INDEXING.read_text(encoding="utf-8"))

        def string_literals_in(func_name):
            out = set()
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == func_name:
                    for sub in ast.walk(node):
                        if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                            if sub.value.startswith(".") and len(sub.value) <= 10:
                                out.add(sub.value.lower())
            return out

        branches = string_literals_in("load_via_langchain_loader") | string_literals_in(
            "load_single_document"
        )
        assert branches == set(sf.PARSER_EXTENSIONS), (
            "PARSER_EXTENSIONS 与 indexing 的真实分支对不上了：\n"
            f"  只在 PARSER_EXTENSIONS 里：{sorted(set(sf.PARSER_EXTENSIONS) - branches)}\n"
            f"  只在 indexing 分支里：{sorted(branches - set(sf.PARSER_EXTENSIONS))}"
        )

    def test_indexing_derives_its_set_instead_of_hardcoding_one(self):
        """``indexing.SUPPORTED_EXTENSIONS`` 必须是**派生**的。

        修之前它是一个字面量集合 —— 那就是第二份清单。改回字面量必须变红。
        """
        tree = ast.parse(INDEXING.read_text(encoding="utf-8"))
        assigns = [
            node
            for node in tree.body
            if isinstance(node, ast.Assign)
            and any(
                isinstance(t, ast.Name) and t.id == "SUPPORTED_EXTENSIONS"
                for t in node.targets
            )
        ]
        assert assigns, "indexing.py 里找不到 SUPPORTED_EXTENSIONS"
        value = assigns[0].value
        assert not isinstance(value, (ast.Set, ast.List, ast.Tuple)), (
            "SUPPORTED_EXTENSIONS 又被写成了字面量 —— 第二份清单回来了"
        )
        assert "supported_formats" in ast.unparse(value)

    def test_the_indexing_set_equals_the_single_implementation(self):
        """``indexing.SUPPORTED_EXTENSIONS`` 读到的必须与唯一实现一致。

        ``indexing`` 在 import 期就把 set 定下来了，所以这里验的是
        「两者算出来是同一个东西」，而不是「改配置会立刻反映到那个 set」——
        后者是**进程内热改配置**的语义，本项目不支持（改配置要重启），
        硬造一个会让用例断言一个不存在的能力。
        """
        from app.rag import indexing

        assert indexing.SUPPORTED_EXTENSIONS == set(sf.supported_formats())


# --------------------------------------------------------------------------
# 3. 两种渲染都由服务端给，前端一个字都不拼
# --------------------------------------------------------------------------


class TestTheTwoRenderingsComeFromTheServer:
    def test_accept_attribute_is_derived(self, monkeypatch):
        _with_config(monkeypatch, [".pdf", ".md"])
        assert sf.accept_attribute() == ".pdf,.md"

    def test_describe_is_derived(self, monkeypatch):
        _with_config(monkeypatch, [".pdf", ".md"])
        assert sf.describe() == "pdf/md"

    def test_describe_never_loses_an_entry(self, monkeypatch):
        """说明文字与 accept 必须同源。

        修之前的那句说明文字漏了 ``.markdown`` —— 这就是「同源」被破坏的后果。
        """
        _with_config(monkeypatch, [".pdf", ".markdown", ".docx"])
        assert sf.describe().split("/") == [
            e.lstrip(".") for e in sf.accept_attribute().split(",")
        ]

    def test_kb_status_exposes_all_three(self):
        """接口必须把清单与两种渲染一起给出，前端才能只赋值不拼装。"""
        from fastapi.testclient import TestClient

        from app.main import app

        with TestClient(app) as c:
            body = c.get("/api/kb/status").json()
        assert body["supported_formats"], "接口没有返回格式清单"
        assert body["supported_formats_accept"] == sf.accept_attribute()
        assert body["supported_formats_text"] == sf.describe()


# --------------------------------------------------------------------------
# 4. 前端不许再硬编码清单
# --------------------------------------------------------------------------


class TestTheFrontendHasNoHardcodedList:
    def test_no_hardcoded_accept_attribute(self):
        """``accept=".pdf,…"`` 这种写法必须彻底消失。

        留着它，运维改了配置之后「选择框允许的」与「界面写着的」就会分叉 ——
        正是本轮修掉的那个错误事实。
        """
        html = INDEX_HTML.read_text(encoding="utf-8")
        assert 'accept=".pdf' not in html, "前端又硬编码了一份 accept 清单"
        assert 'accept=".txt' not in html

    def test_no_hardcoded_help_text(self):
        """把 ``/* … */`` 注释块整块去掉再找 —— 本轮把来龙去脉写进了注释，
        注释里出现那句旧文案是**有意的**（记录修的是什么），
        但真正会被渲染的字符串里不许再有。"""
        html = INDEX_HTML.read_text(encoding="utf-8")
        rendered = re.sub(r"/\*.*?\*/", "", html, flags=re.S)
        rendered = re.sub(r"//[^\n]*", "", rendered)
        assert "支持 pdf/txt" not in rendered, "前端又硬编码了一份说明文字"

    def test_the_help_text_is_a_placeholder_filled_from_the_api(self):
        html = INDEX_HTML.read_text(encoding="utf-8")
        assert 'id="kbFmtText"' in html, "说明文字没有可被填充的占位元素"
        assert "kbApplyFormats(d)" in html, "知识库页 init 没有把接口返回的格式填进去"
        assert "kbFormatsFailed(e)" in html, (
            "接口失败时没有单独处理 —— 会退化成「格式清单是空的」这种假事实"
        )

    def test_the_loading_state_is_not_a_lie(self):
        """占位内容必须是「还没拿到」的样子，不能先写一份默认清单。

        先写默认清单，接口失败时用户看到的是一份**看着很确定**的清单 ——
        而它可能早就与后端不一致了。
        """
        html = INDEX_HTML.read_text(encoding="utf-8")
        idx = html.index('id="kbFmtText"')
        assert "…" in html[idx : idx + 40], "占位内容不是「加载中」，而是一份具体清单"
