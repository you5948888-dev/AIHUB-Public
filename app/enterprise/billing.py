"""API 计费模块。

覆盖需求文档 2.2.2（调用统计 / 计费管理 / 账单生成）：
- 记录每次 API 调用的路径、状态、耗时
- 按路径统计用量
- 按单价生成账单（单位成本引擎）
"""

import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware

from ..core import get_logger
from ..core.database import DatabaseFactory
from ..core.file_lock import exclusive_lock
from ..models import Document

logger = get_logger("billing")

#: 台账落盘间隔（秒）。``record()`` 只改内存，由后台线程按这个节奏合并写入。
#:
#: **为什么不能在请求里写**（第 122 轮实测）：原先每次请求都把整份台账
#: ``json.dumps(indent=2)`` 后覆盖写盘，5000 条记录 ≈ 1.2 MB —— 单次
#: **67ms**，而且这段同步 I/O 跑在 ``async`` 中间件里，直接占住事件循环：
#: 无关的 ``GET /api/auth/status`` 在压测中被拖到与列表请求同样的 1.2 秒。
FLUSH_INTERVAL_SECONDS = 5.0

#: 台账保留的最近记录条数。
MAX_RECORDS = 5000


class UsageLedger:
    """API 用量台账（JSON 持久化，**跨进程增量合并**）。

    内存是权威副本：``record()`` 只更新内存，后台线程按间隔合并写盘，
    ``stop()``（应用关闭时）补一次落盘。进程被强杀最多丢一个落盘间隔的用量，
    这个代价换来的是**请求路径上零磁盘 I/O**。

    **为什么落盘必须先读再合并**（第 124 轮实测）：多副本部署里每个进程都持有
    一份从启动时读到的内存台账，落盘时把**整份**覆盖回同一个文件 ——
    实测两个副本各处理 305 次请求，``billing.json`` 里只剩 ``total_calls: 305``，
    另一个副本的账被静默盖掉。现在写盘流程是：
    拿锁 → 读文件 → 把**本轮增量**加进去 → 原子换 → 放锁。
    顺带的好处是任何副本的统计口径都是**全站**的，而不是自己那一份。
    """

    PRICE_PER_1K = {  # 示例单价：元 / 次 或 元 / 千token（这里按次计费，简单直观）
        "/api/chat/stream": 0.02,
        "/api/chat": 0.02,
        "/chat/stream": 0.02,
        "/chat/answer": 0.02,
        "default": 0.001,
    }

    #: 拿不到锁时最多等多久（秒）。超时不丢账：增量会放回待写队列，下轮重试。
    LOCK_TIMEOUT_SECONDS = 10.0

    def __init__(self, path: Optional[str] = None, flush_interval: float = FLUSH_INTERVAL_SECONDS):
        base = Path(path) if path else Path("data")
        base.mkdir(parents=True, exist_ok=True)
        self._file = base / "billing.json"
        self._lock_file = base / ".billing.lock"
        self._flush_interval = flush_interval
        self._lock = threading.Lock()
        self._dirty = threading.Event()
        self._stop = threading.Event()
        self._start_lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._records: List[dict] = []
        self._counters: Dict[str, dict] = {}
        #: 尚未成功写进文件的增量（写失败时原样放回，下轮重试）。
        self._pending_records: List[dict] = []
        self._pending_counters: Dict[str, dict] = {}
        #: 内存视图对应的文件版本（mtime + 大小），用来判断「别的副本又落盘了」。
        self._file_token: Optional[tuple] = None
        self._load()

    def _read_file(self) -> Dict[str, Any]:
        """读回文件当前内容；没有文件或读坏了按空台账处理。

        **读坏不覆盖**：坏文件留在原地，等运维看；下一次成功合并才会换掉它。
        """
        if not self._file.exists():
            return {"records": [], "counters": {}}
        try:
            data = json.loads(self._file.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            logger.warning("账单台账读取失败，按空台账继续（下一次落盘才会覆盖原文件）: %s", exc)
            return {"records": [], "counters": {}}
        if not isinstance(data, dict):
            return {"records": [], "counters": {}}
        records = data.get("records")
        counters = data.get("counters")
        return {
            "records": ([r for r in records if isinstance(r, dict)][-MAX_RECORDS:] if isinstance(records, list) else []),
            "counters": (
                {str(k): dict(v) for k, v in counters.items() if isinstance(v, dict)}
                if isinstance(counters, dict)
                else {}
            ),
        }

    def _load(self) -> None:
        """启动时读回上次落盘的台账作为初始视图。"""
        state = self._read_file()
        self._records = state["records"]
        self._counters = state["counters"]
        self._file_token = self._current_token()

    def _current_token(self) -> Optional[tuple]:
        try:
            stat = self._file.stat()
        except OSError:
            return None
        return (stat.st_mtime_ns, stat.st_size)

    def _persist(self, payload: dict) -> None:
        """原子写：先写临时文件再 ``os.replace``。

        直接用 ``write_text`` 覆盖时，进程在写一半被强杀会留下**半截 JSON**；
        下次启动读回失败、按空台账继续，账单就静默归零。与第 121 轮门 B
        变异写入同一个修法。
        """
        tmp = self._file.with_name(f".{self._file.name}.{os.getpid()}.tmp")
        try:
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self._file)
        finally:
            tmp.unlink(missing_ok=True)

    @staticmethod
    def _merge_counters(base: Dict[str, dict], delta: Dict[str, dict]) -> Dict[str, dict]:
        """把增量计数加到已落盘的计数上（``count``/``err_count`` 都是累加值）。"""
        merged = {k: dict(v) for k, v in base.items()}
        for path, cnt in delta.items():
            target = merged.setdefault(path, {"count": 0, "err_count": 0})
            target["count"] = int(target.get("count", 0)) + int(cnt.get("count", 0))
            target["err_count"] = int(target.get("err_count", 0)) + int(cnt.get("err_count", 0))
        return merged

    def _write_increment(self, records: List[dict], counters: Dict[str, dict]) -> Dict[str, Any]:
        """在跨进程锁内完成「读 → 合并增量 → 原子换」，返回合并后的台账。"""
        with exclusive_lock(self._lock_file, timeout=self.LOCK_TIMEOUT_SECONDS):
            current = self._read_file()
            merged = {
                "records": (current["records"] + records)[-MAX_RECORDS:],
                "counters": self._merge_counters(current["counters"], counters),
            }
            self._persist(merged)
            return merged

    def _requeue(self, records: List[dict], counters: Dict[str, dict]) -> None:
        """把没写进去的增量放回待写队列（保持时间顺序）。"""
        with self._lock:
            self._pending_records = records + self._pending_records
            for path, cnt in counters.items():
                target = self._pending_counters.setdefault(path, {"count": 0, "err_count": 0})
                target["count"] += cnt.get("count", 0)
                target["err_count"] += cnt.get("err_count", 0)
            self._dirty.set()

    def flush(self) -> bool:
        """把**本轮增量**合并进文件。没有变更时不写（空闲服务不产生磁盘 I/O）。"""
        if not self._dirty.is_set():
            return False
        with self._lock:
            records = list(self._pending_records)
            counters = {k: dict(v) for k, v in self._pending_counters.items()}
            self._pending_records = []
            self._pending_counters = {}
        self._dirty.clear()
        try:
            merged = self._write_increment(records, counters)
        except Exception as exc:  # noqa: BLE001
            # 写失败（含拿不到锁超时）要留痕并把增量放回去，下一轮重试；
            # 静默丢一笔账单无从对账。
            self._requeue(records, counters)
            logger.warning("账单持久化失败（增量已放回，下一轮重试）: %s", exc)
            return False
        # 内存视图换成「文件里的全站口径」，再补上写盘期间新产生的增量。
        with self._lock:
            self._counters = self._merge_counters(merged["counters"], self._pending_counters)
            self._records = (merged["records"] + list(self._pending_records))[-MAX_RECORDS:]
            self._file_token = self._current_token()
            if self._pending_records:
                self._dirty.set()
        return True

    def _flush_loop(self) -> None:
        while not self._stop.wait(self._flush_interval):
            self.flush()

    def _ensure_flusher(self) -> None:
        """后台落盘线程**懒启动**：只有真的记过账才起，空服务不占一个线程。"""
        if self._thread is not None and self._thread.is_alive():
            return
        with self._start_lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._thread = threading.Thread(target=self._flush_loop, name="usage-ledger-flusher", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        """停后台线程并补一次落盘（应用关闭时调用）。"""
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=self._flush_interval + 5)
            self._thread = None
        self.flush()

    def _refresh_from_file(self) -> None:
        """别的副本刚落盘时，把内存视图换成文件里的**全站**口径。

        账单/用量页读的是本进程内存；副本 A 只知道自己处理了多少，
        直接显示会让运维以为「少了一半流量」（第 124 轮取证：文件里 305、
        实际 610）。文件只在真正有变化时才重读 —— 落盘间隔 5 秒，
        这个统计读放大可以忽略。
        """
        try:
            stat = self._file.stat()
        except OSError:
            return
        token = (stat.st_mtime_ns, stat.st_size)
        with self._lock:
            if token == self._file_token:
                return
            self._file_token = token
        state = self._read_file()
        with self._lock:
            self._counters = self._merge_counters(state["counters"], self._pending_counters)
            self._records = (state["records"] + list(self._pending_records))[-MAX_RECORDS:]

    def record(self, path: str, status: int, cost_ms: float) -> None:
        """记录一次调用。**只改内存**，不产生磁盘 I/O。"""
        entry = {
            "ts": round(time.time(), 3),
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "path": path,
            "status": status,
            "cost_ms": round(cost_ms, 1),
        }
        with self._lock:
            self._records.append(entry)
            # 控制台账大小，仅保留最近 MAX_RECORDS 条
            if len(self._records) > MAX_RECORDS:
                del self._records[:-MAX_RECORDS]
            self._pending_records.append(entry)
            # 一直写不进文件时（锁被长期占用）待写队列也不能无限长；
            # 明细按上限丢弃最旧的，**计数不丢**——计费看的是 counters。
            if len(self._pending_records) > MAX_RECORDS:
                del self._pending_records[:-MAX_RECORDS]

            counter = self._counters.setdefault(path, {"count": 0, "err_count": 0})
            counter["count"] += 1
            pending_counter = self._pending_counters.setdefault(path, {"count": 0, "err_count": 0})
            pending_counter["count"] += 1
            if status >= 400:
                counter["err_count"] += 1
                pending_counter["err_count"] += 1
            self._dirty.set()
        self._ensure_flusher()

    def get_stats(self) -> Dict[str, Any]:
        """统计调用次数（分路径，**全站口径**）。"""
        self._refresh_from_file()
        with self._lock:
            counters = {k: dict(v) for k, v in self._counters.items()}
        return {
            "total_calls": sum(c["count"] for c in counters.values()),
            "total_errors": sum(c["err_count"] for c in counters.values()),
            "by_path": counters,
        }

    def get_usage(self, limit: int = 100) -> List[dict]:
        """最近用量明细（**全站口径**）。"""
        self._refresh_from_file()
        with self._lock:
            return list(self._records[-limit:])[::-1]

    def generate_invoice(self) -> Dict[str, Any]:
        """生成账单：按路径用量 × 单价汇总（**全站口径**）。"""
        self._refresh_from_file()
        items = []
        total_cost = 0.0
        with self._lock:
            counters = {k: dict(v) for k, v in self._counters.items()}
        for path, cnt in counters.items():
            unit = self.PRICE_PER_1K.get(path, self.PRICE_PER_1K["default"])
            cost = round(cnt["count"] * unit, 4)
            total_cost += cost
            items.append(
                {
                    "path": path,
                    "calls": cnt["count"],
                    "unit_price": unit,
                    "cost": cost,
                }
            )
        items.sort(key=lambda x: x["cost"], reverse=True)
        return {
            "invoice_no": f"INV-{time.strftime('%Y%m%d%H%M%S')}",
            "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "total_cost": round(total_cost, 4),
            "currency": "CNY",
            "items": items,
        }


