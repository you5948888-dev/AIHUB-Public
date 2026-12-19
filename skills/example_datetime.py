"""示例 Skill：日期时间。

演示可插拔 Skill 的写法——把这个文件放进 ``skills/`` 目录，
调用 ``POST /api/skills/reload`` 即可生效，不必改框架代码。

约定：
1. 继承 ``BaseSkill``，实现 ``execute``
2. 类属性 ``name`` 必填（唯一标识），``description`` 与 ``parameters`` 用于
   生成表单和 Function Calling 定义
3. 可选模块级 ``SKILL_CATEGORY`` 指定分类，默认 "custom"
"""

from datetime import datetime, timedelta, timezone
from typing import Any, Dict

from app.skills import BaseSkill, SkillParameter

# 分类：会显示在「技能」页的筛选里
SKILL_CATEGORY = "utility"


class DateTimeSkill(BaseSkill):
    """查询当前时间或做日期推算。"""

    name = "datetime"
    description = "查询当前日期时间，或推算若干天前后的日期"
    version = "1.0.0"
    parameters = [
        SkillParameter(
            name="offset_days",
            type="integer",
            description="相对今天的天数偏移，如 -7 表示一周前",
            required=False,
            default=0,
        ),
        SkillParameter(
            name="fmt",
            type="string",
            description="输出格式，默认 %Y-%m-%d %H:%M:%S",
            required=False,
            default="%Y-%m-%d %H:%M:%S",
        ),
    ]

    def execute(self, offset_days: int = 0, fmt: str = "%Y-%m-%d %H:%M:%S", **kwargs) -> Dict[str, Any]:
        try:
            days = int(offset_days or 0)
        except (TypeError, ValueError):
            return {"error": "offset_days 需要是整数"}

        now = datetime.now(timezone.utc).astimezone()
        target = now + timedelta(days=days)

        try:
            formatted = target.strftime(fmt or "%Y-%m-%d %H:%M:%S")
        except (ValueError, TypeError) as exc:
            return {"error": f"格式串无效: {exc}"}

        return {
            "datetime": formatted,
            "iso": target.isoformat(),
            "weekday": target.strftime("%A"),
            "offset_days": days,
            "timezone": str(target.tzinfo),
        }
