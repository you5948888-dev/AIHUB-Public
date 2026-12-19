"""用户模型。"""

from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, Integer, String

from ..core.database import Base
from ..utils.helpers import utc_now
from .base import fmt_datetime


class User(Base):
    """系统用户。"""

    __tablename__ = "users"

    id = Column(Integer, primary_key=True, autoincrement=True)
    username = Column(String(50), unique=True, nullable=False, index=True)
    hashed_password = Column(String(200), nullable=False)
    email = Column(String(120), nullable=True)
    # 第 200 轮：登录日志的「所属部门」列（参考站有）。用户档案字段，不是每条日志各存一份。
    department = Column(String(100), nullable=True)
    nickname = Column(String(50), nullable=True)
    is_active = Column(Boolean, default=True)
    is_admin = Column(Boolean, default=False, server_default="0")
    # 口令是「系统设定的初始值」时为真：新建管理员用随机口令、
    # 历史库里仍是出厂默认口令、管理员替别人重置口令——这三种情况下
    # 口令都不是本人选的，必须本人改一次。改完由 AuthService.change_password 清掉。
    must_change_password = Column(Boolean, default=False, server_default="0")
    created_at = Column(DateTime, default=utc_now)
    updated_at = Column(DateTime, default=utc_now, onupdate=utc_now)

    def to_dict(self) -> dict:
        """序列化为字典，不包含密码。"""
        return {
            "id": self.id,
            "username": self.username,
            "email": self.email,
            "department": self.department or "",
            "nickname": self.nickname,
            "is_active": bool(self.is_active),
            "is_admin": bool(self.is_admin),
            "must_change_password": bool(self.must_change_password),
            "created_at": fmt_datetime(self.created_at),
            "updated_at": fmt_datetime(self.updated_at),
        }

    def __repr__(self) -> str:  # pragma: no cover
        return f"<User {self.username}>"
