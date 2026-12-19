"""analysis file task name

Revision ID: 0008_analysis_task_name
Revises: 0007_user_department
Create Date: 2026-11-07

第 205 轮：给 ``analysis_files`` 加 ``task_name``。

参考站的「文件管理 → 上传文件」弹窗第一个字段就是**任务名称**，列表里也有这一列。
此前我们只有文件名，那一列只能显示「—」。

判列存在再 add（同 0003/0005/0007）：旧库接管会先按模型 ``create_all`` 补齐列。
"""

from alembic import op
import sqlalchemy as sa

revision = "0008_analysis_task_name"
down_revision = "0007_user_department"
branch_labels = None
depends_on = None

_TABLE = "analysis_files"
_COLUMN = "task_name"


def _has_column() -> bool:
    insp = sa.inspect(op.get_bind())
    if _TABLE not in set(insp.get_table_names()):
        return False
    return _COLUMN in {c["name"] for c in insp.get_columns(_TABLE)}


def upgrade() -> None:
    if _has_column():
        return
    with op.batch_alter_table(_TABLE, schema=None) as batch_op:
        batch_op.add_column(sa.Column(_COLUMN, sa.String(length=200), nullable=True))


def downgrade() -> None:
    if not _has_column():
        return
    with op.batch_alter_table(_TABLE, schema=None) as batch_op:
        batch_op.drop_column(_COLUMN)
