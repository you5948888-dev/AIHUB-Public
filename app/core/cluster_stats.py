"""跨进程统计文件。

多副本部署里每个进程各有一份内存计数，面板读到的那一份只够说明「这个进程」。
运维要看的是全站，而全站不能靠读某一台副本猜出来。这里沿用本项目既定的
部署前提（共享 ``data/`` 目录）把统计写成**共享 JSON**：

* 计数按**增量**合并（锁内读-加-写 + 原子替换），所以累计值不会因为
  某个副本退出、重启而变小；
* 每个进程在写盘时更新自己的心跳行，读方据此回答「当前有几个副本在报数」；
* 请求路径只改内存，后台线程按 :data:`FLUSH_INTERVAL_SECONDS` 落盘 ——
  与 ``UsageLedger`` 同一策略，代价是读数最多滞后一个落盘间隔；
* 统计文件是观测数据：写失败/读坏都**不拖垮请求**，增量放回下轮重试，
  坏文件按空处理并告警（不清空别人的账）。

目录默认 ``data/cluster-stats``，可用 ``AF_CLUSTER_STATS_DIR`` 指到共享盘。
"""

from __future__ import annotations

import json
import os
import socket
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from .file_lock import exclusive_lock
from .logger import get_logger

logger = get_logger(__name__)

#: 实例心跳多久算过期（秒）。落盘间隔的 6 倍，容忍一次卡顿或 GC。
STALE_SECONDS = 30.0

#: 后台落盘间隔（秒）。
FLUSH_INTERVAL_SECONDS = 5.0

#: 统计文件是观测数据：宁可如实回「本进程 + 未同步增量」，也不让面板等锁。
LOCK_TIMEOUT_SECONDS = 2.0

#: 心跳行保留多久（秒）；更老的行在每次写盘时清掉，避免文件无限长。
PRUNE_AFTER_SECONDS = STALE_SECONDS * 4


def cluster_stats_dir() -> Path:
    """共享统计目录（``AF_CLUSTER_STATS_DIR`` > ``data/cluster-stats``）。"""
    raw = os.environ.get("AF_CLUSTER_STATS_DIR")
    if raw is not None and str(raw).strip():
        return Path(raw)
    return Path("data") / "cluster-stats"


def instance_id() -> str:
    """本进程在统计文件里的身份（主机名 + PID，重启即换新）。"""
    return f"{socket.gethostname()}:{os.getpid()}"


class SharedJsonFile:
    """一份被多进程读写的 JSON 文件。

    写流程固定为「加锁 → 读 → 改 → 临时文件 + ``os.replace``」：
    读者要么看到旧版本、要么看到新版本，不会读到半截 JSON。
    """

    def __init__(
        self,
        kind: str,
        directory: Optional[Path] = None,
        lock_timeout: float = LOCK_TIMEOUT_SECONDS,
    ):
        self.kind = kind
        self._directory = Path(directory) if directory is not None else None
        self._lock_timeout = lock_timeout

    @property
    def directory(self) -> Path:
        return self._directory if self._directory is not None else cluster_stats_dir()

    @property
    def path(self) -> Path:
        return self.directory / f"{self.kind}.json"

    @property
    def lock_path(self) -> Path:
        return self.directory / f".{self.kind}.lock"

    def read(self) -> Dict[str, Any]:
        """读回当前内容。没有文件、读坏、不是对象 → 一律按空文件继续。"""
        if not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            logger.warning("共享统计文件读取失败（%s），按空文件继续: %s", self.path, exc)
            return {}
        return data if isinstance(data, dict) else {}

    def update(self, mutate: Callable[[Dict[str, Any]], None]) -> Optional[Dict[str, Any]]:
        """锁内读-改-写。成功返回写入的完整内容，失败（含等锁超时）返回 ``None``。"""
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            with exclusive_lock(self.lock_path, timeout=self._lock_timeout):
                data = self.read()
                mutate(data)
                self._write(data)
                return data
        except Exception as exc:  # noqa: BLE001
            logger.warning("共享统计文件写入失败（%s）: %s", self.path, exc)
            return None

    def _write(self, data: Dict[str, Any]) -> None:
        tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
        try:
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.path)
        finally:
            tmp.unlink(missing_ok=True)


def merge_counts(target: Dict[str, int], delta: Dict[str, int]) -> None:
    """把整数计数逐项累加（非整数键忽略：那是元数据，不是账）。"""
    for key, value in delta.items():
        if isinstance(value, int) and not isinstance(value, bool):
            target[key] = int(target.get(key, 0)) + value


def touch_instance(data: Dict[str, Any], instance: str, now: Optional[float] = None) -> None:
    """更新本实例的心跳行。"""
    instances = data.setdefault("instances", {})
    if not isinstance(instances, dict):
        instances = {}
        data["instances"] = instances
    instances[instance] = {"pid": os.getpid(), "updated_at": now if now is not None else time.time()}


def prune_instances(data: Dict[str, Any], now: Optional[float] = None) -> None:
    """丢掉超过 :data:`PRUNE_AFTER_SECONDS` 没心跳的行。"""
    now = now if now is not None else time.time()
    instances = data.get("instances")
    if not isinstance(instances, dict):
        data["instances"] = {}
        return
    stale = []
    for key, row in instances.items():
        if not isinstance(row, dict):
            stale.append(key)
            continue
        try:
            updated_at = float(row.get("updated_at", 0))
        except (TypeError, ValueError):
            stale.append(key)
            continue
        if now - updated_at > PRUNE_AFTER_SECONDS:
            stale.append(key)
    for key in stale:
        instances.pop(key, None)


def live_instances(
    data: Dict[str, Any],
    now: Optional[float] = None,
    stale_seconds: float = STALE_SECONDS,
) -> Dict[str, Dict[str, Any]]:
    """心跳仍在有效期内的实例（附 ``age_seconds``）。"""
    now = now if now is not None else time.time()
    instances = data.get("instances")
    if not isinstance(instances, dict):
        return {}
    live: Dict[str, Dict[str, Any]] = {}
    for key, row in instances.items():
        if not isinstance(row, dict):
            continue
        try:
            age = now - float(row.get("updated_at", 0))
        except (TypeError, ValueError):
            continue
        if age <= stale_seconds:
            live[key] = {**row, "age_seconds": round(max(age, 0.0), 1)}
    return live


__all__ = [
    "FLUSH_INTERVAL_SECONDS",
    "LOCK_TIMEOUT_SECONDS",
    "PRUNE_AFTER_SECONDS",
    "STALE_SECONDS",
    "SharedJsonFile",
    "cluster_stats_dir",
    "instance_id",
    "live_instances",
    "merge_counts",
    "prune_instances",
    "touch_instance",
]
