"""运行时统一模型接口。

本项目其余部分通过 ``LLMFactory`` 调用模型，但 ``BaseLLM`` 只暴露
``invoke(prompt) -> str``，无法表达「工具调用」与「流式增量」。运行时需要一个
能完整承载 OpenAI Chat Completions 语义的薄接口，因此在这里定义：

- ``ChatMessage`` / ``ToolCall`` / ``LLMResponse``：与协议一一对应的数据对象；
- ``ChatModel``：运行时依赖的唯一模型协议（结构化，便于替换与测试）；
- ``OpenAICompatibleChatModel``：基于 httpx 的第一方实现，直接对接
  ``provider_settings.text_settings()`` 解析出的 base/key/model，
  支持工具调用与流式增量，不依赖 langchain 内部实现；
- ``ScriptedChatModel``：测试用的确定性脚本模型，零网络依赖。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Optional, Protocol, Sequence, runtime_checkable

from ..core import describe_exception, get_logger, model_timeout, upstream_failure
from ..monitoring.prometheus import track_llm_call
from .errors import ModelInvocationError
from .tracing import TokenUsage

logger = get_logger(__name__)

__all__ = [
    "ChatMessage",
    "ToolCall",
    "LLMResponse",
    "ChatModel",
    "OpenAICompatibleChatModel",
    "ScriptedChatModel",
]

DeltaCallback = Callable[[str], Optional[Awaitable[None]]]


# --------------------------------------------------------------------------- #
# 数据对象
# --------------------------------------------------------------------------- #
@dataclass
class ToolCall:
    """模型请求的一次工具调用。"""

    name: str
    arguments: Dict[str, Any] = field(default_factory=dict)
    id: str = ""
    raw_arguments: str = ""

    def to_openai(self) -> Dict[str, Any]:
        """转换为 OpenAI 协议的 tool_call 结构。"""
        return {
            "id": self.id or f"call_{self.name}",
            "type": "function",
            "function": {
                "name": self.name,
                "arguments": self.raw_arguments or json.dumps(self.arguments, ensure_ascii=False),
            },
        }

    @classmethod
    def from_openai(cls, payload: Dict[str, Any]) -> "ToolCall":
        """从 OpenAI 协议的 tool_call 结构解析，参数非法时降级为空字典。"""
        function = payload.get("function") or {}
        raw = function.get("arguments") or "{}"
        try:
            arguments = json.loads(raw) if isinstance(raw, str) else dict(raw or {})
        except (json.JSONDecodeError, TypeError, ValueError):
            arguments = {}
        if not isinstance(arguments, dict):
            arguments = {"value": arguments}
        return cls(
            name=function.get("name", ""),
            arguments=arguments,
            id=payload.get("id", ""),
            raw_arguments=raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False),
        )


@dataclass
class ChatMessage:
    """一条对话消息（覆盖 system / user / assistant / tool 四种角色）。"""

    role: str
    content: str = ""
    name: Optional[str] = None
    tool_calls: List[ToolCall] = field(default_factory=list)
    tool_call_id: Optional[str] = None

    def to_openai(self) -> Dict[str, Any]:
        """转换为 OpenAI 协议消息。"""
        message: Dict[str, Any] = {"role": self.role, "content": self.content}
        if self.name:
            message["name"] = self.name
        if self.tool_calls:
            message["tool_calls"] = [c.to_openai() for c in self.tool_calls]
        if self.tool_call_id:
            message["tool_call_id"] = self.tool_call_id
        return message

    def to_dict(self) -> Dict[str, Any]:
        """转换为可序列化字典（用于检查点与轨迹导出）。"""
        data: Dict[str, Any] = {"role": self.role, "content": self.content}
        if self.name:
            data["name"] = self.name
        if self.tool_calls:
            data["tool_calls"] = [{"id": c.id, "name": c.name, "arguments": c.arguments} for c in self.tool_calls]
        if self.tool_call_id:
            data["tool_call_id"] = self.tool_call_id
        return data

    @classmethod
    def from_dict(cls, payload: Dict[str, Any]) -> "ChatMessage":
        """从检查点字典恢复。"""
        tool_calls = [
            ToolCall(name=c.get("name", ""), arguments=c.get("arguments", {}), id=c.get("id", ""))
            for c in payload.get("tool_calls", []) or []
        ]
        return cls(
            role=payload.get("role", "user"),
            content=payload.get("content", "") or "",
            name=payload.get("name"),
            tool_calls=tool_calls,
            tool_call_id=payload.get("tool_call_id"),
        )


@dataclass
class LLMResponse:
    """模型响应。"""

    content: str = ""
    tool_calls: List[ToolCall] = field(default_factory=list)
    usage: TokenUsage = field(default_factory=TokenUsage)
    model: str = ""
    finish_reason: str = ""
    raw: Dict[str, Any] = field(default_factory=dict)

    @property
    def has_tool_calls(self) -> bool:
        """是否请求了工具调用。"""
        return bool(self.tool_calls)


# --------------------------------------------------------------------------- #
# 协议
# --------------------------------------------------------------------------- #
@runtime_checkable
class ChatModel(Protocol):
    """运行时依赖的模型协议。"""

    model_name: str

    async def acomplete(
        self,
        messages: Sequence[ChatMessage],
        tools: Optional[List[Dict[str, Any]]] = None,
        *,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        on_delta: Optional[DeltaCallback] = None,
    ) -> LLMResponse:
        """完成一次对话；``on_delta`` 非空时逐段回调增量文本。"""
        ...  # pragma: no cover


# --------------------------------------------------------------------------- #
# 第一方 OpenAI 兼容实现
# --------------------------------------------------------------------------- #
class OpenAICompatibleChatModel:
    """基于 httpx 的 OpenAI 兼容 Chat 客户端。

    只依赖 ``POST {base}/v1/chat/completions`` 这一条协议，因此公司内网、
    DashScope 兼容模式、DeepSeek、OpenAI 均可直接复用。
    """

    def __init__(
        self,
        base: str,
        model: str,
        api_key: str = "",
        *,
        timeout: Any = None,
        provider: str = "",
        transport: Any = None,
    ) -> None:
        if not base:
            raise ModelInvocationError("模型 base URL 未配置")
        self.base = base.rstrip("/")
        self.model_name = model
        self.api_key = api_key
        # 仍接受标量（测试里常用），但默认走**分阶段**超时：
        # 「连不上」要尽快失败，「长推理」才值得等——两者量级差一个数量级。
        self.timeout = timeout if timeout is not None else model_timeout(120.0)
        self.provider = provider
        # 供测试注入 httpx.MockTransport；生产环境保持 None 走默认传输
        self.transport = transport
        self.logger = get_logger("runtime.llm.openai_compatible")

    @classmethod
    def from_settings(cls, settings: Optional[Dict[str, str]] = None) -> "OpenAICompatibleChatModel":
        """依据 ``provider_settings.text_settings()`` 构造。"""
        from ..core.provider_settings import text_settings

        settings = settings or text_settings()
        if not settings.get("available"):
            raise ModelInvocationError(
                f"提供商 {settings.get('provider')} 未完成配置（缺少 base 或 key）",
                details={"provider": settings.get("provider")},
            )
        return cls(
            base=settings["base"],
            model=settings["model"],
            api_key=settings.get("key", ""),
            provider=settings.get("provider", ""),
        )

    # ---- 内部 ----
    def _breaker(self) -> Any:
        """按「provider:model」取进程内熔断器；``llm.circuit_breaker.enabled`` 为假时返回 None。

        为什么要接在这里（第 129 轮）：``app/enterprise/circuit_breaker.py``
        原先只有企业管理页的「查看 / 重置」两个接口读它，全仓**没有一处调用方**，
        所以页面永远是空的、熔断也从未发生过。模型调用是唯一真正会「连续失败、
        越重试越糟」的外呼路径，把熔断放在这里才是它该在的位置。

        粒度是 **provider + model**：同一模型换个 provider 是另一条上游，
        不该被彼此的故障牵连；粒度到请求或到全局都会失真。

        熔断器住在进程内存（与限流一致），多副本各断各的；
        ``get_or_create`` 首次创建后沿用同一实例，配置改动需重启进程生效。
        """
        from ..core import get_config

        block = (get_config("llm", {}) or {}).get("circuit_breaker") or {}
        if not block.get("enabled", True):
            return None

        from ..enterprise.circuit_breaker import CircuitBreakerConfig, circuit_manager

        name = f"llm:{self.provider or 'default'}:{self.model_name}"
        return circuit_manager.get_or_create(
            name,
            CircuitBreakerConfig(
                failure_threshold=int(block.get("failure_threshold", 5)),
                success_threshold=int(block.get("success_threshold", 2)),
                timeout=float(block.get("timeout_seconds", 60)),
                half_open_max_calls=int(block.get("half_open_max_calls", 3)),
            ),
        )

    def _endpoint(self) -> str:
        return f"{self.base}/v1/chat/completions"

    def _headers(self) -> Dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def _payload(
        self,
        messages: Sequence[ChatMessage],
        tools: Optional[List[Dict[str, Any]]],
        stream: bool,
        temperature: Optional[float],
        max_tokens: Optional[int],
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "model": self.model_name,
            "messages": [m.to_openai() for m in messages],
            "stream": stream,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        if temperature is not None:
            payload["temperature"] = temperature
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        if stream:
            # 让服务端在流末尾附带 usage（DashScope / OpenAI 均支持该开关）
            payload["stream_options"] = {"include_usage": True}
        return payload

    async def acomplete(
        self,
        messages: Sequence[ChatMessage],
        tools: Optional[List[Dict[str, Any]]] = None,
        *,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        on_delta: Optional[DeltaCallback] = None,
    ) -> LLMResponse:
        """发起一次补全；带 ``on_delta`` 时走流式并逐段回调。"""
        import httpx

        from ..enterprise.circuit_breaker import CircuitBreakerOpenError

        stream = on_delta is not None
        payload = self._payload(messages, tools, stream, temperature, max_tokens)
        started = time.perf_counter()

        breaker = self._breaker()
        if breaker is not None:
            try:
                breaker.before_call()
            except CircuitBreakerOpenError as exc:
                wait = max(0.0, breaker.last_failure_time + breaker.config.timeout - time.time())
                raise ModelInvocationError(
                    f"模型 {self.provider or 'default'}/{self.model_name} 连续失败已熔断，"
                    f"约 {wait:.0f} 秒后自动半开重试",
                    details={"provider": self.provider, "model": self.model_name, "circuit": breaker.name},
                ) from exc

        # ``ok`` / ``counts_as_failure`` 决定 finally 里记成功还是失败。
        # 4xx（鉴权错、请求体错）**不记失败**：重试同样会错，越熔断越晦涩；
        # 5xx / 429 / 传输异常 / 坏 JSON / 缺字段才是「上游现在不行」。
        ok = False
        counts_as_failure = False
        try:
            async with httpx.AsyncClient(timeout=self.timeout, transport=self.transport) as client:
                if not stream:
                    response = await client.post(self._endpoint(), json=payload, headers=self._headers())
                    response.raise_for_status()
                    result = self._parse_response(response.json())
                else:
                    result = await self._consume_stream(client, payload, on_delta)
            ok = True
            return result
        except httpx.HTTPStatusError as exc:
            # 流式响应在 raise_for_status 时 body 尚未读取，
            # 直接访问 .text 会抛 ResponseNotRead 而掩盖真实错误，
            # 因此这里先尝试把 body 读出来，失败则退化为空串。
            body = await self._safe_error_body(exc)
            status = exc.response.status_code if exc.response is not None else None
            counts_as_failure = status is None or status >= 500 or status == 429
            raise ModelInvocationError(
                upstream_failure(status, body, url=self._endpoint()),
                details={"provider": self.provider, "model": self.model_name, "status": status},
            ) from exc
        except json.JSONDecodeError as exc:
            counts_as_failure = True
            raise ModelInvocationError(
                f"模型返回的内容不是合法 JSON：{exc}",
                details={"provider": self.provider, "model": self.model_name},
            ) from exc
        except httpx.HTTPError as exc:
            counts_as_failure = True
            raise ModelInvocationError(
                describe_exception(exc),
                details={"provider": self.provider, "model": self.model_name},
            ) from exc
        except ModelInvocationError:
            # 例如 200 但响应缺 choices —— 上游「能连上、不能用」
            counts_as_failure = True
            raise
        finally:
            if breaker is not None:
                if ok:
                    breaker.record_success()
                elif counts_as_failure:
                    breaker.record_failure()
            track_llm_call(self.model_name, "chat_stream" if stream else "chat", time.perf_counter() - started)

    @staticmethod
    async def _safe_error_body(exc: Any) -> str:
        """尽力取出错误响应体；流式响应需先 read，任何失败都退化为空串。"""
        response = getattr(exc, "response", None)
        if response is None:
            return ""
        try:
            if getattr(response, "is_stream_consumed", False) is False and hasattr(response, "aread"):
                await response.aread()
            return (response.text or "")[:500]
        except Exception:  # noqa: BLE001 - 诊断信息不可用时不影响主流程；不许吞 Ctrl-C
            return ""

    async def _consume_stream(
        self,
        client: Any,
        payload: Dict[str, Any],
        on_delta: Optional[DeltaCallback],
    ) -> LLMResponse:
        """消费 SSE 流，聚合文本增量与工具调用增量。"""
        content_parts: List[str] = []
        tool_buffer: Dict[int, Dict[str, Any]] = {}
        usage = TokenUsage()
        finish_reason = ""

        async with client.stream("POST", self._endpoint(), json=payload, headers=self._headers()) as response:
            response.raise_for_status()
            async for line in response.aiter_lines():
                if not line or not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if not data or data == "[DONE]":
                    continue
                try:
                    chunk = json.loads(data)
                except json.JSONDecodeError:  # pragma: no cover - 脏流
                    continue

                if chunk.get("usage"):
                    usage = TokenUsage.from_api(chunk["usage"])

                choices = chunk.get("choices") or []
                if not choices:
                    continue
                choice = choices[0]
                finish_reason = choice.get("finish_reason") or finish_reason
                delta = choice.get("delta") or {}

                text = delta.get("content")
                if text:
                    content_parts.append(text)
                    if on_delta is not None:
                        maybe = on_delta(text)
                        if hasattr(maybe, "__await__"):
                            await maybe  # type: ignore[misc]

                for item in delta.get("tool_calls") or []:
                    index = int(item.get("index", 0))
                    slot = tool_buffer.setdefault(index, {"id": "", "name": "", "arguments": ""})
                    if item.get("id"):
                        slot["id"] = item["id"]
                    function = item.get("function") or {}
                    if function.get("name"):
                        slot["name"] = function["name"]
                    if function.get("arguments"):
                        slot["arguments"] += function["arguments"]

        tool_calls = [ToolCall.from_openai({"id": s["id"], "function": s}) for s in tool_buffer.values()]
        return LLMResponse(
            content="".join(content_parts),
            tool_calls=tool_calls,
            usage=usage,
            model=self.model_name,
            finish_reason=finish_reason,
        )

    def _parse_response(self, body: Dict[str, Any]) -> LLMResponse:
        """解析非流式响应。"""
        choices = body.get("choices") or []
        if not choices:
            raise ModelInvocationError("模型响应缺少 choices 字段", details={"body": str(body)[:300]})
        message = choices[0].get("message") or {}
        tool_calls = [ToolCall.from_openai(item) for item in message.get("tool_calls") or []]
        return LLMResponse(
            content=message.get("content") or "",
            tool_calls=tool_calls,
            usage=TokenUsage.from_api(body.get("usage")),
            model=body.get("model", self.model_name),
            finish_reason=choices[0].get("finish_reason", ""),
            raw=body,
        )


# --------------------------------------------------------------------------- #
# 测试用脚本模型
# --------------------------------------------------------------------------- #
class ScriptedChatModel:
    """按预设脚本依次返回响应的确定性模型（测试/演示用）。

    ``script`` 中的每一项可以是：
    - ``str``：当作纯文本回答；
    - ``dict``：``{"content": str, "tool_calls": [{"name","arguments","id"}], "usage": {...}}``。
    脚本耗尽后重复返回最后一项。
    """

    def __init__(self, script: Sequence[Any], model_name: str = "scripted-model") -> None:
        self.script = list(script) or ["（脚本为空）"]
        self.model_name = model_name
        self.calls: List[List[ChatMessage]] = []
        self._cursor = 0

    def _next(self) -> LLMResponse:
        item = self.script[min(self._cursor, len(self.script) - 1)]
        self._cursor += 1
        if isinstance(item, str):
            return LLMResponse(content=item, model=self.model_name, finish_reason="stop")
        tool_calls = [
            ToolCall(name=t.get("name", ""), arguments=t.get("arguments", {}), id=t.get("id", ""))
            for t in item.get("tool_calls", []) or []
        ]
        usage = TokenUsage.from_api(item.get("usage"))
        if usage.total_tokens == 0:
            usage = TokenUsage(prompt_tokens=10, completion_tokens=10, total_tokens=20)
        return LLMResponse(
            content=item.get("content", ""),
            tool_calls=tool_calls,
            usage=usage,
            model=self.model_name,
            finish_reason="tool_calls" if tool_calls else "stop",
        )

    async def acomplete(
        self,
        messages: Sequence[ChatMessage],
        tools: Optional[List[Dict[str, Any]]] = None,
        *,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        on_delta: Optional[DeltaCallback] = None,
    ) -> LLMResponse:
        """返回脚本中的下一条响应，并完整记录入参消息。"""
        started = time.perf_counter()
        try:
            self.calls.append(list(messages))
            response = self._next()
            if on_delta is not None and response.content:
                maybe = on_delta(response.content)
                if hasattr(maybe, "__await__"):
                    await maybe  # type: ignore[misc]
            return response
        finally:
            track_llm_call(
                self.model_name,
                "chat_stream" if on_delta is not None else "chat",
                time.perf_counter() - started,
            )
