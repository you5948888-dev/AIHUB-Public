#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""check_otlp_export.py —— 把「trace 能导出成合规 OTLP」写成一道 CI 门（第 95 轮，E4）。

## 对标取证（见 `.iteration-refinement/benchmark.md` 工程水准 E4）

Langfuse 做「分层 trace + **OTLP** 导出」。本仓此前有 Prometheus 指标与自研内存
trace（`app/runtime/tracing.py`），却**没有 OTLP / Jaeger 导出** —— 追踪数据只进不出。

## 本尺子做什么（裁定 D09：自包含编码器，不引 opentelemetry-sdk）

用**本仓真实**的 `Trace` 造一棵**固定** 3-span 追踪树（root → llm.call / tool.web_search(error)），
经 `to_otlp()` 编码成 OTLP/JSON，逐条判：

1. 固定追踪树被**完整**编码（3 个 span，非空性）；
2. `validate_otlp()` 无问题（Jaeger / collector 读得了的硬要求）；
3. traceId 32-hex / spanId 16-hex 且**互不相同**；
4. 子 span 的 `parentSpanId` **指向父 span** 的 `spanId`（父子链）；
5. 时间戳为纳秒整数且 `end ≥ start > 0`；
6. **未配置 collector → no-op**：`export_trace(..., endpoint="")` 返回
   `exported=False` + `reason`，**不抛错**。

## 为什么确定可复现

`to_otlp()` 是**纯函数**（id 由 sha256 / 补零**确定性派生**），给定 trace 输出逐字相同；
本尺子**不起服务、不连库、不需要密钥、不连 collector** —— 与解释器、机器、网络无关。

## 「没量成」不许与「被测对象有毛病」同形（第 66/78/79/80 轮那条判据的又一次应用）

编码器导入不了（依赖没装 / 环境不对）时**不是**「编码结果不合格」，而是
`mark_no_env()` → 退出码 **4**。故编码器在**函数内**延迟导入，不在模块顶层 import。

用法：
    python scripts/check_otlp_export.py [--self-check]
退出码同共享尺子（0 通过 / 1 有失败 / 2 自检失败 / 3 没量 / 4 无环境 / 5 下限陈旧）。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

#: `scripts/` 不是仓库根 —— 显式把根放进 sys.path（第 39 轮规矩）。
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts._ui_ruler import (  # noqa: E402
    EXIT_NO_ENV,
    EXIT_OK,
    EXIT_SELF_CHECK_FAILED,
    Ruler,
)

#: 本尺子的 record() 条数下限（**先量后设**：`judge()` 恒 6 条）。
MIN_CHECKS = 6

_HEX_RE = re.compile(r"^[0-9a-f]+$")

#: 未配置 collector 时 `export_trace` 必然给出的理由字段名（回执里必须有它）。
_NO_ENDPOINT_KEYS = ("exported", "reason", "span_count")


# ---------------------------------------------------------------------------
# 编码器 / 运行时追踪（延迟导入；不可用即「没量成」）
# ---------------------------------------------------------------------------

def _load_encoder():
    """**延迟**导入本仓编码器与运行时追踪；不可用时返回 ``(None, 理由)``，绝不抛异常。

    与 `_ui_ruler.load_playwright()` 同一形态：若在**模块顶层** import，
    依赖缺失时 ImportError 在导入期抛出 → 退出码 1，与「编码不合格」同形。
    """
    try:
        from app.monitoring.otlp import export_trace, to_otlp, validate_otlp
        from app.runtime.tracing import Trace
    except Exception as exc:  # noqa: BLE001 —— 导入不了一律算「没量成」，不挑异常类型
        return None, f"OTLP 编码器/运行时追踪不可用（{exc!r}）—— 先装依赖：pip install -r requirements.txt"
    return {
        "to_otlp": to_otlp,
        "validate_otlp": validate_otlp,
        "export_trace": export_trace,
        "Trace": Trace,
    }, None


# ---------------------------------------------------------------------------
# 固定追踪树（用真实 Trace，不手搓 dict）
# ---------------------------------------------------------------------------

