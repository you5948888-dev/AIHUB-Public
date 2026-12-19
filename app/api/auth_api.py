"""认证API路由。"""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field

from ..core import BaseException, get_logger
from ..core.auth import AuthService, get_current_user, require_auth
from ..core.captcha import (
    CaptchaUnavailable,
    captcha_enabled,
    create_captcha,
    verify_captcha,
)
from ..enterprise.audit import AuditAction, AuditLevel, log_audit

logger = get_logger(__name__)

router = APIRouter(prefix="/api/auth", tags=["用户认证"])


class LoginRequest(BaseModel):
    """登录请求。"""

    username: str = Field(..., min_length=3, max_length=50, description="用户名")
    password: str = Field(..., min_length=6, max_length=100, description="密码")
    # 验证码开启时才必填（服务端判 ``auth.captcha.enabled``）。字段保持可选：
    # 关闭验证码的部署不该因为「没带这个字段」被 422 挡在登录之外。
    captcha_id: Optional[str] = Field(None, max_length=64, description="验证码编号")
    captcha_code: Optional[str] = Field(None, max_length=8, description="验证码")


class RegisterRequest(BaseModel):
    """注册请求。"""

    username: str = Field(..., min_length=3, max_length=50, description="用户名")
    password: str = Field(..., min_length=6, max_length=100, description="密码")
    email: Optional[str] = Field(None, description="邮箱")
    nickname: Optional[str] = Field(None, max_length=50, description="昵称")


class ChangePasswordRequest(BaseModel):
    """自助修改口令。

    **两个字段都要**：只有知道旧口令的人才能换新口令。管理员替别人重置
    口令走 ``PUT /api/users/{id}``（那条路要求管理员权限），不走这里。
    """

    old_password: str = Field(..., min_length=1, max_length=100, description="当前口令")
    new_password: str = Field(..., min_length=6, max_length=100, description="新口令")


class UserBrief(BaseModel):
    """Token 响应里携带的用户资料（两种出口字段略有差异，全部可选）。"""

    id: Optional[int] = None
    username: Optional[str] = None
    nickname: Optional[str] = None
    is_active: Optional[bool] = None
    is_admin: Optional[bool] = None
    must_change_password: Optional[bool] = None


class TokenResponse(BaseModel):
    """Token响应。

    ``user`` 可选：登录与改密会带上资料，刷新接口只换 Token、不带资料。
    这个模型挂了 ``response_model`` 之后就是三个 Token 出口的**唯一形状**，
    不再是「定义了却没人用」的摆设。
    """

    access_token: str
    token_type: str = "bearer"
    expires_in: int
    user: Optional[UserBrief] = None


class TokenEnvelope(BaseModel):
    """统一响应包络：``{"status": "success", "data": TokenResponse}``。"""

    status: str
    data: TokenResponse


@router.get("/status", summary="鉴权状态")
def auth_status():
    """鉴权是否启用、JWT 密钥来自哪里。

    **故意不需要凭据**：前端要先靠它判断「要不要弹登录框」；
    若它本身也需要凭据，未登录用户永远拿不到答案，只能看到一片
    「加载失败」，而真正的原因（没登录）永远说不出口。

    **只返回来源标签，不返回密钥本身。**
    """
    from ..middleware.auth import auth_status as _status

    return {
        "status": "success",
        "data": {
            **_status(),
            "expire_minutes": AuthService.get_expire_minutes(),
            # 前端据此决定「验证码」那一栏显不显示。只给开关状态，
            # 不下发 TTL：「多久过期」是服务端的事，页面只需要知道要不要填。
            "captcha_enabled": captcha_enabled(),
        },
    }


