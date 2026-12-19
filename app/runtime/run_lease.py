"""跨进程运行租约（谁在跑这个 run_id）。

第 134 轮把取消、检查点、批量生成、短期记忆都收到共享目录之后，还剩一个坑：
**同一个 run 被两个副本同时恢复/执行**。API 里那道 ``run_id in get_runtime().active``
只能看见本进程的活跃登记 —— 另一个副本的登记它看不见，于是两边都会从同一份
检查点往下跑，互相覆盖检查点、各烧一份 token（W72 残项，第 136 轮取证）。

这里用共享目录下的**租约文件**回答「这个 run 现在归谁」：

* ``acquire_lease`` 在跨进程锁里读-判-写：未过期且不是自己 → 返回 ``None``；
* ``refresh_lease`` 由执行进程定期续租，长任务不会中途丢租约；
* ``release_lease`` 只在令牌对得上时删除，避免把新持有者的租约删掉；
* 持有者进程被杀死时租约按 ``expires_at`` 自然过期，下一个副本可接管 ——
  租约宁可短暂挡住，也不能永久挡死。

目录默认 ``data/run-leases``，可用 ``AF_RUNTIME_LEASE_DIR`` 覆盖；多副本必须
指向同一个共享目录（与检查点、取消标记同一前置条件）。跨主机部署需要共享
文件系统或外部协调服务。
"""

from __future__ import annotations

import hashlib
import json
import os
import socket
import time
import uuid
from pathlib import Path
from typing import Dict, Optional

from ..core import get_logger
from ..core.file_lock import exclusive_lock

logger = get_logger(__name__)

__all__ = [
    "LEASE_REFRESH_SECONDS",
    "LEASE_TTL_SECONDS",
    "RuntimeLeaseHeld",
    "acquire_lease",
    "lease_dir",
    "lease_holder",
    "lease_path",
    "refresh_lease",
    "release_lease",
]

#: 租约有效期（秒）：执行进程每 30 秒续一次，崩溃后最多 120 秒可被接管。
LEASE_TTL_SECONDS = 120.0
#: 续租间隔（秒）。必须明显小于 TTL，否则一次 GC/慢请求就可能丢租约。
LEASE_REFRESH_SECONDS = 30.0


class RuntimeLeaseHeld(RuntimeError):
    """同一 run_id 的租约在别的执行者手里（未过期）。"""


def lease_dir() -> Path:
    """租约目录（环境变量优先，默认 ``data/run-leases``）。"""
    override = os.environ.get("AF_RUNTIME_LEASE_DIR")
    return Path(override) if override else Path("data") / "run-leases"


def lease_path(run_id: str) -> Path:
    """租约文件路径；用摘要而不是 run_id 本身，避免任意字符与撞名。"""
    digest = hashlib.sha256(run_id.encode("utf-8")).hexdigest()[:32]
    return lease_dir() / f"{digest}.json"


def _lock_path(run_id: str) -> Path:
    path = lease_path(run_id)
    return path.with_name(f"{path.name}.lock")


def _read(run_id: str) -> Optional[Dict[str, object]]:
    """读租约；文件不存在返回 ``None``，损坏按**已过期**处理并告警。

    与取消标记相反：取消宁可多停一次，租约不能因为一个坏文件永久挡住恢复 ——
    原子写已经保证正常路径不会留下半截文件，真出现损坏说明是外部干预，
    此时可用性优先。
    """
    path = lease_path(run_id)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning(f"租约文件不可读，按已过期处理 {path}: {exc}")
        return None
    return payload if isinstance(payload, dict) else None


def _write(run_id: str, payload: Dict[str, object]) -> None:
    path = lease_path(run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _expires(payload: Optional[Dict[str, object]]) -> float:
    if not payload:
        return 0.0
    try:
        return float(payload.get("expires_at") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def acquire_lease(
    run_id: str,
    ttl_seconds: float = LEASE_TTL_SECONDS,
    now: Optional[float] = None,
) -> Optional[str]:
    """尝试获取 run_id 的租约。

    Returns:
        成功返回本持有者的令牌；租约未过期且属于别人时返回 ``None``。
    """
    stamp = time.time() if now is None else now
    token = uuid.uuid4().hex
    with exclusive_lock(_lock_path(run_id), timeout=10.0):
        current = _read(run_id)
        if current is not None and _expires(current) > stamp:
            return None
        _write(run_id, {
            "run_id": run_id,
            "token": token,
            "owner": f"{socket.gethostname()}:{os.getpid()}",
            "acquired_at": stamp,
            "expires_at": stamp + float(ttl_seconds),
        })
    return token


def lease_holder(run_id: str, now: Optional[float] = None) -> Optional[Dict[str, object]]:
    """返回**未过期**租约的持有信息；没有或已过期返回 ``None``。"""
    stamp = time.time() if now is None else now
    current = _read(run_id)
    if current is None or _expires(current) <= stamp:
        return None
    return current


def refresh_lease(
    run_id: str,
    token: str,
    ttl_seconds: float = LEASE_TTL_SECONDS,
    now: Optional[float] = None,
) -> bool:
    """续租；令牌对不上（已被接管）返回 ``False``，调用方应停止执行。"""
    stamp = time.time() if now is None else now
    with exclusive_lock(_lock_path(run_id), timeout=10.0):
        current = _read(run_id)
        if not current or current.get("token") != token:
            return False
        _write(run_id, {**current, "expires_at": stamp + float(ttl_seconds)})
    return True


def release_lease(run_id: str, token: str) -> bool:
    """释放租约；令牌对不上时**不删**（那可能是新持有者的）。

    Returns:
        租约已不存在或已由本令牌删除返回 ``True``；被别的令牌持有时返回 ``False``。
    """
    with exclusive_lock(_lock_path(run_id), timeout=10.0):
        current = _read(run_id)
        if current is None:
            return True
        if current.get("token") != token:
            return False
        try:
            lease_path(run_id).unlink()
        except FileNotFoundError:
            return True
        return True
