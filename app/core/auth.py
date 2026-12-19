"""用户认证模块。

提供用户认证功能：
- JWT Token认证
- 密码加密
- 用户验证
"""

import os
import secrets
from datetime import timedelta
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import bcrypt
import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jwt import PyJWTError as JWTError

from ..core.database import DatabaseFactory
from ..models import User
from ..utils.helpers import utc_now
from .cache import CacheFactory
from .config import get_config
from .logger import get_logger
from . import shared_revision

logger = get_logger(__name__)


# 下面这些字符串是**公开**的：文档、示例、博客、StackOverflow 上到处都是。
# 只要其中任何一个还能出现在密钥的取值路径上，任何人就能用一个众所周知的
# 字符串自签出 ``{"sub": "forged", "is_admin": true}`` 的 Token 并通过鉴权
# ——第 23 轮实测确认过（当时默认值正是第一个）。
# 因此它们只作为**黑名单**存在，不再作为任何分支的返回值。
_LEAKED_SECRETS = frozenset(
    {
        "your-secret-key-change-in-production",
        "your-secret-key",
        "change-me",
        "changeme",
        "secret",
        "test",
        "123456",
    }
)

# 未配置密钥时为本进程生成的临时密钥。
# **必须缓存**：若不缓存，每次调用都会生成新密钥，刚签发的 Token 立刻验不过。
_ephemeral_secret: Optional[str] = None
_ephemeral_source: str = "ephemeral:generated"

# 出厂默认管理员口令。
#
# **这个常量不再用于生成任何口令**——只用于「认出历史库里的那个公开口令」。
# 第 25 轮取证：`_ensure_default_admin()` 曾把它写死为新建管理员的密码，
# 并打进启动日志（`确保默认管理员账号: admin / admin123`）。于是任何读到过
# 这份代码 / 这条日志的人都能直接登成管理员——第 25 轮实测确认，用它登录后
# `is_admin` 为 True，随后可以把自己提升、改掉别人的口令、删掉任何账号。
#
# 一个公开的字符串不能当口令。要识别它、替换它，就必须知道它长什么样，
# 所以它留在这里，但**只作为判据**。
_LEGACY_DEFAULT_PASSWORD = "admin123"


def _is_leaked(value: str) -> bool:
    """判断某个值是不是「公开的默认密钥」。"""
    return value.strip().lower() in _LEAKED_SECRETS


#: 跨副本共享密钥的文件（**运维显式指定才用**，不是默认路径）。
#: 内容就是密钥本身；不存在时由第一个拿到文件锁的进程生成并写入。
_SHARED_SECRET_FILE_ENV = "AF_JWT_SECRET_FILE"


def _shared_secret_file() -> Optional[Path]:
    raw = (os.getenv(_SHARED_SECRET_FILE_ENV) or "").strip()
    return Path(raw) if raw else None


def _read_or_create_shared_secret(path: Path) -> Tuple[str, str]:
    """读共享密钥；不存在时在跨进程锁内生成并落盘（先写临时文件再原子替换）。

    **为什么要锁**：两个副本同时启动会同时发现「文件还不存在」，
    各生成一份、后写的把先写的覆盖掉 —— 结果与被覆盖的那个副本的 Token 全部失效，
    与「每进程各一份随机密钥」同形。锁把这段变成一次性动作。
    """
    from .file_lock import exclusive_lock

    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(path.name + ".lock")
    with exclusive_lock(lock_path, timeout=30.0):
        existing = ""
        if path.exists():
            existing = path.read_text(encoding="utf-8").strip()
        if existing and not _is_leaked(existing):
            return existing, f"file:{_SHARED_SECRET_FILE_ENV}"
        if existing and _is_leaked(existing):
            raise ValueError(
                f"{_SHARED_SECRET_FILE_ENV} 指向的文件里是公开的示例密钥，已拒绝使用"
            )
        generated = secrets.token_urlsafe(48)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        tmp.write_text(generated, encoding="utf-8")
        os.replace(tmp, path)
        try:
            os.chmod(path, 0o600)
        except OSError:  # Windows 上 chmod 只能设只读位，忽略
            pass
        return generated, f"file:{_SHARED_SECRET_FILE_ENV}"


