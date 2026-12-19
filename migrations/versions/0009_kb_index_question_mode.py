"""knowledge base index question mode

Revision ID: 0009_kb_index_question_mode
Revises: 0008_analysis_task_name
Create Date: 2026-11-07

第 207 轮：给 ``knowledge_bases`` 加 ``index_question_mode``。

参考站「创建知识库 → 高级设置」里有一组「生成段落索引问题」，两档：
全文摘要 / 分段摘要。存成三值枚举（none / full / segment），默认 none。

判列存在再 add（同 0003/0005/0007/0008）。
"""

from alembic import op
import sqlalchemy as sa

revision = "0009_kb_index_question_mode"
down_revision = "0008_analysis_task_name"
branch_labels = None
depends_on = None

_TABLE = "knowledge_bases"
_COLUMN = "index_question_mode"


def _has_column() -> bool:
    insp = sa.inspect(op.get_bind())
    if _TABLE not in set(insp.get_table_names()):
        return False
    return _COLUMN in {c["name"] for c in insp.get_columns(_TABLE)}


def upgrade() -> None:
    if _has_column():
        return
    with op.batch_alter_table(_TABLE, schema=None) as batch_op:
        batch_op.add_column(sa.Column(_COLUMN, sa.String(length=20), nullable=True, server_default="none"))


def downgrade() -> None:
    if not _has_column():
        return
    with op.batch_alter_table(_TABLE, schema=None) as batch_op:
        batch_op.drop_column(_COLUMN)
