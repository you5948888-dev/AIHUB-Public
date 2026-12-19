"""文档入库队列（第 149 轮）。

背景：入库以前是 ``BackgroundTasks`` —— 那只活在**当前进程的内存里**。
进程重启、容器滚动更新、或 API 与 worker 分开部署时任务凭空消失，
而文档状态永远停在 ``processing``，界面上没有任何入口能看出「它不会再动了」。

这里把它换成**持久化队列 + 独立 worker**（``python -m app.worker``）：

    queued ──worker 领取──▶ parsing ──▶ indexing ──▶ completed
       ▲                        │             │
       └──── 失败可重试 ◀───────┴─────────────┴──▶ failed / cancelled

设计要点：
- **任务落盘**：领取、进度、心跳、尝试次数、失败原因都可查；
- **条件领取**：``UPDATE ... WHERE status='queued'`` 的受影响行数决定归属，
  两个 worker 同时抢同一个任务只有一个会成功；
- **心跳与僵尸回收**：worker 每隔一段时间刷新 ``heartbeat_at``，
  超时未刷新的任务可被重新领取，不会永远卡在 ``indexing``；
- **取消**：删除文档时把该文档的活动任务置为 ``cancelled``，worker 在
  解析完成、写向量前都会检查，已写入的向量由服务层回滚。

与参考项目（RAG 实战的 Celery 任务）保持同一套状态机与语义，
但**不引入 Celery/Redis**：本项目的库、锁、部署都是 SQLite 单文件方案，
为一条队列再拉起 broker 与结果后端，只会让离线测试与部署一起变重。
"""

import os
import socket
import time
import uuid
from datetime import timedelta
from typing import Callable, Dict, List, Optional

from sqlalchemy import func

from ..core import get_config, get_logger
from ..core.database import DatabaseFactory
from ..models import (
    ACTIVE_STATUSES,
    DEFAULT_KB_ID,
    TERMINAL_STATUSES,
    Document,
    IngestTask,
    KnowledgeBase,
)
from ..models.base import parse_json
from ..utils.helpers import utc_now

logger = get_logger(__name__)

#: 活动状态：worker 领走后可能正在跑。
ACTIVE = ACTIVE_STATUSES
#: 等待领取。
QUEUED = "queued"
#: 终态。
TERMINAL = TERMINAL_STATUSES

#: 单个任务允许的尝试次数上限（含首次）。
DEFAULT_MAX_ATTEMPTS = 3
#: 心跳超过这个秒数没刷新，视为 worker 已死，任务可被回收。
DEFAULT_STALE_SECONDS = 300
#: worker 空闲时的轮询间隔。
DEFAULT_POLL_SECONDS = 2.0


class IngestCancelled(Exception):
    """任务在执行过程中被取消（通常是文档被删除）。"""


def ingest_settings() -> Dict[str, object]:
    """读取 ``config.yaml`` 的 ``ingest`` 段，收敛成可用值。

    ``mode`` 只有两个合法值：``inline``（请求内后台线程跑完，默认）与
    ``worker``（只入队，由独立进程领取）。拼错的值会退回 ``inline``
    并留下 warning —— 与其让任务永远排队没人领，不如按老路子跑完。
    """
    section = get_config("ingest", {}) or {}
    if not isinstance(section, dict):
        section = {}
    mode = str(section.get("mode") or "inline").strip().lower()
    if mode not in ("inline", "worker"):
        logger.warning("ingest.mode=%r 不是 inline/worker，已退回 inline", mode)
        mode = "inline"

    # 每个键都在**读取位置**出现字面量（``tests/test_config_is_consumed.py``
    # 认的正是这种写法）；收敛成可用值：非法值退回默认，并给出下限。
    try:
        max_attempts = int(section.get("max_attempts", DEFAULT_MAX_ATTEMPTS))
    except (TypeError, ValueError):
        max_attempts = DEFAULT_MAX_ATTEMPTS
    try:
        stale_seconds = int(section.get("stale_seconds", DEFAULT_STALE_SECONDS))
    except (TypeError, ValueError):
        stale_seconds = DEFAULT_STALE_SECONDS
    try:
        poll_seconds = float(section.get("poll_interval_seconds", DEFAULT_POLL_SECONDS))
    except (TypeError, ValueError):
        poll_seconds = DEFAULT_POLL_SECONDS

    return {
        "mode": mode,
        "max_attempts": max(1, max_attempts),
        "stale_seconds": max(30, stale_seconds),
        "poll_interval_seconds": max(0.2, poll_seconds),
    }


