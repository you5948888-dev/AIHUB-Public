"""model_providers 补参考站「添加模型」第二屏的字段

参考站那一屏有：权限（私有/公用）、模型上下文长度、模型上下文字数、是否监控，
模型卡第三行还显示「创建者」。这四项本仓此前无处落，界面上只能空着。
这一版把它们补进表；老数据按 server_default 取值（私有 / 不监控 / 创建者空）。

判列存在再 add（同 0003/0005/0007/0008/0009/0010/0011/0012/0013）：
旧库接管时 ``app/core/migrations.py`` 会先按当前模型补齐缺列、再把版本标成基线
0001 重放历史迁移；那时这几列已经在库里了，无条件 ``add_column`` 会撞
``duplicate column name``（``test_legacy_database_is_adopted_without_data_loss`` 抓到）。

Revision ID: 0018_model_provider_extras
Revises: 0017_issue_feedbacks
Create Date: 2026-11-10
"""

import sqlalchemy as sa
from alembic import op

revision = "0018_model_provider_extras"
down_revision = "0017_issue_feedbacks"
branch_labels = None
depends_on = None

_TABLE = "model_providers"

_COLUMNS = (
    (
        "visibility",
        sa.Column("visibility", sa.String(length=16), nullable=False, server_default="private"),
    ),
    ("context_length", sa.Column("context_length", sa.Integer(), nullable=True)),
    ("context_words", sa.Column("context_words", sa.Integer(), nullable=True)),
    ("monitor", sa.Column("monitor", sa.Integer(), nullable=False, server_default="0")),
    ("creator", sa.Column("creator", sa.String(length=64), nullable=True)),
)


def _have_columns() -> set:
    insp = sa.inspect(op.get_bind())
    if _TABLE not in set(insp.get_table_names()):
        return set()
    return {c["name"] for c in insp.get_columns(_TABLE)}


def upgrade() -> None:
    have = _have_columns()
    with op.batch_alter_table(_TABLE, schema=None) as batch_op:
        for name, column in _COLUMNS:
            if name not in have:
                batch_op.add_column(column)


def downgrade() -> None:
    have = _have_columns()
    with op.batch_alter_table(_TABLE, schema=None) as batch_op:
        for name, _ in reversed(_COLUMNS):
            if name in have:
                batch_op.drop_column(name)
