"""dataset sample source / status / answer time

Revision ID: 0010_sample_source_status
Revises: 0009_kb_index_question_mode
Create Date: 2026-11-07

第 208 轮：给 ``dataset_samples`` 补参考站问答对表的四列：
``source_type``（来源方式）/ ``source_ref``（具体来源）/ ``status``（状态）/
``answer_updated_at``（答案更新时间）。

此前这四列在界面上只能显示「—」。判列存在再 add（同 0003/0005/0007/0008/0009）。
"""

from alembic import op
import sqlalchemy as sa

revision = "0010_sample_source_status"
down_revision = "0009_kb_index_question_mode"
branch_labels = None
depends_on = None

_TABLE = "dataset_samples"
_COLUMNS = ("source_type", "source_ref", "status", "answer_updated_at")


def _have_columns() -> set:
    insp = sa.inspect(op.get_bind())
    if _TABLE not in set(insp.get_table_names()):
        return set()
    return {c["name"] for c in insp.get_columns(_TABLE)}


def upgrade() -> None:
    have = _have_columns()
    with op.batch_alter_table(_TABLE, schema=None) as batch_op:
        if "source_type" not in have:
            batch_op.add_column(sa.Column("source_type", sa.String(length=20), nullable=True, server_default="manual"))
        if "source_ref" not in have:
            batch_op.add_column(sa.Column("source_ref", sa.String(length=200), nullable=True))
        if "status" not in have:
            batch_op.add_column(sa.Column("status", sa.String(length=20), nullable=True, server_default="enabled"))
        if "answer_updated_at" not in have:
            batch_op.add_column(sa.Column("answer_updated_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    have = _have_columns()
    with op.batch_alter_table(_TABLE, schema=None) as batch_op:
        for name in _COLUMNS:
            if name in have:
                batch_op.drop_column(name)
