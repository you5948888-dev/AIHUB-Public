"""知识库管理API路由。"""

import json
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func

from ..core import BaseException, ExceptionFactory, get_logger, model_timeout
from ..core.auth import get_current_user, require_admin
from ..core.file_lock import exclusive_lock
from ..core.http_client import borrow_async_client
from ..core.database import DatabaseFactory
from ..core.provider_settings import chat_completions_url
from ..core.supported_formats import describe as describe_formats
from ..models import (
    DEFAULT_KB_ID,
    INDEX_QUESTION_SOURCES,
    Document,
    KBCTagLink,
    KBIndexQuestion,
    KBIndexQuestionLink,
    KnowledgeBase,
)
from ..models.analysis import Tag
from ..services.knowledge_base_service import KnowledgeBaseService
from ..services import ingest_queue
from ..utils.sorting import apply_sort

logger = get_logger(__name__)

router = APIRouter(prefix="/api/knowledge-base", tags=["知识库管理"])

# 单批次最多上传文件数，防止一次请求拖垮解析队列
MAX_FILES_PER_BATCH = 20


def ensure_default_kb() -> int:
    """确保内置默认知识库存在，返回其 ID。

    历史文档没有归属字段（``knowledge_base_id`` 为空），
    统一视为默认库的文档，这样界面上不会出现「无主」数据。
    """
    try:
        with DatabaseFactory.session_scope() as session:
            kb = session.query(KnowledgeBase).filter(KnowledgeBase.is_default == 1).first()
            if kb:
                return kb.id
            # 优先复用 ID 为 1 的空位，避免默认库 ID 漂移
            existing = session.query(KnowledgeBase).filter(KnowledgeBase.id == DEFAULT_KB_ID).first()
            if existing:
                existing.is_default = 1
                session.flush()
                return existing.id
            kb = KnowledgeBase(
                name="默认知识库",
                description="内置知识库，用于承接未指定归属的文档",
                is_default=1,
            )
            session.add(kb)
            session.flush()
            return kb.id
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"初始化默认知识库失败: {exc}")
        return DEFAULT_KB_ID


@router.post("/upload", summary="上传文档到知识库")
async def upload_documents(
    background_tasks: BackgroundTasks,
    files: List[UploadFile] = File(..., description=f"支持 {describe_formats()}"),
    kb_id: Optional[int] = Query(None, description="归属知识库；不传则挂到默认库"),
    defer: bool = Query(
        False,
        description="true 时只落盘不入库，等确认分块参数后再入库（配合 chunk-preview）",
    ),
):
    """接收上传文件：落盘并创建记录后立即返回。

    默认直接后台入库；``defer=true`` 时停在「待确认」状态，
    用户可以在分块预览界面调好策略与块大小，确认后再正式入库。
    """
    if len(files) > MAX_FILES_PER_BATCH:
        raise ExceptionFactory.validation(f"单批次最多上传 {MAX_FILES_PER_BATCH} 个文件")

    try:
        payload = [(f.filename or "unnamed", await f.read()) for f in files]
        documents = KnowledgeBaseService.save_uploads(payload, knowledge_base_id=kb_id)

        if defer:
            # 标记为待确认：不会被后台任务捞走，也不会出现在检索结果里
            with DatabaseFactory.session_scope() as session:
                for item in documents:
                    row = session.query(Document).filter(Document.id == item["id"]).first()
                    if row:
                        row.status = "staged"
                        session.flush()
                        item["status"] = "staged"  # 返回值同步，否则前端仍显示 pending
            return {
                "status": "success",
                "data": documents,
                "message": f"已接收 {len(documents)} 个文件，请确认分块参数后入库",
            }

        tasks = ingest_queue.enqueue([d["id"] for d in documents])
        mode = ingest_queue.dispatch(background_tasks, [t["id"] for t in tasks])
        return {
            "status": "success",
            "data": documents,
            "tasks": tasks,
            "mode": mode,
            "message": (
                f"已接收 {len(documents)} 个文件，后台解析入库中"
                if mode != "queued"
                else f"已接收 {len(documents)} 个文件，已加入入库队列，等待 worker 处理"
            ),
        }
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"上传文档失败: {e}")
        raise ExceptionFactory.business(f"上传文档失败: {e}")


@router.post("/reindex", summary="重新入库文档", dependencies=[Depends(require_admin)])
def reindex_documents(
    background_tasks: BackgroundTasks,
    status: str = Query("failed", description="要重试的文档状态，多个用逗号分隔"),
    ids: Optional[str] = Query(None, description="指定文档 ID，多个用逗号分隔；传了则忽略 status"),
):
    """把待重试的文档重新走一遍解析入库流程。

    **要求管理员权限**：这是**破坏性**的批量操作——会先把目标文档的
    已入库段落清掉再重算，对所有使用这个知识库的人生效。

    典型场景：向量服务临时故障导致批量入库失败，服务恢复后一键重试——
    原始文件仍在 knowledge_base/uploads/，无需重新上传。

    状态流转与上传一致：pending → processing → completed/failed，
    前端可通过轮询文档列表观察进度。
    """
    id_list: Optional[List[int]] = None
    if ids:
        try:
            id_list = [int(x.strip()) for x in ids.split(",") if x.strip()]
        except ValueError:
            # 用领域异常而非 HTTPException：全局处理器会统一映射为 {"message": ...}
            raise ExceptionFactory.validation("ids 必须是逗号分隔的整数")
        if not id_list:
            raise ExceptionFactory.validation("ids 解析结果为空")

    statuses = [s.strip() for s in status.split(",") if s.strip()] or ["failed"]

    try:
        target_ids = KnowledgeBaseService.reset_for_reindex(statuses=statuses, ids=id_list)
        if not target_ids:
            return {
                "status": "success",
                "data": {"count": 0, "document_ids": []},
                "message": "没有匹配的文档需要重新入库",
            }

        tasks = ingest_queue.enqueue(target_ids)
        mode = ingest_queue.dispatch(background_tasks, [t["id"] for t in tasks])
        return {
            "status": "success",
            "data": {"count": len(target_ids), "document_ids": target_ids, "tasks": tasks, "mode": mode},
            "message": (
                f"已提交 {len(target_ids)} 个文档重新入库，后台处理中"
                if mode != "queued"
                else f"已提交 {len(target_ids)} 个文档，已加入入库队列，等待 worker 处理"
            ),
        }
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"重新入库失败: {e}")
        raise HTTPException(status_code=400, detail=str(e))


def _embedding_dimension_of(session, item: dict):
    """取知识库实际使用的向量维度。

    刻意不 import ``rag.indexing``——那个模块顶层就 import torch，
    在未装 torch 的环境下会把整个知识库接口拖挂。
    这里只依赖模型配置表与维度推断，轻量且无副作用。
    """
    from ..core.provider_settings import embed_settings
    from ..models.model_provider import ModelProvider, guess_dimension

    model = item.get("embedding_model") or ""
    if model:
        row = (
            session.query(ModelProvider).filter(ModelProvider.kind == "embedding", ModelProvider.model == model).first()
        )
        if row and row.dimension:
            return row.dimension
        return guess_dimension(model)

    return guess_dimension(embed_settings().get("model") or "")


def _kb_tag_ids(session, kb_id: int) -> List[int]:
    """某个知识库绑定的标签 id（按绑定时间升序）。"""
    rows = (
        session.query(KBCTagLink)
        .filter(KBCTagLink.knowledge_base_id == kb_id)
        .order_by(KBCTagLink.id.asc())
        .all()
    )
    return [r.tag_id for r in rows]


def _kb_tags_of(session, kb_ids: List[int]) -> Dict[int, List[dict]]:
    """批量取「知识库 → 标签列表」，避免列表页 N+1 查询。"""
    if not kb_ids:
        return {}
    links = session.query(KBCTagLink).filter(KBCTagLink.knowledge_base_id.in_(kb_ids)).all()
    if not links:
        return {}
    tag_ids = sorted({l.tag_id for l in links})
    tags = {t.id: t.name for t in session.query(Tag).filter(Tag.id.in_(tag_ids)).all()}
    out: Dict[int, List[dict]] = {}
    for l in links:
        if l.tag_id in tags:
            out.setdefault(l.knowledge_base_id, []).append({"id": l.tag_id, "name": tags[l.tag_id]})
    return out


def _kb_set_tags(session, kb_id: int, tag_ids: Optional[List[int]]) -> None:
    """整体替换某个知识库的标签绑定。

    ``None`` = 不动（更新时没传这个字段）；``[]`` = 清空。
    只认真实存在的标签 id，避免绑到已删的标签上留下悬空引用。
    """
    if tag_ids is None:
        return
    wanted = [int(t) for t in dict.fromkeys(tag_ids) if str(t).strip() != ""]
    valid = set()
    if wanted:
        valid = {t.id for t in session.query(Tag).filter(Tag.id.in_(wanted)).all()}
    session.query(KBCTagLink).filter(KBCTagLink.knowledge_base_id == kb_id).delete(
        synchronize_session=False
    )
    for tid in wanted:
        if tid in valid:
            session.add(KBCTagLink(knowledge_base_id=kb_id, tag_id=tid))


@router.get("/bases", summary="知识库列表")
def list_knowledge_bases():
    """列出全部知识库。

    首次调用时会确保内置默认库存在——历史文档没有归属字段，
    统一挂到默认库下，避免出现「无主文档」。
    """
    try:
        ensure_default_kb()
        with DatabaseFactory.session_scope() as session:
            rows = (
                session.query(KnowledgeBase)
                .order_by(KnowledgeBase.is_default.desc(), KnowledgeBase.created_at.asc())
                .all()
            )
            items = [r.to_dict() for r in rows]
            # 第 199 轮：「标签」列 —— 一次批量查，避免 N+1
            tag_map = _kb_tags_of(session, [it["id"] for it in items])
            for it in items:
                it["tags"] = tag_map.get(it["id"], [])
            # 文档数实时统计，避免依赖可能失准的冗余字段
            for item in items:
                item["doc_count"] = session.query(Document).filter(Document.knowledge_base_id == item["id"]).count()
                # 字符数按正文实际长度统计（软删的不算）：列表页要回答
                # 「这个库到底装了多少东西」，文件大小会被 PDF 里的图片撑大。
                item["char_count"] = int(
                    session.query(func.coalesce(func.sum(func.length(Document.content)), 0))
                    .filter(
                        Document.knowledge_base_id == item["id"],
                        Document.deleted_at.is_(None),
                    )
                    .scalar()
                    or 0
                )
                item["pending_count"] = (
                    session.query(Document)
                    .filter(Document.knowledge_base_id == item["id"], Document.status.in_(["pending", "processing"]))
                    .count()
                )
                # 向量模型与维度：界面上要显示「这个库用哪个模型、多少维」，
                # 维度不同是不能共用向量集合的，必须让用户看得见
                item["embedding_dimension"] = _embedding_dimension_of(session, item)
                item["embedding_model_effective"] = item["embedding_model"] or ""
                if not item["embedding_model_effective"]:
                    from ..core.provider_settings import embed_settings

                    item["embedding_model_effective"] = embed_settings().get("model") or ""
                    item["embedding_follows_global"] = True
                else:
                    item["embedding_follows_global"] = False
            # 归属为空的历史文档也算进默认库
            orphan = session.query(Document).filter(Document.knowledge_base_id.is_(None)).count()
            if orphan and items:
                default = next((i for i in items if i["is_default"]), items[0])
                default["doc_count"] += orphan
                default["char_count"] += int(
                    session.query(func.coalesce(func.sum(func.length(Document.content)), 0))
                    .filter(Document.knowledge_base_id.is_(None), Document.deleted_at.is_(None))
                    .scalar()
                    or 0
                )
                default["orphan_count"] = orphan
        return {"status": "success", "data": {"items": items, "total": len(items)}}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"查询知识库失败: {exc}")
        raise ExceptionFactory.database_error(f"查询知识库失败: {exc}")


