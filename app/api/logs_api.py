"""对话日志与标注API。

把线上对话变成可复用的数据资产：浏览日志 → 提取问答对 → 标注进数据集
→ 供模型评测或微调使用，形成「使用 → 评测 → 优化」的闭环。

基础设施都是现成的（会话、消息、数据集），这里打通的是这一条链。

**权限口径（第 138 轮）**：整组要求管理员。判据不是「它改不改全局」，而是
**它读出来的是不是「别人的」内容**——本组不带归属条件，`/messages`、
`/conversations`、`/{id}/pairs` 把**所有用户**的会话正文原样返回。而
``/api/conversations`` 在带凭据时只返回本人的会话（见 conversation_api），
所以「普通用户看不到别人的对话」这条边界在会话页成立、在日志页原本被绕过：
同一个账号换个入口就能读到全站聊天记录。标注（``/annotate``）写的是共享数据集，
也依赖这些正文，一并收到管理员。
"""

import json
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from ..core import BaseException, ExceptionFactory, get_logger
from ..core.auth import require_admin
from ..core.database import DatabaseFactory
from ..models import Conversation, Dataset, DatasetSample, Message

logger = get_logger(__name__)

router = APIRouter(
    prefix="/api/logs", tags=["对话日志"], dependencies=[Depends(require_admin)]
)


class AnnotateItem(BaseModel):
    """一条待标注的问答对。"""

    input: str = ""
    output: str = ""
    tags: List[str] = Field(default_factory=list)


class AnnotateRequest(BaseModel):
    """批量标注进数据集。"""

    dataset_id: int = Field(..., description="目标数据集 ID")
    items: List[AnnotateItem] = Field(default_factory=list)


def _message_to_dict(row: Message) -> dict:
    """消息序列化。"""
    from ..models.base import fmt_datetime, parse_json

    return {
        "id": row.id,
        "conversation_id": row.conversation_id,
        "role": row.role,
        "content": row.content or "",
        "metadata": parse_json(row.metadata_json) if row.metadata_json else {},
        "created_at": fmt_datetime(row.created_at),
    }


@router.get("/stats", summary="日志统计")
def log_stats():
    """返回会话、消息与数据集的总体规模。"""
    try:
        with DatabaseFactory.session_scope() as session:
            conversations = session.query(Conversation).count()
            messages = session.query(Message).count()
            user_msgs = session.query(Message).filter(Message.role == "user").count()
            assistant_msgs = session.query(Message).filter(Message.role == "assistant").count()
            datasets = session.query(Dataset).count()
            samples = session.query(DatasetSample).count()
        return {
            "status": "success",
            "data": {
                "conversations": conversations,
                "messages": messages,
                "user_messages": user_msgs,
                "assistant_messages": assistant_msgs,
                # 理论可标注的问答对数量（一问一答）
                "pairable": min(user_msgs, assistant_msgs),
                "datasets": datasets,
                "samples": samples,
            },
        }
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"统计日志失败: {exc}")
        raise ExceptionFactory.database_error(f"统计日志失败: {exc}")


@router.get("/messages", summary="消息日志")
def list_messages(
    keyword: Optional[str] = Query(None, description="按内容模糊搜索"),
    role: Optional[str] = Query(None, description="按角色筛选：user / assistant"),
    conversation_id: Optional[int] = Query(None),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    """跨会话的消息日志，按时间倒序。

    与 `/api/conversations/{id}/messages` 的区别：那个是「看某个会话」，
    这个是「翻所有会话」——排查问题、找可标注样本时用得上。
    """
    try:
        with DatabaseFactory.session_scope() as session:
            query = session.query(Message)
            if role:
                query = query.filter(Message.role == role)
            if conversation_id:
                query = query.filter(Message.conversation_id == conversation_id)
            if keyword:
                query = query.filter(Message.content.like(f"%{keyword.strip()}%"))
            total = query.count()
            rows = query.order_by(Message.created_at.desc(), Message.id.desc()).offset(offset).limit(limit).all()
            items = [_message_to_dict(r) for r in rows]
        return {"status": "success", "data": {"items": items, "total": total}}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"查询消息日志失败: {exc}")
        raise ExceptionFactory.database_error(f"查询消息日志失败: {exc}")


