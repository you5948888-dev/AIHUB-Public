"""鉴权中间件。

**为什么需要它**（第 23 轮实测）：在这之前整个站**没有任何鉴权入口**。
`require_auth` 只挂在 ``/api/auth/me`` 与 ``/api/auth/refresh`` 两个
前端从不调用的接口上，其余 200+ 个业务接口不带任何凭据就能读到全部数据：

    GET /api/users                    → 200，直接列出用户名
    GET /api/apikeys                  → 200，直接列出密钥前缀
    GET /api/conversations            → 200，直接列出全部会话
    GET /api/enterprise/billing/usage → 200，直接列出用量

也就是说，JWT / RBAC / bcrypt 这一整套零件**从来没被真正执行过**。

本中间件把默认策略从「默认放行」翻转为**默认拒绝 + 白名单**：

1. 白名单内（页面、探针、静态资源、登录 / 注册、状态查询）放行；
2. 其余路径必须带合法 ``Authorization: Bearer <token>``，否则 401。

**开关出厂默认开启**（``config.yaml:auth.enabled: true``，第 143 轮 D54）。

第 23 轮当初写的是「默认关闭」（D-23-2），两条依据是：① 默认管理员口令
还是公开的 ``admin123``；② 前端没有登录界面，开了会让 33 个页面全部 401。
**这两条到第 143 轮都已不成立**：管理员口令自第 124 轮起是随机生成并强制
首次改密，登录页自第 126 轮起是独立全屏页。继续关着等于「谁打开页面谁
拿到管理员权限，而界面不提示」，所以出厂姿态翻转为开启，免登录保留为
**显式**选项（``AF_AUTH_ENABLED=false``）。

关闭状态下**启动日志会打一条 warning**，``/api/auth/status`` 也会如实
上报，避免出现「以为开了其实没开」。

与密钥加固的关系：``resolve_secret_key()`` 已经**无条件**拒绝公开的
默认密钥（不依赖本开关），所以「用众所周知的字符串伪造管理员 Token」
这个洞与开关无关，已经关死。

**第 25 轮补充两点**：

1. 总开关 ``auth_enabled()`` 从本模块**移到** ``app/core/auth.py`` ——
   权限依赖（``require_admin``）也要读它，放在 core 才不会让 core 反向
   依赖 middleware；
2. 新增「必须先改口令」的拦截：口令仍是系统初始值的账号，Token 里带
   ``mcp`` 声明，除 ``_MUST_CHANGE_ALLOWED`` 之外的请求一律 403。
   否则「强制改密」只是一句提示，用公开出厂口令登进来的人不点那个
   按钮就照样拥有全部权限。

**第 29 轮：判定从「只看 Token 声明」改成「以库为准」。**

第 23~28 轮本模块只解码 Token，不查库，理由写在原注释里：「中间件在每个
请求上跑，加一次查询等于给全部接口加延迟」。这个理由**对 ``mcp`` 成立**
（改完口令会换发新 Token，声明随之更新），**对账号状态不成立**——
停用 / 重置口令 / 降级改的都是库里的字段，Token 里的声明看不见：

    管理员停用某账号       → 对方旧 Token 打 4 个业务接口 全部 200
    管理员重置某人口令     → 同上，全部 200
    管理员降级另一个管理员 → 对方打管理接口 GET /api/users 仍然 200

第三条最重：被撤权的管理员还能把自己加回来。安全动作按下去不生效，
比没有这个按钮更糟——它让人以为已经处理完了。

现在改走 ``check_identity``（解析 + 核对账号状态，带 5 秒 TTL 缓存 +
写穿透失效）。代价实测：查库 ``0.442 ms``，缓存命中 ``0.0002 ms``。
详见 ``app/core/auth.py`` 的「账号状态」一节与
``docs/迭代记录-2026-10-08.md`` 的 D-29-* 决策记录。
"""

from typing import Optional

from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware

from ..core import get_config, get_logger
from ..core.auth import auth_enabled, check_identity, resolve_secret_key
from ..core.exceptions import ExceptionFactory

logger = get_logger(__name__)


