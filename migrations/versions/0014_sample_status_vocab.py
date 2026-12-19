"""dataset sample status vocabulary

Revision ID: 0014_sample_status_vocab
Revises: 0013_analysis_file_extract
Create Date: 2026-11-09

第 213 轮：问答对「状态」列的语义纠正。

参考站实测：这一列是**回答生成状态**（问题 / 生成答案中 / 成功 / 失败 / 排队中），
不是「启用/停用」—— 第 208 轮按猜测写成了 enabled/disabled。

本迁移把存量值按事实改过来：有答案的记 success，没答案的记 question；
并把列默认值改成 question。
"""

from alembic import op
import sqlalchemy as sa

revision = "0014_sample_status_vocab"
down_revision = "0013_analysis_file_extract"
branch_labels = None
depends_on = None

_TABLE = "dataset_samples"


def upgrade() -> None:
    conn = op.get_bind()
    insp = sa.inspect(conn)
    if _TABLE not in set(insp.get_table_names()):
        return
    cols = {c["name"] for c in insp.get_columns(_TABLE)}
    if "status" not in cols:
        return
    # 存量数据：按「有没有答案」改写成新词汇表
    conn.execute(
        sa.text(
            "UPDATE dataset_samples SET status = CASE "
            "WHEN output_text IS NOT NULL AND TRIM(output_text) <> '' THEN 'success' "
            "ELSE 'question' END "
            "WHERE status IS NULL OR status IN ('enabled','disabled')"
        )
    )
    with op.batch_alter_table(_TABLE, schema=None) as batch_op:
        batch_op.alter_column("status", server_default="question")


def downgrade() -> None:
    conn = op.get_bind()
    insp = sa.inspect(conn)
    if _TABLE not in set(insp.get_table_names()):
        return
    cols = {c["name"] for c in insp.get_columns(_TABLE)}
    if "status" not in cols:
        return
    # 退回旧词汇表：成功算 enabled，其余算 disabled
    conn.execute(
        sa.text(
            "UPDATE dataset_samples SET status = CASE "
            "WHEN status = 'success' THEN 'enabled' ELSE 'disabled' END"
        )
    )
    with op.batch_alter_table(_TABLE, schema=None) as batch_op:
        batch_op.alter_column("status", server_default="enabled")
