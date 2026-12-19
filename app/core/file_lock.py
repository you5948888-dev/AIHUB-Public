"""跨进程独占文件锁。

**为什么需要它**（第 124 轮实测）：多副本部署里两个进程会同时改同一份文件，
而"改"的方式是**整份覆盖**：

- 用量台账 ``data/billing.json``：每个进程各有一份内存副本，落盘时
  ``os.replace`` 整份写回 —— 实测 610 次请求之后文件里只剩 **305** 次，
  另一个进程的账被静默盖掉；
- 数据库迁移：两个副本同时启动会同时跑 Alembic。

进程内的 ``threading.Lock`` 挡不住另一个进程，所以这里按**锁文件**加锁：
锁文件只用来加锁、永远不会被替换，被保护的正文文件才用 ``os.replace`` 原子换。

平台差异：

* Windows 用 ``msvcrt.locking``（字节范围锁，非阻塞 + 轮询）；
* 其它平台用 ``fcntl.flock``。

两者都是「进程退出即释放」，所以进程被强杀不会留下死锁。
"""

import os
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Optional, Union

#: 拿不到锁时多久重试一次（秒）。
_POLL_SECONDS = 0.02


class LockTimeout(RuntimeError):
    """在 ``timeout`` 内没拿到锁。"""


def _lock_handle(handle) -> None:
    """对已打开的锁文件句柄加独占锁（非阻塞；拿不到抛 ``OSError``）。"""
    handle.seek(0)
    if os.name == "nt":
        import msvcrt

        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock_handle(handle) -> None:
    handle.seek(0)
    if os.name == "nt":
        import msvcrt

        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@contextmanager
def exclusive_lock(
    path: Union[str, Path],
    timeout: Optional[float] = 30.0,
    poll: float = _POLL_SECONDS,
):
    """独占打开 ``path`` 对应的锁文件。

    Args:
        path: 锁文件路径（父目录会自动创建；**只加锁，不写内容**）
        timeout: 最多等待多少秒；``None`` 表示无限等待
        poll: 轮询间隔（秒）

    Raises:
        LockTimeout: 超时仍未拿到锁
    """
    lock_path = Path(path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(lock_path, "a+b")
    acquired = False
    try:
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            try:
                _lock_handle(handle)
                acquired = True
                break
            except OSError:
                if deadline is not None and time.monotonic() >= deadline:
                    raise LockTimeout(f"获取文件锁超时（{lock_path}，等待 {timeout}s）")
                time.sleep(poll)
        yield lock_path
    finally:
        try:
            if acquired:
                _unlock_handle(handle)
        finally:
            handle.close()


__all__ = ["LockTimeout", "exclusive_lock"]