def queue_mode() -> str:
    return str(ingest_settings()["mode"])


def worker_id() -> str:
    """本进程的 worker 标识：主机名 + PID + 短随机串（多副本也分得清）。"""
    return f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"


# ---------------------------------------------------------------- 入队


def enqueue(
    document_ids: List[int],
    chunk_size: Optional[int] = None,
    chunk_overlap: Optional[int] = None,
    strategy: Optional[str] = None,
    max_attempts: Optional[int] = None,
) -> List[dict]:
    """为每份文档建一条入库任务。

    分块参数在这里**冻结**成快照：排队期间改知识库设置或删改文档元数据，
    都不会让 worker 用另一套切法处理已经在排队的任务；重试也沿用同一份快照。

    同一文档已有活动任务时不再重复入队（双击「重新入库」不会排两条）。
    """
    from ..rag.indexing import DEFAULT_CHUNK_OVERLAP, DEFAULT_CHUNK_SIZE, normalize_chunk_params

    settings = ingest_settings()
    attempts = int(max_attempts or settings["max_attempts"])
    created: List[dict] = []

    with DatabaseFactory.session_scope() as session:
        for doc_id in document_ids:
            doc = (
                session.query(Document)
                .filter(Document.id == doc_id, Document.deleted_at.is_(None))
                .first()
            )
            if doc is None:
                logger.warning("入库任务跳过：文档不存在或已删除 id=%s", doc_id)
                continue

            busy = (
                session.query(IngestTask)
                .filter(IngestTask.document_id == doc_id, IngestTask.status.in_(ACTIVE))
                .first()
            )
            if busy is not None:
                logger.info("文档 %s 已有活动任务 %s，跳过重复入队", doc_id, busy.id)
                continue

            kb = None
            if doc.knowledge_base_id:
                kb = session.query(KnowledgeBase).filter(KnowledgeBase.id == doc.knowledge_base_id).first()
            meta = parse_json(doc.metadata_json)

            size, overlap = normalize_chunk_params(
                chunk_size if chunk_size is not None else meta.get("chunk_size") or (kb.chunk_size if kb else None) or DEFAULT_CHUNK_SIZE,
                chunk_overlap
                if chunk_overlap is not None
                else meta.get("chunk_overlap")
                or (kb.chunk_overlap if kb else None)
                or DEFAULT_CHUNK_OVERLAP,
            )
            plan = strategy or meta.get("strategy") or "auto"

            task = IngestTask(
                id=uuid.uuid4().hex,
                document_id=doc.id,
                knowledge_base_id=doc.knowledge_base_id or DEFAULT_KB_ID,
                status=QUEUED,
                progress=0,
                step_message="排队中，等待 worker 领取",
                chunk_size=size,
                chunk_overlap=overlap,
                strategy=plan,
                max_attempts=attempts,
            )
            session.add(task)
            doc.status = "pending"
            session.flush()
            created.append(task.to_dict(doc.file_name))

    if created:
        logger.info("已入队 %d 条入库任务: %s", len(created), [t["id"][:8] for t in created])
    return created


def dispatch(background_tasks, task_ids: List[str]) -> str:
    """按当前模式把任务交出去，返回实际处置方式（界面据此说话）。

    - ``inline``：挂到请求的 ``BackgroundTasks``，请求返回后同进程跑完；
    - ``worker``：什么也不做，任务留在 ``queued`` 等 ``python -m app.worker``；
    - 没有 ``BackgroundTasks``（脚本/测试直接调用）：等同 worker 模式。
    """
    if not task_ids:
        return "none"
    mode = queue_mode()
    if mode == "worker" or background_tasks is None:
        return "queued"
    background_tasks.add_task(run_tasks, list(task_ids))
    return "inline"


