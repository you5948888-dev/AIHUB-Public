"""工具模块。

提供Function Calling的工具支持：
- 工具基类
- 工具注册表
- 内置工具
"""

from abc import ABC, abstractmethod
import time
from typing import Any, Callable, Dict, List, Optional, Type

from pydantic import BaseModel, Field

from ..core import ExceptionFactory, get_logger
from ..monitoring.prometheus import track_tool_call

logger = get_logger(__name__)


class ToolParameter(BaseModel):
    """工具参数定义。"""

    name: str
    type: str = "string"
    description: str
    required: bool = True
    enum: Optional[List[str]] = None


class ToolSchema(BaseModel):
    """工具Schema（OpenAI格式）。"""

    name: str = Field(..., min_length=1)
    description: str
    parameters: Dict[str, Any]


class BaseTool(ABC):
    """工具基类。

    使用示例：
        class SearchTool(BaseTool):
            name = "search"
            description = "搜索知识库"

            def get_parameters(self) -> List[ToolParameter]:
                return [
                    ToolParameter(name="query", description="搜索关键词")
                ]

            def execute(self, **kwargs) -> str:
                return search(kwargs["query"])
    """

    name: str = ""
    description: str = ""

    @abstractmethod
    def get_parameters(self) -> List[ToolParameter]:
        """获取参数定义。"""
        pass

    @abstractmethod
    def execute(self, **kwargs) -> str:
        """执行工具。"""
        pass

    def to_schema(self) -> Dict[str, Any]:
        """转换为OpenAI Function Calling格式。"""
        parameters = self.get_parameters()

        properties = {}
        required = []

        for param in parameters:
            properties[param.name] = {
                "type": param.type,
                "description": param.description,
            }
            if param.enum:
                properties[param.name]["enum"] = param.enum
            if param.required:
                required.append(param.name)

        schema = ToolSchema(
            name=self.name,
            description=self.description,
            parameters={
                "type": "object",
                "properties": properties,
                "required": required,
            },
        )
        return {
            "type": "function",
            "function": {
                "name": schema.name,
                "description": schema.description,
                "parameters": schema.parameters,
            },
        }

    def validate_parameters(self, **kwargs) -> Dict[str, Any]:
        """验证参数。"""
        parameters = self.get_parameters()

        for param in parameters:
            if param.required and param.name not in kwargs:
                raise ExceptionFactory.validation(f"缺少必需参数: {param.name}")

        return kwargs


class ToolRegistry:
    """工具注册表。

    使用示例：
        registry = ToolRegistry()
        registry.register(SearchTool())
        registry.register(CalculatorTool())

        # 获取所有工具的schema
        schemas = registry.get_schemas()
    """

    _instance: Optional["ToolRegistry"] = None
    _tools: Dict[str, BaseTool] = {}

    def __new__(cls):
        """单例模式。"""
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    @classmethod
    def register(cls, tool: BaseTool) -> None:
        """注册工具。"""
        cls._tools[tool.name] = tool
        logger.info(f"注册工具: {tool.name}")

    @classmethod
    def get_tool(cls, name: str) -> Optional[BaseTool]:
        """获取工具。"""
        return cls._tools.get(name)

    @classmethod
    def get_all_tools(cls) -> Dict[str, BaseTool]:
        """获取所有工具。"""
        return cls._tools.copy()

    @classmethod
    def get_schemas(cls) -> List[Dict[str, Any]]:
        """获取所有工具的Schema（OpenAI格式）。"""
        return [tool.to_schema() for tool in cls._tools.values()]

    @classmethod
    def execute_tool(cls, name: str, **kwargs) -> str:
        """执行工具。"""
        tool = cls.get_tool(name)
        if tool is None:
            raise ExceptionFactory.not_found(f"工具不存在: {name}")

        # 验证参数
        validated_kwargs = tool.validate_parameters(**kwargs)

        # 执行
        logger.info(f"执行工具: {name}, 参数: {kwargs}")
        started = time.perf_counter()
        status = "success"
        try:
            result = tool.execute(**validated_kwargs)
        except Exception as exc:
            status = "error"
            from ..runtime.errors import ToolExecutionError

            raise ToolExecutionError(
                f"工具 {name} 执行失败: {exc}",
                details={"tool": name, "error_type": type(exc).__name__},
            ) from exc
        finally:
            track_tool_call(name, status, time.perf_counter() - started)
        logger.info(f"工具执行完成: {name}")

        return result

    @classmethod
    def clear(cls) -> None:
        """清空工具注册表。"""
        cls._tools.clear()


# 便捷函数
def register_tool(tool: BaseTool) -> None:
    """注册工具。"""
    ToolRegistry.register(tool)


def get_tool_registry() -> ToolRegistry:
    """获取工具注册表。"""
    return ToolRegistry()
