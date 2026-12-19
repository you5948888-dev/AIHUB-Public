"""提示词与版本模型（Prompt IDE）。

 的提示词管理：一个 Prompt 有多份版本，可随时回滚、对比。
版本不可变——每次保存生成新版本，历史永远可追溯，
这比「原地编辑 + 覆盖」更适合需要反复调优的场景。
"""

from datetime import datetime

from sqlalchemy import Column, DateTime, Float, ForeignKey, Integer, String, Text

from ..core.database import Base
from ..utils.helpers import utc_now
from .base import fmt_datetime, parse_json_array


class Prompt(Base):
    """一个提示词（逻辑实体，具体内容在版本里）。"""

    __tablename__ = "prompts"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(200), nullable=False, index=True)
    description = Column(Text, nullable=True)
    category = Column(String(50), nullable=True, index=True)
    tags_json = Column(Text, nullable=True)
    current_version = Column(Integer, default=0)  # 当前激活的版本号，0 表示尚无版本
    created_at = Column(DateTime, default=utc_now, index=True)
    updated_at = Column(DateTime, default=utc_now, onupdate=utc_now)

    def to_dict(self) -> dict:
        """序列化为字典。"""
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description or "",
            "category": self.category or "",
            "tags": parse_json_array(self.tags_json),
            "current_version": self.current_version or 0,
            "created_at": fmt_datetime(self.created_at),
            "updated_at": fmt_datetime(self.updated_at),
        }


class PromptVersion(Base):
    """提示词的一个版本（内容不可变）。"""

    __tablename__ = "prompt_versions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    prompt_id = Column(Integer, ForeignKey("prompts.id", ondelete="CASCADE"), nullable=False, index=True)
    version = Column(Integer, nullable=False)  # 从 1 开始递增
    content = Column(Text, nullable=False)
    variables_json = Column(Text, nullable=True)  # 从 content 解析出的变量
    note = Column(String(255), nullable=True)  # 版本说明，如「加强格式约束」
    model = Column(String(100), nullable=True)  # 建议使用的模型
    temperature = Column(Float, nullable=True)
    created_at = Column(DateTime, default=utc_now, index=True)

    def to_dict(self) -> dict:
        """序列化为字典。"""
        return {
            "id": self.id,
            "prompt_id": self.prompt_id,
            "version": self.version,
            "content": self.content or "",
            "variables": parse_json_array(self.variables_json),
            "note": self.note or "",
            "model": self.model or "",
            "temperature": self.temperature,
            "created_at": fmt_datetime(self.created_at),
        }