@router.get("/captcha", summary="获取登录验证码")
def get_captcha(response: Response):
    """发放一张一次性验证码。

    **故意免鉴权**：调用它的人正处在「还没有身份」的状态。图片以 data URI
    下发，不落任何可预测的静态地址——验证码图本身就是一次性的凭据，
    给它一个稳定 URL 等于给了重放窗口。``no-store`` 同理：浏览器缓存一张
    已经失效的图，用户会照着旧图输、然后被告知「验证码错误」。

    关闭验证码时返回 404 而不是「返回一张没人校验的图」：后者会让页面
    看起来有防护，实际后端根本不看。
    """
    if not captcha_enabled():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="验证码未启用（auth.captcha.enabled=false）",
        )
    try:
        data = create_captcha()
    except CaptchaUnavailable as exc:
        # 正文可能带着存储目录的绝对路径（"验证码存储目录不可写：<dir>"），
        # 而取码口对未登录的人开放——路径是部署情报，不能跟着 503 出去。
        # 日志留全文，页面给一句照得着修的话。
        logger.error(f"验证码生成失败: {exc}")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="验证码生成失败（缺少 Pillow 或存放目录不可写），完整原因见服务端日志",
        )
    response.headers["Cache-Control"] = "no-store"
    return {"status": "success", "data": data}


