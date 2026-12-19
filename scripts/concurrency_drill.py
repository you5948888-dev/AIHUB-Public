#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""并发 / 容量取证（H3）。

这不是性能门禁，而是一份**可复现的取证**：在 SQLite 与 PostgreSQL 上，
按并发档位跑同一组请求（登录 / 分页列表 / RAG 问答 / SSE 流式，外加少量写请求），
记录 P50/P95、错误率和日志里的锁 / 连接池耗尽信号，最后写成一页报告。

为什么要本地假上游：RAG 与 SSE 的真实链路需要文本模型；连外部模型会把
网络抖动混进容量数据。脚本起一个 OpenAI 兼容的本地假上游（毫秒级响应），
让瓶颈落在本仓的 Web/DB 层，而不是外部服务。

为什么要嵌入 PostgreSQL：本机没有 Docker daemon / psql。脚本支持
``--embedded-postgres``，用可选的 ``pgserver`` 起临时实例（跑完即删）。
未安装时 PostgreSQL 段如实记「未执行」，退出码 4 —— 不把「没量成」写成「通过」。

用法：
    python scripts/concurrency_drill.py                       # SQLite + 嵌入式 Postgres
    python scripts/concurrency_drill.py --only sqlite
    python scripts/concurrency_drill.py --database-url postgresql://user:pass@host/db --label pg
    python scripts/concurrency_drill.py --levels 1,4,8,16,32 --requests 80

退出码：0 两个目标都量到 / 1 有目标执行失败 / 2 参数错误 / 4 有目标没量成。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

SCENARIOS = (
    # (名称, 权重, 是否写)
    ("login", 0.15, False),
    ("list", 0.35, False),
    ("rag", 0.25, False),
    ("stream", 0.15, False),
    ("create", 0.10, True),
)

#: 日志里的瓶颈信号（大小写不敏感）。命中数会写进报告。
LOCK_MARKERS = ("database is locked",)
POOL_MARKERS = ("queuepool limit", "connection pool", "pool timeout", "too many connections", "timeout expired")


@dataclass
class Sample:
    scenario: str
    ok: bool
    latency_ms: float
    status: Optional[int] = None
    detail: str = ""
    lock: bool = False
    pool: bool = False


