"""人工干预模块。

提供人工审核和干预功能：
- 答案审核队列
- 人工反馈
- 审核状态管理
"""

import asyncio
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Callable, Dict, List, Optional

from ..core import get_logger

logger = get_logger(__name__)


class ReviewStatus(str, Enum):
    """审核状态。"""

    PENDING = "pending"  # 待审核
    APPROVED = "approved"  # 已通过
    REJECTED = "rejected"  # 已拒绝
    MODIFIED = "modified"  # 已修改
    TIMEOUT = "timeout"  # 超时


@dataclass
class ReviewRequest:
    """审核请求。"""

    id: str
    query: str
    answer: str
    context: str = ""
    status: ReviewStatus = ReviewStatus.PENDING
    reviewer: Optional[str] = None
    review_comment: Optional[str] = None
    modified_answer: Optional[str] = None
    created_at: datetime = field(default_factory=datetime.now)
    reviewed_at: Optional[datetime] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "query": self.query,
            "answer": self.answer[:200] + "..." if len(self.answer) > 200 else self.answer,
            "status": self.status.value,
            "reviewer": self.reviewer,
            "review_comment": self.review_comment,
            "has_modified": self.modified_answer is not None,
            "created_at": self.created_at.isoformat(),
            "reviewed_at": self.reviewed_at.isoformat() if self.reviewed_at else None,
        }


class ReviewQueue:
    """审核队列。

    管理待审核的答案。
    """

    def __init__(self, max_size: int = 100):
        """初始化审核队列。"""
        self.queue: deque[ReviewRequest] = deque(maxlen=max_size)
        self.completed: Dict[str, ReviewRequest] = {}
        self.logger = get_logger("review_queue")

    def add(self, request: ReviewRequest) -> None:
        """添加审核请求。"""
        self.queue.append(request)
        self.logger.info(f"添加审核请求: {request.id}")

    def get_pending(self, limit: int = 10) -> List[ReviewRequest]:
        """获取待审核的请求。"""
        pending = [req for req in self.queue if req.status == ReviewStatus.PENDING]
        return pending[:limit]

    def get_by_id(self, request_id: str) -> Optional[ReviewRequest]:
        """根据ID获取请求。"""
        # 从队列中查找
        for req in self.queue:
            if req.id == request_id:
                return req

        # 从已完成中查找
        return self.completed.get(request_id)

    def approve(self, request_id: str, reviewer: str, comment: str = "") -> bool:
        """批准请求。"""
        req = self.get_by_id(request_id)
        if req is None:
            return False

        req.status = ReviewStatus.APPROVED
        req.reviewer = reviewer
        req.review_comment = comment
        req.reviewed_at = datetime.now()

        self._move_to_completed(req)
        self.logger.info(f"批准审核请求: {request_id}")
        return True

    def reject(self, request_id: str, reviewer: str, comment: str = "") -> bool:
        """拒绝请求。"""
        req = self.get_by_id(request_id)
        if req is None:
            return False

        req.status = ReviewStatus.REJECTED
        req.reviewer = reviewer
        req.review_comment = comment
        req.reviewed_at = datetime.now()

        self._move_to_completed(req)
        self.logger.info(f"拒绝审核请求: {request_id}")
        return True

    def modify(
        self,
        request_id: str,
        reviewer: str,
        modified_answer: str,
        comment: str = "",
    ) -> bool:
        """修改答案。"""
        req = self.get_by_id(request_id)
        if req is None:
            return False

        req.status = ReviewStatus.MODIFIED
        req.reviewer = reviewer
        req.modified_answer = modified_answer
        req.review_comment = comment
        req.reviewed_at = datetime.now()

        self._move_to_completed(req)
        self.logger.info(f"修改审核请求: {request_id}")
        return True

    def _move_to_completed(self, request: ReviewRequest) -> None:
        """移动到已完成。"""
        self.completed[request.id] = request
        # 从队列中移除
        self.queue = deque([req for req in self.queue if req.id != request.id], maxlen=self.queue.maxlen)

    def get_statistics(self) -> Dict[str, Any]:
        """获取统计信息。"""
        total = len(self.completed) + len(self.queue)
        pending = len([r for r in self.queue if r.status == ReviewStatus.PENDING])
        approved = len([r for r in self.completed.values() if r.status == ReviewStatus.APPROVED])
        rejected = len([r for r in self.completed.values() if r.status == ReviewStatus.REJECTED])
        modified = len([r for r in self.completed.values() if r.status == ReviewStatus.MODIFIED])

        return {
            "total": total,
            "pending": pending,
            "approved": approved,
            "rejected": rejected,
            "modified": modified,
        }


