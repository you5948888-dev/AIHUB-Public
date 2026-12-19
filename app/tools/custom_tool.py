"""自定义工具的执行适配器。

把数据库里的**配置**变成运行时能调用的工具（``to_schema`` / ``execute``），
与内置工具接口一致，可直接放进 ``SimpleToolRegistry``。

安全边界：只做「按配置发 HTTP 请求」与「按模板替换文本」两件事，
不执行任何用户提交的代码。
"""

import json
import re
from typing import Any, Dict, List, Optional

from ..core import get_logger

logger = get_logger("tools.custom")

# {{变量}} 占位符
_VAR = re.compile(r"\{\{\s*([^}]+?)\s*\}\}")

# 允许的请求方法
_ALLOWED_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE"}

# 响应体截断长度：模型上下文有限，整页塞进去没意义
_MAX_RESPONSE_CHARS = 4000


def _render(template: str, values: Dict[str, Any]) -> str:
    """把 ``{{name}}`` 替换成参数值；未提供的保留原样，便于察觉遗漏。"""

    def _sub(match: "re.Match") -> str:
        key = match.group(1).strip()
        val = values.get(key)
        return str(val) if val not in (None, "") else match.group(0)

    return _VAR.sub(_sub, template or "")


class CustomToolAdapter:
    """自定义工具适配器。

    入参是 ``CustomTool.to_dict()`` 的结果，不持有 session——
    执行时每次重新读取配置，改了立即生效。
    """

    def __init__(self, data: Dict[str, Any]) -> None:
        self._data = data or {}
        self.name = self._data.get("name") or ""
        self.description = self._data.get("description") or ""

    @property
    def parameters(self) -> List[dict]:
        params = self._data.get("parameters")
        return params if isinstance(params, list) else []

    def to_schema(self) -> Dict[str, Any]:
        """生成 Function Calling 定义。"""
        props = {}
        required = []
        for p in self.parameters:
            name = p.get("name")
            if not name:
                continue
            props[name] = {
                "type": p.get("type") or "string",
                "description": p.get("description") or "",
            }
            if p.get("required"):
                required.append(name)
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": {"type": "object", "properties": props, "required": required},
            },
        }

    def validate_parameters(self, **kwargs: Any) -> Dict[str, Any]:
        """按定义校验：必填缺失直接报错，可选缺省补默认值。"""
        out: Dict[str, Any] = {}
        for p in self.parameters:
            name = p.get("name")
            if not name:
                continue
            if name in kwargs and kwargs[name] not in (None, ""):
                out[name] = kwargs[name]
            elif p.get("required"):
                raise ValueError(f"缺少必需参数: {name}")
            elif p.get("default") not in (None, ""):
                out[name] = p["default"]
        return out

    def execute(self, **kwargs: Any) -> Any:
        """按类型执行。"""
        tool_type = self._data.get("tool_type") or "http"
        config = self._data.get("config") or {}
        try:
            if tool_type == "template":
                return self._run_template(config, kwargs)
            return self._run_http(config, kwargs)
        except ValueError as exc:
            return {"error": str(exc), "tool": self.name, "reason": "bad_config"}
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"自定义工具 {self.name} 执行失败: {exc}")
            return {"error": f"{type(exc).__name__}: {exc}", "tool": self.name, "reason": "failed"}

    # ---- 模板工具 ----

    def _run_template(self, config: Dict[str, Any], values: Dict[str, Any]) -> Dict[str, Any]:
        template = config.get("template") or ""
        if not template:
            raise ValueError("模板工具缺少 template 配置")
        return {"result": _render(template, values)}

    # ---- HTTP 工具 ----

    def _run_http(self, config: Dict[str, Any], values: Dict[str, Any]) -> Dict[str, Any]:
        import httpx

        raw_url = (config.get("url") or "").strip()
        if not raw_url:
            raise ValueError("HTTP 工具缺少 url 配置")

        url = _render(raw_url, values)
        if not url.startswith(("http://", "https://")):
            raise ValueError("url 必须以 http:// 或 https:// 开头")

        method = (config.get("method") or "GET").upper()
        if method not in _ALLOWED_METHODS:
            raise ValueError(f"不支持的请求方法: {method}")

        headers = {k: _render(str(v), values) for k, v in (config.get("headers") or {}).items()}
        timeout = float(config.get("timeout") or 15)

        body_template = config.get("body_template") or ""
        payload = None
        if body_template:
            rendered = _render(body_template, values)
            try:
                payload = json.loads(rendered)
            except (ValueError, TypeError):
                # 不是合法 JSON 就按纯文本发
                payload = rendered

        request_kwargs: Dict[str, Any] = {"headers": headers}
        if method in ("POST", "PUT", "PATCH") and payload is not None:
            request_kwargs["json"] = payload

        resp = httpx.request(method, url, timeout=timeout, **request_kwargs)

        text = resp.text or ""
        result: Dict[str, Any] = {
            "status": resp.status_code,
            "url": url,
        }
        # 尝试解析 JSON，失败则给文本
        try:
            result["data"] = resp.json()
        except (ValueError, TypeError):
            result["content"] = text[:_MAX_RESPONSE_CHARS]
            result["truncated"] = len(text) > _MAX_RESPONSE_CHARS

        if resp.status_code >= 400:
            result["error"] = f"HTTP {resp.status_code}"
        return result


def load_custom_tools(names: Optional[List[str]] = None) -> List[CustomToolAdapter]:
    """从数据库读取已启用的自定义工具。

    Args:
        names: 指定工具名；为空则返回全部已启用的
    """
    from ..core.database import DatabaseFactory
    from ..models import CustomTool

    try:
        with DatabaseFactory.session_scope() as session:
            query = session.query(CustomTool).filter(CustomTool.enabled == 1)
            if names:
                query = query.filter(CustomTool.name.in_(names))
            rows = query.all()
            return [CustomToolAdapter(r.to_dict()) for r in rows]
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"读取自定义工具失败（跳过该路）: {exc}")
        return []