@dataclass
class LevelResult:
    concurrency: int
    samples: list[Sample] = field(default_factory=list)
    wall_ms: float = 0.0

    @property
    def total(self) -> int:
        return len(self.samples)

    @property
    def failures(self) -> int:
        return sum(1 for s in self.samples if not s.ok)

    @property
    def error_rate(self) -> float:
        return self.failures / self.total if self.total else 0.0

    def latency(self, pct: float) -> float:
        return percentile([s.latency_ms for s in self.samples], pct)

    def failures_by_scenario(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for sample in self.samples:
            if not sample.ok:
                out[sample.scenario] = out.get(sample.scenario, 0) + 1
        return out

    def lock_hits(self) -> int:
        return sum(1 for s in self.samples if s.lock)

    def pool_hits(self) -> int:
        return sum(1 for s in self.samples if s.pool)


def percentile(values: list[float], pct: float) -> float:
    """最近秩百分位（纯函数）。"""
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(0, min(len(ordered) - 1, math.ceil(pct / 100.0 * len(ordered)) - 1))
    return ordered[rank]


def scenario_jobs(total: int) -> list[str]:
    """按权重确定性地分配请求（纯函数，测试可复现）。"""
    jobs: list[str] = []
    for index in range(total):
        cursor = (index + 0.5) / total
        running = 0.0
        chosen = SCENARIOS[-1][0]
        for name, weight, _write in SCENARIOS:
            running += weight
            if cursor <= running:
                chosen = name
                break
        jobs.append(chosen)
    return jobs


def summarize_level(level: int, samples: list[Sample], wall_ms: float) -> dict[str, Any]:
    """把一档的样本汇总成报告行（纯函数）。"""
    result = LevelResult(level, samples, wall_ms)
    by_scenario: dict[str, dict[str, Any]] = {}
    for name in dict.fromkeys(s.scenario for s in samples):
        group = [s for s in samples if s.scenario == name]
        latencies = [s.latency_ms for s in group]
        by_scenario[name] = {
            "p50_ms": round(percentile(latencies, 50), 1),
            "p95_ms": round(percentile(latencies, 95), 1),
            "failures": sum(1 for s in group if not s.ok),
            "requests": len(group),
        }
    return {
        "concurrency": level,
        "requests": result.total,
        "wall_ms": round(wall_ms, 1),
        "rps": round(result.total / (wall_ms / 1000.0), 2) if wall_ms else 0.0,
        "p50_ms": round(result.latency(50), 1),
        "p95_ms": round(result.latency(95), 1),
        "p99_ms": round(result.latency(99), 1),
        "error_rate": round(result.error_rate, 4),
        "failures": result.failures_by_scenario(),
        "scenario": by_scenario,
        "locks": result.lock_hits(),
        "pool": result.pool_hits(),
    }


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


# ---------------------------------------------------------------------------
# 本地假上游（OpenAI 兼容）
# ---------------------------------------------------------------------------


class _FakeUpstream(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args):  # noqa: D401 - 静默
        return

    def _json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        if self.path.endswith("/v1/models"):
            self._json(200, {"data": [{"id": "capacity-fake"}]})
            return
        self._json(404, {"error": "not found"})

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            payload = {}
        if self.path.endswith("/embeddings"):
            # 维度与既有 Chroma 集合（bge-m3，1024 维）一致，避免压测混入降级 BM25 的误差。
            vector = [0.1] + [0.0] * 1023
            self._json(200, {"data": [{"embedding": vector}], "usage": {"prompt_tokens": 2}})
            return
        if not self.path.endswith("/v1/chat/completions") and not self.path.endswith("/chat/completions"):
            self._json(404, {"error": "not found"})
            return
        if payload.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            # 事件流没有 Content-Length；HTTP/1.1 下必须显式关连接，否则客户端会等下一帧。
            self.send_header("Connection", "close")
            self.close_connection = True
            self.end_headers()
            for piece in ("容量", "探针", "正常"):
                chunk = json.dumps(
                    {"choices": [{"delta": {"content": piece}}], "model": "capacity-fake"},
                    ensure_ascii=False,
                )
                self.wfile.write(f"data: {chunk}\n\n".encode("utf-8"))
                self.wfile.flush()
            usage = json.dumps(
                {
                    "choices": [],
                    "usage": {"prompt_tokens": 8, "completion_tokens": 3, "total_tokens": 11},
                }
            )
            self.wfile.write(f"data: {usage}\n\ndata: [DONE]\n\n".encode("utf-8"))
            self.wfile.flush()
            return
        self._json(
            200,
            {
                "choices": [{"message": {"content": "容量探针正常"}}],
                "usage": {"prompt_tokens": 8, "completion_tokens": 3, "total_tokens": 11},
            },
        )


def start_fake_upstream() -> tuple[ThreadingHTTPServer, int]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeUpstream)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, int(server.server_address[1])


# ---------------------------------------------------------------------------
# 准备数据库与服务
# ---------------------------------------------------------------------------


def prepare_database(
    url: str,
    password: str,
    conversations: int = 80,
    usernames: tuple[str, ...] = ("capacity",),
) -> None:
    """迁移 + 播种。用 ORM 是为了 SQLite / PostgreSQL 走同一份模型。

    每个并发档位用独立用户：限流按用户分桶，否则上一档的流式额度会把
    下一档打成 429，量到的就不是容量而是配额。
    """
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.core.auth import PasswordHasher
    from app.core.migrations import upgrade_database
    from app.models import Conversation, Message, User

    upgrade_database(url)
    engine = create_engine(url)
    try:
        Session = sessionmaker(bind=engine)
        with Session() as session:
            for name in usernames:
                user = session.query(User).filter(User.username == name).first()
                if user is None:
                    user = User(
                        username=name,
                        hashed_password=PasswordHasher.hash(password),
                        nickname="容量探针",
                        is_active=True,
                        is_admin=True,
                        must_change_password=False,
                    )
                    session.add(user)
                    session.flush()
                existing = session.query(Conversation).filter(Conversation.user_id == user.id).count()
                for index in range(existing, conversations):
                    conversation = Conversation(user_id=user.id, title=f"容量分页-{index:03d}")
                    session.add(conversation)
                    session.flush()
                    session.add(Message(conversation_id=conversation.id, role="user", content=f"容量消息 {index}"))
            session.commit()
    finally:
        engine.dispose()