def is_legacy_default_password(hashed: str) -> bool:
    """该口令哈希是不是仍然是出厂默认口令。

    用于启动时认领历史库：老库里管理员的口令就是 ``admin123``，
    没法「回收」一个已经公开的字符串，只能把它**换掉**或**标记为必须改**。

    Args:
        hashed: 数据库里的口令哈希

    Returns:
        是出厂默认口令返回 True
    """
    return PasswordHasher.verify(_LEGACY_DEFAULT_PASSWORD, hashed)


def auth_enabled() -> bool:
    """鉴权总开关当前取值。

    **唯一来源。** 中间件、``/api/auth/status`` 与权限依赖都读这里——
    三处各读一次配置，迟早会分叉成「一个说开着、一个说关着」。

    Returns:
        开关为真时返回 True
    """
    return bool((get_config("auth", {}) or {}).get("enabled", False))


def resolve_secret_key() -> Tuple[str, str]:
    """解析 JWT 签名密钥，返回 ``(密钥, 来源)``。

    优先级：``AF_JWT_SECRET`` 环境变量 > ``config.yaml`` 的 ``auth.secret_key``
    > ``AF_JWT_SECRET_FILE`` 指向的共享密钥文件 > 本进程临时随机密钥。

    **为什么不再有默认值**：默认值 ``your-secret-key-change-in-production``
    是公开的，等于没有密钥。与其给一个「看起来配好了」的假密钥，
    不如在没配置时生成一个真正的随机密钥：重启即失效是缺点，
    但比「任何人可伪造管理员」这个缺点小得多，且日志会反复提醒。

    Returns:
        ``(密钥, 来源说明)``。来源说明形如 ``env:AF_JWT_SECRET`` /
        ``config:auth.secret_key`` / ``ephemeral:generated``，
        供诊断接口与测试断言使用。
    """
    global _ephemeral_secret, _ephemeral_source

    env_secret = (os.getenv("AF_JWT_SECRET") or "").strip()
    if env_secret:
        if _is_leaked(env_secret):
            logger.error(
                "AF_JWT_SECRET 是公开的示例密钥，已拒绝使用——"
                "否则任何人都能伪造任意身份的 Token。"
                '请换一个随机值：python -c "import secrets;print(secrets.token_urlsafe(48))"'
            )
        else:
            return env_secret, "env:AF_JWT_SECRET"

    config_secret = str(get_config("auth.secret_key", "") or "").strip()
    if config_secret:
        if _is_leaked(config_secret):
            logger.error(
                "config.yaml 的 auth.secret_key 是公开的示例密钥，已拒绝使用；"
                "请改成随机值，或改用环境变量 AF_JWT_SECRET。"
            )
        else:
            return config_secret, "config:auth.secret_key"

    if _ephemeral_secret is None:
        shared = _shared_secret_file()
        if shared is not None:
            _ephemeral_secret, _ephemeral_source = _read_or_create_shared_secret(shared)
            logger.info(
                "JWT 密钥取自 %s 指向的共享密钥文件：同一台机器上的多个副本因此共用一份签名密钥。",
                _SHARED_SECRET_FILE_ENV,
            )
        else:
            _ephemeral_secret = secrets.token_urlsafe(48)
            _ephemeral_source = "ephemeral:generated"
            logger.warning(
                "未配置 JWT 密钥（AF_JWT_SECRET 或 config.yaml:auth.secret_key），"
                "已为本进程生成临时密钥：本次启动签发的 Token 在进程重启后全部失效。"
                "生产部署请显式配置。"
            )
    return _ephemeral_secret, _ephemeral_source


def ensure_secret_usable_across_replicas(replicas: int) -> None:
    """多副本部署**不许**用进程临时密钥，启动即报错，不等用户撞上随机 401。

    **为什么**（第 124 轮取证）：临时密钥住在进程内存里。副本 A 用 K_A 签发 Token，
    请求被负载均衡转到副本 B 时用的是 K_B —— 验签必然失败，表现为
    「登录后一会儿好用一会儿 401」。这类故障在单副本开发机上永远复现不出来，
    而配置提示只写在文档里，没人会在扩副本时回去翻。
    """
    if replicas <= 1 or not auth_enabled():
        return
    _key, source = resolve_secret_key()
    if source != "ephemeral:generated":
        return
    raise RuntimeError(
        f"检测到 {replicas} 个副本共用一份鉴权，但没有配置 JWT 密钥。"
        "每个副本会各自生成随机密钥，跨副本的请求会随机 401。"
        "请三选一：① 所有副本设同一个 AF_JWT_SECRET（推荐，环境变量即可）；"
        "② 设 AF_JWT_SECRET_FILE 指向所有副本都读得到的同一份文件；"
        "③ 在 config.yaml 的 auth.secret_key 写同一个随机值。"
        f"（当前副本数口径：AF_RATE_LIMIT_REPLICAS / rate_limit.replicas = {replicas}）"
    )


