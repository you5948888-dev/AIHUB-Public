"""中间件模块。

提供统一的中间件注册功能：
- 异常处理中间件
- 请求日志中间件
- 限流中间件
- 鉴权中间件
"""

from .auth import register_auth
from .exception_handler import register_exception_handlers
from .rate_limit import register_rate_limit
from .request_logging import register_request_logging

__all__ = [
    "register_auth",
    "register_exception_handlers",
    "register_request_logging",
    "register_rate_limit",
]
