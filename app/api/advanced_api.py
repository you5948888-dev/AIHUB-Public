"""智能体高级功能API。

提供记忆、反思、人工干预的API接口。

**权限口径（第 138 轮）**：**人工审核整组要求管理员**（待审列表、统计、批准、
拒绝、改答案）。待审队列里是**别人**的提问与模型答案，而「批不批」是在替全站
决定一条答案能不能算数——那是治理动作，不是某个用户自己的事。记忆与反思保持
登录用户可用：前者按 ``user_id`` / ``conversation_id`` 取自己的上下文，
后者只算不存。
"""

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from ..core import BaseException, get_logger
from ..core.auth import require_admin
from ..human_in_loop import get_human_in_loop
from ..memory import get_memory_manager
from ..reflection import reflect_answer

logger = get_logger(__name__)

router = APIRouter(prefix="/api/advanced", tags=["高级功能"])


# ========== 记忆 API ==========


@router.get("/memory/context", summary="获取对话上下文")
def get_memory_context(
    user_id: Optional[int] = Query(None),
    conversation_id: Optional[int] = Query(None),
    max_tokens: int = Query(2000),
):
    """获取对话上下文。"""
    try:
        manager = get_memory_manager(user_id, conversation_id)
        context = manager.get_context(max_tokens)
        recent = manager.get_recent_messages(10)
        return {
            "status": "success",
            "data": {
                "context": context,
                "recent_messages": recent,
            },
        }
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"获取上下文失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/memory/message", summary="添加消息到记忆")
def add_memory_message(
    content: str = Query(...),
    role: str = Query("user"),
    user_id: Optional[int] = Query(None),
    conversation_id: Optional[int] = Query(None),
):
    """添加消息到记忆。"""
    try:
        manager = get_memory_manager(user_id, conversation_id)
        manager.add_message(content, role)
        return {"status": "success"}
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"添加消息失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/memory/search", summary="搜索历史记忆")
def search_memory(
    query: str = Query(...),
    user_id: Optional[int] = Query(None),
    limit: int = Query(5),
):
    """搜索历史记忆。"""
    try:
        manager = get_memory_manager(user_id)
        results = manager.search_history(query, limit)
        return {"status": "success", "data": results}
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"搜索记忆失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# ========== 反思 API ==========


class ReflectRequest(BaseModel):
    """反思请求。"""

    query: str = Field(..., description="用户问题")
    answer: str = Field(..., description="生成的答案")
    context: str = Field("", description="检索上下文")


@router.post("/reflection/evaluate", summary="评估答案质量")
def evaluate_answer(request: ReflectRequest):
    """评估答案质量。"""
    try:
        result = reflect_answer(
            query=request.query,
            answer=request.answer,
            context=request.context,
        )
        return {"status": "success", "data": result.to_dict()}
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"评估失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# ========== 人工干预 API ==========


class ReviewActionRequest(BaseModel):
    """审核操作请求。"""

    reviewer: str = Field(..., description="审核人")
    comment: str = Field("", description="审核意见")
    modified_answer: Optional[str] = Field(None, description="修改后的答案")


@router.get("/review/pending", summary="获取待审核列表", dependencies=[Depends(require_admin)])
def get_pending_reviews(limit: int = Query(10)):
    """获取待审核列表。"""
    try:
        hitl = get_human_in_loop()
        reviews = hitl.get_pending_reviews(limit)
        return {"status": "success", "data": [r.to_dict() for r in reviews]}
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"获取待审核列表失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.post(
    "/review/{request_id}/approve", summary="批准审核", dependencies=[Depends(require_admin)]
)
def approve_review(request_id: str, request: ReviewActionRequest):
    """批准审核请求。"""
    try:
        hitl = get_human_in_loop()
        success = hitl.approve(request_id, request.reviewer, request.comment)
        if not success:
            raise HTTPException(status_code=404, detail="审核请求不存在")
        return {"status": "success"}
    except HTTPException:
        raise
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"批准审核失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.post(
    "/review/{request_id}/reject", summary="拒绝审核", dependencies=[Depends(require_admin)]
)
def reject_review(request_id: str, request: ReviewActionRequest):
    """拒绝审核请求。"""
    try:
        hitl = get_human_in_loop()
        success = hitl.reject(request_id, request.reviewer, request.comment)
        if not success:
            raise HTTPException(status_code=404, detail="审核请求不存在")
        return {"status": "success"}
    except HTTPException:
        raise
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"拒绝审核失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.post(
    "/review/{request_id}/modify", summary="修改答案", dependencies=[Depends(require_admin)]
)
def modify_review(request_id: str, request: ReviewActionRequest):
    """修改审核请求的答案。"""
    try:
        if not request.modified_answer:
            raise HTTPException(status_code=400, detail="需要提供修改后的答案")

        hitl = get_human_in_loop()
        success = hitl.modify(
            request_id,
            request.reviewer,
            request.modified_answer,
            request.comment,
        )
        if not success:
            raise HTTPException(status_code=404, detail="审核请求不存在")
        return {"status": "success"}
    except HTTPException:
        raise
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"修改答案失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/review/statistics", summary="获取审核统计", dependencies=[Depends(require_admin)])
def get_review_statistics():
    """获取审核统计信息。"""
    try:
        hitl = get_human_in_loop()
        stats = hitl.get_statistics()
        return {"status": "success", "data": stats}
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"获取统计失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))
