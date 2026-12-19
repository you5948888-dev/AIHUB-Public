"""工具注册表模块。

提供工具注册和管理功能。
"""

from typing import Any, Dict, List, Optional, Type

from .advanced import (
    CalculatorTool,
    KeywordExtractorTool,
    QuestionGeneratorTool,
    TextSummarizerTool,
    TextTranslatorTool,
    register_advanced_tools,
)
from .base import BaseTool, ToolParameter, ToolRegistry, get_tool_registry, register_tool
from .builtin import (
    CreditCalculatorTool,
    DateTimeTool,
    KnowledgeSearchTool,
    MajorInfoTool,
    register_builtin_tools,
)


class ToolManager:
    """工具管理器。

    提供更高级的工具管理功能。
    """

    def __init__(self):
        self.registry = ToolRegistry()
        self._initialized = False

    def initialize(self) -> None:
        """初始化工具管理器。"""
        if self._initialized:
            return

        # 注册内置工具
        register_builtin_tools()

        # 注册高级工具
        register_advanced_tools()

        self._initialized = True

    def get_all_tools(self) -> List[Dict[str, Any]]:
        """获取所有工具信息。"""
        tools = []
        for name, tool in self.registry.get_all_tools().items():
            tools.append(
                {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": [
                        {
                            "name": p.name,
                            "type": p.type,
                            "description": p.description,
                            "required": p.required,
                        }
                        for p in tool.get_parameters()
                    ],
                }
            )
        return tools

    def get_tool(self, name: str) -> Optional[BaseTool]:
        """获取工具。"""
        return self.registry.get_tool(name)

    def execute_tool(self, name: str, **kwargs) -> str:
        """执行工具。"""
        return self.registry.execute_tool(name, **kwargs)

    def get_schemas(self) -> List[Dict[str, Any]]:
        """获取所有工具的Schema。"""
        return self.registry.get_schemas()


# 全局工具管理器实例
_tool_manager: Optional[ToolManager] = None


def get_tool_manager() -> ToolManager:
    """获取工具管理器实例。"""
    global _tool_manager
    if _tool_manager is None:
        _tool_manager = ToolManager()
        _tool_manager.initialize()
    return _tool_manager


# 重新导出
__all__ = [
    "BaseTool",
    "ToolParameter",
    "ToolRegistry",
    "ToolManager",
    "register_tool",
    "get_tool_registry",
    "get_tool_manager",
    "KnowledgeSearchTool",
    "MajorInfoTool",
    "CreditCalculatorTool",
    "DateTimeTool",
    "CalculatorTool",
    "TextSummarizerTool",
    "KeywordExtractorTool",
    "TextTranslatorTool",
    "QuestionGeneratorTool",
    "register_builtin_tools",
    "register_advanced_tools",
]
