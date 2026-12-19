"""跨进程运行控制信号（取消标记）。

取消是**协作式**的：策略在每一步开头调用 ``ctx.raise_if_cancelled()``。
第 134 轮之前取消只写 ``RunContext._cancelled``，而 ``RunContext`` 只活在
执行它的那个进程里 —— 取消请求路由到另一个副本时，原副本收不到任何信号，
会继续把 token 烧完。

这里用**共享目录下的标记文件**把信号送过去：

* ``request_cancel`` 原子写标记（``os.replace``，与记账/版本号同一套做法）；
* ``cancel_requested_reason`` 在执行进程的每个检查点读一次；
* ``clear_cancel`` 在运行结束后清理，避免同名 run_id 下次一启动就被取消。

目录默认 ``data/run-cancels``，可用 ``AF_RUNTIME_CANCEL_DIR`` 覆盖。
多副本必须指向同一个共享目录（与 ``data/checkpoints`` 同一前置条件）；
跨主机部署需要共享文件系统或外部协调服务。
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Optional

from ..core import get_logger

logger = get_logger(__name__)

__all__ = ["cancel_dir", "request_cancel", "cancel_requested_reason", "clear_cancel"]


def cancel_dir() -> Path:
    """取消标记目录（环境变量优先，默认 ``data/run-cancels``）。"""
    override = os.environ.get("AF_RUNTIME_CANCEL_DIR")
    return Path(override) if override else Path("data") / "run-cancels"


def _marker_path(run_id: str) -> Path:
    """标记文件路径；用摘要而不是 run_id 本身，避免任意字符与撞名。"""
    digest = hashlib.sha256(run_id.encode("utf-8")).hexdigest()[:32]
    return cancel_dir() / f"{digest}.json"


def request_cancel(run_id: str, reason: str = "用户请求取消") -> Path:
    """写入取消标记（跨进程可见）。写失败会抛出，由调用方如实报错。"""
    path = _marker_path(run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"run_id": run_id, "reason": reason, "requested_at": time.time()}
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)
    return path


def cancel_requested_reason(run_id: str) -> Optional[str]:
    """读取取消原因；没有标记返回 ``None``。

    标记存在但读不出来时**按已取消处理**：取消是止损动作，
    宁可多停一次也不能因为文件损坏继续烧 token。
    """
    path = _marker_path(run_id)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning(f"取消标记不可读，按已取消处理 {path}: {exc}")
        return "取消标记不可读"
    reason = str(payload.get("reason") or "").strip()
    return reason or "运行已取消"


def clear_cancel(run_id: str) -> None:
    """清理取消标记；不存在视为已清理。"""
    try:
        _marker_path(run_id).unlink()
    except FileNotFoundError:
        return
    except OSError as exc:  # pragma: no cover - 目录权限异常
        logger.warning(f"清理取消标记失败 {run_id}: {exc}")
