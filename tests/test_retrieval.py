"""检索模块测试。"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from app.retrieval import BM25Retriever, HybridRetriever, RetrievalResult


class TestBM25Retriever:
    """BM25检索器测试。"""

    def setup_method(self):
        """测试前准备。"""
        self.retriever = BM25Retriever()

        # 构建测试索引
        documents = [
            ("doc1", "人工智能专业毕业学分要求为160学分"),
            ("doc2", "计算机科学与技术专业培养方案"),
            ("doc3", "奖学金申请条件包括成绩优秀"),
            ("doc4", "人工智能专业主要课程包括机器学习"),
        ]
        self.retriever.build_index(documents)

    def test_build_index(self):
        """测试构建索引。"""
        assert self.retriever.doc_count == 4
        assert len(self.retriever.idf) > 0

    def test_search(self):
        """测试检索。"""
        results = self.retriever.search("人工智能专业", top_k=2)

        assert len(results) > 0
        assert results[0].source in ["doc1", "doc4"]

    def test_tokenize(self):
        """测试分词。"""
        tokens = self.retriever._tokenize("人工智能专业")

        assert "人工" in tokens
        assert "智能" in tokens
        assert "人工智" in tokens or "智能专" in tokens

    def test_search_no_results(self):
        """测试无结果检索。"""
        results = self.retriever.search("完全无关的查询xyz", top_k=5)

        # 应该返回空或低分结果
        assert len(results) == 0 or all(r.score < 0.1 for r in results)


class TestHybridRetriever:
    """混合检索器测试。"""

    def setup_method(self):
        """测试前准备。"""
        self.retriever = HybridRetriever(
            vector_weight=0.6,
            bm25_weight=0.3,
            lexical_weight=0.1,
        )

        documents = [
            ("doc1", "人工智能专业毕业学分要求"),
            ("doc2", "计算机专业培养方案"),
        ]
        self.retriever.build_index(documents)

    def test_search_without_vector(self):
        """测试无向量检索。"""
        results = self.retriever.search("人工智能", top_k=2)

        assert len(results) > 0

    def test_search_with_vector(self):
        """测试带向量检索。"""
        vector_results = [
            RetrievalResult(
                content="人工智能专业",
                score=0.9,
                source="doc1",
            )
        ]

        results = self.retriever.search(
            "人工智能",
            vector_results=vector_results,
            top_k=2,
        )

        assert len(results) > 0
        # 向量检索的结果应该有较高分数
        assert any(r.source == "doc1" for r in results)


class TestDocumentLoaderSelection:
    """文档解析器选型。

    回归背景：Markdown 曾经硬依赖 unstructured，缺失该依赖时 .md 上传直接失败；
    且 TextLoader 的编码探测在 Windows/GBK 环境下会解码失败。
    Markdown 与纯文本本质是文本，应走零依赖且编码健壮的通道。
    """

    def test_markdown_loader_without_unstructured(self, tmp_path, monkeypatch):
        """unstructured 缺失时，Markdown 仍能解析。"""
        from app.rag import indexing

        md = tmp_path / "doc.md"
        md.write_text("# 标题\n\n正文内容", encoding="utf-8")

        monkeypatch.setattr(indexing, "_unstructured_available", lambda: False)
        docs = indexing.load_via_langchain_loader(md)
        assert docs, "Markdown 应能被解析出内容"
        assert "正文内容" in "\n".join(d.page_content for d in docs)

    def test_txt_loader_without_unstructured(self, tmp_path, monkeypatch):
        """纯文本同样不依赖 unstructured。"""
        from app.rag import indexing

        txt = tmp_path / "doc.txt"
        txt.write_text("纯文本内容", encoding="utf-8")

        monkeypatch.setattr(indexing, "_unstructured_available", lambda: False)
        docs = indexing.load_via_langchain_loader(txt)
        assert "纯文本内容" in "\n".join(d.page_content for d in docs)

    def test_utf8_chinese_not_broken_by_gbk_default(self, tmp_path):
        """UTF-8 中文内容必须正确解码（Windows 缺省 GBK 曾导致解码失败）。"""
        from app.rag import indexing

        md = tmp_path / "cn.md"
        md.write_text("人工智能与知识库检索", encoding="utf-8")

        docs = indexing.load_via_langchain_loader(md)
        content = "\n".join(d.page_content for d in docs)
        assert "人工智能与知识库检索" in content
        assert "\ufffd" not in content, "不应出现替换字符，说明编码处理正确"

    def test_gb18030_fallback(self, tmp_path):
        """非 UTF-8 的中文文件应通过 GB18030 回退正确解码。"""
        from app.rag import indexing

        md = tmp_path / "gb.md"
        md.write_bytes("中文内容测试".encode("gb18030"))

        docs = indexing.load_via_langchain_loader(md)
        assert "中文内容测试" in "\n".join(d.page_content for d in docs)

    def test_empty_text_file(self, tmp_path):
        """空文件解析为空内容列表而不报错。"""
        from app.rag import indexing

        empty = tmp_path / "empty.md"
        empty.write_bytes(b"")
        docs = indexing.load_via_langchain_loader(empty)
        assert docs[0].page_content == ""

    def test_docx_requires_unstructured_with_actionable_error(self, tmp_path, monkeypatch):
        """Word 解析强依赖 unstructured，缺失时给出可操作提示而非裸 ImportError。"""
        from app.rag import indexing

        docx = tmp_path / "doc.docx"
        docx.write_bytes(b"PK\x03\x04fake")

        monkeypatch.setattr(indexing, "_unstructured_available", lambda: False)
        with pytest.raises(ImportError) as excinfo:
            indexing.load_via_langchain_loader(docx)
        message = str(excinfo.value)
        assert "unstructured" in message
        assert "pip install" in message

    def test_unsupported_suffix_raises(self, tmp_path):
        from app.rag import indexing

        bad = tmp_path / "x.xyz"
        bad.write_text("x", encoding="utf-8")
        with pytest.raises(ValueError):
            indexing.load_via_langchain_loader(bad)


class TestEmbeddingModelResolution:
    """embedding 模型路径解析。

    回归背景：模型目录缺失时，huggingface_hub 抛出的 `Path ... not found`
    对使用者毫无指引。应由我们给出可操作的错误，并支持环境变量覆盖。
    """

    def test_env_override_wins(self, monkeypatch):
        """EMBEDDING_MODEL 优先于仓库内目录。"""
        from app.rag import indexing

        monkeypatch.setenv("EMBEDDING_MODEL", "BAAI/bge-base-zh-v1.5")
        assert indexing.resolve_embedding_model_name() == "BAAI/bge-base-zh-v1.5"

    def test_local_dir_used_when_exists(self, monkeypatch, tmp_path):
        """本地目录存在时使用本地目录（离线部署路径）。"""
        from app.rag import indexing

        monkeypatch.delenv("EMBEDDING_MODEL", raising=False)
        fake_dir = tmp_path / "bge-base-zh-v1.5"
        fake_dir.mkdir()
        monkeypatch.setattr(indexing, "EMBEDDING_MODEL_DIR", fake_dir)
        assert indexing.resolve_embedding_model_name() == str(fake_dir)

    def test_missing_model_gives_actionable_error(self, monkeypatch, tmp_path):
        """模型缺失时错误信息须包含两条可行路径，而不是裸 Path not found。"""
        from app.rag import indexing

        monkeypatch.delenv("EMBEDDING_MODEL", raising=False)
        monkeypatch.setattr(indexing, "EMBEDDING_MODEL_DIR", tmp_path / "not_exist")
        with pytest.raises(FileNotFoundError) as excinfo:
            indexing.resolve_embedding_model_name()
        message = str(excinfo.value)
        assert "EMBEDDING_MODEL" in message
        assert "bge-base-zh-v1.5" in message

    def test_blank_env_override_ignored(self, monkeypatch, tmp_path):
        """空白的环境变量不应覆盖默认路径。"""
        from app.rag import indexing

        monkeypatch.setenv("EMBEDDING_MODEL", "   ")
        fake_dir = tmp_path / "bge-base-zh-v1.5"
        fake_dir.mkdir()
        monkeypatch.setattr(indexing, "EMBEDDING_MODEL_DIR", fake_dir)
        assert indexing.resolve_embedding_model_name() == str(fake_dir)


class TestEmbeddingModelSelection:
    """向量模型来源选择：远程优先，本地兜底。

    回归背景：`.env` 已配置远程向量服务（COMPANY_EMBED_*），
    但索引模块曾只走本地模型路径，导致「配置了远程服务仍报本地模型缺失」。
    """

    @pytest.fixture(autouse=True)
    def _clear_cache(self):
        """get_embedding_model 带 lru_cache，用例间必须清理。"""
        from app.rag import indexing

        indexing.get_embedding_model.cache_clear()
        yield
        indexing.get_embedding_model.cache_clear()

    def test_remote_used_when_configured(self, monkeypatch):
        """配置了远程向量服务时，必须走远程客户端。"""
        from app.rag import indexing

        monkeypatch.setattr(
            indexing,
            "embed_settings",
            lambda: {
                "provider": "company_internal",
                "base": "http://10.0.0.1:8000/v1",
                "key": "",
                "model": "BAAI/bgem3",
                "available": True,
            },
        )
        model = indexing.get_embedding_model()
        assert type(model).__name__ == "OpenAIEmbeddings"
        assert model.model == "BAAI/bgem3"
        # 自建服务普遍不接受预分词输入，必须关闭该优化
        assert model.check_embedding_ctx_length is False

    def test_local_used_when_remote_unavailable(self, monkeypatch, tmp_path):
        """未配置远程服务时回退本地模型。

        HuggingFaceEmbeddings 构造时会真实加载权重，因此这里打桩该类，
        只验证「选择了本地路径」这一决策，不触碰真实模型文件。
        """
        import langchain_huggingface

        from app.rag import indexing

        captured = {}

        class FakeHF:
            def __init__(self, model_name, **kwargs):  # noqa: ANN003
                captured["model_name"] = model_name
                self.model_name = model_name

        monkeypatch.setattr(langchain_huggingface, "HuggingFaceEmbeddings", FakeHF)
        monkeypatch.setattr(
            indexing,
            "embed_settings",
            lambda: {"provider": "company_internal", "base": "", "key": "", "model": "", "available": False},
        )
        fake_dir = tmp_path / "bge-base-zh-v1.5"
        fake_dir.mkdir()
        monkeypatch.setattr(indexing, "EMBEDDING_MODEL_DIR", fake_dir)

        model = indexing.get_embedding_model()
        assert isinstance(model, FakeHF)
        assert captured["model_name"] == str(fake_dir)

    def test_local_missing_raises_actionable_error(self, monkeypatch, tmp_path):
        """远程未配置且本地模型缺失时，错误信息须同时给出两条路径。"""
        from app.rag import indexing

        monkeypatch.setattr(
            indexing,
            "embed_settings",
            lambda: {"provider": "company_internal", "base": "", "key": "", "model": "", "available": False},
        )
        monkeypatch.delenv("EMBEDDING_MODEL", raising=False)
        monkeypatch.setattr(indexing, "EMBEDDING_MODEL_DIR", tmp_path / "not_exist")

        with pytest.raises(FileNotFoundError) as excinfo:
            indexing.get_embedding_model()
        message = str(excinfo.value)
        assert "EMBEDDING_URL" in message  # 远程路径
        assert "EMBEDDING_MODEL" in message  # 本地路径
        assert "bge-base-zh-v1.5" in message

    def test_describe_source_remote(self, monkeypatch):
        """来源描述包含模型名与地址，便于日志与错误定位。"""
        from app.rag import indexing

        monkeypatch.setattr(
            indexing,
            "embed_settings",
            lambda: {
                "provider": "company_internal",
                "base": "http://10.0.0.1:8000/v1",
                "key": "",
                "model": "BAAI/bgem3",
                "available": True,
            },
        )
        desc = indexing.describe_embedding_source()
        assert "远程" in desc
        assert "BAAI/bgem3" in desc
        assert "10.0.0.1:8000" in desc

    def test_describe_source_local(self, monkeypatch, tmp_path):
        """本地来源描述含目录路径。"""
        from app.rag import indexing

        monkeypatch.setattr(
            indexing,
            "embed_settings",
            lambda: {"provider": "company_internal", "base": "", "key": "", "model": "", "available": False},
        )
        fake_dir = tmp_path / "bge-base-zh-v1.5"
        fake_dir.mkdir()
        monkeypatch.setattr(indexing, "EMBEDDING_MODEL_DIR", fake_dir)
        desc = indexing.describe_embedding_source()
        assert "本地" in desc
        assert "bge-base-zh-v1.5" in desc


class TestVectorSearchDedup:
    """RAG 向量检索去重。

    回归背景：切块存在重叠时，Chroma 可能返回内容一致的多个块，
    直接把重复上下文灌进提示词会挤占 token 配额、稀释有效信息。
    """

    @staticmethod
    def _fake_hits(n_dup: int, n_uniq: int):
        """构造重复 + 唯一的检索结果。"""
        from langchain_core.documents import Document

        hits = []
        for i in range(n_dup):
            hits.append((Document(page_content="重复内容", metadata={"source_file": f"d{i}.md"}), 0.5 + i * 0.01))
        for i in range(n_uniq):
            hits.append((Document(page_content=f"唯一内容{i}", metadata={"source_file": f"u{i}.md"}), 0.9 + i * 0.01))
        return hits

    def test_dedup_collapses_identical_content(self, monkeypatch):
        """内容一致的多个块应被折叠为一条。"""
        import app.api.rag_chat_api as api

        class FakeStore:
            def similarity_search_with_score(self, query, k):  # noqa: ANN001, ARG002
                return TestVectorSearchDedup._fake_hits(3, 2)

        monkeypatch.setattr(api, "embed_settings", lambda **kw: {"available": True, "base": "http://fake"})
        monkeypatch.setitem(
            __import__("sys").modules,
            "app.rag.indexing",
            type("M", (), {"get_vectorstore": staticmethod(lambda *a, **kw: FakeStore())}),
        )

        results = api._vector_search("任意查询", top_k=5)
        contents = [r["content"] for r in results]
        assert contents.count("重复内容") == 1, "重复内容应只保留一条"
        assert "唯一内容0" in contents
        assert len(contents) == 3

    def test_dedup_respects_top_k(self, monkeypatch):
        """去重后数量不超过 top_k。"""
        import app.api.rag_chat_api as api

        class FakeStore:
            def similarity_search_with_score(self, query, k):  # noqa: ANN001, ARG002
                return TestVectorSearchDedup._fake_hits(1, 10)

        monkeypatch.setattr(api, "embed_settings", lambda **kw: {"available": True, "base": "http://fake"})
        monkeypatch.setitem(
            __import__("sys").modules,
            "app.rag.indexing",
            type("M", (), {"get_vectorstore": staticmethod(lambda *a, **kw: FakeStore())}),
        )

        results = api._vector_search("任意查询", top_k=3)
        assert len(results) == 3

    def test_unavailable_embedding_returns_empty(self, monkeypatch):
        """向量模型不可用时直接返回空，不抛异常。"""
        import app.api.rag_chat_api as api

        monkeypatch.setattr(api, "embed_settings", lambda **kw: {"available": False, "base": ""})
        assert api._vector_search("q", top_k=3) == []

    def test_global_embedding_url_alone_opens_the_vector_branch(self, monkeypatch):
        """只配全局 EMBEDDING_URL 时，向量检索**不能**被门禁短路。

        修复前门禁读的是模块级 ``os.getenv("COMPANY_EMBED_URL")``，与
        ``embed_settings()`` 是同一语义的两处解析：只配全局变量时前者为空、
        后者 available=True，于是向量检索被静默跳过，用户只看到「检索不准」。
        """
        import app.api.rag_chat_api as api
        from app.core.provider_settings import embed_settings

        # 前提要成立：全局配置确实被判定为「可用」——这正是修复前被门禁否掉的情形
        monkeypatch.setattr("app.core.provider_settings._db_default", lambda kind: None)
        monkeypatch.delenv("COMPANY_EMBED_URL", raising=False)
        monkeypatch.setenv("EMBEDDING_URL", "http://global-embed:9100/v1")
        monkeypatch.setenv("EMBEDDING_API_MODEL", "bge-m3")
        monkeypatch.setenv("EMBEDDING_KEY", "k")
        assert embed_settings()["available"] is True, "前提：全局 EMBEDDING_* 应被判为可用"

        class FakeStore:
            def similarity_search_with_score(self, query, k):  # noqa: ANN001, ARG002
                return TestVectorSearchDedup._fake_hits(0, 2)

        monkeypatch.setitem(
            __import__("sys").modules,
            "app.rag.indexing",
            type("M", (), {"get_vectorstore": staticmethod(lambda *a, **kw: FakeStore())}),
        )
        results = api._vector_search("任意查询", top_k=3)
        assert len(results) == 2, "全局 EMBEDDING_URL 可用时不该被短路"


class TestDeadHelpersStayDeleted:
    """第 118 轮 W28 复活守卫。

    删掉的五个名字在生产链路里零消费；若有人把它们加回来，必须同时给出
    真实调用点与测试，而不是又留一份「只有测试在用」的骨架。
    """

    def test_the_package_does_not_export_them(self):
        import app.retrieval as pkg

        for name in (
            "QueryRewriter",
            "ContextCompressor",
            "create_hybrid_retriever",
            "rewrite_query",
            "compress_context",
        ):
            assert not hasattr(pkg, name), f"app.retrieval 又导出了 {name}"

    def test_the_module_does_not_define_them(self):
        from app.retrieval import advanced_retriever

        for name in (
            "QueryRewriter",
            "ContextCompressor",
            "create_hybrid_retriever",
            "rewrite_query",
            "compress_context",
        ):
            assert not hasattr(advanced_retriever, name), f"advanced_retriever 又定义了 {name}"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
