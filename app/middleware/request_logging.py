"""请求日志中间件。

提供统一的请求日志记录：
- 请求ID追踪
- 请求/响应日志
- 性能统计
"""

import time
from typing import Callable

from fastapi import FastAPI, Request
from starlette.middleware.base import BaseHTTPMiddleware

from ..core.logger import LoggerFactory, get_logger
from ..monitoring.prometheus import track_request

logger = get_logger(__name__)


def endpoint_label(request: Request) -> str:
    """取**路由模板**做标签，不取原始路径。

    原始路径带 ID（``/api/conversations/42``），直接当标签会让时序条数
    随数据量增长；路由没匹配上（404）时统一记 ``unmatched``。

    **这是唯一实现**：Prometheus 时序标签（第 117 轮）与用量台账计数键
    （第 122 轮）都调它。两处各写一份时，一边改成模板、另一边还在按原始
    路径记账，就会出现「指标是按接口的、账单是按请求的」这种对不上的账。
    """
    route = request.scope.get("route")
    return getattr(route, "path", None) or "unmatched"


def _track(request: Request, status: int, duration: float) -> None:
    """记录请求指标；指标失败不许影响请求本身。"""
    try:
        track_request(request.method, endpoint_label(request), status, duration)
    except Exception:  # noqa: BLE001
        logger.debug("请求指标记录失败", exc_info=True)


class RequestLoggingMiddleware(BaseHTTPMiddleware):
    """请求日志中间件。"""

    async def dispatch(self, request: Request, call_next: Callable):
        """处理请求。"""
        # 生成请求ID
        request_id = LoggerFactory.generate_request_id()
        request.state.request_id = request_id

        # 记录请求开始
        start_time = time.time()
        logger.info(
            f"请求开始: {request.method} {request.url.path}",
            extra={
                "request_id": request_id,
                "method": request.method,
                "path": request.url.path,
                "query_params": str(request.query_params),
                "client_host": request.client.host if request.client else "unknown",
            },
        )

        # 处理请求
        try:
            response = await call_next(request)

            # 计算耗时
            duration = time.time() - start_time
            _track(request, response.status_code, duration)

            # 记录请求完成
            logger.info(
                f"请求完成: {request.method} {request.url.path} - {response.status_code}",
                extra={
                    "request_id": request_id,
                    "method": request.method,
                    "path": request.url.path,
                    "status_code": response.status_code,
                    "duration_ms": round(duration * 1000, 2),
                },
            )

            # 添加请求ID到响应头
            response.headers["X-Request-ID"] = request_id

            return response

        except Exception as e:
            duration = time.time() - start_time
            _track(request, 500, duration)
            logger.error(
                f"请求异常: {request.method} {request.url.path} - {str(e)}",
                extra={
                    "request_id": request_id,
                    "method": request.method,
                    "path": request.url.path,
                    "duration_ms": round(duration * 1000, 2),
                    "error": str(e),
                },
                exc_info=True,
            )
            raise


def register_request_logging(app: FastAPI) -> None:
    """注册请求日志中间件。

    Args:
        app: FastAPI应用实例
    """
    app.add_middleware(RequestLoggingMiddleware)
