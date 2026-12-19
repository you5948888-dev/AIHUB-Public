"""异常处理中间件。

提供统一的异常处理机制：
- 捕获所有异常
- 记录异常日志
- 返回统一格式的错误响应
"""

import traceback
from typing import Callable

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from ..core.exceptions import BaseException, ErrorCode, ExceptionFactory
from ..core.logger import get_logger

logger = get_logger(__name__)


def register_exception_handlers(app: FastAPI) -> None:
    """注册异常处理器。

    Args:
        app: FastAPI应用实例
    """

    @app.exception_handler(BaseException)
    async def base_exception_handler(request: Request, exc: BaseException) -> JSONResponse:
        """处理自定义异常。

        日志里留全文、响应里只留一句话（``to_dict`` 净化），并把 ``request_id``
        一起下发——页面被截断之后，运维要靠这个号把日志里的完整原因捞回来。
        """
        request_id = getattr(request.state, "request_id", None)
        logger.warning(
            f"业务异常: {exc.message}",
            extra={
                "request_id": request_id,
                "error_code": exc.code,
                "path": request.url.path,
            },
        )
        return exc.to_response(request_id=request_id)

    @app.exception_handler(ValueError)
    async def value_error_handler(request: Request, exc: ValueError) -> JSONResponse:
        """处理参数错误。"""
        logger.warning(
            f"参数错误: {exc}",
            extra={
                "request_id": getattr(request.state, "request_id", None),
                "path": request.url.path,
            },
        )
        return JSONResponse(
            status_code=400,
            content={
                "status": "error",
                "code": ErrorCode.INVALID_PARAMS,
                "message": str(exc),
            },
        )

    @app.exception_handler(Exception)
    async def general_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        """处理未知异常。"""
        request_id = getattr(request.state, "request_id", "unknown")

        logger.error(
            f"未处理的异常: {exc}",
            extra={
                "request_id": request_id,
                "path": request.url.path,
                "traceback": traceback.format_exc(),
            },
            exc_info=True,
        )

        return JSONResponse(
            status_code=500,
            content={
                "status": "error",
                "code": ErrorCode.UNKNOWN_ERROR,
                "message": "服务器内部错误，请稍后重试",
                "request_id": request_id,
            },
        )
