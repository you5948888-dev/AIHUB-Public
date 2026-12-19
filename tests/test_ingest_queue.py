"""入库队列 + 独立 worker 的守卫（第 149 轮）。

**起因**：入库以前挂在 ``BackgroundTasks`` 上 —— 任务只活在当前进程的内存里。
进程重启、容器滚动更新、API 与 worker 分开部署时，任务凭空消失，
文档状态永远停在 ``processing``，而界面上没有任何入口能看出「它不会再动了」。

本轮换成「落盘的任务表 + 条件领取 + 心跳回收」：

    queued ──领取──▶ parsing ──▶ indexing ──▶ completed
       ▲                │             │
       └── 失败重试 ◀───┴─────────────┴──▶ failed / cancelled

这份文件按**机制**分组守，而不是按函数列一遍：

1. 入队（快照冻结 / 重复入队 / 已删文档）
2. 领取（两个 worker 抢同一条只有一个赢）
3. 失败与重试（次数用尽才判失败；人工重试重置计数）
4. 取消（只动活动任务；删文档时与软删除同一事务）
5. 僵尸回收（心跳超时退回队列，次数用尽判失败）
6. 概览与列表（同一 ``kb_id`` 口径；截断要报总数）
7. 派发（inline / worker / 无 BackgroundTasks）
8. 表与迁移（任务表真的存在，列名是接口在用的那套）
9. 接口（详情 404、重试/取消挂管理员守卫、概览与列表同源）
10. 前端（任务卡真的接线：两个接口、披露文案、按角色渲染）
11. worker 入口（``python -m app.worker`` 的三种用法都在）
"""

from __future__ import annotations

import io
import os
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

INDEX = ROOT / "templates" / "index.html"


# ---------------------------------------------------------------- 夹具


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    """初始化完成的测试客户端（模块级共享一个临时库）。"""
    db_path = tmp_path_factory.mktemp("ingest_db") / "test_ingest.db"
    old_url = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = f"sqlite:///{db_path.as_posix()}"

    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as c:
        yield c

    if old_url is None:
        os.environ.pop("DATABASE_URL", None)
    else:
        os.environ["DATABASE_URL"] = old_url


def _mk_kb(name: str, chunk_size: int = 600, chunk_overlap: int = 120) -> int:
    from app.core.database import DatabaseFactory
    from app.models import KnowledgeBase

    with DatabaseFactory.session_scope() as session:
        kb = KnowledgeBase(
            name=name,
            description="入库队列测试",
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
        )
        session.add(kb)
        session.flush()
        return kb.id


def _mk_doc(kb_id: int | None, name: str, content: str = "队列测试内容", deleted: bool = False) -> int:
    from app.core.database import DatabaseFactory
    from app.models import Document
    from app.utils.helpers import utc_now

    with DatabaseFactory.session_scope() as session:
        row = Document(
            file_name=name,
            knowledge_base_id=kb_id,
            status="completed",
            content=content,
            deleted_at=utc_now() if deleted else None,
        )
        session.add(row)
        session.flush()
        return row.id


@pytest.fixture
def env(client):
    """一个知识库 + 一份文档；用例结束硬删（含任务），避免互相污染。

    用**硬删**而不是软删除：这里验的是队列本身，回收站语义由
    ``test_api.py`` 的删除链路守；残留行会让后面的计数类断言全部串味。
    """
    from app.core.database import DatabaseFactory
    from app.models import Document, IngestTask, KnowledgeBase

    kb_id = _mk_kb("队列库")
    doc_id = _mk_doc(kb_id, "队列文档.md")
    extras: list[int] = []

    class Env:
        kb = kb_id
        doc = doc_id

        @staticmethod
        def new_doc(name: str) -> int:
            extra = _mk_doc(kb_id, name)
            extras.append(extra)
            return extra

        @staticmethod
        def enqueue(**kwargs):
            from app.services import ingest_queue

            return ingest_queue.enqueue([doc_id], **kwargs)

        @staticmethod
        def task(task_id):
            from app.services import ingest_queue

            return ingest_queue.get_task(task_id)

    yield Env

    all_docs = [doc_id, *extras]
    with DatabaseFactory.session_scope() as session:
        session.query(IngestTask).filter(IngestTask.document_id.in_(all_docs)).delete(synchronize_session=False)
        session.query(Document).filter(Document.id.in_(all_docs)).delete(synchronize_session=False)
        session.query(KnowledgeBase).filter(KnowledgeBase.id == kb_id).delete(synchronize_session=False)


