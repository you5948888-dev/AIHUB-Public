"""知识库 ↔ 标签 的关联。

参考站的知识库列表有「标签」一列，标签本身在「业务管理 → 标签管理」里维护
（``analysis_tags``）。这里只存绑定关系：

- 一个知识库可以有多个标签，一个标签也可以用在不同知识库上（多对多）；
- 删知识库时只删它自己的绑定，标签本身要留着（别的库还在用）。

同一对 (knowledge_base_id, tag_id) 只允许一条 —— 应用层有查重，
但并发下仍可能插重，DB 约束才是可靠的那道闸。
"""

from sqlalchemy import Column, DateTime, Integer, UniqueConstraint

from ..core.database import Base
from ..utils.helpers import utc_now


class KBCTagLink(Base):
    """知识库 ↔ 标签 绑定。"""

    __tablename__ = "kb_tag_links"
    __table_args__ = (
        UniqueConstraint("knowledge_base_id", "tag_id", name="uq_kb_tag_link"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    knowledge_base_id = Column(Integer, nullable=False, index=True)
    tag_id = Column(Integer, nullable=False, index=True)
    created_at = Column(DateTime, default=utc_now, index=True)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "knowledge_base_id": self.knowledge_base_id,
            "tag_id": self.tag_id,
        }