@router.get("/conversations", summary="会话日志")
def list_conversations(
    keyword: Optional[str] = Query(None, description="按标题搜索"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    """跨会话列表，附带消息数与最后活跃时间。"""
    try:
        from ..models.base import fmt_datetime

        with DatabaseFactory.session_scope() as session:
            query = session.query(Conversation)
            if keyword:
                query = query.filter(Conversation.title.like(f"%{keyword.strip()}%"))
            total = query.count()
            rows = (
                query.order_by(Conversation.updated_at.desc(), Conversation.id.desc()).offset(offset).limit(limit).all()
            )
            items = []
            for conv in rows:
                count = session.query(Message).filter(Message.conversation_id == conv.id).count()
                items.append(
                    {
                        "id": conv.id,
                        "title": conv.title or f"会话 {conv.id}",
                        "message_count": count,
                        "created_at": fmt_datetime(conv.created_at),
                        "updated_at": fmt_datetime(conv.updated_at),
                    }
                )
        return {"status": "success", "data": {"items": items, "total": total}}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"查询会话日志失败: {exc}")
        raise ExceptionFactory.database_error(f"查询会话日志失败: {exc}")


@router.get("/{conversation_id}/pairs", summary="提取问答对")
def extract_pairs(conversation_id: int):
    """从会话中提取「用户提问 → 助手回答」配对，供标注使用。

    按出现顺序把每条 user 消息与紧随其后的 assistant 消息配成一对；
    末尾没有回答的提问会被忽略（标注不完整的样本没有价值）。
    """
    try:
        with DatabaseFactory.session_scope() as session:
            conv = session.query(Conversation).filter(Conversation.id == conversation_id).first()
            if not conv:
                raise ExceptionFactory.not_found(f"会话不存在: {conversation_id}")
            rows = (
                session.query(Message)
                .filter(Message.conversation_id == conversation_id)
                .order_by(Message.id.asc())
                .all()
            )
            messages = [_message_to_dict(r) for r in rows]

        pairs: List[Dict[str, Any]] = []
        pending: Optional[dict] = None
        for msg in messages:
            if msg["role"] == "user":
                pending = msg
            elif msg["role"] == "assistant" and pending is not None:
                pairs.append(
                    {
                        "input": pending["content"],
                        "output": msg["content"],
                        "user_message_id": pending["id"],
                        "assistant_message_id": msg["id"],
                        "created_at": msg["created_at"],
                        "tags": [f"conv:{conversation_id}"],
                    }
                )
                pending = None

        return {
            "status": "success",
            "data": {
                "conversation_id": conversation_id,
                "title": conv.title or f"会话 {conversation_id}",
                "messages": messages,
                "pairs": pairs,
                "total": len(pairs),
            },
        }
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"提取问答对失败: {exc}")
        raise ExceptionFactory.database_error(f"提取问答对失败: {exc}")


@router.post("/annotate", summary="标注进数据集")
def annotate(payload: AnnotateRequest):
    """把选中的问答对写入指定数据集。

    空白样本会被跳过（与数据集导入行为一致）；
    返回实际写入数量，便于前端提示。
    """
    if not payload.items:
        raise ExceptionFactory.validation("没有要标注的内容")

    try:
        with DatabaseFactory.session_scope() as session:
            dataset = session.query(Dataset).filter(Dataset.id == payload.dataset_id).first()
            if not dataset:
                raise ExceptionFactory.not_found(f"数据集不存在: {payload.dataset_id}")

            added = 0
            for item in payload.items:
                text_in = (item.input or "").strip()
                text_out = (item.output or "").strip()
                if not text_in and not text_out:
                    continue
                session.add(
                    DatasetSample(
                        dataset_id=payload.dataset_id,
                        input_text=text_in,
                        output_text=text_out,
                        tags_json=json.dumps(item.tags, ensure_ascii=False) if item.tags else None,
                    )
                )
                added += 1

            session.flush()
            total = session.query(DatasetSample).filter(DatasetSample.dataset_id == payload.dataset_id).count()
            dataset.sample_count = total
            dataset_name = dataset.name

        return {
            "status": "success",
            "data": {"added": added, "dataset_id": payload.dataset_id, "dataset_name": dataset_name, "total": total},
            "message": f"已标注 {added} 条到「{dataset_name}」",
        }
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"标注失败: {exc}")
        raise ExceptionFactory.database_error(f"标注失败: {exc}")