def _first_task(env, **kwargs):
    created = env.enqueue(**kwargs)
    assert created, "前置不成立：任务没入队"
    return created[0]


# ---------------------------------------------------------------- 一、入队


class TestEnqueue:
    def test_task_starts_queued_and_the_document_waits(self, env):
        task = _first_task(env)
        assert task["status"] == "queued"
        assert task["progress"] == 0
        assert task["active"] is True
        assert task["status_text"] == "排队中"

        from app.core.database import DatabaseFactory
        from app.models import Document

        with DatabaseFactory.session_scope() as session:
            doc = session.query(Document).filter(Document.id == env.doc).first()
        assert doc.status == "pending", "文档没有回到「等待处理」——界面会显示上一次的结果"

    def test_chunk_params_are_frozen_at_enqueue_time(self, env):
        """排队期间改知识库设置，不能让 worker 用另一套切法。"""
        created = env.enqueue()
        assert created
        assert (created[0]["chunk_size"], created[0]["chunk_overlap"]) == (600, 120)

        from app.core.database import DatabaseFactory
        from app.models import KnowledgeBase

        with DatabaseFactory.session_scope() as session:
            kb = session.query(KnowledgeBase).filter(KnowledgeBase.id == env.kb).first()
            kb.chunk_size = 900
            kb.chunk_overlap = 180

        task = env.task(created[0]["id"])
        assert (task["chunk_size"], task["chunk_overlap"]) == (600, 120), (
            "分块参数没有冻结：排队后改库设置会把已排队的任务换成另一套切法"
        )

    def test_explicit_params_win_over_kb_settings(self, env):
        created = env.enqueue(chunk_size=300, chunk_overlap=30, strategy="fixed")
        assert (created[0]["chunk_size"], created[0]["chunk_overlap"]) == (300, 30)
        assert created[0]["strategy"] == "fixed"

    def test_the_same_document_is_not_queued_twice(self, env):
        assert len(env.enqueue()) == 1
        assert env.enqueue() == [], "双击「重新入库」排出了两条任务"
        from app.core.database import DatabaseFactory
        from app.models import IngestTask

        with DatabaseFactory.session_scope() as session:
            count = session.query(IngestTask).filter(IngestTask.document_id == env.doc).count()
        assert count == 1

    def test_deleted_documents_are_skipped(self, client):
        from app.core.database import DatabaseFactory
        from app.models import IngestTask
        from app.services import ingest_queue

        kb_id = _mk_kb("已删文档库")
        doc_id = _mk_doc(kb_id, "已删.md", deleted=True)
        try:
            assert ingest_queue.enqueue([doc_id]) == []
            with DatabaseFactory.session_scope() as session:
                assert session.query(IngestTask).filter(IngestTask.document_id == doc_id).count() == 0
        finally:
            from app.models import Document, KnowledgeBase

            with DatabaseFactory.session_scope() as session:
                session.query(Document).filter(Document.id == doc_id).delete(synchronize_session=False)
                session.query(KnowledgeBase).filter(KnowledgeBase.id == kb_id).delete(synchronize_session=False)


# ---------------------------------------------------------------- 二、领取


