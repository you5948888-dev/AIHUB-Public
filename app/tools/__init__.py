"""工具模块。

提供Function Calling的工具支持：
- 工具基类（BaseTool）
- 工具注册表（ToolRegistry）
- 内置工具
- 高级工具
- 工具市场
"""

from .advanced import (
    CalculatorTool,
    KeywordExtractorTool,
    QuestionGeneratorTool,
    TextSummarizerTool,
    TextTranslatorTool,
    register_advanced_tools,
)
from .base import BaseTool, ToolParameter, ToolRegistry, ToolSchema, get_tool_registry, register_tool
from .builtin import (
    CreditCalculatorTool,
    DateTimeTool,
    KnowledgeSearchTool,
    MajorInfoTool,
    register_builtin_tools,
)
from .marketplace import ToolMarketplace

__all__ = [
    # 基础
    "BaseTool",
    "ToolParameter",
    "ToolSchema",
    "ToolRegistry",
    "register_tool",
    "get_tool_registry",
    # 内置工具
    "KnowledgeSearchTool",
    "MajorInfoTool",
    "CreditCalculatorTool",
    "DateTimeTool",
    "register_builtin_tools",
    # 高级工具
    "CalculatorTool",
    "TextSummarizerTool",
    "KeywordExtractorTool",
    "TextTranslatorTool",
    "QuestionGeneratorTool",
    "register_advanced_tools",
    # 市场
    "ToolMarketplace",
]
