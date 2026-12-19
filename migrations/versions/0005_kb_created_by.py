"""knowledge base creator

Revision ID: 0005_kb_created_by
Revises: 0004_ingest_tasks
Create Date: 2026-11-07

第 198 轮：给 ``knowledge_bases`` 加 ``created_by``。

参考站的知识库列表有「创建人」一列，我们此前没有这个字段，界面只能显示「—」。
加上这一列后，创建时把当前用户记下来，列表就有真实值；鉴权关闭时为空，
界面照旧显示「—」（**不编一个 admin 出来**）。

同 0003 的做法：先判列是否存在再 add_column —— 旧库接管路径会先按模型
``create_all`` 补齐缺列，直接加会撞 "duplicate column name"。
"""

from alembic import op
import sqlalchemy as sa

revision = "0005_kb_created_by"
down_revision = "0004_ingest_tasks"
branch_labels = None
depends_on = None

_TABLE = "knowledge_bases"
_COLUMN = "created_by"


def _has_column() -> bool:
    insp = sa.inspect(op.get_bind())
    if _TABLE not in set(insp.get_table_names()):
        return False
    return _COLUMN in {c["name"] for c in insp.get_columns(_TABLE)}


def upgrade() -> None:
    if _has_column():
        return
    with op.batch_alter_table(_TABLE, schema=None) as batch_op:
        batch_op.add_column(sa.Column(_COLUMN, sa.String(length=100), nullable=True))


def downgrade() -> None:
    if not _has_column():
        return
    with op.batch_alter_table(_TABLE, schema=None) as batch_op:
        batch_op.drop_column(_COLUMN)
