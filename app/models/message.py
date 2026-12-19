"""消息模型。"""

from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import relationship

from ..core.database import Base
from ..utils.helpers import utc_now
from .base import fmt_datetime, parse_json


class Message(Base):
    """对话中的一条消息。"""

    __tablename__ = "messages"

    id = Column(Integer, primary_key=True, autoincrement=True)
    conversation_id = Column(Integer, ForeignKey("conversations.id"), nullable=False, index=True)
    role = Column(String(20), nullable=False)  # user / assistant / system
    content = Column(Text, nullable=False)
    metadata_json = Column(Text, nullable=True)
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=utc_now)

    conversation = relationship("Conversation", back_populates="messages")

    def to_dict(self) -> dict:
        """序列化为字典。"""
        data = {
            "id": self.id,
            "conversation_id": self.conversation_id,
            "role": self.role,
            "content": self.content,
            "is_active": bool(self.is_active),
            "created_at": fmt_datetime(self.created_at),
        }
        metadata = parse_json(self.metadata_json)
        if metadata:
            data["metadata"] = metadata
        return data

    def __repr__(self) -> str:  # pragma: no cover
        return f"<Message {self.id} - {self.role}>"
