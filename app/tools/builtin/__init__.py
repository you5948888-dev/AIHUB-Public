"""内置工具。

只留**注册表真正装载**的那一份：``legacy.py`` 的四个工具由
``register_builtin_tools()`` 挂进 ``app/tools/registry.py``。

第 115 轮删掉了同目录里 6 个「写了但从未注册」的工具模块
（``calculator`` / ``code`` / ``enhanced_scraper`` / ``rag`` / ``scraper`` / ``search``，
共 11 个 ``BaseTool`` 子类 —— W20）。判据不是「代码写得好不好」，而是
**界面选不到、运行时不调用**：留着它们，`__init__` 就把它们导出去，
于是「内置工具」这个数字、文档里的能力清单和界面上的卡片都在替不存在的能力背书。

其中 ``code.py``（``CodeExecutionTool``）单独说一句：服务端执行任意代码的风险过高，
**不接线就不许在文案里承诺「能跑代码」**。技能侧的 ``CodeExecutionSkill``
已如实抛 ``SkillNotConfiguredError``，需要真跑代码的人照它 docstring 的指引
在受控沙箱里自己实现自定义 skill。
"""

from .legacy import (
    CreditCalculatorTool,
    DateTimeTool,
    KnowledgeSearchTool,
    MajorInfoTool,
    register_builtin_tools,
)

__all__ = [
    "KnowledgeSearchTool",
    "MajorInfoTool",
    "CreditCalculatorTool",
    "DateTimeTool",
    "register_builtin_tools",
]
