"""列表排序工具。

**为什么用白名单而不是直接拼字段名**：``sort_by`` 来自查询参数，
如果直接 ``getattr(Model, sort_by)``，攻击者可以传任意属性名——
轻则报错泄露表结构，重则触发意外的关联加载。

白名单把可选字段**显式列出**，传别的就忽略并回落到默认排序。
多写几行，换的是「不可能出安全问题」。
"""

from typing import Any, Dict, Optional

from sqlalchemy.orm import Query as SAQuery


def apply_sort(
    query: SAQuery,
    model: Any,
    sort_by: Optional[str],
    order: Optional[str],
    allowed: Dict[str, Any],
    default: Any,
) -> SAQuery:
    """按白名单给查询加排序。

    Args:
        query: SQLAlchemy 查询
        model: 模型类（保留参数，便于将来按模型做差异化处理）
        sort_by: 请求的排序字段
        order: 请求的方向（asc / desc）
        allowed: **白名单**：``{"字段名": 模型的列对象}``
        default: 默认排序表达式（字段不在白名单时使用）

    Returns:
        加好排序的查询

    注意 ``order`` 只认 ``asc``，其余一律按降序——
    与其报错不如静默回落，列表页不该因为一个参数拼错就 500。
    """
    col = allowed.get((sort_by or "").strip())
    if col is None:
        return query.order_by(default)

    return query.order_by(col.asc() if (order or "").lower() == "asc" else col.desc())
