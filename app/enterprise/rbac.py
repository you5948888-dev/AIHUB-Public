"""企业级RBAC权限模块：**角色与权限的登记、展示**。

第 119 轮删掉了 ``check_permission`` 的两个入口（管理器方法 + 模块级函数）：
全仓没有逐用户身份（请求侧只有管理员开关 ``users.is_admin``），
检查结果没有任何调用者采信 —— 留着它会让人误以为 RBAC 在鉴权。
``/api/enterprise/rbac/*`` 仍按角色表展示角色与某用户的权限集合，
响应里如实标注 ``enforced: False``。
"""

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Set

from ..core import get_logger

logger = get_logger(__name__)


class Permission(str, Enum):
    """权限枚举。"""

    # 用户权限
    USER_READ = "user:read"
    USER_WRITE = "user:write"
    USER_DELETE = "user:delete"

    # 对话权限
    CONVERSATION_READ = "conversation:read"
    CONVERSATION_WRITE = "conversation:write"
    CONVERSATION_DELETE = "conversation:delete"

    # 知识库权限
    KNOWLEDGE_READ = "knowledge:read"
    KNOWLEDGE_WRITE = "knowledge:write"
    KNOWLEDGE_DELETE = "knowledge:delete"

    # 系统权限
    SYSTEM_ADMIN = "system:admin"
    SYSTEM_MONITOR = "system:monitor"

    # 评估权限
    EVALUATION_READ = "evaluation:read"
    EVALUATION_WRITE = "evaluation:write"


@dataclass
class Role:
    """角色。"""

    name: str
    description: str
    permissions: Set[Permission] = field(default_factory=set)


class RBACManager:
    """RBAC管理器。"""

    _instance: Optional["RBACManager"] = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self):
        if hasattr(self, "_initialized"):
            return

        self._initialized = True
        self.logger = get_logger("rbac")

        # 角色定义
        self.roles: Dict[str, Role] = {}

        # 用户角色映射
        self.user_roles: Dict[str, List[str]] = {}

        # 初始化默认角色
        self._init_default_roles()

    def _init_default_roles(self) -> None:
        """初始化默认角色。"""
        # 普通用户
        self.add_role(
            Role(
                name="user",
                description="普通用户",
                permissions={
                    Permission.USER_READ,
                    Permission.CONVERSATION_READ,
                    Permission.CONVERSATION_WRITE,
                    Permission.KNOWLEDGE_READ,
                },
            )
        )

        # 高级用户
        self.add_role(
            Role(
                name="premium_user",
                description="高级用户",
                permissions={
                    Permission.USER_READ,
                    Permission.CONVERSATION_READ,
                    Permission.CONVERSATION_WRITE,
                    Permission.CONVERSATION_DELETE,
                    Permission.KNOWLEDGE_READ,
                    Permission.KNOWLEDGE_WRITE,
                    Permission.EVALUATION_READ,
                },
            )
        )

        # 管理员
        self.add_role(
            Role(
                name="admin",
                description="管理员",
                permissions={
                    Permission.USER_READ,
                    Permission.USER_WRITE,
                    Permission.USER_DELETE,
                    Permission.CONVERSATION_READ,
                    Permission.CONVERSATION_WRITE,
                    Permission.CONVERSATION_DELETE,
                    Permission.KNOWLEDGE_READ,
                    Permission.KNOWLEDGE_WRITE,
                    Permission.KNOWLEDGE_DELETE,
                    Permission.SYSTEM_ADMIN,
                    Permission.SYSTEM_MONITOR,
                    Permission.EVALUATION_READ,
                    Permission.EVALUATION_WRITE,
                },
            )
        )

        # 超级管理员
        self.add_role(
            Role(
                name="super_admin",
                description="超级管理员",
                permissions=set(Permission),  # 所有权限
            )
        )

        self.logger.info("默认角色初始化完成")

    def add_role(self, role: Role) -> None:
        """添加角色。"""
        self.roles[role.name] = role
        self.logger.info(f"添加角色: {role.name}")

    def assign_role(self, user_id: str, role_name: str) -> bool:
        """分配角色。"""
        if role_name not in self.roles:
            self.logger.warning(f"角色不存在: {role_name}")
            return False

        if user_id not in self.user_roles:
            self.user_roles[user_id] = []

        if role_name not in self.user_roles[user_id]:
            self.user_roles[user_id].append(role_name)
            self.logger.info(f"分配角色: {user_id} -> {role_name}")

        return True

    def get_user_roles(self, user_id: str) -> List[str]:
        """获取用户角色。"""
        return self.user_roles.get(user_id, ["user"])  # 默认普通用户

    def get_user_permissions(self, user_id: str) -> Set[Permission]:
        """获取用户权限。"""
        roles = self.get_user_roles(user_id)
        permissions = set()

        for role_name in roles:
            role = self.roles.get(role_name)
            if role:
                permissions.update(role.permissions)

        return permissions

    def get_all_roles(self) -> List[Dict[str, Any]]:
        """获取所有角色。"""
        return [
            {
                "name": role.name,
                "description": role.description,
                "permissions": [p.value for p in role.permissions],
            }
            for role in self.roles.values()
        ]


# 全局实例
rbac_manager = RBACManager()


def assign_role(user_id: str, role_name: str) -> bool:
    """分配角色。"""
    return rbac_manager.assign_role(user_id, role_name)