class HumanInTheLoop:
    """人工干预管理器。

    使用示例：
        hitl = HumanInTheLoop()

        # 提交审核
        request_id = await hitl.submit_for_review(query, answer, context)

        # 等待审核结果
        result = await hitl.wait_for_review(request_id, timeout=300)
    """

    def __init__(self, auto_approve_timeout: int = 300):
        """初始化人工干预管理器。

        Args:
            auto_approve_timeout: 自动批准超时时间（秒）
        """
        self.review_queue = ReviewQueue()
        self.auto_approve_timeout = auto_approve_timeout
        self.waiting_events: Dict[str, asyncio.Event] = {}
        self.logger = get_logger("human_in_loop")

    async def submit_for_review(
        self,
        query: str,
        answer: str,
        context: str = "",
        metadata: Dict[str, Any] = None,
    ) -> str:
        """提交答案供审核。

        Args:
            query: 用户问题
            answer: 生成的答案
            context: 检索上下文
            metadata: 额外元数据

        Returns:
            审核请求ID
        """
        import uuid

        request_id = f"review_{uuid.uuid4().hex[:8]}"

        request = ReviewRequest(
            id=request_id,
            query=query,
            answer=answer,
            context=context,
            metadata=metadata or {},
        )

        self.review_queue.add(request)
        self.waiting_events[request_id] = asyncio.Event()

        self.logger.info(f"提交审核: {request_id}")
        return request_id

    async def wait_for_review(
        self,
        request_id: str,
        timeout: int = None,
    ) -> ReviewRequest:
        """等待审核结果。

        Args:
            request_id: 审核请求ID
            timeout: 超时时间（秒）

        Returns:
            审核结果
        """
        timeout = timeout or self.auto_approve_timeout

        # 获取事件
        event = self.waiting_events.get(request_id)
        if event is None:
            # 请求不存在，返回超时状态
            return ReviewRequest(
                id=request_id,
                query="",
                answer="",
                status=ReviewStatus.TIMEOUT,
            )

        try:
            # 等待事件或超时
            await asyncio.wait_for(event.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            # 超时，自动批准
            self.logger.warning(f"审核超时，自动批准: {request_id}")
            self.review_queue.approve(request_id, "system", "超时自动批准")

        # 获取结果
        result = self.review_queue.get_by_id(request_id)

        # 清理
        if request_id in self.waiting_events:
            del self.waiting_events[request_id]

        return result or ReviewRequest(
            id=request_id,
            query="",
            answer="",
            status=ReviewStatus.TIMEOUT,
        )

    def notify_review_complete(self, request_id: str) -> None:
        """通知审核完成。"""
        event = self.waiting_events.get(request_id)
        if event:
            event.set()
            self.logger.info(f"通知审核完成: {request_id}")

    def approve(self, request_id: str, reviewer: str, comment: str = "") -> bool:
        """批准请求。"""
        result = self.review_queue.approve(request_id, reviewer, comment)
        if result:
            self.notify_review_complete(request_id)
        return result

    def reject(self, request_id: str, reviewer: str, comment: str = "") -> bool:
        """拒绝请求。"""
        result = self.review_queue.reject(request_id, reviewer, comment)
        if result:
            self.notify_review_complete(request_id)
        return result

    def modify(
        self,
        request_id: str,
        reviewer: str,
        modified_answer: str,
        comment: str = "",
    ) -> bool:
        """修改答案。"""
        result = self.review_queue.modify(request_id, reviewer, modified_answer, comment)
        if result:
            self.notify_review_complete(request_id)
        return result

    def get_pending_reviews(self, limit: int = 10) -> List[ReviewRequest]:
        """获取待审核列表。"""
        return self.review_queue.get_pending(limit)

    def get_statistics(self) -> Dict[str, Any]:
        """获取统计信息。"""
        return self.review_queue.get_statistics()


# 全局实例
_human_in_loop: Optional[HumanInTheLoop] = None


def get_human_in_loop() -> HumanInTheLoop:
    """获取人工干预管理器。"""
    global _human_in_loop
    if _human_in_loop is None:
        _human_in_loop = HumanInTheLoop()
    return _human_in_loop
