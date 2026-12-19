"""工作流版本快照模型。

在此之前只有 ``Workflow.version`` 一个自增数字：它说明「改过几次」，
却拿不回「改之前是什么样」。定义改坏一次就只能手工重搭，
而画布保存是整份覆盖，没有中间态可退。

这里把每次真实变更存成一份不可变快照，支撑历史查看与回滚。
"""

from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint

from ..core.database import Base
from ..utils.helpers import utc_now
from .base import fmt_datetime, parse_json


class WorkflowVersion(Base):
    """工作流在某一版本时的完整内容（只增不改）。"""

    __tablename__ = "workflow_versions"
    # 同一工作流同一版本号只能有一条：快照是按「版本」回溯的，
    # 出现两条同号记录时无法判断该回滚到哪一个。
    __table_args__ = (UniqueConstraint("workflow_id", "version", name="uq_workflow_version"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    workflow_id = Column(
        String(64), ForeignKey("workflows.id", ondelete="CASCADE"), nullable=False, index=True
    )
    version = Column(Integer, nullable=False)
    definition_json = Column(Text, nullable=True)  # 与 Workflow.definition_json 同结构
    name = Column(String(200), nullable=False)
    description = Column(Text, nullable=True)
    created_at = Column(DateTime, default=utc_now, index=True)

    def to_dict(self, with_definition: bool = False) -> dict:
        """序列化为字典。

        ``definition_json`` 默认不解出来：版本列表可能一次返回几十条，
        每版都带整份 DAG 会让「看一眼历史」变成一次大响应。
        """
        data = {
            "workflow_id": self.workflow_id,
            "version": self.version,
            "name": self.name,
            "description": self.description or "",
            "created_at": fmt_datetime(self.created_at),
        }
        if with_definition:
            data["definition"] = parse_json(self.definition_json)
        return data
