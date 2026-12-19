"""ingest task queue

Revision ID: 0004_ingest_tasks
Revises: 0003_agent_run_owner
Create Date: 2026-10-29

第 149 轮：入库从「HTTP 请求里的 BackgroundTasks」改成**持久化队列 + 独立 worker**。

``BackgroundTasks`` 只活在当前进程的内存里：进程重启、容器滚动、或 API 与
worker 分开部署时，任务凭空消失，而文档状态永远停在 ``processing``——
界面上没有任何入口能看出「它不会再动了」。这张表把任务本身落盘，
领取、进度、心跳、重试次数与失败原因都有据可查。

**为什么先判表存在**：旧库接管路径会先按模型 ``create_all`` 补齐缺表，
再 stamp 到基线并继续 ``upgrade head``；本迁移届时面对的表已经建好，
直接 ``create_table`` 会撞 "table already exists"。降级同理。
"""

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = "0004_ingest_tasks"
down_revision = "0003_agent_run_owner"
branch_labels = None
depends_on = None

_TABLE = "ingest_tasks"


def _has_table() -> bool:
    return _TABLE in set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    if _has_table():
        return

    op.create_table(
        _TABLE,
        sa.Column("id", sa.String(length=32), primary_key=True),
        sa.Column("document_id", sa.Integer(), nullable=False),
        sa.Column("knowledge_base_id", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="queued"),
        sa.Column("progress", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("step_message", sa.String(length=255), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="3"),
        sa.Column("worker_id", sa.String(length=120), nullable=True),
        sa.Column("chunk_size", sa.Integer(), nullable=True),
        sa.Column("chunk_overlap", sa.Integer(), nullable=True),
        sa.Column("strategy", sa.String(length=30), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_ingest_tasks_document_id", _TABLE, ["document_id"])
    op.create_index("ix_ingest_tasks_knowledge_base_id", _TABLE, ["knowledge_base_id"])
    op.create_index("ix_ingest_tasks_status", _TABLE, ["status"])
    op.create_index("ix_ingest_tasks_created_at", _TABLE, ["created_at"])


def downgrade() -> None:
    if not _has_table():
        return
    op.drop_table(_TABLE)