# ---------------------------------------------------------------- 领取与推进


def claim(task_id: str, worker: str) -> bool:
    """条件领取：只有把 ``queued`` 改成 ``parsing`` 成功的那个 worker 拿到任务。"""
    now = utc_now()
    with DatabaseFactory.session_scope() as session:
        changed = (
            session.query(IngestTask)
            .filter(IngestTask.id == task_id, IngestTask.status == QUEUED)
            .update(
                {
                    IngestTask.status: "parsing",
                    IngestTask.progress: 5,
                    IngestTask.step_message: "worker 已领取，开始解析",
                    IngestTask.worker_id: worker,
                    IngestTask.started_at: now,
                    IngestTask.heartbeat_at: now,
                    IngestTask.updated_at: now,
                    IngestTask.attempts: IngestTask.attempts + 1,
                },
                synchronize_session=False,
            )
        )
    return changed == 1


def claim_next(worker: str, candidates: int = 5) -> Optional[str]:
    """取最早入队的一条任务并领取；没有可领的返回 ``None``。"""
    with DatabaseFactory.session_scope() as session:
        rows = (
            session.query(IngestTask.id)
            .filter(IngestTask.status == QUEUED)
            .order_by(IngestTask.created_at.asc())
            .limit(candidates)
            .all()
        )
    for (task_id,) in rows:
        if claim(task_id, worker):
            return task_id
    return None


def touch(task_id: str, progress: Optional[int] = None, step: Optional[str] = None) -> bool:
    """刷新心跳（可选同时推进进度）。任务已被删除时返回 False，调用方停手。"""
    values = {IngestTask.heartbeat_at: utc_now(), IngestTask.updated_at: utc_now()}
    if progress is not None:
        values[IngestTask.progress] = max(0, min(100, int(progress)))
    if step is not None:
        values[IngestTask.step_message] = step[:250]
    with DatabaseFactory.session_scope() as session:
        changed = (
            session.query(IngestTask)
            .filter(IngestTask.id == task_id, IngestTask.status.in_(ACTIVE))
            .update(values, synchronize_session=False)
        )
    return changed == 1


def get_task(task_id: str) -> Optional[dict]:
    with DatabaseFactory.session_scope() as session:
        row = session.query(IngestTask).filter(IngestTask.id == task_id).first()
        if row is None:
            return None
        name = ""
        doc = session.query(Document.file_name).filter(Document.id == row.document_id).first()
        if doc:
            name = doc[0]
        return row.to_dict(name)


def is_cancelled(task_id: str) -> bool:
    """任务记录被删或已是 ``cancelled`` → 调用方应当停手。"""
    with DatabaseFactory.session_scope() as session:
        row = session.query(IngestTask.status).filter(IngestTask.id == task_id).first()
    if row is None:
        return True
    return row[0] == "cancelled"


def complete(task_id: str, message: str = "入库完成") -> None:
    now = utc_now()
    with DatabaseFactory.session_scope() as session:
        session.query(IngestTask).filter(IngestTask.id == task_id).update(
            {
                IngestTask.status: "completed",
                IngestTask.progress: 100,
                IngestTask.step_message: message,
                IngestTask.error_message: "",
                IngestTask.heartbeat_at: now,
                IngestTask.updated_at: now,
                IngestTask.finished_at: now,
            },
            synchronize_session=False,
        )


def fail(task_id: str, error: str) -> None:
    now = utc_now()
    with DatabaseFactory.session_scope() as session:
        session.query(IngestTask).filter(IngestTask.id == task_id).update(
            {
                IngestTask.status: "failed",
                IngestTask.step_message: "入库失败",
                IngestTask.error_message: str(error)[:2000],
                IngestTask.heartbeat_at: now,
                IngestTask.updated_at: now,
                IngestTask.finished_at: now,
            },
            synchronize_session=False,
        )


