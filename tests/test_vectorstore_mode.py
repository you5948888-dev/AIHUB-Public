"""第 133 轮（W71）守卫：向量库必须能跨副本共享，且切换连接方式不静默。

## 为什么需要它

Chroma 的本地模式是**嵌入式**的——索引写成 ``vectorstore/`` 目录，进程内
直接读写。单副本没问题；多副本时每个副本各写一份目录：

    A 副本上传文档 → 写进 A 的目录
    B 副本检索     → 读 B 的目录，什么也没有

两边界面都显示「已入库」，日志里没有一条错误。症状只是「刚传的资料
问不到」，而排查方向（权限？解析失败？）离真实原因很远。

HTTP 模式让所有副本连同一台 Chroma 服务，索引才是共享的。两种模式的
代码差别只有一处：构造 ``Chroma`` 时给 ``persist_directory`` 还是 ``client``。
差别越小越容易在改动里被**静默换回去**，所以用测试钉住四件事：

1. 配置解析：环境变量 > config.yaml > 默认值，且默认是 local
   （单机开发不需要额外服务）；
2. 写错的模式/端口**当场报错**并说明改哪里——不静默退回本地目录；
3. 两种连接参数**二选一**：HTTP 不带目录、本地不带客户端；
4. 换 mode/host 后必须重建客户端（缓存键要带上目标），
   且索引问题存储与文档向量走同一处解析。

第 4 条里的索引问题是本轮现场发现的第二处构造点：只改文档向量的话，
多副本下会剩半套数据（文档查得到、索引问题查不到）。
"""

import sys
import types
from pathlib import Path

import pytest

from app.core.config import ConfigFactory
from app.core.vectorstore_settings import (
    VectorstoreTarget,
    describe_vectorstore,
    ensure_vectorstore_shared_across_replicas,
    vectorstore_target,
)

