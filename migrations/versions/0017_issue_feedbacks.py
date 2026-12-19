"""issue feedbacks

Revision ID: 0017_issue_feedbacks
Revises: 0016_analysis_file_content
Create Date: 2026-11-10

第 270 轮：新增「问题反馈」落库表。

参考站侧边栏末端的「问题反馈」页是「问题名称 + 问题内容 + 提交」，
而库里原先只有 ``feedbacks``（对某条回答打分：message_id / rating / comment），
题面完全不同，塞不进去。所以单独建 ``issue_feedbacks``。

判列不存在才 add、表不存在才 create（同 0003/0010/0013 的做法）：
老库升级、本地已手工建过表两种情况都能跑。
"""

from alembic import op
import sqlalchemy as sa

revision = "0017_issue_feedbacks"
down_revision = "0016_analysis_file_content"
branch_labels = None
depends_on = None

_TABLE = "issue_feedbacks"


def _have_table() -> bool:
    return _TABLE in set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    if _have_table():
        return
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("username", sa.String(length=64), nullable=True),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="open"),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_issue_feedbacks_user_id", _TABLE, ["user_id"])


def downgrade() -> None:
    if not _have_table():
        return
    op.drop_table(_TABLE)
