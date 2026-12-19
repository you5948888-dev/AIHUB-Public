"""knowledge base source type

Revision ID: 0012_kb_source
Revises: 0011_analysis_file_source
Create Date: 2026-11-09

第 211 轮：给 ``knowledge_bases`` 加 ``source``。

参考站知识库列表的「类型」列显示的是**来源类型**（实测四行都是「本地文件」），
我们前端读的 ``k.kb_type`` 后端根本没有，回落成自造的「默认/自建」。

取值 local（本地文件）/ url（网页导入）/ kb（知识库同步），默认 local。

判列存在再 add（同 0003/0005/0007/0008/0009/0010/0011）。
"""

from alembic import op
import sqlalchemy as sa

revision = "0012_kb_source"
down_revision = "0011_analysis_file_source"
branch_labels = None
depends_on = None

_TABLE = "knowledge_bases"
_COLUMN = "source"


def _has_column() -> bool:
    insp = sa.inspect(op.get_bind())
    if _TABLE not in set(insp.get_table_names()):
        return False
    return _COLUMN in {c["name"] for c in insp.get_columns(_TABLE)}


def upgrade() -> None:
    if _has_column():
        return
    with op.batch_alter_table(_TABLE, schema=None) as batch_op:
        batch_op.add_column(sa.Column(_COLUMN, sa.String(length=20), nullable=True, server_default="local"))


def downgrade() -> None:
    if not _has_column():
        return
    with op.batch_alter_table(_TABLE, schema=None) as batch_op:
        batch_op.drop_column(_COLUMN)
