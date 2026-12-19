"""对话模型。"""

from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, Integer, String
from sqlalchemy.orm import relationship

from ..core.database import Base
from ..utils.helpers import utc_now
from .base import fmt_datetime


class Conversation(Base):
    """一段对话，聚合多条消息。"""

    __tablename__ = "conversations"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, nullable=True, index=True)
    title = Column(String(200), nullable=False, default="新对话")
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=utc_now)
    updated_at = Column(DateTime, default=utc_now, onupdate=utc_now)

    # 与消息的一对多关系，按创建时间正序
    messages = relationship(
        "Message",
        back_populates="conversation",
        order_by="Message.created_at",
        cascade="all, delete-orphan",
    )

    def to_dict(self, include_messages: bool = False) -> dict:
        """序列化为字典。

        Args:
            include_messages: 是否连带返回消息列表
        """
        data = {
            "id": self.id,
            "user_id": self.user_id,
            "title": self.title,
            "is_active": bool(self.is_active),
            "created_at": fmt_datetime(self.created_at),
            "updated_at": fmt_datetime(self.updated_at),
        }
        if include_messages:
            data["messages"] = [m.to_dict() for m in self.messages]
        return data

    def __repr__(self) -> str:  # pragma: no cover
        return f"<Conversation {self.id} - {self.title}>"