class TestClaimIsConditional:
    def test_only_one_worker_wins_the_claim(self, env):
        from app.services import ingest_queue

        task_id = _first_task(env)["id"]
        assert ingest_queue.claim(task_id, "worker-a") is True
        assert ingest_queue.claim(task_id, "worker-b") is False, "同一条任务被两个 worker 领走了"

        task = env.task(task_id)
        assert task["status"] == "parsing"
        assert task["worker_id"] == "worker-a"
        assert task["attempts"] == 1, "领取没有计一次尝试（重试次数会永远用不完）"

    def test_concurrent_claims_have_exactly_one_winner(self, env):
        """判据是 ``UPDATE ... WHERE status='queued'`` 的受影响行数。

        单线程连续调两次只证明「第二次被拒」；真正会出事的是两个进程
        读到同一行都以为自己是赢家 —— 用线程同时发起来复现这个竞争。
        """
        from app.services import ingest_queue

        task_id = _first_task(env)["id"]
        barrier = threading.Barrier(6)
        wins: list[bool] = []

        def try_claim(index: int) -> None:
            barrier.wait()
            wins.append(ingest_queue.claim(task_id, f"worker-{index}"))

        threads = [threading.Thread(target=try_claim, args=(i,)) for i in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)

        assert len(wins) == 6, "有线程没跑完"
        assert wins.count(True) == 1, f"并发领取出现了 {wins.count(True)} 个赢家"

    def test_claim_next_takes_the_oldest_and_says_when_empty(self, env):
        from datetime import timedelta

        from app.core.database import DatabaseFactory
        from app.models import IngestTask
        from app.services import ingest_queue
        from app.utils.helpers import utc_now

        second_doc = env.new_doc("队列文档二.md")
        created = ingest_queue.enqueue([env.doc, second_doc])
        assert len(created) == 2
        by_doc = {t["document_id"]: t["id"] for t in created}

        # created_at 的快照值不参与判据：显式拉开两秒，免得同微秒入队让顺序不确定
        now = utc_now()
        with DatabaseFactory.session_scope() as session:
            session.query(IngestTask).filter(IngestTask.id == by_doc[env.doc]).update(
                {IngestTask.created_at: now - timedelta(seconds=2)}, synchronize_session=False
            )
            session.query(IngestTask).filter(IngestTask.id == by_doc[second_doc]).update(
                {IngestTask.created_at: now - timedelta(seconds=1)}, synchronize_session=False
            )

        assert ingest_queue.claim_next("worker-a") == by_doc[env.doc], "领取顺序不是先进先出"
        assert ingest_queue.claim_next("worker-b") == by_doc[second_doc]

        with DatabaseFactory.session_scope() as session:
            session.query(IngestTask).filter(IngestTask.document_id.in_([env.doc, second_doc])).update(
                {IngestTask.status: "completed"}, synchronize_session=False
            )
        assert ingest_queue.claim_next("worker-c") is None


# ---------------------------------------------------------------- 三、失败与重试