class KnowledgeBaseCreate(BaseModel):
    """创建知识库。"""

    name: str = Field(..., min_length=1, max_length=200)
    description: Optional[str] = None
    embedding_model: Optional[str] = Field(None, max_length=100)
    chunk_size: int = Field(500, ge=100, le=4000)
    chunk_overlap: int = Field(50, ge=0, le=1000)
    # 第 199 轮：列表里的「标签」列（多对多，绑 analysis_tags 里的标签）
    tag_ids: Optional[List[int]] = None
    # 第 207 轮：参考站「生成段落索引问题」——none / full / segment
    index_question_mode: Optional[str] = Field(None, pattern="^(none|full|segment)$")


class KnowledgeBaseUpdate(BaseModel):
    """更新知识库。"""

    name: Optional[str] = Field(None, min_length=1, max_length=200)
    description: Optional[str] = None
    embedding_model: Optional[str] = Field(None, max_length=100)
    chunk_size: Optional[int] = Field(None, ge=100, le=4000)
    chunk_overlap: Optional[int] = Field(None, ge=0, le=1000)
    tag_ids: Optional[List[int]] = None
    index_question_mode: Optional[str] = Field(None, pattern="^(none|full|segment)$")
    status: Optional[str] = None


@router.post("/bases", summary="创建知识库")
def create_knowledge_base(payload: KnowledgeBaseCreate, user: Optional[Dict[str, Any]] = Depends(get_current_user)):
    """创建知识库，名称不可重复。

    第 198 轮：顺手记下创建人（参考站列表有「创建人」列）。鉴权关闭时
    ``user`` 为 None，这一列就留空、界面显示「—」，不编一个名字出来。
    """
    try:
        with DatabaseFactory.session_scope() as session:
            exists = session.query(KnowledgeBase).filter(KnowledgeBase.name == payload.name.strip()).first()
            if exists:
                raise ExceptionFactory.validation(f"知识库名称已存在: {payload.name}")
            kb = KnowledgeBase(
                name=payload.name.strip(),
                description=(payload.description or "").strip() or None,
                embedding_model=(payload.embedding_model or "").strip() or None,
                chunk_size=payload.chunk_size,
                chunk_overlap=payload.chunk_overlap,
                created_by=((user or {}).get("username") or None),
                index_question_mode=(payload.index_question_mode or "none"),
            )
            session.add(kb)
            session.flush()
            _kb_set_tags(session, kb.id, payload.tag_ids)
            data = kb.to_dict()
            data["tags"] = [
                {"id": tid, "name": name}
                for tid, name in (
                    session.query(Tag.id, Tag.name)
                    .filter(Tag.id.in_(_kb_tag_ids(session, kb.id) or [0]))
                    .all()
                )
            ]
            return {"status": "success", "data": data}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"创建知识库失败: {exc}")
        raise ExceptionFactory.database_error(f"创建知识库失败: {exc}")


@router.put("/bases/{kb_id}", summary="更新知识库")
def update_knowledge_base(kb_id: int, payload: KnowledgeBaseUpdate):
    """更新知识库信息。"""
    try:
        with DatabaseFactory.session_scope() as session:
            kb = session.query(KnowledgeBase).filter(KnowledgeBase.id == kb_id).first()
            if not kb:
                raise ExceptionFactory.not_found(f"知识库不存在: {kb_id}")
            if payload.name is not None:
                name = payload.name.strip()
                dup = session.query(KnowledgeBase).filter(KnowledgeBase.name == name, KnowledgeBase.id != kb_id).first()
                if dup:
                    raise ExceptionFactory.validation(f"知识库名称已存在: {name}")
                kb.name = name
            if payload.description is not None:
                kb.description = payload.description.strip() or None
            if payload.embedding_model is not None:
                new_model = payload.embedding_model.strip() or None
                if new_model != kb.embedding_model:
                    # 切换向量模型会让库内已有向量与新向量**不可比**：
                    # 不同模型的向量空间不同，维度也常常不同，混用必然出错。
                    # 这里直接拦住，避免用户切完之后检索结果莫名其妙地变差。
                    done = (
                        session.query(Document)
                        .filter(Document.knowledge_base_id == kb_id, Document.status == "completed")
                        .count()
                    )
                    if done:
                        raise ExceptionFactory.validation(
                            f"该知识库已有 {done} 篇文档完成向量化，切换向量模型后新旧向量不可比。"
                            "请先清空该知识库的文档，或新建一个知识库使用新模型。"
                        )
                    kb.embedding_model = new_model
            if payload.chunk_size is not None:
                kb.chunk_size = payload.chunk_size
            if payload.chunk_overlap is not None:
                kb.chunk_overlap = payload.chunk_overlap
            if payload.status is not None:
                kb.status = payload.status
            if payload.index_question_mode is not None:
                kb.index_question_mode = payload.index_question_mode
            _kb_set_tags(session, kb_id, payload.tag_ids)
            session.flush()
            data = kb.to_dict()
            data["tags"] = [
                {"id": tid, "name": name}
                for tid, name in (
                    session.query(Tag.id, Tag.name)
                    .filter(Tag.id.in_(_kb_tag_ids(session, kb_id) or [0]))
                    .all()
                )
            ]
            return {"status": "success", "data": data}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"更新知识库失败: {exc}")
        raise ExceptionFactory.database_error(f"更新知识库失败: {exc}")


@router.delete("/bases/{kb_id}", summary="删除知识库")
def delete_knowledge_base(kb_id: int):
    """删除知识库。

    默认库不可删除；库内还有文档时也拒绝删除——
    直接级联删掉文档风险太大，要求先清空。
    """
    try:
        with DatabaseFactory.session_scope() as session:
            kb = session.query(KnowledgeBase).filter(KnowledgeBase.id == kb_id).first()
            if not kb:
                raise ExceptionFactory.not_found(f"知识库不存在: {kb_id}")
            if kb.is_default:
                raise ExceptionFactory.validation("默认知识库不可删除")
            doc_count = session.query(Document).filter(Document.knowledge_base_id == kb_id).count()
            if doc_count:
                raise ExceptionFactory.validation(f"该知识库下还有 {doc_count} 个文档，请先清空")
            session.delete(kb)
        return {"status": "success", "data": {"id": kb_id}}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"删除知识库失败: {exc}")
        raise ExceptionFactory.database_error(f"删除知识库失败: {exc}")


@router.get("/documents", summary="获取文档列表")
def get_documents(
    status: Optional[str] = Query(None, description="文档状态过滤"),
    kb_id: Optional[int] = Query(None, description="按知识库过滤；不传返回全部"),
    # 上限与同文件的其它列表接口保持一致（500）。
    # 此前是 le=100，而前端「待办聚合」要按状态统计全部文档，
    # 超出 100 的部分既取不到、又不会报错，角标数字直接偏小。
    limit: int = Query(50, ge=1, le=500, description="返回数量"),
    offset: int = Query(0, ge=0, description="偏移量"),
    sort_by: Optional[str] = Query(None, description="排序字段：id / file_name / chunk_count / file_size / status"),
    order: Optional[str] = Query(None, description="排序方向：asc / desc"),
):
    """获取知识库文档列表。"""
    try:
        documents, total = KnowledgeBaseService.get_documents(
            status=status,
            limit=limit,
            offset=offset,
            knowledge_base_id=kb_id,
            sort_by=sort_by,
            order=order,
        )
        return {
            "status": "success",
            "data": {
                "items": documents,
                "total": total,
                "limit": limit,
                "offset": offset,
                "has_more": offset + len(documents) < total,
            },
        }
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"获取文档列表失败: {e}")
        raise ExceptionFactory.database_error(f"获取文档列表失败: {e}")


@router.get("/documents/{document_id}", summary="获取文档详情")
def get_document(document_id: int):
    """获取文档详情。"""
    try:
        document = KnowledgeBaseService.get_document(document_id)
        return {"status": "success", "data": document}
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"获取文档详情失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.delete("/documents/{document_id}", summary="删除文档")
def delete_document(document_id: int):
    """删除文档。"""
    try:
        KnowledgeBaseService.delete_document(document_id)
        return {"status": "success", "message": "文档已删除"}
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"删除文档失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/statistics", summary="获取知识库统计")
def get_statistics():
    """获取知识库统计数据。"""
    try:
        stats = KnowledgeBaseService.get_statistics()
        return {"status": "success", "data": stats}
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"获取知识库统计失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# ========== 入库任务队列（第 149 轮） ==========
#
# 入库不再只活在请求进程的内存里：每次上传 / 重新入库都生成一条任务记录，
# ``inline`` 模式在请求返回后跑完，``worker`` 模式由独立进程领取
# （``python -m app.worker``）。读接口对所有登录用户开放——它回答的是
# 「我看到的这个库在做什么」；重试与取消要求管理员，因为它们改变的是
# 全站共用的入库结果。


@router.get("/tasks/summary", summary="入库任务概览")
def ingest_task_summary(kb_id: Optional[int] = Query(None, description="按知识库过滤")):
    """入库模式、各状态计数、最近一次 worker 心跳。"""
    return {"status": "success", "data": ingest_queue.summary(kb_id=kb_id)}


@router.get("/tasks", summary="入库任务列表")
def list_ingest_tasks(
    kb_id: Optional[int] = Query(None, description="按知识库过滤"),
    status: Optional[str] = Query(None, description="按状态过滤：queued/parsing/indexing/completed/failed/cancelled"),
    active_only: bool = Query(False, description="只看排队与执行中的任务"),
    limit: int = Query(20, ge=1, le=200, description="返回数量"),
    offset: int = Query(0, ge=0, description="偏移量"),
):
    """任务列表，新的在前。``has_more`` 与 ``total`` 都取自真实行数。"""
    try:
        data = ingest_queue.list_tasks(
            limit=limit,
            offset=offset,
            kb_id=kb_id,
            status=status,
            active_only=active_only,
        )
        return {"status": "success", "data": data}
    except BaseException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.error(f"查询入库任务失败: {exc}")
        raise ExceptionFactory.database_error(f"查询入库任务失败: {exc}")


