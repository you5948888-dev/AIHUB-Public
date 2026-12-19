"""并发/性能守卫（第 101 轮）。

背景：
- `tests/performance.py` 长期是死代码：文件名不匹配 `test_*`，从未被 pytest 收集；
  且 `from ..core` 让它在单独 collect 时直接 ImportError。
- 交接文档 §8 的并发盲区需要一个**能变红**的判据，而不是再写一句「未验证」。

为什么不用 TestClient 做这条守卫：
第 101 轮实测，TestClient 8 并发 × 4 轮全 200；把 SQLite 的
`check_same_thread` 改成 True 后仍然全 200。HTTP 层看起来「并发没问题」，
但连接池跨线程复用的错误只会在 DatabaseFactory 层露出来。
所以这里直接走生产同款 `DatabaseFactory` / `session_scope`。

判据是**正确性**，不是耗时：
- 32 次并发写入全部成功；
- conversations 行数逐字等于 32（丢失写入即失败）；
- 16 次并发读取全部成功。
不设 p95/吞吐阈值 —— 本机抖动会把性能测试变成假红。
"""

from __future__ import annotations

import os

import pytest

from app.core.database import DatabaseFactory
from app.models import Conversation
from tests.performance import PerformanceTester

WRITERS = 8
WRITES = 32
READERS = 8
READS = 16


@pytest.fixture(scope="module")
def isolated_db(tmp_path_factory):
    """独立临时库；初始化与关闭都走生产同款 DatabaseFactory。"""
    db_path = tmp_path_factory.mktemp("concurrency_db") / "test_concurrency.db"
    old_url = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = f"sqlite:///{db_path.as_posix()}"
    DatabaseFactory.close()
    DatabaseFactory.initialize()
    DatabaseFactory.create_tables()
    try:
        yield DatabaseFactory
    finally:
        DatabaseFactory.close()
        if old_url is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = old_url


class TestConcurrentDatabaseAccess:
    @pytest.fixture(autouse=True)
    def _clean_conversations(self, isolated_db):
        with isolated_db.session_scope() as session:
            session.query(Conversation).delete()
        yield

    def test_concurrent_writes_are_not_lost(self, isolated_db):
        tester = PerformanceTester()

        def write_one():
            with isolated_db.session_scope() as session:
                session.add(Conversation(title="并发写入-判据"))

        result = tester.run_test(
            "8 并发写入",
            write_one,
            num_requests=WRITES,
            concurrency=WRITERS,
        )

        assert result.total_requests == WRITES
        assert result.successful_requests == WRITES, result.to_dict()
        assert result.failed_requests == 0, result.to_dict()
        assert result.error_rate == 0

        with isolated_db.session_scope() as session:
            rows = session.query(Conversation).count()
        assert rows == WRITES, f"并发写入丢失：落库 {rows} 行，预期 {WRITES} 行"

    def test_concurrent_reads_do_not_fail(self, isolated_db):
        with isolated_db.session_scope() as session:
            for i in range(WRITES):
                session.add(Conversation(title=f"并发读取-{i}"))

        tester = PerformanceTester()

        def read_one():
            with isolated_db.session_scope() as session:
                assert session.query(Conversation).count() == WRITES

        result = tester.run_test(
            "8 并发读取",
            read_one,
            num_requests=READS,
            concurrency=READERS,
        )

        assert result.failed_requests == 0, result.to_dict()
        assert result.successful_requests == READS


class TestPerformanceTesterCounting:
    def test_failed_requests_are_counted_not_swallowed(self):
        calls = {"n": 0}

        def flaky():
            calls["n"] += 1
            if calls["n"] % 2 == 0:
                raise RuntimeError("boom")

        result = PerformanceTester().run_test(
            "失败计数",
            flaky,
            num_requests=10,
            concurrency=1,
        )

        assert result.successful_requests == 5
        assert result.failed_requests == 5
        assert result.error_rate == 0.5