class TestFailureAndRetry:
    def test_failure_requeues_until_attempts_run_out(self, env):
        from app.services import ingest_queue

        task_id = _first_task(env, max_attempts=2)["id"]

        assert ingest_queue.claim(task_id, "worker-a")
        result = ingest_queue._handle_failure(task_id, RuntimeError("解析器崩了"))
        assert result["status"] == "retrying"
        task = env.task(task_id)
        assert task["status"] == "queued"
        assert task["progress"] == 0
        assert "解析器崩了" in task["error_message"]

        assert ingest_queue.claim(task_id, "worker-a")
        result = ingest_queue._handle_failure(task_id, RuntimeError("又崩了"))
        assert result["status"] == "failed"
        task = env.task(task_id)
        assert task["status"] == "failed"
        assert task["attempts"] == 2
        assert task["finished_at"], "失败的任务没有结束时间"
        assert "又崩了" in task["error_message"], "最后一次失败原因被前面的覆盖了"

    def test_manual_retry_resets_attempts_and_clears_the_error(self, env):
        from app.services import ingest_queue

        task_id = _first_task(env, max_attempts=1)["id"]
        assert ingest_queue.claim(task_id, "worker-a")
        ingest_queue._handle_failure(task_id, RuntimeError("一次就死"))
        assert env.task(task_id)["status"] == "failed"

        result = ingest_queue.retry(task_id)
        assert result["ok"] is True
        task = env.task(task_id)
        assert task["status"] == "queued"
        assert task["attempts"] == 0, "人工重试没有重置尝试次数——一领就又判失败"
        assert task["error_message"] == ""
        assert task["worker_id"] == ""

    def test_manual_retry_refuses_running_and_missing_tasks(self, env):
        from app.services import ingest_queue

        task_id = _first_task(env)["id"]
        assert ingest_queue.claim(task_id, "worker-a")
        assert ingest_queue.retry(task_id)["ok"] is False
        assert ingest_queue.retry("0" * 32)["ok"] is False

    def test_manual_retry_refuses_a_deleted_document(self, env):
        from app.core.database import DatabaseFactory
        from app.models import Document
        from app.services import ingest_queue
        from app.utils.helpers import utc_now

        task_id = _first_task(env)["id"]
        ingest_queue.fail(task_id, "先失败")
        with DatabaseFactory.session_scope() as session:
            doc = session.query(Document).filter(Document.id == env.doc).first()
            doc.deleted_at = utc_now()

        result = ingest_queue.retry(task_id)
        assert result["ok"] is False
        assert "删除" in result["message"], f"没说清为什么不能重试：{result}"


# ---------------------------------------------------------------- 四、取消


class TestCancel:
    def test_cancel_moves_an_active_task_to_cancelled(self, env):
        from app.services import ingest_queue

        task_id = _first_task(env)["id"]
        assert ingest_queue.is_cancelled(task_id) is False
        assert ingest_queue.cancel(task_id, "管理员手动取消") is True
        assert ingest_queue.is_cancelled(task_id) is True
        task = env.task(task_id)
        assert task["status"] == "cancelled"
        assert task["finished_at"]

    def test_cancel_leaves_terminal_tasks_alone(self, env):
        """已完成是历史事实 —— 取消它等于篡改记录。"""
        from app.services import ingest_queue

        task_id = _first_task(env)["id"]
        ingest_queue.complete(task_id)
        assert ingest_queue.cancel(task_id) is False
        assert env.task(task_id)["status"] == "completed"

    def test_cancel_for_document_works_inside_the_callers_transaction(self, env):
        """删文档与取消任务必须同一事务。

        第 149 轮实测：``cancel_for_document`` 自己开第二个写事务时，
        外层的软删除事务正握着 SQLite 写锁 → ``database is locked`` →
        删除接口 500。这里用调用方的事务调它，成功即证明不再另开连接。
        """
        from app.core.database import DatabaseFactory
        from app.models import IngestTask
        from app.services import ingest_queue

        task_id = _first_task(env)["id"]
        with DatabaseFactory.session_scope() as session:
            changed = ingest_queue.cancel_for_document(env.doc, session=session)
            assert changed == 1
            inside = (
                session.query(IngestTask.status).filter(IngestTask.id == task_id).scalar()
            )
            assert inside == "cancelled", "取消没有落进调用方的事务"
            # 撤销这次事务：取消若另开了连接，它已经独立提交，撤不回去
            session.rollback()

        assert env.task(task_id)["status"] == "queued", "取消没有跟着删除事务一起回滚"

        assert ingest_queue.cancel_for_document(env.doc) == 1
        # 再调一次不再重复计数（已经没有活动任务了）
        assert ingest_queue.cancel_for_document(env.doc) == 0

    def test_deleting_a_document_through_the_api_cancels_its_task(self, client):
        """端到端：这就是第 149 轮那个 500 的现场。"""
        from app.core.database import DatabaseFactory
        from app.models import Document, IngestTask, KnowledgeBase
        from app.services import ingest_queue

        kb_id = _mk_kb("删除联调库")
        doc_id = _mk_doc(kb_id, "待删文档.md")
        created = ingest_queue.enqueue([doc_id])
        assert created
        try:
            resp = client.delete(f"/api/knowledge-base/documents/{doc_id}")
            assert resp.status_code == 200, resp.text
            with DatabaseFactory.session_scope() as session:
                task = session.query(IngestTask).filter(IngestTask.document_id == doc_id).first()
                doc = session.query(Document).filter(Document.id == doc_id).first()
            assert task.status == "cancelled", "文档删了，任务还活着"
            assert doc.deleted_at is not None
        finally:
            with DatabaseFactory.session_scope() as session:
                session.query(IngestTask).filter(IngestTask.document_id == doc_id).delete(synchronize_session=False)
                session.query(Document).filter(Document.id == doc_id).delete(synchronize_session=False)
                session.query(KnowledgeBase).filter(KnowledgeBase.id == kb_id).delete(synchronize_session=False)


