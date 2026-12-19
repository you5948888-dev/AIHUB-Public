"""异常工厂模块。

提供统一的异常处理机制：
- 自定义异常体系
- 异常分类与编码
- 统一错误响应格式
- 异常堆栈追踪
"""

from __future__ import annotations

import re
from typing import Any, Optional

from fastapi.responses import JSONResponse

#: 这些标记之后是驱动/ORM 的正文：SQL、绑定参数、表名列名，甚至数据值本身。
#: 它们属于日志，不属于页面（第 142 轮 W93）。
LEAK_MARKERS: tuple[str, ...] = (
    "[sql:",
    "[parameters:",
    "[cell text:",
    "(background on this error",
)
#: 形如 ``(sqlite3.OperationalError)`` / ``(builtins.str)`` 的**技术限定名括号**：
#: SQLAlchemy 用它开头写驱动正文，**从这里往后整段都是驱动的话**，含表名与列名
#: （``no such table: agent_runs``）。所以是「从这里切掉」，不是「删掉这个词」。
#: 只认全字母/下划线的点分名，URL 与数字里的点不会被误伤。
_TECH_TOKEN = re.compile(r"\([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+\)")
#: 切掉技术正文后留在句尾的这些符号没有意义。
_TRAILING = " \t\r\n:：,，;；.。-—"

#: 下发给页面的说明最长这么多字符（与第 141 轮 ``history_error`` 同一口径）。
PUBLIC_MESSAGE_LIMIT = 200
PUBLIC_MESSAGE_NOTE = "（完整原因已记入服务端日志）"


def sanitize_public_message(
    message: str,
    *,
    limit: int = PUBLIC_MESSAGE_LIMIT,
    with_note: bool = True,
) -> str:
    """把要下发给页面的异常说明收成一行、去掉技术正文、限长。

    干净的一句话原样返回、**不追加注脚**：注脚是给「这里删过东西」用的，
    「先改口令」这类本来就该给用户看的消息一旦带上注脚，第 132 轮那条
    ``body["message"] == "先改口令"`` 的断言会立刻变红。
    """
    text = message or ""
    lowered = text.lower()
    cut = len(lowered)
    for marker in LEAK_MARKERS:
        index = lowered.find(marker)
        if index != -1:
            cut = min(cut, index)
    token = _TECH_TOKEN.search(text)
    if token is not None:
        cut = min(cut, token.start())
    one_line = " ".join(text[:cut].split()).rstrip(_TRAILING)
    changed = one_line != text
    if len(one_line) > limit:
        one_line = one_line[:limit].rstrip(_TRAILING) + "…"
        changed = True
    return f"{one_line}{PUBLIC_MESSAGE_NOTE}" if changed and with_note else one_line


def with_request_id(message: str, request_id: Optional[str]) -> str:
    """把请求号补进注脚那句「已记入服务端日志」里。

    「完整原因在日志里」这句话，用户拿不到请求号就兑现不了——所以号必须出现在
    他能看到的那一行上，而不只是 JSON 里的一个字段。
    """
    if not request_id or not message.endswith(PUBLIC_MESSAGE_NOTE):
        return message
    return f"{message[: -1]}，请求号 {request_id}）"


class ErrorCode:
    """错误码定义。"""

    # 通用错误 (1xxx)
    UNKNOWN_ERROR = 1000
    INVALID_PARAMS = 1001
    NOT_FOUND = 1002
    UNAUTHORIZED = 1003
    FORBIDDEN = 1004
    RATE_LIMITED = 1005

    # 业务错误 (2xxx)
    QUERY_TOO_LONG = 2001
    QUERY_EMPTY = 2002
    DOCUMENT_NOT_FOUND = 2003
    DOCUMENT_PARSE_ERROR = 2004
    KNOWLEDGE_BASE_ERROR = 2005

    # LLM错误 (3xxx)
    LLM_TIMEOUT = 3001
    LLM_RATE_LIMIT = 3002
    LLM_INVALID_RESPONSE = 3003
    LLM_API_ERROR = 3004

    # 检索错误 (4xxx)
    RETRIEVAL_ERROR = 4001
    VECTORSTORE_ERROR = 4002
    RERANKER_ERROR = 4003

    # 系统错误 (5xxx)
    DATABASE_ERROR = 5001
    CACHE_ERROR = 5002
    CONFIG_ERROR = 5003
    EXTERNAL_SERVICE_ERROR = 5004