def retry_later(task_id: str, error: str, attempts: int, max_attempts: int) -> None:
    """本次失败但还有次数：退回队列，等下一轮领取。"""
    now = utc_now()
    with DatabaseFactory.session_scope() as session:
        session.query(IngestTask).filter(IngestTask.id == task_id).update(
            {
                IngestTask.status: QUEUED,
                IngestTask.progress: 0,
                IngestTask.step_message: f"第 {attempts}/{max_attempts} 次失败，等待重试",
                IngestTask.error_message: str(error)[:2000],
                IngestTask.worker_id: None,
                IngestTask.heartbeat_at: now,
                IngestTask.updated_at: now,
            },
            synchronize_session=False,
        )


def cancel(task_id: str, reason: str = "任务已取消") -> bool:
    """取消一条**活动**任务；已完成/已失败的不动（那是历史事实）。"""
    now = utc_now()
    with DatabaseFactory.session_scope() as session:
        changed = (
            session.query(IngestTask)
            .filter(IngestTask.id == task_id, IngestTask.status.in_(ACTIVE))
            .update(
                {
                    IngestTask.status: "cancelled",
                    IngestTask.step_message: reason[:250],
                    IngestTask.error_message: reason[:2000],
                    IngestTask.updated_at: now,
                    IngestTask.finished_at: now,
                },
                synchronize_session=False,
            )
        )
    return changed > 0


def cancel_for_document(
    document_id: int,
    reason: str = "文档已删除，任务取消",
    session=None,
) -> int:
    """删除文档时调用：把该文档所有活动任务取消，worker 下一次检查即停手。

    ``session`` 可以传入调用方**已经开着的事务**：SQLite 下同一连接外的第二个
    写事务会撞 ``database is locked``（第 149 轮实测：删除文档 500）。删文档与
    取消任务本来就该在同一个事务里成功或失败。
    """
    now = utc_now()
    values = {
        IngestTask.status: "cancelled",
        IngestTask.step_message: reason[:250],
        IngestTask.error_message: reason[:2000],
        IngestTask.updated_at: now,
        IngestTask.finished_at: now,
    }

    def _apply(sess) -> int:
        return (
            sess.query(IngestTask)
            .filter(IngestTask.document_id == document_id, IngestTask.status.in_(ACTIVE))
            .update(values, synchronize_session=False)
        )

    if session is not None:
        changed = _apply(session)
    else:
        with DatabaseFactory.session_scope() as own:
            changed = _apply(own)
    if changed:
        logger.info("文档 %s 的活动入库任务已取消 %d 条", document_id, changed)
    return changed


def retry(task_id: str) -> dict:
    """人工重试一条失败/取消/完成的任务：重置尝试次数后重新排队。"""
    with DatabaseFactory.session_scope() as session:
        row = session.query(IngestTask).filter(IngestTask.id == task_id).first()
        if row is None:
            return {"ok": False, "message": "任务不存在"}
        if row.status in ACTIVE:
            return {"ok": False, "message": "任务仍在执行中，无需重试"}
        doc = session.query(Document).filter(Document.id == row.document_id).first()
        if doc is None or doc.deleted_at is not None:
            return {"ok": False, "message": "原文档已被删除，无法重试"}
        row.status = QUEUED
        row.progress = 0
        row.attempts = 0
        row.worker_id = None
        row.error_message = ""
        row.step_message = "已重新排队"
        row.started_at = None
        row.heartbeat_at = None
        row.finished_at = None
        doc.status = "pending"
        session.flush()
        data = row.to_dict(doc.file_name)
    return {"ok": True, "task": data}


