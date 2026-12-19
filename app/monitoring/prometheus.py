"""Prometheus监控模块。

提供系统监控指标：
- 请求计数
- 响应时间
- 错误率
- LLM调用统计
"""

import time
from typing import Any, Dict

from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, Info, generate_latest

from ..core import get_logger

logger = get_logger(__name__)

# ========== 指标定义 ==========

# 请求指标
REQUEST_COUNT = Counter("http_requests_total", "Total HTTP requests", ["method", "endpoint", "status"])

REQUEST_LATENCY = Histogram(
    "http_request_duration_seconds",
    "HTTP request latency",
    ["method", "endpoint"],
    buckets=[0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0],
)

# RAG指标
RAG_QUERY_COUNT = Counter("rag_query_total", "Total RAG queries", ["mode"])

RAG_LATENCY = Histogram(
    "rag_query_duration_seconds", "RAG query latency", ["mode"], buckets=[0.5, 1.0, 2.0, 3.0, 5.0, 10.0, 20.0]
)

RETRIEVAL_DOC_COUNT = Histogram(
    "rag_retrieval_doc_count", "Number of documents retrieved", buckets=[1, 2, 3, 5, 8, 10, 15, 20]
)

# LLM指标
LLM_CALL_COUNT = Counter("llm_call_total", "Total LLM calls", ["model", "function"])

LLM_LATENCY = Histogram(
    "llm_call_duration_seconds", "LLM call latency", ["model", "function"], buckets=[0.5, 1.0, 2.0, 5.0, 10.0, 30.0]
)

# 工具调用指标
TOOL_CALL_COUNT = Counter("tool_call_total", "Total tool calls", ["tool_name", "status"])

TOOL_LATENCY = Histogram(
    "tool_call_duration_seconds", "Tool call latency", ["tool_name"], buckets=[0.1, 0.25, 0.5, 1.0, 2.0, 5.0]
)

# 智能体指标
AGENT_CALL_COUNT = Counter("agent_call_total", "Total agent calls", ["agent_type", "mode"])

# 缓存指标
CACHE_HIT_COUNT = Counter("cache_hit_total", "Cache hits", ["cache_type"])

CACHE_MISS_COUNT = Counter("cache_miss_total", "Cache misses", ["cache_type"])

# 系统指标
ACTIVE_CONNECTIONS = Gauge("active_connections", "Number of active connections")


# ========== 辅助函数 ==========


def track_request(method: str, endpoint: str, status: int, duration: float):
    """记录请求指标。"""
    REQUEST_COUNT.labels(method=method, endpoint=endpoint, status=str(status)).inc()
    REQUEST_LATENCY.labels(method=method, endpoint=endpoint).observe(duration)


def track_rag_query(mode: str, duration: float, doc_count: int = 0):
    """记录RAG查询指标。"""
    RAG_QUERY_COUNT.labels(mode=mode).inc()
    RAG_LATENCY.labels(mode=mode).observe(duration)
    if doc_count > 0:
        RETRIEVAL_DOC_COUNT.observe(doc_count)


def track_llm_call(model: str, function: str, duration: float):
    """记录LLM调用指标。"""
    LLM_CALL_COUNT.labels(model=model, function=function).inc()
    LLM_LATENCY.labels(model=model, function=function).observe(duration)


def track_tool_call(tool_name: str, status: str, duration: float):
    """记录工具调用指标。"""
    TOOL_CALL_COUNT.labels(tool_name=tool_name, status=status).inc()
    TOOL_LATENCY.labels(tool_name=tool_name).observe(duration)


def track_agent_call(agent_type: str, mode: str):
    """记录智能体调用指标。"""
    AGENT_CALL_COUNT.labels(agent_type=agent_type, mode=mode).inc()


def track_cache_hit(cache_type: str):
    """记录缓存命中。"""
    CACHE_HIT_COUNT.labels(cache_type=cache_type).inc()


def track_cache_miss(cache_type: str):
    """记录缓存未命中。"""
    CACHE_MISS_COUNT.labels(cache_type=cache_type).inc()


def get_metrics() -> bytes:
    """获取Prometheus指标。"""
    return generate_latest()


def get_metrics_content_type() -> str:
    """获取指标内容类型。"""
    return CONTENT_TYPE_LATEST