# 无需凭据即可访问的路径。
#
# 判据：**它是否必须在用户「还没有身份」时就能用**。
# - 页面 / 静态资源：先拿到页面，才有机会登录；
# - 探针（/health、/metrics*）：监控与编排系统不持有业务 Token，
#   挡住它们只会让监控误报「服务挂了」；
# - /api/auth/login、/register：登录本身不能要求已登录；
# - /api/auth/status：前端要靠它判断「要不要弹登录框」，
#   若它也需要凭据，未登录用户永远拿不到答案；
# - /api/auth/captcha：登录页要在**填完表单之前**拿到验证码图，
#   它同样不属于任何已登录身份。
#
# 注意这里**没有** `/api/info`、`/api/kb/status`：它们会暴露目录路径
# 与文件名，属于业务信息，默认拒绝。
_DEFAULT_PUBLIC_PATHS = (
    "/",
    "/runtime",
    # 第 793 轮：独立纯问答页（从知识库新开出去的），页面本身必须能匿名打开，
    # 里面的 /chat/answer 仍要 Bearer token（前端从 localStorage 取）。
    "/qa",
    "/favicon.ico",
    "/health",
    "/ready",
    "/metrics",
    "/metrics/prometheus",
    "/docs",
    "/redoc",
    "/openapi.json",
    "/api/auth/login",
    "/api/auth/register",
    "/api/auth/status",
    "/api/auth/captcha",
)

# 静态资源前缀。用前缀是因为 Vite / 打包产物路径不定，逐个列举不现实。
#
# ``/ui-assets/`` 是第 180 轮起的**纯前端设计资源**目录（问答页背景图、机器人图、
# 五个入口的图标 PNG），挂载点是 ``app/main.py`` 里的 ``StaticFiles``。
# 这些文件里没有任何业务数据，而 ``<img src>`` **不可能带 Authorization 头** ——
# 放进鉴权后面等于「图片永远 401」：页面不报错、控制台只有一行 401，
# 界面上表现为「问答页少东西了，比如图片」。第 227 轮实测：6 张图 naturalWidth 全 0。
_DEFAULT_PUBLIC_PREFIXES = ("/static/", "/assets/", "/ui-assets/")


def extract_bearer_token(request: Request) -> Optional[str]:
    """从请求头取出 Bearer Token。

    Args:
        request: 请求对象

    Returns:
        Token 字符串；缺失或格式不对时返回 None
    """
    header = request.headers.get("Authorization") or ""
    if not header.lower().startswith("bearer "):
        return None
    return header[7:].strip() or None


def auth_status() -> dict:
    """鉴权当前生效状态，供诊断接口使用。

    **只返回来源标签，不返回密钥本身** —— 一个诊断接口不该成为泄密点。

    Returns:
        ``{"enabled": bool, "secret_source": str, "secret_is_ephemeral": bool}``
    """
    _, source = resolve_secret_key()
    return {
        "enabled": auth_enabled(),
        "secret_source": source,
        "secret_is_ephemeral": source.startswith("ephemeral:"),
    }


# 「必须先改口令」的账号，只允许访问这几个路径。
#
# 判据：**改口令这件事本身需要什么**。
# - 页面与静态资源：得先能打开页面，才有地方改口令；
# - `/api/auth/password`：改口令；
# - `/api/auth/me`、`/api/auth/refresh`：读自己的身份、续期；
# - `/api/auth/status`：它本来就在白名单里（前端靠它决定弹不弹登录框）。
#
# 其余一律拒绝。**不这么做的话「强制改密」就只是一句提示**：
# 用公开的出厂口令登录进来的人，只要不点那个按钮，就照样拥有全部权限。
#
# 注意这里**没有** `/api/auth/logout`：退出登录是前端丢掉本地 Token，
# 服务端没有这条路由。写进来会是一个永远不会被命中的死条目。
_MUST_CHANGE_ALLOWED = frozenset(
    {
        "/api/auth/password",
        "/api/auth/me",
        "/api/auth/refresh",
        "/api/auth/status",
    }
)


