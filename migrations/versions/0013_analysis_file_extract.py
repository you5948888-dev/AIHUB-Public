"""analysis file extract fields

Revision ID: 0013_analysis_file_extract
Revises: 0012_kb_source
Create Date: 2026-11-09

第 212 轮：给 ``analysis_files`` 补参考站「编辑」弹窗里的三个抽取字段
``events``（相关事件）/ ``persons``（人物）/ ``organizations``（组织）。
摘要 ``summary`` 早在表里。

判列存在再 add（同 0003/0005/0007/0008/0009/0010/0011/0012）。
"""

from alembic import op
import sqlalchemy as sa

revision = "0013_analysis_file_extract"
down_revision = "0012_kb_source"
branch_labels = None
depends_on = None

_TABLE = "analysis_files"
_COLUMNS = ("events", "persons", "organizations")


def _have_columns() -> set:
    insp = sa.inspect(op.get_bind())
    if _TABLE not in set(insp.get_table_names()):
        return set()
    return {c["name"] for c in insp.get_columns(_TABLE)}


def upgrade() -> None:
    have = _have_columns()
    with op.batch_alter_table(_TABLE, schema=None) as batch_op:
        for name in _COLUMNS:
            if name not in have:
                batch_op.add_column(sa.Column(name, sa.String(length=500), nullable=True))


def downgrade() -> None:
    have = _have_columns()
    with op.batch_alter_table(_TABLE, schema=None) as batch_op:
        for name in _COLUMNS:
            if name in have:
                batch_op.drop_column(name)
