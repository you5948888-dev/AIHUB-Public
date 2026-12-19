"""独立入库 worker（第 149 轮）。

用法::

    python -m app.worker                 # 常驻轮询
    python -m app.worker --once          # 领一条任务，跑完退出（给 cron/测试用）
    python -m app.worker --reap          # 只回收僵尸任务后退出
    python -m app.worker --concurrency 2 # 两个线程同时领任务

与 ``ingest.mode=inline`` 的关系：inline 模式下上传请求会自己在后台线程跑完，
这个进程**空转也无害**（队列里没有任务）；worker 模式必须起这个进程，
否则任务会一直停在 ``queued``，且界面上的「入库任务」卡会如实显示出来。
"""

import argparse
import signal
import threading
import time

from .core import get_logger
from .core.database import DatabaseFactory  # noqa: F401  (触发引擎与 PRAGMA 初始化)
from .core.logger import LoggerFactory
from .core.migrations import upgrade_database
from .services import ingest_queue

logger = get_logger(__name__)


def bootstrap() -> None:
    """启动前把库结构升到最新——worker 可能先于 API 启动。"""
    LoggerFactory.initialize_from_config()
    upgrade_database()
    logger.info(
        "入库 worker 启动：mode=%s，max_attempts=%s，stale_seconds=%s",
        ingest_queue.queue_mode(),
        ingest_queue.ingest_settings()["max_attempts"],
        ingest_queue.ingest_settings()["stale_seconds"],
    )


def run_once(worker: str) -> bool:
    """领取并执行一条任务；队列为空返回 False。"""
    task_id = ingest_queue.claim_next(worker)
    if not task_id:
        return False
    logger.info("worker %s 领取任务 %s", worker, task_id)
    result = ingest_queue.run_task(task_id, worker=worker)
    logger.info("任务 %s 结束：%s", task_id, result.get("status"))
    return True


def run_loop(worker: str, stop: threading.Event, poll_seconds: float) -> None:
    next_reap = time.time()
    while not stop.is_set():
        try:
            worked = run_once(worker)
        except Exception as exc:  # noqa: BLE001  单条任务异常不能打死整个 worker
            logger.error("worker %s 处理任务异常: %s", worker, exc)
            worked = False
        if not worked:
            stop.wait(poll_seconds)
        # 每 30 秒回收一次僵尸任务：被 kill -9 的 worker 留下的「处理中」
        # 不会自己消失，只有心跳超时检查能把它退回队列。
        if time.time() >= next_reap:
            try:
                ingest_queue.reap_stale()
            except Exception as exc:  # noqa: BLE001
                logger.warning("回收僵尸任务失败: %s", exc)
            next_reap = time.time() + 30


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="AIHub 入库任务 worker")
    parser.add_argument("--once", action="store_true", help="领一条任务，跑完退出")
    parser.add_argument("--reap", action="store_true", help="只回收僵尸任务后退出")
    parser.add_argument("--concurrency", type=int, default=1, help="并发线程数（默认 1）")
    args = parser.parse_args(argv)

    bootstrap()

    if args.reap:
        count = ingest_queue.reap_stale()
        logger.info("回收僵尸任务 %d 条", count)
        return 0

    if args.once:
        return 0 if run_once(ingest_queue.worker_id()) else 1

    settings = ingest_queue.ingest_settings()
    stop = threading.Event()

    def _stop(_signum, _frame):
        logger.info("收到退出信号，等待当前任务结束…")
        stop.set()

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)

    threads = []
    for index in range(max(1, args.concurrency)):
        name = f"{ingest_queue.worker_id()}-{index + 1}"
        thread = threading.Thread(
            target=run_loop,
            args=(name, stop, float(settings["poll_interval_seconds"])),
            name=name,
            daemon=True,
        )
        thread.start()
        threads.append(thread)

    while not stop.is_set():
        stop.wait(0.5)
    for thread in threads:
        thread.join(timeout=30)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
