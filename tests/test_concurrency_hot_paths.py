"""企业级并发热路径守卫（第 122 轮）。

第 122 轮的取证结论（``.iteration-reflection`` 外的探针读数）：

- ``GET /api/conversations`` 在 c1 是 7.13 rps / 139ms，c16 是 12.86 rps / 1221ms；
- 同期一个**不碰数据库、不碰线程池**的 ``GET /api/auth/status``，
  在无压时 P95 76ms，c16 时 P95 **1214ms** —— 与列表请求同涨同落。

两件事合起来只说明一个事实：**事件循环被同步工作占住了**。本轮据此改了三处：

1. 用量台账不再在请求路径上重写整份 JSON（原先 1.2 MB / 67ms 一次）；
2. 233 个「一个 ``await`` 都没有」的路由处理器从 ``async def`` 改成 ``def``，
   由 Starlette 丢进线程池执行（``await`` 一个都没有的 async 函数，唯一作用
   就是把同步工作跑在循环线程上）；
3. SQLite 连接统一开 WAL + busy_timeout（线程池让数据库第一次真的并发）。

这三条都是**行为**而不是数字，所以守卫钉行为，不钉耗时。
"""

from __future__ import annotations

import ast
import json
import sqlite3
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


# ============ 一、用量台账：请求路径上零磁盘 I/O ============


class TestUsageLedgerStaysOffTheRequestPath:
    def _ledger(self, tmp_path, interval: float = 3600.0):
        from app.enterprise.billing import UsageLedger

        return UsageLedger(str(tmp_path), flush_interval=interval)

    def test_recording_a_request_writes_nothing_to_disk(self, tmp_path, monkeypatch):
        """``record()`` 只改内存。

        改之前：每次请求都把 1.2 MB 台账 ``json.dumps(indent=2)`` 后覆盖写盘，
        单次 67ms 且跑在 ``async`` 中间件里 —— 直接吞掉并发。
        """
        import app.enterprise.billing as billing

        ledger = self._ledger(tmp_path)
        writes = []
        monkeypatch.setattr(ledger, "_persist", lambda payload: writes.append(payload))
        for index in range(50):
            ledger.record("/api/conversations/{conversation_id}", 200, float(index))
        assert writes == [], "record() 在请求路径上写盘了"
        assert ledger.get_stats()["total_calls"] == 50, "内存台账没有立刻记上"
        assert not ledger._file.exists(), "没有 flush 就不该有文件"

    def test_flush_persists_once_and_clears_the_dirty_flag(self, tmp_path):
        ledger = self._ledger(tmp_path)
        ledger.record("/api/logs/messages", 200, 1.0)
        ledger.record("/api/logs/messages", 500, 2.0)
        assert ledger.flush() is True
        data = json.loads(ledger._file.read_text(encoding="utf-8"))
        assert len(data["records"]) == 2
        assert data["counters"]["/api/logs/messages"] == {"count": 2, "err_count": 1}
        assert ledger.flush() is False, "没有变更时不该重复写盘（空闲服务零磁盘 I/O）"

    def test_stop_flushes_the_last_interval(self, tmp_path):
        """优雅停机必须补最后一笔：后台线程每 5 秒才写一次。"""
        ledger = self._ledger(tmp_path)
        ledger.record("/api/chat", 200, 3.0)
        ledger.stop()
        data = json.loads(ledger._file.read_text(encoding="utf-8"))
        assert data["counters"]["/api/chat"]["count"] == 1

    def test_a_failed_write_is_retried_instead_of_dropped(self, tmp_path, monkeypatch):
        """落盘失败要留脏标记，下一轮重试 —— 静默丢一笔账单无从对账。"""
        ledger = self._ledger(tmp_path)
        ledger.record("/api/chat", 200, 1.0)
        attempts = []

        def boom(payload):
            attempts.append(payload)
            raise OSError("disk full")

        monkeypatch.setattr(ledger, "_persist", boom)
        assert ledger.flush() is False
        assert ledger._dirty.is_set(), "写失败后没把脏标记放回去，这笔账就永远不落盘了"
        monkeypatch.undo()
        assert ledger.flush() is True
        assert json.loads(ledger._file.read_text(encoding="utf-8"))["counters"]["/api/chat"]["count"] == 1

    def test_a_failed_replace_never_truncates_the_existing_ledger(self, tmp_path, monkeypatch):
        """写一半被强杀不能留下半截 JSON。

        半截 JSON 下次启动读回失败 → 按空台账继续 → 账单静默归零。
        与第 121 轮门 B 变异写入同一个修法：临时文件 + ``os.replace``。
        """
        import app.enterprise.billing as billing

        ledger = self._ledger(tmp_path)
        ledger.record("/api/chat", 200, 1.0)
        ledger.flush()
        before = ledger._file.read_bytes()

        def boom(src, dst):
            raise OSError("被强杀")

        ledger.record("/api/chat", 200, 2.0)
        monkeypatch.setattr(billing.os, "replace", boom)
        assert ledger.flush() is False
        assert ledger._file.read_bytes() == before, "替换失败时原台账被改写了"
        assert not list(tmp_path.glob(".*.tmp")), "临时文件没清掉"

    def test_records_are_capped(self, tmp_path, monkeypatch):
        import app.enterprise.billing as billing

        monkeypatch.setattr(billing, "MAX_RECORDS", 5)
        ledger = self._ledger(tmp_path)
        for index in range(12):
            ledger.record("/api/chat", 200, float(index))
        assert len(ledger.get_usage(limit=100)) == 5
        assert ledger.get_stats()["total_calls"] == 12, "计数是全量的，不该跟着窗口一起截断"


