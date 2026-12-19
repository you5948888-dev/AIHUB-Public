"""知识库管理服务模块。

提供知识库管理功能：
- 文档上传（落盘 + 异步解析入库）
- 文档列表
- 文档详情
- 文档删除
- 重建索引
"""

import json
import uuid
from pathlib import Path
from typing import List, Optional, Tuple

from ..core import BaseException, ConfigFactory, ErrorCode, ExceptionFactory, get_logger
from ..core.database import DatabaseFactory
from ..models import DEFAULT_KB_ID, Document
from ..utils.sorting import apply_sort

logger = get_logger(__name__)

# 单文件上传上限 50MB：防止超大文件拖垮解析与向量入库
MAX_UPLOAD_SIZE = 50 * 1024 * 1024


def _cancelled_exception(message: str) -> Exception:
    """构造「任务已取消」异常。延迟导入避免服务层与队列层循环依赖。"""
    from .ingest_queue import IngestCancelled

    return IngestCancelled(message)


def _is_cancelled_exception(exc: Exception) -> bool:
    from .ingest_queue import IngestCancelled

    return isinstance(exc, IngestCancelled)


class KnowledgeBaseService:
    """知识库管理服务类。"""

    @staticmethod
    def save_uploads(
        files: List[Tuple[str, bytes]],
        knowledge_base_id: Optional[int] = None,
    ) -> List[dict]:
        """保存上传文件到 uploads 目录并创建 pending 状态的数据库记录。

        Args:
            files: [(原始文件名, 文件字节), ...]
            knowledge_base_id: 归属知识库；不传则挂到默认库

        Returns:
            新建的文档记录列表（status=pending，等待后台入库）

        Raises:
            ValidationException: 文件类型不支持、文件为空或超过大小限制
        """
        from ..core.supported_formats import describe as describe_formats
        from ..rag.indexing import SUPPORTED_EXTENSIONS, UPLOAD_DIR, ensure_directories

        # 先整批校验：任一文件不合法即整批拒绝，避免"半成功"状态
        for filename, data in files:
            ext = Path(filename).suffix.lower()
            if ext not in SUPPORTED_EXTENSIONS:
                raise ExceptionFactory.validation(
                    f"不支持的文件类型 {ext or '(无扩展名)'}：{filename}，"
                    f"支持：{describe_formats()}"
                )
            if not data:
                raise ExceptionFactory.validation(f"文件为空：{filename}")
            if len(data) > MAX_UPLOAD_SIZE:
                raise ExceptionFactory.validation(f"文件超过 50MB 限制（{len(data) / 1024 / 1024:.1f}MB）：{filename}")

        ensure_directories()
        saved = []
        with DatabaseFactory.session_scope() as session:
            for filename, data in files:
                # 同名文件追加短哈希，避免覆盖已入库的同名文件
                target = UPLOAD_DIR / Path(filename).name
                if target.exists():
                    target = UPLOAD_DIR / f"{target.stem}_{uuid.uuid4().hex[:8]}{target.suffix}"
                target.write_bytes(data)

                doc = Document(
                    file_name=target.name,
                    file_path=str(target),
                    status="pending",
                    file_size=len(data),
                    knowledge_base_id=knowledge_base_id if knowledge_base_id is not None else DEFAULT_KB_ID,
                )
                session.add(doc)
                session.flush()
                saved.append(doc.to_dict())

        logger.info(f"接收上传文件 {len(saved)} 个: {[d['file_name'] for d in saved]}")
        return saved

    @staticmethod
    def ingest_documents(
        document_ids: List[int],
        chunk_size: int = 600,
        chunk_overlap: int = 120,
        strategy: str = "auto",
        task_id: Optional[str] = None,
        progress=None,
        should_cancel=None,
    ) -> dict:
        """后台入库：逐份解析、清洗、切块、写入向量库，并回写文档状态。

        分块参数由调用方传入（用户在预览界面确认过）。若文档自身记录了参数，
        以记录为准——这样「重试失败文档」也能沿用当初确认的切法。

        ``task_id`` / ``progress`` / ``should_cancel`` 是第 149 轮加的：
        入库由队列驱动后，每一步都要写回任务进度，并在写向量前后检查
        任务是否已被取消（删除文档会把任务置为 cancelled）。

        返回 ``{"completed": n, "failed": n}``。单份失败不影响其余文档，
        但**必须如实计数**——以前这里把异常吞掉，队列会把「文档失败了」
        记成「任务完成」。
        """
        from ..rag.indexing import ingest_uploaded_files

        completed, failed = 0, 0

        def _notify(pct: int, message: str) -> None:
            if progress is None:
                return
            try:
                progress(pct, message)
            except Exception as exc:  # 任务记录被删除时由调用方决定停手
                logger.warning(f"更新入库进度失败（任务 {task_id}）: {exc}")

        def _cancelled() -> bool:
            return bool(should_cancel and should_cancel())

        for doc_id in document_ids:
            if _cancelled():
                raise _cancelled_exception("任务已取消，停止后续文档")

            try:
                with DatabaseFactory.session_scope() as session:
                    doc = session.query(Document).filter(Document.id == doc_id).first()
                    if doc is None or doc.deleted_at is not None:
                        continue
                    doc.status = "processing"
                    session.flush()
                    file_path = doc.file_path
                    kb_id = doc.knowledge_base_id
                    file_name = doc.file_name
                    # 文档自己记着当初确认的分块参数，重试时沿用
                    saved = {}
                    if doc.metadata_json:
                        try:
                            saved = json.loads(doc.metadata_json) or {}
                        except (ValueError, TypeError):
                            saved = {}

                size = int(saved.get("chunk_size") or chunk_size)
                overlap = int(saved.get("chunk_overlap") or chunk_overlap)
                plan = str(saved.get("strategy") or strategy)

                # 把本次实际使用的参数写回文档：预览、绑定段落与后续重试
                # 都从这里取，三方必须一致。
                with DatabaseFactory.session_scope() as session:
                    doc = session.query(Document).filter(Document.id == doc_id).first()
                    if doc is not None:
                        meta = {}
                        if doc.metadata_json:
                            try:
                                meta = json.loads(doc.metadata_json) or {}
                            except (ValueError, TypeError):
                                meta = {}
                        meta.update({"chunk_size": size, "chunk_overlap": overlap, "strategy": plan})
                        doc.metadata_json = json.dumps(meta, ensure_ascii=False)

                _notify(25, f"正在解析并切分：{file_name}")

                stats = ingest_uploaded_files(
                    [Path(file_path)],
                    kb_id,
                    size,
                    overlap,
                    plan,
                )

                # 写向量后、标完成前：若此刻文档已被删除，把刚写入的向量删掉，
                # 否则会留下「文档没了、片段还在」的孤儿数据，检索会命中它。
                if _cancelled():
                    from ..rag.indexing import delete_vectors_for_source

                    delete_vectors_for_source(file_path, kb_id)
                    raise _cancelled_exception("任务在写入完成前被取消，已回滚向量")

                with DatabaseFactory.session_scope() as session:
                    doc = session.query(Document).filter(Document.id == doc_id).first()
                    if doc is not None:
                        doc.status = "completed"
                        doc.chunk_count = stats["document_count"]
                        # 第 210 轮：解析事实落进 metadata —— 「解析详情」里的字数与
                        # 语种都从这里读，不在分析文件上另存一份。
                        meta = {}
                        if doc.metadata_json:
                            try:
                                meta = json.loads(doc.metadata_json) or {}
                            except (ValueError, TypeError):
                                meta = {}
                        if stats.get("source_chars") is not None:
                            meta["source_chars"] = int(stats["source_chars"])
                        if stats.get("language"):
                            meta["language"] = stats["language"]
                        doc.metadata_json = json.dumps(meta, ensure_ascii=False)
                completed += 1
                logger.info(f"文档入库完成: id={doc_id}, 切块 {stats['document_count']} 个")
            except Exception as e:
                if _is_cancelled_exception(e):
                    raise
                logger.error(f"文档入库失败: id={doc_id}: {e}")
                failed += 1
                with DatabaseFactory.session_scope() as session:
                    doc = session.query(Document).filter(Document.id == doc_id).first()
                    if doc is not None:
                        doc.status = "failed"
                        meta = {}
                        if doc.metadata_json:
                            try:
                                meta = json.loads(doc.metadata_json) or {}
                            except (ValueError, TypeError):
                                meta = {}
                        meta["error"] = str(e)
                        doc.metadata_json = json.dumps(meta, ensure_ascii=False)

        return {"completed": completed, "failed": failed}

    @staticmethod
    def reset_for_reindex(
        statuses: Optional[List[str]] = None,
        ids: Optional[List[int]] = None,
    ) -> List[int]:
        """把待重试的文档重置为 pending，返回实际将被重新入库的文档 ID 列表。

        用于入库失败后的批量重试：文件已落盘在 uploads/，无需重新上传。
        同时清空上次的失败原因，避免旧错误信息干扰新一轮诊断。

        Args:
            statuses: 按状态筛选（默认 ``["failed"]``）；传了 ``ids`` 时忽略此项
            ids: 显式指定文档 ID，优先级高于 statuses
        """
        try:
            with DatabaseFactory.session_scope() as session:
                query = session.query(Document)
                if ids:
                    query = query.filter(Document.id.in_(ids))
                else:
                    query = query.filter(Document.status.in_(statuses or ["failed"]))

                result_ids: List[int] = []
                for doc in query.all():
                    doc.status = "pending"
                    doc.metadata_json = None
                    result_ids.append(doc.id)
                return result_ids
        except Exception as e:
            if isinstance(e, BaseException):
                raise
            logger.error(f"重置待入库文档失败: {e}")
            raise ExceptionFactory.database_error(f"重置待入库文档失败: {e}")

    @staticmethod
    def get_documents(
        status: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
        knowledge_base_id: Optional[int] = None,
        sort_by: Optional[str] = None,
        order: Optional[str] = None,
    ) -> tuple:
        """获取文档列表。

        Args:
            status: 文档状态过滤（pending/processing/completed/failed）
            limit: 返回数量限制
            offset: 偏移量
            knowledge_base_id: 按知识库过滤；不传则返回全部

        Returns:
            文档列表
        """
        try:
            with DatabaseFactory.session_scope() as session:
                # 软删除的记录不进列表（第 56 轮）：它们在回收站里。
                # 这一条漏了，「删了还在列表里」——最典型的软删除事故。
                query = session.query(Document).filter(Document.deleted_at.is_(None))

                if status:
                    query = query.filter(Document.status == status)
                if knowledge_base_id is not None:
                    # 历史文档归属为空，视为默认库的文档
                    if knowledge_base_id == DEFAULT_KB_ID:
                        query = query.filter(
                            (Document.knowledge_base_id == knowledge_base_id) | (Document.knowledge_base_id.is_(None))
                        )
                    else:
                        query = query.filter(Document.knowledge_base_id == knowledge_base_id)

                # 先取总数——前端靠它算页数，用 len(items) 会永远只有一页
                total = query.count()

                query = apply_sort(
                    query,
                    Document,
                    sort_by,
                    order,
                    {
                        "id": Document.id,
                        "file_name": Document.file_name,
                        "chunk_count": Document.chunk_count,
                        "status": Document.status,
                        "created_at": Document.created_at,
                    },
                    Document.created_at.desc(),
                )
                documents = query.offset(offset).limit(limit).all()

                return [doc.to_dict() for doc in documents], total
        except Exception as e:
            logger.error(f"获取文档列表失败: {e}")
            raise ExceptionFactory.database_error(f"获取文档列表失败: {e}")

    @staticmethod
    def get_document(document_id: int) -> dict:
        """获取文档详情。

        Args:
            document_id: 文档ID

        Returns:
            文档详情
        """
        try:
            with DatabaseFactory.session_scope() as session:
                document = session.query(Document).filter(Document.id == document_id).first()

                if document is None:
                    raise ExceptionFactory.not_found(
                        f"文档不存在: {document_id}",
                        ErrorCode.NOT_FOUND,
                    )

                return document.to_dict()
        except Exception as e:
            if isinstance(e, BaseException):
                raise
            logger.error(f"获取文档详情失败: {e}")
            raise ExceptionFactory.database_error(f"获取文档详情失败: {e}")

    @staticmethod
    def delete_document(document_id: int) -> bool:
        """删除文档。

        Args:
            document_id: 文档ID

        Returns:
            是否成功
        """
        try:
            with DatabaseFactory.session_scope() as session:
                document = session.query(Document).filter(Document.id == document_id).first()

                if document is None:
                    raise ExceptionFactory.not_found(
                        f"文档不存在: {document_id}",
                        ErrorCode.NOT_FOUND,
                    )

                # 软删除（第 56 轮）：只打时间戳，**不动磁盘文件**——
                # 删了文件，「从回收站恢复」出来的就是一条指向空路径的记录，
                # 点开就报错。文件只在回收站的「彻底删除」里 unlink。
                from ..services.trash_service import soft_delete

                soft_delete(document)
                session.flush()

                # 第 149 轮：删除文档必须同时取消它的入库任务。否则 worker
                # 还在跑，跑完又把状态写成 completed —— 一条已删除的文档
                # 在队列里显示「已完成」，而检索里查不到它。
                from .ingest_queue import cancel_for_document

                # 传当前事务：另开一个写事务在 SQLite 下会撞 database is locked
                # （软删除已经在这条连接上开始写了）。
                cancel_for_document(document_id, session=session)

                logger.info(f"文档已移入回收站: {document_id}")
                return True
        except Exception as e:
            if isinstance(e, BaseException):
                raise
            logger.error(f"删除文档失败: {e}")
            raise ExceptionFactory.database_error(f"删除文档失败: {e}")

    @staticmethod
    def get_statistics() -> dict:
        """获取知识库统计。

        Returns:
            统计数据
        """
        try:
            with DatabaseFactory.session_scope() as session:
                from sqlalchemy import func

                # 总文档数
                total_count = session.query(func.count(Document.id)).filter(
                    Document.deleted_at.is_(None)
                ).scalar()

                # 各状态文档数
                status_counts = {}
                for status in ["pending", "processing", "completed", "failed"]:
                    count = session.query(func.count(Document.id)).filter(
                        Document.status == status, Document.deleted_at.is_(None)
                    ).scalar()
                    status_counts[status] = count

                # 总切块数
                total_chunks = session.query(func.sum(Document.chunk_count)).filter(
                    Document.deleted_at.is_(None)
                ).scalar() or 0

                # 总文件大小
                total_size = session.query(func.sum(Document.file_size)).filter(
                    Document.deleted_at.is_(None)
                ).scalar() or 0

                return {
                    "total_documents": total_count,
                    "status_counts": status_counts,
                    "total_chunks": total_chunks,
                    "total_size_bytes": total_size,
                    "total_size_mb": round(total_size / (1024 * 1024), 2) if total_size else 0,
                }
        except Exception as e:
            logger.error(f"获取知识库统计失败: {e}")
            raise ExceptionFactory.database_error(f"获取知识库统计失败: {e}")
