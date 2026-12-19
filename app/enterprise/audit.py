"""企业级审计日志模块。

支持：
- 操作审计
- 安全审计
- 合规辅助

**存储**（第 121 轮 W25）：每条记录同时写进 ``audit_logs`` 表（模型
``app/models/audit_log.py``，迁移 ``0002_audit_logs``）与进程内的最近窗口
``AuditLogger.logs``。查询与统计**优先读库**，库不可用才退回内存窗口。

三条必须一起成立的口径：

1. **保留上限**：库与内存都保留最近 ``max_logs`` 条（默认 100000），
   超出后删最旧的 —— 上限是磁盘与查询延迟的闸门，不是「可以无限增长」；
2. **写失败降级**：审计是旁路，写库失败**不许**让登录/删除请求失败；
   该条只留在内存窗口，并累计 ``stats["persist_failures"]``；
3. **不是合规留痕**：没有防篡改、没有归档/签名、没有导出审计链。
   界面措辞照此写（见 ``templates/index.html`` 的「审计日志」子页），
   不许把「落库了」说成「合规了」。

出处：第 115 轮登记 W25，第 121 轮接线。
"""

import json
import time
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Optional

from ..core import get_logger

logger = get_logger(__name__)


class AuditAction(str, Enum):
    """审计动作。

    **第 115 轮 W22 收缩**：这里原来有 16 条取值，链路里只有 1 条真有生产者
    （``USER_UPDATE``，``app/api/enterprise_api.py`` 的角色分配）。剩下的 15 条
    只是「声明了没人写」，后果不是功能缺失而是**假筛选框**：审计页的「动作过滤」
    把 ``conversation.create`` / ``knowledge.upload`` 当成可查的取值输进去，
    永远返回空列表，用户只会以为「没有发生过这件事」。

    本轮把每个取值都配上真实埋点，并删掉配不上的那些 ——
    判据是「枚举里的每一条都能在 ``app/`` 里 grep 到写入点」，
    由 ``tests/test_audit_wired.py`` 守住（新加一条没有生产者的取值 = 变红）。

    被删的 11 条与理由（要恢复请先补埋点，再补本文件的登记）：
    - ``USER_LOGOUT``：全仓没有登出接口，前端「退出」只是丢掉本地 Token；
    - ``CONVERSATION_CREATE`` / ``CONVERSATION_UPDATE``：对话改名/新建是高频
      普通操作，不是审计事件；真要审计的是删除；
    - ``KNOWLEDGE_UPLOAD`` / ``KNOWLEDGE_DELETE`` / ``KNOWLEDGE_REINDEX``：
      知识库侧的写入没有带身份的审计需求，相关动作已有服务层日志；
    - ``QUERY_SUBMIT`` / ``QUERY_FEEDBACK``：每次问答都写一条会把内存里的
      ``logs``（上限 100000）冲满，等于把安全事件挤出窗口；
    - ``SYSTEM_CONFIG_UPDATE`` / ``SYSTEM_CACHE_CLEAR`` / ``SYSTEM_REINDEX``：
      这三类动作在界面上还没有入口，接线时再登记。
    """

    USER_LOGIN = "user.login"
    USER_REGISTER = "user.register"
    USER_UPDATE = "user.update"
    USER_DELETE = "user.delete"
    CONVERSATION_DELETE = "conversation.delete"


class AuditLevel(str, Enum):
    """审计级别。"""

    INFO = "info"
    WARNING = "warning"
    ERROR = "error"
    CRITICAL = "critical"


