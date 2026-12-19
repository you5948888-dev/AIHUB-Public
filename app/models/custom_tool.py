"""自定义工具。

内置工具是**代码**（只读，随项目发布）；自定义工具是**配置**（可增删改）。

刻意**不提供「任意代码执行」类型**：服务端跑用户提交的代码风险太高。
配置式的 HTTP 工具与模板工具已能覆盖大多数需求，且边界清晰、可审计。
"""

from sqlalchemy import Column, DateTime, Integer, String, Text

from ..core.database import Base
from ..utils.helpers import utc_now

# 工具类型：决定执行方式与配置结构
TOOL_TYPES = {
    "http": "HTTP 请求：调用外部 API，把响应交给模型",
    "template": "文本模板：对输入做替换与拼接，适合格式化输出",
}

# 工具来源
TOOL_SOURCES = {
    "builtin": "内置",
    "custom": "自定义",
}


class CustomTool(Base):
    """用户自定义的工具。"""

    __tablename__ = "custom_tools"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(64), nullable=False, unique=True, index=True)  # 唯一标识，模型按此调用
    description = Column(Text, nullable=False)  # 模型据此判断何时该调这个工具
    tool_type = Column(String(20), default="http")  # http / template
    # 参数定义：[{name,type,description,required,default}]
    parameters_json = Column(Text, nullable=True)
    # 类型相关配置：
    #   http     -> {url, method, headers, timeout, body_template}
    #   template -> {template}
    config_json = Column(Text, nullable=True)
    enabled = Column(Integer, default=1)
    call_count = Column(Integer, default=0)
    created_at = Column(DateTime, default=utc_now)
    updated_at = Column(DateTime, default=utc_now, onupdate=utc_now)

    def to_dict(self) -> dict:
        """序列化为字典。"""
        import json

        def _load(raw):
            if not raw:
                return {}
            try:
                return json.loads(raw) or {}
            except (ValueError, TypeError):
                return {}

        params = _load(self.parameters_json)
        if not isinstance(params, list):
            params = []

        return {
            "name": self.name,
            "description": self.description,
            "tool_type": self.tool_type or "http",
            "tool_type_name": TOOL_TYPES.get(self.tool_type or "http", ""),
            "parameters": params,
            "config": _load(self.config_json),
            "source": "custom",
            "source_name": TOOL_SOURCES["custom"],
            "editable": True,
            "enabled": bool(self.enabled),
            "call_count": self.call_count or 0,
            "created_at": self.created_at.strftime("%Y-%m-%d %H:%M") if self.created_at else None,
        }
