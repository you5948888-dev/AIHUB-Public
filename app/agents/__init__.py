"""智能体模块。

生产链路只剩 ``runner``：``/api/agents/{id}/run`` 与聊天走的都是它。

第 115 轮删掉了旧一代 crewAI 风格编排（``crew`` / ``crew_agent`` /
``conversation`` / ``task`` / ``planner`` / ``executor`` / ``reviewer`` /
``researcher`` / ``researcher_v2`` / ``coder`` / ``function_calling_agent`` /
``collaboration`` 共 12 个模块）。

第 118 轮删掉了第二条编排栈（``base_agent`` / ``coordinator`` / ``router``）：
``QAService.answer_question()`` 自 W26 修掉检索工具的占位符调用后已零调用方，
三个 ``/api/agents/routing/*`` 端点也只服务这条死链。多智能体的真实配置面是
数据库里的 Agent（``agent_type=multi``）与 ``AgentRunner``，不是 ``config.yaml``。
Function Calling 的实现是 ``app/runtime/agent.py``，技能侧在 ``app/skills``。
"""
