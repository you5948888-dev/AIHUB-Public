"""audit log persistence

Revision ID: 0002_audit_logs
Revises: 0001_initial
Create Date: 2026-10-25

第 121 轮 W25：审计记录从进程内存搬到 ``audit_logs`` 表。

**为什么先判表存在**：旧库接管路径 ``_adopt_legacy_schema`` 会先按模型
``Base.metadata.create_all`` 把缺表建出来，再 stamp 到 ``0001_initial``，
然后继续 ``upgrade head`` —— 本迁移会在那次运行里被调用。此时表/索引已经
按模型建好了，直接 ``create_table`` 会撞 "table audit_logs already exists"。
降级同理：表被手工删过时，直接 drop 也会失败。
"""

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = "0002_audit_logs"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def _has_audit_logs() -> bool:
    return "audit_logs" in set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    if _has_audit_logs():
        return

    op.create_table(
        "audit_logs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("timestamp", sa.Float(), nullable=False),
        sa.Column("action", sa.String(length=50), nullable=False),
        sa.Column("level", sa.String(length=20), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=True),
        sa.Column("resource_type", sa.String(length=50), nullable=True),
        sa.Column("resource_id", sa.String(length=64), nullable=True),
        sa.Column("details_json", sa.Text(), nullable=True),
        sa.Column("ip_address", sa.String(length=64), nullable=True),
        sa.Column("user_agent", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("audit_logs", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_audit_logs_action"), ["action"], unique=False)
        batch_op.create_index(batch_op.f("ix_audit_logs_level"), ["level"], unique=False)
        batch_op.create_index(batch_op.f("ix_audit_logs_status"), ["status"], unique=False)
        batch_op.create_index(batch_op.f("ix_audit_logs_timestamp"), ["timestamp"], unique=False)
        batch_op.create_index(batch_op.f("ix_audit_logs_user_id"), ["user_id"], unique=False)


def downgrade() -> None:
    if not _has_audit_logs():
        return

    with op.batch_alter_table("audit_logs", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_audit_logs_user_id"))
        batch_op.drop_index(batch_op.f("ix_audit_logs_timestamp"))
        batch_op.drop_index(batch_op.f("ix_audit_logs_status"))
        batch_op.drop_index(batch_op.f("ix_audit_logs_level"))
        batch_op.drop_index(batch_op.f("ix_audit_logs_action"))

    op.drop_table("audit_logs")