@router.get("/tasks/{task_id}", summary="入库任务详情")
def get_ingest_task(task_id: str):
    task = ingest_queue.get_task(task_id)
    if task is None:
        raise ExceptionFactory.not_found(f"入库任务不存在: {task_id}")
    return {"status": "success", "data": task}


@router.post("/tasks/{task_id}/retry", summary="重试入库任务", dependencies=[Depends(require_admin)])
def retry_ingest_task(task_id: str, background_tasks: BackgroundTasks):
    """把失败/取消的任务重新排队（管理员）。

    只改任务状态与文档状态，真正的入库仍走同一条队列——
    不在这里当场跑，否则请求会被一份大文档拖住。
    """
    result = ingest_queue.retry(task_id)
    if not result.get("ok"):
        raise ExceptionFactory.validation(result.get("message", "无法重试"))
    mode = ingest_queue.dispatch(background_tasks, [task_id])
    return {
        "status": "success",
        "data": {**result["task"], "mode": mode},
        "message": "已重新排队" if mode != "queued" else "已重新排队，等待 worker 处理",
    }


@router.post("/tasks/{task_id}/cancel", summary="取消入库任务", dependencies=[Depends(require_admin)])
def cancel_ingest_task(task_id: str):
    """取消一条活动任务（管理员）。worker 在解析完成与写向量前各检查一次。"""
    ok = ingest_queue.cancel(task_id, "管理员手动取消")
    if not ok:
        raise ExceptionFactory.validation("任务不在执行中（已完成/失败/取消的任务不能取消）")
    return {"status": "success", "message": "已取消"}


#: 维度检测的总预算（秒）。首次调用要拉起 chromadb 与向量 SDK，冷盘上以十秒计；
#: 超时就先回一份「未完成」的诚实结果，让界面先渲染，别把整页和事件循环一起拖住。
EMBEDDING_INSPECT_TIMEOUT = 5.0


@router.get("/embedding-status", summary="向量模型连通性自检")
async def embedding_status(
    probe: bool = Query(True, description="是否实际发起一次向量化调用（false 时仅返回配置）"),
    kb_id: Optional[int] = Query(None, description="检查哪个知识库的维度一致性"),
):
    """诊断向量模型配置与连通性——排查「文档入库失败」的第一站。

    直接回答三个问题：当前用远程还是本地、地址与模型名是什么、实际调用是否通。
    远程服务返回 5xx 通常意味着网关无法连到后端模型进程，属于部署侧问题。
    """
    import asyncio

    from ..core.provider_settings import embed_settings

    remote = embed_settings()
    using_remote = bool(remote.get("available"))
    source_desc = f"远程 {remote.get('model', '')} @ {remote.get('base', '')}" if using_remote else "本地模型"

    data: dict = {
        "source": "remote" if using_remote else "local",
        "remote": {
            "available": using_remote,
            "base": remote.get("base", ""),
            "model": remote.get("model", ""),
            "has_key": bool(remote.get("key")),
        },
        "local": None,
        "probed": False,
    }

    def _inspect() -> dict:
        # **连 import 都放线程里**（第 126 轮）：``app.rag.indexing`` 首次导入要拉起
        # chromadb / 向量 SDK，实测把事件循环堵了 34 秒——同一时刻的登录页、健康检查
        # 全部排队。诊断接口是排障用的，不能让排障动作本身变成故障源。
        from ..rag import indexing

        return {
            "local": {
                "model_dir": str(indexing.EMBEDDING_MODEL_DIR),
                "exists": indexing.EMBEDDING_MODEL_DIR.exists(),
            },
            "dimension_check": indexing.check_dimension_consistency(kb_id),
            "source": indexing.describe_embedding_source(),
        }

    # 维度检查放在最前：probe=false 的轻量查询同样需要它，
    # 否则「只是看看配置」时看不到这个最容易踩的坑
    try:
        inspected = await asyncio.wait_for(asyncio.to_thread(_inspect), timeout=EMBEDDING_INSPECT_TIMEOUT)
    except asyncio.TimeoutError:
        # 未知 ≠ 缺失，也 ≠ 一致：显式标 checked=False，界面按「稍后再看」呈现。
        data["local"] = {"model_dir": None, "exists": None}
        data["dimension_check"] = {
            "stored": None,
            "current": None,
            "consistent": True,
            "count": 0,
            "checked": False,
            "hint": f"维度检测超时（超过 {EMBEDDING_INSPECT_TIMEOUT:g} 秒未完成，向量组件首次加载较慢），稍后刷新即可",
        }
        describe = source_desc
    except Exception as exc:  # noqa: BLE001
        data["local"] = {"model_dir": None, "exists": None}
        data["dimension_check"] = {
            "stored": None,
            "current": None,
            "consistent": True,
            "count": 0,
            "checked": False,
            "hint": f"检测跳过：{type(exc).__name__}: {exc}",
        }
        describe = source_desc
    else:
        data["local"] = inspected["local"]
        check = inspected["dimension_check"]
        check["checked"] = True
        data["dimension_check"] = check
        describe = inspected["source"]
        if not check.get("consistent"):
            data["dimension_warning"] = check.get("hint", "")

    if not probe:
        data["summary"] = describe
        if data.get("dimension_warning"):
            data["summary"] += f"｜⚠️ {data['dimension_warning']}"
        return {"status": "success", "data": data}

    def _probe() -> int:
        from ..rag import indexing

        model = indexing.get_embedding_model()
        vectors = model.embed_documents(["连通性自检"])
        return len(vectors[0]) if vectors else 0

    try:
        # 同步 SDK 调用放到线程池，并加超时上限，避免诊断接口本身挂住
        dim = await asyncio.wait_for(asyncio.to_thread(_probe), timeout=30.0)
        data.update({"probed": True, "ok": True, "dimension": dim})
        data["summary"] = f"{describe}，连通正常，向量维度 {dim}"
    except asyncio.TimeoutError:
        data.update({"probed": True, "ok": False, "error": "调用超时（30s）"})
        data["summary"] = f"{describe}，调用超时，请检查网络或服务负载"
    except Exception as exc:  # noqa: BLE001
        # 注意：本文件顶部 `from ..core import BaseException` 遮蔽了内置 BaseException，
        # 这里必须捕获 Exception 才能同时覆盖领域异常与 SDK 异常（如 openai.InternalServerError）。
        data.update({"probed": True, "ok": False, "error": f"{type(exc).__name__}: {exc}"})
        data["summary"] = f"{describe}，调用失败：{exc}"
    return {"status": "success", "data": data}


class FusionOptions(BaseModel):
    """召回融合参数。

    权重之和不必等于 1，内部会各自归一化——这样用户调单项时不用心算补差。
    """

    vector_weight: float = Field(0.6, ge=0, le=1, description="向量检索权重")
    bm25_weight: float = Field(0.3, ge=0, le=1, description="BM25 权重")
    lexical_weight: float = Field(0.1, ge=0, le=1, description="词汇重叠权重")


class SearchRequest(BaseModel):
    """检索调试请求。"""

    query: str = Field(..., description="查询语句")
    fusion: Optional[FusionOptions] = Field(None, description="召回融合参数；不传用默认权重")
    top_k: int = Field(5, ge=1, le=50, description="返回条数")
    kb_id: Optional[int] = Field(None, description="限定知识库；不传则检索默认库")
    min_score: Optional[float] = Field(None, description="相似度下限，仅 BM25 模式生效")
    max_distance: Optional[float] = Field(None, description="距离上限，仅向量模式生效")
    strategy: str = Field("none", description="检索策略：none / mmr / multi_query / rerank / parent_child")
    model: Optional[str] = Field(None, description="策略用到的模型；不传用当前文本模型")


@router.get("/retrieval-strategies", summary="可用的检索策略")
def list_retrieval_strategies():
    """列出可选的检索策略。

    前端据此生成选择器——新增策略只改后端一处，不用动前端代码。
    每项带 ``when`` 字段说明适用场景，避免用户面对一堆术语无从选起。
    """
    from ..rag.retrieval_strategies import RETRIEVAL_STRATEGIES

    return {
        "status": "success",
        "data": {
            "items": [{"key": k, **v} for k, v in RETRIEVAL_STRATEGIES.items()],
            "total": len(RETRIEVAL_STRATEGIES),
        },
    }


@router.post("/search", summary="检索调试")
async def search_documents(payload: SearchRequest):
    """执行一次检索并返回召回结果，用于验证入库质量与调优检索参数。

    与 RAG 问答**共用同一套检索逻辑**（向量优先、BM25 回退），
    因此这里看到的结果与问答实际拿到的上下文一致，可作为调试依据。

    注意两种检索的 score 语义**相反**，响应中的 ``score_kind`` 标明含义：
    - ``distance``：Chroma 距离，**越小越相似**（向量模式）
    - ``similarity``：相似度，**越大越相似**（BM25 模式）

    未召回结果时返回 ``diagnostics`` 说明可能原因，避免只给一个空列表。
    """
    from .rag_chat_api import retrieve_with_strategy

    query = (payload.query or "").strip()
    if not query:
        raise ExceptionFactory.validation("查询语句不能为空")

    try:
        fusion = payload.fusion.model_dump() if payload.fusion else None
        hits, mode, applied, note = await retrieve_with_strategy(
            query, payload.top_k, payload.kb_id, fusion, payload.strategy, payload.model
        )
    except Exception as exc:  # noqa: BLE001
        raise ExceptionFactory.retrieval_error(f"检索失败：{exc}")

    if mode == "vector":
        # 距离升序 = 最相似在前
        hits = sorted(hits, key=lambda h: h.get("score", 0))
        if payload.max_distance is not None:
            hits = [h for h in hits if h.get("score", 0) <= payload.max_distance]
        score_kind, score_hint = "distance", "距离，越小越相似"
    else:
        # 相似度降序 = 最相似在前
        hits = sorted(hits, key=lambda h: -h.get("score", 0))
        if payload.min_score is not None:
            hits = [h for h in hits if h.get("score", 0) >= payload.min_score]
        score_kind, score_hint = "similarity", "相似度，越大越相似"

    data: dict = {
        "query": query,
        "mode": mode,
        "score_kind": score_kind,
        "strategy": {"requested": payload.strategy, "applied": applied, "note": note},
        "score_hint": score_hint,
        "count": len(hits),
        "hits": hits,
    }

    if not hits:
        # 空结果最容易让人误以为"检索坏了"，这里给出可执行的排查方向
        from ..rag import indexing

        try:
            source = indexing.describe_embedding_source()
        except Exception:  # noqa: BLE001
            source = "未知"
        data["diagnostics"] = (
            f"未召回任何结果。当前向量模型：{source}；"
            "检索按「向量优先、BM25 回退」执行，两者都无结果时通常意味着："
            "(1) 向量服务不可用且知识库尚无已完成的文档语料；"
            "(2) 文档已上传但入库失败（状态 failed），未产生向量；"
            "(3) 查询词与库内内容确实无关。"
        )

    return {"status": "success", "data": data}