@router.post("/login", summary="用户登录", response_model=TokenEnvelope, response_model_exclude_none=True)
def login(request: LoginRequest, http_request: Request):
    """用户登录，返回JWT Token。

    同步 ``def`` 是有意的：bcrypt 校验与回库都是阻塞调用，放在 ``async def``
    里会占住事件循环。H3 压测实测 16 并发登录 P50 3.25s（≈300ms×并发）；
    改成同步后由 FastAPI 调度到线程池，互不阻塞。

    **验证码先于口令校验**（第 144 轮）：顺序反过来的话，一张图可以被拿去做
    任意多次口令尝试——验证码就成了「登进来之后才生效」的装饰。校验失败
    同样消耗掉这张图（见 ``verify_captcha``），脚本要爆破就得每次重新取图。

    **登录留痕带地址与客户端**（第 193 轮）：``log_audit`` 一直支持
    ``ip_address`` / ``user_agent``，但登录这条链路从来没传过——于是「登录日志」
    页的地址 / 操作系统 / 浏览器三列永远是空的。留痕只记**地址与 UA 串**，
    不记口令、不记 Token。
    """
    client_ip = http_request.client.host if http_request.client else None
    user_agent = http_request.headers.get("user-agent")
    try:
        if captcha_enabled():
            passed, reason = verify_captcha(
                request.captcha_id or "", request.captcha_code or ""
            )
            if not passed:
                missing = reason == "missing"
                log_audit(
                    AuditAction.USER_LOGIN,
                    user_id=request.username,
                    level=AuditLevel.WARNING,
                    status="error",
                    details={"reason": "缺少验证码" if missing else "验证码错误或已过期"},
                    ip_address=client_ip,
                    user_agent=user_agent,
                )
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="请输入验证码" if missing else "验证码错误或已过期",
                )

        user = AuthService.authenticate_user(request.username, request.password)

        if user is None:
            # 第 115 轮 W22：登录失败是这套系统里唯一算得上「安全事件」的
            # 高频动作，必须留痕。``details`` 里只放用户名，**绝不放口令** ——
            # 审计日志会进 ``logger``，口令进日志就等于口令进备份文件。
            log_audit(
                AuditAction.USER_LOGIN,
                user_id=request.username,
                level=AuditLevel.WARNING,
                status="error",
                details={"reason": "用户名或密码错误"},
                ip_address=client_ip,
                user_agent=user_agent,
            )
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="用户名或密码错误",
            )

        # 创建Token
        token = AuthService.create_access_token(
            data={
                "sub": user.username,
                "user_id": user.id,
                "is_admin": user.is_admin,
                # 「必须先改口令」随 Token 下发：中间件据此把它挡在其余接口之外。
                # 不改的话，「强制改密」就只是一句提示——用公开的出厂口令
                # 登进来的人不点那个按钮，照样拥有全部权限。
                "mcp": bool(user.must_change_password),
            }
        )

        logger.info(f"用户登录成功: {request.username}")
        log_audit(
            AuditAction.USER_LOGIN,
            user_id=str(user.id),
            details={"username": request.username, "is_admin": bool(user.is_admin)},
            ip_address=client_ip,
            user_agent=user_agent,
        )

        return {
            "status": "success",
            "data": {
                "access_token": token,
                "token_type": "bearer",
                "expires_in": AuthService.get_expire_minutes() * 60,
                "user": {
                    "id": user.id,
                    "username": user.username,
                    "nickname": user.nickname,
                    "is_admin": user.is_admin,
                    "must_change_password": bool(user.must_change_password),
                },
            },
        }
    except HTTPException:
        raise
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"登录失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/register", summary="用户注册")
def register(request: RegisterRequest):
    """用户注册。"""
    try:
        user = AuthService.register_user(
            username=request.username,
            password=request.password,
            email=request.email,
            nickname=request.nickname,
        )

        if user is None:
            log_audit(
                AuditAction.USER_REGISTER,
                user_id=request.username,
                level=AuditLevel.WARNING,
                status="error",
                details={"reason": "用户名已存在"},
            )
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="用户名已存在",
            )

        logger.info(f"用户注册成功: {request.username}")
        log_audit(
            AuditAction.USER_REGISTER,
            user_id=str(user.id),
            details={"username": request.username},
        )

        return {
            "status": "success",
            "data": {
                "id": user.id,
                "username": user.username,
                "nickname": user.nickname,
            },
        }
    except HTTPException:
        raise
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"注册失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/me", summary="获取当前用户信息")
def get_me(user: dict = Depends(require_auth)):
    """获取当前登录用户信息。

    Token 里只有 ``sub`` / ``user_id`` / ``is_admin``，没有昵称。若直接把它
    原样返回，「刚登录」和「刷新之后」显示的名字会不一样——登录响应里有
    ``nickname``，刷新后走这里就只剩用户名。所以这里回库取一份完整资料。

    同时把「账号还在不在、还启不启用」也一并判掉：``is_active`` 目前只在
    登录时检查过，停用一个账号要等它手上的 Token 过期才生效。Token 指向一个
    已经不能登录的账号时，它就不是一个有效身份，返回 401。
    """
    profile = AuthService.get_profile(user.get("user_id"))
    if profile is None or not profile.get("is_active"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="账号不存在或已停用",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return {"status": "success", "data": profile}


@router.post("/refresh", summary="刷新Token", response_model=TokenEnvelope, response_model_exclude_none=True)
def refresh_token(user: dict = Depends(require_auth)):
    """刷新Token。

    ``mcp`` 声明要一并带过来：刷新不能让「必须先改口令」的限制凭空消失，
    否则改密这件事可以靠调一次刷新绕过。
    """
    try:
        # 创建新Token
        token = AuthService.create_access_token(
            data={
                "sub": user["username"],
                "user_id": user["user_id"],
                "is_admin": user["is_admin"],
                "mcp": bool(user.get("must_change_password", False)),
            }
        )

        return {
            "status": "success",
            "data": {
                "access_token": token,
                "token_type": "bearer",
                "expires_in": AuthService.get_expire_minutes() * 60,
            },
        }
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"刷新Token失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/password", summary="修改自己的口令", response_model=TokenEnvelope, response_model_exclude_none=True)
def change_password(request: ChangePasswordRequest, user: dict = Depends(require_auth)):
    """自助修改口令，**只能改自己的**。

    第 25 轮之前，改口令这件事**没有任何入口**：前端没有「修改密码」，
    ``PUT /api/users/{id}`` 只能由「用户与权限」页调用、且它本身不要求
    管理员权限（任何登录用户都能改掉管理员的登录口令，实测 200）。
    于是「换一个自己的口令」这件事，普通用户和别的管理员都做不到。

    这个接口是「强制改密」的**出口**：没有它，标记一旦置上就摘不掉。

    改完换发一个新 Token（``mcp`` 已清），免得客户端拿着旧 Token
    继续被中间件拦——否则用户会觉得「改完了还是什么都点不动」。

    Args:
        request: 旧口令 + 新口令
        user: 当前登录用户（id 只从这里取，不接受调用方传入任意 id）

    Returns:
        新 Token 与用户资料
    """
    ok, reason = AuthService.change_password(user.get("user_id"), request.old_password, request.new_password)
    if not ok:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=reason)

    profile = AuthService.get_profile(user.get("user_id")) or {}
    token = AuthService.create_access_token(
        data={
            "sub": profile.get("username") or user.get("username"),
            "user_id": user.get("user_id"),
            "is_admin": bool(profile.get("is_admin", False)),
            "mcp": False,
        }
    )
    return {
        "status": "success",
        "data": {
            "access_token": token,
            "token_type": "bearer",
            "expires_in": AuthService.get_expire_minutes() * 60,
            "user": profile,
        },
    }
