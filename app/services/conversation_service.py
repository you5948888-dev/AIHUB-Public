"""对话服务模块。

提供对话管理功能：
- 创建对话
- 获取对话列表
- 获取对话详情
- 添加消息
- 获取消息历史
"""

import json
from datetime import datetime
from typing import List, Optional

from sqlalchemy import or_

from ..core import BaseException, ErrorCode, ExceptionFactory, get_logger
from ..core.database import DatabaseFactory
from ..models import Conversation, Message
from ..utils.helpers import utc_now
from ..utils.sorting import apply_sort

logger = get_logger(__name__)


def owned_by(query, owner_id: Optional[int]):
    """把会话查询限定到「owner 自己的 + 无归属的历史数据」（第 75 轮）。

    ``owner_id is None`` 表示**没有身份**（鉴权关闭）——不加任何限制，
    保持单机/演示模式下「全部可见」的行为不变。

    为什么 ``user_id IS NULL`` 也算「可见」：历史库里存在归属字段为空的老会话，
    没有一个「正确的 owner」可以指派给它们。判成「谁的都不是」会让升级后
    所有人凭空丢会话；判成「共享」只是维持现状。而**新**会话在鉴权开启时
    一律带上归属（见 API 的 create），所以这个口子不会继续扩大。
    """
    if owner_id is None:
        return query
    return query.filter(or_(Conversation.user_id == owner_id, Conversation.user_id.is_(None)))