def _fixture(Trace) -> dict:
    """造一棵**固定** 3-span 追踪树：root → llm.call(ok) / tool.web_search(error)。"""
    trace = Trace(run_id="run_otlp_fixture", model="qwen-plus")
    root = trace.start_span("run")
    child = trace.start_span("llm.call", parent=root, model="qwen-plus")
    child.add_event("prompt_built", tokens=12)
    child.end(status="ok")
    error = trace.start_span("tool.web_search", parent=root)
    error.end(status="error", error="boom")
    root.end(status="ok")
    trace.finish()
    return trace.to_dict()


def _flatten_spans(payload) -> list:
    """把 ``resourceSpans[].scopeSpans[].spans[]`` 摊平成一个列表。"""
    spans: list = []
    for resource_span in (payload or {}).get("resourceSpans") or []:
        for scope_span in (resource_span or {}).get("scopeSpans") or []:
            spans.extend((scope_span or {}).get("spans") or [])
    return spans


# ---------------------------------------------------------------------------
# 判据（纯函数，便于自检与守卫）
# ---------------------------------------------------------------------------

def judge(payload: dict, export_result: dict, problems: list) -> list:
    """把「编码结果 + 导出回执」判成 6 条判据。"""
    spans = _flatten_spans(payload)
    trace_ids = {str(span.get("traceId")) for span in spans}
    span_ids = [str(span.get("spanId")) for span in spans]
    by_name = {span.get("name"): span for span in spans}
    root = by_name.get("run") or {}
    child = by_name.get("llm.call") or {}
    error = by_name.get("tool.web_search") or {}

    ids_ok = (
        len(trace_ids) == 1
        and all(len(t) == 32 and _HEX_RE.match(t) for t in trace_ids)
        and all(len(s) == 16 and _HEX_RE.match(s) for s in span_ids)
        and len(set(span_ids)) == len(span_ids)
    )
    link_ok = (
        "parentSpanId" not in root
        and child.get("parentSpanId") is not None
        and child.get("parentSpanId") == root.get("spanId")
        and error.get("parentSpanId") == root.get("spanId")
    )
    times_ok = all(
        int(span.get("endTimeUnixNano", "0")) >= int(span.get("startTimeUnixNano", "0")) > 0
        for span in spans
    )
    noop_ok = (
        export_result.get("exported") is False
        and bool(str(export_result.get("reason") or ""))
        and all(key in export_result for key in _NO_ENDPOINT_KEYS)
    )

    return [
        (len(spans) == 3, "固定追踪树被完整编码（3 span）", f"{len(spans)} 个 span"),
        (
            not problems,
            "OTLP 结构合规（validate_otlp 无问题）",
            "合规" if not problems else f"{len(problems)} 个问题：{problems[:2]}",
        ),
        (ids_ok, "traceId 32-hex / spanId 16-hex 且互不相同", f"{len(trace_ids)} traceId · {len(span_ids)} spanId"),
        (link_ok, "子 span 的 parentSpanId 指向父 span 的 spanId", "父子链一致" if link_ok else "父子链不一致"),
        (times_ok, "时间戳为纳秒整数且 end ≥ start > 0", "ok" if times_ok else "非法"),
        (
            noop_ok,
            "未配置 collector → no-op（exported=false + reason），不报错",
            str(export_result.get("reason"))[:44],
        ),
    ]


# ---------------------------------------------------------------------------
# 自检：三侧（敏感性 / 特异性 / 非空性）
# ---------------------------------------------------------------------------

def _payload_with_span(**overrides) -> dict:
    """造一份**单 span** 的手工 OTLP 载荷，可覆盖 span 字段（用于自检）。"""
    span = {
        "traceId": "0123456789abcdef0123456789abcdef",
        "spanId": "0123456789abcdef",
        "name": "x",
        "startTimeUnixNano": "1",
        "endTimeUnixNano": "2",
        "attributes": [{"key": "k", "value": {"stringValue": "v"}}],
        "status": {"code": 1},
    }
    span.update(overrides)
    return {
        "resourceSpans": [
            {
                "resource": {
                    "attributes": [{"key": "service.name", "value": {"stringValue": "x"}}]
                },
                "scopeSpans": [{"scope": {"name": "s"}, "spans": [span]}],
            }
        ]
    }


