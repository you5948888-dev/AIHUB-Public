"""对话API路由。"""

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from ..core import BaseException, get_logger
from ..core.auth import get_current_user
from ..enterprise.audit import AuditAction, AuditLevel, log_audit
from ..services.conversation_service import ConversationService

logger = get_logger(__name__)


def _owner_id(user: Optional[dict]) -> Optional[int]:
    """请求者身份（第 75 轮）。

    ``None`` = **没有身份**（鉴权关闭 / 没带凭据），此时不做归属限制 ——
    单机与演示模式的行为完全不变。
    """
    if not user:
        return None
    return user.get("user_id")

router = APIRouter(prefix="/api/conversations", tags=["对话管理"])


class CreateConversationRequest(BaseModel):
    """创建对话请求。"""

    title: str = Field(default="新对话", max_length=200)
    user_id: Optional[int] = None


class UpdateTitleRequest(BaseModel):
    """更新标题请求。"""

    title: str = Field(..., max_length=200)


class AddMessageRequest(BaseModel):
    """添加消息请求。"""

    role: str = Field(..., pattern="^(user|assistant|system)$")
    content: str = Field(..., min_length=1)
    metadata: Optional[dict] = None


@router.post("", summary="创建对话")
def create_conversation(
    request: CreateConversationRequest,
    user: Optional[dict] = Depends(get_current_user),
):
    """创建新对话。

    **归属以身份为准**：带凭据时 ``user_id`` 取自 Token 身份、忽略请求体里的
    取值 —— 否则任何人都能把会话挂到别人名下，「会话是自己的东西」这句
    声明就永远是假的（第 75 轮）。
    """
    try:
        owner = _owner_id(user)
        conversation = ConversationService.create_conversation(
            user_id=owner if owner is not None else request.user_id,
            title=request.title,
        )
        return {"status": "success", "data": conversation}
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"创建对话失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("", summary="获取对话列表")
def get_conversations(
    user_id: Optional[int] = Query(None, description="用户ID"),
    limit: int = Query(50, ge=1, le=100, description="返回数量"),
    offset: int = Query(0, ge=0, description="偏移量"),
    sort_by: Optional[str] = Query(None, description="排序字段：updated_at / created_at / title"),
    order: Optional[str] = Query(None, description="排序方向：asc / desc"),
    user: Optional[dict] = Depends(get_current_user),
):
    """获取对话列表。

    返回 `data`（列表）+ `meta`（总数 / 上限 / 偏移 / 是否还有更多）。
    **`data` 保持是列表**：这个形状已被多处消费，改成五件套会同时打断
    所有消费端（§5.2）；`meta` 是**附加**字段，老消费端读不到也不受影响，
    而需要如实报数的页面终于有数可报（第 63 轮）。
    """
    try:
        owner = _owner_id(user)
        conversations = ConversationService.get_conversations(
            user_id=None if owner is not None else user_id,
            limit=limit,
            offset=offset,
            sort_by=sort_by,
            order=order,
            owner_id=owner,
        )
        try:
            total = ConversationService.count_conversations(
                user_id=None if owner is not None else user_id, owner_id=owner
            )
        except Exception as exc:  # noqa: BLE001
            # 总数读不出来时给 None（= 读不出来），**不给 0** ——
            # 0 会被前端读成「一条会话都没有」（§5.1）。
            logger.warning(f"统计对话总数失败，meta.total 留空: {exc}")
            total = None
        return {
            "status": "success",
            "data": conversations,
            "meta": {
                "total": total,
                "limit": limit,
                "offset": offset,
                "returned": len(conversations),
                "has_more": (offset + len(conversations) < total) if total is not None else None,
            },
        }
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"获取对话列表失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/{conversation_id}", summary="获取对话详情")
def get_conversation(
    conversation_id: int,
    user: Optional[dict] = Depends(get_current_user),
):
    """获取对话详情（包含消息）。"""
    try:
        conversation = ConversationService.get_conversation(conversation_id, owner_id=_owner_id(user))
        return {"status": "success", "data": conversation}
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"获取对话详情失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.put("/{conversation_id}/title", summary="更新对话标题")
def update_conversation_title(
    conversation_id: int,
    request: UpdateTitleRequest,
    user: Optional[dict] = Depends(get_current_user),
):
    """更新对话标题。"""
    try:
        # 先按归属取一次：别人的会话按「不存在」处理（不泄露存在性）
        ConversationService.get_conversation(conversation_id, owner_id=_owner_id(user))
        conversation = ConversationService.update_conversation_title(
            conversation_id=conversation_id,
            title=request.title,
        )
        return {"status": "success", "data": conversation}
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"更新对话标题失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.delete("/{conversation_id}", summary="删除对话")
def delete_conversation(
    conversation_id: int,
    user: Optional[dict] = Depends(get_current_user),
):
    """删除对话（软删除）。"""
    try:
        ConversationService.get_conversation(conversation_id, owner_id=_owner_id(user))
        ConversationService.delete_conversation(conversation_id)
        # 第 115 轮 W22：删对话是「用户的东西少了一份」，需要留痕。
        # ``user`` 在鉴权关闭时是 ``None``，此时如实写 "anonymous" ——
        # 留一条没有身份的记录，比不留这条记录更容易查。
        log_audit(
            AuditAction.CONVERSATION_DELETE,
            user_id=str(_owner_id(user) or "anonymous"),
            resource_type="conversation",
            resource_id=str(conversation_id),
        )
        return {"status": "success", "message": "对话已删除"}
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"删除对话失败: {e}")
        log_audit(
            AuditAction.CONVERSATION_DELETE,
            user_id=str(_owner_id(user) or "anonymous"),
            resource_type="conversation",
            resource_id=str(conversation_id),
            level=AuditLevel.ERROR,
            status="error",
            error_message=str(e),
        )
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/{conversation_id}/messages", summary="添加消息")
def add_message(
    conversation_id: int,
    request: AddMessageRequest,
    user: Optional[dict] = Depends(get_current_user),
):
    """添加消息到对话。"""
    try:
        ConversationService.get_conversation(conversation_id, owner_id=_owner_id(user))
        message = ConversationService.add_message(
            conversation_id=conversation_id,
            role=request.role,
            content=request.content,
            metadata=request.metadata,
        )
        return {"status": "success", "data": message}
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"添加消息失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/{conversation_id}/messages", summary="获取消息历史")
def get_messages(
    conversation_id: int,
    limit: int = Query(100, ge=1, le=500, description="返回数量"),
    offset: int = Query(0, ge=0, description="偏移量"),
    user: Optional[dict] = Depends(get_current_user),
):
    """获取对话的消息历史。"""
    try:
        ConversationService.get_conversation(conversation_id, owner_id=_owner_id(user))
        messages = ConversationService.get_messages(
            conversation_id=conversation_id,
            limit=limit,
            offset=offset,
        )
        return {"status": "success", "data": messages}
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"获取消息历史失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))