class BaseException(Exception):
    """基础异常类。"""

    #: 这一类的 message 里会带异常正文（SQL、驱动名）。只有数据库异常确实如此。
    leak_prone = False

    def __init__(
        self,
        message: str,
        code: int = ErrorCode.UNKNOWN_ERROR,
        status_code: int = 500,
        detail: Optional[Any] = None,
    ):
        """初始化异常。

               Args:
                   message: 错误消息
                   code: 错误码
                   status_code: HTTP状态码
        detail: 详细信息
        """
        self.message = message
        self.code = code
        self.status_code = status_code
        self.detail = detail
        super().__init__(message)

    def to_dict(self, *, request_id: Optional[str] = None) -> dict[str, Any]:
        """转换为字典格式。

        ``leak_prone`` 的异常在下发前过一道净化：SQL 正文、绑定参数、驱动名
        留在日志里（``exception_handler`` 打的仍是全文），页面只拿一句话。
        给了 ``request_id`` 就同时补进响应字段和那句话的注脚里。
        """
        if self.leak_prone:
            message = sanitize_public_message(self.message)
            detail = (
                sanitize_public_message(self.detail, with_note=False)
                if isinstance(self.detail, str)
                else self.detail
            )
        else:
            message, detail = self.message, self.detail
        result = {
            "status": "error",
            "code": self.code,
            "message": with_request_id(message, request_id),
        }
        if request_id:
            result["request_id"] = request_id
        if detail is not None:
            result["detail"] = detail
        return result

    def to_response(
        self,
        headers: Optional[dict] = None,
        extra: Optional[dict] = None,
        request_id: Optional[str] = None,
    ) -> JSONResponse:
        """转换为FastAPI JSONResponse。

        ``extra`` 只补新字段，**不能覆盖** ``status`` / ``code`` / ``message``：
        一旦允许覆盖，中间件传一个笔误就能把 401 的响应体写成 400 的语义，
        而 HTTP 状态码仍是 401——比手拼两套响应体更难查。
        """
        body = self.to_dict(request_id=request_id)
        if extra:
            for key, value in extra.items():
                body.setdefault(key, value)
        return JSONResponse(
            status_code=self.status_code,
            content=body,
            headers=headers,
        )


class BusinessException(BaseException):
    """业务异常。"""

    def __init__(
        self,
        message: str,
        code: int = ErrorCode.UNKNOWN_ERROR,
        detail: Optional[Any] = None,
    ):
        super().__init__(message, code, 400, detail)


class NotFoundException(BaseException):
    """资源不存在异常。"""

    def __init__(
        self,
        message: str = "资源不存在",
        code: int = ErrorCode.NOT_FOUND,
        detail: Optional[Any] = None,
    ):
        super().__init__(message, code, 404, detail)


class UnauthorizedException(BaseException):
    """未授权异常。"""

    def __init__(
        self,
        message: str = "未授权访问",
        code: int = ErrorCode.UNAUTHORIZED,
        detail: Optional[Any] = None,
    ):
        super().__init__(message, code, 401, detail)


class ForbiddenException(BaseException):
    """禁止访问异常。"""

    def __init__(
        self,
        message: str = "禁止访问",
        code: int = ErrorCode.FORBIDDEN,
        detail: Optional[Any] = None,
    ):
        super().__init__(message, code, 403, detail)


class RateLimitException(BaseException):
    """限流异常。"""

    def __init__(
        self,
        message: str = "请求过于频繁，请稍后重试",
        code: int = ErrorCode.RATE_LIMITED,
        detail: Optional[Any] = None,
    ):
        super().__init__(message, code, 429, detail)


class ValidationException(BusinessException):
    """参数验证异常。"""

    def __init__(
        self,
        message: str = "参数验证失败",
        code: int = ErrorCode.INVALID_PARAMS,
        detail: Optional[Any] = None,
    ):
        super().__init__(message, code, detail)


class LLMException(BaseException):
    """LLM服务异常。"""

    def __init__(
        self,
        message: str = "LLM服务异常",
        code: int = ErrorCode.LLM_API_ERROR,
        detail: Optional[Any] = None,
    ):
        super().__init__(message, code, 503, detail)


