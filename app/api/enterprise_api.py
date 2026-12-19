"""企业级API接口。

提供企业级管理功能：能力健康、指标、RBAC、审计、熔断、限流水位、计费。

**权限口径（第 138 轮）**：整组要求管理员。这里每一条读的都是**全站治理与
观测数据**（审计日志、账单、限流水位、熔断状态），写的那两条（分配角色、
重置熔断）本来就是管理员。此前只有那两条挂了 ``require_admin``，其余读接口
任何登录用户都能拿——「企业治理」页在导航里只对管理员显示，于是形成了
**界面藏了、接口没锁**的假安全：绕开界面直接请求同样能读到全站数据。
"""

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from ..core import get_config, get_logger
from ..core.auth import require_admin
from ..enterprise import (
    AuditAction,
    AuditLevel,
    Permission,
    audit_logger,
    circuit_manager,
    rbac_manager,
    usage_ledger,
)
from ..middleware.rate_limit import rate_limit_metrics, replica_count
from ..core.database import DatabaseFactory
from ..models.user import User

logger = get_logger(__name__)

router = APIRouter(
    prefix="/api/enterprise", tags=["企业管理"]
)


def _rate_limit_snapshot() -> Dict[str, Any]:
    """限流**真源**快照：中间件自己记的流量 + 它的运行时口径。

    第 129 轮：此前这里读的是 ``app/enterprise/rate_limiter.py``，
    那份实现全仓没有调用方，页面上永远是 0；真正挡请求的是
    ``app/middleware/rate_limit.py``，现已只留那一套。

    第 137 轮：改读 ``snapshot_cluster()`` —— 各副本的计数按增量合并进
    共享文件，面板得到的是**全站合计**；``replicas_seen`` 是最近 30 秒
    有心跳的副本数，读数最多滞后一个落盘间隔（5 秒）。
    """
    config = get_config("rate_limit", {}) or {}
    snapshot = rate_limit_metrics.snapshot_cluster()
    snapshot["enabled"] = bool(config.get("enabled", True))
    snapshot["replicas"] = replica_count(config)
    return snapshot


# ========== 健康检查 ==========


@router.get("/health", summary="企业能力健康检查", dependencies=[Depends(require_admin)])
def health_check():
    """**企业能力**健康检查：只报告这里真实在跑的三件事。

    数据库与缓存不在这里 —— 它们各只有一套实现，探针是
    ``/health`` 与 ``/ready``（`app/api/monitor_api.py`，挂在应用根上，
    没有 ``/api`` 前缀）。本接口的旧版还
    维护着第二套从未初始化的连接，于是**顶层永远 healthy，组件全在报错**
    （第 130 轮取证：``database`` / ``redis`` 都是 ``NoneType`` 崩溃、
    ``message_queue`` 是 ``stopped``）。

    队列也不再列为组件：它没有生产者、订阅者，``start()`` 从未调用，
    「未启用」不是一种健康状态，而是一项不存在的能力。
    有任何一项 degraded，顶层就 degraded —— 不许拿 200 和 healthy 兜底。
    """
    audit_stats = audit_logger.get_stats()
    circuit = circuit_manager.get_cluster_stats()
    breakers = circuit["breakers"]
    open_names = sorted(name for name, stats in breakers.items() if stats.get("state") == "open")

    components = {
        "audit": {
            **audit_stats,
            "status": "degraded" if audit_stats.get("persist_failures") else "healthy",
        },
        "rate_limiter": {**_rate_limit_snapshot(), "status": "healthy"},
        "circuit_breaker": {
            "status": "degraded" if open_names else "healthy",
            "total": len(breakers),
            "open": len(open_names),
            "open_names": open_names,
            "replicas_seen": circuit["replicas_seen"],
            "scope": circuit["scope"],
        },
    }
    degraded = [name for name, item in components.items() if item["status"] != "healthy"]
    return {
        "status": "degraded" if degraded else "healthy",
        "degraded": degraded,
        "components": components,
        "database_cache_probes": ["/health", "/ready"],
        "message_queue": {
            "enabled": False,
            "reason": "没有异步事件链路；不提供恒为 0 的队列统计",
        },
    }


