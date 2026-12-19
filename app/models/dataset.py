"""数据集与样本模型（MaaS 数据侧资产）。

一个 ``Dataset`` 用 ``kind`` 区分用途，避免为训练集 / 评测集 / 问答对
各建一套结构——三者的数据形态完全一致（输入 + 期望输出 + 标签），
差异只在用途与校验规则上。

- ``train``：微调训练用样本
- ``eval``：评测基准，供模型评测任务引用
- ``qa``：问答对标注数据
"""

from datetime import datetime

from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, Text

from ..core.database import Base
from ..utils.helpers import utc_now
from .base import fmt_datetime, parse_json_array

# 数据集用途枚举及其展示名
DATASET_KINDS = {
    "train": "训练数据集",
    "eval": "评测数据集",
    "qa": "问答对",
}


class Dataset(Base):
    """一个数据集（训练 / 评测 / 问答对）。"""

    __tablename__ = "datasets"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(200), nullable=False)
    kind = Column(String(20), nullable=False, index=True)  # train/eval/qa
    description = Column(Text, nullable=True)
    status = Column(String(20), default="draft")  # draft/published/archived
    version = Column(String(30), default="v1")
    sample_count = Column(Integer, default=0)
    created_at = Column(DateTime, default=utc_now, index=True)
    updated_at = Column(DateTime, default=utc_now, onupdate=utc_now)

    def to_dict(self) -> dict:
        """序列化为字典。"""
        return {
            "id": self.id,
            "name": self.name,
            "kind": self.kind,
            "kind_name": DATASET_KINDS.get(self.kind, self.kind),
            "description": self.description or "",
            "status": self.status,
            "version": self.version,
            "sample_count": self.sample_count or 0,
            "created_at": fmt_datetime(self.created_at),
            "updated_at": fmt_datetime(self.updated_at),
        }


#: 来源方式的展示名（后端唯一来源，前端不再自己映射一份）
#: 回答生成状态的展示名（第 213 轮，参考站实测的五个值）。
SAMPLE_STATUS_TEXT = {
    "question": "问题",
    "queued": "排队中",
    "generating": "生成答案中",
    "success": "成功",
    "failed": "失败",
}


SAMPLE_SOURCE_TEXT = {
    "manual": "手动添加",
    "conversation": "对话提取",
    "knowledge": "知识库",
}


class DatasetSample(Base):
    """数据集中的一条样本。

    字段命名用 ``input_text`` / ``output_text`` 而非 ``input`` / ``output``，
    避免与 Python 内置名冲突。
    """

    __tablename__ = "dataset_samples"

    id = Column(Integer, primary_key=True, autoincrement=True)
    dataset_id = Column(Integer, ForeignKey("datasets.id", ondelete="CASCADE"), nullable=False, index=True)
    input_text = Column(Text, nullable=True)  # 问题 / 指令 / 输入
    output_text = Column(Text, nullable=True)  # 期望答案 / 输出
    tags_json = Column(Text, nullable=True)
    created_at = Column(DateTime, default=utc_now)
    # ---- 第 208 轮：参考站问答对表的四列（来源方式 / 具体来源 / 状态 / 答案更新时间）----
    #: manual（手动添加）/ conversation（对话提取）/ knowledge（知识库）
    source_type = Column(String(20), default="manual", nullable=True)
    #: 具体来源：会话 id、知识库名、导入的文件名之类
    source_ref = Column(String(200), nullable=True)
    #: 第 213 轮：状态 = **回答生成状态**，不是「启用/停用」。
    #: 参考站实测取值：question（问题）/ queued（排队中）/ generating（生成答案中）
    #: / success（成功）/ failed（失败）。原来写 enabled/disabled 是猜的。
    status = Column(String(20), default="question", nullable=True)
    #: 答案最后一次被写的时间（生成答案 / 人工改答案）；创建时为空
    answer_updated_at = Column(DateTime, nullable=True)

    def to_dict(self) -> dict:
        """序列化为字典。"""
        return {
            "id": self.id,
            "dataset_id": self.dataset_id,
            "input": self.input_text or "",
            "output": self.output_text or "",
            "tags": parse_json_array(self.tags_json),
            "created_at": fmt_datetime(self.created_at),
            "source_type": self.source_type or "manual",
            "source_type_text": SAMPLE_SOURCE_TEXT.get(self.source_type or "manual", self.source_type or ""),
            "source_ref": self.source_ref or "",
            "status": self.status or "question",
            "status_text": SAMPLE_STATUS_TEXT.get(self.status or "question", self.status or ""),
            "answer_updated_at": fmt_datetime(self.answer_updated_at),
        }

