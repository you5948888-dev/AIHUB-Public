"""问题反馈模型（「问题反馈」页提交的产品问题，不是对某条回答的打分）。"""

from sqlalchemy import Column, DateTime, Integer, String, Text

from ..core.database import Base
from ..utils.helpers import utc_now
from .base import fmt_datetime


class IssueFeedback(Base):
    """用户提交的问题反馈。

    与 ``feedbacks``（对回答打分/纠错）不同：这张表是「问题名称 + 问题内容」，
    参考站侧边栏末端的「问题反馈」页就是它。之前后端只有回答反馈接口，
    这个页面提交了也没地方落，所以单独建表。
    """

    __tablename__ = "issue_feedbacks"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(200), nullable=False)
    content = Column(Text, nullable=False)
    username = Column(String(64), nullable=True)  # 提交人（已登录时自动带）
    user_id = Column(Integer, nullable=True, index=True)
    status = Column(String(20), default="open", nullable=False)  # open / handled
    created_at = Column(DateTime, default=utc_now)
    updated_at = Column(DateTime, default=utc_now, onupdate=utc_now)

    def to_dict(self) -> dict:
        """序列化为字典。"""
        return {
            "id": self.id,
            "name": self.name,
            "content": self.content,
            "username": self.username,
            "user_id": self.user_id,
            "status": self.status,
            "status_text": "已处理" if self.status == "handled" else "待处理",
            "created_at": fmt_datetime(self.created_at),
        }

    def __repr__(self) -> str:  # pragma: no cover
        return f"<IssueFeedback {self.id} - {self.name}>"