# ========== 分块预览与确认入库 ==========
#
# 入库前先让用户看清楚「会被切成什么样」：策略、块大小、重叠都能调，
# 调整后实时重算。确认后才真正写入向量库——避免切坏了才发现，
# 那时只能删了重来。


@router.get("/chunk-strategies", summary="分块策略清单")
def list_chunk_strategies():
    """返回可选的分块策略，供预览界面渲染下拉。"""
    from ..rag.indexing import CHUNK_STRATEGIES, DEFAULT_CHUNK_OVERLAP, DEFAULT_CHUNK_SIZE

    return {
        "status": "success",
        "data": {
            "strategies": [{"key": k, "name": v[0], "desc": v[1]} for k, v in CHUNK_STRATEGIES.items()],
            "default_chunk_size": DEFAULT_CHUNK_SIZE,
            "default_chunk_overlap": DEFAULT_CHUNK_OVERLAP,
        },
    }


class ChunkPreviewRequest(BaseModel):
    """分块预览请求。"""

    document_ids: List[int] = Field(..., description="要预览的文档 ID（应为待确认状态）")
    chunk_size: int = Field(600, ge=100, le=4000, description="单块目标字符数")
    chunk_overlap: int = Field(120, ge=0, le=2000, description="相邻块重叠字符数")
    strategy: str = Field("auto", description="分块策略")
    embedding_model: Optional[str] = Field(None, description="打算使用的向量模型，用于维度检查")
    max_preview: int = Field(30, ge=1, le=200, description="最多返回多少个块的内容")


@router.post("/chunk-preview", summary="分块预览（不入库）")
def chunk_preview(payload: ChunkPreviewRequest):
    """按给定参数对文档做一次分块，返回结果与统计，**不写入向量库**。

    这样用户可以先看清「切成什么样」再决定是否入库——
    入库后再发现切得不合适，只能删掉重来。
    """
    from ..rag import indexing

    try:
        with DatabaseFactory.session_scope() as session:
            rows = session.query(Document).filter(Document.id.in_(payload.document_ids)).all()
            if not rows:
                raise ExceptionFactory.not_found("未找到指定文档")
            targets = [
                {
                    "id": r.id,
                    "file_name": r.file_name,
                    "file_path": r.file_path,
                    "kb_id": r.knowledge_base_id,
                    "status": r.status,
                }
                for r in rows
            ]
    except BaseException:
        raise
    except Exception as exc:
        raise ExceptionFactory.database_error(f"读取文档失败: {exc}")

    kb_id = targets[0]["kb_id"]

    # 加载与清洗：与正式入库走同一条路径，保证预览所见即所得
    raw = []
    failed = []
    for item in targets:
        if not item["file_path"]:
            failed.append(f"{item['file_name']}: 缺少文件路径")
            continue
        try:
            raw.extend(indexing.load_single_document(Path(item["file_path"])))
        except Exception as exc:  # noqa: BLE001
            failed.append(f"{item['file_name']}: {exc}")

    if not raw:
        detail = "；".join(failed) if failed else "未解析到可预览内容"
        raise ExceptionFactory.business(f"解析失败：{detail}")

    cleaned = indexing.clean_documents(raw)
    chunk_size, chunk_overlap = indexing.normalize_chunk_params(payload.chunk_size, payload.chunk_overlap)
    chunks = indexing.split_documents(
        cleaned,
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        strategy=payload.strategy,
    )

    previews = []
    for index, chunk in enumerate(chunks[: payload.max_preview]):
        content = chunk.page_content or ""
        previews.append(
            {
                "index": index,
                "length": len(content),
                "content": content,
                "is_table": chunk.metadata.get("doc_type") == "table",
                "heading": chunk.metadata.get("h1") or chunk.metadata.get("h2") or "",
            }
        )

    # 维度检查：用户可能在这里选了与库内不同的模型，提前说清楚
    dimension = _dimension_check_for(kb_id, payload.embedding_model)

    return {
        "status": "success",
        "data": {
            "stats": indexing.chunk_stats(cleaned, chunks),
            "chunks": previews,
            "truncated": len(chunks) > len(previews),
            "strategy": payload.strategy,
            "chunk_size": chunk_size,
            "chunk_overlap": chunk_overlap,
            "dimension": dimension,
            "failed_files": failed,
        },
    }


def _dimension_check_for(kb_id: Optional[int], embedding_model: Optional[str]) -> dict:
    """检查「库内已存维度」与「打算使用的模型维度」是否一致。

    用户在预览界面可以换模型，所以不能只看当前默认模型——
    要按他实际选的来算，否则警告会失真。
    """
    from ..models.model_provider import guess_dimension
    from ..rag import indexing

    result = {"stored": None, "planned": None, "consistent": True, "hint": "", "action": "ok"}
    try:
        stored = None
        check = indexing.check_dimension_consistency(kb_id)
        stored = check.get("stored")
        result["stored"] = stored
        result["count"] = check.get("count", 0)

        planned = guess_dimension(embedding_model) if embedding_model else check.get("current")
        result["planned"] = planned

        if stored is None or not planned:
            return result  # 空库或维度未知，不做判断

        if stored != planned:
            result["consistent"] = False
            result["hint"] = f"库内已有向量为 {stored} 维，所选模型输出 {planned} 维，直接入库会导致检索不可用。"
            # 给出三条可选出路，而不是只说「不行」
            result["options"] = [
                {"key": "match", "label": f"改用 {stored} 维的模型", "desc": "选择与库内一致的向量模型"},
                {"key": "rebuild", "label": "清空并重建索引", "desc": "用新模型对全部文档重新向量化"},
                {"key": "new_kb", "label": "新建知识库", "desc": "另起一个库使用新模型，互不影响"},
            ]
            result["action"] = "conflict"
    except Exception as exc:  # noqa: BLE001
        result["hint"] = f"维度检查跳过：{exc}"
    return result


class CommitIngestRequest(BaseModel):
    """确认入库请求。"""

    document_ids: List[int] = Field(..., description="要入库的文档 ID")
    chunk_size: int = Field(600, ge=100, le=4000)
    chunk_overlap: int = Field(120, ge=0, le=2000)
    strategy: str = Field("auto")
    force: bool = Field(False, description="维度冲突时是否强制入库（默认拒绝）")


@router.post("/commit-ingest", summary="确认入库")
def commit_ingest(payload: CommitIngestRequest, background_tasks: BackgroundTasks):
    """按用户确认的参数正式入库。

    若库内已有向量且维度与当前模型不一致，默认**拒绝**——
    否则新向量会与旧向量混在一个集合里，检索直接报错。
    ``force=true`` 可跳过检查（用户明确知情时使用）。
    """
    from ..rag import indexing

    try:
        with DatabaseFactory.session_scope() as session:
            rows = session.query(Document).filter(Document.id.in_(payload.document_ids)).all()
            if not rows:
                raise ExceptionFactory.not_found("未找到指定文档")
            kb_id = rows[0].knowledge_base_id
            ids = [r.id for r in rows]
    except BaseException:
        raise
    except Exception as exc:
        raise ExceptionFactory.database_error(f"读取文档失败: {exc}")

    if not payload.force:
        check = indexing.check_dimension_consistency(kb_id)
        if not check.get("consistent"):
            raise ExceptionFactory.validation(
                f"{check.get('hint', '维度不一致')} 请先处理维度问题，或明确选择强制入库。"
            )

    chunk_size, chunk_overlap = indexing.normalize_chunk_params(payload.chunk_size, payload.chunk_overlap)

    try:
        with DatabaseFactory.session_scope() as session:
            for doc_id in ids:
                row = session.query(Document).filter(Document.id == doc_id).first()
                if row:
                    row.status = "pending"
                    row.metadata_json = json.dumps(
                        {"chunk_size": chunk_size, "chunk_overlap": chunk_overlap, "strategy": payload.strategy},
                        ensure_ascii=False,
                    )
    except Exception as exc:
        raise ExceptionFactory.database_error(f"更新文档状态失败: {exc}")

    tasks = ingest_queue.enqueue(ids, chunk_size, chunk_overlap, payload.strategy)
    mode = ingest_queue.dispatch(background_tasks, [t["id"] for t in tasks])
    return {
        "status": "success",
        "data": {
            "document_ids": ids,
            "chunk_size": chunk_size,
            "chunk_overlap": chunk_overlap,
            "strategy": payload.strategy,
            "tasks": tasks,
            "mode": mode,
        },
        "message": (
            f"已提交 {len(ids)} 个文档，按策略「{payload.strategy}」入库中"
            if mode != "queued"
            else f"已提交 {len(ids)} 个文档，已加入入库队列，等待 worker 处理"
        ),
    }


class RebuildIndexRequest(BaseModel):
    """重建索引请求。"""

    kb_id: Optional[int] = None
    chunk_size: int = Field(600, ge=100, le=4000)
    chunk_overlap: int = Field(120, ge=0, le=2000)
    strategy: str = Field("auto")


@router.post("/rebuild-index", summary="清空并重建索引", dependencies=[Depends(require_admin)])
def rebuild_index(payload: RebuildIndexRequest, background_tasks: BackgroundTasks):
    """清空该知识库的向量集合，把全部已完成文档按当前模型重新向量化。

    这是「换过向量模型」后的标准处置方式：旧向量与新模型不可比，
    与其保留一批查不到的向量，不如按新模型重算一遍。

    **要求管理员权限**：它会**先清空**整个集合再重算。中途失败时，
    这个知识库的检索会整体失效——对所有使用它的人生效。
    """
    from ..rag import indexing

    try:
        with DatabaseFactory.session_scope() as session:
            query = session.query(Document).filter(Document.status == "completed")
            if payload.kb_id:
                query = query.filter(Document.knowledge_base_id == payload.kb_id)
            ids = [r.id for r in query.all()]
            if not ids:
                raise ExceptionFactory.validation("该知识库没有已完成入库的文档，无需重建")
            for doc_id in ids:
                row = session.query(Document).filter(Document.id == doc_id).first()
                if row:
                    row.status = "pending"
                    row.chunk_count = 0
    except BaseException:
        raise
    except Exception as exc:
        raise ExceptionFactory.database_error(f"准备重建失败: {exc}")

    try:
        # 删集合 + 让缓存客户端失效走同一个入口（第 122 轮 W62）
        indexing.delete_vector_collection(payload.kb_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"删除旧向量集合失败（可能本就不存在）: {exc}")

    chunk_size, chunk_overlap = indexing.normalize_chunk_params(payload.chunk_size, payload.chunk_overlap)
    tasks = ingest_queue.enqueue(ids, chunk_size, chunk_overlap, payload.strategy)
    mode = ingest_queue.dispatch(background_tasks, [t["id"] for t in tasks])
    return {
        "status": "success",
        "data": {"document_ids": ids, "count": len(ids), "tasks": tasks, "mode": mode},
        "message": (
            f"已清空向量集合，{len(ids)} 个文档将按当前模型重新入库"
            if mode != "queued"
            else f"已清空向量集合，{len(ids)} 个文档已加入入库队列，等待 worker 处理"
        ),
    }