class TestUsageMiddlewareCountersUseRouteTemplates:
    def test_a_path_with_an_id_is_counted_under_the_template(self, tmp_path, monkeypatch):
        """计数键必须是路由模板，不能是原始路径。

        改之前 ``counters`` 长到 **4519** 条：``/api/conversations/42`` 与
        ``/api/conversations/43`` 各算一条，账单表随数据量膨胀，
        而 Prometheus 标签（第 117 轮）早就是模板了 —— 同一个语义两处实现。
        """
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        import app.enterprise.billing as billing

        ledger = billing.UsageLedger(str(tmp_path), flush_interval=3600.0)
        monkeypatch.setattr(billing, "usage_ledger", ledger)

        app = FastAPI()
        app.add_middleware(billing.UsageMiddleware)

        @app.get("/api/things/{thing_id}")
        def read_thing(thing_id: int):
            return {"id": thing_id}

        with TestClient(app) as client:
            assert client.get("/api/things/41").status_code == 200
            assert client.get("/api/things/42").status_code == 200
            assert client.get("/api/nothing/here").status_code == 404

        by_path = ledger.get_stats()["by_path"]
        assert by_path["/api/things/{thing_id}"]["count"] == 2
        assert not [k for k in by_path if k.startswith("/api/things/4")], f"原始路径进了计数键：{list(by_path)}"
        assert by_path["unmatched"]["count"] == 1, "没匹配上路由的请求要记在 unmatched 上"


# ============ 二、async 路由必须真的让出事件循环 ============


