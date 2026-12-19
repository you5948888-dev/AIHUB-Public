"""问题推荐服务模块。

提供问题推荐功能：
- 基于历史对话推荐相关问题
- 热门问题推荐
- 相似问题推荐
"""

from collections import Counter
from typing import List, Optional

from ..core import ErrorCode, ExceptionFactory, get_logger
from ..core.database import DatabaseFactory
from ..models import Conversation, Message
from ..utils.helpers import extract_keywords

logger = get_logger(__name__)


class RecommendationService:
    """问题推荐服务类。"""

    # 预设的热门问题
    POPULAR_QUESTIONS = [
        "人工智能专业毕业学分要求是什么？",
        "计算机科学与技术专业培养方案在哪里查看？",
        "如何申请奖学金？",
        "本科生毕业论文格式要求是什么？",
        "哪些课程可以申请免修？",
        "如何查询成绩单？",
        "研究生招生条件是什么？",
        "如何申请转专业？",
    ]

    @staticmethod
    def get_recommendations(
        conversation_id: Optional[int] = None,
        limit: int = 5,
    ) -> List[str]:
        """获取问题推荐。

        Args:
            conversation_id: 当前对话ID（用于上下文推荐）
            limit: 返回数量

        Returns:
            推荐问题列表
        """
        try:
            recommendations = []

            # 如果有对话上下文，基于上下文推荐
            if conversation_id:
                context_recommendations = RecommendationService._get_context_recommendations(conversation_id, limit)
                recommendations.extend(context_recommendations)

            # 补充热门问题
            if len(recommendations) < limit:
                remaining = limit - len(recommendations)
                popular = RecommendationService._get_popular_questions(remaining)
                recommendations.extend(popular)

            return recommendations[:limit]
        except Exception as e:
            logger.error(f"获取推荐失败: {e}")
            # 降级返回热门问题
            return RecommendationService.POPULAR_QUESTIONS[:limit]

    @staticmethod
    def _get_context_recommendations(
        conversation_id: int,
        limit: int,
    ) -> List[str]:
        """基于上下文推荐问题。

        根据对话历史中的关键词，推荐相关问题。
        """
        try:
            with DatabaseFactory.session_scope() as session:
                # 获取对话中的用户消息
                messages = (
                    session.query(Message)
                    .filter(
                        Message.conversation_id == conversation_id,
                        Message.role == "user",
                    )
                    .order_by(Message.created_at.desc())
                    .limit(5)
                    .all()
                )

                if not messages:
                    return []

                # 提取关键词
                keywords = set()
                for msg in messages:
                    # 简单的关键词提取（可以根据需要使用更复杂的NLP方法）
                    content = msg.content
                    # 提取中文词汇
                    words = extract_keywords(content)
                    keywords.update(words[:5])  # 只取前5个关键词

                # 基于关键词推荐相关问题
                recommendations = []
                keyword_list = list(keywords)[:3]  # 使用前3个关键词

                for keyword in keyword_list:
                    if "学分" in keyword or "毕业" in keyword:
                        recommendations.append(f"{keyword}要求是什么？")
                    elif "专业" in keyword:
                        recommendations.append(f"{keyword}培养方案在哪里查看？")
                    elif "申请" in keyword:
                        recommendations.append(f"如何{keyword}？")

                return recommendations[:limit]
        except Exception as e:
            logger.error(f"获取上下文推荐失败: {e}")
            return []

    @staticmethod
    def _get_popular_questions(limit: int) -> List[str]:
        """获取热门问题。

        从数据库中统计最常被问到的问题。
        """
        try:
            with DatabaseFactory.session_scope() as session:
                # 获取最近的用户消息
                recent_messages = (
                    session.query(Message)
                    .filter(
                        Message.role == "user",
                    )
                    .order_by(Message.created_at.desc())
                    .limit(100)
                    .all()
                )

                if not recent_messages:
                    return RecommendationService.POPULAR_QUESTIONS[:limit]

                # 统计词频
                word_counter = Counter()
                for msg in recent_messages:
                    words = extract_keywords(msg.content)
                    word_counter.update(words)

                # 获取高频词
                top_words = [word for word, _ in word_counter.most_common(5)]

                # 基于高频词生成推荐
                recommendations = []
                for word in top_words[:limit]:
                    if "学分" in word:
                        recommendations.append("学分要求是什么？")
                    elif "专业" in word:
                        recommendations.append("专业培养方案在哪里查看？")
                    elif "毕业" in word:
                        recommendations.append("毕业要求是什么？")
                    elif "论文" in word:
                        recommendations.append("论文格式要求是什么？")
                    else:
                        recommendations.append(f"{word}相关信息")

                # 补充预设问题
                if len(recommendations) < limit:
                    remaining = limit - len(recommendations)
                    recommendations.extend(RecommendationService.POPULAR_QUESTIONS[:remaining])

                return recommendations[:limit]
        except Exception as e:
            logger.error(f"获取热门问题失败: {e}")
            return RecommendationService.POPULAR_QUESTIONS[:limit]

    @staticmethod
    def get_similar_questions(
        question: str,
        limit: int = 5,
    ) -> List[str]:
        """获取相似问题。

        Args:
            question: 用户问题
            limit: 返回数量

        Returns:
            相似问题列表
        """
        try:
            # 提取关键词
            keywords = extract_keywords(question)

            if not keywords:
                return RecommendationService.POPULAR_QUESTIONS[:limit]

            # 基于关键词生成相似问题
            similar = []
            main_keyword = keywords[0]

            # 问题模板
            templates = [
                f"{main_keyword}的详细信息是什么？",
                f"如何查询{main_keyword}？",
                f"{main_keyword}的最新政策是什么？",
                f"{main_keyword}需要注意什么？",
                f"{main_keyword}的联系方式是什么？",
            ]

            similar.extend(templates[:limit])

            return similar
        except Exception as e:
            logger.error(f"获取相似问题失败: {e}")
            return RecommendationService.POPULAR_QUESTIONS[:limit]
