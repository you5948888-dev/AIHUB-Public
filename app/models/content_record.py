"""内容生成记录模型。"""

from datetime import datetime

from sqlalchemy import Column, DateTime, Integer, String, Text

from ..core.database import Base
from ..utils.helpers import utc_now
from .base import fmt_datetime, parse_json


class ContentRecord(Base):
    """一次内容生成的完整留痕。

    保留模板、填充参数与实际输出，用于「生成记录」页的回看与复用——
    主流内容生成产品都会保留历史，让用户能直接复用上次的参数再生成一次。
    """

    __tablename__ = "content_records"

    id = Column(Integer, primary_key=True, autoincrement=True)
    template_id = Column(String(50), nullable=False, index=True)
    template_name = Column(String(100), nullable=True)
    category = Column(String(30), nullable=True, index=True)
    params_json = Column(Text, nullable=True)  # 填充的变量与软参数
    output = Column(Text, nullable=True)  # 生成的正文
    model = Column(String(100), nullable=True)
    char_count = Column(Integer, default=0)
    elapsed_ms = Column(Integer, default=0)
    created_at = Column(DateTime, default=utc_now, index=True)
    # 软删除（第 56 轮）：进回收站可恢复，永久删除时才真删。
    deleted_at = Column(DateTime, nullable=True, index=True)

    def to_dict(self, with_output: bool = True) -> dict:
        """序列化为字典；列表场景可关闭 output 以减小载荷。"""
        data = {
            "id": self.id,
            "template_id": self.template_id,
            "template_name": self.template_name,
            "category": self.category,
            "params": parse_json(self.params_json) if self.params_json else {},
            "model": self.model,
            "char_count": self.char_count or 0,
            "elapsed_ms": self.elapsed_ms or 0,
            "created_at": fmt_datetime(self.created_at),
        }
        if with_output:
            data["output"] = self.output or ""
        return data