class PasswordHasher:
    """密码哈希/校验（直接用 bcrypt，避免 passlib 1.7.4 与 bcrypt>=4.1 的兼容问题）。"""

    @staticmethod
    def hash(password: str) -> str:
        """加密密码，返回 bcrypt 字符串。空密码返回空串以保持列非空约束。"""
        if not password:
            return ""
        return bcrypt.hashpw(password.encode("utf-8")[:72], bcrypt.gensalt()).decode("utf-8")

    @staticmethod
    def verify(password: str, hashed: str) -> bool:
        """校验密码，格式非法或失配都返回 False。"""
        if not password or not hashed:
            return False
        try:
            return bcrypt.checkpw(password.encode("utf-8")[:72], hashed.encode("utf-8"))
        except ValueError:
            return False


# HTTP Bearer认证
security = HTTPBearer(auto_error=False)


class AuthService:
    """认证服务。"""

    @staticmethod
    def get_secret_key() -> str:
        """获取 JWT 签名密钥（解析规则见 :func:`resolve_secret_key`）。"""
        return resolve_secret_key()[0]

    @staticmethod
    def get_algorithm() -> str:
        """获取JWT算法。"""
        return get_config("auth.algorithm", "HS256")

    @staticmethod
    def get_expire_minutes() -> int:
        """获取Token过期时间（分钟）。"""
        return get_config("auth.expire_minutes", 60)

    @staticmethod
    def hash_password(password: str) -> str:
        """加密密码。

        Args:
            password: 原始密码

        Returns:
            加密后的密码
        """
        return PasswordHasher.hash(password)

    @staticmethod
    def verify_password(plain_password: str, hashed_password: str) -> bool:
        """验证密码。

        Args:
            plain_password: 原始密码
            hashed_password: 加密后的密码

        Returns:
            是否匹配
        """
        return PasswordHasher.verify(plain_password, hashed_password)

    @staticmethod
    def create_access_token(data: Dict[str, Any], expires_delta: Optional[timedelta] = None) -> str:
        """创建访问Token。

        Args:
            data: Token数据
            expires_delta: 过期时间增量

        Returns:
            JWT Token
        """
        to_encode = data.copy()

        if expires_delta:
            expire = utc_now() + expires_delta
        else:
            expire = utc_now() + timedelta(minutes=AuthService.get_expire_minutes())

        to_encode.update({"exp": expire})

        encoded_jwt = jwt.encode(to_encode, AuthService.get_secret_key(), algorithm=AuthService.get_algorithm())

        return encoded_jwt

    @staticmethod
    def decode_token(token: str) -> Optional[Dict[str, Any]]:
        """解码Token。

        Args:
            token: JWT Token

        Returns:
            Token数据或None
        """
        try:
            payload = jwt.decode(token, AuthService.get_secret_key(), algorithms=[AuthService.get_algorithm()])
            return payload
        except JWTError as e:
            logger.warning(f"Token解码失败: {e}")
            return None

    @staticmethod
    def get_profile(user_id: Any) -> Optional[Dict[str, Any]]:
        """按 id 取用户资料（含**展示用字段**）。

        Token 里只有 ``sub`` / ``user_id`` / ``is_admin`` 三个声明，
        没有昵称。于是「刚登录」与「刷新之后」显示的名字会不一样：
        登录响应里有 ``nickname``，刷新后走 ``/api/auth/me`` 就只剩用户名。
        同一个语义两个来源，迟早对不上——所以这里统一从库里取一份。

        ``must_change_password`` 也一并带上：它是「这个身份现在能不能用」
        的一部分，前端要靠它决定弹不弹强制改密框。

        Args:
            user_id: 用户 id

        Returns:
            资料字典；用户不存在时返回 None
        """
        try:
            with DatabaseFactory.session_scope() as session:
                row = session.query(User).filter(User.id == user_id).first()
                if row is None:
                    return None
                return {
                    "id": row.id,
                    "username": row.username,
                    "nickname": row.nickname,
                    "is_active": row.is_active,
                    "is_admin": row.is_admin,
                    "must_change_password": bool(row.must_change_password),
                }
        except Exception as e:
            logger.error(f"读取用户资料失败: {e}")
            return None

    @staticmethod
    def change_password(user_id: Any, old_password: str, new_password: str) -> Tuple[bool, str]:
        """自助修改口令。**只能改自己的**。

        「自助」的含义：必须提供**旧口令**。管理员改别人的口令走
        ``PUT /api/users/{id}``（那条路要求管理员权限），不走这里。

        改完把 ``must_change_password`` 清掉——这是「强制改密」的出口：
        没有这条出口，标记一旦置上就再也摘不掉。

        Args:
            user_id: 用户 id（来自 Token，不接受调用方传入任意 id）
            old_password: 旧口令
            new_password: 新口令

        Returns:
            ``(是否成功, 失败原因)``；成功时原因为空串
        """
        if not new_password or len(new_password) < 6:
            return False, "新口令至少 6 位"
        if new_password == old_password:
            return False, "新口令不能与旧口令相同"
        if new_password == _LEGACY_DEFAULT_PASSWORD:
            return False, "不能使用出厂默认口令"

        try:
            with DatabaseFactory.session_scope() as session:
                row = session.query(User).filter(User.id == user_id).first()
                if row is None:
                    return False, "账号不存在"
                if not PasswordHasher.verify(old_password, row.hashed_password or ""):
                    return False, "旧口令不正确"
                row.hashed_password = PasswordHasher.hash(new_password)
                row.must_change_password = False
                session.flush()
                # 写穿透失效放在**这里**而不是路由里：这是「口令/标记变了」的
                # 唯一出口，放在最靠近改动的地方才不会被漏掉。
                # 漏掉的后果很具体：缓存里还写着 must_change_password=True，
                # 用户刚改完口令就被自己刚换来的新 Token 拦在 403 上。
                invalidate_account_state(user_id)
                logger.info("用户已自助修改口令: %s", row.username)
                return True, ""
        except Exception as e:  # noqa: BLE001
            logger.error(f"修改口令失败: {e}")
            return False, "修改口令失败"

    @staticmethod
    def authenticate_user(username: str, password: str) -> Optional[User]:
        """验证用户。

        Args:
            username: 用户名
            password: 密码

        Returns:
            用户对象或None
        """
        try:
            with DatabaseFactory.session_scope() as session:
                user = session.query(User).filter(User.username == username, User.is_active == True).first()

                if user is None:
                    return None

                if not user.hashed_password:
                    return None

                if not AuthService.verify_password(password, user.hashed_password):
                    return None

                return user
        except Exception as e:
            logger.error(f"用户验证失败: {e}")
            return None

    @staticmethod
    def register_user(
        username: str,
        password: str,
        email: Optional[str] = None,
        nickname: Optional[str] = None,
    ) -> Optional[User]:
        """注册用户。

        Args:
            username: 用户名
            password: 密码
            email: 邮箱
            nickname: 昵称

        Returns:
            用户对象或None
        """
        try:
            with DatabaseFactory.session_scope() as session:
                # 检查用户名是否已存在
                existing = session.query(User).filter(User.username == username).first()

                if existing:
                    return None

                # 创建用户
                user = User(
                    username=username,
                    hashed_password=AuthService.hash_password(password),
                    email=email,
                    nickname=nickname or username,
                    is_active=True,
                )
                session.add(user)
                session.flush()

                return user
        except Exception as e:
            logger.error(f"用户注册失败: {e}")
            return None