# ========== 索引问题 ==========
#
# 索引问题是「问题 → 精准内容」的显式映射，与向量检索互补：
# 问法固定、答案明确的条目走映射，比语义召回更准也更快。


class IndexQuestionRequest(BaseModel):
    """新增 / 更新索引问题。"""

    knowledge_base_id: Optional[int] = None
    question: str = Field(..., min_length=1, max_length=500)
    answer: str = Field(..., min_length=1)
    document_id: Optional[int] = None
    remark: Optional[str] = Field(None, max_length=255)
    enabled: bool = True


@router.get("/index-questions", summary="索引问题列表")
def list_index_questions(
    kb_id: Optional[int] = Query(None, description="按知识库过滤"),
    keyword: Optional[str] = Query(None, description="按问题文本搜索"),
    sort_by: Optional[str] = Query(None, description="排序字段：id / question / hit_count / enabled"),
    order: Optional[str] = Query(None, description="排序方向：asc / desc"),
    limit: int = Query(100, ge=1, le=500, description="返回条数"),
    offset: int = Query(0, ge=0, description="偏移量"),
):
    """列出索引问题。命中次数可用于识别高频问题。"""
    from ..models import KBIndexQuestion

    try:
        with DatabaseFactory.session_scope() as session:
            query = session.query(KBIndexQuestion)
            if kb_id:
                query = query.filter(KBIndexQuestion.knowledge_base_id == kb_id)
            if keyword:
                query = query.filter(KBIndexQuestion.question.like(f"%{keyword}%"))
            # 先取总数再分页——total 必须是过滤后的真实行数，
            # 用 len(items) 当 total 的话，前端算出的页数永远是 1
            total = query.count()

            query = apply_sort(
                query,
                KBIndexQuestion,
                sort_by,
                order,
                {
                    "id": KBIndexQuestion.id,
                    "question": KBIndexQuestion.question,
                    "hit_count": KBIndexQuestion.hit_count,
                    "enabled": KBIndexQuestion.enabled,
                    "created_at": KBIndexQuestion.created_at,
                },
                KBIndexQuestion.id.desc(),
            )
            rows = query.offset(offset).limit(limit).all()
            items = [r.to_dict() for r in rows]

            # 补上绑定数量：多绑定后「是否已绑定」看单个字段不够，
            # 前端要显示「3 处」并可点进去管理
            if items:
                from sqlalchemy import func

                counts = dict(
                    session.query(
                        KBIndexQuestionLink.question_id,
                        func.count(KBIndexQuestionLink.id),
                    )
                    .filter(KBIndexQuestionLink.question_id.in_([i["id"] for i in items]))
                    .group_by(KBIndexQuestionLink.question_id)
                    .all()
                )
                for item in items:
                    item["link_count"] = counts.get(item["id"], 0)
    except BaseException:
        raise
    except Exception as exc:
        raise ExceptionFactory.database_error(f"查询索引问题失败: {exc}")

    return {
        "status": "success",
        "data": {
            "items": items,
            "total": total,
            "limit": limit,
            "offset": offset,
            "has_more": offset + len(items) < total,
            "sources": [{"key": k, "name": v} for k, v in INDEX_QUESTION_SOURCES.items()],
        },
    }


@router.post("/index-questions", summary="新增索引问题")
def create_index_question(payload: IndexQuestionRequest):
    """手动添加一条「问题 → 精准内容」映射。"""
    from ..models import KBIndexQuestion

    try:
        with DatabaseFactory.session_scope() as session:
            row = KBIndexQuestion(
                knowledge_base_id=payload.knowledge_base_id,
                question=payload.question.strip(),
                answer=payload.answer.strip(),
                document_id=payload.document_id,
                remark=payload.remark,
                source="manual",
                enabled=1 if payload.enabled else 0,
            )
            session.add(row)
            session.flush()
            data = row.to_dict()
    except BaseException:
        raise
    except Exception as exc:
        raise ExceptionFactory.database_error(f"新增索引问题失败: {exc}")

    # 同步进向量集合，供语义检索使用；失败不影响创建（会回退字面匹配）
    from ..rag.index_question_store import sync_question

    vectorized = sync_question(data["id"], data["question"], data.get("knowledge_base_id"))
    return {
        "status": "success",
        "data": {**data, "vectorized": vectorized},
        "message": "已添加，检索时优先命中" + ("" if vectorized else "（向量化失败，将用字面匹配）"),
    }


@router.put("/index-questions/{question_id}", summary="更新索引问题")
def update_index_question(question_id: int, payload: IndexQuestionRequest):
    from ..models import KBIndexQuestion

    try:
        with DatabaseFactory.session_scope() as session:
            row = session.query(KBIndexQuestion).filter(KBIndexQuestion.id == question_id).first()
            if not row:
                raise ExceptionFactory.not_found("索引问题不存在")
            row.question = payload.question.strip()
            row.answer = payload.answer.strip()
            row.knowledge_base_id = payload.knowledge_base_id
            row.document_id = payload.document_id
            row.remark = payload.remark
            row.enabled = 1 if payload.enabled else 0
            session.flush()
            data = row.to_dict()
    except BaseException:
        raise
    except Exception as exc:
        raise ExceptionFactory.database_error(f"更新索引问题失败: {exc}")

    # 问题文本可能变了，向量要重算——否则检索命中的还是旧问法
    from ..rag.index_question_store import sync_question

    sync_question(data["id"], data["question"], data.get("knowledge_base_id"))
    return {"status": "success", "data": data}


@router.delete("/index-questions/{question_id}", summary="删除索引问题")
def delete_index_question(question_id: int):
    from ..models import KBIndexQuestion

    try:
        with DatabaseFactory.session_scope() as session:
            row = session.query(KBIndexQuestion).filter(KBIndexQuestion.id == question_id).first()
            if not row:
                raise ExceptionFactory.not_found("索引问题不存在")
            kb_id = row.knowledge_base_id
            # 先删绑定，避免留下指向已删问题的孤儿记录
            session.query(KBIndexQuestionLink).filter(KBIndexQuestionLink.question_id == question_id).delete()
            session.delete(row)
    except BaseException:
        raise
    except Exception as exc:
        raise ExceptionFactory.database_error(f"删除索引问题失败: {exc}")

    from ..rag.index_question_store import remove_question

    remove_question(question_id, kb_id)
    return {"status": "success", "message": "已删除"}


class IndexQuestionImportRequest(BaseModel):
    """批量导入。"""

    knowledge_base_id: Optional[int] = None
    text: str = Field(..., description="每行一条，格式：问题 ||| 内容")
    overwrite: bool = Field(False, description="问题已存在时是否覆盖内容")


@router.post("/index-questions/import", summary="批量导入索引问题")
def import_index_questions(payload: IndexQuestionImportRequest):
    """按「问题 ||| 内容」逐行导入，便于从现有 FAQ 表格迁移。"""
    from ..models import KBIndexQuestion

    lines = [ln.strip() for ln in (payload.text or "").splitlines() if ln.strip()]
    if not lines:
        raise ExceptionFactory.validation("没有可导入的内容")

    created, updated, failed = 0, 0, []
    try:
        with DatabaseFactory.session_scope() as session:
            for index, line in enumerate(lines, 1):
                if "|||" not in line:
                    failed.append(f"第 {index} 行：缺少分隔符 |||")
                    continue
                question, _, answer = line.partition("|||")
                question, answer = question.strip(), answer.strip()
                if not question or not answer:
                    failed.append(f"第 {index} 行：问题或内容为空")
                    continue

                existing = session.query(KBIndexQuestion).filter(KBIndexQuestion.question == question).first()
                if existing:
                    if payload.overwrite:
                        existing.answer = answer
                        updated += 1
                    continue

                session.add(
                    KBIndexQuestion(
                        knowledge_base_id=payload.knowledge_base_id,
                        question=question,
                        answer=answer,
                        source="import",
                        enabled=1,
                    )
                )
                created += 1
    except BaseException:
        raise
    except Exception as exc:
        raise ExceptionFactory.database_error(f"导入失败: {exc}")

    return {
        "status": "success",
        "data": {"created": created, "updated": updated, "failed": failed},
        "message": f"新增 {created} 条，更新 {updated} 条" + (f"，{len(failed)} 条有问题" if failed else ""),
    }


class IndexQuestionGenerateRequest(BaseModel):
    """AI 生成候选问题。"""

    knowledge_base_id: Optional[int] = None
    document_id: Optional[int] = Field(None, description="从哪篇文档生成；不传则用最近入库的文档")
    count: int = Field(5, ge=1, le=20, description="生成几个问题")
    model: Optional[str] = Field(None, description="指定文本模型")
    # 第 207 轮：全文摘要 / 分段摘要。不传则跟随该知识库的 index_question_mode
    scope: Optional[str] = Field(None, pattern="^(full|segment)$")