class RetrievalException(BaseException):
    """检索异常。"""

    def __init__(
        self,
        message: str = "检索服务异常",
        code: int = ErrorCode.RETRIEVAL_ERROR,
        detail: Optional[Any] = None,
    ):
        super().__init__(message, code, 500, detail)


class DatabaseException(BaseException):
    """数据库异常。"""

    #: 驱动正文里带 SQL、绑定参数与表名列名，下发前必须净化（第 142 轮 W93）。
    leak_prone = True

    def __init__(
        self,
        message: str = "数据库异常",
        code: int = ErrorCode.DATABASE_ERROR,
        detail: Optional[Any] = None,
    ):
        super().__init__(message, code, 500, detail)


class ExceptionFactory:
    """异常工厂类。

    使用示例：
        # 抛出业务异常
        raise ExceptionFactory.business("查询不能为空", ErrorCode.QUERY_EMPTY)

        # 抛出未找到异常
        raise ExceptionFactory.not_found("文档不存在", detail={"doc_id": "123"})

        # 包装未知异常
        try:
            risky_operation()
        except Exception as e:
            raise ExceptionFactory.wrap_exception(e)
    """

    @staticmethod
    def business(
        message: str,
        code: int = ErrorCode.UNKNOWN_ERROR,
        detail: Optional[Any] = None,
    ) -> BusinessException:
        """创建业务异常。"""
        return BusinessException(message, code, detail)

    @staticmethod
    def not_found(
        message: str = "资源不存在",
        code: int = ErrorCode.NOT_FOUND,
        detail: Optional[Any] = None,
    ) -> NotFoundException:
        """创建未找到异常。"""
        return NotFoundException(message, code, detail)

    @staticmethod
    def unauthorized(
        message: str = "未授权访问",
        code: int = ErrorCode.UNAUTHORIZED,
        detail: Optional[Any] = None,
    ) -> UnauthorizedException:
        """创建未授权异常。"""
        return UnauthorizedException(message, code, detail)

    @staticmethod
    def forbidden(
        message: str = "禁止访问",
        code: int = ErrorCode.FORBIDDEN,
        detail: Optional[Any] = None,
    ) -> ForbiddenException:
        """创建禁止访问异常。"""
        return ForbiddenException(message, code, detail)

    @staticmethod
    def rate_limited(
        message: str = "请求过于频繁，请稍后重试",
        code: int = ErrorCode.RATE_LIMITED,
        detail: Optional[Any] = None,
    ) -> RateLimitException:
        """创建限流异常。"""
        return RateLimitException(message, code, detail)

    @staticmethod
    def validation(
        message: str = "参数验证失败",
        code: int = ErrorCode.INVALID_PARAMS,
        detail: Optional[Any] = None,
    ) -> ValidationException:
        """创建验证异常。"""
        return ValidationException(message, code, detail)

    @staticmethod
    def llm_error(
        message: str = "LLM服务异常",
        code: int = ErrorCode.LLM_API_ERROR,
        detail: Optional[Any] = None,
    ) -> LLMException:
        """创建LLM异常。"""
        return LLMException(message, code, detail)

    @staticmethod
    def retrieval_error(
        message: str = "检索服务异常",
        code: int = ErrorCode.RETRIEVAL_ERROR,
        detail: Optional[Any] = None,
    ) -> RetrievalException:
        """创建检索异常。"""
        return RetrievalException(message, code, detail)

    @staticmethod
    def database_error(
        message: str = "数据库异常",
        code: int = ErrorCode.DATABASE_ERROR,
        detail: Optional[Any] = None,
    ) -> DatabaseException:
        """创建数据库异常。"""
        return DatabaseException(message, code, detail)

    @staticmethod
    def wrap_exception(
        exception: Exception,
        message: Optional[str] = None,
    ) -> BaseException:
        """包装未知异常。

        如果已经是BaseException则直接返回，否则包装为BaseException。
        """
        if isinstance(exception, BaseException):
            return exception

        wrapped = BaseException(
            message=message or f"系统内部错误: {str(exception)}",
            code=ErrorCode.UNKNOWN_ERROR,
            status_code=500,
            detail=str(exception),
        )
        # 这条 message/detail 就是异常正文本身，和数据库异常同一类下发风险。
        wrapped.leak_prone = True
        return wrapped
