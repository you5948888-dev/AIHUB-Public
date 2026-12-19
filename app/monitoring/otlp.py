"""OTLP 导出模块（第 95 轮，E4 可观测性上探）。

把本仓「自研内存 trace」（``app/runtime/tracing.py::Trace``）编码成 **OTLP/JSON**
（OpenTelemetry Protocol —— protobuf 的 JSON 映射），可被 Jaeger / OTel Collector
直接摄取；**不引 opentelemetry-sdk**（理由见 ``.iteration-refinement/decisions.md`` D09）。

三条设计约束：

1. **同源**：输入就是 ``Trace.to_dict()`` 的形状，不另造一份口径；
2. **纯函数**：``to_otlp()`` 给定输入必得同一输出 —— 可守卫、可变异，且**不起 collector**；
3. **「没量成 ≠ 被测对象有毛病」**：``export_trace()`` 在未配置 collector 或推送失败时
   返回 ``{"exported": False, "reason": ...}``，**绝不抛错**。

用法::

    from app.monitoring.otlp import to_otlp, export_trace

    payload = to_otlp(record.trace or {}, service_name="aihub")   # OTLP/JSON
    result = export_trace(record.trace or {})                     # 未配置 endpoint 时 no-op
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import urllib.request
from typing import Any, Dict, List, Mapping, Optional

__all__ = [
    "OTLP_ENDPOINT_ENV",
    "OTLP_TRACES_ENDPOINT_ENV",
    "NO_ENDPOINT_REASON",
    "SCOPE_NAME",
    "to_otlp",
    "validate_otlp",
    "endpoint_from_env",
    "traces_url",
    "export_trace",
]

#: OTLP/HTTP 下 trace 的接收路径（拼在 endpoint 之后）。
TRACES_PATH = "/v1/traces"

#: InstrumentationScope 名 —— 标识「谁产生了这批 span」。不写版本号：
#: 版本一旦抄一份就会与真值分叉（第 60 轮那条「声明与事实对不上」），索性不声明。
SCOPE_NAME = "aihub.runtime"

#: 标准环境变量：优先 traces 专属，其次回落通用 endpoint。
OTLP_TRACES_ENDPOINT_ENV = "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"
OTLP_ENDPOINT_ENV = "OTEL_EXPORTER_OTLP_ENDPOINT"

#: 未配置 collector 时的说明 —— 这**是一个 no-op，不是错误**。
NO_ENDPOINT_REASON = (
    "未配置 OTLP endpoint（设置环境变量 "
    f"{OTLP_TRACES_ENDPOINT_ENV} 或 {OTLP_ENDPOINT_ENV}）"
)

# OTLP 枚举码（与 proto 定义逐字一致；JSON 里用整数表示）。
SPAN_KIND_INTERNAL = 1
STATUS_CODE_UNSET = 0
STATUS_CODE_OK = 1
STATUS_CODE_ERROR = 2

#: 小写十六进制串（OTLP 的 id 规定为小写 hex）。
_HEX_RE = re.compile(r"^[0-9a-f]+$")


def _otlp_is_hex(value: Any, length: int) -> bool:
    """是不是**恰好 length 位**的小写十六进制串。"""
    return isinstance(value, str) and len(value) == length and bool(_HEX_RE.match(value))


# ---------------------------------------------------------------------------
# 取值编码
# ---------------------------------------------------------------------------

def _otlp_nanos(seconds: Any) -> int:
    """浮点秒 → 整数纳秒（取不到值当 0，不抛错）。"""
    try:
        return int(round(float(seconds) * 1_000_000_000))
    except (TypeError, ValueError):
        return 0


def _otlp_attr_value(value: Any) -> Dict[str, Any]:
    """把 Python 值包成 OTLP 的 AnyValue（**单值** typed wrapper）。

    OTLP JSON 规定 int64 以**字符串**承载；其余按 JSON 原生类型。
    复杂对象（list/dict）无法映射到单值 → 退化为 JSON 字符串，
    而不是**静默丢字段**（第 45/46 轮：少写一个字段不许无声）。
    """
    if isinstance(value, bool):  # bool 要在 int 之前判（bool 是 int 子类）
        return {"boolValue": value}
    if isinstance(value, int):
        return {"intValue": str(value)}
    if isinstance(value, float):
        return {"doubleValue": float(value)}
    if isinstance(value, str):
        return {"stringValue": value}
    try:
        text = json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        text = str(value)
    return {"stringValue": text}


def _otlp_attributes(mapping: Any) -> List[Dict[str, Any]]:
    """dict → OTLP 的 ``KeyValue`` 列表（保持插入序 → 输出确定）。"""
    if not isinstance(mapping, Mapping):
        return []
    return [
        {"key": str(key), "value": _otlp_attr_value(value)}
        for key, value in mapping.items()
    ]


# ---------------------------------------------------------------------------
# id 归一化（确定性派生）
# ---------------------------------------------------------------------------

def _otlp_trace_id(run_id: Any) -> str:
    """32 位小写 hex 的 OTLP traceId。

    ``run_id`` 形如 ``run_<uuid4().hex[:12]>`` —— 含非十六进制字符，不能直接当 id。
    已是 32-hex 则原样；否则用 sha256 **确定性派生**（可复现、可断言）。
    """
    text = str(run_id or "")
    if _otlp_is_hex(text, 32):
        return text.lower()
    return hashlib.sha256((text or "trace").encode("utf-8")).hexdigest()[:32]


def _otlp_span_id(raw: Any, index: int = 0) -> str:
    """16 位小写 hex 的 OTLP spanId。

    ``Span.span_id`` 是 ``uuid4().hex[:12]``（12 hex）——OTLP 要 16 hex，
    **左侧补 4 个 0**（补零保唯一，且与原 id 一一对应，父子链才算得准）。
    已 16-hex 原样；其余形态按 sha256 取 16。``index`` 仅用于「连原 id 都没有」
    的兜底，避免同一文件里两枚匿名 span 撞成同一个 id。
    """
    text = str(raw or "").strip()
    if _otlp_is_hex(text, 16):
        return text.lower()
    if _otlp_is_hex(text, 12):
        return "0" * 4 + text.lower()
    seed = text if text else f"anon#{index}"
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------------------
# 编码
# ---------------------------------------------------------------------------

def _otlp_event(event: Mapping[str, Any]) -> Dict[str, Any]:
    """一个 span 事件 → OTLP span ``Event``。``name``/``ts`` 之外的键当属性。"""
    out: Dict[str, Any] = {"name": str(event.get("name") or "event")}
    ts = event.get("ts")
    if ts is not None:
        out["timeUnixNano"] = str(_otlp_nanos(ts))
    payload = {k: v for k, v in event.items() if k not in ("name", "ts")}
    if payload:
        out["attributes"] = _otlp_attributes(payload)
    return out


def to_otlp(trace: Mapping[str, Any], service_name: str = "aihub") -> Dict[str, Any]:
    """把一棵 ``Trace.to_dict()`` 编码成 OTLP ``ExportTraceServiceRequest``。"""
    trace = trace or {}
    spans = list(trace.get("spans") or [])
    # raw span_id → OTLP span_id 的映射：父子链必须走同一份映射，否则对不上。
    span_ids = {
        span.get("span_id"): _otlp_span_id(span.get("span_id"), index)
        for index, span in enumerate(spans)
    }
    trace_id = _otlp_trace_id(trace.get("run_id"))

    otlp_spans: List[Dict[str, Any]] = []
    for index, span in enumerate(spans):
        span_id = span_ids.get(span.get("span_id")) or _otlp_span_id(span.get("span_id"), index)
        raw_start = span.get("start_ts")
        if raw_start is None:
            raw_start = trace.get("started_at")
        start = _otlp_nanos(raw_start)
        raw_end = span.get("end_ts")
        end = _otlp_nanos(raw_end) if raw_end is not None else start
        status = str(span.get("status") or "").lower()

        record: Dict[str, Any] = {
            "traceId": trace_id,
            "spanId": span_id,
            "name": str(span.get("name") or "span"),
            "kind": SPAN_KIND_INTERNAL,
            "startTimeUnixNano": str(start),
            "endTimeUnixNano": str(end),
            "attributes": _otlp_attributes(span.get("attributes")),
            "status": {
                "code": STATUS_CODE_ERROR if status in ("error", "failed") else STATUS_CODE_OK
            },
        }
        parent = span.get("parent_id")
        if parent:
            record["parentSpanId"] = span_ids.get(parent) or _otlp_span_id(parent)
        events = span.get("events") or []
        if events:
            record["events"] = [_otlp_event(event) for event in events]
        otlp_spans.append(record)

    return {
        "resourceSpans": [
            {
                "resource": {
                    "attributes": _otlp_attributes(
                        {"service.name": service_name, "telemetry.sdk.name": SCOPE_NAME}
                    )
                },
                "scopeSpans": [
                    {"scope": {"name": SCOPE_NAME}, "spans": otlp_spans}
                ],
            }
        ]
    }


# ---------------------------------------------------------------------------
# 合规性校验（把 OTLP 要求写成可断言判据）
# ---------------------------------------------------------------------------

def _otlp_span_problems(span: Any) -> List[str]:
    """单个 span 的合规问题清单（空 = 合规）。"""
    problems: List[str] = []
    if not isinstance(span, dict):
        return ["span 不是对象"]
    if not _otlp_is_hex(span.get("traceId"), 32):
        problems.append(f"traceId 不是 32 位小写 hex：{span.get('traceId')!r}")
    if not _otlp_is_hex(span.get("spanId"), 16):
        problems.append(f"spanId 不是 16 位小写 hex：{span.get('spanId')!r}")
    parent = span.get("parentSpanId")
    if parent is not None and not _otlp_is_hex(parent, 16):
        problems.append(f"parentSpanId 不是 16 位小写 hex：{parent!r}")
    if not span.get("name"):
        problems.append("span 缺 name")
    for field in ("startTimeUnixNano", "endTimeUnixNano"):
        try:
            int(span.get(field))
        except (TypeError, ValueError):
            problems.append(f"{field} 不是纳秒整数：{span.get(field)!r}")
    code = (span.get("status") or {}).get("code")
    if code not in (STATUS_CODE_UNSET, STATUS_CODE_OK, STATUS_CODE_ERROR):
        problems.append(f"status.code 非法：{code!r}")
    for attr in span.get("attributes") or []:
        if not isinstance(attr, dict) or not attr.get("key"):
            problems.append(f"属性缺 key：{attr!r}")
            continue
        value = attr.get("value")
        if not isinstance(value, dict) or len(value) != 1:
            problems.append(f"属性 {attr.get('key')!r} 的 value 不是单值包装：{value!r}")
    return problems


def validate_otlp(payload: Any) -> List[str]:
    """把 OTLP 载荷的合规性写成**可断言的判据**；返回问题列表（空 = 合规）。

    校验的是「Jaeger / OTel Collector 能不能读」的那些硬要求：
    resourceSpans 非空、resource 带 ``service.name``、traceId 32-hex、
    spanId 16-hex、parentSpanId 16-hex、时间戳为纳秒整数、status.code 合法、
    属性为单值 typed key/value。
    """
    problems: List[str] = []
    if not isinstance(payload, dict):
        return ["载荷不是对象"]
    resource_spans = payload.get("resourceSpans")
    if not isinstance(resource_spans, list) or not resource_spans:
        return ["resourceSpans 缺失或为空"]

    for resource_span in resource_spans:
        if not isinstance(resource_span, dict):
            problems.append("resourceSpans 元素不是对象")
            continue
        resource = resource_span.get("resource") or {}
        keys = {
            attr.get("key")
            for attr in (resource.get("attributes") or [])
            if isinstance(attr, dict)
        }
        if "service.name" not in keys:
            problems.append("resource 属性缺 service.name")

        scope_spans = resource_span.get("scopeSpans")
        if not isinstance(scope_spans, list) or not scope_spans:
            problems.append("scopeSpans 缺失或为空")
            continue
        for scope_span in scope_spans:
            spans = (scope_span or {}).get("spans")
            if not isinstance(spans, list):
                problems.append("scopeSpans.spans 不是列表")
                continue
            for span in spans:
                problems.extend(_otlp_span_problems(span))
    return problems


# ---------------------------------------------------------------------------
# 推送（可选；未配置 collector 时 no-op）
# ---------------------------------------------------------------------------

def endpoint_from_env(environ: Optional[Mapping[str, str]] = None) -> Optional[str]:
    """从环境取 OTLP endpoint：优先 traces 专属，其次通用；都没有则 None。"""
    env = os.environ if environ is None else environ
    for key in (OTLP_TRACES_ENDPOINT_ENV, OTLP_ENDPOINT_ENV):
        value = str(env.get(key) or "").strip()
        if value:
            return value
    return None


def traces_url(endpoint: str) -> str:
    """把 endpoint 补成 trace 收取 URL（已含 ``/v1/traces`` 则不重复拼）。"""
    base = str(endpoint or "").rstrip("/")
    if base.endswith(TRACES_PATH):
        return base
    return base + TRACES_PATH


def _otlp_span_count(payload: Mapping[str, Any]) -> int:
    """载荷里的 span 总数（用于回执与非空性披露）。"""
    total = 0
    for resource_span in (payload or {}).get("resourceSpans") or []:
        for scope_span in (resource_span or {}).get("scopeSpans") or []:
            total += len((scope_span or {}).get("spans") or [])
    return total


def export_trace(
    trace: Mapping[str, Any],
    endpoint: Optional[str] = None,
    service_name: str = "aihub",
    timeout: float = 5.0,
    environ: Optional[Mapping[str, str]] = None,
) -> Dict[str, Any]:
    """把一棵 trace 推给 OTLP collector；**未配置 endpoint 或推送失败都不抛错**。

    回执统一为 ``{"exported": bool, "span_count": int, ...}``：
    * 未配置 collector → ``exported=False`` + ``reason``（**这是 no-op，不是错误**）；
    * 推送成功 → ``exported=True`` + ``endpoint`` / ``status``；
    * 推送失败（连不上 / 超时 / 5xx）→ ``exported=False`` + ``endpoint`` + ``reason``。
    把「没配置」和「推不出去」都记成第三态（不是异常），调用方按回执决定下一步。
    """
    payload = to_otlp(trace, service_name=service_name)
    span_count = _otlp_span_count(payload)
    target = endpoint if endpoint is not None else endpoint_from_env(environ)
    if not target:
        return {"exported": False, "reason": NO_ENDPOINT_REASON, "span_count": span_count}

    problems = validate_otlp(payload)
    if problems:
        return {
            "exported": False,
            "reason": "OTLP 载荷不合规：" + "；".join(problems[:3]),
            "span_count": span_count,
            "validation_errors": problems,
        }

    url = traces_url(target)
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url, data=body, headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = int(getattr(response, "status", 200))
    except Exception as exc:  # noqa: BLE001 —— 推不出去是环境问题，不抛给调用方
        return {
            "exported": False,
            "endpoint": url,
            "reason": f"推送失败：{exc!r}",
            "span_count": span_count,
        }
    return {
        "exported": 200 <= status < 300,
        "endpoint": url,
        "status": status,
        "span_count": span_count,
    }
