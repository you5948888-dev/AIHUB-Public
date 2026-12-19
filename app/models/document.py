"""知识库文档模型。"""

from datetime import datetime

from sqlalchemy import Column, DateTime, Integer, String, Text

from ..core.database import Base
from ..utils.helpers import utc_now
from .base import fmt_datetime, parse_json

#: 文档状态的展示名（第 241 轮）。取值来自参考站「我的素材」那一行实测的「成功」，
#: 其余三个按同一套词收口；前端一律读 `to_dict()["status_text"]`，不再自己映射。
DOC_STATUS_TEXT = {
    "pending": "等待处理",
    "processing": "处理中",
    "completed": "成功",
    "failed": "失败",
}


class Document(Base):
    """知识库中的一份文档及其入库状态。"""

    __tablename__ = "documents"

    id = Column(Integer, primary_key=True, autoincrement=True)
    knowledge_base_id = Column(Integer, nullable=True, index=True)  # 归属知识库；空值视为默认库
    file_name = Column(String(255), nullable=False)
    file_path = Column(String(500), nullable=True)
    content = Column(Text, nullable=True)
    status = Column(String(20), default="pending")  # pending/processing/completed/failed
    chunk_count = Column(Integer, default=0)
    file_size = Column(Integer, default=0)
    metadata_json = Column(Text, nullable=True)
    created_at = Column(DateTime, default=utc_now)
    updated_at = Column(DateTime, default=utc_now, onupdate=utc_now)
    # 软删除（第 56 轮）：删除只打时间戳，记录与磁盘文件都留着，
    # 回收站里可以恢复。**永久删除**时才真正删记录并 unlink 文件。
    deleted_at = Column(DateTime, nullable=True, index=True)

    def to_dict(self) -> dict:
        """序列化为字典。"""
        data = {
            "id": self.id,
            "file_name": self.file_name,
            "file_path": self.file_path,
            "status": self.status,
            # 第 241 轮：展示名只在这里定义一处。参考站「我的素材」状态列写的是「成功」，
            # 我们此前直接把 completed 印在界面上（知识库页也是）。
            "status_text": DOC_STATUS_TEXT.get(self.status, self.status or ""),
            "chunk_count": self.chunk_count,
            "file_size": self.file_size,
            "content": self.content,
            "message": self.status_message(self.status),
            "created_at": fmt_datetime(self.created_at),
            "updated_at": fmt_datetime(self.updated_at),
        }
        metadata = parse_json(self.metadata_json)
        if metadata:
            data["metadata"] = metadata
            # 失败时把原因透出到 message：前端只展示 message，
            # 若只把 error 藏在 metadata 里，用户看到「失败」却无从排查。
            if self.status == "failed" and metadata.get("error"):
                data["message"] = f"失败：{metadata['error']}"
        return data

    @staticmethod
    def status_message(status: str) -> str:
        """状态的中文说明。"""
        return {
            "pending": "等待处理",
            "processing": "处理中",
            "completed": "已完成",
            "failed": "失败",
        }.get(status, status)

    def __repr__(self) -> str:  # pragma: no cover
        return f"<Document {self.id} - {self.file_name}>"
