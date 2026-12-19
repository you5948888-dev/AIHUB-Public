"""审计日志的持久化模型（第 121 轮 W25）。

在此之前 ``AuditLogger.logs`` 只有一个进程内 list：重启即空、10 万条一满就静默
丢最旧的记录。审计页因此只能当「本次启动后最近发生过什么」的排障窗口用。

这里把它落成 ``audit_logs`` 表，口径与内存窗口对齐：

- ``timestamp`` 是 Unix 浮点（运行时与 API 一直在用的形状），排序与保留都按它；
- ``details_json`` 存 JSON 文本，读出时解析回 dict；
- ``action`` / ``level`` / ``status`` / ``user_id`` 建索引 —— 审计查询就是按这几个
  字段过滤 + 按时间倒序，全表扫在大表上会直接变成界面卡顿。

写入失败不抛（见 ``app/enterprise/audit.py`` 的降级路径）：审计是旁路，
不能因为写库失败让登录或删除请求跟着失败。
"""

from sqlalchemy import Column, Float, String, Text

from ..core.database import Base
from .base import parse_json


class AuditLogRecord(Base):
    """一条持久化的审计记录。"""

    __tablename__ = "audit_logs"

    id = Column(String(36), primary_key=True)
    timestamp = Column(Float, nullable=False, index=True)
    action = Column(String(50), nullable=False, index=True)
    level = Column(String(20), nullable=False, index=True)
    user_id = Column(String(64), nullable=True, index=True)
    resource_type = Column(String(50), nullable=True)
    resource_id = Column(String(64), nullable=True)
    details_json = Column(Text, nullable=True)
    ip_address = Column(String(64), nullable=True)
    user_agent = Column(Text, nullable=True)
    status = Column(String(20), nullable=False, default="success", index=True)
    error_message = Column(Text, nullable=True)

    def to_dict(self) -> dict:
        """序列化成与 ``AuditLog.to_dict()`` 相同的形状（API 不必区分来源）。"""
        return {
            "id": self.id,
            "timestamp": self.timestamp,
            "action": self.action,
            "level": self.level,
            "user_id": self.user_id,
            "resource_type": self.resource_type,
            "resource_id": self.resource_id,
            "details": parse_json(self.details_json),
            "ip_address": self.ip_address,
            "user_agent": self.user_agent,
            "status": self.status,
            "error_message": self.error_message,
        }