ROOT = Path(__file__).resolve().parents[1]
_ENV_NAMES = ("AF_CHROMA_MODE", "AF_CHROMA_HOST", "AF_CHROMA_PORT", "AF_CHROMA_SSL")
_KEYS = (
    "vectorstore.mode",
    "vectorstore.host",
    "vectorstore.port",
    "vectorstore.ssl",
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    """环境变量会跨用例泄漏——这里逐个删掉，由用例自己按需设置。"""
    for name in _ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def cfg():
    """改配置后原样还原，免得污染同进程里的其他用例。"""
    factory = ConfigFactory()
    saved = {key: factory.get(key) for key in _KEYS}
    yield factory
    for key, value in saved.items():
        factory.set(key, value)


def _set(factory, **values):
    for key, value in values.items():
        factory.set(f"vectorstore.{key}", value)


def _capture_chroma(monkeypatch, indexing):
    """截下 ``_new_chroma`` 的构造参数（不真的建 Chroma）。"""
    built = []

    class FakeStore:
        pass

    def fake_new(**kwargs):
        built.append(kwargs)
        return FakeStore()

    monkeypatch.setattr(indexing, "_new_chroma", fake_new)
    return built


def _patch_remote_client(monkeypatch, indexing):
    """远端客户端换成哨兵对象，避免 import chromadb / 连网。"""
    sentinel = object()
    calls = []

    def fake_client(target):
        calls.append(target)
        return sentinel

    monkeypatch.setattr(indexing, "_remote_client", fake_client)
    return sentinel, calls


class TestTargetResolution:
    def test_default_is_local(self, cfg):
        _set(cfg, mode="local")
        target = vectorstore_target()
        assert target == VectorstoreTarget(mode="local", host="127.0.0.1", port=8000, ssl=False)
        assert target.is_remote is False
        assert describe_vectorstore() == {"mode": "local"}

    def test_http_target_is_described_without_probing(self, cfg):
        _set(cfg, mode="http", host="10.0.0.5", port=8123, ssl=True)
        assert describe_vectorstore() == {
            "mode": "http",
            "host": "10.0.0.5",
            "port": 8123,
            "ssl": True,
        }

    def test_env_wins_over_config(self, cfg, monkeypatch):
        _set(cfg, mode="http", host="10.0.0.5", port=8000, ssl=False)
        monkeypatch.setenv("AF_CHROMA_MODE", "http")
        monkeypatch.setenv("AF_CHROMA_HOST", "chroma.internal")
        monkeypatch.setenv("AF_CHROMA_PORT", "9123")
        monkeypatch.setenv("AF_CHROMA_SSL", "true")

        target = vectorstore_target()

        assert (target.host, target.port, target.ssl) == ("chroma.internal", 9123, True)

    def test_env_can_turn_a_configured_http_back_to_local(self, cfg, monkeypatch):
        _set(cfg, mode="http", host="10.0.0.5", port=8123)
        monkeypatch.setenv("AF_CHROMA_MODE", "local")
        assert vectorstore_target().is_remote is False

    def test_blank_env_falls_back_to_config(self, cfg, monkeypatch):
        _set(cfg, mode="http", host="10.0.0.5", port=8123)
        monkeypatch.setenv("AF_CHROMA_HOST", "   ")
        assert vectorstore_target().host == "10.0.0.5"

    def test_unknown_mode_is_rejected_with_where_to_change_it(self, cfg):
        _set(cfg, mode="remote")
        with pytest.raises(ValueError) as err:
            vectorstore_target()
        message = str(err.value)
        assert "remote" in message
        assert "http" in message
        assert "AF_CHROMA_MODE" in message

    def test_out_of_range_port_is_rejected(self, cfg):
        _set(cfg, mode="http", port=70000)
        with pytest.raises(ValueError) as err:
            vectorstore_target()
        message = str(err.value)
        assert "70000" in message
        assert "65535" in message

    def test_non_numeric_port_is_rejected(self, cfg):
        _set(cfg, mode="http", port="八十")
        with pytest.raises(ValueError) as err:
            vectorstore_target()
        assert "端口" in str(err.value)

    def test_invalid_config_does_not_break_the_status_view(self, cfg):
        """状态接口是唯一会告诉用户「哪一项写错了」的地方，它自己不能 500。"""
        _set(cfg, mode="remote")
        described = describe_vectorstore()
        assert described["mode"] == "invalid"
        assert "remote" in described["error"]


class TestConnectionWiring:
    """``Chroma`` 的两种连接参数必须二选一，不能同时给。"""

    @pytest.fixture(autouse=True)
    def _isolated(self, monkeypatch):
        from app.rag import indexing

        indexing.reset_vectorstore_cache()
        monkeypatch.setattr(indexing, "ensure_directories", lambda: None)
        # **必须是同一个对象**：真实实现按 kb_id 做了 lru_cache，缓存键里的
        # ``id(embedding)`` 才稳定。若每次返回新对象，缓存永远不命中——
        # 于是「缓存键丢掉连接目标」这条变异会被测试自己掩盖（M845 实测）。
        model = object()
        monkeypatch.setattr(indexing, "get_embedding_model", lambda kb_id=None: model)
        yield
        indexing.reset_vectorstore_cache()

    def test_local_mode_uses_the_directory_and_no_client(self, cfg, monkeypatch):
        from app.rag import indexing

        _set(cfg, mode="local")
        built = _capture_chroma(monkeypatch, indexing)

        indexing.get_vectorstore(2)

        assert Path(built[0]["persist_directory"]).name == "vectorstore"
        assert "client" not in built[0]

    def test_http_mode_uses_the_shared_client_and_no_directory(self, cfg, monkeypatch):
        from app.rag import indexing

        _set(cfg, mode="http", host="chroma.internal", port=8123)
        sentinel, calls = _patch_remote_client(monkeypatch, indexing)
        built = _capture_chroma(monkeypatch, indexing)

        indexing.get_vectorstore(2)

        assert built[0]["client"] is sentinel
        assert "persist_directory" not in built[0]
        assert (calls[0].host, calls[0].port) == ("chroma.internal", 8123)

    def test_switching_from_local_to_http_rebuilds_the_client(self, cfg, monkeypatch):
        from app.rag import indexing

        _set(cfg, mode="local")
        built = _capture_chroma(monkeypatch, indexing)
        indexing.get_vectorstore(2)

        monkeypatch.setenv("AF_CHROMA_MODE", "http")
        _patch_remote_client(monkeypatch, indexing)
        indexing.get_vectorstore(2)

        assert len(built) == 2
        assert "persist_directory" in built[0]
        assert "client" in built[1]

    def test_switching_the_remote_host_rebuilds_the_client(self, cfg, monkeypatch):
        from app.rag import indexing

        _set(cfg, mode="http", host="chroma-a", port=8123)
        _patch_remote_client(monkeypatch, indexing)
        built = _capture_chroma(monkeypatch, indexing)
        indexing.get_vectorstore(2)

        _set(cfg, host="chroma-b")
        indexing.get_vectorstore(2)

        assert len(built) == 2

    def test_question_store_uses_the_same_connection(self, cfg, monkeypatch):
        """索引问题若继续写本地目录，多副本下会只剩半套数据。"""
        from app.rag import index_question_store, indexing

        _set(cfg, mode="http", host="chroma.internal", port=8123)
        monkeypatch.setattr(indexing, "_remote_client", lambda target: "shared-client")
        captured = {}

        class FakeChroma:
            def __init__(self, **kwargs):
                captured.update(kwargs)

        fake_module = types.ModuleType("langchain_chroma")
        fake_module.Chroma = FakeChroma
        monkeypatch.setitem(sys.modules, "langchain_chroma", fake_module)

        index_question_store.IndexQuestionVectorStore(1)._store()

        assert captured["client"] == "shared-client"
        assert "persist_directory" not in captured
        assert captured["collection_metadata"] == {"hnsw:space": "cosine"}


class TestRebuildUsesTheSameConnection:
    def test_http_rebuild_passes_the_client_and_reports_the_mode(self, cfg, monkeypatch):
        from app.rag import indexing

        _set(cfg, mode="http", host="chroma.internal", port=8123)
        monkeypatch.setattr(indexing, "ensure_directories", lambda: None)
        monkeypatch.setattr(indexing, "delete_vector_collection", lambda kb_id=None: None)
        monkeypatch.setattr(indexing, "get_embedding_model", lambda kb_id=None: object())
        monkeypatch.setattr(indexing, "collection_name_for", lambda kb_id=None: "kb_1")
        monkeypatch.setattr(indexing, "_remote_client", lambda target: "shared-client")
        captured = {}

        class FakeChroma:
            @classmethod
            def from_documents(cls, **kwargs):
                captured.update(kwargs)
                return None

        fake_module = types.ModuleType("langchain_chroma")
        fake_module.Chroma = FakeChroma
        monkeypatch.setitem(sys.modules, "langchain_chroma", fake_module)

        result = indexing.rebuild_vectorstore(documents=["chunk"], kb_id=1)

        assert captured["client"] == "shared-client"
        assert "persist_directory" not in captured
        assert result["mode"] == "http"
        assert result["persist_directory"] is None


class TestMultiReplicaStartup:
    """多副本 + 本地向量库必须启动即拦下，同第 124 轮的 JWT 密钥口径。"""

    def test_two_replicas_with_a_local_store_fail_fast(self, cfg):
        _set(cfg, mode="local")
        with pytest.raises(RuntimeError) as err:
            ensure_vectorstore_shared_across_replicas(2)
        message = str(err.value)
        assert "AF_CHROMA_MODE=http" in message
        assert "vectorstore" in message

    def test_two_replicas_with_a_shared_store_are_allowed(self, cfg):
        _set(cfg, mode="http", host="chroma.internal", port=8123)
        ensure_vectorstore_shared_across_replicas(2)

    def test_a_single_replica_may_stay_local(self, cfg):
        _set(cfg, mode="local")
        ensure_vectorstore_shared_across_replicas(1)

    def test_startup_calls_the_replica_guard(self):
        """函数测试全绿但启动链路没接 → 守卫等于没写（第 124 轮同款检查）。"""
        source = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
        assert "ensure_vectorstore_shared_across_replicas(replicas)" in source


class TestThePageTellsTheTruth:
    def test_kb_page_reports_the_connection_mode(self):
        html = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
        assert "d.vectorstore" in html
        assert "vs.mode === 'http'" in html