def get_user_from_token(token: Optional[str]) -> Optional[Dict[str, Any]]:
    """从裸 Token 解析用户信息。

    与 :func:`get_current_user` 的区别：那个是 FastAPI 依赖，只认
    ``Authorization: Bearer`` 头；这个是普通函数，中间件等任何地方都能调用。

    **本函数只解码，不查库**——它回答的是「这个 Token 是谁签的、声称自己是谁」。
    「这个人现在还能不能用」是另一个问题，由 :func:`check_identity` 回答。
    两个问题分开，是因为前者可以在任何地方廉价地做，后者需要回库。

    Args:
        token: JWT Token，允许为 None

    Returns:
        用户信息字典；Token 缺失 / 非法 / 过期时返回 None
    """
    if not token:
        return None

    payload = AuthService.decode_token(token)
    if payload is None:
        return None

    username = payload.get("sub")
    if not username:
        return None

    return {
        "username": username,
        "user_id": payload.get("user_id"),
        "is_admin": payload.get("is_admin", False),
        # 「必须先改口令」随 Token 一起下发：中间件据此拦截其余请求。
        # 改完口令会**换发**一个新 Token，声明随之消失，不存在陈旧问题。
        # **但它不是唯一来源**：管理员重置别人的口令时，对方手上的旧 Token
        # 里这个声明仍是 false。所以 :func:`check_identity` 会把它与库里的
        # 取值取「或」——见那里的说明。
        "must_change_password": bool(payload.get("mcp", False)),
    }