def reap_stale(stale_seconds: Optional[int] = None) -> int:
    """回收僵尸任务：心跳超时的活动任务退回队列，次数用尽则判失败。

    这是「worker 被 kill -9 / 容器被驱逐」后的唯一出路——没有它，
    任务永远停在 ``indexing``，而界面上会一直显示「处理中」。
    """
    seconds = int(stale_seconds or ingest_settings()["stale_seconds"])
    deadline = utc_now() - timedelta(seconds=seconds)
    now = utc_now()
    reclaimed = 0
    with DatabaseFactory.session_scope() as session:
        rows = (
            session.query(IngestTask)
            .filter(
                IngestTask.status.in_(ACTIVE),
                IngestTask.status != QUEUED,
                (IngestTask.heartbeat_at.is_(None)) | (IngestTask.heartbeat_at < deadline),
            )
            .all()
        )
        for row in rows:
            exhausted = (row.attempts or 0) >= (row.max_attempts or 1)
            row.worker_id = None
            row.heartbeat_at = now
            row.updated_at = now
            if exhausted:
                row.status = "failed"
                row.step_message = "worker 心跳超时，已停止重试"
                row.error_message = f"worker 超过 {seconds} 秒没有心跳（尝试 {row.attempts} 次）"
                row.finished_at = now
            else:
                row.status = QUEUED
                row.progress = 0
                row.step_message = "worker 心跳超时，任务已退回队列"
                row.error_message = f"worker 超过 {seconds} 秒没有心跳"
            reclaimed += 1
    if reclaimed:
        logger.warning("回收僵尸入库任务 %d 条（心跳超过 %d 秒）", reclaimed, seconds)
    return reclaimed


# ---------------------------------------------------------------- 执行


def run_task(task_id: str, worker: Optional[str] = None) -> dict:
    """领取并执行一条任务；``worker=None`` 时先自行领取（内联模式路径）。"""
    task = get_task(task_id)
    if task is None:
        return {"status": "missing"}
    if task["status"] == QUEUED:
        if not claim(task_id, worker or f"inline-{os.getpid()}"):
            return {"status": "skipped", "message": "任务不在排队状态"}
        task = get_task(task_id) or task
    elif task["status"] not in ("parsing", "indexing"):
        return {"status": task["status"], "message": "任务不在可执行状态"}

    def cancelled() -> bool:
        return is_cancelled(task_id)

    def progress(pct: int, message: str) -> None:
        if not touch(task_id, progress=pct, step=message):
            raise IngestCancelled("任务记录已删除，停止执行")

    try:
        from .knowledge_base_service import KnowledgeBaseService

        if cancelled():
            raise IngestCancelled("任务在开始前已被取消")

        progress(15, "正在解析并切分文档…")
        result = KnowledgeBaseService.ingest_documents(
            [task["document_id"]],
            task["chunk_size"] if task["chunk_size"] is not None else 600,
            task["chunk_overlap"] if task["chunk_overlap"] is not None else 120,
            task["strategy"] or "auto",
            task_id=task_id,
            progress=progress,
            should_cancel=cancelled,
        )
        if cancelled():
            raise IngestCancelled("任务在写入完成前被取消")
        failed = int((result or {}).get("failed", 0)) if isinstance(result, dict) else 0
        if failed:
            raise RuntimeError(f"{failed} 份文档入库失败，详见文档列表的失败原因")
        complete(task_id)
        return {"status": "completed", "task_id": task_id}
    except IngestCancelled as exc:
        logger.info("入库任务 %s 已取消: %s", task_id, exc)
        return {"status": "cancelled", "message": str(exc)}
    except Exception as exc:  # noqa: BLE001
        logger.error("入库任务 %s 失败: %s", task_id, exc)
        return _handle_failure(task_id, exc)


def _handle_failure(task_id: str, exc: Exception) -> dict:
    task = get_task(task_id)
    if task is None:
        return {"status": "missing"}
    if task["status"] == "cancelled":
        return {"status": "cancelled"}
    attempts = int(task["attempts"] or 0)
    max_attempts = int(task["max_attempts"] or 1)
    message = f"{type(exc).__name__}: {exc}"
    if attempts < max_attempts:
        retry_later(task_id, message, attempts, max_attempts)
        return {"status": "retrying", "message": message}
    fail(task_id, message)
    return {"status": "failed", "message": message}