@router.post("/index-questions/generate", summary="AI 生成候选问题")
async def generate_index_questions(payload: IndexQuestionGenerateRequest):
    """让模型根据文档内容生成「用户可能会问的问题」。

    生成的是**候选**，需要人工确认后再启用——模型想出来的问法不一定贴合真实用户。
    """
    from ..core.provider_settings import text_settings
    from ..models import Document

    try:
        with DatabaseFactory.session_scope() as session:
            query = session.query(Document).filter(Document.content.isnot(None))
            if payload.knowledge_base_id:
                query = query.filter(Document.knowledge_base_id == payload.knowledge_base_id)
            if payload.document_id:
                query = query.filter(Document.id == payload.document_id)
            doc = query.order_by(Document.id.desc()).first()
            if not doc:
                raise ExceptionFactory.validation("没有可用于生成问题的文档内容")
            content = (doc.content or "")[:3000]
            doc_id, doc_name = doc.id, doc.file_name
            # 第 207 轮：没显式传 scope 时跟随知识库设置（创建时那一组「生成段落索引问题」）
            kb_mode = "full"
            kb_id = payload.knowledge_base_id or doc.knowledge_base_id
            if kb_id:
                kb_row = (
                    session.query(KnowledgeBase).filter(KnowledgeBase.id == kb_id).first()
                )
                if kb_row and (kb_row.index_question_mode in ("full", "segment")):
                    kb_mode = kb_row.index_question_mode
    except BaseException:
        raise
    except Exception as exc:
        raise ExceptionFactory.database_error(f"读取文档失败: {exc}")

    settings = text_settings(model=payload.model)
    if not settings["available"]:
        raise ExceptionFactory.business("文本模型未配置，无法生成候选问题")

    scope = payload.scope or kb_mode
    if scope == "segment":
        # 分段摘要：按段各提一个问题，问题必须只依赖该段 —— 这样索引命中的粒度是「段」
        prompt = (
            f"下面是文档《{doc_name}》按段落切分后的内容。请为**每一段**各提出一个"
            f"真实用户最可能提出的问题，总共不超过 {payload.count} 个。\n"
            "要求：\n"
            "1. 每个问题只能依据它所在的那一段回答，不要跨段拼\n"
            "2. 用口语化的问法，像用户在搜索框里输入的那样\n"
            "3. 每行一个问题，不要编号，不要额外解释\n\n"
            f"【分段内容】\n{content}"
        )
    else:
        # 全文摘要：把整篇当成一个整体来提问
        prompt = (
            f"下面是文档《{doc_name}》的内容片段。请站在真实用户的角度，"
            f"提出 {payload.count} 个他们最可能提出的问题。\n"
            "要求：\n"
            "1. 问题必须能从这段内容中找到明确答案\n"
            "2. 用口语化的问法，像用户在搜索框里输入的那样\n"
            "3. 每行一个问题，不要编号，不要额外解释\n\n"
            f"【文档内容】\n{content}"
        )

    try:

        async with borrow_async_client() as client:
            resp = await client.post(
                chat_completions_url(settings["base"]),
                headers={"Authorization": f"Bearer {settings['key']}"} if settings["key"] else {},
                json={
                    "model": settings["model"],
                    "messages": [{"role": "user", "content": prompt}],
                    "temperature": 0.5,
                    "max_tokens": 1024,
                },
                timeout=model_timeout(60.0),
            )
        if resp.status_code >= 400:
            raise ExceptionFactory.business(f"模型调用失败（HTTP {resp.status_code}）")
        raw = resp.json()["choices"][0]["message"]["content"]
    except BaseException:
        raise
    except Exception as exc:
        raise ExceptionFactory.business(f"生成候选问题失败: {exc}")

    candidates = []
    for line in (raw or "").splitlines():
        text = re.sub(r"^\s*[\d]+[.、)]\s*", "", line.strip())
        text = text.strip("-*• ")
        if text and len(text) <= 200:
            candidates.append(text)

    return {
        "status": "success",
        "data": {
            "document_id": doc_id,
            "document_name": doc_name,
            "candidates": candidates[: payload.count],
            "answer_preview": content[:400],
            "content": content,
        },
        "message": f"生成了 {len(candidates[: payload.count])} 个候选问题，确认后可保存",
    }


class IndexQuestionTestRequest(BaseModel):
    """测试索引问题匹配。"""

    query: str = Field(..., min_length=1)
    kb_id: Optional[int] = None
    top_k: int = Field(5, ge=1, le=20)


@router.post("/index-questions/test", summary="测试索引问题匹配")
def test_index_questions(payload: IndexQuestionTestRequest):
    """只看索引问题这一路的匹配效果，不受向量与 BM25 干扰。"""
    from .rag_chat_api import _index_question_hits

    hits = _index_question_hits(payload.query, payload.kb_id, payload.top_k)
    return {
        "status": "success",
        "data": {"query": payload.query, "count": len(hits), "hits": hits},
    }


# ========== 索引问题：绑定与批量操作 ==========
#
# 答案可以「直接写」，也可以「绑定到文档段落」——
# 绑定后能从源段落同步内容，文档更新时也有据可查。


def _document_chunks_for_bind(doc_id: int, limit: int = 300) -> list:
    """把文档按入库时的分块参数切分，返回段落列表。

    这样「绑定到第 3 段」与检索时实际用的第 3 个块是同一个东西——
    否则绑定就只是记了个编号，对不上实际内容。
    """
    from ..models import Document
    from ..rag import indexing

    with DatabaseFactory.session_scope() as session:
        doc = session.query(Document).filter(Document.id == doc_id).first()
        if not doc:
            raise ExceptionFactory.not_found(f"文档不存在: {doc_id}")
        content = doc.content or ""
        file_name = doc.file_name
        file_path = doc.file_path
        meta = {}
        if doc.metadata_json:
            try:
                meta = json.loads(doc.metadata_json) or {}
            except (ValueError, TypeError):
                meta = {}

    if not content:
        return []

    # 优先按入库时记录的参数切分，保证与向量库里的块一致
    chunk_size = int(meta.get("chunk_size") or indexing.DEFAULT_CHUNK_SIZE)
    chunk_overlap = int(meta.get("chunk_overlap") or indexing.DEFAULT_CHUNK_OVERLAP)
    strategy = str(meta.get("strategy") or "auto")

    from langchain_core.documents import Document as LCDocument

    # 扩展名优先从 file_name 取：file_path 可能为空（例如手工登记或迁移来的数据），
    # 而扩展名决定「Markdown 走标题切分」还是「纯文本递归切分」——
    # 取不到就会把整篇当成一块，绑定精度直接归零
    ext = Path(file_name or file_path or "").suffix.lower()
    doc = LCDocument(page_content=content, metadata={"file_ext": ext})
    try:
        chunks = indexing.split_documents([doc], chunk_size=chunk_size, chunk_overlap=chunk_overlap, strategy=strategy)
    except Exception:  # noqa: BLE001
        chunks = [doc]

    return [
        {
            "index": i,
            "content": c.page_content or "",
            "length": len(c.page_content or ""),
            "preview": (c.page_content or "")[:120],
        }
        for i, c in enumerate(chunks[:limit])
    ]


@router.get("/documents/{document_id}/chunks", summary="查看文档段落（供绑定选择）")
def list_document_chunks(document_id: int, limit: int = Query(300, ge=1, le=1000)):
    """按入库参数切分文档并返回段落，用于挑选要绑定的那一段。"""
    chunks = _document_chunks_for_bind(document_id, limit)
    return {
        "status": "success",
        "data": {"document_id": document_id, "total": len(chunks), "chunks": chunks},
    }


class BindRequest(BaseModel):
    """绑定索引问题到文档段落。"""

    document_id: int = Field(..., description="绑定的文档")
    chunk_index: Optional[int] = Field(None, ge=0, description="段落序号；不传表示绑定整篇")
    use_chunk_content: bool = Field(True, description="是否用该段落内容作为答案")


# ========== 索引问题的多绑定 ==========
#
# 一个索引问题可以绑多个文档段落（同一问题在不同文档里都有精准答案）。
# 删除知识库时只删该库相关的 links，索引问题本身保留。


def _links_of(session, question_id: int) -> list:
    """取某个索引问题的全部绑定。"""
    from ..models import KBIndexQuestionLink

    rows = (
        session.query(KBIndexQuestionLink)
        .filter(KBIndexQuestionLink.question_id == question_id)
        .order_by(KBIndexQuestionLink.id.asc())
        .all()
    )
    return [r.to_dict() for r in rows]


@router.get("/index-questions/{question_id}/links", summary="索引问题的绑定列表")
def list_index_question_links(question_id: int):
    """列出该索引问题绑定的全部段落。"""
    from ..models import KBIndexQuestion

    try:
        with DatabaseFactory.session_scope() as session:
            if not session.query(KBIndexQuestion).filter(KBIndexQuestion.id == question_id).first():
                raise ExceptionFactory.not_found("索引问题不存在")
            links = _links_of(session, question_id)

            # 带上文档名，前端不必再查一次
            from ..models import Document

            doc_ids = [l["document_id"] for l in links]
            names = {}
            if doc_ids:
                for d in session.query(Document).filter(Document.id.in_(doc_ids)).all():
                    names[d.id] = d.file_name
            for link in links:
                link["document_name"] = names.get(link["document_id"], f"文档 #{link['document_id']}")
    except BaseException:
        raise
    except Exception as exc:
        raise ExceptionFactory.database_error(f"查询绑定失败: {exc}")

    return {"status": "success", "data": {"question_id": question_id, "links": links, "total": len(links)}}


@router.post("/index-questions/{question_id}/bind", summary="追加绑定")
def bind_index_question(question_id: int, payload: BindRequest):
    """给索引问题**追加**一个文档段落绑定。

    与早期版本的差别：不再替换原有绑定，而是新增一条。
    同一个问题在不同文档里都有精准答案时，两边都绑上，命中时任选其一即可。
    """
    from ..models import Document, KBIndexQuestion, KBIndexQuestionLink

    chunks = _document_chunks_for_bind(payload.document_id)
    if not chunks:
        raise ExceptionFactory.validation("该文档没有可绑定的内容（可能尚未解析或内容为空）")

    if payload.chunk_index is not None and payload.chunk_index >= len(chunks):
        raise ExceptionFactory.validation(f"段落序号超出范围：文档共 {len(chunks)} 段（序号 0-{len(chunks) - 1}）")

    try:
        with DatabaseFactory.session_scope() as session:
            question = session.query(KBIndexQuestion).filter(KBIndexQuestion.id == question_id).first()
            if not question:
                raise ExceptionFactory.not_found("索引问题不存在")

            doc = session.query(Document).filter(Document.id == payload.document_id).first()
            kb_id = doc.knowledge_base_id if doc else None

            dup = (
                session.query(KBIndexQuestionLink)
                .filter(
                    KBIndexQuestionLink.question_id == question_id,
                    KBIndexQuestionLink.document_id == payload.document_id,
                    KBIndexQuestionLink.chunk_index == payload.chunk_index,
                )
                .first()
            )
            if dup:
                raise ExceptionFactory.validation("该段落已经绑定过了")

            link = KBIndexQuestionLink(
                question_id=question_id,
                document_id=payload.document_id,
                chunk_index=payload.chunk_index,
                knowledge_base_id=kb_id,
            )
            session.add(link)

            # 首个绑定且答案还是空的，用段落内容填上——省去手工复制
            if payload.use_chunk_content and not (question.answer or "").strip():
                question.answer = (
                    chunks[payload.chunk_index]["content"]
                    if payload.chunk_index is not None
                    else "\n\n".join(c["content"] for c in chunks[:10])
                )

            # 兼容旧字段：保留首个绑定，老代码仍能读到
            if question.document_id is None:
                question.document_id = payload.document_id
                question.chunk_index = payload.chunk_index
                question.bind_type = "chunk" if payload.chunk_index is not None else "document"

            session.flush()
            data = link.to_dict()
            data["document_name"] = doc.file_name if doc else ""
            links = _links_of(session, question_id)
    except BaseException:
        raise
    except Exception as exc:
        raise ExceptionFactory.database_error(f"绑定失败: {exc}")

    where = f"第 {payload.chunk_index + 1} 段" if payload.chunk_index is not None else "整篇文档"
    return {
        "status": "success",
        "data": {**data, "links": links, "link_count": len(links)},
        "message": f"已绑定到{where}，该问题现有 {len(links)} 处绑定",
    }


@router.delete("/index-questions/{question_id}/links/{link_id}", summary="删除单个绑定")
def delete_index_question_link(question_id: int, link_id: int):
    """只删这一条绑定，索引问题本身不动。"""
    from ..models import KBIndexQuestionLink

    try:
        with DatabaseFactory.session_scope() as session:
            link = (
                session.query(KBIndexQuestionLink)
                .filter(
                    KBIndexQuestionLink.id == link_id,
                    KBIndexQuestionLink.question_id == question_id,
                )
                .first()
            )
            if not link:
                raise ExceptionFactory.not_found("绑定不存在")
            session.delete(link)
            session.flush()
            remaining = _links_of(session, question_id)
    except BaseException:
        raise
    except Exception as exc:
        raise ExceptionFactory.database_error(f"删除绑定失败: {exc}")

    return {
        "status": "success",
        "data": {"links": remaining, "link_count": len(remaining)},
        "message": f"已删除该绑定，剩余 {len(remaining)} 处",
    }


