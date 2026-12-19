"""工作流定义模型。

原实现把工作流存在进程内的字典里，重启即丢失，且没有更新接口。
这里落库为可持久化的定义，支撑画布的保存与迭代编辑。
"""

from datetime import datetime

from sqlalchemy import Column, DateTime, Integer, String, Text

from ..core.database import Base
from ..utils.helpers import utc_now
from .base import fmt_datetime, parse_json


class Workflow(Base):
    """一个工作流（DAG）定义。"""

    __tablename__ = "workflows"

    id = Column(String(64), primary_key=True)  # 用户可读 ID，如 wf_doc_pipeline
    name = Column(String(200), nullable=False)
    description = Column(Text, nullable=True)
    definition_json = Column(Text, nullable=True)  # 完整 DAG：{entry, nodes, edges}
    status = Column(String(20), default="draft")  # draft/published
    version = Column(Integer, default=1)
    run_count = Column(Integer, default=0)
    created_at = Column(DateTime, default=utc_now, index=True)
    updated_at = Column(DateTime, default=utc_now, onupdate=utc_now)

    def to_dict(self, with_definition: bool = True) -> dict:
        """序列化为字典。"""
        data = {
            "id": self.id,
            "name": self.name,
            "description": self.description or "",
            "status": self.status,
            "version": self.version or 1,
            "run_count": self.run_count or 0,
            "created_at": fmt_datetime(self.created_at),
            "updated_at": fmt_datetime(self.updated_at),
        }
        if with_definition:
            definition = parse_json(self.definition_json) if self.definition_json else {}
            data["entry"] = definition.get("entry")
            data["nodes"] = definition.get("nodes", [])
            data["edges"] = definition.get("edges", [])
        return data