class TestNoAsyncHandlerRunsSyncWorkOnTheLoop:
    """一个 ``await`` 都没有的 ``async def`` 路由处理器等于同步阻塞。"""

    def _offenders(self) -> list[str]:
        root = ROOT / "app"
        paths = [*sorted((root / "api").glob("*.py")), root / "main.py"]
        offenders: list[str] = []
        for path in paths:
            text = path.read_text(encoding="utf-8")
            tree = ast.parse(text)
            for node in ast.walk(tree):
                if not isinstance(node, ast.AsyncFunctionDef):
                    continue
                decorators = [
                    d.func.attr
                    for d in node.decorator_list
                    if isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute)
                ]
                if not any(d in ("get", "post", "put", "delete", "patch") for d in decorators):
                    continue
                if "websocket" in decorators:
                    continue
                if any(isinstance(n, ast.Await) for n in ast.walk(node)):
                    continue
                if any(isinstance(n, (ast.Yield, ast.YieldFrom)) for n in ast.walk(node)):
                    continue
                src = ast.get_source_segment(text, node) or ""
                if "StreamingResponse" in src or "EventSourceResponse" in src:
                    continue
                offenders.append(f"{path.relative_to(ROOT)}:{node.lineno} {node.name}")
        return offenders

    def test_every_async_route_handler_awaits_something(self):
        offenders = self._offenders()
        assert not offenders, (
            "这些 async 路由处理器一个 await 都没有 —— 同步工作会跑在事件循环上，"
            f"把并发压成串行；要么改成 def（走线程池），要么真的 await：{offenders}"
        )

    def test_the_scan_really_sees_the_routes(self):
        """反证：扫描器必须能看见路由。

        只验「没有违规」是**空断言**的一种形态 —— 正则/AST 一旦写错，
        零个候选也会让上一条通过（第 39/115 轮同一条教训）。
        """
        root = ROOT / "app"
        text = (root / "api" / "logs_api.py").read_text(encoding="utf-8")
        tree = ast.parse(text)
        found = [
            node.name
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and any(
                isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute) and d.func.attr in ("get", "post")
                for d in node.decorator_list
            )
        ]
        assert {"log_stats", "list_messages"} & set(found), f"扫描器看不见 logs_api 的路由：{found[:5]}"

    def test_the_pages_that_read_html_are_sync_too(self):
        """首页 / 运行时控制台每请求读一份 HTML —— 必须在线程池里读。"""
        text = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
        tree = ast.parse(text)
        pages = {}
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for d in node.decorator_list:
                if (
                    isinstance(d, ast.Call)
                    and isinstance(d.func, ast.Attribute)
                    and d.func.attr == "get"
                    and d.args
                    and isinstance(d.args[0], ast.Constant)
                    and d.args[0].value in ("/", "/runtime")
                ):
                    pages[d.args[0].value] = node
        assert set(pages) == {"/", "/runtime"}
        for route, node in pages.items():
            assert not isinstance(node, ast.AsyncFunctionDef), f"{route} 又变回 async 了：读 HTML 会挡住事件循环"


class TestRetrievalRunsOffTheEventLoop:
    def test_the_sync_recall_is_pushed_to_a_worker_thread(self, monkeypatch):
        """RAG 的召回是同步的（DB + 嵌入 HTTP），不能在事件循环线程上跑。

        第 122 轮实测：c16 时 RAG 问答 P95 **1222ms**，而分页列表只有 152ms ——
        检索这一段的同步调用把整条链（连探针）一起压在循环上。
        """
        import asyncio
        import threading

        from app.api import rag_chat_api

        seen = {}

        def fake_recall(query, top_k=5, kb_id=None, fusion=None):
            seen["thread"] = threading.get_ident()
            return [{"content": "命中", "source": "s.md", "score": 0.9}], "vector"

        monkeypatch.setattr(rag_chat_api, "retrieve_with_mode", fake_recall)
        threads = {}

        async def go():
            threads["loop"] = threading.get_ident()
            return await rag_chat_api.retrieve_with_strategy("问题", 3)

        hits, mode, applied, note = asyncio.run(go())
        assert seen.get("thread") is not None, "召回压根没被调用"
        assert seen["thread"] != threads["loop"], "召回在事件循环线程上跑了（同步 DB / 嵌入 HTTP 会卡住所有请求）"
        assert mode == "vector" and len(hits) == 1


# ============ 三、SQLite 真的能并发 ============


