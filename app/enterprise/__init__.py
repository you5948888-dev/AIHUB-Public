"""企业级模块。

提供企业级功能：
- 审计日志（落库 + 内存窗口）
- RBAC 权限（内存角色表，不参与鉴权，见 ``enterprise_api`` 的如实交代）
- 熔断器（接在模型调用 ``app/runtime/llm.py`` 上）
- 计费用量台账（内存权威 + 定时落盘）

第 130 轮删掉了三套**从未初始化**的实现：
``database.py``（第二套读写分离引擎）、``cache.py``（第二套 Redis/内存缓存）、
``message_queue.py``（没有生产者、没有订阅者、``start()`` 从未调用）。
企业页此前读它们，于是数据库查询数、Redis 命中率、队列条数永远是 0，
而 ``/api/enterprise/health`` 还在顶层报 ``healthy`` —— 见
``app/api/enterprise_api.py`` 现在只报告真实在跑的三件事。

限流**不在**本包：全站唯一实现是 ``app/middleware/rate_limit.py``
（第 129 轮删掉了这里那份同名但零调用方的第二实现）。
"""

from .audit import AuditAction, AuditLevel, AuditLogger, audit_logger, log_audit
from .billing import (
    UsageLedger,
    UsageMiddleware,
    register_usage_middleware,
    usage_ledger,
)
from .circuit_breaker import (
    CircuitBreaker,
    CircuitBreakerConfig,
    CircuitBreakerManager,
    CircuitBreakerOpenError,
    circuit_breaker,
    circuit_manager,
)
from .rbac import Permission, RBACManager, assign_role, rbac_manager

__all__ = [
    # RBAC
    "RBACManager",
    "rbac_manager",
    "Permission",
    "assign_role",
    # 审计
    "AuditLogger",
    "audit_logger",
    "AuditAction",
    "AuditLevel",
    "log_audit",
    # 熔断器
    "CircuitBreaker",
    "CircuitBreakerConfig",
    "CircuitBreakerManager",
    "circuit_manager",
    "circuit_breaker",
    "CircuitBreakerOpenError",
    # 计费
    "UsageLedger",
    "UsageMiddleware",
    "usage_ledger",
    "register_usage_middleware",
]
