"""analysis file original content

Revision ID: 0016_analysis_file_content
Revises: 0015_training_models
Create Date: 2026-11-09

第 217 轮：``analysis_files`` 补 ``content`` / ``parsed_chars``。
以前上传只登记名字与大小，原件没存 —— 「下载」只能是句提示，解析进度也没有真值。

判列存在再 add（同 0003 起的各条）。
"""

from alembic import op
import sqlalchemy as sa

revision = "0016_analysis_file_content"
down_revision = "0015_training_models"
branch_labels = None
depends_on = None

_TABLE = "analysis_files"
_COLUMNS = ("content", "parsed_chars")


def _have_columns() -> set:
    insp = sa.inspect(op.get_bind())
    if _TABLE not in set(insp.get_table_names()):
        return set()
    return {c["name"] for c in insp.get_columns(_TABLE)}


def upgrade() -> None:
    have = _have_columns()
    with op.batch_alter_table(_TABLE, schema=None) as batch_op:
        if "content" not in have:
            batch_op.add_column(sa.Column("content", sa.Text(), nullable=True))
        if "parsed_chars" not in have:
            batch_op.add_column(sa.Column("parsed_chars", sa.Integer(), nullable=True, server_default="0"))


def downgrade() -> None:
    have = _have_columns()
    with op.batch_alter_table(_TABLE, schema=None) as batch_op:
        for name in _COLUMNS:
            if name in have:
                batch_op.drop_column(name)