class TestSQLitePragmas:
    def test_only_file_databases_get_pragmas(self):
        from app.core.database import is_file_sqlite

        assert is_file_sqlite("sqlite:///D:/tmp/x.db")
        assert not is_file_sqlite("sqlite:///:memory:")
        assert not is_file_sqlite("sqlite://")
        assert not is_file_sqlite("postgresql://u:p@h/db")

    def test_pragmas_are_what_concurrency_needs(self, tmp_path):
        from app.core.database import SQLITE_BUSY_TIMEOUT_MS, set_sqlite_pragmas

        connection = sqlite3.connect(tmp_path / "pragma.db")
        try:
            set_sqlite_pragmas(connection)
            assert connection.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal", (
                "没开 WAL：一个写事务会把所有读也锁住"
            )
            assert connection.execute("PRAGMA busy_timeout").fetchone()[0] == SQLITE_BUSY_TIMEOUT_MS
            assert connection.execute("PRAGMA synchronous").fetchone()[0] == 1, "WAL 下应为 NORMAL"
        finally:
            connection.close()

    def test_the_factory_engine_really_applies_them(self, tmp_path, monkeypatch):
        """不能只验函数：要验 ``DatabaseFactory`` 建出来的连接**真的**带上了。"""
        from sqlalchemy import text

        from app.core.database import DatabaseFactory

        monkeypatch.setenv("DATABASE_URL", f"sqlite:///{(tmp_path / 'factory.db').as_posix()}")
        DatabaseFactory.close()
        try:
            DatabaseFactory.initialize()
            with DatabaseFactory.get_engine().connect() as connection:
                assert connection.execute(text("PRAGMA journal_mode")).scalar().lower() == "wal"
                assert connection.execute(text("PRAGMA busy_timeout")).scalar() == 30000
        finally:
            DatabaseFactory.close()

    def test_the_pool_size_argument_reaches_sqlite(self, tmp_path):
        """``initialize(pool_size=…)`` 不能只作用于非 SQLite 分支。

        改之前 SQLite 分支根本不传这两个参数：部署里写 ``pool_size=40`` 与
        不写一模一样，而「连接池大小」在 WAL 之后就是并发读的上限。
        """
        from app.core.database import DatabaseFactory

        url = f"sqlite:///{(tmp_path / 'pool.db').as_posix()}"
        DatabaseFactory.close()
        try:
            DatabaseFactory.initialize(url, pool_size=7, max_overflow=3)
            pool = DatabaseFactory.get_engine().pool
            assert pool.size() == 7, f"pool_size 没生效：{pool.size()}"
            assert pool._max_overflow == 3, f"max_overflow 没生效：{pool._max_overflow}"
        finally:
            DatabaseFactory.close()

    def test_a_second_writer_waits_instead_of_failing(self, tmp_path):
        """两个连接同时写：第二个应**等**锁，而不是立刻 ``database is locked``。

        改之前 ``connect_args`` 里只有 ``check_same_thread=False``：
        sqlite3 的默认 timeout 是 5 秒、PRAGMA 也没设，一旦写事务超过这个时间，
        并发写就直接变成 500。这里把锁持有 0.4 秒再放，第二个写必须等到它。
        """
        import threading
        import time

        from app.core.database import set_sqlite_pragmas

        path = tmp_path / "two-writers.db"
        # check_same_thread=False：下面的 Timer 线程要替第一个连接提交。
        first = sqlite3.connect(path, timeout=0.1, check_same_thread=False)
        second = sqlite3.connect(path, timeout=0.1)
        try:
            for connection in (first, second):
                set_sqlite_pragmas(connection)
                connection.execute("CREATE TABLE IF NOT EXISTS t (v INTEGER)")
            first.commit()
            first.execute("BEGIN IMMEDIATE")
            first.execute("INSERT INTO t VALUES (1)")
            timer = threading.Timer(0.4, first.commit)
            timer.start()
            started = time.perf_counter()
            second.execute("BEGIN IMMEDIATE")  # 等锁，不抛错
            elapsed = time.perf_counter() - started
            second.execute("INSERT INTO t VALUES (2)")
            second.commit()
            timer.join()
            assert elapsed >= 0.3, f"第二个写没有等锁（{elapsed:.2f}s），busy_timeout 没生效"
            assert first.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 2
        finally:
            first.close()
            second.close()


# ============ 四、Chroma 客户端按进程复用 ============