@router.post("/index-questions/{question_id}/unbind", summary="解除全部绑定")
def unbind_index_question(question_id: int, keep_answer: bool = Query(True, description="是否保留当前答案")):
    """解除该索引问题的**全部**绑定。

    索引问题本身保留——默认也保留答案，因为解绑通常只是想换来源。
    """
    from ..models import KBIndexQuestion, KBIndexQuestionLink

    try:
        with DatabaseFactory.session_scope() as session:
            question = session.query(KBIndexQuestion).filter(KBIndexQuestion.id == question_id).first()
            if not question:
                raise ExceptionFactory.not_found("索引问题不存在")

            removed = session.query(KBIndexQuestionLink).filter(KBIndexQuestionLink.question_id == question_id).delete()
            question.document_id = None
            question.chunk_index = None
            question.bind_type = "none"
            if not keep_answer:
                question.answer = ""
            session.flush()
            data = question.to_dict()
    except BaseException:
        raise
    except Exception as exc:
        raise ExceptionFactory.database_error(f"解绑失败: {exc}")

    return {"status": "success", "data": data, "message": f"已解除 {removed} 处绑定"}


@router.post("/index-questions/{question_id}/toggle", summary="启用/停用")
def toggle_index_question(question_id: int):
    from ..models import KBIndexQuestion

    try:
        with DatabaseFactory.session_scope() as session:
            row = session.query(KBIndexQuestion).filter(KBIndexQuestion.id == question_id).first()
            if not row:
                raise ExceptionFactory.not_found("索引问题不存在")
            row.enabled = 0 if row.enabled else 1
            session.flush()
            data = row.to_dict()
    except BaseException:
        raise
    except Exception as exc:
        raise ExceptionFactory.database_error(f"切换状态失败: {exc}")

    return {"status": "success", "data": data, "message": "已启用" if data["enabled"] else "已停用"}


class BatchDeleteRequest(BaseModel):
    """批量删除。"""

    ids: List[int] = Field(..., min_length=1, description="要删除的 ID 列表")


@router.post("/index-questions/batch-delete", summary="批量删除索引问题")
def batch_delete_index_questions(payload: BatchDeleteRequest):
    """一次删多条。逐条报告结果，不因为个别不存在而整体失败。"""
    from ..models import KBIndexQuestion

    deleted, missing = [], []
    try:
        with DatabaseFactory.session_scope() as session:
            rows = session.query(KBIndexQuestion).filter(KBIndexQuestion.id.in_(payload.ids)).all()
            found = {r.id for r in rows}
            missing = [i for i in payload.ids if i not in found]
            for row in rows:
                session.delete(row)
                deleted.append(row.id)
    except BaseException:
        raise
    except Exception as exc:
        raise ExceptionFactory.database_error(f"批量删除失败: {exc}")

    return {
        "status": "success",
        "data": {"deleted": deleted, "missing": missing, "count": len(deleted)},
        "message": f"已删除 {len(deleted)} 条" + (f"，{len(missing)} 条不存在" if missing else ""),
    }


@router.post("/index-questions/batch-toggle", summary="批量启用/停用")
def batch_toggle_index_questions(payload: BatchDeleteRequest, enabled: bool = Query(..., description="目标状态")):
    from ..models import KBIndexQuestion

    try:
        with DatabaseFactory.session_scope() as session:
            rows = session.query(KBIndexQuestion).filter(KBIndexQuestion.id.in_(payload.ids)).all()
            for row in rows:
                row.enabled = 1 if enabled else 0
            session.flush()
            count = len(rows)
    except BaseException:
        raise
    except Exception as exc:
        raise ExceptionFactory.database_error(f"批量切换失败: {exc}")

    return {
        "status": "success",
        "data": {"count": count, "enabled": enabled},
        "message": f"已{'启用' if enabled else '停用'} {count} 条",
    }


@router.post("/index-questions/sync-vectors", summary="重建索引问题向量")
def sync_index_question_vectors(kb_id: Optional[int] = Query(None)):
    """把全部启用的索引问题重新向量化。

    适用场景：换了向量模型、集合被清空、或怀疑向量与数据不同步。
    """
    from ..models import KBIndexQuestion
    from ..rag.index_question_store import IndexQuestionVectorStore, sync_question

    try:
        with DatabaseFactory.session_scope() as session:
            query = session.query(KBIndexQuestion).filter(KBIndexQuestion.enabled == 1)
            if kb_id:
                query = query.filter(KBIndexQuestion.knowledge_base_id == kb_id)
            rows = [r.to_dict() for r in query.all()]
    except BaseException:
        raise
    except Exception as exc:
        raise ExceptionFactory.database_error(f"读取索引问题失败: {exc}")

    ok, failed = 0, 0
    for item in rows:
        if sync_question(item["id"], item["question"], item.get("knowledge_base_id")):
            ok += 1
        else:
            failed += 1

    store = IndexQuestionVectorStore(kb_id)
    return {
        "status": "success",
        "data": {"total": len(rows), "synced": ok, "failed": failed, "vector_count": store.count()},
        "message": f"已同步 {ok} 条" + (f"，{failed} 条失败" if failed else ""),
    }


# ========== 批量生成假设性问题 ==========
#
# 逐个 chunk 调模型太慢（100 个 chunk 就是 100 次请求），
# 因此按批处理：一次让模型为多个 chunk 各生成若干问题，用固定分隔符便于解析。
#
# 生成的是「用户可能会怎么问」，配合索引问题的语义检索，
# 能让「问法不同但意思相同」的查询命中精准段落。

# 批量生成进度**落共享文件**（默认 ``data/batch-generate-state.json``，
# ``AF_BATCH_STATE_FILE`` 可覆盖）。第 134 轮之前它是进程内 dict：
# 双副本各自有「running=False」，两个提交都能通过，索引题与模型费用各来一份；
# 查进度还会随机落到没有任务的那个副本。改动要点：
#   · 提交与进度更新都在 ``exclusive_lock`` 里读-改-写，跨进程互斥；
#   · 每次进度更新刷新 ``updated_at_epoch`` 心跳，超过 15 分钟没心跳视为僵尸任务，
#     允许新任务接管（否则进程被杀后永远「已有任务在执行」）；
#   · 每次抢占生成 ``run_token``，旧进程收尾时写不回状态、并主动停止后续批次。
_BATCH_STATE_STALE_SECONDS = 900


def _batch_state_path() -> Path:
    """批量生成进度文件（环境变量优先）。"""
    override = os.environ.get("AF_BATCH_STATE_FILE")
    return Path(override) if override else Path("data") / "batch-generate-state.json"


def _batch_lock_path() -> Path:
    path = _batch_state_path()
    return path.with_name(f"{path.name}.lock")


def _batch_state_default() -> Dict[str, Any]:
    return {
        "running": False,
        "total_chunks": 0,
        "processed_chunks": 0,
        "created_questions": 0,
        "failed_batches": 0,
        "started_at": None,
        "finished_at": None,
        "updated_at": None,
        "updated_at_epoch": None,
        "message": "尚未执行",
        "errors": [],
        "params": {},
        "run_token": None,
    }


def _read_batch_state() -> Dict[str, Any]:
    """读取进度快照；文件缺失/损坏时返回默认值（不抛错，状态接口不能因此 500）。"""
    state = _batch_state_default()
    path = _batch_state_path()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return state
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning(f"批量生成进度文件不可读 {path}: {exc}")
        state["message"] = f"进度文件不可读：{exc}"
        return state
    if isinstance(payload, dict):
        state.update(payload)
    return state


def _write_batch_state(state: Dict[str, Any]) -> None:
    """原子写进度文件；调用方必须持有 ``_batch_lock_path()``。"""
    path = _batch_state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _batch_state_is_stale(state: Dict[str, Any]) -> bool:
    """``running=True`` 但心跳过期 → 僵尸任务，可接管。"""
    if not state.get("running"):
        return False
    try:
        last = float(state.get("updated_at_epoch") or 0)
    except (TypeError, ValueError):
        return True
    return time.time() - last > _BATCH_STATE_STALE_SECONDS


def _claim_batch_run(payload: "BatchGenerateRequest") -> str:
    """抢占一次批量任务；已有活任务时抛校验错误。返回本次运行的 token。"""
    with exclusive_lock(_batch_lock_path(), timeout=10.0):
        state = _read_batch_state()
        if state.get("running") and not _batch_state_is_stale(state):
            raise ExceptionFactory.validation("已有批量任务在执行，请等待完成或查看进度")
        token = uuid.uuid4().hex
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        state.update(
            {
                "running": True,
                "total_chunks": 0,
                "processed_chunks": 0,
                "created_questions": 0,
                "failed_batches": 0,
                "started_at": now,
                "finished_at": None,
                "updated_at": now,
                "updated_at_epoch": time.time(),
                "message": "正在收集段落…",
                "errors": [],
                "params": payload.model_dump(),
                "run_token": token,
            }
        )
        _write_batch_state(state)
    return token


def _update_batch_run(run_token: str, **fields: Any) -> Optional[Dict[str, Any]]:
    """带 token 校验的进度更新；被接管后返回 ``None``，旧进程据此停手。"""
    with exclusive_lock(_batch_lock_path(), timeout=10.0):
        state = _read_batch_state()
        if state.get("run_token") != run_token:
            logger.warning("批量生成任务已被其它副本接管，停止写入")
            return None
        state.update(fields)
        if "errors" in fields:
            state["errors"] = list(fields["errors"])[-20:]
        state["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        state["updated_at_epoch"] = time.time()
        _write_batch_state(state)
    return state


def _batch_gen_snapshot() -> Dict[str, Any]:
    """返回进度快照（拷贝，避免调用方改到内部状态）。"""
    state = _read_batch_state()
    state["stale"] = _batch_state_is_stale(state)
    state.pop("run_token", None)
    return state


class BatchGenerateRequest(BaseModel):
    """批量生成假设性问题。"""

    knowledge_base_id: Optional[int] = Field(None, description="限定知识库；不传则全部")
    document_ids: List[int] = Field(default_factory=list, description="限定文档；空则全部")
    questions_per_chunk: int = Field(3, ge=1, le=10, description="每个段落生成几个问题")
    batch_size: int = Field(5, ge=1, le=20, description="每批处理几个段落（越大越快但越易超上下文）")
    max_chunks: int = Field(100, ge=1, le=1000, description="本次最多处理多少个段落")
    auto_save: bool = Field(True, description="直接创建索引问题并绑定；false 只返回候选")
    model: Optional[str] = Field(None, description="指定文本模型")


def _collect_chunks(payload: BatchGenerateRequest) -> List[dict]:
    """收集待处理的段落。

    返回 ``[{"document_id", "file_name", "chunk_index", "content"}]``。
    """
    from ..models import Document

    with DatabaseFactory.session_scope() as session:
        query = session.query(Document).filter(Document.content.isnot(None))
        if payload.knowledge_base_id:
            query = query.filter(Document.knowledge_base_id == payload.knowledge_base_id)
        if payload.document_ids:
            query = query.filter(Document.id.in_(payload.document_ids))
        docs = [
            {"id": d.id, "file_name": d.file_name, "knowledge_base_id": d.knowledge_base_id}
            for d in query.order_by(Document.id.asc()).all()
        ]

    items: List[dict] = []
    for doc in docs:
        try:
            chunks = _document_chunks_for_bind(doc["id"])
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"切分文档 {doc['id']} 失败，跳过: {exc}")
            continue
        for ch in chunks:
            if not (ch["content"] or "").strip():
                continue
            items.append(
                {
                    "document_id": doc["id"],
                    "file_name": doc["file_name"],
                    "knowledge_base_id": doc["knowledge_base_id"],
                    "chunk_index": ch["index"],
                    "content": ch["content"],
                }
            )
            if len(items) >= payload.max_chunks:
                return items
    return items


