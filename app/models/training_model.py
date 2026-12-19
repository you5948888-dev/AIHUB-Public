"""训练模型登记表（第 216 轮）。

参考站「模型管理」页的「新建模型」是**整页表单**：返回 / 模型名称 / 模型简介 / 数据集 /
训练配置 / 部署配置 / 评估配置 / 保存 / 开始。列表 13 列描述一次微调任务。

我们**没有训练执行器**（没有 GPU 调度、没有微调框架）。所以这里只登记**配置**：

- 保存下来的是「一条未训练的模型配置」，``status`` 恒为 ``untrained``（未训练）；
- ``progress`` / ``gpu`` / ``eta_seconds`` / ``elapsed_seconds`` 一律为空 ——
  没有训练发生，就不该有这些数。界面如实显示「—」，不按状态编一个百分比。

**为什么还是建表**：不建表，那 13 列就只能永远空着，用户连「我配过哪些模型」都记不住；
建表并写明「这是配置登记，不是训练」，比一个只会弹提示的按钮诚实，也让以后接上执行器时
有地方落数据。
"""

from sqlalchemy import Column, DateTime, Integer, String, Text

from ..core.database import Base
from ..utils.helpers import utc_now
from .base import fmt_datetime

#: 模型状态的展示名。当前只会产生 ``untrained``；其余取值与参考站筛选下拉一致，
#: 留给以后接上训练执行器时使用。
TRAINING_STATUS_TEXT = {
    "untrained": "未训练",
    "training": "训练中",
    "failed": "训练失败",
    "completed": "训练完成",
    "queued": "排队中",
    "stopped": "已停止",
    "deploying": "部署中",
    "deployed": "已部署",
    "deploy_failed": "部署失败",
    "evaluating": "评估中",
    "evaluated": "已评估",
    "eval_failed": "评估失败",
}


class TrainingModel(Base):
    """一条微调模型配置（列表里的一行）。"""

    __tablename__ = "training_models"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(200), nullable=False, index=True)
    intro = Column(Text, nullable=True)              # 模型简介（参考站 0/300）
    dataset_name = Column(String(200), nullable=True)  # 训练数据集名
    base_model = Column(String(100), nullable=True)    # 基础模型
    method = Column(String(50), nullable=True)         # 微调方法
    status = Column(String(20), default="untrained", nullable=True)
    task_id = Column(String(40), nullable=True, index=True)
    #: 以下四列只有真正训练才有值；没有训练执行器就恒为空
    progress = Column(Integer, nullable=True)
    gpu = Column(String(50), nullable=True)
    eta_seconds = Column(Integer, nullable=True)
    elapsed_seconds = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=utc_now, index=True)
    updated_at = Column(DateTime, default=utc_now, onupdate=utc_now)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "intro": self.intro or "",
            "dataset_name": self.dataset_name or "",
            "base_model": self.base_model or "",
            "method": self.method or "",
            "status": self.status or "untrained",
            "status_text": TRAINING_STATUS_TEXT.get(self.status or "untrained", self.status or ""),
            "task_id": self.task_id or "",
            "progress": self.progress,
            "gpu": self.gpu or "",
            "eta_seconds": self.eta_seconds,
            "elapsed_seconds": self.elapsed_seconds,
            "created_at": fmt_datetime(self.created_at),
            "updated_at": fmt_datetime(self.updated_at),
        }