# 全局单例
usage_ledger = UsageLedger()


class UsageMiddleware(BaseHTTPMiddleware):
    """记录每次 API 调用用于计费统计。"""

    async def dispatch(self, request: Request, call_next):
        start = time.perf_counter()
        status = 500
        try:
            response = await call_next(request)
            status = getattr(response, "status_code", 200)
            return response
        finally:
            # 用量是计费与成本分析的数据源。写失败不能拖垮正常请求，
            # 但**必须留痕**：静默丢一条用量，账单就少一笔，
            # 而且事后无从判断到底丢了多少、从什么时候开始丢。
            #
            # 计数键取**路由模板**（与 Prometheus 标签同一份实现）：用原始路径
            # 会把 `/api/conversations/42` 变成一条独立计数，实测 counters 长到
            # 4519 条——按路径计费的表越来越长，且每加一条都让整份台账更大。
            try:
                from ..middleware.request_logging import endpoint_label

                cost_ms = (time.perf_counter() - start) * 1000
                usage_ledger.record(endpoint_label(request), status, cost_ms)
            except Exception as exc:  # noqa: BLE001
                logger.warning("用量记录失败 path=%s status=%s: %s", request.url.path, status, exc)


def register_usage_middleware(app) -> None:
    """注册用量记录中间件。"""
    app.add_middleware(UsageMiddleware)
    logger.info("API 用量记录中间件已注册")


__all__ = ["UsageLedger", "UsageMiddleware", "usage_ledger", "register_usage_middleware"]
