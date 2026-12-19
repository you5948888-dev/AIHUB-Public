"""用户与权限API。

复用已有的 ``PasswordHasher``（bcrypt）与 ``enterprise/rbac`` 角色定义，
这里补齐管理界面所需的用户 CRUD 与角色清单。

**整个模块要求管理员权限。** 第 25 轮取证：此前本模块连一个 `Depends`
都没有，于是任何登录用户都能

    GET    /api/users            → 200，读到全部用户名
    PUT    /api/users/2 {is_admin: true} → 200，把自己变成管理员
    PUT    /api/users/1 {password: ...}  → 200，接管管理员的登录口令
    DELETE /api/users/3          → 200，删掉任何账号

「用户账号」是典型的「改别人」，所以判据很直接：**改别人的东西 → 管理员**。
自助修改自己的口令走 ``POST /api/auth/password``（需要旧口令）。
"""

from typing import Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from ..core import BaseException, ExceptionFactory, get_logger
from ..core.auth import PasswordHasher, invalidate_account_state, require_admin
from ..core.database import DatabaseFactory
from ..enterprise.audit import AuditAction, AuditLevel, log_audit
from ..models import User

logger = get_logger(__name__)

# 模块级依赖：本模块下的每个路由都要求管理员。
# 写在 APIRouter 上而不是逐个路由上——逐个写迟早会漏一个，
# 而漏掉的那个正好是「删除用户」这种最危险的。
router = APIRouter(prefix="/api/users", tags=["用户与权限"], dependencies=[Depends(require_admin)])


class UserCreate(BaseModel):
    """创建用户。"""

    username: str = Field(..., min_length=2, max_length=50)
    password: str = Field(..., min_length=6, max_length=72)
    nickname: Optional[str] = Field(None, max_length=50)
    email: Optional[str] = Field(None, max_length=120)
    is_admin: bool = False


class UserUpdate(BaseModel):
    """更新用户。"""

    nickname: Optional[str] = Field(None, max_length=50)
    email: Optional[str] = Field(None, max_length=120)
    department: Optional[str] = Field(None, max_length=100)   # 第 200 轮：登录日志的「所属部门」
    is_active: Optional[bool] = None
    is_admin: Optional[bool] = None
    password: Optional[str] = Field(None, min_length=6, max_length=72)


@router.get("", summary="用户列表")
def list_users():
    """返回全部用户（不含密码）。"""
    try:
        with DatabaseFactory.session_scope() as session:
            rows = session.query(User).order_by(User.id.asc()).all()
            return {"status": "success", "data": [u.to_dict() for u in rows]}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"查询用户失败: {exc}")
        raise ExceptionFactory.database_error(f"查询用户失败: {exc}")


@router.get("/roles", summary="角色清单")
def list_roles():
    """返回内置角色及其权限说明。

    角色定义来自 ``app/enterprise/rbac.py``，此处只做展示，
    不重复维护一份角色表。
    """
    try:
        from ..enterprise.rbac import RBACManager

        manager = RBACManager()
        data = []
        for name, role in manager.roles.items():
            perms = getattr(role, "permissions", None) or []
            data.append(
                {
                    "name": name,
                    "description": getattr(role, "description", "") or "",
                    "permission_count": len(perms),
                }
            )
        return {"status": "success", "data": data}
    except BaseException:
        raise
    except Exception as exc:  # noqa: BLE001
        # 角色体系不可用不应让整个页面失败，返回空列表并记录原因
        logger.warning(f"读取角色清单失败: {exc}")
        return {"status": "success", "data": []}