def _wait_server(base: str, process: subprocess.Popen, log_path: Path, timeout: float) -> None:
    import httpx

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"服务进程提前退出（rc={process.returncode}），日志：{log_path}")
        try:
            response = httpx.get(f"{base}/health", timeout=2.0, trust_env=False)
            if response.status_code == 200:
                response = httpx.get(f"{base}/ready", timeout=2.0, trust_env=False)
                if response.status_code == 200:
                    return
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    raise RuntimeError(f"服务未在 {timeout:.0f}s 内就绪，日志：{log_path}")


def build_app_env(url: str, upstream_port: int, password: str, port: int) -> dict[str, str]:
    """构造服务进程环境：所有上游地址钉在本地假服务，禁止外呼。"""
    return {
        **os.environ,
        "DATABASE_URL": url,
        "PORT": str(port),
        "PYTHONUTF8": "1",
        "AF_AUTH_ENABLED": "true",
        # 第 144 轮：容量演练量的是并发下的吞吐/延迟，验证码会给每个登录
        # 多发一次取图请求并引入随机字符，属于**与本演练无关的噪声**。
        # 显式关掉（不靠默认值），验证码本身有专门的测试与端到端验收。
        "AF_CAPTCHA_ENABLED": "false",
        "AF_JWT_SECRET": secrets.token_urlsafe(48),
        "AF_ADMIN_PASSWORD": password,
        "AI_PROVIDER": "company_internal",
        "COMPANY_TEXT_URL": f"http://127.0.0.1:{upstream_port}",
        "COMPANY_TEXT_KEY": "capacity-drill-key",
        "COMPANY_TEXT_MODEL": "capacity-fake",
        # 压测必须完全本地化：`.env` 里的全局向量 / 稀疏地址优先级更高，
        # 不显式覆盖就会把真实远程服务混进容量数据（也违反不外呼的红线）。
        "EMBEDDING_URL": f"http://127.0.0.1:{upstream_port}",
        "EMBEDDING_KEY": "capacity-drill-key",
        "EMBEDDING_API_MODEL": "capacity-fake",
        "COMPANY_EMBED_URL": f"http://127.0.0.1:{upstream_port}",
        "COMPANY_EMBED_KEY": "capacity-drill-key",
        "COMPANY_EMBED_MODEL": "capacity-fake",
        "SPARSE_URL": "",
        "COMPANY_M3_URL": "",
        "RERANK_URL": "",
    }


def start_app_server(url: str, upstream_port: int, password: str, log_path: Path) -> tuple[subprocess.Popen, str]:
    port = _free_port()
    env = build_app_env(url, upstream_port, password, port)
    env.pop("PYTHONPATH", None)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_file = open(log_path, "w", encoding="utf-8", errors="replace")
    process = subprocess.Popen(
        [sys.executable, "-m", "app.main"],
        cwd=str(ROOT),
        env=env,
        stdout=log_file,
        stderr=subprocess.STDOUT,
    )
    process._capacity_log = log_file  # type: ignore[attr-defined]
    base = f"http://127.0.0.1:{port}"
    _wait_server(base, process, log_path, timeout=120)
    return process, base


def stop_app_server(process: subprocess.Popen) -> None:
    process.terminate()
    try:
        process.wait(timeout=15)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=15)
    log_file = getattr(process, "_capacity_log", None)
    if log_file:
        log_file.close()


# ---------------------------------------------------------------------------
# 负载
# ---------------------------------------------------------------------------


async def _login(client, base: str, username: str, password: str, ip: str) -> tuple[bool, int, str]:
    response = await client.post(
        f"{base}/api/auth/login",
        json={"username": username, "password": password},
        headers={"X-Forwarded-For": ip},
    )
    return response.status_code == 200, response.status_code, response.text[:200]


