"""model_providers: 高级设置的模型参数表（params_json）

第 806 轮：参考站「添加模型 / 高级设置」里选完基础信息后会出现「模型参数」表
（温度 temperature、输出最大Token数 max_tokens…）。前端早已照抄，但库表没有落处，
填了也不进请求。这里加一列 JSON 文本存这张表。

Revision ID: 0022_model_provider_params
Revises: 0021_model_provider_azure
Create Date: 2026-11-24
"""

import sqlalchemy as sa
from alembic import op

revision = "0022_model_provider_params"
down_revision = "0021_model_provider_azure"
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
    if "params_json" not in cols:
        op.add_column("model_providers", sa.Column("params_json", sa.Text(), nullable=True))


def downgrade() -> None:
    cols = _columns("model_providers")
    if "params_json" in cols:
        op.drop_column("model_providers", "params_json")
