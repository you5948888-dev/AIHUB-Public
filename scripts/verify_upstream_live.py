#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""真实上游联调（H2）。

普通 pytest / CI 里**不发起任何真实模型调用**：默认执行本脚本只打印「跳过」。
只有显式加 ``--live`` 才会读 `.env` 并走真实网络。

联调链（缺配置的步骤标「跳过」，不算失败）：

    chat（非流式） → embedding → rerank（配置了 RERANK_URL 才跑） → chat（流式）

每一步输出 HTTP 状态、耗时、token 数。失败时打印**脱敏后**的请求/响应片段：
配置里的密钥、Bearer 头、`sk-…` 形态的令牌都会被替换成 ``***``，不落日志。

用法：
    python scripts/verify_upstream_live.py          # 默认跳过（退出码 0）
    python scripts/verify_upstream_live.py --live   # 真实调用

退出码：0 通过（或默认跳过）/ 1 有真实失败 / 2 参数错误 / 4 没量成（无配置）。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

#: 密钥类环境变量名里出现这些片段，就把它的值加入脱敏集合。
_SECRET_NAME_HINTS = ("KEY", "SECRET", "TOKEN", "PASSWORD")

#: 即使不在环境变量里，也要按形态脱敏的令牌。
_TOKEN_PATTERNS = (
    re.compile(r"sk-[A-Za-z0-9_-]{8,}"),
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]+"),
    re.compile(r"(?i)(api[_-]?key|access[_-]?token|secret)(\s*[\"']?\s*[:=]\s*[\"']?)[^\s\"',}]+"),
)

#: 失败片段的最大长度（避免把整页 HTML 打出来）。
SNIPPET_LIMIT = 500


class NoEnvironment(RuntimeError):
    """没有可用的联调配置（没量成，不是被测对象有毛病）。"""


@dataclass
class HttpCall:
    status: Optional[int]
    latency_ms: float
    body: str = ""
    ttft_ms: Optional[float] = None
    error: str = ""


@dataclass
class Step:
    name: str
    status: str  # ok / failed / skipped
    http_status: Optional[int] = None
    latency_ms: Optional[float] = None
    ttft_ms: Optional[float] = None
    tokens: dict[str, int] = field(default_factory=dict)
    detail: str = ""
    snippet: str = ""

    def as_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"step": self.name, "status": self.status}
        for key in ("http_status", "latency_ms", "ttft_ms"):
            value = getattr(self, key)
            if value is not None:
                data[key] = round(value, 1) if isinstance(value, float) else value
        if self.tokens:
            data["tokens"] = self.tokens
        if self.detail:
            data["detail"] = self.detail
        if self.snippet:
            data["snippet"] = self.snippet
        return data


def collect_secrets() -> set[str]:
    """从环境变量里收集需要脱敏的值（只收集，不打印）。"""
    secrets: set[str] = set()
    for name, value in os.environ.items():
        if any(hint in name.upper() for hint in _SECRET_NAME_HINTS) and len(value.strip()) >= 6:
            secrets.add(value.strip())
    return secrets


def redact_text(text: str, secrets: Optional[set[str]] = None) -> str:
    """把密钥 / Bearer / sk- 形态令牌替换成 ``***``（纯函数，可单测）。"""
    if not text:
        return ""
    out = text
    for secret in sorted(secrets or set(), key=len, reverse=True):
        if secret:
            out = out.replace(secret, "***")
    for pattern in _TOKEN_PATTERNS:
        out = pattern.sub("***", out)
    return out


def snippet(text: str, secrets: Optional[set[str]] = None, limit: int = SNIPPET_LIMIT) -> str:
    """脱敏 + 截断（响应体可能很长）。"""
    redacted = redact_text(text, secrets)
    return redacted if len(redacted) <= limit else redacted[:limit] + "…（截断）"


def _httpx_call(url: str, payload: dict, headers: dict, stream: bool) -> HttpCall:
    """真实 HTTP 调用；流式时记录首 token 延迟。"""
    import httpx

    start = time.perf_counter()
    try:
        with httpx.Client(timeout=60.0) as client:
            if not stream:
                response = client.post(url, json=payload, headers=headers)
                latency = (time.perf_counter() - start) * 1000
                return HttpCall(response.status_code, latency, response.text)
            with client.stream("POST", url, json=payload, headers=headers) as response:
                lines: list[str] = []
                ttft: Optional[float] = None
                for line in response.iter_lines():
                    if line.strip():
                        if ttft is None:
                            ttft = (time.perf_counter() - start) * 1000
                        lines.append(line)
                latency = (time.perf_counter() - start) * 1000
                return HttpCall(response.status_code, latency, "\n".join(lines), ttft_ms=ttft)
    except Exception as exc:  # noqa: BLE001 - 联调脚本要把网络错误原样报告
        return HttpCall(None, (time.perf_counter() - start) * 1000, error=f"{type(exc).__name__}: {exc}")


