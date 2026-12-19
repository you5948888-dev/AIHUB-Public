"""ppt_materials：PPT 生成素材（参考站生成框的「上传文件」）

只存纯文本素材：`file_name / ext / size / content / created_at`。
正文用 TEXT（上限在应用层按 `MAX_MATERIAL_CHARS` 截断并留痕）。

Revision ID: 0020_ppt_materials
Revises: 0019_tag_enabled_description
Create Date: 2026-11-11
"""

import sqlalchemy as sa
from alembic import op

revision = "0020_ppt_materials"
down_revision = "0019_tag_enabled_description"
branch_labels = None
depends_on = None


def _has_table(name: str) -> bool:
    insp = sa.inspect(op.get_bind())
    return name in set(insp.get_table_names())


def upgrade() -> None:
    if _has_table("ppt_materials"):
        return
    op.create_table(
        "ppt_materials",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("file_name", sa.String(length=255), nullable=False),
        sa.Column("ext", sa.String(length=20), nullable=True),
        sa.Column("size", sa.Integer(), nullable=True, server_default="0"),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_ppt_materials_created_at", "ppt_materials", ["created_at"])


def downgrade() -> None:
    if _has_table("ppt_materials"):
        op.drop_index("ix_ppt_materials_created_at", table_name="ppt_materials")
        op.drop_table("ppt_materials")
