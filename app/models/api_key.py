"""API 密钥模型（MaaS 对外调用凭证）。

安全约定：**不存储明文密钥**，只存 SHA-256 哈希与展示用前缀。
完整密钥仅在创建时返回一次，之后无法再取出——与主流云平台一致。
"""

import hashlib
import secrets
from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, Integer, String

from ..core.database import Base
from ..utils.helpers import utc_now
from .base import fmt_datetime

KEY_PREFIX = "sk-"


def generate_key() -> str:
    """生成一个新的 API 密钥明文（形如 ``sk-`` + 32 位随机串）。"""
    return KEY_PREFIX + secrets.token_hex(16)


def hash_key(raw: str) -> str:
    """计算密钥哈希，用于存储与比对。"""
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class ApiKey(Base):
    """一条 API 密钥及其配额。"""

    __tablename__ = "api_keys"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(100), nullable=False)
    key_hash = Column(String(64), nullable=False, unique=True, index=True)
    key_prefix = Column(String(20), nullable=False)  # 展示用，如 sk-a1b2c3…
    quota = Column(Integer, default=0)  # 0 表示不限
    used_count = Column(Integer, default=0)
    enabled = Column(Boolean, default=True)
    description = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=utc_now, index=True)
    last_used_at = Column(DateTime, nullable=True)

    def to_dict(self) -> dict:
        """序列化为字典（**不含密钥本身**）。"""
        return {
            "id": self.id,
            "name": self.name,
            "key_prefix": self.key_prefix,
            "quota": self.quota or 0,
            "used_count": self.used_count or 0,
            "remaining": max(0, (self.quota or 0) - (self.used_count or 0)) if self.quota else None,
            "enabled": bool(self.enabled),
            "description": self.description or "",
            "created_at": fmt_datetime(self.created_at),
            "last_used_at": fmt_datetime(self.last_used_at) if self.last_used_at else None,
        }
