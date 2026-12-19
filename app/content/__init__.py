"""内容生成模块：模板库与提示词渲染。"""

from .templates import (
    CONTENT_TEMPLATES,
    LENGTH_PRESETS,
    TONE_PRESETS,
    extract_variables,
    get_template,
    list_categories,
    list_templates,
    render_prompt,
)

__all__ = [
    "CONTENT_TEMPLATES",
    "LENGTH_PRESETS",
    "TONE_PRESETS",
    "extract_variables",
    "get_template",
    "list_categories",
    "list_templates",
    "render_prompt",
]
