"""analysis_tags / analysis_tag_categories 补参考站「业务管理」的启用与备注

参考站「业务管理」两张表的列都是：标签分类｜（标签名称）｜是否启用｜添加/编辑时间｜备注｜操作；
两个弹窗里也都有「是否启用（是 否）」和「备注（0 / 50）」。本仓此前：分类有 description
但没有 enabled，标签两者都没有，界面上只能显示「—」。

这一版把它们补进库：`enabled` 用 INTEGER 0/1（同 0018 的 `monitor` 口径），
默认 1（存量一律视为启用 —— 参考站的存量数据都在用，没证据说它们是停用的）；
标签的 `description` 可空。

判列存在再 add（同 0003/0005/…/0018）：旧库接管时 `app/core/migrations.py` 会先按当前
模型补齐缺列、再把版本标成基线 0001 重放历史迁移，那时这几列已经在库里了。

Revision ID: 0019_tag_enabled_description
Revises: 0018_model_provider_extras
Create Date: 2026-11-11
"""

import sqlalchemy as sa
from alembic import op

revision = "0019_tag_enabled_description"
down_revision = "0018_model_provider_extras"
branch_labels = None
depends_on = None

_TABLES = (
    (
        "analysis_tag_categories",
        (
            (
                "enabled",
                sa.Column("enabled", sa.Integer(), nullable=False, server_default="1"),
            ),
        ),
    ),
    (
        "analysis_tags",
        (
            ("enabled", sa.Column("enabled", sa.Integer(), nullable=False, server_default="1")),
            ("description", sa.Column("description", sa.Text(), nullable=True)),
        ),
    ),
)


def _have_columns(table: str) -> set:
    insp = sa.inspect(op.get_bind())
    if table not in set(insp.get_table_names()):
        return set()
    return {c["name"] for c in insp.get_columns(table)}


def upgrade() -> None:
    for table, columns in _TABLES:
        have = _have_columns(table)
        with op.batch_alter_table(table, schema=None) as batch_op:
            for name, column in columns:
                if name not in have:
                    batch_op.add_column(column)


def downgrade() -> None:
    for table, columns in reversed(_TABLES):
        have = _have_columns(table)
        with op.batch_alter_table(table, schema=None) as batch_op:
            for name, _ in reversed(columns):
                if name in have:
                    batch_op.drop_column(name)