# ---------------------------------------------------------------- 五、僵尸回收


def _age_heartbeat(task_id: str, seconds: int = 3600) -> None:
    from datetime import timedelta

    from app.core.database import DatabaseFactory
    from app.models import IngestTask
    from app.utils.helpers import utc_now

    with DatabaseFactory.session_scope() as session:
        session.query(IngestTask).filter(IngestTask.id == task_id).update(
            {IngestTask.heartbeat_at: utc_now() - timedelta(seconds=seconds)},
            synchronize_session=False,
        )


class TestStaleReaping:
    def test_stale_task_returns_to_the_queue(self, env):
        from app.services import ingest_queue

        task_id = _first_task(env, max_attempts=3)["id"]
        assert ingest_queue.claim(task_id, "worker-a")
        _age_heartbeat(task_id)

        assert ingest_queue.reap_stale(stale_seconds=60) == 1
        task = env.task(task_id)
        assert task["status"] == "queued"
        assert task["worker_id"] == ""
        assert task["progress"] == 0
        assert "心跳" in task["step_message"], "用户看不出它为什么退回了队列"

    def test_stale_task_without_attempts_left_fails(self, env):
        from app.services import ingest_queue

        task_id = _first_task(env, max_attempts=1)["id"]
        assert ingest_queue.claim(task_id, "worker-a")
        _age_heartbeat(task_id)

        assert ingest_queue.reap_stale(stale_seconds=60) == 1
        task = env.task(task_id)
        assert task["status"] == "failed", "次数用尽还退回队列 —— 会无限重试"
        assert task["finished_at"]

    def test_fresh_heartbeat_is_not_reaped(self, env):
        from app.services import ingest_queue

        task_id = _first_task(env)["id"]
        assert ingest_queue.claim(task_id, "worker-a")
        assert ingest_queue.reap_stale(stale_seconds=300) == 0
        assert env.task(task_id)["status"] == "parsing"


# ---------------------------------------------------------------- 六、概览与列表


