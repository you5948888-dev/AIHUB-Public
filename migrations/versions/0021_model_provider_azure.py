"""model_providers: Azure 专有连接参数（api_version / azure_endpoint / deployment_name）

第 678 轮：参考站「添加模型 / 基础信息」里选完类型与基础模型后会延展出四项，
其中 API Key 复用已有的 api_key 列，其余三列此前没有落处。

Revision ID: 0021_model_provider_azure
Revises: 0020_ppt_materials
Create Date: 2026-11-23
"""

import sqlalchemy as sa
from alembic import op

revision = "0021_model_provider_azure"
down_revision = "0020_ppt_materials"
branch_labels = None
depends_on = None


def _columns(table: str) -> set:
    insp = sa.inspect(op.get_bind())
    try:
        return {c["name"] for c in insp.get_columns(table)}
    except Exception:
        return set()


def upgrade() -> None:
    cols = _columns("model_providers")
    if not cols:
        return
    for name, typ in (
        ("api_version", sa.String(length=32)),
        ("azure_endpoint", sa.String(length=500)),
        ("deployment_name", sa.String(length=200)),
    ):
        if name not in cols:
            op.add_column("model_providers", sa.Column(name, typ, nullable=True))


def downgrade() -> None:
    cols = _columns("model_providers")
    for name in ("deployment_name", "azure_endpoint", "api_version"):
        if name in cols:
            op.drop_column("model_providers", name)
