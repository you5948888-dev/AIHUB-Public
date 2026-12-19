"""启动期的账号引导。

管理员创建在应用启动（``app/main.py``）与 ``scripts/init_db.py`` 之间
只能有一份实现：口令生成、环境变量覆盖、历史默认口令的强制改密，
任何一处漏掉都会让「初始化完成」变成一句空话。

第 102 轮从 ``app.main`` 抽出来，原因很具体：``scripts/init_db.py``
原先自己复制了一份，只建 ``User``、没设 ``hashed_password``，
在 NOT NULL 约束上必然失败——而日志打完「数据库初始化完成」就结束了。
"""

from __future__ import annotations

import os
from pathlib import Path

from app.core.auth import AuthService, is_legacy_default_password
from app.core.database import DatabaseFactory
from app.core.file_lock import exclusive_lock
from app.core.logger import get_logger
from app.models import User

logger = get_logger(__name__)

#: 仓库根（``app/services/bootstrap.py`` 往上三层）。锁要放在所有副本都看得见、
#: 且工作目录变化也不受影响的地方 —— 与迁移锁同一目录口径。
_ROOT = Path(__file__).resolve().parents[2]

#: 管理员引导锁的位置。
ADMIN_BOOTSTRAP_LOCK = _ROOT / "data" / "admin-bootstrap.lock"

#: 出厂管理员口令。第 148 轮用户明确要求「管理员账号密码设置为 admin admin123」，
#: 因此新库不再随机生成口令，而是固定这一串、并且**不强制**首次登录修改。
#: 代价是公开默认口令：正式环境请用 ``AF_ADMIN_PASSWORD`` 覆盖，或登录后立即改。
#: ``AF_ADMIN_PASSWORD`` 优先级更高；运维显式设定的口令同样不强制修改。
DEFAULT_ADMIN_PASSWORD = "admin123"

#: 另一个副本正在建管理员时最多等它这么久（bcrypt 哈希一次只有百毫秒量级，
#: 真等不到说明对端卡死，宁可报错也不要两个进程同时写同一条记录）。
ADMIN_BOOTSTRAP_LOCK_TIMEOUT_SECONDS = 60.0


#: 参考站「业务管理 / 标签分类管理」里的 4 个默认分类（用户第 313 轮口述）。
#: 只在**表为空**时播种：用户删掉其中一个之后重启，不应该又被种回来。
DEFAULT_TAG_CATEGORIES = ("经济", "法律法规", "计算机", "软件科技")


def ensure_default_tag_categories() -> None:
    """标签分类表为空时，播种参考站的 4 个默认分类。

    幂等：有任意一条就不动。失败只记日志、不阻断启动 —— 最坏情况是分类为空，
    用户仍可以在「业务管理」里自己加，绝不因此起不来。
    """
    try:
        from app.models import TagCategory

        with DatabaseFactory.session_scope() as session:
            if session.query(TagCategory).count() > 0:
                return
            for i, name in enumerate(DEFAULT_TAG_CATEGORIES):
                session.add(TagCategory(name=name, description="", enabled=1, sort_order=i))
        logger.info("已播种默认标签分类: %s", "、".join(DEFAULT_TAG_CATEGORIES))
    except Exception as e:  # pragma: no cover
        logger.error(f"播种默认标签分类失败: {e}")


def ensure_default_admin() -> None:
    """创建 / 修复默认管理员账号（**跨进程串行**）。

    **为什么要锁**（第 124 轮取证）：这一步是「先查有没有管理员，没有就插一个」。
    两个副本同时启动会同时查到「没有」，于是各插一条、各生成一个随机口令，
    而只有其中一个的口令被打进了那一个进程的日志 —— 另一个管理员永远登不进去，
    还留在库里。读后插的竞争只能在锁外挡不住，必须把整段临界区排开。

    锁失败**不阻断启动**（与原来的口径一致）：这里原本就整体包在 ``try/except`` 里，
    最坏情况是没有管理员账号、由 ``scripts/init_db.py`` 补一次；
    但绝不静默 —— 一定留一条 error 日志。

    **口令不写死。** 第 25 轮取证：这里曾经是
    ``admin.password = hash("admin123")`` + 一行
    ``logger.info("确保默认管理员账号: admin / admin123")``。
    一个公开的字符串当口令，等于没有口令——实测用它登录后
    ``is_admin`` 为真，随后可以把自己提升、改掉别人的口令、删掉任何账号。

    口令来源（按序）：

    1. ``AF_ADMIN_PASSWORD`` 环境变量 —— 运维显式指定，视为本人选的口令，
       不要求改；
    2. 否则用出厂口令 ``admin123``（第 148 轮用户指定）。它**不**要求首次
       改密：用户要的就是「admin / admin123 能登进去」。允许公开默认口令
       是一个明确的取舍，日志里会留一条 warn 提醒正式环境覆盖它。

    已有账号的处理（历史库升级路径）：

    - 口令仍是出厂默认值且设置了 ``AF_ADMIN_PASSWORD`` → 直接换成环境变量里的值；
    - 口令仍是出厂默认值且没有设置 → 保留（就是用户要的口令），记一条 warn；
    - 口令已经是别的值（本人改过）→ 一律不动。
    """
    try:
        with exclusive_lock(ADMIN_BOOTSTRAP_LOCK, timeout=ADMIN_BOOTSTRAP_LOCK_TIMEOUT_SECONDS):
            _seed_default_admin()
    except Exception as e:  # pragma: no cover
        logger.error(f"创建默认管理员失败: {e}")


def _seed_default_admin() -> None:
    """锁内的那一段：查 → 缺则建 → 处理出厂口令。"""
    env_password = (os.getenv("AF_ADMIN_PASSWORD") or "").strip()

    with DatabaseFactory.session_scope() as session:
        admin = session.query(User).filter(User.is_admin.is_(True)).first()
        if admin is None:
            admin = User(
                username="admin",
                nickname="管理员",
                is_active=True,
                is_admin=True,
            )
            session.add(admin)

        if not admin.hashed_password:
            # 新建（或历史上没设过口令）：系统设定初始口令 → 用户指定口径不强制改
            chosen = env_password or DEFAULT_ADMIN_PASSWORD
            admin.hashed_password = AuthService.hash_password(chosen)
            admin.must_change_password = False
            if env_password:
                logger.info("已按 AF_ADMIN_PASSWORD 创建管理员账号: %s", admin.username)
            else:
                logger.warning(
                    "已创建管理员账号 %s，出厂口令为 %s（第 148 轮指定口径，"
                    "不强制改密）。任何知道默认口令的人都能登成管理员："
                    "正式环境请设置 AF_ADMIN_PASSWORD 覆盖，或登录后立即修改口令。",
                    admin.username,
                    DEFAULT_ADMIN_PASSWORD,
                )
            return

        if not is_legacy_default_password(admin.hashed_password):
            # 口令已经是本人选的，不动
            return

        if env_password:
            admin.hashed_password = AuthService.hash_password(env_password)
            admin.must_change_password = False
            logger.warning(
                "管理员账号 %s 的口令仍是出厂默认值，已按 AF_ADMIN_PASSWORD 替换。",
                admin.username,
            )
            return

        logger.warning(
            "管理员账号 %s 使用的是出厂口令 %s（第 148 轮指定口径，不强制改密）。"
            "正式环境请设置 AF_ADMIN_PASSWORD 覆盖，或登录后立即修改口令。",
            admin.username,
            DEFAULT_ADMIN_PASSWORD,
        )