class TestSummaryAndListAgree:
    def test_summary_is_scoped_to_the_requested_kb(self, client):
        from app.core.database import DatabaseFactory
        from app.models import Document, IngestTask, KnowledgeBase
        from app.services import ingest_queue

        kb_a = _mk_kb("口径甲库")
        kb_b = _mk_kb("口径乙库")
        doc_a = _mk_doc(kb_a, "甲.md")
        doc_b = _mk_doc(kb_b, "乙.md")
        try:
            ingest_queue.enqueue([doc_a])
            ingest_queue.enqueue([doc_b])
            a = ingest_queue.summary(kb_id=kb_a)
            b = ingest_queue.summary(kb_id=kb_b)
            assert a["counts"]["queued"] == 1
            assert b["counts"]["queued"] == 1
            assert a["active"] == 1
            # 列表必须与概览同一口径
            listed = ingest_queue.list_tasks(kb_id=kb_a)
            assert listed["total"] == 1
            assert listed["items"][0]["document_id"] == doc_a
        finally:
            with DatabaseFactory.session_scope() as session:
                session.query(IngestTask).filter(IngestTask.document_id.in_([doc_a, doc_b])).delete(
                    synchronize_session=False
                )
                session.query(Document).filter(Document.id.in_([doc_a, doc_b])).delete(synchronize_session=False)
                session.query(KnowledgeBase).filter(KnowledgeBase.id.in_([kb_a, kb_b])).delete(
                    synchronize_session=False
                )

    def test_list_reports_total_and_has_more(self, env):
        from app.services import ingest_queue

        for index in range(3):
            env.enqueue()
            if index < 2:
                # 同一文档不能重复入队 —— 用完就结束，让下一次能再入一条
                task_id = ingest_queue.list_tasks(kb_id=env.kb, limit=1)["items"][0]["id"]
                ingest_queue.complete(task_id)

        page1 = ingest_queue.list_tasks(kb_id=env.kb, limit=2)
        assert page1["total"] == 3
        assert len(page1["items"]) == 2
        assert page1["has_more"] is True

        page2 = ingest_queue.list_tasks(kb_id=env.kb, limit=2, offset=2)
        assert len(page2["items"]) == 1
        assert page2["has_more"] is False

    def test_active_only_filters_terminal_tasks(self, env):
        from app.services import ingest_queue

        task_id = _first_task(env)["id"]
        assert ingest_queue.list_tasks(kb_id=env.kb, active_only=True)["total"] == 1
        ingest_queue.complete(task_id)
        assert ingest_queue.list_tasks(kb_id=env.kb, active_only=True)["total"] == 0
        assert ingest_queue.list_tasks(kb_id=env.kb, status="completed")["total"] == 1


# ---------------------------------------------------------------- 七、派发


class _FakeBackground:
    def __init__(self) -> None:
        self.tasks = []

    def add_task(self, func, *args, **kwargs) -> None:  # noqa: ANN001
        self.tasks.append((func, args, kwargs))


class TestDispatch:
    def test_no_tasks_is_none(self):
        from app.services import ingest_queue

        assert ingest_queue.dispatch(None, []) == "none"

    def test_inline_mode_schedules_a_background_run(self):
        from app.services import ingest_queue

        bg = _FakeBackground()
        assert ingest_queue.dispatch(bg, ["x" * 32]) == "inline"
        assert len(bg.tasks) == 1
        assert bg.tasks[0][0] is ingest_queue.run_tasks

    def test_worker_mode_leaves_the_task_for_the_worker(self):
        from app.core.config import ConfigFactory
        from app.services import ingest_queue

        cfg = ConfigFactory()
        old = cfg.get("ingest.mode")
        cfg.set("ingest.mode", "worker")
        try:
            assert ingest_queue.queue_mode() == "worker"
            assert ingest_queue.dispatch(_FakeBackground(), ["x" * 32]) == "queued"
        finally:
            cfg.set("ingest.mode", old if old is not None else "inline")

    def test_no_background_tasks_means_queued(self):
        from app.services import ingest_queue

        assert ingest_queue.dispatch(None, ["x" * 32]) == "queued"

    def test_unknown_mode_falls_back_to_inline(self):
        from app.core.config import ConfigFactory
        from app.services import ingest_queue

        cfg = ConfigFactory()
        old = cfg.get("ingest.mode")
        cfg.set("ingest.mode", "celery")
        try:
            assert ingest_queue.queue_mode() == "inline", "拼错的模式会让任务永远没人领"
        finally:
            cfg.set("ingest.mode", old if old is not None else "inline")


# ---------------------------------------------------------------- 八、表与接口


