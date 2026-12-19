"""ppt_materials: 上传人（owner_id / owner）

第 819 轮：素材原先没有归属字段，`DELETE /api/ppt/materials/{id}` 任何登录用户
都能删掉别人上传的素材。补两列记住上传人，删除时校验「本人或管理员」。

Revision ID: 0023_ppt_material_owner
Revises: 0022_model_provider_params
Create Date: 2026-11-25
"""

import sqlalchemy as sa
from alembic import op

revision = "0023_ppt_material_owner"
down_revision = "0022_model_provider_params"
branch_labels = None
depends_on = None


def _columns(table: str) -> set:
    insp = sa.inspect(op.get_bind())
    try:
        return {c["name"] for c in insp.get_columns(table)}
    except Exception:
        return set()


def upgrade() -> None:
    cols = _columns("ppt_materials")
    if not cols:
        return
    if "owner_id" not in cols:
        op.add_column("ppt_materials", sa.Column("owner_id", sa.Integer(), nullable=True))
        op.create_index("ix_ppt_materials_owner_id", "ppt_materials", ["owner_id"])
    if "owner" not in cols:
        op.add_column("ppt_materials", sa.Column("owner", sa.String(length=64), nullable=True))


def downgrade() -> None:
    cols = _columns("ppt_materials")
    if "owner" in cols:
        op.drop_column("ppt_materials", "owner")
    if "owner_id" in cols:
        try:
            op.drop_index("ix_ppt_materials_owner_id", table_name="ppt_materials")
        except Exception:
            pass
        op.drop_column("ppt_materials", "owner_id")