class AuthMiddleware(BaseHTTPMiddleware):
    """鉴权中间件（默认拒绝 + 白名单）。

    配置段 ``auth``：

    - ``enabled``：总开关，默认 ``false``；
    - ``public_paths`` / ``public_prefixes``：**追加**到内置白名单；
    - ``blocked_paths``：**从白名单里剔除**，强制要求凭据（优先级最高）。

    为什么不是「覆盖」语义：``public_paths: ["/api/foo"]`` 若表示覆盖，
    写这一行的人会连带把 ``/`` 与 ``/api/auth/login`` 一起关掉 ——
    页面打不开、也登不进去，而配置里看不出任何异常。
    追加 + 剔除两个方向各给一个键，既没有这个坑，收紧的方向也没丢。
    """

    def __init__(self, app, config: Optional[dict] = None):
        """初始化鉴权中间件。

        Args:
            app: FastAPI 应用
            config: ``auth`` 配置段
        """
        super().__init__(app)

        cfg = config if config is not None else (get_config("auth", {}) or {})

        # 总开关与 /api/auth/status 共用 auth_enabled()，避免两处各读一次配置
        # 后分叉成「一个说开着、一个说关着」。
        # 显式传入 config 只发生在测试里（自建 app），以传入值为准。
        self.enabled = bool(config.get("enabled", False)) if config is not None else auth_enabled()

        # 内置白名单永远在，配置只能「追加」或「剔除」。
        self.public_paths = frozenset(_DEFAULT_PUBLIC_PATHS) | frozenset(cfg.get("public_paths") or [])
        self.public_prefixes = _DEFAULT_PUBLIC_PREFIXES + tuple(cfg.get("public_prefixes") or [])
        self.blocked_paths = frozenset(cfg.get("blocked_paths") or [])

        self._announce()

    def _announce(self) -> None:
        """把「当前到底是开还是关」写进日志，别让人靠猜。"""
        if not self.enabled:
            logger.warning(
                "鉴权中间件未启用（auth.enabled=false）：全部业务接口对任何来源开放。"
                "对外提供服务前请设为 true，并先配置环境变量 AF_JWT_SECRET。"
            )
            return

        _, source = resolve_secret_key()
        logger.info("鉴权中间件已启用，JWT 密钥来源: %s", source)
        if source.startswith("ephemeral:"):
            logger.warning(
                "鉴权已启用，但未配置固定 JWT 密钥（当前为本进程临时密钥）："
                "进程重启后所有已签发的 Token 立即失效，用户需重新登录。"
                "生产部署请配置 AF_JWT_SECRET。"
            )

    def is_public(self, path: str) -> bool:
        """该路径是否无需凭据。

        ``blocked_paths`` 优先级最高：即使某个路径同时命中了内置白名单
        （例如运维想把 ``/metrics`` 也关上），也以剔除为准。
        """
        if path in self.blocked_paths:
            return False
        return path in self.public_paths or path.startswith(self.public_prefixes)

    async def dispatch(self, request: Request, call_next):
        """处理请求。"""
        if not self.enabled:
            return await call_next(request)

        path = request.url.path

        # OPTIONS 是浏览器预检，不带凭据是规范要求，不能拦。
        if request.method == "OPTIONS" or self.is_public(path):
            return await call_next(request)

        user, reason = check_identity(extract_bearer_token(request))

        if reason == "invalid":
            logger.warning("拒绝未认证请求: %s %s", request.method, path)
            # 说明：在 BaseHTTPMiddleware 中 raise HTTPException 不会被全局
            # 异常处理器捕获，会变成 500。这里直接构造 401 响应。
            return ExceptionFactory.unauthorized("未认证：请先登录").to_response(
                headers={"WWW-Authenticate": "Bearer"}
            )

        if reason == "inactive":
            # 第 29 轮：账号被停用 / 删除后，手上那个还没过期的 Token 必须立刻失效。
            # 判据与文案都跟 `/api/auth/me` 保持一致——同一个语义两套说法，
            # 迟早会分叉成「一个说停用、一个说未登录」。
            logger.warning("拒绝已停用/不存在账号的请求: %s %s", request.method, path)
            return ExceptionFactory.unauthorized("账号不存在或已停用").to_response(
                headers={"WWW-Authenticate": "Bearer"}
            )

        if reason == "unavailable":
            # 查库失败：check_identity 已经打过 warning（降级必须留痕），
            # 这里只负责给出一个说得出口的响应。
            return ExceptionFactory.unauthorized("暂时无法确认账号状态，请稍后重试").to_response(
                headers={"WWW-Authenticate": "Bearer"}
            )

        # 「必须先改口令」的账号，除了改口令本身什么都做不了。
        # 判据是 **Token 声明与库里的值取「或」**（见 check_identity）：
        # 只看 Token 的话，管理员重置了某人的口令，对方手上那个旧 Token
        # 里的 `mcp` 仍是 false，重置这件事对已登录的人就等于没发生。
        if user.get("must_change_password") and path not in _MUST_CHANGE_ALLOWED:
            logger.warning("拒绝未改密账号的请求: %s %s", request.method, path)
            return ExceptionFactory.forbidden(
                "该账号使用的是系统初始口令，必须先修改口令才能继续使用"
            ).to_response(extra={"must_change_password": True})

        # 供后续依赖 / 路由读取，避免重复解码。
        # 注意 `is_admin` / `must_change_password` 已被 check_identity 换成
        # **库里的取值**，所以下游拿到的是「此刻」的权限，不是「签发时」的。
        request.state.user = user
        return await call_next(request)


def register_auth(app, config: Optional[dict] = None) -> None:
    """注册鉴权中间件。

    Args:
        app: FastAPI 应用
        config: ``auth`` 配置段
    """
    app.add_middleware(AuthMiddleware, config=config)
    logger.info("鉴权中间件已注册")