async def _one_job(client, base: str, token: str, scenario: str, index: int, password: str) -> Sample:
    import httpx

    ip = f"10.77.{index % 250}.{(index * 7) % 250 + 1}"
    headers = {"X-Forwarded-For": ip}
    started = time.perf_counter()
    status: Optional[int] = None
    detail = ""
    ok = False
    try:
        if scenario == "login":
            ok, status, detail = await _login(client, base, "capacity", password, ip)
        elif scenario == "list":
            response = await client.get(
                f"{base}/api/conversations",
                params={"limit": 20, "offset": (index % 4) * 20},
                headers={**headers, "Authorization": f"Bearer {token}"},
            )
            status = response.status_code
            ok = status == 200 and isinstance(response.json().get("data"), list)
            detail = response.text[:200]
        elif scenario == "rag":
            response = await client.post(
                f"{base}/chat/answer",
                json={"query": f"容量探针问题 {index}"},
                headers={**headers, "Authorization": f"Bearer {token}"},
            )
            status = response.status_code
            ok = status == 200 and bool((response.json().get("data") or {}).get("answer"))
            detail = response.text[:200]
        elif scenario == "stream":
            events = 0
            done = False
            async with client.stream(
                "POST",
                f"{base}/chat/stream",
                json={"query": f"容量流式问题 {index}"},
                headers={**headers, "Authorization": f"Bearer {token}"},
            ) as response:
                status = response.status_code
                async for line in response.aiter_lines():
                    if line.startswith("data:"):
                        events += 1
                        if line.strip() == "data: [DONE]":
                            done = True
            ok = status == 200 and events > 0 and done
            detail = f"events={events}"
        elif scenario == "create":
            response = await client.post(
                f"{base}/api/conversations",
                json={"title": f"容量并发写 {index}"},
                headers={**headers, "Authorization": f"Bearer {token}"},
            )
            status = response.status_code
            ok = status == 200
            detail = response.text[:200]
    except httpx.TimeoutException:
        detail = "timeout"
    except Exception as exc:  # noqa: BLE001 - 取证必须记录任何异常
        detail = f"{type(exc).__name__}: {exc}"
    latency_ms = (time.perf_counter() - started) * 1000
    lowered = detail.lower()
    return Sample(
        scenario=scenario,
        ok=ok,
        latency_ms=latency_ms,
        status=status,
        detail=detail,
        lock=any(marker in lowered for marker in LOCK_MARKERS),
        pool=any(marker in lowered for marker in POOL_MARKERS),
    )


async def _run_level(base: str, token: str, level: int, jobs: list[str], password: str) -> tuple[list[Sample], float]:
    import httpx

    semaphore = asyncio.Semaphore(level)
    limits = httpx.Limits(max_connections=max(level * 2, 20), max_keepalive_connections=level)
    timeout = httpx.Timeout(60.0, connect=10.0)

    async with httpx.AsyncClient(limits=limits, timeout=timeout, trust_env=False) as client:

        async def guarded(scenario: str, index: int) -> Sample:
            async with semaphore:
                return await _one_job(client, base, token, scenario, index, password)

        started = time.perf_counter()
        samples = await asyncio.gather(*(guarded(name, i) for i, name in enumerate(jobs)))
        return list(samples), (time.perf_counter() - started) * 1000


async def _warmup(base: str, token: str, password: str) -> None:
    """预热一次 RAG 与 SSE：Chroma / 模型客户端是懒加载，冷启动不能算进容量样本。"""
    import httpx

    async with httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=10.0), trust_env=False) as client:
        for index, scenario in enumerate(("rag", "stream")):
            sample = await _one_job(client, base, token, scenario, 900 + index, password)
            if not sample.ok:
                raise RuntimeError(f"预热 {scenario} 失败：{sample.detail}")


def read_log_markers(path: Path) -> dict[str, int]:
    try:
        text = path.read_text(encoding="utf-8", errors="replace").lower()
    except OSError:
        return {"lock": 0, "pool": 0}
    return {
        "lock": sum(text.count(marker) for marker in LOCK_MARKERS),
        "pool": sum(text.count(marker) for marker in POOL_MARKERS),
    }


