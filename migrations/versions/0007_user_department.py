"""user department

Revision ID: 0007_user_department
Revises: 0006_kb_tag_links
Create Date: 2026-11-07

第 200 轮：给 ``users`` 加 ``department``（登录日志的「所属部门」列要用）。

放在 users 上而不是每条 audit_logs 各存一份：部门是**用户档案**，
人调岗之后历史日志也应该跟着显示新部门，而不是把旧部门名冻在日志里。

判列存在再 add（同 0003/0005）：旧库接管会先按模型 create_all 补齐列。
"""

from alembic import op
import sqlalchemy as sa

revision = "0007_user_department"
down_revision = "0006_kb_tag_links"
branch_labels = None
depends_on = None

_TABLE = "users"
_COLUMN = "department"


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