class TestTaskTableAndApi:
    def test_the_task_table_really_exists(self, client):
        from app.core.database import DatabaseFactory
        from app.models import IngestTask

        with DatabaseFactory.session_scope() as session:
            # 表不存在时这里会抛 OperationalError —— 迁移没跑或模型没进 Base
            session.query(IngestTask).count()

        columns = {c.name for c in IngestTask.__table__.columns}
        for required in ("status", "attempts", "max_attempts", "heartbeat_at", "chunk_size", "chunk_overlap"):
            assert required in columns, f"任务表缺列 {required} —— 重试/回收/快照都会失效"

    def test_task_detail_returns_the_snapshot_or_404(self, client, env):
        task_id = _first_task(env)["id"]
        resp = client.get(f"/api/knowledge-base/tasks/{task_id}")
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert data["id"] == task_id
        assert data["file_name"] == "队列文档.md"
        assert data["chunk_size"] == 600
        assert data["status_text"] == "排队中"

        assert client.get("/api/knowledge-base/tasks/" + "0" * 32).status_code == 404

    def test_summary_and_list_endpoints_share_the_kb_scope(self, client, env):
        _first_task(env)
        sum_resp = client.get(f"/api/knowledge-base/tasks/summary?kb_id={env.kb}")
        list_resp = client.get(f"/api/knowledge-base/tasks?limit=20&kb_id={env.kb}")
        assert sum_resp.status_code == 200, sum_resp.text
        assert list_resp.status_code == 200, list_resp.text
        summary = sum_resp.json()["data"]
        listing = list_resp.json()["data"]
        assert summary["counts"]["queued"] == listing["total"] == 1
        assert summary["mode"] in ("inline", "worker")
        assert "stale_seconds" in summary

    def test_retry_and_cancel_are_wired_to_require_admin(self, client):
        """结构判据：守卫挂在路由依赖树上，而不是靠注释。

        行为面的 403（真普通账号）由 ``test_permissions.py`` 的
        「每个管理接口都要 403」整表覆盖；这里只钉住这两条**新**路由
        确实在依赖树里挂着 ``require_admin`` —— 漏挂时那条整表用例
        会因为没登记而放过它。
        """
        from app.main import app
        # 直接遍历 app.routes 数不到 include_router 里的路由（惰性包装），
        # 用权限尺子那份展开器，免得这里变成一条永远为空的断言。
        from tests.test_permissions import _all_routes, _dep_names

        guarded = {
            r.path
            for r in _all_routes(app)
            if "POST" in (r.methods or set()) and "require_admin" in _dep_names(r.dependant)
        }
        for path in (
            "/api/knowledge-base/tasks/{task_id}/retry",
            "/api/knowledge-base/tasks/{task_id}/cancel",
        ):
            assert path in guarded, f"{path} 没有挂 require_admin"

    def test_the_list_is_registered_as_a_disclosed_limited_site(self):
        """任务卡用 ``limit=20`` 且会截断 —— 必须在前端条数登记表里。"""
        from tests.test_frontend_list_limits import DISCLOSURE_TEXT, LIMIT_SITES

        assert ("/api/knowledge-base/tasks", 20) in LIMIT_SITES
        assert "只显示最近" in DISCLOSURE_TEXT


# ---------------------------------------------------------------- 九、前端接线


def _index() -> str:
    return io.open(INDEX, encoding="utf-8").read()