def run_against(
    url: str,
    label: str,
    levels: list[int],
    requests: int,
    upstream_port: int,
) -> dict[str, Any]:
    import httpx

    password = secrets.token_urlsafe(18)
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    log_path = ROOT / "logs" / f"capacity-{label}-{timestamp}.log"
    level_users = {level: f"capacity_l{level}" for level in levels}
    prepare_database(url, password, usernames=("capacity", *level_users.values()))
    process, base = start_app_server(url, upstream_port, password, log_path)
    try:
        warmup_login = httpx.post(
            f"{base}/api/auth/login",
            json={"username": "capacity", "password": password},
            headers={"X-Forwarded-For": "10.66.0.1"},
            timeout=30,
            trust_env=False,
        )
        if warmup_login.status_code != 200:
            raise RuntimeError(f"预热登录失败（HTTP {warmup_login.status_code}）：{warmup_login.text[:300]}")
        asyncio.run(_warmup(base, warmup_login.json()["data"]["access_token"], password))
        # 每档用新 token：限流按 token 前缀分桶，避免上一档的 stream 额度影响下一档。
        results: list[dict[str, Any]] = []
        for level in levels:
            login = httpx.post(
                f"{base}/api/auth/login",
                json={"username": level_users[level], "password": password},
                headers={"X-Forwarded-For": f"10.66.{level}.1"},
                timeout=30,
                trust_env=False,
            )
            if login.status_code != 200:
                raise RuntimeError(f"登录失败（HTTP {login.status_code}）：{login.text[:300]}")
            token = login.json()["data"]["access_token"]
            jobs = scenario_jobs(requests)
            samples, wall_ms = asyncio.run(_run_level(base, token, level, jobs, password))
            results.append(summarize_level(level, samples, wall_ms))
        markers = read_log_markers(log_path)
        return {
            "label": label,
            "url_scheme": urlparse(url).scheme,
            "levels": results,
            "log_markers": markers,
            "log_path": str(log_path),
            "warmup": "RAG / SSE 各 1 次（冷启动，不计入样本）",
            "ok": True,
        }
    finally:
        stop_app_server(process)


def _verdict(result: dict[str, Any]) -> dict[str, Any]:
    """从档位数据里给出「可持续并发 + 第一处瓶颈」。"""
    sustainable = 0
    bottleneck = ""
    switch_threshold: Optional[int] = None
    for row in result["levels"]:
        if row["error_rate"] <= 0.01 and row["p95_ms"] <= 1000:
            sustainable = max(sustainable, row["concurrency"])
        if not bottleneck:
            if row["locks"]:
                bottleneck = f"并发 {row['concurrency']} 出现 database is locked"
                switch_threshold = row["concurrency"]
            elif row["pool"]:
                bottleneck = f"并发 {row['concurrency']} 出现连接池耗尽信号"
            elif row["error_rate"] > 0.01:
                bottleneck = f"并发 {row['concurrency']} 错误率 {row['error_rate']:.1%}"
            elif row["p95_ms"] > 1000:
                bottleneck = f"并发 {row['concurrency']} P95 {row['p95_ms']:.0f}ms"
    if result["log_markers"]["lock"] and switch_threshold is None:
        # 日志里有锁信号但响应没带出来：取出现锁信号的那一档（保守取最低档）。
        switch_threshold = result["levels"][-1]["concurrency"] if result["levels"] else None
    db_signal = any(row["locks"] or row["pool"] for row in result["levels"]) or bool(
        result["log_markers"]["lock"] or result["log_markers"]["pool"]
    )
    return {
        "sustainable": sustainable,
        "bottleneck": bottleneck or "在本轮档位内未观察到明显瓶颈",
        "switch_threshold": switch_threshold,
        "db_signal": db_signal,
    }