class TestVectorStoreClientIsReused:
    """每次检索都新建 Chroma 客户端的代价被实测出来了（第 122 轮）。

    构造一次 ~22ms（pydantic-settings 重读 .env + 打开集合），检索一次 ~9ms；
    8 路并发下构造涨到 160ms（纯 CPU，被 GIL 串行），RPS 因此钉在 ~15，
    连不碰数据库的纯异步探针也被拖到 617ms。所以缓存的是**客户端对象**，
    不是「查一次」的结果——数据是活的，客户端可以复用。
    """

    @pytest.fixture(autouse=True)
    def _fresh_cache(self):
        from app.rag import indexing

        indexing.reset_vectorstore_cache()
        yield
        indexing.reset_vectorstore_cache()

    def _patch(self, monkeypatch, indexing, model_name="m1", delay=0.0, built=None):
        built = built if built is not None else []

        class FakeChroma:
            def __init__(self, persist_directory=None, embedding_function=None, collection_name=None):
                if delay:
                    import time

                    time.sleep(delay)
                self.collection_name = collection_name
                self.model = embedding_function
                self.deleted = False
                built.append(self)

            def delete_collection(self):
                self.deleted = True

        # 第 126 轮起 Chroma 改为按需导入，构造收口到 _new_chroma（见文件顶部说明）
        monkeypatch.setattr(indexing, "_new_chroma", lambda **kwargs: FakeChroma(**kwargs))
        monkeypatch.setattr(indexing, "ensure_directories", lambda: None)

        models = {}

        def fake_model(kb_id=None):
            key = (kb_id, model_name)
            if key not in models:
                models[key] = object()
            return models[key]

        monkeypatch.setattr(indexing, "get_embedding_model", fake_model)
        return built

    def test_one_client_is_built_per_collection(self, monkeypatch):
        from app.rag import indexing

        built = self._patch(monkeypatch, indexing)
        first = indexing.get_vectorstore(2)
        second = indexing.get_vectorstore(2)
        assert first is second, "同一个知识库两次取到了不同的客户端（等于每次检索都重新开库）"
        assert len(built) == 1, f"构造了 {len(built)} 次，应当只构造一次"

    def test_different_knowledge_bases_get_different_clients(self, monkeypatch):
        from app.rag import indexing

        built = self._patch(monkeypatch, indexing)
        a = indexing.get_vectorstore(2)
        b = indexing.get_vectorstore(3)
        assert a is not b
        assert {c.collection_name for c in built} == {"aihub_kb_2", "aihub_kb_3"}

    def test_a_new_embedding_model_forces_a_new_client(self, monkeypatch):
        """换向量模型后必须换客户端：旧客户端的 embedding 会给出错误维度的向量。"""
        from app.rag import indexing

        built: list = []
        self._patch(monkeypatch, indexing, model_name="m1", built=built)
        first = indexing.get_vectorstore(2)
        self._patch(monkeypatch, indexing, model_name="m2", built=built)
        second = indexing.get_vectorstore(2)
        assert first is not second, "换了向量模型却复用了旧客户端"
        assert len(built) == 2

    def test_switching_models_does_not_grow_without_bound(self, monkeypatch):
        from app.rag import indexing

        self._patch(monkeypatch, indexing, model_name="m1")
        indexing.get_vectorstore(2)
        self._patch(monkeypatch, indexing, model_name="m2")
        indexing.get_vectorstore(2)
        assert len(indexing._VECTORSTORE_CACHE) == 1, "同一个集合留下了多个模型的客户端，缓存会无界增长"

    def test_deleting_the_collection_drops_the_cached_client(self, monkeypatch):
        from app.rag import indexing

        built = self._patch(monkeypatch, indexing)
        stale = indexing.get_vectorstore(2)
        indexing.delete_vector_collection(2)
        assert stale.deleted, "没有真的删集合"
        fresh = indexing.get_vectorstore(2)
        assert fresh is not stale, "删了集合仍复用旧客户端（它握着一个已删除的 collection）"
        assert len(built) == 2

    def test_concurrent_cold_start_builds_only_one_client(self, monkeypatch):
        """并发冷启动不能各建一个：8 条线程同时首次检索只应开一次库。"""
        import threading

        from app.rag import indexing

        built = self._patch(monkeypatch, indexing, delay=0.05)
        barrier = threading.Barrier(8)
        results = []

        def worker():
            barrier.wait()
            results.append(indexing.get_vectorstore(2))

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert len(built) == 1, f"并发冷启动构造了 {len(built)} 个客户端"
        assert len({id(r) for r in results}) == 1


# ============ 五、异步 HTTP 客户端按事件循环复用 ============


