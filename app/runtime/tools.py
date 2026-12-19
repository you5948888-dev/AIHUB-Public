"""运行时工具适配层。

把项目既有的 ``ToolRegistry``（``BaseTool`` + ``execute_tool``）适配成运行时
需要的形态，并补齐三件既有实现缺失的能力：

1. **结构化结果**：``ToolResult`` 统一承载「成功/失败 + 耗时 + 输出」，
   失败不再抛异常打断循环，而是作为 observation 回灌给模型自我修正；
2. **白名单/黑名单**：``allow`` / ``deny`` 限定某次运行可触达的工具；
3. **输出截断**：``max_output_chars`` 防止单次工具输出撑爆上下文窗口。
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Union

from ..core import get_logger
from ..monitoring.prometheus import track_tool_call
from .llm import ChatMessage

logger = get_logger(__name__)

__all__ = ["ToolSpec", "ToolResult", "ToolExecutor", "FunctionTool", "SimpleToolRegistry"]


@dataclass
class ToolSpec:
    """工具的元数据（OpenAI function 结构）。"""

    name: str
    description: str = ""
    parameters: Dict[str, Any] = field(default_factory=dict)
    raw: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_openai(cls, schema: Dict[str, Any]) -> "ToolSpec":
        """从 OpenAI 工具 schema 构造。"""
        function = schema.get("function", schema)
        return cls(
            name=function.get("name", ""),
            description=function.get("description", ""),
            parameters=function.get("parameters", {}) or {},
            raw=schema,
        )

    def to_openai(self) -> Dict[str, Any]:
        """转换回 OpenAI 工具 schema。"""
        if self.raw:
            return self.raw
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters or {"type": "object", "properties": {}},
            },
        }

    def signature(self) -> str:
        """生成人类可读的参数签名，供提示词使用。"""
        properties = (self.parameters or {}).get("properties", {}) or {}
        required = set((self.parameters or {}).get("required", []) or [])
        if not properties:
            return f"{self.name}()"
        parts = []
        for key, spec in properties.items():
            marker = "" if key in required else "?"
            parts.append(f"{key}{marker}: {spec.get('type', 'any')}")
        return f"{self.name}({', '.join(parts)})"


@dataclass
class ToolResult:
    """一次工具调用的结构化结果。"""

    name: str
    call_id: str = ""
    ok: bool = True
    output: str = ""
    error: str = ""
    duration_ms: float = 0.0
    arguments: Dict[str, Any] = field(default_factory=dict)
    truncated: bool = False

    def to_dict(self) -> Dict[str, Any]:
        """转换为可序列化字典。"""
        return {
            "name": self.name,
            "call_id": self.call_id,
            "ok": self.ok,
            "output": self.output,
            "error": self.error,
            "duration_ms": self.duration_ms,
            "arguments": self.arguments,
            "truncated": self.truncated,
        }

    def to_message(self) -> ChatMessage:
        """转换为回灌给模型的 tool 消息。"""
        if self.ok:
            content = self.output
        else:
            content = f"[工具执行失败] {self.error}"
        return ChatMessage(role="tool", content=content, name=self.name, tool_call_id=self.call_id)

    def render(self, limit: int = 500) -> str:
        """生成用于事件流的简短摘要。"""
        body = self.output if self.ok else f"ERROR: {self.error}"
        return body if len(body) <= limit else body[:limit] + "…"


class FunctionTool:
    """把普通 Python 函数包装成 ``BaseTool``，便于快速扩展与测试。"""

    def __init__(
        self,
        name: str,
        description: str,
        func: Callable[..., Any],
        parameters: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.name = name
        self.description = description
        self._func = func
        self._parameters = parameters or {"type": "object", "properties": {}}

    def to_schema(self) -> Dict[str, Any]:
        """生成 OpenAI 工具 schema。"""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self._parameters,
            },
        }

    def execute(self, **kwargs: Any) -> Any:
        """调用被包装的函数。"""
        return self._func(**kwargs)

    def validate_parameters(self, **kwargs: Any) -> Dict[str, Any]:
        """透传参数（由被包装函数自行校验）。"""
        return kwargs


class SimpleToolRegistry:
    """轻量工具注册表：接受 ``FunctionTool`` 或任意带 ``to_schema/execute`` 的对象。

    与项目既有 ``ToolRegistry``（全局单例）接口兼容，便于在运行时注入
    「一次运行专属」的工具集合而不污染全局状态。
    """

    def __init__(self, tools: Optional[Sequence[Any]] = None) -> None:
        self._tools: Dict[str, Any] = {}
        for tool in tools or []:
            self.register(tool)

    def register(self, tool: Any) -> "SimpleToolRegistry":
        """注册工具，返回自身以便链式调用。"""
        self._tools[tool.name] = tool
        return self

    def get_schemas(self) -> List[Dict[str, Any]]:
        """返回全部工具 schema。"""
        return [tool.to_schema() for tool in self._tools.values()]

    def get_tool(self, name: str) -> Optional[Any]:
        """按名取工具。"""
        return self._tools.get(name)

    def execute_tool(self, name: str, **kwargs: Any) -> Any:
        """执行工具。"""
        tool = self._tools.get(name)
        if tool is None:
            raise KeyError(f"工具不存在: {name}")
        started = time.perf_counter()
        status = "success"
        try:
            if hasattr(tool, "validate_parameters"):
                kwargs = tool.validate_parameters(**kwargs)
            return tool.execute(**kwargs)
        except Exception:
            status = "error"
            raise
        finally:
            track_tool_call(name, status, time.perf_counter() - started)


class ToolExecutor:
    """运行时工具执行器。

    Args:
        registry: 具备 ``get_schemas()`` / ``execute_tool(name, **kwargs)`` 的对象；
            默认使用项目全局 ``ToolRegistry``。
        allow: 白名单（仅这些工具可见、可执行）；``None`` 表示不限制。
        deny: 黑名单，优先级高于 ``allow``。
        max_output_chars: 单次工具输出的最大保留字符数。
    """

    def __init__(
        self,
        registry: Optional[Any] = None,
        *,
        allow: Optional[Sequence[str]] = None,
        deny: Optional[Sequence[str]] = None,
        max_output_chars: int = 8000,
    ) -> None:
        self._registry = registry
        self.allow = set(allow) if allow is not None else None
        self.deny = set(deny or [])
        self.max_output_chars = max_output_chars

    # ---- 注册表访问 ----
    @property
    def registry(self) -> Any:
        """惰性解析注册表，避免在导入期初始化全局单例。"""
        if self._registry is None:
            from ..tools.base import ToolRegistry

            self._registry = ToolRegistry()
        return self._registry

    def _visible(self, name: str) -> bool:
        if name in self.deny:
            return False
        if self.allow is not None and name not in self.allow:
            return False
        return True

    def specs(self) -> List[ToolSpec]:
        """返回可见工具的规格列表。"""
        specs: List[ToolSpec] = []
        for schema in self.registry.get_schemas():
            spec = ToolSpec.from_openai(schema)
            if spec.name and self._visible(spec.name):
                specs.append(spec)
        return specs

    def openai_schemas(self) -> List[Dict[str, Any]]:
        """返回可见工具的 OpenAI schema（供模型绑定）。"""
        return [spec.to_openai() for spec in self.specs()]

    def tool_names(self) -> List[str]:
        """返回可见工具名。"""
        return [spec.name for spec in self.specs()]

    # ---- 派生 ----
    def derive(
        self,
        *,
        allow: Optional[Sequence[str]] = None,
        deny: Optional[Sequence[str]] = None,
        max_output_chars: Optional[int] = None,
    ) -> "ToolExecutor":
        """派生一个新的执行器，复用同一注册表但可覆盖访问控制。

        用于「按请求收窄工具范围」而无需重新解析全局注册表。
        """
        return ToolExecutor(
            self._registry,
            allow=allow if allow is not None else self.allow,
            deny=deny if deny is not None else self.deny,
            max_output_chars=max_output_chars if max_output_chars is not None else self.max_output_chars,
        )

    # ---- 执行 ----
    def execute(self, name: str, arguments: Optional[Mapping[str, Any]] = None, call_id: str = "") -> ToolResult:
        """同步执行工具，任何异常都收敛为 ``ToolResult(ok=False)``。"""
        arguments = dict(arguments or {})
        started = time.time()

        if not self._visible(name):
            return ToolResult(
                name=name,
                call_id=call_id,
                ok=False,
                error=f"工具 {name} 不在本次运行的可达范围内",
                arguments=arguments,
                duration_ms=round((time.time() - started) * 1000, 3),
            )

        try:
            raw = self.registry.execute_tool(name, **arguments)
            output = raw if isinstance(raw, str) else _stringify(raw)
            truncated = len(output) > self.max_output_chars
            if truncated:
                output = output[: self.max_output_chars] + f"\n…（输出已截断，共 {len(output)} 字符）"
            return ToolResult(
                name=name,
                call_id=call_id,
                ok=True,
                output=output,
                arguments=arguments,
                duration_ms=round((time.time() - started) * 1000, 3),
                truncated=truncated,
            )
        except Exception as exc:  # noqa: BLE001 - 工具失败必须被收敛
            logger.warning(f"工具 {name} 执行失败: {exc}")
            return ToolResult(
                name=name,
                call_id=call_id,
                ok=False,
                error=str(exc),
                arguments=arguments,
                duration_ms=round((time.time() - started) * 1000, 3),
            )

    async def aexecute(self, name: str, arguments: Optional[Mapping[str, Any]] = None, call_id: str = "") -> ToolResult:
        """异步执行：同步工具放入线程池，避免阻塞事件循环。"""
        return await asyncio.to_thread(self.execute, name, arguments, call_id)


def _stringify(value: Any) -> str:
    """把任意工具返回值转成文本。"""
    import json

    if value is None:
        return ""
    if isinstance(value, (dict, list, tuple)):
        try:
            return json.dumps(value, ensure_ascii=False)
        except (TypeError, ValueError):
            return str(value)
    return str(value)
