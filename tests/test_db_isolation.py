"""第 114 轮 W24：数据库单例不许跨用例串味。

**取证**（本轮实测）：

    pytest tests/test_agent_tools.py tests/test_permissions.py

→ 4 条鉴权用例红（期望 403 实得 401，日志写「拒绝已停用/不存在账号的请求」），
而这两个文件**各自单跑都绿**；HEAD（第 113 轮提交 ``0645822``）上同样红 ——
与本轮的 W1/W2/W10 改动无关，是一条一直在的测试隔离缺陷。

根因：``DatabaseFactory`` 是进程级单例，``initialize()`` 里有
``if cls._initialized: return``。先跑完的模块把工厂指向了自己的临时库
（module 级 fixture 退出时只还原 ``DATABASE_URL``，关不掉那个引擎），
后一个模块新建 app 时 ``initialize()`` **静默 no-op**，
请求于是打到那个**已经被删掉的临时库** —— 账号查不到 → 401，
失败信息指向一段完全无辜的鉴权代码。

全量跑一直是绿的，靠的是**字母序的运气**（中间某个模块恰好关过一次工厂）。
「测试结果取决于跑过谁」和第 29 轮给 ``CacheFactory`` 加清理时治的是同一条病。
"""

from __future__ import annotations

import ast
import os
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from app.core.database import DatabaseFactory, resolve_database_url
from tests.conftest import _reset_stale_database

ROOT = Path(__file__).resolve().parents[1]
# 读取目标写成**仓库根起算的字面路径**（`tests/`、`scripts/` 里的守卫都这么写）：
# `check_guard_targets_exist.py` 把 `.parent` / `.resolve()` 归一到仓库根，
# 写成 `Path(__file__).resolve().parent / "conftest.py"` 会被算成「读根目录下的
# conftest.py」→ 报一条根本不存在的假缺失。
CONFTEST = ROOT / "tests" / "conftest.py"


@pytest.fixture
def clean_factory_state():
    """把工厂与 ``DATABASE_URL`` 原样还回去 —— 本文件的用例专门会弄脏它们。"""
    saved = (DatabaseFactory._engine, DatabaseFactory._session_factory, DatabaseFactory._initialized)
    saved_env = os.environ.get("DATABASE_URL")
    try:
        yield
    finally:
        DatabaseFactory._engine, DatabaseFactory._session_factory, DatabaseFactory._initialized = saved
        if saved_env is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = saved_env


def _point_factory_at(tmp_path, name: str, table: str = "leak_probe"):
    """建一个真能连上的临时库，并把工厂指过去（模拟「上一个模块留下的状态」）。"""
    db = tmp_path / name
    engine = create_engine(f"sqlite:///{db.as_posix()}")
    with engine.begin() as conn:
        conn.execute(text(f"CREATE TABLE {table} (v INTEGER)"))
        conn.execute(text(f"INSERT INTO {table} VALUES (1)"))
    DatabaseFactory._engine = engine
    DatabaseFactory._session_factory = None
    DatabaseFactory._initialized = True
    return db


class TestResetJudgement:
    """判据两侧：不一致要关（敏感性），一致不许关（特异性）。"""

    def test_a_factory_pointing_elsewhere_is_closed(self, tmp_path, monkeypatch, clean_factory_state):
        stale = _point_factory_at(tmp_path, "stale_a.db")
        monkeypatch.setenv("DATABASE_URL", f"sqlite:///{(tmp_path / 'wanted_b.db').as_posix()}")
        assert _reset_stale_database() is True, "工厂指向别处却没被判成陈旧（串味会复发）"
        assert DatabaseFactory._initialized is False
        assert stale.exists()

    def test_a_matching_factory_is_left_alone(self, tmp_path, monkeypatch, clean_factory_state):
        db = _point_factory_at(tmp_path, "same_a.db")
        monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db.as_posix()}")
        assert _reset_stale_database() is False, "指向正确的库被关掉 = 同模块共享的库也没了"
        assert DatabaseFactory._initialized is True

    def test_an_uninitialized_factory_is_not_touched(self, monkeypatch, clean_factory_state):
        DatabaseFactory._engine = None
        DatabaseFactory._initialized = False
        assert _reset_stale_database() is False, "没初始化过也去 close —— 会把「没连」报成「清过」"


class TestLeakEndToEnd:
    """把取证的那条链路在进程内复现一遍：残留库被清掉后，重新解析才真的生效。"""

    def test_next_module_resolves_the_current_url(self, tmp_path, monkeypatch, clean_factory_state):
        _point_factory_at(tmp_path, "module_a.db")
        url_b = f"sqlite:///{(tmp_path / 'module_b.db').as_posix()}"
        monkeypatch.setenv("DATABASE_URL", url_b)

        # 复现缺陷：不清就直接 initialize()，闸门会 no-op，工厂仍指向 A
        DatabaseFactory.initialize()
        assert str(DatabaseFactory._engine.url) != resolve_database_url(), "复现失败：本不该连着旧库"

        # 清理之后再走同一条路径，才会连到当前 env 指向的库
        _reset_stale_database()
        DatabaseFactory.initialize()
        try:
            assert str(DatabaseFactory._engine.url) == resolve_database_url()
            with DatabaseFactory.get_session() as session:
                # B 库是新建的空库：上一模块那张表在这里不存在
                assert session.execute(text("SELECT name FROM sqlite_master WHERE type='table'")).fetchall() == []
        finally:
            DatabaseFactory.close()


class TestConftestWiring:
    """清理必须挂在 autouse fixture 上，而不是只存在于某个用例里。"""

    def _fixture_nodes(self):
        tree = ast.parse(CONFTEST.read_text(encoding="utf-8"))
        return {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}

    def test_autouse_fixture_calls_the_reset_on_both_sides(self):
        fn = self._fixture_nodes().get("_database_url_does_not_leak")
        assert fn is not None, "conftest 里没有了这个 autouse fixture —— 串味缺陷会随测试顺序回来"
        src = ast.unparse(fn)
        assert "@pytest.fixture(autouse=True)" in ast.unparse(
            ast.parse(CONFTEST.read_text(encoding="utf-8"))
        ), "fixture 不再是 autouse，等于没挂上"
        assert src.count("_reset_stale_database()") == 2, "前后两次清理只剩一次（用例内弄脏的状态没人还原）"