class TestAsyncClientIsReused:
    """``httpx.AsyncClient()`` 构造一次 ~30ms（实测，其中 ~8ms 是建 SSL 上下文）。

    请求路径上每请求新建 = 每个请求多 30ms 纯 CPU。第 122 轮实测：
    RAG c1 只有 13 rps / 77ms，改完复用后 c1 43 rps / 23ms、c16 71 rps / 221ms。
    守卫钉三件事：**同一个循环复用同一个对象**、**换了循环必须重建**、
    **借出不等于关闭**。
    """

    @pytest.fixture(autouse=True)
    def _fresh(self):
        import asyncio

        from app.core import http_client

        asyncio.run(http_client.aclose_shared_async_client())
        yield
        asyncio.run(http_client.aclose_shared_async_client())

    def test_the_same_loop_reuses_one_client(self):
        import asyncio

        from app.core import http_client

        async def go():
            async with http_client.borrow_async_client() as a:
                async with http_client.borrow_async_client() as b:
                    return a, b

        a, b = asyncio.run(go())
        assert a is b, "同一次请求里两次借到了不同的客户端"
        assert not a.is_closed

    def test_borrowing_never_closes_the_client(self):
        """退出 ``async with`` 只结束作用域——关掉就等于下个请求重新付 30ms。"""
        import asyncio

        from app.core import http_client

        async def go():
            async with http_client.borrow_async_client() as client:
                pass
            async with http_client.borrow_async_client() as again:
                return client, again

        first, again = asyncio.run(go())
        assert first is again
        assert not again.is_closed

    def test_a_new_event_loop_gets_a_new_client(self):
        """测试里每个 TestClient 一个循环；跨循环复用会报 Event loop is closed。"""
        import asyncio

        from app.core import http_client

        async def take():
            async with http_client.borrow_async_client() as client:
                return client

        first = asyncio.run(take())
        second = asyncio.run(take())
        assert first is not second
        assert not second.is_closed

    def test_shutdown_closes_the_shared_client(self):
        import asyncio

        from app.core import http_client

        async def go():
            async with http_client.borrow_async_client() as client:
                await http_client.aclose_shared_async_client()
                return client

        client = asyncio.run(go())
        assert client.is_closed, "关闭时没有收掉共享客户端（连接池泄漏到进程退出）"

    def test_timeouts_are_given_per_request_not_shared(self):
        """超时必须由调用点给：探测 15s、生成 300s，做成共享属性会互相污染。"""
        import ast
        from pathlib import Path

        offenders = []
        for path in sorted(Path("app").rglob("*.py")):
            text = path.read_text(encoding="utf-8")
            if "borrow_async_client() as client" not in text:
                continue
            for node in ast.walk(ast.parse(text)):
                if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                    continue
                if node.func.attr not in {"get", "post", "put", "delete", "request", "stream"}:
                    continue
                owner = node.func.value
                if not isinstance(owner, ast.Name) or owner.id != "client":
                    continue
                if not any(kw.arg == "timeout" for kw in node.keywords):
                    offenders.append(f"{path}:{node.lineno} client.{node.func.attr}(...)")
        separator = chr(10)
        assert not offenders, "借出的共享客户端上有请求没给超时：" + separator + separator.join(offenders)


# ============ 六、诊断接口的阻塞工作离开事件循环 ============


