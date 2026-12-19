"""智能体运行记录模型。

运行登记表此前只存在进程内存（FIFO 500 条），重启即全部丢失，
「运行追踪」面板只能看到本次启动后的记录，无法承担复盘职责。

这里把运行记录落库：内存仍作为运行时缓存，数据库负责长期留存。
"""

from datetime import datetime

from sqlalchemy import Column, DateTime, Float, Integer, String, Text

from ..core.database import Base
from ..utils.helpers import utc_now
from .base import fmt_datetime, parse_json, parse_json_array


class AgentRun(Base):
    """一次智能体运行的完整快照。"""

    __tablename__ = "agent_runs"

    run_id = Column(String(64), primary_key=True)
    # 归属用户（第 139 轮 W88）。可空：鉴权关闭、历史数据、评测/系统自跑都属于无人认领。
    # 空值只允许管理员操作，**不能当成「谁都能动」**。
    owner_id = Column(Integer, nullable=True, index=True)
    task = Column(Text, nullable=True)
    strategy = Column(String(50), nullable=True, index=True)
    model = Column(String(100), nullable=True, index=True)  # 用于按模型统计用量与成本
    status = Column(String(20), default="running", index=True)
    output = Column(Text, nullable=True)
    error = Column(Text, nullable=True)
    started_at = Column(Float, nullable=True)  # Unix 时间戳，与运行时保持一致
    finished_at = Column(Float, nullable=True)
    duration_ms = Column(Float, default=0)
    usage_json = Column(Text, nullable=True)
    tool_calls_json = Column(Text, nullable=True)
    steps_json = Column(Text, nullable=True)
    events_json = Column(Text, nullable=True)
    trace_json = Column(Text, nullable=True)
    created_at = Column(DateTime, default=utc_now, index=True)

    def to_dict(self, include_events: bool = False, include_trace: bool = False) -> dict:
        """序列化为字典，结构对齐运行时的 ``RunRecord.to_dict``。"""
        data = {
            "run_id": self.run_id,
            "owner_id": self.owner_id,
            "task": self.task or "",
            "strategy": self.strategy or "",
            "model": self.model or "",
            "status": self.status,
            "output": self.output or "",
            "error": self.error,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "duration_ms": self.duration_ms or 0,
            "usage": parse_json(self.usage_json) if self.usage_json else {},
            "tool_calls": parse_json_array(self.tool_calls_json),
            "steps": parse_json_array(self.steps_json),
            "created_at": fmt_datetime(self.created_at),
        }
        events = parse_json_array(self.events_json)
        data["event_count"] = len(events)
        if include_events:
            data["events"] = events
        if include_trace:
            data["trace"] = parse_json(self.trace_json) if self.trace_json else {}
        return data