# ============ 账号状态（第 29 轮）============
#
# 一句话判据：**Token 说明「你是谁」，账号状态说明「你还能不能用」。**
#
# 第 29 轮取证（真实服务、鉴权开启、基线全部 200）：
#
#   · 管理员停用某账号    → 对方手上那个 Token 打 4 个业务接口**全部 200**；
#   · 管理员重置某人口令  → 同上，全部 200；
#   · 管理员降级另一个管理员 → 对方打管理接口 ``GET /api/users`` **仍然 200**。
#
# 三者同源：Token 里只有 ``sub`` / ``user_id`` / ``is_admin`` / ``mcp`` 四个
# 声明，而这三件事改的都是**库里的字段**。于是「停用」只挡住了「重新登录」，
# 「重置口令」只挡住了「下次登录」，「降级」则**完全没生效**——被撤权的管理员
# 还能自己把自己加回来。安全动作按下去不生效，比没有这个按钮更糟：
# 它让人以为已经处理完了。
#
# 修法：每次请求核对一次账号状态。先量再改——回库 `_load_account_state`
# **0.450 ms**，而 `MemoryCache.get` 是 **0.00021 ms**（**2165 倍**），
# 所以加一层短 TTL 缓存：默认 5 秒，可配 ``auth.account_state_ttl_seconds``。
# 配合**写穿透失效**，管理员点完「停用」在同一个进程里立刻生效；
# 多进程部署时其余进程最多晚一个 TTL（5 秒），而 Token 有效期默认 3600 秒
# ——从「一小时」压到「五秒」，这才是这个按钮该有的手感。
# 端到端实测（真实服务、``/api/conversations``、各 200 次取中位）：
# TTL=0（每请求回库）19.232 ms vs TTL=300（命中缓存）18.509 ms，
# 即**关掉缓存**才多花 0.72 ms/请求；常态每请求约 0.0004 ms，端到端量不出来。
#
# 为什么不用「Token 版本号 / 撤销列表」：那两者都要么得每请求读库才知道当前
# 版本（与现在等价，还多一列 + 一次迁移），要么得存 token 本身。而我们要撤销
# 的粒度是**账号**，账号状态本来就在库里，直接读它最省事。

_ACCOUNT_STATE_PREFIX = "auth:acct"
_ACCOUNT_STATE_TTL_DEFAULT = 5


class AccountStateUnavailable(Exception):
    """读不到账号状态（查库失败）。

    **刻意与「账号不存在」分开**：``get_profile`` 把这两件事都吞成 ``None``，
    调用方无从区分。而它们的处置完全不同——「不存在」是正常的 401；
    「查库失败」必须留一条 warning（本项目的铁律：降级必须留痕），
    否则一次数据库抖动会表现为「所有人莫名其妙被登出」而日志里什么都没有。
    """


def account_state_ttl() -> int:
    """账号状态缓存的 TTL（秒）。

    ``<= 0`` 表示**不缓存**（每个请求都回库）。注意这**不是**「缓存永不过期」：
    ``MemoryCache.set`` 在 ``ttl <= 0`` 时把 ``expires_at`` 置为 ``None``，
    也就是**永不过期**——正好是相反的意思。所以这个分支必须由调用方
    :func:`get_account_state` 显式处理，不能直接透传给缓存。
    """
    raw = get_config("auth.account_state_ttl_seconds", _ACCOUNT_STATE_TTL_DEFAULT)
    try:
        return int(raw)
    except (TypeError, ValueError):
        logger.warning(
            "auth.account_state_ttl_seconds 不是整数（%r），按默认 %d 秒处理",
            raw,
            _ACCOUNT_STATE_TTL_DEFAULT,
        )
        return _ACCOUNT_STATE_TTL_DEFAULT


