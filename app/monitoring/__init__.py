"""监控模块。

提供Prometheus监控指标，以及 OTLP trace 导出（第 95 轮，E4）。
"""

from .otlp import (
    endpoint_from_env,
    export_trace,
    to_otlp,
    validate_otlp,
)
from .prometheus import (
    get_metrics,
    get_metrics_content_type,
    track_agent_call,
    track_cache_hit,
    track_cache_miss,
    track_llm_call,
    track_rag_query,
    track_request,
    track_tool_call,
)

__all__ = [
    "track_request",
    "track_rag_query",
    "track_llm_call",
    "track_tool_call",
    "track_agent_call",
    "track_cache_hit",
    "track_cache_miss",
    "get_metrics",
    "get_metrics_content_type",
    "to_otlp",
    "validate_otlp",
    "export_trace",
    "endpoint_from_env",
]
