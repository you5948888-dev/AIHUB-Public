"""记忆模块。

提供对话记忆功能：
- 短期记忆（当前对话）
- 长期记忆（历史对话、重要信息）
- 记忆检索
"""

import json
import os
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from ..core import get_config, get_logger
from ..core.database import DatabaseFactory
from ..core.file_lock import exclusive_lock
from ..models import Message

logger = get_logger(__name__)


@dataclass
class MemoryItem:
    """记忆项。"""

    content: str
    role: str
    timestamp: datetime = field(default_factory=datetime.now)
    importance: float = 0.5  # 重要性分数 0-1
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "content": self.content,
            "role": self.role,
            "timestamp": self.timestamp.isoformat(),
            "importance": self.importance,
            "metadata": self.metadata,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "MemoryItem":
        """从落盘字典还原（时间字段容错，读不出来的坏条目由调用方跳过）。"""
        raw_ts = data.get("timestamp")
        if isinstance(raw_ts, str):
            try:
                timestamp = datetime.fromisoformat(raw_ts)
            except ValueError:
                timestamp = datetime.now()
        elif isinstance(raw_ts, datetime):
            timestamp = raw_ts
        else:
            timestamp = datetime.now()
        return cls(
            content=str(data.get("content") or ""),
            role=str(data.get("role") or "user"),
            timestamp=timestamp,
            importance=float(data.get("importance", 0.5)),
            metadata=dict(data.get("metadata") or {}),
        )


def short_term_path(key: str) -> Path:
    """短期记忆落盘路径：``AF_MEMORY_DIR``（默认 ``data/memory``）+ 会话键。

    多副本必须指向同一个共享目录，否则「对话上下文」会按副本减半。
    """
    override = os.environ.get("AF_MEMORY_DIR")
    directory = Path(override) if override else Path("data") / "memory"
    safe = "".join(ch for ch in key if ch.isalnum() or ch in "-_.") or "default"
    return directory / f"{safe}.json"


