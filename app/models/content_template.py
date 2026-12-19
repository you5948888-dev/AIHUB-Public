"""自定义内容模板。

内置模板是常量（`app/content/templates.py`），保证开箱可用；
这里存用户自己加的模板，支持增删改。

两者在列表接口里合并返回，用 `source` 区分：
内置的只读（避免误改后找不回来），自定义的可改可删。
"""

from sqlalchemy import Column, DateTime, Integer, String, Text

from ..core.database import Base
from ..utils.helpers import utc_now
from .base import parse_json

# 模板来源
TEMPLATE_SOURCES = {
    "builtin": "内置",
    "custom": "自定义",
}


class ContentTemplate(Base):
    """用户自定义的内容生成模板。"""

    __tablename__ = "content_templates"

    id = Column(Integer, primary_key=True, autoincrement=True)
    key = Column(String(64), nullable=False, unique=True, index=True)  # 唯一标识
    name = Column(String(200), nullable=False)
    category = Column(String(64), nullable=True)
    description = Column(Text, nullable=True)
    prompt = Column(Text, nullable=False)  # 用 {{变量}} 声明占位符
    icon = Column(String(20), nullable=True)
    enabled = Column(Integer, default=1)
    use_count = Column(Integer, default=0)
    #: 标题层级格式规格（JSON）。参考 UI 的「文本模板」弹窗可逐级设置
    #: 字体 / 字号 / 对齐 / 首行缩进 / 行间距；存在这里由「导出」消费。
    #: 为空表示用默认排版，不写死一份默认值到库里（否则「没设过」与
    #: 「设成了默认值」分不开）。
    format_spec_json = Column(Text, nullable=True)
    created_at = Column(DateTime, default=utc_now)
    updated_at = Column(DateTime, default=utc_now, onupdate=utc_now)

    def to_dict(self) -> dict:
        """序列化为字典。"""
        from ..content.templates import extract_variables

        return {
            "id": self.key,
            "key": self.key,
            "name": self.name,
            "category": self.category or "自定义",
            "description": self.description or "",
            "prompt": self.prompt,
            "icon": self.icon or "edit",
            # 变量由提示词自动解析，前端据此生成表单——新增模板无需改前端
            "variables": extract_variables(self.prompt or ""),
            "source": "custom",
            "source_name": TEMPLATE_SOURCES["custom"],
            "editable": True,
            "enabled": bool(self.enabled),
            "use_count": self.use_count or 0,
            # 没设过格式时是 None（而不是空 dict）：前者表示「用默认」，
            # 后者会被前端当成「设了一个空格式」。
            "format_spec": parse_json(self.format_spec_json) if self.format_spec_json else None,
            "created_at": self.created_at.strftime("%Y-%m-%d %H:%M") if self.created_at else None,
        }
