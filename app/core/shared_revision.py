"""跨进程「缓存失效版本号」（第 127 轮 W70）。

多副本 + 进程内缓存的问题（实测见 `.iteration-refinement/cache_replica_probe.py`）：
管理员在副本 A 上停用一个账号，A 只清掉**自己那份**缓存，副本 B 要等
``auth.account_state_ttl_seconds``（默认 5 秒）到期才生效 —— 这段时间里
B 仍然按旧状态放行。Redis 后端本身是共享的，不受影响。

没有 Redis 时用**共享文件里的版本号**兜底：

- 失效方：:func:`bump` —— 加跨进程文件锁 → 读 → +1 → 原子替换；
- 读方：:func:`current` —— 读文件，进程内最多记 ``REFRESH_SECONDS`` 秒。

于是跨副本失效延迟从「TTL（默认 5 秒）」缩到「约 1 秒」，且**不依赖 Redis**。
前提是各副本的数据目录共享（本项目多副本本来就要求如此：``data/`` 下的台账、
审计库都在这上面）。

版本号只用来判断「变没变」，不需要全局唯一、也不需要持久：文件不存在或内容坏了
一律当 0 —— 读方最多多查一次库，不会因此拒绝请求。
"""

import json
import os
import time
from pathlib import Path

from .file_lock import exclusive_lock
from .logger import get_logger

logger = get_logger(__name__)

#: 默认位置：与用量台账（``data/billing.json``）同一个共享目录。
DEFAULT_PATH = Path("data") / "cache-revision.json"

#: 进程内记忆的有效期（秒）。设小则跨副本生效更快、磁盘 stat 更频繁；
#: 1 秒是把「停用后 5 秒才生效」缩到「约 1 秒」的折中。
REFRESH_SECONDS = 1.0

_lock_suffix = ".lock"
_memo = {"value": None, "at": 0.0}


def revision_path() -> Path:
    """版本号文件位置（``AF_CACHE_REVISION_FILE`` 可覆盖，测试与分目录部署用）。"""
    raw = (os.getenv("AF_CACHE_REVISION_FILE") or "").strip()
    return Path(raw) if raw else DEFAULT_PATH


def _read() -> int:
    try:
        data = json.loads(revision_path().read_text(encoding="utf-8"))
        return int(data.get("revision", 0))
    except FileNotFoundError:
        return 0
    except Exception as exc:  # noqa: BLE001
        # 坏文件不能让鉴权路径失败：当 0 处理，最多多查一次库。
        logger.warning("缓存版本号文件读不出来，按 0 处理: %s", exc)
        return 0


def current(force: bool = False) -> int:
    """当前版本号；进程内记忆 ``REFRESH_SECONDS`` 秒，``force=True`` 强制真读。"""
    now = time.monotonic()
    if not force and _memo["value"] is not None and now - _memo["at"] < REFRESH_SECONDS:
        return _memo["value"]
    value = _read()
    _memo["value"] = value
    _memo["at"] = now
    return value


def bump() -> int:
    """把版本号 +1（**跨进程安全**），返回新值。"""
    path = revision_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with exclusive_lock(Path(str(path) + _lock_suffix), timeout=10.0):
        value = _read() + 1
        tmp = Path(str(path) + ".tmp")
        tmp.write_text(json.dumps({"revision": value}), encoding="utf-8")
        os.replace(tmp, path)
    _memo["value"] = value
    _memo["at"] = time.monotonic()
    return value


def reset_memo() -> None:
    """丢掉进程内记忆，强制下次真读文件（测试与排障用）。"""
    _memo["value"] = None
    _memo["at"] = 0.0