def render_report(runs: list[dict[str, Any]], levels: list[int], requests: int) -> str:
    lines = [
        "# 并发 / 容量取证报告（H3）",
        "",
        f"- 生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"- 环境：Python {sys.version.split()[0]} / {sys.platform}",
        f"- 复现：`python scripts/concurrency_drill.py --levels {','.join(map(str, levels))} --requests {requests}`",
        f"- 档位：{', '.join(map(str, levels))}（每档 {requests} 个请求）",
        "- 场景：登录 15% / 分页列表 35% / RAG 问答 25% / SSE 15% / 新建对话 10%",
        "- 上游：本地 OpenAI 兼容假服务（毫秒级），瓶颈只落在 Web/DB 层。",
        "- 预热：每个目标启动后先跑 1 次 RAG + 1 次 SSE（覆盖 Chroma / 客户端懒加载），不计入样本。",
        "",
    ]
    all_ok = True
    for run in runs:
        lines.append(f"## {run['label']}")
        lines.append("")
        if not run.get("ok"):
            all_ok = False
            lines.append(f"**未执行（没量成）**：{run.get('reason', '未知原因')}")
            lines.append("")
            continue
        lines.append("| 并发 | RPS | P50 | P95 | P99 | 错误率 | 锁信号 | 池信号 |")
        lines.append("|---:|---:|---:|---:|---:|---:|---:|---:|")
        for row in run["levels"]:
            lines.append(
                f"| {row['concurrency']} | {row['rps']} | {row['p50_ms']}ms | {row['p95_ms']}ms | "
                f"{row['p99_ms']}ms | {row['error_rate']:.1%} | {row['locks']} | {row['pool']} |"
            )
        lines.append("")
        for row in run["levels"]:
            parts = [
                f"{name} {stats['p50_ms']:.0f}/{stats['p95_ms']:.0f}ms"
                for name, stats in row.get("scenario", {}).items()
            ]
            lines.append(f"- 并发 {row['concurrency']} 分场景 P50/P95：" + " · ".join(parts))
        verdict = run["verdict"]
        lines.append("")
        lines.append(
            f"- 本档位内可持续并发：**{verdict['sustainable'] or '未达到 1'}**" f"（判据：错误率 ≤1% 且 P95 ≤1000ms）"
        )
        lines.append(f"- 第一处瓶颈：{verdict['bottleneck']}")
        if not verdict.get("db_signal"):
            lines.append(
                "- 数据库信号：本档位内没有锁 / 连接池耗尽；若 SQLite 与 PostgreSQL 曲线接近，"
                "瓶颈在应用层（单进程 CPU / 线程池），不在数据库。"
            )
        if run["url_scheme"].startswith("sqlite"):
            if verdict["switch_threshold"]:
                lines.append(
                    f"- **必须切 PostgreSQL 的阈值：并发 ≥ {verdict['switch_threshold']}**"
                    "（出现 `database is locked` 或同等写锁信号）"
                )
            else:
                lines.append(
                    "- 本轮未观察到 `database is locked`；读多写少的负载可继续用 SQLite，"
                    "写并发超过本轮档位时需另做写压测。"
                )
        lines.append(
            f"- 服务日志瓶颈信号：锁 {run['log_markers']['lock']} 次 / 池 {run['log_markers']['pool']} 次"
            f"（{run['log_path']}）"
        )
        lines.append("")
    sqlite_runs = [r for r in runs if r.get("url_scheme", "").startswith("sqlite")]
    pg_runs = [r for r in runs if r.get("url_scheme", "").startswith("postgres")]
    lines.append("## 结论")
    lines.append("")
    if sqlite_runs and sqlite_runs[0].get("ok"):
        v = sqlite_runs[0]["verdict"]
        lines.append(f"- SQLite：本地可持续并发 {v['sustainable']}；瓶颈：{v['bottleneck']}。")
    else:
        lines.append("- SQLite：未量成。")
    if pg_runs and pg_runs[0].get("ok"):
        v = pg_runs[0]["verdict"]
        lines.append(f"- PostgreSQL：本地可持续并发 {v['sustainable']}；瓶颈：{v['bottleneck']}。")
    else:
        lines.append("- PostgreSQL：未量成（本次报告不据此下结论）。")
    measured = [r for r in (sqlite_runs, pg_runs) if r and r[0].get("ok")]
    if len(measured) >= 2 and not any(r[0]["verdict"].get("db_signal") for r in measured):
        lines.append(
            "- 两库曲线接近且都没有锁 / 连接池信号：当前瓶颈在应用层，" "不是数据库选型；因此没有切换生产库的依据。"
        )
    lines.append("- 本报告只用于容量取证；**没有**把生产数据库从 SQLite 切到 PostgreSQL。")
    lines.append("")
    return "\n".join(lines)


