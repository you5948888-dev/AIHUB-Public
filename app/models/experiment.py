"""数据集实验 / 回归对比模型。

一个 ``Experiment`` 绑定一份固定的测试集；一次 ``ExperimentRun`` 是某个变体
（模型 / prompt 版本）在同一份测试集上的结果。

为什么逐样本得分要单独存（``per_sample_json``）：只存均值时，两次 run 的
差值里混着「样本难度不同」的影响，无法判断优劣。配对比较要求「同一条样本
在 A / B 两份 run 里各自的分数」，所以这里必须保留逐样本明细。
"""

from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, Text

from ..core.database import Base
from ..utils.helpers import utc_now
from .base import fmt_datetime, parse_json, parse_json_array


class Experiment(Base):
    """一次数据集实验（测试集 + 若干变体的运行记录）。"""

    __tablename__ = "experiments"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(200), nullable=False)
    description = Column(Text, nullable=True)
    # 样本数组：[{question, reference?, contexts?}, ...]，原样保留用户给的测试集
    dataset_json = Column(Text, nullable=True)
    created_at = Column(DateTime, default=utc_now, index=True)

    def to_dict(self, with_dataset: bool = False) -> dict:
        """序列化为字典。

        ``with_dataset`` 默认 False：列表页不需要整份测试集，
        把几万条样本都塞进列表响应只会拖慢页面，也看不出重点。
        """
        samples = parse_json_array(self.dataset_json)
        data = {
            "id": self.id,
            "name": self.name,
            "description": self.description or "",
            "sample_count": len(samples),
            "created_at": fmt_datetime(self.created_at),
        }
        if with_dataset:
            data["dataset"] = samples
        return data


class ExperimentRun(Base):
    """一次变体运行：同一份测试集上的逐样本得分。"""

    __tablename__ = "experiment_runs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    experiment_id = Column(
        Integer,
        ForeignKey("experiments.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    variant = Column(String(100), nullable=False)  # v1 / v2 / 模型名
    metrics_json = Column(Text, nullable=True)  # 汇总指标 {metric: value}
    per_sample_json = Column(Text, nullable=True)  # 逐样本得分 [{sample_index, metric: value}]
    created_at = Column(DateTime, default=utc_now, index=True)

    def to_dict(self) -> dict:
        """序列化为字典。"""
        per_sample = parse_json_array(self.per_sample_json)
        return {
            "id": self.id,
            "experiment_id": self.experiment_id,
            "variant": self.variant,
            "metrics": parse_json(self.metrics_json),
            "per_sample": per_sample,
            "sample_count": len(per_sample),
            "created_at": fmt_datetime(self.created_at),
        }
