"""文档入库任务模型（第 149 轮）。

入库从「HTTP 请求内联后台任务」改成**持久化队列 + 独立 worker**：
请求只负责落盘、建任务（``queued``）；worker 领取任务后推进
``parsing → indexing → completed/failed``，每一步都写回进度与心跳。

为什么需要这张表：``BackgroundTasks`` 只存在于**当前进程的内存里**。
进程重启、容器滚动更新、或 API 与 worker 分开部署时，任务就凭空消失，
而文档状态永远停在 ``processing`` —— 界面上没有入口能看出「它不会再动了」。
"""

from sqlalchemy import Column, DateTime, Integer, String, Text

from ..core.database import Base
from ..utils.helpers import utc_now
from .base import fmt_datetime

#: 活动状态：worker 应该正在处理（或即将处理）这些任务。
ACTIVE_STATUSES = ("queued", "parsing", "indexing")

#: 终态：不会再自己变化，只能人工重试或删除。
TERMINAL_STATUSES = ("completed", "failed", "cancelled")

#: 任务状态的中文说明。前端与接口共用同一份口径。
INGEST_STATUS_TEXT = {
    "queued": "排队中",
    "parsing": "解析中",
    "indexing": "向量化中",
    "completed": "已完成",
    "failed": "失败",
    "cancelled": "已取消",
}


class IngestTask(Base):
    """一份文档的一次入库任务。"""

    __tablename__ = "ingest_tasks"

    id = Column(String(32), primary_key=True)
    document_id = Column(Integer, nullable=False, index=True)
    knowledge_base_id = Column(Integer, nullable=True, index=True)
    status = Column(String(20), default="queued", nullable=False, index=True)
    progress = Column(Integer, default=0, nullable=False)
    step_message = Column(String(255), nullable=True)
    error_message = Column(Text, nullable=True)
    attempts = Column(Integer, default=0, nullable=False)
    max_attempts = Column(Integer, default=3, nullable=False)
    worker_id = Column(String(120), nullable=True)
    #: 分块参数快照：任务一旦入队就冻结，避免「排队时改库设置」导致
    #: 预览时看到的切法与真正入库的切法不一致（与 RAG 实战项目的做法一致）。
    chunk_size = Column(Integer, nullable=True)
    chunk_overlap = Column(Integer, nullable=True)
    strategy = Column(String(30), nullable=True)
    created_at = Column(DateTime, default=utc_now, nullable=False, index=True)
    started_at = Column(DateTime, nullable=True)
    heartbeat_at = Column(DateTime, nullable=True)
    updated_at = Column(DateTime, default=utc_now, onupdate=utc_now, nullable=False)
    finished_at = Column(DateTime, nullable=True)

    def to_dict(self, file_name: str = "") -> dict:
        """序列化为接口返回结构。"""
        return {
            "id": self.id,
            "document_id": self.document_id,
            "file_name": file_name,
            "knowledge_base_id": self.knowledge_base_id,
            "status": self.status,
            "status_text": INGEST_STATUS_TEXT.get(self.status, self.status),
            "progress": self.progress or 0,
            "step_message": self.step_message or "",
            "error_message": self.error_message or "",
            "attempts": self.attempts or 0,
            "max_attempts": self.max_attempts or 0,
            "worker_id": self.worker_id or "",
            "chunk_size": self.chunk_size,
            "chunk_overlap": self.chunk_overlap,
            "strategy": self.strategy or "",
            "created_at": fmt_datetime(self.created_at),
            "started_at": fmt_datetime(self.started_at) if self.started_at else None,
            "heartbeat_at": fmt_datetime(self.heartbeat_at) if self.heartbeat_at else None,
            "updated_at": fmt_datetime(self.updated_at) if self.updated_at else None,
            "finished_at": fmt_datetime(self.finished_at) if self.finished_at else None,
            "active": self.status in ACTIVE_STATUSES,
        }

    def __repr__(self) -> str:  # pragma: no cover
        return f"<IngestTask {self.id} doc={self.document_id} {self.status}>"