@router.get("/metrics", summary="企业能力指标", dependencies=[Depends(require_admin)])
def get_metrics():
    """企业能力指标 —— 每一项都来自**真实在跑**的组件。

    第 130 轮删掉 database / redis / message_queue 三项：它们来自从未
    初始化过的第二套实现，数值恒为 0，与「真的没有流量」在界面上无法区分。
    数据库与缓存的真实读数见 ``/health``（`app/api/monitor_api.py`）。
    """
    return {
        "audit": audit_logger.get_stats(),
        "rate_limiter": _rate_limit_snapshot(),
        "circuit_breakers": circuit_manager.get_cluster_stats()["breakers"],
        "billing": usage_ledger.get_stats(),
    }


# ========== RBAC管理 ==========


class AssignRoleRequest(BaseModel):
    """分配角色请求。"""

    user_id: str = Field(..., description="用户ID")
    role_name: str = Field(..., description="角色名称")


@router.get("/rbac/roles", summary="获取所有角色", dependencies=[Depends(require_admin)])
def get_roles():
    """获取所有角色。"""
    return {
        "status": "success",
        "data": rbac_manager.get_all_roles(),
    }


@router.post("/rbac/assign", summary="分配角色", dependencies=[Depends(require_admin)])
def assign_role(request: AssignRoleRequest):
    """分配角色给用户。

    **要求管理员权限**：这是「给别人什么权限」。

    **注意**：角色分配目前**不参与鉴权、也不持久化**——
    ``rbac_manager`` 的角色表在内存里，重启即空，且全仓没有一处消费它。
    当前真正决定权限的是 ``users.is_admin``（见 ``require_admin``）。
    响应里如实返回这一点，避免界面把「已分配」当成「已生效」。
    """
    success = rbac_manager.assign_role(request.user_id, request.role_name)

    if not success:
        raise HTTPException(status_code=400, detail="角色不存在")

    # 记录审计日志
    audit_logger.log(
        action=AuditAction.USER_UPDATE,
        user_id=request.user_id,
        details={"role": request.role_name},
    )

    return {
        "status": "success",
        "data": {
            "user_id": request.user_id,
            "role_name": request.role_name,
            # 如实交代：这次分配不会改变任何人的权限，也不会在重启后留下。
            "persisted": False,
            "enforced": False,
            "note": "角色分配当前只用于展示，不参与鉴权，重启后丢失；实际权限以「管理员」开关（users.is_admin）为准",
        },
    }


@router.get("/rbac/user/{user_id}/permissions", summary="获取用户权限", dependencies=[Depends(require_admin)])
def get_user_permissions(user_id: str):
    """获取用户权限。"""
    roles = rbac_manager.get_user_roles(user_id)
    permissions = rbac_manager.get_user_permissions(user_id)

    return {
        "status": "success",
        "data": {
            "user_id": user_id,
            "roles": roles,
            "permissions": [p.value for p in permissions],
        },
    }


# ========== 审计日志 ==========


@router.get("/audit/logs", summary="获取审计日志")
def get_audit_logs(
    action: Optional[str] = Query(None, description="动作过滤"),
    user_id: Optional[str] = Query(None, description="用户ID过滤"),
    level: Optional[str] = Query(None, description="级别过滤"),
    address: Optional[str] = Query(None, description="IP 地址模糊过滤"),
    username: Optional[str] = Query(None, description="用户名称模糊过滤"),
    limit: int = Query(100, ge=1, le=1000),
    offset: int = Query(0, ge=0),
):
    """获取审计日志。

    ``meta.total`` 是第 193 轮为「登录日志」页补的（``data`` 形状一字未动：
    老调用方 ``unwrap()`` 拿到的仍是那个列表）。没有总数就没法做表尾
    「共 N 条 / 第 X 页」—— 而截断不披露，用户只会以为「就这么多」。
    ``meta.total`` 为 ``null`` 表示**没读到**（库与内存都不可用），不是 0 条。
    """
    action_enum = AuditAction(action) if action else None
    level_enum = AuditLevel(level) if level else None

    logs = audit_logger.get_logs(
        action=action_enum,
        user_id=user_id,
        level=level_enum,
        limit=limit,
        offset=offset,
        ip_address=address,
        username=username,
    )
    # 第 200 轮：补「所属部门」——按用户名**批量**查 users，避免逐条查库。
    # 查不到就留空串，界面显示「—」（不编一个部门出来）。
    try:
        names = {
            ((l.get("details") or {}).get("username") or l.get("user_id") or "")
            for l in logs
        }
        names = {n for n in names if n}
        dept: Dict[str, str] = {}
        if names:
            with DatabaseFactory.session_scope() as session:
                for u in session.query(User).filter(User.username.in_(list(names))).all():
                    dept[u.username] = u.department or ""
        for l in logs:
            key = (l.get("details") or {}).get("username") or l.get("user_id") or ""
            l["department"] = dept.get(key, "")
    except Exception as exc:  # 审计查询不该因为补一列而整页失败
        logger.warning(f"补所属部门失败（不影响日志本身）：{exc}")
        for l in logs:
            l.setdefault("department", "")

    total = audit_logger.count_logs(
        action=action_enum,
        user_id=user_id,
        level=level_enum,
        ip_address=address,
        username=username,
    )

    return {
        "status": "success",
        "data": logs,
        "meta": {
            "total": total,
            "limit": limit,
            "offset": offset,
            "has_more": (total is not None) and (offset + len(logs) < total),
        },
    }


