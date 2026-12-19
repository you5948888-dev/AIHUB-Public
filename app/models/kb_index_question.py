"""知识库索引问题：问题 → 精准内容 的显式映射。"""

from sqlalchemy import Column, DateTime, Integer, String, Text

from ..core.database import Base
from ..utils.helpers import utc_now

# 索引问题的来源
INDEX_QUESTION_SOURCES = {
    "manual": "手动添加",
    "ai": "AI 生成",
    "import": "批量导入",
}

# 绑定类型：索引问题的答案从哪来
BIND_TYPES = {
    "none": "未绑定",
    "document": "绑定整篇文档",
    "chunk": "绑定文档段落",
}


class KBIndexQuestion(Base):
    """索引问题。

    与向量检索互补：向量检索靠**语义相似**，索引问题靠**显式确认的映射**。

    适用场景：问法固定、答案明确的条目（「服务默认端口是多少」「保修期多久」）。
    这类问题直接命中索引问题，比向量召回更准也更快——不会因为措辞差异
    召回一堆语义相近但不对症的段落。

    答案有两种来源：直接写（``answer``），或**绑定到文档段落**。
    绑定后可以从源段落一键同步内容，文档更新时也能追溯出处。
    """

    __tablename__ = "kb_index_questions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    knowledge_base_id = Column(Integer, nullable=True, index=True)  # 空值视为默认库
    question = Column(String(500), nullable=False)  # 索引问题文本
    answer = Column(Text, nullable=False)  # 命中后直接返回的内容
    document_id = Column(Integer, nullable=True)  # 绑定的文档
    chunk_index = Column(Integer, nullable=True)  # 绑定的段落序号（0 起）
    bind_type = Column(String(20), default="none")  # none / document / chunk
    source = Column(String(20), default="manual")  # manual / ai / import
    enabled = Column(Integer, default=1)
    hit_count = Column(Integer, default=0)  # 命中次数，用于识别高频问题
    remark = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=utc_now)
    updated_at = Column(DateTime, default=utc_now, onupdate=utc_now)

    def to_dict(self) -> dict:
        """序列化为字典。"""
        return {
            "id": self.id,
            "knowledge_base_id": self.knowledge_base_id,
            "question": self.question,
            "answer": self.answer,
            "document_id": self.document_id,
            "chunk_index": self.chunk_index,
            "bind_type": self.bind_type or "none",
            "bind_type_name": BIND_TYPES.get(self.bind_type or "none", "未绑定"),
            "bound": bool(self.document_id),
            "source": self.source or "manual",
            "source_name": INDEX_QUESTION_SOURCES.get(self.source or "manual", "手动添加"),
            "enabled": bool(self.enabled),
            "hit_count": self.hit_count or 0,
            "remark": self.remark,
            "created_at": self.created_at.strftime("%Y-%m-%d %H:%M") if self.created_at else None,
            "updated_at": self.updated_at.strftime("%Y-%m-%d %H:%M") if self.updated_at else None,
        }