class TestFrontendTaskCard:
    def test_the_card_and_its_containers_exist(self):
        src = _index()
        for anchor in ('id="kbTaskSub"', 'id="kbTaskStats"', 'id="kbTaskTb"', 'id="kbTaskMsg"'):
            assert anchor in src, f"任务卡缺容器 {anchor}"

    def test_the_card_reads_both_summary_and_list_with_the_same_kb(self):
        src = _index()
        start = src.find("window.kbLoadTasks=async opts=>{")
        assert start > 0, "找不到 kbLoadTasks"
        seg = src[start : start + 2200]
        assert "/api/knowledge-base/tasks/summary" in seg
        assert "/api/knowledge-base/tasks?limit=20" in seg
        # 概览拼的是 q（含 kb_id），列表自己再拼一次 —— 两处都要带上当前库
        assert "tasks/summary'+q" in seg, "概览没有带当前知识库"
        assert "&kb_id=${kbCurrent}" in seg, "列表没有带当前知识库"

    def test_results_from_a_stale_page_are_dropped(self):
        """慢请求回来时用户可能已经切页 —— 拿旧页码的结果覆盖新页就是串屏。"""
        src = _index()
        start = src.find("window.kbLoadTasks=async opts=>{")
        seg = src[start : start + 2600]
        assert "token!==afPageSeq" in seg
        assert "afOnPage('kb')" in seg

    def test_failure_state_is_distinct_from_empty(self):
        """「读取失败」和「还没有任务」要说两句不同的话。"""
        src = _index()
        start = src.find("window.kbLoadTasks=async opts=>{")
        seg = src[start : start + 2600]
        assert "errBox(e,'重试','kbLoadTasks()')" in seg, "失败时没有重试入口"

    def test_truncation_is_disclosed_with_the_real_total(self):
        src = _index()
        start = src.find("window.kbRenderTasks=sum=>{")
        seg = src[start : start + 3200]
        # 披露必须**由截断触发**：无条件写一句「只显示最近」同样是假话
        assert "kbTaskHasMore?`只显示最近" in seg
        assert "kbTaskTotal" in seg

    def test_retry_and_cancel_render_only_for_admins(self):
        src = _index()
        start = src.find("window.kbRenderTasks=sum=>{")
        seg = src[start : start + 3200]
        assert "const admin=afIsAdmin();" in seg
        assert "canRetry=admin&&!active" in seg
        assert "canCancel=admin&&active" in seg
        # 点击函数自己也要再判一次：DOM 可以被手工改出来
        for fn in ("window.kbTaskRetry=async id=>{", "window.kbTaskCancel=async id=>{"):
            i = src.find(fn)
            assert i > 0, f"找不到 {fn}"
            assert "if(!afIsAdmin())return;" in src[i : i + 300], f"{fn} 没有运行时角色判据"

    def test_polling_is_cleared_and_only_runs_while_active(self):
        src = _index()
        start = src.find("function kbTaskSchedulePoll(){")
        assert start > 0
        seg = src[start : start + 400]
        assert "clearTimeout(kbTaskTimer)" in seg, "旧定时器没清 —— 会越轮询越多"
        assert "if(!busy)return;" in seg, "没有活动任务还在轮询"
        assert "afOnPage('kb')" in seg, "离开页面后还在拉任务"

    def test_the_pending_task_explanation_names_the_worker_mode(self):
        """界面必须说清「任务为什么一直排队」以及怎么解决。"""
        src = _index()
        assert "python -m app.worker" in src
        assert "ingest.mode" in src


# ---------------------------------------------------------------- 十、worker 入口


class TestWorkerEntrypoint:
    def test_the_worker_module_has_three_ways_to_run(self):
        src = io.open(ROOT / "app" / "worker.py", encoding="utf-8").read()
        for flag in ('"--once"', '"--reap"', '"--concurrency"'):
            assert flag in src, f"worker 缺 {flag}"

    def test_bootstrap_upgrades_the_schema_first(self):
        """worker 可能先于 API 启动 —— 它自己得会把库升到最新。"""
        src = io.open(ROOT / "app" / "worker.py", encoding="utf-8").read()
        i = src.find("def bootstrap()")
        assert i > 0
        seg = src[i : i + 500]
        assert "upgrade_database()" in seg
        assert "LoggerFactory.initialize_from_config()" in seg

    def test_worker_reaps_stale_tasks_periodically(self):
        src = io.open(ROOT / "app" / "worker.py", encoding="utf-8").read()
        i = src.find("def run_loop(")
        assert i > 0
        seg = src[i : i + 900]
        assert "reap_stale()" in seg
        assert "time.time() + 30" in seg, "没有周期回收：被 kill -9 的任务会永远卡住"

    def test_sigterm_stops_the_loop_after_the_current_task(self):
        src = io.open(ROOT / "app" / "worker.py", encoding="utf-8").read()
        assert "signal.SIGTERM" in src
        assert "signal.SIGINT" in src
        i = src.find("def _stop(")
        assert i > 0 and "stop.set()" in src[i : i + 200]
