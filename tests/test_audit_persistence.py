"""W25 守卫：审计日志真的落库，且落库失败不许拖垮业务（第 121 轮）。

第 115 轮把「审计只在进程内存、重启即空」写进了界面措辞；本轮把它接进
``audit_logs`` 表。这组用例只钉四件**可观测**的事：

1. **重启等价**：清掉内存窗口后，记录仍能从库里查出来（这是「持久化」的全部意义）；
2. **保留上限**：库按时间只留最新 ``max_logs`` 条，最旧的是被裁掉而不是被静默留着；
3. **失败降级**：写库抛异常时 ``log()`` 不抛、条目留在内存、``persist_failures`` 计数；
4. **统计读库**：内存计数清零后，``get_stats()`` 仍能报出库里的总数/错误数/分组。

第 5 条是反向兜底：库被关掉时查询与统计退回内存窗口，审计页不该整页报错。
"""

import copy

import pytest

from app.enterprise.audit import AuditAction, AuditLevel, audit_logger


@pytest.fixture
def audit_db(tmp_path, monkeypatch):
    """一次性库 + 干净的内存窗口；用例结束后把单例状态原样还回去。"""
    from app.core.database import DatabaseFactory
    from app.core.migrations import upgrade_database

    url = f"sqlite:///{(tmp_path / 'audit.db').as_posix()}"
    upgrade_database(url)

    DatabaseFactory.close()
    monkeypatch.setenv("DATABASE_URL", url)
    DatabaseFactory.initialize(url)

    saved_logs = list(audit_logger.logs)
    saved_stats = copy.deepcopy(audit_logger.stats)
    saved_max_logs = audit_logger.max_logs
    saved_prune_every = audit_logger._prune_every
    saved_writes = audit_logger._writes_since_prune

    audit_logger.logs.clear()
    audit_logger.stats = {
        "total": 0,
        "by_action": {},
        "by_level": {},
        "errors": 0,
        "persist_failures": 0,
    }
    audit_logger._writes_since_prune = 0

    yield url

    DatabaseFactory.close()
    audit_logger.logs[:] = saved_logs
    audit_logger.stats = saved_stats
    audit_logger.max_logs = saved_max_logs
    audit_logger._prune_every = saved_prune_every
    audit_logger._writes_since_prune = saved_writes


def test_a_record_survives_a_process_restart(audit_db):
    """清掉内存窗口等价于一次重启：记录必须还在库里。"""
    entry_id = audit_logger.log(
        AuditAction.USER_LOGIN,
        user_id="u-42",
        details={"note": "重启后还要看得到"},
        status="success",
    )

    # 模拟重启：进程内窗口与内存计数都归零，只有库还留着。
    audit_logger.logs.clear()
    audit_logger.stats["total"] = 0

    rows = audit_logger.get_logs(action=AuditAction.USER_LOGIN)
    assert [r["id"] for r in rows] == [entry_id]
    assert rows[0]["details"] == {"note": "重启后还要看得到"}
    assert rows[0]["action"] == "user.login"


def test_retention_keeps_only_the_newest_records(audit_db):
    """上限是硬约束：超出后最旧的记录被裁掉，最新的一条不丢。"""
    audit_logger.max_logs = 3
    audit_logger._prune_every = 1  # 每条写完都裁，测的是裁剪逻辑本身

    for index in range(5):
        audit_logger.log(AuditAction.USER_UPDATE, user_id=f"u-{index}")

    rows = audit_logger.get_logs(limit=10)
    assert len(rows) == 3, f"库没有按上限裁剪：留下 {len(rows)} 条"
    assert [r["user_id"] for r in rows] == ["u-4", "u-3", "u-2"]
    assert audit_logger.get_stats()["total"] == 3, "统计把已裁掉的记录还算进去了"


def test_a_write_failure_degrades_and_does_not_raise(audit_db, monkeypatch):
    """审计是旁路：写库炸了只留 warning + 计数，登录/删除不能跟着失败。"""
    from app.core.database import DatabaseFactory

    def boom():
        raise RuntimeError("database is down")

    monkeypatch.setattr(DatabaseFactory, "session_scope", boom)

    entry_id = audit_logger.log(AuditAction.USER_DELETE, user_id="u-9", status="error")

    assert entry_id, "写库失败时连内存里的 id 都没返回"
    assert audit_logger.stats["persist_failures"] == 1
    assert [r.id for r in audit_logger.logs] == [entry_id], "降级后连内存窗口都没留"


def test_stats_are_aggregated_from_the_database(audit_db):
    """内存计数清零后，统计仍要报出库里的真实总数/错误数/分组。"""
    audit_logger.log(AuditAction.USER_LOGIN, user_id="u-1")
    audit_logger.log(AuditAction.USER_LOGIN, user_id="u-2")
    audit_logger.log(AuditAction.USER_DELETE, user_id="u-3", status="error", level=AuditLevel.WARNING)

    audit_logger.stats["total"] = 0
    audit_logger.stats["errors"] = 0
    audit_logger.stats["by_action"] = {}
    audit_logger.stats["by_level"] = {}

    stats = audit_logger.get_stats()
    assert stats["source"] == "database"
    assert stats["total"] == 3
    assert stats["errors"] == 1
    assert stats["by_action"] == {"user.login": 2, "user.delete": 1}
    assert stats["by_level"] == {"info": 2, "warning": 1}


def test_queries_fall_back_to_memory_when_the_database_is_closed(audit_db):
    """库关掉时审计页仍能看本进程记录（读库失败 = 退回内存，不是整页崩）。"""
    from app.core.database import DatabaseFactory

    audit_logger.log(AuditAction.CONVERSATION_DELETE, user_id="u-7")
    DatabaseFactory.close()

    rows = audit_logger.get_logs()
    assert [r["user_id"] for r in rows] == ["u-7"]
    assert audit_logger.get_stats()["source"] == "memory"
