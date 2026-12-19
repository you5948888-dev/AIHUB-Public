"""反馈API路由。"""

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from ..core import BaseException, get_logger
from ..core.auth import get_current_user
from ..core.database import DatabaseFactory
from ..models import IssueFeedback
from ..services.feedback_service import FeedbackService
from ..services.recommendation_service import RecommendationService

logger = get_logger(__name__)

router = APIRouter(prefix="/api", tags=["反馈与推荐"])


class SubmitFeedbackRequest(BaseModel):
    """提交反馈请求。"""

    message_id: int = Field(..., description="消息ID")
    user_id: Optional[int] = Field(None, description="用户ID")
    rating: Optional[int] = Field(None, ge=1, le=5, description="评分（1-5）")
    comment: Optional[str] = Field(None, max_length=1000, description="评论")
    feedback_type: str = Field("rating", pattern="^(rating|correction|suggestion)$", description="反馈类型")


@router.post("/feedbacks", summary="提交反馈")
def submit_feedback(request: SubmitFeedbackRequest):
    """提交对回答的反馈。"""
    try:
        feedback = FeedbackService.submit_feedback(
            message_id=request.message_id,
            user_id=request.user_id,
            rating=request.rating,
            comment=request.comment,
            feedback_type=request.feedback_type,
        )
        return {"status": "success", "data": feedback}
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"提交反馈失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/feedbacks/statistics", summary="获取反馈统计")
def get_feedback_statistics():
    """获取反馈统计数据。"""
    try:
        stats = FeedbackService.get_feedback_statistics()
        return {"status": "success", "data": stats}
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"获取反馈统计失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/feedbacks/recent", summary="获取最近反馈")
def get_recent_feedbacks(
    limit: int = Query(50, ge=1, le=100, description="返回数量"),
    offset: int = Query(0, ge=0, description="偏移量"),
):
    """获取最近的反馈列表。"""
    try:
        feedbacks = FeedbackService.get_recent_feedbacks(limit=limit, offset=offset)
        return {"status": "success", "data": feedbacks}
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"获取反馈列表失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


class SubmitIssueRequest(BaseModel):
    """提交问题反馈（产品的 bug / 建议，不属于某条回答）。"""

    name: str = Field(..., min_length=1, max_length=200, description="问题名称")
    content: str = Field(..., min_length=1, max_length=5000, description="问题内容")


@router.post("/feedbacks/issues", summary="提交问题反馈")
def submit_issue(
    request: SubmitIssueRequest,
    user: Optional[dict] = Depends(get_current_user),
):
    """保存一条问题反馈。

    参考站侧边栏末端有「问题反馈」页（问题名称* + 问题内容* + 提交），
    而库里原先只有「对某条回答打分」的 ``/feedbacks``：题面要 message_id、rating，
    根本存不下这种反馈。所以单独建 ``issue_feedbacks`` 表与这个接口。
    """
    try:
        with DatabaseFactory.session_scope() as session:
            row = IssueFeedback(
                name=request.name.strip(),
                content=request.content.strip(),
                username=(user or {}).get("username"),
                user_id=(user or {}).get("user_id") or (user or {}).get("id"),
            )
            session.add(row)
            session.flush()
            data = row.to_dict()
        return {"status": "success", "data": data, "message": "已提交，我们会尽快处理"}
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"提交问题反馈失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/feedbacks/issues", summary="问题反馈列表")
def list_issues(
    limit: int = Query(50, ge=1, le=200, description="返回数量"),
    offset: int = Query(0, ge=0, description="偏移量"),
):
    """倒序列出问题反馈（后台排查用；前端页面只提交，不展示列表）。"""
    try:
        with DatabaseFactory.session_scope() as session:
            total = session.query(IssueFeedback).count()
            rows = (
                session.query(IssueFeedback)
                .order_by(IssueFeedback.created_at.desc(), IssueFeedback.id.desc())
                .offset(offset)
                .limit(limit)
                .all()
            )
            items = [r.to_dict() for r in rows]
        return {"status": "success", "data": {"items": items, "total": total}}
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"获取问题反馈列表失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/recommendations", summary="获取问题推荐")
def get_recommendations(
    conversation_id: Optional[int] = Query(None, description="对话ID"),
    limit: int = Query(5, ge=1, le=10, description="推荐数量"),
):
    """获取问题推荐。"""
    try:
        recommendations = RecommendationService.get_recommendations(
            conversation_id=conversation_id,
            limit=limit,
        )
        return {"status": "success", "data": recommendations}
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"获取推荐失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/recommendations/similar", summary="获取相似问题")
def get_similar_questions(
    question: str = Query(..., description="用户问题"),
    limit: int = Query(5, ge=1, le=10, description="推荐数量"),
):
    """获取相似问题推荐。"""
    try:
        similar = RecommendationService.get_similar_questions(
            question=question,
            limit=limit,
        )
        return {"status": "success", "data": similar}
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"获取相似问题失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))
