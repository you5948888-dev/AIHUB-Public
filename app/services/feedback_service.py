"""反馈服务模块。

提供反馈管理功能：
- 提交反馈
- 获取反馈统计
- 获取反馈列表
"""

from datetime import datetime
from typing import List, Optional

from ..core import BaseException, ErrorCode, ExceptionFactory, get_logger
from ..core.database import DatabaseFactory
from ..models import Feedback, Message

logger = get_logger(__name__)


class FeedbackService:
    """反馈服务类。"""

    @staticmethod
    def submit_feedback(
        message_id: int,
        user_id: Optional[int] = None,
        rating: Optional[int] = None,
        comment: Optional[str] = None,
        feedback_type: str = "rating",
    ) -> dict:
        """提交反馈。

        Args:
            message_id: 消息ID
            user_id: 用户ID（可选）
            rating: 评分（1-5）
            comment: 评论
            feedback_type: 反馈类型（rating/correction/suggestion）

        Returns:
            创建的反馈
        """
        try:
            # 验证评分范围
            if rating is not None and (rating < 1 or rating > 5):
                raise ExceptionFactory.validation("评分必须在1-5之间")

            with DatabaseFactory.session_scope() as session:
                # 检查消息是否存在
                message = session.query(Message).filter(Message.id == message_id).first()
                if message is None:
                    raise ExceptionFactory.not_found(
                        f"消息不存在: {message_id}",
                        ErrorCode.NOT_FOUND,
                    )

                # 检查是否已存在反馈
                existing_feedback = (
                    session.query(Feedback)
                    .filter(
                        Feedback.message_id == message_id,
                        Feedback.user_id == user_id,
                    )
                    .first()
                )

                if existing_feedback:
                    # 更新现有反馈
                    if rating is not None:
                        existing_feedback.rating = rating
                    if comment is not None:
                        existing_feedback.comment = comment
                    existing_feedback.feedback_type = feedback_type
                    feedback = existing_feedback
                else:
                    # 创建新反馈
                    feedback = Feedback(
                        message_id=message_id,
                        user_id=user_id,
                        rating=rating,
                        comment=comment,
                        feedback_type=feedback_type,
                    )
                    session.add(feedback)

                session.flush()

                result = feedback.to_dict()
                logger.info(f"提交反馈: message_id={message_id}, rating={rating}")
                return result
        except Exception as e:
            if isinstance(e, BaseException):
                raise
            logger.error(f"提交反馈失败: {e}")
            raise ExceptionFactory.database_error(f"提交反馈失败: {e}")

    @staticmethod
    def get_feedback_statistics() -> dict:
        """获取反馈统计。

        Returns:
            反馈统计数据
        """
        try:
            with DatabaseFactory.session_scope() as session:
                from sqlalchemy import func

                # 总反馈数
                total_count = session.query(func.count(Feedback.id)).scalar()

                # 有评分的反馈数
                rating_count = session.query(func.count(Feedback.id)).filter(Feedback.rating.isnot(None)).scalar()

                # 平均评分
                avg_rating = session.query(func.avg(Feedback.rating)).filter(Feedback.rating.isnot(None)).scalar()

                # 各评分数量
                rating_distribution = {}
                for i in range(1, 6):
                    count = session.query(func.count(Feedback.id)).filter(Feedback.rating == i).scalar()
                    rating_distribution[str(i)] = count

                # 评论数
                comment_count = (
                    session.query(func.count(Feedback.id))
                    .filter(
                        Feedback.comment.isnot(None),
                        Feedback.comment != "",
                    )
                    .scalar()
                )

                return {
                    "total_count": total_count,
                    "rating_count": rating_count,
                    "avg_rating": round(float(avg_rating), 2) if avg_rating else 0,
                    "rating_distribution": rating_distribution,
                    "comment_count": comment_count,
                }
        except Exception as e:
            logger.error(f"获取反馈统计失败: {e}")
            raise ExceptionFactory.database_error(f"获取反馈统计失败: {e}")

    @staticmethod
    def get_recent_feedbacks(limit: int = 50, offset: int = 0) -> List[dict]:
        """获取最近的反馈。

        Args:
            limit: 返回数量限制
            offset: 偏移量

        Returns:
            反馈列表
        """
        try:
            with DatabaseFactory.session_scope() as session:
                feedbacks = (
                    session.query(Feedback).order_by(Feedback.created_at.desc()).offset(offset).limit(limit).all()
                )

                return [fb.to_dict() for fb in feedbacks]
        except Exception as e:
            logger.error(f"获取反馈列表失败: {e}")
            raise ExceptionFactory.database_error(f"获取反馈列表失败: {e}")
