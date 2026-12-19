"""Alembic 运行环境。

连接串只有一个来源：``resolve_database_url()``（或在调用方显式传入时用
``config.attributes["database_url"]``）。``alembic.ini`` 里的
``sqlalchemy.url`` 刻意留空 —— 否则同一个语义就有了第二处声明。

**不调用 ``fileConfig``**：本项目由 ``LoggerFactory`` 管理日志，
Alembic 的模板默认配置会在每次应用启动时替换 root handler。
"""

from __future__ import annotations

import sys
from pathlib import Path

from alembic import context
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import app.models  # noqa: E402,F401  (必须导入：autogenerate 靠它填充 metadata)
from app.core.database import Base, resolve_database_url  # noqa: E402

config = context.config
target_metadata = Base.metadata


def _database_url() -> str:
    return str(config.attributes.get("database_url") or resolve_database_url())


def run_migrations_offline() -> None:
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(_database_url(), poolclass=NullPool)
    try:
        with engine.connect() as connection:
            context.configure(
                connection=connection,
                target_metadata=target_metadata,
                render_as_batch=True,
            )
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
