"""运行检查点存储。

检查点让「长任务被打断后可以续跑」：每完成一轮，策略把 ``RunState``
（消息历史 + 步数 + 工具调用）写入存储；调用 ``AgentRuntime.resume(run_id)``
即可从断点继续，而不必从头重跑已经花掉的 token。

提供两种实现：
- ``InMemoryCheckpointStore``：进程内字典，适合单机与测试；
- ``FileCheckpointStore``：JSON 落盘，进程重启后仍可恢复。
"""

from __future__ import annotations

import json
import os
import time
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..core import get_logger
from .errors import CheckpointError
from .types import RunState

logger = get_logger(__name__)

__all__ = [
    "CheckpointStore",
    "InMemoryCheckpointStore",
    "FileCheckpointStore",
    "default_checkpoint_dir",
    "get_default_store",
]


def default_checkpoint_dir() -> str:
    """文件检查点目录：环境变量优先，默认 ``data/checkpoints``。

    多副本必须指向同一个共享目录，否则恢复请求落到另一个副本时
    看到的仍是「没有可恢复的检查点」。
    """
    return os.environ.get("AF_CHECKPOINT_DIR") or str(Path("data") / "checkpoints")


class CheckpointStore(ABC):
    """检查点存储接口。"""

    @abstractmethod
    def save(self, run_id: str, state: RunState) -> None:
        """写入/覆盖某次运行的检查点。"""
        raise NotImplementedError

    @abstractmethod
    def load(self, run_id: str) -> Optional[RunState]:
        """读取检查点；不存在返回 ``None``。"""
        raise NotImplementedError

    @abstractmethod
    def delete(self, run_id: str) -> bool:
        """删除检查点，返回是否删除成功。"""
        raise NotImplementedError

    def exists(self, run_id: str) -> bool:
        """检查点是否存在。"""
        return self.load(run_id) is not None


class InMemoryCheckpointStore(CheckpointStore):
    """进程内检查点存储。"""

    def __init__(self, max_entries: int = 256) -> None:
        self._data: Dict[str, Dict[str, Any]] = {}
        self._order: List[str] = []
        self.max_entries = max_entries

    def save(self, run_id: str, state: RunState) -> None:
        """写入检查点，超出容量时淘汰最旧的条目。"""
        self._data[run_id] = {"saved_at": time.time(), "state": state.to_dict()}
        if run_id in self._order:
            self._order.remove(run_id)
        self._order.append(run_id)
        while len(self._order) > self.max_entries:
            evicted = self._order.pop(0)
            self._data.pop(evicted, None)

    def load(self, run_id: str) -> Optional[RunState]:
        """读取检查点。"""
        record = self._data.get(run_id)
        if record is None:
            return None
        return RunState.from_dict(record["state"])

    def delete(self, run_id: str) -> bool:
        """删除检查点。"""
        existed = self._data.pop(run_id, None) is not None
        if run_id in self._order:
            self._order.remove(run_id)
        return existed


class FileCheckpointStore(CheckpointStore):
    """JSON 文件检查点存储。"""

    def __init__(self, directory: Optional[str] = None) -> None:
        self.directory = Path(directory or default_checkpoint_dir())
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
        except OSError as exc:  # pragma: no cover - 目录不可写
            raise CheckpointError(f"无法创建检查点目录 {self.directory}: {exc}") from exc

    def _path(self, run_id: str) -> Path:
        safe = "".join(ch for ch in run_id if ch.isalnum() or ch in "-_.")
        return self.directory / f"{safe or 'run'}.json"

    def save(self, run_id: str, state: RunState) -> None:
        """原子写入检查点（先写临时文件再替换）。

        临时文件名带 pid：两个进程同时写同一 run 时不会抢同一个 ``.tmp``。
        """
        path = self._path(run_id)
        payload = {"run_id": run_id, "saved_at": time.time(), "state": state.to_dict()}
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        try:
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, path)
        except OSError as exc:
            raise CheckpointError(f"写入检查点失败 {path}: {exc}") from exc

    def load(self, run_id: str) -> Optional[RunState]:
        """读取检查点。"""
        path = self._path(run_id)
        if not path.exists():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise CheckpointError(f"读取检查点失败 {path}: {exc}") from exc
        return RunState.from_dict(payload.get("state", {}))

    def delete(self, run_id: str) -> bool:
        """删除检查点文件。"""
        path = self._path(run_id)
        if path.exists():
            try:
                path.unlink()
                return True
            except OSError as exc:  # pragma: no cover
                raise CheckpointError(f"删除检查点失败 {path}: {exc}") from exc
        return False


_default_store: Optional[CheckpointStore] = None


def get_default_store() -> CheckpointStore:
    """返回进程级默认检查点存储（惰性创建）。"""
    global _default_store
    if _default_store is None:
        _default_store = InMemoryCheckpointStore()
    return _default_store