@router.post("", summary="创建用户")
def create_user(payload: UserCreate):
    """创建用户，用户名需唯一。"""
    try:
        with DatabaseFactory.session_scope() as session:
            exists = session.query(User).filter(User.username == payload.username.strip()).first()
            if exists:
                raise ExceptionFactory.validation(f"用户名已存在: {payload.username}")

            user = User(
                username=payload.username.strip(),
                hashed_password=PasswordHasher.hash(payload.password),
                nickname=(payload.nickname or "").strip() or None,
                email=(payload.email or "").strip() or None,
                is_admin=payload.is_admin,
                is_active=True,
                # 口令是**管理员**替这个人设的，不是本人选的 → 要求本人改一次。
                # 判据统一为「口令由谁设定」：本人设定（注册 / 自助改密）不改，
                # 别人或系统设定（这里 / 重置 / 初始口令）都要改。
                must_change_password=True,
            )
            session.add(user)
            session.flush()
            # 新账号可能拿到一个刚被删除的 id（sqlite 不加 AUTOINCREMENT 时会复用
            # max(id)+1），而那个 id 在缓存里可能正留着一条「不存在」。
            # 不清掉的话，新账号的头 5 秒会被判成「账号不存在或已停用」。
            invalidate_account_state(user.id)
            return {"status": "success", "data": user.to_dict()}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"创建用户失败: {exc}")
        raise ExceptionFactory.database_error(f"创建用户失败: {exc}")


def _admin_count(session) -> int:
    """统计当前启用的管理员数量，用于防止把系统锁死。"""
    return session.query(User).filter(User.is_admin.is_(True), User.is_active.is_(True)).count()


@router.put("/{user_id}", summary="更新用户")
def update_user(user_id: int, payload: UserUpdate):
    """更新用户信息；不允许取消最后一个管理员的权限。"""
    try:
        with DatabaseFactory.session_scope() as session:
            user = session.query(User).filter(User.id == user_id).first()
            if not user:
                raise ExceptionFactory.not_found(f"用户不存在: {user_id}")

            # 防止把最后一个可用管理员降级或停用，导致无人能管理系统
            losing_admin = (payload.is_admin is False and user.is_admin) or (
                payload.is_active is False and user.is_active and user.is_admin
            )
            if losing_admin and _admin_count(session) <= 1:
                raise ExceptionFactory.validation("这是最后一个启用的管理员，不能降级或停用")

            if payload.nickname is not None:
                user.nickname = payload.nickname.strip() or None
            if payload.email is not None:
                user.email = payload.email.strip() or None
            if payload.department is not None:
                user.department = payload.department.strip() or None
            if payload.is_active is not None:
                user.is_active = payload.is_active
            if payload.is_admin is not None:
                user.is_admin = payload.is_admin
            if payload.password:
                user.hashed_password = PasswordHasher.hash(payload.password)
                # 管理员重置了别人的口令 → 要求本人改一次（同上判据）。
                # 否则「管理员知道这个人的口令」会长期成立。
                user.must_change_password = True

            session.flush()
            # 写穿透失效：停用 / 降级 / 重置口令都是**库里的字段**，
            # 不清缓存的话管理员点完要等一个 TTL 才生效——那正是第 29 轮要修的
            # 「按了没反应」。放在 flush 之后、return 之前，任何一条分支都覆盖到。
            invalidate_account_state(user_id)
            return {"status": "success", "data": user.to_dict()}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"更新用户失败: {exc}")
        raise ExceptionFactory.database_error(f"更新用户失败: {exc}")


@router.delete("/{user_id}", summary="删除用户")
def delete_user(user_id: int, actor: dict = Depends(require_admin)):
    """删除用户；不允许删除最后一个管理员。"""
    try:
        with DatabaseFactory.session_scope() as session:
            user = session.query(User).filter(User.id == user_id).first()
            if not user:
                raise ExceptionFactory.not_found(f"用户不存在: {user_id}")
            if user.is_admin and _admin_count(session) <= 1:
                raise ExceptionFactory.validation("这是最后一个启用的管理员，不能删除")
            username = user.username
            session.delete(user)
            # 删掉的账号，手上那个 Token 必须立刻作废（否则要等 Token 过期）。
            invalidate_account_state(user_id)
            # 第 115 轮 W22：「谁删了谁」是审计里最该留的一条。
            # ``actor`` 在鉴权关闭时是匿名占位（``user_id`` 为 None），
            # 这时如实记 anonymous —— 不留身份比留一个假身份诚实。
            log_audit(
                AuditAction.USER_DELETE,
                user_id=str(actor.get("user_id") or "anonymous"),
                level=AuditLevel.WARNING,
                resource_type="user",
                resource_id=str(user_id),
                details={
                    "target_username": username,
                    "actor_username": actor.get("username"),
                },
            )
            return {"status": "success", "data": {"id": user_id}}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"删除用户失败: {exc}")
        raise ExceptionFactory.database_error(f"删除用户失败: {exc}")
