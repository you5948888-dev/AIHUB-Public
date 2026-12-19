"""analysis file source

Revision ID: 0011_analysis_file_source
Revises: 0010_sample_source_status
Create Date: 2026-11-09

第 210 轮：给 ``analysis_files`` 补参考站「来源」列的真字段。

此前列表的「来源」列拿 ``business_name`` 冒充 —— 业务名不是来源，语义是错的。
取值 local（本地上传）/ url（链接导入）/ kb（知识库同步），默认 local。

**语种不在这张表**：它是解析结果，落在 ``documents.metadata_json``
（``source_chars`` / ``language``），列表读出来显示，避免两处各存一份。

判列存在再 add（同 0003/0005/0007/0008/0009/0010）。
"""

from alembic import op
import sqlalchemy as sa

revision = "0011_analysis_file_source"
down_revision = "0010_sample_source_status"
branch_labels = None
depends_on = None

_TABLE = "analysis_files"
_COLUMN = "source"


def _has_column() -> bool:
    insp = sa.inspect(op.get_bind())
    if _TABLE not in set(insp.get_table_names()):
        return False
    return _COLUMN in {c["name"] for c in insp.get_columns(_TABLE)}


def upgrade() -> None:
    if _has_column():
        return
    with op.batch_alter_table(_TABLE, schema=None) as batch_op:
        batch_op.add_column(sa.Column(_COLUMN, sa.String(length=20), nullable=True, server_default="local"))


def downgrade() -> None:
    if not _has_column():
        return
    with op.batch_alter_table(_TABLE, schema=None) as batch_op:
        batch_op.drop_column(_COLUMN)
