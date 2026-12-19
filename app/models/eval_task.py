"""模型评测任务模型。

注意与「RAG 评估」的区别：RAG 评估看的是**检索与生成链路的质量**
（召回是否准、答案是否有据），而模型评测看的是**模型本身的能力**——
同一评测集上横向对比多个模型的得分。

两者语义不同，不要混用同一套指标。
"""

from datetime import datetime

from sqlalchemy import Column, DateTime, Integer, String, Text

from ..core.database import Base
from ..utils.helpers import utc_now
from .base import fmt_datetime, parse_json, parse_json_array

# 评测指标：key -> (展示名, 说明)
EVAL_METRICS = {
    "accuracy": ("准确率", "答案与参考答案语义一致的比例"),
    "keyword_hit": ("关键词命中率", "参考答案关键要点在模型答案中的覆盖率"),
    "latency": ("平均耗时", "单条样本的平均响应时间"),
    "char_ratio": ("长度比", "模型答案与参考答案的长度比值，用于识别过度简答"),
}


class EvalTask(Base):
    """一次模型评测任务。"""

    __tablename__ = "eval_tasks"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(200), nullable=False)
    dataset_id = Column(Integer, nullable=False, index=True)
    dataset_name = Column(String(200), nullable=True)
    models_json = Column(Text, nullable=True)  # 参与评测的模型名列表
    metrics_json = Column(Text, nullable=True)  # 选用的指标
    status = Column(String(20), default="pending")  # pending/running/completed/failed
    progress = Column(Integer, default=0)  # 0-100
    result_json = Column(Text, nullable=True)  # 各模型的指标结果
    error = Column(Text, nullable=True)
    sample_limit = Column(Integer, default=20)
    created_at = Column(DateTime, default=utc_now, index=True)
    finished_at = Column(DateTime, nullable=True)

    def to_dict(self, with_result: bool = True) -> dict:
        """序列化为字典。"""
        data = {
            "id": self.id,
            "name": self.name,
            "dataset_id": self.dataset_id,
            "dataset_name": self.dataset_name or "",
            "models": parse_json_array(self.models_json),
            "metrics": parse_json_array(self.metrics_json),
            "status": self.status,
            "progress": self.progress or 0,
            "sample_limit": self.sample_limit or 0,
            "error": self.error or "",
            "created_at": fmt_datetime(self.created_at),
            "finished_at": fmt_datetime(self.finished_at) if self.finished_at else None,
        }
        if with_result:
            data["result"] = parse_json(self.result_json) if self.result_json else {}
        return data
