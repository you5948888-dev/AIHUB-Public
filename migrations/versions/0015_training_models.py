"""training models registry

Revision ID: 0015_training_models
Revises: 0014_sample_status_vocab
Create Date: 2026-11-09

第 216 轮：新增 ``training_models`` —— 参考站「模型管理」页的「新建模型」是整页表单，
列表 13 列描述一次微调任务。我们**没有训练执行器**，所以只登记配置：
``status`` 恒为 untrained，``progress`` / ``gpu`` / ``eta_seconds`` / ``elapsed_seconds``
恒为空（没有训练发生就不该有这些数）。

建表用 ``checkfirst``：老库可能已由 ``create_all`` 建过同名表。
"""

from alembic import op
import sqlalchemy as sa

revision = "0015_training_models"
down_revision = "0014_sample_status_vocab"
branch_labels = None
depends_on = None

_TABLE = "training_models"


def _has_table() -> bool:
    insp = sa.inspect(op.get_bind())
    return _TABLE in set(insp.get_table_names())


def upgrade() -> None:
    if _has_table():
        return
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("intro", sa.Text(), nullable=True),
        sa.Column("dataset_name", sa.String(length=200), nullable=True),
        sa.Column("base_model", sa.String(length=100), nullable=True),
        sa.Column("method", sa.String(length=50), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=True, server_default="untrained"),
        sa.Column("task_id", sa.String(length=40), nullable=True),
        sa.Column("progress", sa.Integer(), nullable=True),
        sa.Column("gpu", sa.String(length=50), nullable=True),
        sa.Column("eta_seconds", sa.Integer(), nullable=True),
        sa.Column("elapsed_seconds", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_training_models_name", _TABLE, ["name"])
    op.create_index("ix_training_models_task_id", _TABLE, ["task_id"])
    op.create_index("ix_training_models_created_at", _TABLE, ["created_at"])


def downgrade() -> None:
    if not _has_table():
        return
    op.drop_table(_TABLE)
