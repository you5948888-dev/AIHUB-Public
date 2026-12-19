"""智能体模型。

智能体在此前只是散落的类定义（app/agents/），无法配置、无法选择、也无法持久化。
这里把它做成可管理的实体：选模型、写提示词、挂工具、挂知识库，
并且支持「多智能体」——由多个成员智能体按某种协作模式共同完成一次任务。
"""

from datetime import datetime

from sqlalchemy import Column, DateTime, Float, Integer, String, Text

from ..core.database import Base
from ..utils.helpers import utc_now
from .base import fmt_datetime, parse_json_array

# 协作模式（仅多智能体使用）
#
# 第 114 轮 W2：这里曾列 6 种，运行器（app/agents/runner.py）只对 parallel /
# hierarchical 分支，其余全落进 sequential 那条 else —— 于是 debate/vote/pipeline
# 是「界面选得到、链路不执行」的空选项，用户选了得到的其实是顺序执行。
# 判据：**声明的取值 = 链路真能区分的行为**。
#   * pipeline 与 sequential 同义（都是「前一个的输出作为后一个的输入」），删；
#   * debate/vote 无实现，删（要做得先把调度写出来）。
# 未知取值现在由运行器与接口双层显式拒绝，不再静默当 sequential。
COLLAB_MODES = {
    "sequential": "顺序执行：依次调用成员，前一个的输出作为后一个的输入",
    "hierarchical": "层级执行：先由协调者分解任务，再分派给成员，最后汇总",
    "parallel": "并行执行：同时调用全部成员，再由汇总者合并结果",
}

# 多智能体的汇总方式：拿到各成员输出后怎么合成最终答案
#
# 第 114 轮 W2：同样从 4 个收缩到 3 个，并且这次运行器**真的**按它分支
# （``app/agents/runner.py`` 的 ``_merge_results``）。删掉的是「vote」——
# 取多数一致需要先定义什么叫一致，那是另一件事，不在这儿假承诺。
AGGREGATE_MODES = {
    "last": "取最后一个成员的结果",
    "concat": "按顺序拼接全部结果",
    "summary": "由汇总者归纳成一段",
}

# 推理策略：**第 115 轮 W23 把这份常量删掉了**（原来有 react / plan_execute /
# reflexion / tool_first / cot 五条，界面下拉框直接由它生成）。
#
# 删除的理由，两条都成立：
#   1. **运行器不读它。** 智能体执行走 ``app/agents/runner.py`` 的 Function Calling
#      循环，那里没有按策略分支的代码；`agents.strategy` 这一列被写、被
#      ``/api/agents/options`` 展示，唯独没人拿它做决定 —— 选了 reflexion 的智能体
#      跑的仍然是默认循环。「界面可配、链路不读」正是本项目的头号缺陷形态（B 尺子抓它）。
#   2. **五条里有两条是空的。** `tool_first` 与 `cot` 在**整个仓库**没有任何实现，
#      连近似都没有；剩下三条真实现的（react/plan_execute/reflexion）住在
#      ``app/runtime/strategies`` 那一侧，归「智能体运行时」页按**每次运行**选择。
#
# 所以正确的口径是：**策略属于运行时，按次选；不属于智能体档案，按个配**。
# ``agents.strategy`` 这一**列**保留（见下方注释）—— 删列要写迁移，而迁移是不可逆的
# 数据破坏，这一列的旧值既然从来没被任何人读过，就不值得为它冒这个险。


class Agent(Base):
    """一个智能体（单智能体或多智能体）。"""

    __tablename__ = "agents"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(200), nullable=False, index=True)
    description = Column(Text, nullable=True)
    icon = Column(String(20), nullable=True)  # 简短的文字标识，如「问」
    agent_type = Column(String(20), default="single", index=True)  # single / multi

    # ---- 单智能体配置 ----
    model = Column(String(100), nullable=True)  # 留空用全局默认
    system_prompt = Column(Text, nullable=True)  # 直接书写
    prompt_id = Column(Integer, nullable=True)  # 或引用提示词库
    prompt_version = Column(Integer, nullable=True)  # 留空跟随当前版本
    temperature = Column(Float, default=0.7)
    max_steps = Column(Integer, default=6)
    strategy = Column(String(30), default="react")  # 第 115 轮 W23：界面旋钮与读取点都没了，列保留（见文件头）
    tools_json = Column(Text, nullable=True)  # 工具名列表
    skills_json = Column(Text, nullable=True)  # 挂载的技能名列表（前端可选）
    knowledge_base_ids_json = Column(Text, nullable=True)  # 关联知识库

    # ---- 多智能体配置 ----
    members_json = Column(Text, nullable=True)  # 成员智能体 ID 列表
    collaboration_mode = Column(String(20), default="sequential")
    aggregate_mode = Column(String(20), default="summary")  # 成员结果的汇总方式
    max_rounds = Column(Integer, default=3)  # 多智能体的最大轮次

    # ---- 状态 ----
    enabled = Column(Integer, default=1, index=True)  # 1 启用 / 0 停用
    is_default = Column(Integer, default=0)  # 默认智能体，对话页首选
    created_at = Column(DateTime, default=utc_now, index=True)
    updated_at = Column(DateTime, default=utc_now, onupdate=utc_now)

    def to_dict(self, brief: bool = False) -> dict:
        """序列化为字典。

        Args:
            brief: 精简模式，只返回列表展示需要的字段
        """
        data = {
            "id": self.id,
            "name": self.name,
            "description": self.description or "",
            "icon": self.icon or "",
            "agent_type": self.agent_type or "single",
            "enabled": bool(self.enabled),
            "is_default": bool(self.is_default),
            "created_at": fmt_datetime(self.created_at),
            "updated_at": fmt_datetime(self.updated_at),
        }
        if brief:
            data["model"] = self.model or ""
            data["member_count"] = len(parse_json_array(self.members_json))
            return data
        data.update(
            {
                "model": self.model or "",
                "system_prompt": self.system_prompt or "",
                "prompt_id": self.prompt_id,
                "prompt_version": self.prompt_version,
                "temperature": self.temperature if self.temperature is not None else 0.7,
                "max_steps": self.max_steps or 6,
                # W23：不再输出 `strategy` —— 没有任何链路读它，
                # 把它放进响应等于继续向调用方承诺「这个智能体按这个策略跑」。
                "tools": parse_json_array(self.tools_json),
                "skills": parse_json_array(self.skills_json),
                "knowledge_base_ids": [
                    int(x) for x in parse_json_array(self.knowledge_base_ids_json) if str(x).isdigit()
                ],
                "members": [int(x) for x in parse_json_array(self.members_json) if str(x).isdigit()],
                "collaboration_mode": self.collaboration_mode or "sequential",
                "aggregate_mode": self.aggregate_mode or "summary",
                "max_rounds": self.max_rounds or 3,
            }
        )
        return data