@dataclass
class AuditLog:
    """审计日志。"""

    id: str
    timestamp: float
    action: AuditAction
    level: AuditLevel
    user_id: Optional[str]
    resource_type: Optional[str]
    resource_id: Optional[str]
    details: Dict[str, Any]
    ip_address: Optional[str]
    user_agent: Optional[str]
    status: str = "success"
    error_message: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class AuditLogger:
    """审计日志记录器。"""

    _instance: Optional["AuditLogger"] = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self):
        if hasattr(self, "_initialized"):
            return

        self._initialized = True
        self.logger = get_logger("audit")
        self.logs: List[AuditLog] = []
        self.max_logs = 100000  # 内存窗口与库共用的保留上限

        # 统计口径：内存侧始终维护（库不可用时它才是答案）；
        # persist_failures 记录「写库失败、本条只留在内存」的次数。
        self.stats = {
            "total": 0,
            "by_action": {},
            "by_level": {},
            "errors": 0,
            "persist_failures": 0,
        }

        # 裁剪不是每条都跑：攒够 _prune_every 条写入再删一次旧记录。
        # 上限因此允许被短暂超过 _prune_every 条，换来写路径不做大查询。
        self._writes_since_prune = 0
        self._prune_every = 100

    def log(
        self,
        action: AuditAction,
        level: AuditLevel = AuditLevel.INFO,
        user_id: Optional[str] = None,
        resource_type: Optional[str] = None,
        resource_id: Optional[str] = None,
        details: Dict[str, Any] = None,
        ip_address: Optional[str] = None,
        user_agent: Optional[str] = None,
        status: str = "success",
        error_message: Optional[str] = None,
    ) -> str:
        """记录审计日志：先落内存窗口，再写库（写库失败降级，不抛）。"""
        audit_log = AuditLog(
            id=str(uuid.uuid4()),
            timestamp=time.time(),
            action=action,
            level=level,
            user_id=user_id,
            resource_type=resource_type,
            resource_id=resource_id,
            details=details or {},
            ip_address=ip_address,
            user_agent=user_agent,
            status=status,
            error_message=error_message,
        )

        self._remember(audit_log)
        self._persist(audit_log)

        # 输出日志
        log_msg = f"[{action.value}] user={user_id} status={status}"
        if level == AuditLevel.ERROR or level == AuditLevel.CRITICAL:
            self.logger.error(log_msg)
        elif level == AuditLevel.WARNING:
            self.logger.warning(log_msg)
        else:
            self.logger.info(log_msg)

        return audit_log.id

    def _remember(self, audit_log: AuditLog) -> None:
        """维护内存窗口与内存统计（库不可用时的查询来源）。"""
        self.logs.append(audit_log)
        if len(self.logs) > self.max_logs:
            self.logs = self.logs[-self.max_logs :]

        self.stats["total"] += 1
        action = audit_log.action.value
        level = audit_log.level.value
        self.stats["by_action"][action] = self.stats["by_action"].get(action, 0) + 1
        self.stats["by_level"][level] = self.stats["by_level"].get(level, 0) + 1
        if audit_log.status == "error":
            self.stats["errors"] += 1

    def _persist(self, audit_log: AuditLog) -> None:
        """写库；失败只留 warning + 计数，**绝不向调用方抛**。"""
        try:
            from ..core.database import DatabaseFactory
            from ..models.audit_log import AuditLogRecord

            row = AuditLogRecord(
                id=audit_log.id,
                timestamp=audit_log.timestamp,
                action=audit_log.action.value,
                level=audit_log.level.value,
                user_id=audit_log.user_id,
                resource_type=audit_log.resource_type,
                resource_id=audit_log.resource_id,
                details_json=json.dumps(audit_log.details, ensure_ascii=False, default=str),
                ip_address=audit_log.ip_address,
                user_agent=audit_log.user_agent,
                status=audit_log.status,
                error_message=audit_log.error_message,
            )
            with DatabaseFactory.session_scope() as session:
                session.add(row)
            self._writes_since_prune += 1
            self._prune_if_due()
        except Exception as exc:  # noqa: BLE001 - 审计不许阻断业务
            self.stats["persist_failures"] += 1
            self.logger.warning("审计日志落库失败，本条只留在内存窗口: %s", exc)

    def _prune_if_due(self) -> None:
        """按 ``max_logs`` 裁掉库里最旧的记录（每 ``_prune_every`` 次写入一次）。"""
        if self._writes_since_prune < self._prune_every:
            return
        self._writes_since_prune = 0
        try:
            from sqlalchemy import and_, or_

            from ..core.database import DatabaseFactory
            from ..models.audit_log import AuditLogRecord

            with DatabaseFactory.session_scope() as session:
                if self.max_logs <= 0:
                    session.query(AuditLogRecord).delete(synchronize_session=False)
                    return
                cutoff = (
                    session.query(AuditLogRecord.timestamp, AuditLogRecord.id)
                    .order_by(AuditLogRecord.timestamp.desc(), AuditLogRecord.id.desc())
                    .offset(self.max_logs - 1)
                    .limit(1)
                    .first()
                )
                if cutoff is None:  # 还没到上限
                    return
                cutoff_ts, cutoff_id = cutoff
                session.query(AuditLogRecord).filter(
                    or_(
                        AuditLogRecord.timestamp < cutoff_ts,
                        and_(
                            AuditLogRecord.timestamp == cutoff_ts,
                            AuditLogRecord.id < cutoff_id,
                        ),
                    )
                ).delete(synchronize_session=False)
        except Exception as exc:  # noqa: BLE001 - 裁剪失败不影响写入
            self.logger.warning("审计日志裁剪失败（留待下次）: %s", exc)

    @staticmethod
    def _database_ready() -> bool:
        """库是否可用。``get_engine`` 是公开入口，未初始化时抛 RuntimeError。"""
        from ..core.database import DatabaseFactory

        try:
            DatabaseFactory.get_engine()
        except RuntimeError:
            return False
        return True

    def get_logs(
        self,
        action: Optional[AuditAction] = None,
        user_id: Optional[str] = None,
        level: Optional[AuditLevel] = None,
        limit: int = 100,
        offset: int = 0,
        ip_address: Optional[str] = None,
        username: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """获取审计日志：优先读库（跨重启），库不可用退回内存窗口。

        ``ip_address`` / ``username`` 是第 193 轮为「登录日志」页加的**附加筛选**
        （精确匹配沿用 ``user_id``，这两个是模糊匹配：地址按 IP 片段、用户名称按
        用户名）。老调用方不传就与原来完全一致。
        """
        rows = self._read_from_database(
            action, user_id, level, limit, offset, ip_address, username
        )
        if rows is not None:
            return rows
        return self._read_from_memory(
            action, user_id, level, limit, offset, ip_address, username
        )

    def count_logs(
        self,
        action: Optional[AuditAction] = None,
        user_id: Optional[str] = None,
        level: Optional[AuditLevel] = None,
        ip_address: Optional[str] = None,
        username: Optional[str] = None,
    ) -> Optional[int]:
        """与 :meth:`get_logs` **同一套筛选**的条数；读不出来返回 ``None``。

        为什么必须和 ``get_logs`` 共用 ``_apply_db_filters``：两处各写一份筛选，
        迟早一处改了另一处没改 —— 那样「共 N 条」与列出来的行就对不上，而这种
        不一致在界面上看不出是谁错了。``None`` = 没读到（不是 0 条）。
        """
        if self._database_ready():
            try:
                from sqlalchemy import func

                from ..core.database import DatabaseFactory
                from ..models.audit_log import AuditLogRecord

                with DatabaseFactory.session_scope() as session:
                    query = self._apply_db_filters(
                        session.query(func.count(AuditLogRecord.id)),
                        action=action, user_id=user_id, level=level,
                        ip_address=ip_address, username=username,
                    )
                    return int(query.scalar() or 0)
            except Exception as exc:  # noqa: BLE001 - 读失败退回内存计数
                self.logger.warning("审计日志计数读库失败，退回内存窗口: %s", exc)

        action_value = getattr(action, "value", str(action)) if action is not None else None
        level_value = getattr(level, "value", str(level)) if level is not None else None
        return sum(
            1
            for log in self.logs
            if self._match_memory(
                log, action_value=action_value, level_value=level_value,
                user_id=user_id, ip_address=ip_address, username=username,
            )
        )

    @staticmethod
    def _apply_db_filters(
        query,
        *,
        action: Optional[AuditAction],
        user_id: Optional[str],
        level: Optional[AuditLevel],
        ip_address: Optional[str],
        username: Optional[str],
    ):
        """把筛选条件贴到查询上（``get_logs`` 与 ``count_logs`` 的唯一一份）。

        「用户名称」为什么是两个条件：登录**成功**那条记的 ``user_id`` 是数字主键
        （``str(user.id)``，见 ``auth_api.login``），用户名在 ``details.username`` 里；
        登录**失败**那条的 ``user_id`` 直接就是用户名。只看 ``user_id`` 会让按用户名
        搜索漏掉全部成功登录 —— 那正是用户最想查的那些。
        """
        from sqlalchemy import or_

        from ..models.audit_log import AuditLogRecord as R

        if action is not None:
            query = query.filter(R.action == getattr(action, "value", str(action)))
        if user_id:
            query = query.filter(R.user_id == user_id)
        if level is not None:
            query = query.filter(R.level == getattr(level, "value", str(level)))
        if ip_address:
            query = query.filter(R.ip_address.contains(ip_address))
        if username:
            query = query.filter(
                or_(R.user_id == username, R.details_json.contains(f'"username": "{username}"'))
            )
        return query

    @staticmethod
    def _match_memory(
        log: "AuditLog",
        *,
        action_value: Optional[str],
        level_value: Optional[str],
        user_id: Optional[str],
        ip_address: Optional[str],
        username: Optional[str],
    ) -> bool:
        """内存窗口版的同一套筛选（库不可用时的兜底，判据与 SQL 那侧对齐）。"""
        if action_value is not None and log.action.value != action_value:
            return False
        if level_value is not None and log.level.value != level_value:
            return False
        if user_id and log.user_id != user_id:
            return False
        if ip_address and ip_address not in (log.ip_address or ""):
            return False
        if username:
            in_details = (log.details or {}).get("username") == username
            if log.user_id != username and not in_details:
                return False
        return True

    def _read_from_database(
        self,
        action: Optional[AuditAction],
        user_id: Optional[str],
        level: Optional[AuditLevel],
        limit: int,
        offset: int,
        ip_address: Optional[str] = None,
        username: Optional[str] = None,
    ) -> Optional[List[Dict[str, Any]]]:
        """读库；库不可用/查询失败返回 ``None``（调用方退回内存）。"""
        if not self._database_ready():
            return None
        try:
            from ..core.database import DatabaseFactory
            from ..models.audit_log import AuditLogRecord

            with DatabaseFactory.session_scope() as session:
                query = self._apply_db_filters(
                    session.query(AuditLogRecord),
                    action=action, user_id=user_id, level=level,
                    ip_address=ip_address, username=username,
                )
                rows = (
                    query.order_by(AuditLogRecord.timestamp.desc(), AuditLogRecord.id.desc())
                    .offset(offset)
                    .limit(limit)
                    .all()
                )
                return [row.to_dict() for row in rows]
        except Exception as exc:  # noqa: BLE001 - 读失败不许让审计页整页崩
            self.logger.warning("审计日志读库失败，退回内存窗口: %s", exc)
            return None

    def _read_from_memory(
        self,
        action: Optional[AuditAction],
        user_id: Optional[str],
        level: Optional[AuditLevel],
        limit: int,
        offset: int,
        ip_address: Optional[str] = None,
        username: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """内存窗口查询（库不可用时的兜底，也是本进程未落库记录的唯一来源）。"""
        action_value = getattr(action, "value", str(action)) if action is not None else None
        level_value = getattr(level, "value", str(level)) if level is not None else None

        filtered = [
            log
            for log in self.logs
            if self._match_memory(
                log, action_value=action_value, level_value=level_value,
                user_id=user_id, ip_address=ip_address, username=username,
            )
        ]
        filtered.sort(key=lambda x: x.timestamp, reverse=True)
        return [log.to_dict() for log in filtered[offset : offset + limit]]

    def get_stats(self) -> Dict[str, Any]:
        """获取统计信息：优先按库聚合（跨重启），库不可用退回内存计数。"""
        stats = self._stats_from_database()
        if stats is not None:
            stats["persist_failures"] = self.stats["persist_failures"]
            stats["source"] = "database"
            return stats

        return {
            "total": self.stats["total"],
            "by_action": dict(self.stats["by_action"]),
            "by_level": dict(self.stats["by_level"]),
            "errors": self.stats["errors"],
            "persist_failures": self.stats["persist_failures"],
            "source": "memory",
        }

    def _stats_from_database(self) -> Optional[Dict[str, Any]]:
        if not self._database_ready():
            return None
        try:
            from sqlalchemy import func

            from ..core.database import DatabaseFactory
            from ..models.audit_log import AuditLogRecord

            with DatabaseFactory.session_scope() as session:
                total = session.query(func.count(AuditLogRecord.id)).scalar() or 0
                errors = (
                    session.query(func.count(AuditLogRecord.id))
                    .filter(AuditLogRecord.status == "error")
                    .scalar()
                    or 0
                )
                by_action = dict(
                    session.query(AuditLogRecord.action, func.count(AuditLogRecord.id))
                    .group_by(AuditLogRecord.action)
                    .all()
                )
                by_level = dict(
                    session.query(AuditLogRecord.level, func.count(AuditLogRecord.id))
                    .group_by(AuditLogRecord.level)
                    .all()
                )
            return {
                "total": total,
                "by_action": by_action,
                "by_level": by_level,
                "errors": errors,
            }
        except Exception as exc:  # noqa: BLE001 - 统计失败退回内存计数
            self.logger.warning("审计统计读库失败，退回内存计数: %s", exc)
            return None

    def get_user_activity(self, user_id: str, limit: int = 50) -> List[Dict[str, Any]]:
        """获取用户活动。"""
        return self.get_logs(user_id=user_id, limit=limit)


# 全局实例
audit_logger = AuditLogger()


# 便捷函数
def log_audit(
    action: AuditAction,
    user_id: Optional[str] = None,
    details: Dict[str, Any] = None,
    **kwargs,
) -> str:
    """记录审计日志。"""
    return audit_logger.log(
        action=action,
        user_id=user_id,
        details=details,
        **kwargs,
    )
