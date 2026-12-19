"""模型公共抽象与工具。

提供：
- get_mixin: 常用字段基类，避免重复定义 created_at / is_active 等
- parse_json: 解析 metadata_json 的通用工具
"""

from datetime import datetime
from typing import Any, Optional

from ..core.database import Base  # noqa: F401  (供各模型复用同一声明式基类)


def parse_json(raw: Optional[str]) -> dict:
    """解析 JSON 字符串，失败时返回空字典。"""
    if not raw:
        return {}
    import json

    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def parse_json_array(raw: Optional[str]) -> list:
    """解析 JSON **数组**字符串，失败或非数组时返回空列表。

    与 ``parse_json`` 的区别：后者只接受对象，遇到数组会静默返回空字典。
    事件流、样本标签、模型列表这类字段存的就是数组，
    用 ``parse_json`` 解析会**静默丢成空**——看起来像「没数据」，
    实则是解析器不匹配，极难排查。
    """
    if not raw:
        return []
    import json

    try:
        data = json.loads(raw)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def fmt_datetime(value: Any) -> Optional[str]:
    """将 datetime 序列化为 ISO 字符串，空值返回 None。"""
    if value is None:
        return None
    return value.isoformat()