async def _gen_questions_for_batch(chunks: List[dict], per_chunk: int, model: Optional[str]) -> Dict[int, List[str]]:
    """为一批段落生成问题。

    一次请求处理多个段落，用 ``### 段 N`` 分隔——比逐段调用省得多。
    返回 ``{段序号: [问题...]}``（序号是批内的下标）。
    """
    from ..core.provider_settings import text_settings

    settings = text_settings(model=model)
    if not settings["available"]:
        raise ExceptionFactory.business("文本模型未配置，无法批量生成")

    blocks = []
    for i, ch in enumerate(chunks):
        # 单段截断：一批多个段落，总长度要可控
        body = (ch["content"] or "")[:1200]
        blocks.append(f"### 段 {i + 1}\n{body}")
    joined = "\n\n".join(blocks)

    prompt = (
        f"下面有 {len(chunks)} 段文档内容。请为**每一段**分别提出 "
        f"{per_chunk} 个用户最可能提出的问题。\n\n"
        "要求：\n"
        "1. 问题必须能从该段内容中找到明确答案\n"
        "2. 用口语化的问法，像用户在搜索框里输入的那样\n"
        "3. **严格按下面的格式输出**，段号必须与输入对应：\n\n"
        "### 段 1\n问题一\n问题二\n\n### 段 2\n问题一\n问题二\n\n"
        "不要输出任何额外说明。\n\n"
        f"【文档内容】\n{joined}"
    )


    async with borrow_async_client() as client:
        resp = await client.post(
            chat_completions_url(settings["base"]),
            headers={"Authorization": f"Bearer {settings['key']}"} if settings["key"] else {},
            json={
                "model": settings["model"],
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.6,
                "max_tokens": 2048,
            },
            timeout=model_timeout(120.0),
        )
    if resp.status_code >= 400:
        raise ExceptionFactory.business(f"模型调用失败（HTTP {resp.status_code}）")

    raw = (resp.json().get("choices") or [{}])[0].get("message", {}).get("content") or ""

    # 解析：按 ### 段 N 切分
    result: Dict[int, List[str]] = {}
    current = None
    for line in raw.splitlines():
        text = line.strip()
        if not text:
            continue
        marker = re.match(r"^#+\s*段\s*(\d+)", text)
        if marker:
            current = int(marker.group(1))
            result.setdefault(current, [])
            continue
        if current is None:
            continue
        # 去掉可能的编号前缀
        cleaned = re.sub(r"^\s*[\d]+[.、)]\s*", "", text).strip("-*• ")
        if cleaned and len(cleaned) <= 200:
            result.setdefault(current, []).append(cleaned)

    return result


async def _run_batch_generate(payload: BatchGenerateRequest, run_token: str) -> None:
    """后台执行批量生成（进度写共享文件，见 ``_update_batch_run``）。"""
    from ..models import KBIndexQuestion, KBIndexQuestionLink
    from ..rag.index_question_store import sync_question

    processed = 0
    created = 0
    failed = 0
    errors: List[str] = []

    def _push(**fields: Any) -> bool:
        """写一次进度；被接管返回 False（调用方立即停手）。"""
        return _update_batch_run(run_token, **fields) is not None

    if not _push(
        running=True,
        total_chunks=0,
        processed_chunks=0,
        created_questions=0,
        failed_batches=0,
        finished_at=None,
        message="正在收集段落…",
        errors=[],
    ):
        return

    try:
        chunks = _collect_chunks(payload)
        if not chunks:
            _push(running=False, message="没有可处理的段落", finished_at=time.strftime("%Y-%m-%d %H:%M:%S"))
            return
        if not _push(total_chunks=len(chunks), message=f"共 {len(chunks)} 段，开始生成…"):
            return

        size = max(1, payload.batch_size)
        for start in range(0, len(chunks), size):
            batch = chunks[start : start + size]
            try:
                mapping = await _gen_questions_for_batch(batch, payload.questions_per_chunk, payload.model)
            except Exception as exc:  # noqa: BLE001
                failed += 1
                errors.append(f"批 {start // size + 1}: {exc}")
                processed += len(batch)
                if not _push(
                    failed_batches=failed,
                    errors=errors,
                    processed_chunks=processed,
                    message=f"已处理 {processed}/{len(chunks)} 段",
                ):
                    return
                continue

            if payload.auto_save:
                for i, ch in enumerate(batch):
                    for question in mapping.get(i + 1, [])[: payload.questions_per_chunk]:
                        try:
                            with DatabaseFactory.session_scope() as session:
                                row = KBIndexQuestion(
                                    knowledge_base_id=ch["knowledge_base_id"],
                                    question=question,
                                    # 答案留空：命中时会用绑定段落的内容
                                    answer="",
                                    source="ai",
                                    enabled=1,
                                )
                                session.add(row)
                                session.flush()
                                qid = row.id
                                session.add(
                                    KBIndexQuestionLink(
                                        question_id=qid,
                                        document_id=ch["document_id"],
                                        chunk_index=ch["chunk_index"],
                                        knowledge_base_id=ch["knowledge_base_id"],
                                    )
                                )
                            sync_question(qid, question, ch["knowledge_base_id"])
                            created += 1
                        except Exception as exc:  # noqa: BLE001
                            logger.debug(f"保存生成的问题失败: {exc}")

            processed += len(batch)
            if not _push(
                created_questions=created,
                processed_chunks=processed,
                message=f"已处理 {processed}/{len(chunks)} 段，生成 {created} 个问题",
            ):
                return

        _push(
            message=(
                f"完成：处理 {processed} 段，生成 {created} 个问题"
                + (f"，{failed} 批失败" if failed else "")
            )
        )
    except Exception as exc:  # noqa: BLE001
        logger.error(f"批量生成失败: {exc}")
        errors.append(str(exc))
        _push(message=f"失败：{exc}", errors=errors)
    finally:
        _push(running=False, finished_at=time.strftime("%Y-%m-%d %H:%M:%S"))


@router.post("/index-questions/batch-generate", summary="批量生成假设性问题")
def batch_generate_index_questions(payload: BatchGenerateRequest, background_tasks: BackgroundTasks):
    """一键为知识库的段落批量生成「用户可能会问的问题」。

    **后台执行**：段落多时可能跑几分钟，同步等会把请求拖超时。
    提交后用 ``GET /index-questions/batch-generate-status`` 查进度。

    生成的索引问题**答案留空**——命中时会直接取绑定段落的内容，
    这样文档更新后答案自动跟着变，不必回来改。

    任务归属与进度落在共享状态文件（``AF_BATCH_STATE_FILE``），
    双副本不会各跑一份；活任务的判定与抢占在跨进程锁里完成。
    """
    run_token = _claim_batch_run(payload)
    background_tasks.add_task(_run_batch_generate, payload, run_token)
    return {
        "status": "success",
        "data": {"started": True, "params": payload.model_dump()},
        "message": "已提交后台执行，可用「批量生成进度」查看结果",
    }


@router.get("/index-questions/batch-generate-status", summary="批量生成进度")
def batch_generate_status():
    """查看批量生成任务的进度与结果。

    ``stale=true`` 表示任务已停止心跳（默认 15 分钟）——多半是执行进程被杀，
    此时新提交可以接管；它不是「正在跑」的反面，而是「这个 running 不可信」。
    """
    return {"status": "success", "data": _batch_gen_snapshot()}


@router.get("/index-questions/vector-status", summary="索引问题向量状态")
def index_question_vector_status(kb_id: Optional[int] = Query(None)):
    """查看索引问题集合的向量条数，用于排查「检索不到」类问题。"""
    from ..models import KBIndexQuestion
    from ..rag.index_question_store import IndexQuestionVectorStore

    try:
        with DatabaseFactory.session_scope() as session:
            query = session.query(KBIndexQuestion).filter(KBIndexQuestion.enabled == 1)
            if kb_id:
                query = query.filter(KBIndexQuestion.knowledge_base_id == kb_id)
            db_count = query.count()
    except Exception as exc:  # noqa: BLE001
        raise ExceptionFactory.database_error(f"读取失败: {exc}")

    store = IndexQuestionVectorStore(kb_id)
    vec_count = store.count()
    return {
        "status": "success",
        "data": {
            "kb_id": kb_id,
            "collection": store._collection_name(),
            "enabled_questions": db_count,
            "vectors": vec_count,
            # 两者不等说明向量与数据不同步，点「重建向量」即可
            "in_sync": db_count == vec_count,
            "distance": "cosine",
        },
    }


@router.get("/index-questions/{question_id}", summary="索引问题详情")
def get_index_question(question_id: int):
    from ..models import KBIndexQuestion

    try:
        with DatabaseFactory.session_scope() as session:
            row = session.query(KBIndexQuestion).filter(KBIndexQuestion.id == question_id).first()
            if not row:
                raise ExceptionFactory.not_found("索引问题不存在")
            data = row.to_dict()
    except BaseException:
        raise
    except Exception as exc:
        raise ExceptionFactory.database_error(f"查询失败: {exc}")

    # 绑定数量与绑定明细
    try:
        with DatabaseFactory.session_scope() as session:
            data["link_count"] = (
                session.query(KBIndexQuestionLink).filter(KBIndexQuestionLink.question_id == question_id).count()
            )
    except Exception:  # noqa: BLE001
        data["link_count"] = 0

    # 绑定信息：把来源段落一并带出，便于核对
    if data.get("document_id"):
        try:
            chunks = _document_chunks_for_bind(data["document_id"])
            idx = data.get("chunk_index")
            data["bound_chunk"] = chunks[idx] if idx is not None and idx < len(chunks) else None
            data["bound_chunk_total"] = len(chunks)
        except Exception:  # noqa: BLE001
            data["bound_chunk"] = None

    return {"status": "success", "data": data}
