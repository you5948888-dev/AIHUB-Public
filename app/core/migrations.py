"""Alembic 迁移的唯一入口。

为什么需要这一层，而不是让调用方直接摸 ``alembic``：

- **连接串只有一个来源**：``alembic.ini`` 的 ``sqlalchemy.url`` 故意留空，
  这里把 ``resolve_database_url()`` 的结果交给 env.py；
- **旧库要能无损接上**：本项目的库在 Alembic 之前就存在，只有表、没有
  ``alembic_version``。直接 ``upgrade head`` 会撞 "table already exists"，
  所以先补建缺表/缺列，再把版本标记到**基线**（不是 head）——
  这样以后新增的迁移仍会继续执行，不会被一次 stamp 跳过。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect
from sqlalchemy.engine import Engine

from .database import Base, apply_sqlite_pragmas, resolve_database_url, sync_missing_columns
from .file_lock import exclusive_lock
from .logger import get_logger

logger = get_logger(__name__)

_ROOT = Path(__file__).resolve().parents[2]

#: 初始基线的 revision id（``migrations/versions/0001_initial_schema.py``）。
#: 旧库接管时标记到这里，而不是 ``head`` —— 否则将来新增的迁移会被一并跳过。
BASELINE_REVISION = "0001_initial"

_VERSION_TABLE = "alembic_version"


class MigrationError(RuntimeError):
    """迁移无法安全继续（例如旧库结构不完整、未纳管就降级）。"""


def _config(database_url: str) -> Config:
    """构造 Alembic 配置；脚本目录锚定项目根，不依赖当前工作目录。"""
    cfg = Config(str(_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(_ROOT / "migrations"))
    cfg.attributes["database_url"] = database_url
    return cfg


def _engine(database_url: str) -> Engine:
    """迁移用的引擎。

    必须带上 SQLite 的 WAL/busy_timeout（见 ``apply_sqlite_pragmas``）：
    多副本同时启动时迁移是**写**操作，rollback journal 下它会把所有读锁死。
    """
    return apply_sqlite_pragmas(create_engine(database_url), database_url)


def head_revision() -> str:
    """迁移脚本的当前 head。"""
    cfg = _config("sqlite://")
    head = ScriptDirectory.from_config(cfg).get_current_head()
    if head is None:  # pragma: no cover - 空 migrations 目录才可能发生
        raise MigrationError("migrations/versions 里没有任何迁移脚本")
    return head


def current_revision(database_url: Optional[str] = None) -> Optional[str]:
    """数据库当前记录的 revision；未纳管时返回 ``None``。"""
    url = database_url or resolve_database_url()
    engine = _engine(url)
    try:
        with engine.connect() as connection:
            return MigrationContext.configure(connection).get_current_revision()
    finally:
        engine.dispose()


def _adopt_legacy_schema(cfg: Config, database_url: str) -> bool:
    """把「有表、无版本表」的旧库接管到 Alembic 基线。

    Returns:
        是否发生了接管。

    为什么先补表/补列：旧库可能停留在更早的版本。``create_all`` 补缺表，
    ``sync_missing_columns`` 补缺列（与 Alembic 之前 ``create_tables`` 的行为一致）。
    只做「加」不做「删/改类型」——那需要人写迁移，不能猜。
    """
    engine = _engine(database_url)
    try:
        tables = set(inspect(engine).get_table_names())
        if _VERSION_TABLE in tables:
            return False

        present = tables & set(Base.metadata.tables)
        if not present:
            return False

        missing_tables = sorted(set(Base.metadata.tables) - present)
        Base.metadata.create_all(engine)
        added_columns = sync_missing_columns(engine)
        command.stamp(cfg, BASELINE_REVISION)
        logger.warning(
            "检测到旧库（有表、无 %s）：已补建 %d 张缺表、补齐 %d 个缺列，" "并标记基线 %s；随后继续升级到最新版本。",
            _VERSION_TABLE,
            len(missing_tables),
            len(added_columns),
            BASELINE_REVISION,
        )
        return True
    finally:
        engine.dispose()


def _migration_lock_path() -> Path:
    """迁移锁文件的位置（项目根的 ``data/``，不是当前工作目录）。

    多副本同机部署时各进程的工作目录可能不同（容器里是 ``/app``，探针里是临时目录），
    但仓库根是同一份 —— 锁要放在**所有副本都看得见**的地方。
    """
    return _ROOT / "data" / "migrations.lock"


#: 等另一副本跑完迁移的时间上限（秒）。超时后**不硬抢**：迁移没跑完就启动，
#: 会拿到一个结构不全的库。
MIGRATION_LOCK_TIMEOUT_SECONDS = 120.0


def migrations_enabled_on_startup() -> bool:
    """启动时是否自动升级库结构（``AF_RUN_MIGRATIONS``，默认开）。

    文件锁只在**同一台机器 / 同一个共享文件系统**上有效。跨主机多副本时，
    正确做法是让迁移只由一个进程做（CI 里跑 ``scripts/init_db.py``），
    其余副本设 ``AF_RUN_MIGRATIONS=0`` 启动。
    """
    raw = (os.environ.get("AF_RUN_MIGRATIONS") or "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def upgrade_database(database_url: Optional[str] = None, revision: str = "head") -> None:
    """升级数据库到 ``revision``（默认 head），必要时先接管旧库。

    **必须跨进程串行**（第 124 轮实测）：两个副本同时启动会同时跑 Alembic，
    后到的那个把先到的改到一半的库当"旧库"接管，报 "table already exists"
    或直接留下结构不全的库。这里用文件锁把它们排开；
    等不到锁就明确失败，而不是带着坏结构继续启动。
    """
    url = database_url or resolve_database_url()
    if not migrations_enabled_on_startup():
        logger.warning("AF_RUN_MIGRATIONS 已关闭：本进程跳过库结构升级（迁移交给专门的进程或人工执行）")
        return
    with exclusive_lock(_migration_lock_path(), timeout=MIGRATION_LOCK_TIMEOUT_SECONDS):
        cfg = _config(url)
        _adopt_legacy_schema(cfg, url)
        command.upgrade(cfg, revision)
    logger.info("数据库迁移完成：%s（目标 %s）", current_revision(url), revision)


def downgrade_database(revision: str = "-1", database_url: Optional[str] = None) -> None:
    """回滚到 ``revision``（默认上一版）。未纳管的库不允许降级。"""
    url = database_url or resolve_database_url()
    if current_revision(url) is None:
        raise MigrationError(
            f"数据库里没有 {_VERSION_TABLE} 记录（未纳入版本控制），不能降级。" "先执行 upgrade，让旧库接入基线。"
        )
    cfg = _config(url)
    with exclusive_lock(_migration_lock_path(), timeout=MIGRATION_LOCK_TIMEOUT_SECONDS):
        command.downgrade(cfg, revision)
    logger.info("数据库回滚完成：%s（目标 %s）", current_revision(url), revision)