def _load_account_state(user_id: Any) -> Optional[Dict[str, Any]]:
    """回库读账号状态。

    Returns:
        ``{"found": True, "is_active": ..., "is_admin": ..., "must_change_password": ...}``；
        **用户不存在**时返回 ``None``

    Raises:
        AccountStateUnavailable: 查库失败（与「不存在」严格区分）
    """
    try:
        with DatabaseFactory.session_scope() as session:
            row = session.query(User).filter(User.id == user_id).first()
            if row is None:
                return None
            return {
                "found": True,
                "is_active": bool(row.is_active),
                "is_admin": bool(row.is_admin),
                "must_change_password": bool(row.must_change_password),
            }
    except Exception as e:  # noqa: BLE001
        raise AccountStateUnavailable(str(e)) from e


def get_account_state(user_id: Any) -> Optional[Dict[str, Any]]:
    """读账号当前状态，带短 TTL 缓存。

    Args:
        user_id: 用户 id（来自 Token）

    Returns:
        状态字典；**账号不存在**时返回 ``None``

    Raises:
        AccountStateUnavailable: 查库失败
    """
    if user_id is None:
        return None

    cache = CacheFactory.get_cache()
    key = f"{_ACCOUNT_STATE_PREFIX}:{user_id}"
    # 共享后端（Redis）：失效天然对所有副本生效，不必查版本号。
    # 内存后端：每进程一份，得靠共享版本号判断「别的副本动过没有」。
    expected_rev = None if getattr(cache, "shared", False) else shared_revision.current()
    entry = cache.get(key)
    if entry is not None:
        wrapped = isinstance(entry, dict) and "_rev" in entry
        state = entry.get("state") if wrapped else entry
        if expected_rev is None or (wrapped and entry["_rev"] == expected_rev):
            return state if state.get("found") else None
        # 版本号对不上：别的副本改过账号状态，本地这份作废。**不删 key**——
        # 它是别人的改动信号，删了就丢了，回库覆盖即可。

    state = _load_account_state(user_id)
    if state is None:
        # 「不存在」也要缓存：否则一个拿着已删账号 Token 的客户端
        # 每请求都会打一次库。
        state = {"found": False}

    ttl = account_state_ttl()
    if ttl > 0:
        cache.set(key, {"_rev": expected_rev, "state": state}, ttl=ttl)
    return state if state.get("found") else None


def invalidate_account_state(user_id: Any) -> None:
    """账号状态变了之后清掉缓存（**写穿透失效**）。

    不做这一步，管理员点完「停用」要等一个 TTL 才生效——那正是本轮要修的
    「按了没反应」。内存后端下清本地 + **推进共享版本号**（W70）：没有这一步，
    其余副本要等一个 TTL 才生效；有了它，其余副本最多晚 ``REFRESH_SECONDS``
    （默认 1 秒）。Redis 后端本身共享，删 key 即对所有副本生效，不再动版本号。

    失败只记日志、不抛：缓存清不掉最多是「晚几秒生效」，不该让一次用户更新
    整个失败。
    """
    if user_id is None:
        return
    shared = False
    try:
        cache = CacheFactory.get_cache()
        shared = bool(getattr(cache, "shared", False))
        cache.delete(f"{_ACCOUNT_STATE_PREFIX}:{user_id}")
    except Exception as e:  # noqa: BLE001
        logger.warning("清理账号状态缓存失败（不影响正确性，靠 TTL 兜底）: %s", e)
    if shared:
        return
    try:
        shared_revision.bump()
    except Exception as e:  # noqa: BLE001
        logger.warning("推进缓存版本号失败（其余副本靠 TTL 兜底）: %s", e)


