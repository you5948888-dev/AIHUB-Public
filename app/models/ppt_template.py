"""PPT 模板模型与内置模板。

此前所有幻灯片共用一套版式（封面 + 标题 + 列表），无论内容是汇报、
论文还是课件，长得都一样。模板库把「版式」和「风格」拆出来：

- **版式（layout）**：每一页按用途选择排版，封面 / 目录 / 章节 / 内容 /
  双栏 / 引用 / 结尾，各有各的结构
- **风格（style）**：字号、行高、对齐、装饰条、页码等视觉参数

内置模板用常量定义、不入库，这样升级后模板定义总是最新的；
用户自定义模板存库，两者在接口层合并返回。
"""

from datetime import datetime

from sqlalchemy import Column, DateTime, Integer, String, Text

from ..core.database import Base
from ..utils.helpers import utc_now
from .base import fmt_datetime

# 版式类型：key -> 展示名与用途
SLIDE_LAYOUTS = {
    "cover": ("封面页", "标题 + 副标题，用于开场"),
    "toc": ("目录页", "列出各章节，用于导览"),
    "section": ("章节页", "大标题 + 序号，用于分隔"),
    "content": ("内容页", "标题 + 要点列表，最常用"),
    "two_col": ("双栏页", "左右两栏对照，用于对比"),
    "quote": ("引用页", "大字引用或金句，用于强调"),
    "end": ("结尾页", "总结或致谢，用于收尾"),
}

# 内置模板：风格参数决定「长什么样」
BUILTIN_TEMPLATES = [
    {
        "key": "business",
        "name": "商务简报",
        "category": "商务",
        "description": "蓝白配色，标题带装饰条，适合工作汇报与方案宣讲",
        "theme": "blue",
        "style": {
            "title_size": 40,
            "body_size": 19,
            "line_height": 1.85,
            "align": "left",
            "decor": "bar",
            "show_pager": True,
            "accent_block": True,
        },
    },
    {
        "key": "academic",
        "name": "学术报告",
        "category": "学术",
        "description": "素雅配色，左对齐无装饰，适合论文答辩与学术交流",
        "theme": "purple",
        "style": {
            "title_size": 36,
            "body_size": 18,
            "line_height": 1.9,
            "align": "left",
            "decor": "line",
            "show_pager": True,
            "accent_block": False,
        },
    },
    {
        "key": "minimal",
        "name": "简约黑白",
        "category": "通用",
        "description": "极简黑白，大量留白，适合设计感要求高的场合",
        "theme": "mono",
        "style": {
            "title_size": 38,
            "body_size": 18,
            "line_height": 2.0,
            "align": "left",
            "decor": "none",
            "show_pager": True,
            "accent_block": False,
        },
    },
    {
        "key": "tech",
        "name": "科技风",
        "category": "科技",
        "description": "深色底 + 高亮色，适合产品发布与技术分享",
        "theme": "dark",
        "style": {
            "title_size": 42,
            "body_size": 19,
            "line_height": 1.8,
            "align": "left",
            "decor": "dot",
            "show_pager": True,
            "accent_block": True,
        },
    },
    {
        "key": "teaching",
        "name": "教学课件",
        "category": "教育",
        "description": "绿色系，字号偏大、行距宽松，适合课堂讲解",
        "theme": "green",
        "style": {
            "title_size": 38,
            "body_size": 22,
            "line_height": 2.1,
            "align": "left",
            "decor": "bar",
            "show_pager": True,
            "accent_block": False,
        },
    },
    {
        "key": "launch",
        "name": "产品发布",
        "category": "商务",
        "description": "居中排版、强调块明显，适合新品发布与路演",
        "theme": "blue",
        "style": {
            "title_size": 46,
            "body_size": 20,
            "line_height": 1.75,
            "align": "center",
            "decor": "none",
            "show_pager": False,
            "accent_block": True,
        },
    },
]


class PPTTemplate(Base):
    """用户自定义的演示文稿模板。"""

    __tablename__ = "ppt_templates"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(200), nullable=False, index=True)
    category = Column(String(50), nullable=True, index=True)
    description = Column(Text, nullable=True)
    theme = Column(String(20), default="blue")
    style_json = Column(Text, nullable=True)  # 风格参数
    based_on = Column(String(50), nullable=True)  # 基于哪个内置模板创建
    created_at = Column(DateTime, default=utc_now, index=True)
    updated_at = Column(DateTime, default=utc_now, onupdate=utc_now)

    def to_dict(self) -> dict:
        """序列化为字典。"""
        import json

        try:
            style = json.loads(self.style_json) if self.style_json else {}
        except Exception:  # noqa: BLE001
            style = {}
        return {
            "id": self.id,
            "key": f"custom:{self.id}",
            "name": self.name,
            "category": self.category or "自定义",
            "description": self.description or "",
            "theme": self.theme or "blue",
            "style": style,
            "is_builtin": False,
            "based_on": self.based_on or "",
            "created_at": fmt_datetime(self.created_at),
            "updated_at": fmt_datetime(self.updated_at),
        }


def builtin_templates() -> list:
    """返回内置模板（附带统一的字段结构）。"""
    items = []
    for tpl in BUILTIN_TEMPLATES:
        items.append({**tpl, "id": None, "is_builtin": True, "based_on": ""})
    return items


def find_template(key: str) -> dict:
    """按 key 查找模板（内置优先，其次自定义）。找不到返回默认模板。"""
    for tpl in builtin_templates():
        if tpl["key"] == key:
            return tpl

    if key and key.startswith("custom:"):
        try:
            tpl_id = int(key.split(":", 1)[1])
        except (TypeError, ValueError):
            return builtin_templates()[0]
        from ..core.database import DatabaseFactory

        with DatabaseFactory.session_scope() as session:
            row = session.query(PPTTemplate).filter(PPTTemplate.id == tpl_id).first()
            if row:
                return row.to_dict()

    return builtin_templates()[0]
