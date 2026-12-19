"""演示文稿模型。

幻灯片内容以 JSON 存放而非拆表：一次生成的幻灯片是一个整体，
编辑时整体替换即可，拆成多行反而要处理顺序与事务一致性。
"""

from datetime import datetime

from sqlalchemy import Column, DateTime, Integer, String, Text

from ..core.database import Base
from ..utils.helpers import utc_now
from .base import fmt_datetime, parse_json_array

# 主题配色预设：key -> (展示名, 主色, 辅色, 背景, 正文色)
PPT_THEMES = {
    "blue": ("商务蓝", "#3b6ef5", "#6b8ff8", "#ffffff", "#1f2329"),
    "green": ("清新绿", "#0f9d76", "#4cc39c", "#ffffff", "#1f2329"),
    "purple": ("雅致紫", "#7c5cf0", "#a78bfa", "#ffffff", "#1f2329"),
    "dark": ("深色", "#5b8cff", "#8b5cf6", "#12161f", "#e7eaf3"),
    "mono": ("简约黑白", "#1f2329", "#6b7280", "#ffffff", "#1f2329"),
    "warm": ("暖橙", "#e07a3f", "#f0a868", "#fffdfa", "#2a1f17"),
    "ocean": ("深海青", "#0e7490", "#22a7c4", "#f7fcfd", "#12303a"),
}


class Presentation(Base):
    """一份演示文稿。"""

    __tablename__ = "presentations"

    id = Column(Integer, primary_key=True, autoincrement=True)
    title = Column(String(200), nullable=False)
    topic = Column(Text, nullable=True)  # 生成时的原始主题描述
    theme = Column(String(20), default="blue")
    template_key = Column(String(50), nullable=True)  # 套用的模板（决定版式与风格）
    slides_json = Column(Text, nullable=True)  # [{title, points[], notes, layout}]
    slide_count = Column(Integer, default=0)
    model = Column(String(100), nullable=True)
    created_at = Column(DateTime, default=utc_now, index=True)
    updated_at = Column(DateTime, default=utc_now, onupdate=utc_now)

    def to_dict(self, with_slides: bool = True) -> dict:
        """序列化为字典。"""
        data = {
            "id": self.id,
            "title": self.title,
            "topic": self.topic or "",
            "theme": self.theme or "blue",
            "template_key": self.template_key or "",
            "slide_count": self.slide_count or 0,
            "model": self.model or "",
            "created_at": fmt_datetime(self.created_at),
            "updated_at": fmt_datetime(self.updated_at),
        }
        if with_slides:
            data["slides"] = parse_json_array(self.slides_json)
        return data
