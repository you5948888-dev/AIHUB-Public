"""用户反馈模型。"""

from datetime import datetime

from sqlalchemy import Column, DateTime, Integer, String, Text

from ..core.database import Base
from ..utils.helpers import utc_now
from .base import fmt_datetime


class Feedback(Base):
    """对某条回答的反馈（评分 / 纠错 / 建议）。"""

    __tablename__ = "feedbacks"

    id = Column(Integer, primary_key=True, autoincrement=True)
    message_id = Column(Integer, nullable=False, index=True)
    user_id = Column(Integer, nullable=True, index=True)
    rating = Column(Integer, nullable=True)  # 1-5
    comment = Column(Text, nullable=True)
    feedback_type = Column(String(20), default="rating")  # rating/correction/suggestion
    created_at = Column(DateTime, default=utc_now)

    def to_dict(self) -> dict:
        """序列化为字典。"""
        return {
            "id": self.id,
            "message_id": self.message_id,
            "user_id": self.user_id,
            "rating": self.rating,
            "comment": self.comment,
            "feedback_type": self.feedback_type,
            "created_at": fmt_datetime(self.created_at),
        }

    def __repr__(self) -> str:  # pragma: no cover
        return f"<Feedback {self.id} - message {self.message_id}>"
