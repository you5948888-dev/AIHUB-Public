"""knowledge base tags

Revision ID: 0006_kb_tag_links
Revises: 0005_kb_created_by
Create Date: 2026-11-07

第 199 轮：新建 ``kb_tag_links``（知识库 ↔ 标签 多对多）。

参考站的知识库列表有「标签」列，标签在「业务管理 → 标签管理」里维护
（``analysis_tags``）。这里只加绑定表；删库只删绑定，标签本身留着。

判表存在再建：旧库接管路径会先按模型 ``create_all`` 补齐缺表，
再 stamp 到基线继续 upgrade，直接 create_table 会撞 "already exists"。
"""

from alembic import op
import sqlalchemy as sa

revision = "0006_kb_tag_links"
down_revision = "0005_kb_created_by"
branch_labels = None
depends_on = None

_TABLE = "kb_tag_links"


def _has_table() -> bool:
    return _TABLE in set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    if _has_table():
        return
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("knowledge_base_id", sa.Integer(), nullable=False),
        sa.Column("tag_id", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.UniqueConstraint("knowledge_base_id", "tag_id", name="uq_kb_tag_link"),
    )
    op.create_index("ix_kb_tag_links_knowledge_base_id", _TABLE, ["knowledge_base_id"])
    op.create_index("ix_kb_tag_links_tag_id", _TABLE, ["tag_id"])
    # 模型里 created_at 带 index=True —— 迁移必须一致，否则 schema 漂移测试会红
    op.create_index("ix_kb_tag_links_created_at", _TABLE, ["created_at"])


def downgrade() -> None:
    if not _has_table():
        return
    op.drop_index("ix_kb_tag_links_created_at", table_name=_TABLE)
    op.drop_index("ix_kb_tag_links_tag_id", table_name=_TABLE)
    op.drop_index("ix_kb_tag_links_knowledge_base_id", table_name=_TABLE)
    op.drop_table(_TABLE)