class TestEmbeddingDiagnosticsStayOffTheEventLoop:
    """``GET /api/knowledge-base/embedding-status`` 曾把整个服务按停 34 秒（第 126 轮）。

    取证：登录后打开知识库页，该接口在 16:16:27 进入，16:17:01 才打出
    「向量模型: 远程 …」，期间同进程的 ``GET /`` 与三次 ``GET /health``
    全部排队到 16:17:04 才被处理——一个**排障用的**诊断接口，自己成了故障源。

    根因有两层：
    1. 处理器在事件循环上 ``from ..rag import indexing``，该模块当时在顶层
       导入 torch / chromadb / pdfplumber（冷盘实测 34s）；
    2. ``check_dimension_consistency`` 同步跑在处理器里，没人给它上限。
    修法：重依赖改为按需导入；整个检查丢进线程池并设超时。
    """

    def _patch_settings(self, monkeypatch):
        from app.core import provider_settings

        monkeypatch.setattr(
            provider_settings,
            "embed_settings",
            lambda *a, **k: {"provider": "company_internal", "available": False, "base": "", "key": "", "model": ""},
        )

    def test_the_dimension_check_does_not_block_the_event_loop(self, monkeypatch):
        """把检查换成慢任务后，同一循环里的心跳必须照常按时跳。"""
        import asyncio
        import time

        from app.api import knowledge_base_api as kb_api
        from app.rag import indexing

        self._patch_settings(monkeypatch)

        def slow_check(kb_id=None):  # noqa: ARG001
            time.sleep(0.5)
            return {"stored": None, "current": None, "consistent": True, "count": 0, "hint": ""}

        monkeypatch.setattr(indexing, "check_dimension_consistency", slow_check)

        async def go():
            async def heartbeat():
                started = time.perf_counter()
                await asyncio.sleep(0.05)
                return time.perf_counter() - started

            return await asyncio.gather(heartbeat(), kb_api.embedding_status(probe=False, kb_id=None))

        beat, payload = asyncio.run(go())
        assert beat < 0.2, f"维度检查把事件循环按住了 {beat:.2f}s（应在线程里跑）"
        assert payload["data"]["dimension_check"]["checked"] is True

    def test_a_slow_check_returns_an_honest_not_checked_result(self, monkeypatch):
        """超时不能假装「一致」：显式 checked=False，且不把未知的本地模型说成缺失。"""
        import asyncio
        import time

        from app.api import knowledge_base_api as kb_api
        from app.rag import indexing

        self._patch_settings(monkeypatch)
        monkeypatch.setattr(kb_api, "EMBEDDING_INSPECT_TIMEOUT", 0.2)
        monkeypatch.setattr(
            indexing,
            "check_dimension_consistency",
            lambda kb_id=None: time.sleep(0.6) or {"consistent": True, "hint": ""},  # noqa: ARG005
        )

        async def go():
            started = time.perf_counter()
            payload = await kb_api.embedding_status(probe=False, kb_id=None)
            return time.perf_counter() - started, payload

        elapsed, payload = asyncio.run(go())
        data = payload["data"]
        assert elapsed < 0.5, f"超时上限没生效，接口等了 {elapsed:.2f}s"
        assert data["dimension_check"]["checked"] is False
        assert "超时" in data["dimension_check"]["hint"]
        assert data["local"] == {"model_dir": None, "exists": None}, "未知的本地模型状态被说成了别的结论"

    def test_rebuilding_the_vectorstore_resolves_chroma_within_the_function(self, monkeypatch):
        """重依赖搬进函数后，重建路径必须自己取到 ``Chroma``。

        第 126 轮实测的回归：顶层 ``from langchain_chroma import Chroma`` 删掉后，
        ``rebuild_vectorstore()`` 里的 ``Chroma.from_documents`` 变成 ``NameError``
        —— ``python -m app.rag.indexing``（全量重建兜底口）会直接退出。
        """
        import sys
        import types

        from app.rag import indexing

        calls = {}

        class FakeChroma:
            @classmethod
            def from_documents(cls, documents, embedding, persist_directory, collection_name):
                calls["documents"] = list(documents)
                calls["collection"] = collection_name
                return {"ok": True}

        fake = types.ModuleType("langchain_chroma")
        fake.Chroma = FakeChroma
        monkeypatch.setitem(sys.modules, "langchain_chroma", fake)
        monkeypatch.setattr(indexing, "ensure_directories", lambda: None)
        monkeypatch.setattr(indexing, "delete_vector_collection", lambda kb_id=None: None)
        monkeypatch.setattr(indexing, "get_embedding_model", lambda kb_id=None: object())
        monkeypatch.setattr(indexing, "collection_name_for", lambda kb_id=None: "kb_1")

        result = indexing.rebuild_vectorstore(documents=["chunk"], kb_id=1)
        assert result["document_count"] == 1
        assert calls == {"documents": ["chunk"], "collection": "kb_1"}

    def test_importing_the_indexing_module_does_not_pull_heavy_runtimes(self):
        """导入向量入库模块不该顺带拉起 torch / chromadb / pdfplumber。

        它们只被入库/检索真正用到时才需要；放在模块顶层，任何一次
        ``from app.rag import indexing`` 都要付这份钱。
        """
        import json
        import os
        import subprocess
        import sys

        heavy_names = (
            "torch",
            "chromadb",
            "transformers",
            "pdfplumber",
            "langchain_chroma",
            "langchain_text_splitters",
        )
        code = (
            "import json, sys\n"
            "import app.rag.indexing\n"
            f"heavy = [m for m in {heavy_names!r} if m in sys.modules]\n"
            "print(json.dumps(heavy))\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", code],
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=180,
            env={**os.environ, "PYTHONUTF8": "1"},
        )
        assert result.returncode == 0, result.stderr[-2000:]
        heavy = json.loads(result.stdout.strip().splitlines()[-1])
        assert heavy == [], f"导入 app.rag.indexing 时拉起了重依赖：{heavy}"