# 「账号现在能不能用」的判定结果。
#   ""            —— 通过
#   "invalid"     —— Token 缺失 / 非法 / 过期
#   "inactive"    —— 账号不存在或已停用
#   "unavailable" —— 查库失败（保守拒绝）
def check_identity(token: Optional[str]) -> Tuple[Optional[Dict[str, Any]], str]:
    """解析 Token **并**核对账号当前状态。

    这是「这个请求是谁、他现在还能不能用」的**唯一入口**：中间件与
    ``require_auth`` / ``require_admin`` 都走这里，避免两处各写一份判定后
    分叉（本项目历史上吃过「同一语义两条路径」的亏）。

    **身份以库为准，不以 Token 声明为准**：

    - ``is_admin`` 取库里的值。Token 里的声明只代表「签发那一刻是管理员」，
      被降级的人不该继续持有管理权限；
    - ``must_change_password`` 取「Token 声明 **或** 库里的值」。取「或」而不是
      「以库为准」，是因为 Token 说 true 而库说 false 只可能发生在「用户改完
      口令但仍在复用旧 Token」——那正是改密前签发的凭据，继续拦才安全。

    Args:
        token: JWT Token，允许为 None

    Returns:
        ``(user, reason)``。通过时 ``reason`` 为空串、``user`` 为身份字典；
        否则 ``user`` 为 None，``reason`` 说明原因（供调用方决定日志与响应）
    """
    user = get_user_from_token(token)
    if user is None:
        return None, "invalid"

    try:
        state = get_account_state(user.get("user_id"))
    except AccountStateUnavailable as e:
        # 保守拒绝（fail-closed）。判据：能走到这一步说明请求已经带了合法 Token，
        # 此刻若放行，「停用」会在数据库抖动的窗口里静默失效——正是本轮要修的
        # 那类缺陷。而数据库真挂了的话，业务接口本来也全都跑不动，
        # 拒绝并不会额外损失什么。**必须留痕**，否则表现为「莫名集体登出」。
        logger.warning("账号状态查库失败，保守拒绝该请求: user_id=%s（%s）", user.get("user_id"), e)
        return None, "unavailable"

    if state is None or not state.get("is_active"):
        return None, "inactive"

    user["is_admin"] = bool(state.get("is_admin", False))
    user["must_change_password"] = bool(user.get("must_change_password")) or bool(state.get("must_change_password"))
    return user, ""


async def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
) -> Optional[Dict[str, Any]]:
    """获取当前用户（依赖注入）。

    第 29 轮起走 :func:`check_identity`：**不再只信 Token 里的声明**。
    中间件已经查过一次，这里第二次会命中缓存（实测 0.0002 ms），
    所以不需要把身份从中间件透传过来。

    Args:
        credentials: HTTP认证凭据

    Returns:
        用户信息或None
    """
    if credentials is None:
        return None
    user, _reason = check_identity(credentials.credentials)
    return user


async def require_auth(user: Optional[Dict[str, Any]] = Depends(get_current_user)) -> Dict[str, Any]:
    """要求认证（依赖注入）。

    Args:
        user: 用户信息

    Returns:
        用户信息

    Raises:
        HTTPException: 未认证时抛出401
    """
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="未认证",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


async def require_admin(user: Optional[Dict[str, Any]] = Depends(get_current_user)) -> Dict[str, Any]:
    """要求管理员权限（依赖注入）。

    **这是「权限」这一层的唯一入口。** 第 25 轮取证：本函数此前全仓
    **零调用**——`app/api/user_api.py` 连一个 `Depends` 都没有，于是任何
    登录用户都能 `PUT /api/users/2 {"is_admin": true}` 把自己变成管理员，
    也能改掉管理员的登录口令、删掉任何账号（实测均为 200）。

    **鉴权关闭时本函数直接放行**（见 ``auth_enabled()``）。理由：
    「权限」是「身份」的下游——鉴权关闭时没有身份，也就不存在「谁是谁」，
    权限判定无从谈起。反过来若硬拦，鉴权关闭时前端不带 Token，
    「用户与权限」页会直接 403——那是把一个安全修复
    变成一次故障。所以「开关关闭 = 不鉴权也不鉴权」这件事，
    由中间件在启动时用 warning 说明，由 ``/api/auth/status`` 如实上报。

    注意本依赖挂在 ``get_current_user`` 上而不是 ``require_auth`` 上：
    挂在后者会让「鉴权关闭」这条分支**先被 401 挡掉**，永远走不到。
    鉴权开启时，认证这一步仍然由 ``require_auth`` 完成（见函数体），
    没有第二份 401 逻辑。

    Args:
        user: 用户信息（可能为 None：没带凭据）

    Returns:
        用户信息

    Raises:
        HTTPException: 鉴权开启且未认证时 401；已认证但非管理员时 403
    """
    if not auth_enabled():
        # 匿名占位而不是 None：调用方可能直接读 user["username"]。
        return user or {"username": None, "user_id": None, "is_admin": True, "anonymous": True}

    authenticated = await require_auth(user)
    if not authenticated.get("is_admin", False):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="需要管理员权限",
        )
    return authenticated