def self_check(validate_otlp) -> list:
    """证明这把尺子有牙。返回问题列表（空 = 通过）。需要真实的 `validate_otlp`。"""
    problems: list = []

    # 特异性：一份合规载荷必须被判「无问题」。
    good = _payload_with_span()
    if validate_otlp(good):
        problems.append(f"特异性失败：合规载荷被判有问题 {validate_otlp(good)}")

    # 敏感性：逐项破坏，每一项都必须被抓。
    cases = [
        ("traceId 太短", _payload_with_span(traceId="0123456789ab")),
        ("spanId 太短", _payload_with_span(spanId="0123456789ab")),
        ("parentSpanId 非 16-hex", _payload_with_span(parentSpanId="zz")),
        ("status.code 非法", _payload_with_span(status={"code": 9})),
        ("时间戳非整数", _payload_with_span(startTimeUnixNano="abc")),
        (
            "属性 value 非单值包装",
            _payload_with_span(
                attributes=[{"key": "k", "value": {"stringValue": "v", "boolValue": True}}]
            ),
        ),
    ]
    for label, payload in cases:
        if not validate_otlp(payload):
            problems.append(f"敏感性失败：{label} 没被抓")

    # 敏感性：resource 缺 service.name 必须被抓。
    missing_service = _payload_with_span()
    missing_service["resourceSpans"][0]["resource"]["attributes"] = []
    if not validate_otlp(missing_service):
        problems.append("敏感性失败：resource 缺 service.name 没被抓")

    # 非空性：空载荷 / 空 resourceSpans 不能让「通过」成立。
    if not validate_otlp({}):
        problems.append("非空性失败：空载荷却判无问题")
    if not validate_otlp({"resourceSpans": []}):
        problems.append("非空性失败：resourceSpans 为空却判无问题")

    return problems


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def main() -> int:
    modules, reason = _load_encoder()

    if "--self-check" in sys.argv:
        if reason:
            print(f"**没量成**：{reason}")
            return EXIT_NO_ENV
        problems = self_check(modules["validate_otlp"])
        if problems:
            print("尺子自检失败（这次的数字不可采信）：")
            for p in problems:
                print(f"  · {p}")
            return EXIT_SELF_CHECK_FAILED
        print("尺子自检 通过 · 敏感性/特异性/非空性都成立")
        return EXIT_OK

    ruler = Ruler("otlp_export", MIN_CHECKS)

    if reason:
        print("  尺子自检 跳过（无环境）")
        print(f"**没量成**：{reason}")
        ruler.mark_no_env(reason)
        return ruler.finish()

    problems = self_check(modules["validate_otlp"])
    if problems:
        print("  尺子自检 失败")
        for p in problems:
            print(f"  **失败** {p}")
        print("  尺子自检失败 —— 下面的数字不可采信")
        return EXIT_SELF_CHECK_FAILED
    print("  尺子自检 通过（敏感性 + 特异性 + 非空性）")

    fixture = _fixture(modules["Trace"])
    payload = modules["to_otlp"](fixture)
    export_result = modules["export_trace"](fixture, endpoint="")
    print(
        f"  追踪树：{len(_flatten_spans(payload))} 个 span → OTLP/JSON；"
        f"未配置 endpoint 时导出回执 exported={export_result.get('exported')}"
    )
    print()

    for ok, name, detail in judge(payload, export_result, modules["validate_otlp"](payload)):
        ruler.check(ok, name, detail)
    return ruler.finish()


#: 命令行面（第 128 轮 W66）：拼错的开关必须当场报错，不能静默跑全量。
_ARGS = {"prog": "check_otlp_export.py", "summary": "OTLP / JSON 导出结构合规（含未配置 collector 的 no-op）", "flags": ("--self-check",), "positional": 0}


if __name__ == "__main__":
    from _cli_guard import guard

    _rc = guard(sys.argv[1:], **_ARGS)
    if _rc is not None:
        sys.exit(_rc)
    sys.exit(main())