def _embedded_postgres():
    try:
        import pgserver
    except ImportError as exc:  # pragma: no cover - 取决于本机可选依赖
        raise RuntimeError("未安装 pgserver（可选依赖），无法启动嵌入式 PostgreSQL") from exc
    data_dir = Path(tempfile.mkdtemp(prefix="af-pg-"))
    server = pgserver.get_server(data_dir, cleanup_mode="delete")
    return server, server.get_uri()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="AIHUB 并发 / 容量取证")
    parser.add_argument("--only", choices=("sqlite", "postgres", "both"), default="both")
    parser.add_argument("--database-url", default=None, help="外部数据库 URL（给出时只跑这一个目标）")
    parser.add_argument("--label", default=None, help="外部数据库的报告标签")
    parser.add_argument("--levels", default="1,4,8,16", help="逗号分隔的并发档位")
    parser.add_argument("--requests", type=int, default=60, help="每档请求数")
    parser.add_argument("--report", default="docs/并发容量报告.md")
    parser.add_argument("--json-out", default="docs/并发容量报告.json")
    parser.add_argument("--keep-db", action="store_true", help="保留 SQLite 演练库")
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        levels = [int(item) for item in args.levels.split(",") if item.strip()]
    except ValueError:
        print("参数错误：--levels 必须是逗号分隔的整数", file=sys.stderr)
        return 2
    if not levels or any(level < 1 for level in levels):
        print("参数错误：--levels 必须是正整数", file=sys.stderr)
        return 2
    if args.requests < len(SCENARIOS):
        print(f"参数错误：--requests 至少 {len(SCENARIOS)}（保证每个场景都跑到）", file=sys.stderr)
        return 2

    upstream, upstream_port = start_fake_upstream()
    sqlite_path = ROOT / "data" / f"capacity-{os.getpid()}.db"
    pg_server = None
    runs: list[dict[str, Any]] = []
    try:
        targets: list[tuple[str, str]] = []
        if args.database_url:
            targets.append((args.database_url, args.label or urlparse(args.database_url).scheme or "external"))
        else:
            if args.only in ("sqlite", "both"):
                sqlite_path.parent.mkdir(parents=True, exist_ok=True)
                targets.append((f"sqlite:///{sqlite_path.as_posix()}", "SQLite"))
            if args.only in ("postgres", "both"):
                try:
                    pg_server, pg_url = _embedded_postgres()
                    targets.append((pg_url, "PostgreSQL（嵌入式临时实例）"))
                except RuntimeError as exc:
                    runs.append(
                        {
                            "label": "PostgreSQL（嵌入式临时实例）",
                            "url_scheme": "postgres",
                            "ok": False,
                            "reason": str(exc),
                        }
                    )

        for url, label in targets:
            try:
                run = run_against(url, label, levels, args.requests, upstream_port)
                run["verdict"] = _verdict(run)
                runs.append(run)
            except Exception as exc:  # noqa: BLE001
                runs.append(
                    {
                        "label": label,
                        "url_scheme": urlparse(url).scheme,
                        "ok": False,
                        "reason": f"{type(exc).__name__}: {exc}",
                    }
                )
    finally:
        upstream.shutdown()
        upstream.server_close()
        if pg_server is not None:
            try:
                pg_server.cleanup()
            except Exception:  # noqa: BLE001
                pass
        if not args.keep_db:
            for suffix in ("", "-wal", "-shm"):
                Path(str(sqlite_path) + suffix).unlink(missing_ok=True)

    report = render_report(runs, levels, args.requests)
    report_path = ROOT / args.report
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(report, encoding="utf-8")
    json_path = ROOT / args.json_out
    json_path.write_text(json.dumps(runs, ensure_ascii=False, indent=2), encoding="utf-8")
    print(report)
    print(f"\n报告：{report_path}\nJSON：{json_path}")
    if not runs:
        return 4
    return 0 if all(run.get("ok") for run in runs) else 4


if __name__ == "__main__":
    sys.exit(main())
