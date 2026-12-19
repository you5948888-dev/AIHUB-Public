"""索引问题与文档段落的绑定关系。

**多对多**：一个索引问题可以绑定多个文档段落，一个段落也可以被多个索引问题引用。

为什么要独立成表而不是在索引问题上存字段：
- 同一个问题可能在不同文档里都有对应的精准段落（如「端口是多少」在部署手册与
  运维手册里都有答案）
- 删除知识库时，**只应删除该库相关的绑定**，索引问题本身要保留——
  它可能还绑着其他库的段落
"""

from sqlalchemy import Column, DateTime, Integer, String, UniqueConstraint

from ..core.database import Base
from ..utils.helpers import utc_now


class KBIndexQuestionLink(Base):
    """索引问题 ↔ 文档段落 的绑定。

    同一对 (question_id, document_id, chunk_index) 只允许存在一条——
    应用层虽然有查重，但**并发下仍可能插入重复**，DB 约束才是可靠的那道闸。
    """

    __tablename__ = "kb_index_question_links"
    __table_args__ = (UniqueConstraint("question_id", "document_id", "chunk_index", name="uq_index_question_chunk"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    question_id = Column(Integer, nullable=False, index=True)  # 索引问题 ID
    document_id = Column(Integer, nullable=False, index=True)  # 文档 ID
    chunk_index = Column(Integer, nullable=True)  # 段落序号；空表示绑定整篇
    # 冗余存库归属：删库时要快速筛出「该库相关的绑定」，
    # 否则得 join documents 表才能判断，多一次查询也更容易出错
    knowledge_base_id = Column(Integer, nullable=True, index=True)
    remark = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=utc_now)

    def to_dict(self) -> dict:
        """序列化为字典。"""
        return {
            "id": self.id,
            "question_id": self.question_id,
            "document_id": self.document_id,
            "chunk_index": self.chunk_index,
            "knowledge_base_id": self.knowledge_base_id,
            "remark": self.remark,
            "created_at": self.created_at.strftime("%Y-%m-%d %H:%M") if self.created_at else None,
        }
