"""知识库模型。

原实现是单库（文档表没有归属字段），无法按业务线或场景隔离数据。
这里引入知识库实体，文档归属于某个知识库，检索时按库过滤。
"""

from datetime import datetime

from sqlalchemy import Column, DateTime, Integer, String, Text

from ..core.database import Base
from ..utils.helpers import utc_now
from .base import fmt_datetime

# 默认知识库 ID：历史文档没有归属，统一挂到它下面，避免数据「无主」
DEFAULT_KB_ID = 1

#: 知识库「类型」的展示名（第 211 轮）。参考站这一列显示的是**来源类型**
#: （本地文件 / 网页导入 / …），不是「默认库还是自建库」。
#: 目前平台只有本地上传一种入口，所以默认值就是 local。
KB_SOURCE_TEXT = {
    "local": "本地文件",
    "url": "网页导入",
    "kb": "知识库同步",
}


class KnowledgeBase(Base):
    """一个知识库。"""

    __tablename__ = "knowledge_bases"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(200), nullable=False, index=True)
    description = Column(Text, nullable=True)
    embedding_model = Column(String(100), nullable=True)  # 留空用全局默认
    chunk_size = Column(Integer, default=500)
    chunk_overlap = Column(Integer, default=50)
    status = Column(String(20), default="active")  # active / archived
    doc_count = Column(Integer, default=0)
    is_default = Column(Integer, default=0)  # 1 表示内置默认库，不允许删除
    # 第 198 轮：列表里的「创建人」列（参考站有这一列）。鉴权关闭时为空，界面显示「—」。
    created_by = Column(String(100), nullable=True)
    #: 第 207 轮：参考站「生成段落索引问题」那一组开关 —— none / full（全文摘要）/ segment（分段摘要）
    index_question_mode = Column(String(20), default="none", nullable=True)
    #: 第 211 轮：知识库的来源类型（列表「类型」列）—— local 本地文件 / url 网页导入 / kb 知识库同步。
    #: 不是「默认库还是自建库」：那个信息在名称旁的「默认」标签里。
    source = Column(String(20), default="local", nullable=True)
    created_at = Column(DateTime, default=utc_now, index=True)
    updated_at = Column(DateTime, default=utc_now, onupdate=utc_now)

    def to_dict(self) -> dict:
        """序列化为字典。"""
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description or "",
            "embedding_model": self.embedding_model or "",
            "chunk_size": self.chunk_size or 500,
            "chunk_overlap": self.chunk_overlap or 50,
            "status": self.status or "active",
            "doc_count": self.doc_count or 0,
            "is_default": bool(self.is_default),
            "created_by": self.created_by or "",
            "index_question_mode": self.index_question_mode or "none",
            "source": self.source or "local",
            "source_text": KB_SOURCE_TEXT.get(self.source or "local", self.source or ""),
            "created_at": fmt_datetime(self.created_at),
            "updated_at": fmt_datetime(self.updated_at),
        }
