"""核心模块测试：异常体系。"""

import sys
from pathlib import Path

import pytest
from fastapi.responses import JSONResponse

sys.path.insert(0, str(Path(__file__).parent.parent))

from app.core.exceptions import (
    BaseException,
    BusinessException,
    DatabaseException,
    ErrorCode,
    ExceptionFactory,
    ForbiddenException,
    LLMException,
    NotFoundException,
    RateLimitException,
    RetrievalException,
    UnauthorizedException,
    ValidationException,
)


class TestErrorCode:
    def test_codes_are_unique(self):
        codes = [getattr(ErrorCode, name) for name in dir(ErrorCode) if name.isupper()]
        assert len(codes) == len(set(codes))


class TestBaseException:
    def test_to_dict(self):
        exc = BaseException("出错了", code=1000, status_code=500)
        assert exc.to_dict() == {"status": "error", "code": 1000, "message": "出错了"}

    def test_to_dict_with_detail(self):
        exc = BaseException("出错了", detail={"field": "x"})
        assert exc.to_dict()["detail"] == {"field": "x"}

    def test_to_response(self):
        exc = NotFoundException("文档不存在")
        resp = exc.to_response()
        assert isinstance(resp, JSONResponse)
        assert resp.status_code == 404


class TestConcreteExceptions:
    def test_business_default_400(self):
        exc = BusinessException("业务错误")
        assert exc.status_code == 400

    def test_not_found_404(self):
        assert NotFoundException().status_code == 404
        assert NotFoundException().code == ErrorCode.NOT_FOUND

    def test_unauthorized_401(self):
        assert UnauthorizedException().status_code == 401

    def test_forbidden_403(self):
        assert ForbiddenException().status_code == 403

    def test_rate_limit_429(self):
        assert RateLimitException().status_code == 429

    def test_validation_is_business(self):
        exc = ValidationException()
        assert isinstance(exc, BusinessException)
        assert exc.code == ErrorCode.INVALID_PARAMS

    def test_llm_503(self):
        assert LLMException().status_code == 503

    def test_retrieval_500(self):
        assert RetrievalException().status_code == 500

    def test_database_500(self):
        assert DatabaseException().status_code == 500


class TestExceptionFactory:
    def test_business(self):
        exc = ExceptionFactory.business("查询不能为空", ErrorCode.QUERY_EMPTY)
        assert isinstance(exc, BusinessException)
        assert exc.code == ErrorCode.QUERY_EMPTY
        assert exc.status_code == 400

    def test_not_found(self):
        exc = ExceptionFactory.not_found("文档不存在", detail={"doc_id": "1"})
        assert isinstance(exc, NotFoundException)
        assert exc.detail == {"doc_id": "1"}

    def test_validation(self):
        exc = ExceptionFactory.validation("参数错误")
        assert isinstance(exc, ValidationException)

    def test_llm_error(self):
        exc = ExceptionFactory.llm_error()
        assert isinstance(exc, LLMException)

    def test_wrap_exception_passthrough(self):
        inner = NotFoundException()
        assert ExceptionFactory.wrap_exception(inner) is inner

    def test_wrap_exception_wraps_unknown(self):
        inner = ValueError("boom")
        wrapped = ExceptionFactory.wrap_exception(inner)
        assert isinstance(wrapped, BaseException)
        assert "boom" in wrapped.message


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