@router.get("/audit/stats", summary="获取审计统计", dependencies=[Depends(require_admin)])
def get_audit_stats():
    """获取审计统计。"""
    return {
        "status": "success",
        "data": audit_logger.get_stats(),
    }


@router.get("/audit/user/{user_id}/activity", summary="获取用户活动", dependencies=[Depends(require_admin)])
def get_user_activity(user_id: str, limit: int = Query(50)):
    """获取用户活动记录。"""
    return {
        "status": "success",
        "data": audit_logger.get_user_activity(user_id, limit),
    }


# ========== 熔断器管理 ==========


@router.get("/circuit-breakers", summary="获取熔断器状态", dependencies=[Depends(require_admin)])
def get_circuit_breakers():
    """获取**全站**熔断器状态。

    ``data`` 是各副本合并后的视图：计数求和，状态取最坏（任一副本打开即 open）；
    每一行的 ``instances`` 保留各副本自己的状态。``cluster`` 给出副本数与滞后口径。
    """
    cluster = circuit_manager.get_cluster_stats()
    return {
        "status": "success",
        "data": cluster["breakers"],
        "cluster": {
            "shared": cluster["shared"],
            "scope": cluster["scope"],
            "replicas_seen": cluster["replicas_seen"],
            "stale_after_seconds": cluster["stale_after_seconds"],
        },
    }


@router.post("/circuit-breakers/{name}/reset", summary="重置熔断器",
             dependencies=[Depends(require_admin)])
def reset_circuit_breaker(name: str):
    """重置**当前副本**的指定熔断器并立即刷新共享快照。

    **要求管理员权限**：重置会让一个本来被保护的下游重新开始被打——
    这是运维动作，不是普通操作。

    多副本部署里熔断动作本来就是各副本独立执行的，所以这里**只重置当前副本**；
    其他副本会按各自的失败计数继续熔断。响应里的 ``scope: "local"`` 说的就是这件事。
    """
    breaker = circuit_manager.breakers.get(name)
    if not breaker:
        raise HTTPException(status_code=404, detail="熔断器不存在")

    breaker.reset()
    circuit_manager.publish()
    return {"status": "success", "scope": "local"}


# ========== 限流器管理 ==========


@router.get("/rate-limiters/stats", summary="获取限流器统计", dependencies=[Depends(require_admin)])
def get_rate_limiter_stats():
    """获取限流器统计。

    数据来自 ``app/middleware/rate_limit.py`` —— 全站只有这一套限流。
    ``by_scope`` 按作用域（global/api/auth/stream）分开；计数按增量合并进
    共享文件（第 137 轮），``scope: "cluster"`` / ``shared: true`` 表示这是
    **全站合计**，``replicas_seen`` 是最近 30 秒有心跳的副本数。
    """
    return {
        "status": "success",
        "data": _rate_limit_snapshot(),
    }


# ========== API 计费（2.2.2） ==========


@router.get("/billing/stats", summary="获取调用统计", dependencies=[Depends(require_admin)])
def get_billing_stats():
    """统计全部 API 调用次数与错误数。"""
    return {
        "status": "success",
        "data": usage_ledger.get_stats(),
    }


@router.get("/billing/usage", summary="获取用量明细", dependencies=[Depends(require_admin)])
def get_billing_usage(limit: int = Query(100, ge=1, le=1000)):
    """最近 API 调用明细。"""
    return {
        "status": "success",
        "data": usage_ledger.get_usage(limit),
    }


@router.get("/billing/invoice", summary="生成账单", dependencies=[Depends(require_admin)])
def generate_invoice():
    """按调用量生成计费账单。"""
    return {
        "status": "success",
        "data": usage_ledger.generate_invoice(),
    }