def run_tasks(task_ids: List[str], max_rounds: Optional[int] = None) -> List[dict]:
    """内联模式：逐条跑完，失败按尝试次数重试（与 worker 的语义一致）。"""
    rounds_limit = int(max_rounds or ingest_settings()["max_attempts"])
    outcomes = []
    for task_id in task_ids:
        for _ in range(rounds_limit):
            if not claim(task_id, f"inline-{os.getpid()}"):
                outcomes.append({"status": "skipped", "task_id": task_id})
                break
            result = run_task(task_id)
            outcomes.append(result)
            if result.get("status") != "retrying":
                break
            time.sleep(0.2)
    return outcomes


# ---------------------------------------------------------------- 查询面


def _doc_names(session, document_ids: List[int]) -> Dict[int, str]:
    if not document_ids:
        return {}
    rows = session.query(Document.id, Document.file_name).filter(Document.id.in_(document_ids)).all()
    return {r[0]: r[1] for r in rows}


def list_tasks(
    limit: int = 20,
    offset: int = 0,
    kb_id: Optional[int] = None,
    status: Optional[str] = None,
    active_only: bool = False,
) -> Dict[str, object]:
    """任务列表（新的在前），带文档名与总数。"""
    with DatabaseFactory.session_scope() as session:
        query = session.query(IngestTask)
        if kb_id is not None:
            query = query.filter(IngestTask.knowledge_base_id == kb_id)
        if status:
            query = query.filter(IngestTask.status == status)
        if active_only:
            query = query.filter(IngestTask.status.in_(ACTIVE))
        total = query.count()
        rows = query.order_by(IngestTask.created_at.desc()).offset(offset).limit(limit).all()
        names = _doc_names(session, [r.document_id for r in rows])
        items = [r.to_dict(names.get(r.document_id, "")) for r in rows]
    return {
        "items": items,
        "total": total,
        "limit": limit,
        "offset": offset,
        "has_more": offset + len(items) < total,
    }


def summary(kb_id: Optional[int] = None) -> Dict[str, object]:
    """任务概览：各状态计数、worker 心跳、模式。

    ``worker_alive`` 的判据是「最近 ``stale_seconds`` 内有一条活动任务的心跳」——
    空闲的 worker 不刷新任何行，所以它**不代表进程存活**，界面文案据此
    说「最近一次心跳」，而不是「worker 在线」。

    ``kb_id`` 与列表接口同一口径：概览与列表必须看同一个库，
    否则卡片说「排队 3 条」而下面的列表一条都没有。
    """
    settings = ingest_settings()
    stale_seconds = int(settings["stale_seconds"])
    deadline = utc_now() - timedelta(seconds=stale_seconds)

    def _scoped(query):
        if kb_id is not None:
            return query.filter(IngestTask.knowledge_base_id == kb_id)
        return query

    with DatabaseFactory.session_scope() as session:
        counts = dict(
            _scoped(session.query(IngestTask.status, func.count(IngestTask.id))).group_by(IngestTask.status).all()
        )
        last_beat = (
            _scoped(session.query(func.max(IngestTask.heartbeat_at)))
            .filter(IngestTask.status.in_(("parsing", "indexing")))
            .scalar()
        )
        stale_count = (
            _scoped(session.query(func.count(IngestTask.id)))
            .filter(
                IngestTask.status.in_(("parsing", "indexing")),
                (IngestTask.heartbeat_at.is_(None)) | (IngestTask.heartbeat_at < deadline),
            )
            .scalar()
        )
    return {
        "mode": settings["mode"],
        "max_attempts": settings["max_attempts"],
        "stale_seconds": stale_seconds,
        "counts": {s: int(counts.get(s, 0)) for s in ("queued", "parsing", "indexing", "completed", "failed", "cancelled")},
        "active": sum(int(counts.get(s, 0)) for s in ACTIVE),
        "stale": int(stale_count or 0),
        "last_heartbeat": last_beat.isoformat() if last_beat else None,
        "worker_alive": bool(last_beat and last_beat >= deadline),
    }
