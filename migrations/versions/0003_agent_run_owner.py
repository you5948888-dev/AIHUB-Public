"""agent run ownership

Revision ID: 0003_agent_run_owner
Revises: 0002_audit_logs
Create Date: 2026-10-27

第 139 轮 W88：给 ``agent_runs`` 加归属字段 ``owner_id``。

此前这条运行表**没有任何身份列**（实测 16 列里既无 user/owner），于是
``POST /runs/{run_id}/cancel`` 与 ``/resume`` 只要知道 run_id 就能操作别人的运行 ——
前端藏按钮不算隔离。加上这一列后，控制接口才有判定依据：
「这条运行是谁的」。

**为什么先判列存在**：旧库接管路径会先按模型 ``create_all`` 补齐缺表/缺列，
再 stamp 到基线并继续 ``upgrade head``；本迁移届时面对的表已经带 ``owner_id``，
直接 ``add_column`` 会撞 "duplicate column name"。降级同理。
"""

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = "0003_agent_run_owner"
down_revision = "0002_audit_logs"
branch_labels = None
depends_on = None

_INDEX = "ix_agent_runs_owner_id"


def _has_table() -> bool:
    return "agent_runs" in set(sa.inspect(op.get_bind()).get_table_names())


def _has_owner_id() -> bool:
    if not _has_table():
        return False
    columns = sa.inspect(op.get_bind()).get_columns("agent_runs")
    return "owner_id" in {c["name"] for c in columns}


def upgrade() -> None:
    if _has_owner_id():
        return

    with op.batch_alter_table("agent_runs", schema=None) as batch_op:
        batch_op.add_column(sa.Column("owner_id", sa.Integer(), nullable=True))
        batch_op.create_index(_INDEX, ["owner_id"], unique=False)


def downgrade() -> None:
    if not _has_owner_id():
        return

    with op.batch_alter_table("agent_runs", schema=None) as batch_op:
        batch_op.drop_index(_INDEX)
        batch_op.drop_column("owner_id")