class ShortTermMemory:
    """短期记忆（当前对话）。

    使用滑动窗口保留最近的对话历史。

    传入 ``path`` 时改为**共享文件**存储（跨进程/跨副本可见，写入走
    ``exclusive_lock`` + 原子替换）；不传则保持原来的进程内 ``deque``。
    生产入口 ``get_memory_manager`` 会传路径，单测与脚本可继续用内存形态。
    """

    def __init__(self, max_size: int = 20, path: Optional[Union[str, Path]] = None):
        """初始化短期记忆。

        Args:
            max_size: 最大记忆数量
            path: 共享文件路径；``None`` = 进程内
        """
        self.memory: deque[MemoryItem] = deque(maxlen=max_size)
        self.path = Path(path) if path else None
        self.logger = get_logger("memory.short_term")

    def _load(self) -> List[MemoryItem]:
        """读取当前记忆（共享文件形态以磁盘为准）。"""
        if self.path is None:
            return list(self.memory)
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except (OSError, json.JSONDecodeError) as exc:
            self.logger.warning(f"短期记忆文件不可读 {self.path}: {exc}")
            return []
        items: List[MemoryItem] = []
        for raw in payload.get("items") or []:
            if not isinstance(raw, dict):
                continue
            try:
                items.append(MemoryItem.from_dict(raw))
            except (TypeError, ValueError) as exc:
                self.logger.warning(f"跳过无法解析的短期记忆条目: {exc}")
        return items[-self.memory.maxlen :] if self.memory.maxlen else items

    def _persist(self, items: List[MemoryItem]) -> None:
        """原子写入共享文件；调用方持有锁。"""
        assert self.path is not None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"items": [item.to_dict() for item in items]}
        tmp = self.path.with_name(f"{self.path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.path)

    def add(self, content: str, role: str, importance: float = 0.5) -> None:
        """添加记忆。"""
        item = MemoryItem(
            content=content,
            role=role,
            importance=importance,
        )
        if self.path is None:
            self.memory.append(item)
        else:
            lock_path = self.path.with_name(f"{self.path.name}.lock")
            with exclusive_lock(lock_path, timeout=10.0):
                items = self._load()
                items.append(item)
                if self.memory.maxlen:
                    items = items[-self.memory.maxlen :]
                self._persist(items)
        self.logger.debug(f"添加短期记忆: {role} - {content[:50]}...")

    def get_recent(self, n: int = 10) -> List[MemoryItem]:
        """获取最近的n条记忆。"""
        return self._load()[-n:]

    def get_context(self, max_tokens: int = 2000) -> str:
        """获取上下文字符串。"""
        items = self._load()

        # 从后往前，直到达到token限制
        context_items = []
        current_tokens = 0

        for item in reversed(items):
            item_tokens = self._estimate_tokens(item.content)
            if current_tokens + item_tokens > max_tokens:
                break
            context_items.append(item)
            current_tokens += item_tokens

        # 反转为正确顺序
        context_items.reverse()

        # 格式化
        lines = []
        for item in context_items:
            lines.append(f"{item.role}: {item.content}")

        return "\n".join(lines)

    def clear(self) -> None:
        """清空记忆。"""
        self.memory.clear()
        if self.path is None:
            return
        try:
            self.path.unlink()
        except FileNotFoundError:
            return
        except OSError as exc:  # pragma: no cover - 目录权限异常
            self.logger.warning(f"清理短期记忆文件失败 {self.path}: {exc}")

    def _estimate_tokens(self, text: str) -> int:
        """估算token数。"""
        import re

        chinese = len(re.findall(r"[\u4e00-\u9fff]", text))
        other = len(text) - chinese
        return int(chinese * 1.5 + other / 4)


class LongTermMemory:
    """长期记忆（历史对话、重要信息）。

    使用数据库存储，支持检索。
    """

    def __init__(self, user_id: Optional[int] = None):
        """初始化长期记忆。

        Args:
            user_id: 用户ID
        """
        self.user_id = user_id
        self.logger = get_logger("memory.long_term")

    def add(
        self,
        content: str,
        role: str,
        conversation_id: Optional[int] = None,
        importance: float = 0.5,
        metadata: Dict[str, Any] = None,
    ) -> None:
        """添加长期记忆。

        重要的对话内容会自动存入长期记忆。
        """
        try:
            with DatabaseFactory.session_scope() as session:
                message = Message(
                    conversation_id=conversation_id or 0,
                    role=role,
                    content=content,
                    metadata_json=json.dumps(
                        {
                            "importance": importance,
                            "user_id": self.user_id,
                            **(metadata or {}),
                        },
                        ensure_ascii=False,
                    ),
                )
                session.add(message)
                self.logger.debug(f"添加长期记忆: {content[:50]}...")
        except Exception as e:
            self.logger.error(f"添加长期记忆失败: {e}")

    def search(
        self,
        query: str,
        limit: int = 5,
    ) -> List[Dict[str, Any]]:
        """搜索长期记忆。

        基于关键词匹配搜索历史对话。
        """
        try:
            with DatabaseFactory.session_scope() as session:
                # 简单的关键词搜索
                messages = (
                    session.query(Message)
                    .filter(
                        Message.content.contains(query),
                        Message.role == "user",  # 只搜索用户消息
                    )
                    .order_by(Message.created_at.desc())
                    .limit(limit)
                    .all()
                )

                return [
                    {
                        "content": msg.content,
                        "role": msg.role,
                        "created_at": msg.created_at.isoformat() if msg.created_at else None,
                    }
                    for msg in messages
                ]
        except Exception as e:
            self.logger.error(f"搜索长期记忆失败: {e}")
            return []

    def get_recent_topics(self, limit: int = 10) -> List[str]:
        """获取最近的话题。"""
        try:
            with DatabaseFactory.session_scope() as session:
                messages = (
                    session.query(Message)
                    .filter(
                        Message.role == "user",
                    )
                    .order_by(Message.created_at.desc())
                    .limit(limit)
                    .all()
                )

                # 提取关键词作为话题
                topics = []
                for msg in messages:
                    # 简单提取：取前20个字符
                    topic = msg.content[:20] + "..." if len(msg.content) > 20 else msg.content
                    topics.append(topic)

                return topics
        except Exception as e:
            self.logger.error(f"获取话题失败: {e}")
            return []


class MemoryManager:
    """记忆管理器。

    统一管理短期记忆和长期记忆。

    使用示例：
        manager = MemoryManager(user_id=1)

        # 添加对话
        manager.add_message("什么是RAG？", "user")
        manager.add_message("RAG是检索增强生成...", "assistant")

        # 获取上下文
        context = manager.get_context()

        # 搜索历史
        results = manager.search("RAG")
    """

    def __init__(
        self,
        user_id: Optional[int] = None,
        conversation_id: Optional[int] = None,
        short_term_size: int = 20,
        short_term_path: Optional[Union[str, Path]] = None,
    ):
        """初始化记忆管理器。

        Args:
            user_id: 用户ID
            conversation_id: 对话ID
            short_term_size: 短期记忆大小
            short_term_path: 短期记忆共享文件；``None`` = 进程内（测试/脚本）
        """
        self.user_id = user_id
        self.conversation_id = conversation_id
        self.short_term = ShortTermMemory(max_size=short_term_size, path=short_term_path)
        self.long_term = LongTermMemory(user_id=user_id)
        self.logger = get_logger("memory.manager")

    def add_message(
        self,
        content: str,
        role: str,
        importance: float = None,
    ) -> None:
        """添加消息到记忆。

        Args:
            content: 消息内容
            role: 角色（user/assistant）
            importance: 重要性（默认自动计算）
        """
        # 计算重要性
        if importance is None:
            importance = self._calculate_importance(content, role)

        # 添加到短期记忆
        self.short_term.add(content, role, importance)

        # 如果重要，同时添加到长期记忆
        if importance >= 0.7:
            self.long_term.add(
                content=content,
                role=role,
                conversation_id=self.conversation_id,
                importance=importance,
            )
            self.logger.info(f"重要内容存入长期记忆: {content[:50]}...")

    def get_context(self, max_tokens: int = 2000) -> str:
        """获取对话上下文。"""
        return self.short_term.get_context(max_tokens)

    def get_recent_messages(self, n: int = 10) -> List[Dict[str, Any]]:
        """获取最近的消息。"""
        items = self.short_term.get_recent(n)
        return [{"role": item.role, "content": item.content} for item in items]

    def search_history(self, query: str, limit: int = 5) -> List[Dict[str, Any]]:
        """搜索历史对话。"""
        return self.long_term.search(query, limit)

    def get_recent_topics(self, limit: int = 10) -> List[str]:
        """获取最近的话题。"""
        return self.long_term.get_recent_topics(limit)

    def _calculate_importance(self, content: str, role: str) -> float:
        """计算消息重要性。

        规则：
        - 用户问题：0.6
        - 包含关键词：+0.1
        - 长消息：+0.1
        """
        importance = 0.5

        if role == "user":
            importance = 0.6

        # 关键词加分
        important_keywords = ["重要", "记住", "不要忘", "学分", "毕业", "专业"]
        for keyword in important_keywords:
            if keyword in content:
                importance += 0.1
                break

        # 长消息加分
        if len(content) > 100:
            importance += 0.1

        return min(importance, 1.0)


# 全局记忆管理器实例
_memory_managers: Dict[str, MemoryManager] = {}


def get_memory_manager(
    user_id: Optional[int] = None,
    conversation_id: Optional[int] = None,
) -> MemoryManager:
    """获取记忆管理器实例（短期记忆落共享文件，跨副本可见）。"""
    key = f"{user_id}_{conversation_id}"

    if key not in _memory_managers:
        _memory_managers[key] = MemoryManager(
            user_id=user_id,
            conversation_id=conversation_id,
            short_term_path=short_term_path(key),
        )

    return _memory_managers[key]