def _json(body: str) -> Optional[dict]:
    try:
        data = json.loads(body)
        return data if isinstance(data, dict) else None
    except (json.JSONDecodeError, TypeError):
        return None


def _usage_tokens(data: Optional[dict]) -> dict[str, int]:
    if not data:
        return {}
    usage = data.get("usage")
    if not isinstance(usage, dict):
        return {}
    return {
        key: int(usage[key])
        for key in ("prompt_tokens", "completion_tokens", "total_tokens")
        if isinstance(usage.get(key), int)
    }


def _chat_endpoint(base: str) -> str:
    from app.core.provider_settings import chat_completions_url

    return chat_completions_url(base)


def _embedding_endpoint(base: str) -> str:
    base = (base or "").rstrip("/")
    return base if base.endswith("/embeddings") else f"{base}/embeddings"


def _headers(key: str) -> dict[str, str]:
    return (
        {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
        if key
        else {"Content-Type": "application/json"}
    )


def _error_step(step: Step, call: HttpCall, request_text: str, secrets: set[str]) -> Step:
    step.status = "failed"
    step.http_status = call.status
    step.latency_ms = call.latency_ms
    detail = call.error or f"HTTP {call.status}"
    step.detail = detail
    response_text = call.body or call.error
    step.snippet = f"请求：{snippet(request_text, secrets)}；" f"响应：{snippet(response_text, secrets)}"
    return step


def _find_stream_usage(body: str) -> tuple[dict[str, int], int, str]:
    """解析 SSE：返回 (usage, chunk 数, 拼接文本)。"""
    usage: dict[str, int] = {}
    chunks = 0
    content: list[str] = []
    for line in body.splitlines():
        line = line.strip()
        if not line.startswith("data:"):
            continue
        raw = line[5:].strip()
        if not raw or raw == "[DONE]":
            continue
        data = _json(raw)
        if not data:
            continue
        chunks += 1
        if isinstance(data.get("usage"), dict):
            usage = _usage_tokens(data)
        for choice in data.get("choices") or []:
            delta = choice.get("delta") or {}
            if isinstance(delta.get("content"), str):
                content.append(delta["content"])
    return usage, chunks, "".join(content)


def probe_live(
    transport: Optional[Callable[[str, dict, dict, bool], HttpCall]] = None,
) -> list[Step]:
    """执行联调链。传输层可注入，测试不需要真实网络。"""
    from app.core.provider_settings import embed_settings, text_settings

    transport = transport or _httpx_call
    secrets = collect_secrets()
    text = text_settings()
    embedding = embed_settings()
    if not text.get("available") and not embedding.get("available") and not (os.getenv("RERANK_URL") or "").strip():
        raise NoEnvironment("文本模型、向量服务、RERANK_URL 都没有配置")
    steps: list[Step] = []

    def run_chat(stream: bool) -> Step:
        step = Step("chat_stream" if stream else "chat", "failed")
        if not text.get("available"):
            step.status = "skipped"
            step.detail = "文本模型未配置（provider/base/model）"
            return step
        url = _chat_endpoint(text["base"])
        payload: dict[str, Any] = {
            "model": text["model"],
            "messages": [{"role": "user", "content": "只回复两个字：正常"}],
            "max_tokens": 16,
            "temperature": 0,
            "stream": stream,
        }
        if stream:
            payload["stream_options"] = {"include_usage": True}
        request_text = f"POST {url} {json.dumps(payload, ensure_ascii=False)}"
        call = transport(url, payload, _headers(text.get("key", "")), stream)
        if call.status != 200:
            return _error_step(step, call, request_text, secrets)
        step.status = "ok"
        step.http_status = call.status
        step.latency_ms = call.latency_ms
        if stream:
            usage, chunks, content = _find_stream_usage(call.body)
            step.ttft_ms = call.ttft_ms
            step.tokens = usage or {"chunks": chunks}
            step.detail = f"chunks={chunks} content={content[:40]!r}"
        else:
            data = _json(call.body) or {}
            step.tokens = _usage_tokens(data)
            choices = data.get("choices") or []
            if not choices:
                step.status = "failed"
                step.detail = "响应里没有 choices"
                step.snippet = snippet(call.body, secrets)
            else:
                message = (choices[0].get("message") or {}).get("content", "")
                step.detail = f"content={str(message)[:40]!r}"
        return step

    steps.append(run_chat(stream=False))

    step = Step("embedding", "failed")
    if not embedding.get("available"):
        step.status = "skipped"
        step.detail = "向量服务未配置（EMBEDDING_URL / EMBEDDING_API_MODEL）"
    else:
        url = _embedding_endpoint(embedding["base"])
        payload = {"model": embedding["model"], "input": ["联调探针"]}
        request_text = f"POST {url} {json.dumps(payload, ensure_ascii=False)}"
        call = transport(url, payload, _headers(embedding.get("key", "")), False)
        if call.status != 200:
            _error_step(step, call, request_text, secrets)
        else:
            data = _json(call.body) or {}
            rows = data.get("data")
            if not isinstance(rows, list) or not rows:
                step.status = "failed"
                step.http_status = call.status
                step.latency_ms = call.latency_ms
                step.detail = "响应里没有 data[0].embedding"
                step.snippet = snippet(call.body, secrets)
            else:
                step.status = "ok"
                step.http_status = call.status
                step.latency_ms = call.latency_ms
                step.tokens = _usage_tokens(data)
                vector = rows[0].get("embedding") if isinstance(rows[0], dict) else None
                step.detail = f"dim={len(vector) if isinstance(vector, list) else '未知'}"
    steps.append(step)

    step = Step("rerank", "skipped")
    rerank_url = (os.getenv("RERANK_URL") or "").strip()
    if not rerank_url:
        step.detail = "未配置 RERANK_URL（可选步骤）"
    else:
        if not rerank_url.endswith("/rerank"):
            rerank_url = f"{rerank_url.rstrip('/')}/rerank"
        payload = {
            "model": os.getenv("RERANK_MODEL", ""),
            "query": "联调探针",
            "documents": ["文档一", "文档二"],
        }
        request_text = f"POST {rerank_url} {json.dumps(payload, ensure_ascii=False)}"
        call = transport(rerank_url, payload, _headers(os.getenv("RERANK_KEY", "")), False)
        if call.status != 200:
            _error_step(step, call, request_text, secrets)
        else:
            data = _json(call.body) or {}
            results = data.get("results")
            if not isinstance(results, list):
                step.status = "failed"
                step.http_status = call.status
                step.latency_ms = call.latency_ms
                step.detail = "响应里没有 results"
                step.snippet = snippet(call.body, secrets)
            else:
                step.status = "ok"
                step.http_status = call.status
                step.latency_ms = call.latency_ms
                step.detail = f"results={len(results)}"
    steps.append(step)

    steps.append(run_chat(stream=True))
    return steps


def _print_step(step: Step) -> None:
    if step.status == "skipped":
        print(f"[跳过] {step.name}: {step.detail}")
        return
    parts = [f"[{'PASS' if step.status == 'ok' else 'FAIL'}] {step.name}"]
    if step.http_status is not None:
        parts.append(f"HTTP {step.http_status}")
    if step.latency_ms is not None:
        parts.append(f"{step.latency_ms:.0f}ms")
    if step.ttft_ms is not None:
        parts.append(f"首token {step.ttft_ms:.0f}ms")
    if step.tokens:
        parts.append("tokens=" + json.dumps(step.tokens, ensure_ascii=False))
    if step.detail:
        parts.append(step.detail)
    print(" · ".join(parts))
    if step.snippet:
        print(f"  {step.snippet}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="AIHUB 真实上游联调（默认跳过）")
    parser.add_argument("--live", action="store_true", help="真正发起外部请求（默认不调用）")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if not args.live:
        print("跳过：未加 --live（普通测试与四道门都不会发起真实上游调用）")
        return 0

    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")

    try:
        steps = probe_live()
    except NoEnvironment as exc:
        print(f"没量成：{exc}", file=sys.stderr)
        return 4

    if args.json:
        print(json.dumps([s.as_dict() for s in steps], ensure_ascii=False, indent=2))
    else:
        for step in steps:
            _print_step(step)

    ran = [s for s in steps if s.status != "skipped"]
    if not ran:
        print("没量成：没有任何步骤具备可执行的配置", file=sys.stderr)
        return 4
    return 0 if all(s.status == "ok" for s in steps) else 1


if __name__ == "__main__":
    sys.exit(main())
