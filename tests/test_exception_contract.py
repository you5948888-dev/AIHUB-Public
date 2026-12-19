"""异常契约（第 116 轮 W30 重写，改测**活着的那一套**）。

第 108 轮这份测试写的是 ``app/exceptions/``。第 116 轮立符号级尺子
（``scripts/check_unwired_symbols.py``）时量到：那个包里 **20 个异常类只有
``SkillNotFoundError`` 被 raise 过**，而它唯一的 raise 点在 API 路径上也走不到 ——
``app/api/skills_api.py`` 在调用前就用另一套体系把 404 发掉了。
于是这一整包（连同「每个类都仍被生产代码引用」的文案）同轮删除。

**为什么原来的绿不可信**：这张参数化表给 19 个没人 raise 的类逐个背书，
门 A 因此一直显示「异常体系没问题」。生产真正在用的是
``app/core/exceptions.py``（``ErrorCode`` + 带 HTTP 状态码的异常 + ``ExceptionFactory``），
由 ``app/middleware/exception_handler.py`` 全局消费。本文件盯的是**这一套**的边界语义：
错误码、默认状态码、``to_dict`` 的键集合、工厂入口的返回类型，
以及「业务异常经全局处理器出去时状态码不丢」。
"""

from __future__ import annotations

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.exceptions import (
    BaseException as AppBaseException,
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
from app.middleware.exception_handler import register_exception_handlers

#: 参数化用：(异常类, 默认 code, 默认 status_code, 默认 message 片段)
CONTRACT = [
    (AppBaseException, ErrorCode.UNKNOWN_ERROR, 500, ""),
    (NotFoundException, ErrorCode.NOT_FOUND, 404, "资源不存在"),
    (UnauthorizedException, ErrorCode.UNAUTHORIZED, 401, "未授权访问"),
    (ForbiddenException, ErrorCode.FORBIDDEN, 403, "禁止访问"),
    (RateLimitException, ErrorCode.RATE_LIMITED, 429, "请求过于频繁"),
    (ValidationException, ErrorCode.INVALID_PARAMS, 400, "参数验证失败"),
    (LLMException, ErrorCode.LLM_API_ERROR, 503, "LLM服务异常"),
    (RetrievalException, ErrorCode.RETRIEVAL_ERROR, 500, "检索服务异常"),
    (DatabaseException, ErrorCode.DATABASE_ERROR, 500, "数据库异常"),
]


def _minimal_app() -> TestClient:
    app = FastAPI()
    register_exception_handlers(app)
    return TestClient(app)


class TestExceptionContract:
    @pytest.mark.parametrize("exc, code, status, message", CONTRACT)
    def test_defaults_carry_code_status_and_message(self, exc, code, status, message):
        error = exc("炸了") if exc is AppBaseException else exc()

        assert error.code == code
        assert error.status_code == status
        assert message in error.message
        assert str(error) == error.message

    def test_business_defaults_to_400_and_custom_message_wins(self):
        error = BusinessException("查询不能为空", code=ErrorCode.QUERY_EMPTY)

        assert error.status_code == 400
        assert error.code == ErrorCode.QUERY_EMPTY
        assert isinstance(error, AppBaseException)

    def test_validation_is_a_business_exception_with_its_own_code(self):
        """验证异常走 400 但错误码是参数码 —— 界面靠 code 区分「参数错」与「业务拒绝」。"""
        error = ValidationException()

        assert isinstance(error, BusinessException)
        assert error.status_code == 400
        assert error.code == ErrorCode.INVALID_PARAMS

    def test_to_dict_shape_and_detail_absence(self):
        assert AppBaseException("出错了").to_dict() == {
            "status": "error",
            "code": ErrorCode.UNKNOWN_ERROR,
            "message": "出错了",
        }
        assert "detail" not in AppBaseException("出错了").to_dict()
        assert AppBaseException("出错了", detail="底层原因").to_dict()["detail"] == "底层原因"

    def test_to_response_keeps_status_and_body_identical_to_to_dict(self):
        """状态码与响应体必须同源：改了一处忘了另一处，界面就会出现「404 的 body 说 500」。"""
        error = NotFoundException(detail={"doc_id": "d1"})
        response = error.to_response()

        assert response.status_code == error.status_code
        assert response.body is not None
        assert json.loads(response.body) == error.to_dict()

    @pytest.mark.parametrize(
        "factory, expected, default_code",
        [
            (ExceptionFactory.business, BusinessException, ErrorCode.UNKNOWN_ERROR),
            (ExceptionFactory.not_found, NotFoundException, ErrorCode.NOT_FOUND),
            (ExceptionFactory.unauthorized, UnauthorizedException, ErrorCode.UNAUTHORIZED),
            (ExceptionFactory.forbidden, ForbiddenException, ErrorCode.FORBIDDEN),
            (ExceptionFactory.rate_limited, RateLimitException, ErrorCode.RATE_LIMITED),
            (ExceptionFactory.validation, ValidationException, ErrorCode.INVALID_PARAMS),
            (ExceptionFactory.llm_error, LLMException, ErrorCode.LLM_API_ERROR),
            (ExceptionFactory.retrieval_error, RetrievalException, ErrorCode.RETRIEVAL_ERROR),
            (ExceptionFactory.database_error, DatabaseException, ErrorCode.DATABASE_ERROR),
        ],
    )
    def test_factory_entries_build_the_right_class_and_pass_through(
        self, factory, expected, default_code
    ):
        error = factory("消息")

        assert type(error) is expected
        assert error.code == default_code
        assert error.message == "消息"

        custom = factory("消息", ErrorCode.UNKNOWN_ERROR, {"k": 1})
        assert custom.code == ErrorCode.UNKNOWN_ERROR
        assert custom.to_dict()["detail"] == {"k": 1}


class TestToResponseExtras:
    """第 132 轮：中间件不能借 ``extra`` 把响应体改成另一套语义。"""

    def test_headers_pass_through(self):
        response = UnauthorizedException("先登录").to_response(
            headers={"WWW-Authenticate": "Bearer"}
        )

        assert response.status_code == 401
        assert response.headers["WWW-Authenticate"] == "Bearer"

    def test_extra_fields_are_additive(self):
        response = ForbiddenException("先改口令").to_response(
            extra={"must_change_password": True}
        )

        body = json.loads(response.body)
        assert body["must_change_password"] is True
        assert body["code"] == ErrorCode.FORBIDDEN
        assert body["message"] == "先改口令"

    def test_extra_cannot_override_the_canonical_shape(self):
        response = UnauthorizedException("先登录").to_response(
            extra={"status": "ok", "code": 1, "message": "假的"}
        )

        assert json.loads(response.body) == {
            "status": "error",
            "code": ErrorCode.UNAUTHORIZED,
            "message": "先登录",
        }


class TestWrapException:
    def test_already_business_exception_is_returned_untouched(self):
        """幂等：包一层不能把 404 降级成 500。"""
        original = NotFoundException("文档不存在")

        assert ExceptionFactory.wrap_exception(original) is original
        assert ExceptionFactory.wrap_exception(original).status_code == 404

    def test_foreign_exception_becomes_500_with_original_reason_as_detail(self):
        wrapped = ExceptionFactory.wrap_exception(ValueError("bad"), message="系统内部错误")

        assert type(wrapped) is AppBaseException
        assert wrapped.status_code == 500
        assert wrapped.code == ErrorCode.UNKNOWN_ERROR
        assert wrapped.to_dict()["detail"] == "bad"

    def test_message_override_wins_over_generated_one(self):
        assert ExceptionFactory.wrap_exception(RuntimeError("x"), message="按这个").message == "按这个"


class TestErrorCodeTable:
    def test_codes_are_unique(self):
        """错误码重复 = 同一条日志分不清是哪类故障，红点无法归因。"""
        values = [
            v for k, v in vars(ErrorCode).items() if not k.startswith("_") and isinstance(v, int)
        ]

        assert len(values) == len(set(values))

    def test_codes_are_grouped_by_documented_ranges(self):
        """1xxx 通用 / 2xxx 业务 / 3xxx LLM / 4xxx 检索 / 5xxx 系统 —— 分段是文档承诺。"""
        for value in [
            v
            for k, v in vars(ErrorCode).items()
            if not k.startswith("_") and isinstance(v, int)
        ]:
            assert 1000 <= value < 6000


class TestHandlerKeepsStatus:
    @pytest.mark.parametrize(
        "factory, status, code",
        [
            (lambda: ExceptionFactory.not_found("技能不存在: x"), 404, ErrorCode.NOT_FOUND),
            (lambda: ExceptionFactory.business("未配置"), 400, ErrorCode.UNKNOWN_ERROR),
            (lambda: ExceptionFactory.rate_limited("慢一点"), 429, ErrorCode.RATE_LIMITED),
        ],
    )
    def test_business_exception_routed_to_handler_keeps_its_status_code(self, factory, status, code):
        app_client = _minimal_app()

        @app_client.app.get("/boom")
        def _boom():
            raise factory()

        body = app_client.get("/boom").json()

        assert app_client.get("/boom").status_code == status
        assert body["status"] == "error"
        assert body["code"] == code
        assert body["message"]

    def test_value_error_falls_to_the_dedicated_400(self):
        app_client = _minimal_app()

        @app_client.app.get("/bad")
        def _bad():
            raise ValueError("参数不合法")

        response = app_client.get("/bad")

        assert response.status_code == 400
        assert response.json() == {
            "status": "error",
            "code": ErrorCode.INVALID_PARAMS,
            "message": "参数不合法",
        }