class ConversationService:
    """对话服务类。"""

    @staticmethod
    def create_conversation(
        user_id: Optional[int] = None,
        title: str = "新对话",
    ) -> Conversation:
        """创建新对话。

        Args:
            user_id: 用户ID（可选）
            title: 对话标题

        Returns:
            创建的对话对象
        """
        try:
            with DatabaseFactory.session_scope() as session:
                conversation = Conversation(
                    user_id=user_id,
                    title=title,
                    is_active=True,
                )
                session.add(conversation)
                session.flush()

                # 返回字典（因为session会关闭）
                result = conversation.to_dict()
                logger.info(f"创建对话: {result['id']}")
                return result
        except Exception as e:
            logger.error(f"创建对话失败: {e}")
            raise ExceptionFactory.database_error(f"创建对话失败: {e}")

    @staticmethod
    def get_conversations(
        user_id: Optional[int] = None,
        limit: int = 50,
        offset: int = 0,
        sort_by: Optional[str] = None,
        order: Optional[str] = None,
        owner_id: Optional[int] = None,
    ) -> List[dict]:
        """获取对话列表。

        Args:
            user_id: 用户ID（可选，用于过滤；鉴权关闭时的客户端过滤）
            owner_id: 请求者身份（第 75 轮）；非 None 时只返回「自己的 + 无归属的」
            limit: 返回数量限制
            offset: 偏移量
            sort_by: 排序字段（白名单外忽略）
            order: 排序方向 asc / desc

        Returns:
            对话列表
        """
        try:
            with DatabaseFactory.session_scope() as session:
                query = session.query(Conversation).filter(Conversation.is_active == True)

                if user_id is not None:
                    query = query.filter(Conversation.user_id == user_id)
                query = owned_by(query, owner_id)

                query = apply_sort(
                    query,
                    Conversation,
                    sort_by,
                    order,
                    {
                        "updated_at": Conversation.updated_at,
                        "created_at": Conversation.created_at,
                        "title": Conversation.title,
                    },
                    Conversation.updated_at.desc(),
                )
                conversations = query.offset(offset).limit(limit).all()

                return [conv.to_dict() for conv in conversations]
        except Exception as e:
            logger.error(f"获取对话列表失败: {e}")
            raise ExceptionFactory.database_error(f"获取对话列表失败: {e}")

    @staticmethod
    def count_conversations(user_id: Optional[int] = None, owner_id: Optional[int] = None) -> int:
        """会话总数（第 63 轮）。

        **为什么单独给一个计数**：列表接口的 `limit` 有上限（100），
        而前端原先硬编码 `limit=100` 且不看总数 —— 会话超过 100 条时
        页面**静默只显示前 100 条**，用户以为「就这么多」。
        有了总数，前端才能如实说「共 N 条，显示前 M 条」。
        """
        try:
            with DatabaseFactory.session_scope() as session:
                query = session.query(Conversation).filter(Conversation.is_active == True)  # noqa: E712
                if user_id is not None:
                    query = query.filter(Conversation.user_id == user_id)
                query = owned_by(query, owner_id)
                return int(query.count())
        except Exception as e:
            logger.error(f"统计对话总数失败: {e}")
            raise ExceptionFactory.database_error(f"统计对话总数失败: {e}")

    @staticmethod
    def get_conversation(conversation_id: int, owner_id: Optional[int] = None) -> dict:
        """获取对话详情。

        Args:
            conversation_id: 对话ID
            owner_id: 请求者身份（第 75 轮）；非 None 时，别人的会话按「不存在」处理

        Returns:
            对话详情
        """
        try:
            with DatabaseFactory.session_scope() as session:
                query = session.query(Conversation).filter(Conversation.id == conversation_id)
                conversation = owned_by(query, owner_id).first()

                if conversation is None:
                    raise ExceptionFactory.not_found(
                        f"对话不存在: {conversation_id}",
                        ErrorCode.NOT_FOUND,
                    )

                return conversation.to_dict(include_messages=True)
        except Exception as e:
            if isinstance(e, BaseException):
                raise
            logger.error(f"获取对话详情失败: {e}")
            raise ExceptionFactory.database_error(f"获取对话详情失败: {e}")

    @staticmethod
    def update_conversation_title(conversation_id: int, title: str) -> dict:
        """更新对话标题。

        Args:
            conversation_id: 对话ID
            title: 新标题

        Returns:
            更新后的对话
        """
        try:
            with DatabaseFactory.session_scope() as session:
                conversation = session.query(Conversation).filter(Conversation.id == conversation_id).first()

                if conversation is None:
                    raise ExceptionFactory.not_found(
                        f"对话不存在: {conversation_id}",
                        ErrorCode.NOT_FOUND,
                    )

                conversation.title = title
                session.flush()

                return conversation.to_dict()
        except Exception as e:
            if isinstance(e, BaseException):
                raise
            logger.error(f"更新对话标题失败: {e}")
            raise ExceptionFactory.database_error(f"更新对话标题失败: {e}")

    @staticmethod
    def delete_conversation(conversation_id: int) -> bool:
        """删除对话（软删除）。

        Args:
            conversation_id: 对话ID

        Returns:
            是否成功
        """
        try:
            with DatabaseFactory.session_scope() as session:
                conversation = session.query(Conversation).filter(Conversation.id == conversation_id).first()

                if conversation is None:
                    raise ExceptionFactory.not_found(
                        f"对话不存在: {conversation_id}",
                        ErrorCode.NOT_FOUND,
                    )

                conversation.is_active = False
                session.flush()

                logger.info(f"删除对话: {conversation_id}")
                return True
        except Exception as e:
            if isinstance(e, BaseException):
                raise
            logger.error(f"删除对话失败: {e}")
            raise ExceptionFactory.database_error(f"删除对话失败: {e}")

    @staticmethod
    def add_message(
        conversation_id: int,
        role: str,
        content: str,
        metadata: Optional[dict] = None,
    ) -> dict:
        """添加消息。

        Args:
            conversation_id: 对话ID
            role: 角色（user/assistant/system）
            content: 消息内容
            metadata: 额外元数据

        Returns:
            创建的消息
        """
        try:
            with DatabaseFactory.session_scope() as session:
                # 检查对话是否存在
                conversation = session.query(Conversation).filter(Conversation.id == conversation_id).first()

                if conversation is None:
                    raise ExceptionFactory.not_found(
                        f"对话不存在: {conversation_id}",
                        ErrorCode.NOT_FOUND,
                    )

                # 创建消息
                message = Message(
                    conversation_id=conversation_id,
                    role=role,
                    content=content,
                    metadata_json=json.dumps(metadata, ensure_ascii=False) if metadata else None,
                )
                session.add(message)

                # 更新对话的更新时间
                conversation.updated_at = utc_now()

                # 如果是用户的第一条消息，自动更新对话标题
                if role == "user":
                    message_count = session.query(Message).filter(Message.conversation_id == conversation_id).count()

                    if message_count == 0:
                        # 使用用户消息的前20个字符作为标题
                        title = content[:20] + "..." if len(content) > 20 else content
                        conversation.title = title

                session.flush()

                return message.to_dict()
        except Exception as e:
            if isinstance(e, BaseException):
                raise
            logger.error(f"添加消息失败: {e}")
            raise ExceptionFactory.database_error(f"添加消息失败: {e}")

    @staticmethod
    def get_messages(
        conversation_id: int,
        limit: int = 100,
        offset: int = 0,
    ) -> List[dict]:
        """获取消息历史。

        Args:
            conversation_id: 对话ID
            limit: 返回数量限制
            offset: 偏移量

        Returns:
            消息列表
        """
        try:
            with DatabaseFactory.session_scope() as session:
                messages = (
                    session.query(Message)
                    .filter(Message.conversation_id == conversation_id)
                    .order_by(Message.created_at.asc())
                    .offset(offset)
                    .limit(limit)
                    .all()
                )

                return [msg.to_dict() for msg in messages]
        except Exception as e:
            logger.error(f"获取消息历史失败: {e}")
            raise ExceptionFactory.database_error(f"获取消息历史失败: {e}")
