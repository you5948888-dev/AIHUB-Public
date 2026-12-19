"""文件分析服务：业务 / 标签分类 / 标签 / 文件。

- 业务：文件分析里的顶层分组
- 标签分类：标签的归组
- 标签：挂在文件上的自由标签
- 文件：待分析 / 已登记的业务文件，可一键入知识库

设计要点（都对应一条「容易写成假象」的坑）：

1. **删除有关联的对象要报出来，不能静默改名**。
   删业务时若下面还有文件，直接删会让那些文件的 business_id 指向一个
   不存在的业务 —— 列表里显示成空白。这里**拒绝删除**并说清有几个文件，
   让用户先处理；而不是「成功删除」然后留下一堆孤儿。
2. **文件带标签**：标签用 id 数组存；返回时补 category_name，
   让前端一次拿全，不必再查一轮。
3. **一键入知识库**要真的建立关联（写回 knowledge_base_id / document_id），
   不能只弹一个「已提交」。
"""

from typing import List, Optional

from ..core import BaseException, ExceptionFactory, get_logger
from ..core.database import DatabaseFactory
from ..models import AnalysisFile, Business, Document, Tag, TagCategory
from ..utils.helpers import utc_now

logger = get_logger(__name__)


class AnalysisService:
    """文件分析服务。"""

    # ---------------------------------------------------------------- 业务

    @staticmethod
    def list_businesses() -> dict:
        try:
            from sqlalchemy import func

            with DatabaseFactory.session_scope() as session:
                rows = session.query(Business).order_by(Business.id.desc()).all()
                counts = dict(
                    session.query(AnalysisFile.business_id, func.count(AnalysisFile.id))
                    .group_by(AnalysisFile.business_id)
                    .all()
                )
                items = []
                for row in rows:
                    d = row.to_dict()
                    d["file_count"] = int(counts.get(row.id, 0))
                    items.append(d)
                return {"items": items, "total": len(items)}
        except BaseException:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.error(f"获取业务列表失败: {exc}")
            raise ExceptionFactory.database_error(f"获取业务列表失败: {exc}")

    @staticmethod
    def create_business(name: str, code: Optional[str] = None, description: Optional[str] = None) -> dict:
        name = (name or "").strip()
        if not name:
            raise ExceptionFactory.validation("业务名称不能为空")
        try:
            with DatabaseFactory.session_scope() as session:
                if session.query(Business).filter(Business.name == name).first():
                    raise ExceptionFactory.validation(f"业务已存在：{name}")
                row = Business(name=name, code=(code or "").strip() or None, description=description)
                session.add(row)
                session.flush()
                return row.to_dict()
        except BaseException:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.error(f"创建业务失败: {exc}")
            raise ExceptionFactory.database_error(f"创建业务失败: {exc}")

    @staticmethod
    def update_business(business_id: int, name: str, code=None, description=None) -> dict:
        name = (name or "").strip()
        if not name:
            raise ExceptionFactory.validation("业务名称不能为空")
        try:
            with DatabaseFactory.session_scope() as session:
                row = session.query(Business).filter(Business.id == business_id).first()
                if not row:
                    raise ExceptionFactory.not_found(f"业务不存在：{business_id}")
                dup = session.query(Business).filter(Business.name == name, Business.id != business_id).first()
                if dup:
                    raise ExceptionFactory.validation(f"业务已存在：{name}")
                row.name = name
                row.code = (code or "").strip() or None
                row.description = description
                session.flush()
                return row.to_dict()
        except BaseException:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.error(f"更新业务失败: {exc}")
            raise ExceptionFactory.database_error(f"更新业务失败: {exc}")

    @staticmethod
    def delete_business(business_id: int) -> dict:
        try:
            with DatabaseFactory.session_scope() as session:
                row = session.query(Business).filter(Business.id == business_id).first()
                if not row:
                    raise ExceptionFactory.not_found(f"业务不存在：{business_id}")
                # 只数**没被删**的文件：回收站里的文件不该拦住业务删除（第 56 轮）
                n = (
                    session.query(AnalysisFile)
                    .filter(
                        AnalysisFile.business_id == business_id,
                        AnalysisFile.deleted_at.is_(None),
                    )
                    .count()
                )
                if n:
                    # **拒绝**而不是静默删：删掉会让 n 份文件的归属变成空白
                    raise ExceptionFactory.validation(
                        f"该业务下还有 {n} 份文件，请先移动或删除这些文件再删业务"
                    )
                session.delete(row)
                return {"id": business_id, "deleted": True}
        except BaseException:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.error(f"删除业务失败: {exc}")
            raise ExceptionFactory.database_error(f"删除业务失败: {exc}")

    # ------------------------------------------------------------ 标签分类

    @staticmethod
    def list_tag_categories() -> dict:
        try:
            with DatabaseFactory.session_scope() as session:
                from sqlalchemy import func

                rows = session.query(TagCategory).order_by(
                    TagCategory.sort_order, TagCategory.id
                ).all()
                counts = dict(
                    session.query(Tag.category_id, func.count(Tag.id))
                    .group_by(Tag.category_id)
                    .all()
                )
                items = []
                for row in rows:
                    d = row.to_dict()
                    d["tag_count"] = int(counts.get(row.id, 0))
                    items.append(d)
                return {"items": items, "total": len(items)}
        except BaseException:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.error(f"获取标签分类失败: {exc}")
            raise ExceptionFactory.database_error(f"获取标签分类失败: {exc}")

    @staticmethod
    def create_tag_category(name: str, description=None, color=None, sort_order: int = 0,
                            enabled: Optional[bool] = None) -> dict:
        name = (name or "").strip()
        if not name:
            raise ExceptionFactory.validation("分类名称不能为空")
        try:
            with DatabaseFactory.session_scope() as session:
                if session.query(TagCategory).filter(TagCategory.name == name).first():
                    raise ExceptionFactory.validation(f"分类已存在：{name}")
                row = TagCategory(
                    name=name,
                    description=description,
                    color=(color or "").strip() or None,
                    sort_order=sort_order or 0,
                    enabled=1 if enabled is None else (1 if enabled else 0),
                )
                session.add(row)
                session.flush()
                return row.to_dict()
        except BaseException:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.error(f"创建标签分类失败: {exc}")
            raise ExceptionFactory.database_error(f"创建标签分类失败: {exc}")

    @staticmethod
    def update_tag_category(cat_id: int, name: str, description=None, color=None, sort_order: int = 0,
                            enabled: Optional[bool] = None) -> dict:
        name = (name or "").strip()
        if not name:
            raise ExceptionFactory.validation("分类名称不能为空")
        try:
            with DatabaseFactory.session_scope() as session:
                row = session.query(TagCategory).filter(TagCategory.id == cat_id).first()
                if not row:
                    raise ExceptionFactory.not_found(f"分类不存在：{cat_id}")
                dup = (
                    session.query(TagCategory)
                    .filter(TagCategory.name == name, TagCategory.id != cat_id)
                    .first()
                )
                if dup:
                    raise ExceptionFactory.validation(f"分类已存在：{name}")
                row.name = name
                row.description = description
                row.color = (color or "").strip() or None
                row.sort_order = sort_order or 0
                # 不传就保持原值：PUT 是无条件覆盖，缺省当 False 会静默把停用的分类改回启用
                if enabled is not None:
                    row.enabled = 1 if enabled else 0
                session.flush()
                return row.to_dict()
        except BaseException:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.error(f"更新标签分类失败: {exc}")
            raise ExceptionFactory.database_error(f"更新标签分类失败: {exc}")

    @staticmethod
    def delete_tag_category(cat_id: int) -> dict:
        try:
            with DatabaseFactory.session_scope() as session:
                row = session.query(TagCategory).filter(TagCategory.id == cat_id).first()
                if not row:
                    raise ExceptionFactory.not_found(f"分类不存在：{cat_id}")
                n = session.query(Tag).filter(Tag.category_id == cat_id).count()
                if n:
                    raise ExceptionFactory.validation(
                        f"该分类下还有 {n} 个标签，请先删除或移动这些标签再删分类"
                    )
                session.delete(row)
                return {"id": cat_id, "deleted": True}
        except BaseException:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.error(f"删除标签分类失败: {exc}")
            raise ExceptionFactory.database_error(f"删除标签分类失败: {exc}")

    # ---------------------------------------------------------------- 标签

    @staticmethod
    def list_tags(category_id: Optional[int] = None) -> dict:
        try:
            with DatabaseFactory.session_scope() as session:
                cats = {c.id: c.name for c in session.query(TagCategory).all()}
                q = session.query(Tag)
                if category_id is not None:
                    q = q.filter(Tag.category_id == category_id)
                rows = q.order_by(Tag.id.desc()).all()
                items = [r.to_dict(cats.get(r.category_id)) for r in rows]
                return {"items": items, "total": len(items)}
        except BaseException:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.error(f"获取标签列表失败: {exc}")
            raise ExceptionFactory.database_error(f"获取标签列表失败: {exc}")

    @staticmethod
    def create_tag(name: str, category_id: Optional[int] = None, color=None,
                   description=None, enabled: Optional[bool] = None) -> dict:
        name = (name or "").strip()
        if not name:
            raise ExceptionFactory.validation("标签名称不能为空")
        try:
            with DatabaseFactory.session_scope() as session:
                if category_id is not None:
                    cat = session.query(TagCategory).filter(TagCategory.id == category_id).first()
                    if not cat:
                        raise ExceptionFactory.validation(f"标签分类不存在：{category_id}")
                dup = (
                    session.query(Tag)
                    .filter(Tag.name == name, Tag.category_id == category_id)
                    .first()
                )
                if dup:
                    raise ExceptionFactory.validation(f"该分类下已有标签：{name}")
                row = Tag(
                    name=name,
                    category_id=category_id,
                    color=(color or "").strip() or None,
                    description=(description or "").strip() or None,
                    enabled=1 if enabled is None else (1 if enabled else 0),
                )
                session.add(row)
                session.flush()
                cat_name = None
                if row.category_id is not None:
                    cat_name = session.query(TagCategory).filter(
                        TagCategory.id == row.category_id
                    ).first().name
                return row.to_dict(cat_name)
        except BaseException:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.error(f"创建标签失败: {exc}")
            raise ExceptionFactory.database_error(f"创建标签失败: {exc}")

    @staticmethod
    def update_tag(tag_id: int, name: str, category_id=None, color=None,
                   description=None, enabled: Optional[bool] = None) -> dict:
        name = (name or "").strip()
        if not name:
            raise ExceptionFactory.validation("标签名称不能为空")
        try:
            with DatabaseFactory.session_scope() as session:
                row = session.query(Tag).filter(Tag.id == tag_id).first()
                if not row:
                    raise ExceptionFactory.not_found(f"标签不存在：{tag_id}")
                if category_id is not None:
                    if not session.query(TagCategory).filter(TagCategory.id == category_id).first():
                        raise ExceptionFactory.validation(f"标签分类不存在：{category_id}")
                dup = (
                    session.query(Tag)
                    .filter(Tag.name == name, Tag.category_id == category_id, Tag.id != tag_id)
                    .first()
                )
                if dup:
                    raise ExceptionFactory.validation(f"该分类下已有标签：{name}")
                row.name = name
                row.category_id = category_id
                row.color = (color or "").strip() or None
                # 备注：不传=不动；传空串=清空（参考站弹窗的「备注」总是会提交，空就是不填）
                if description is not None:
                    row.description = description.strip() or None
                # 是否启用：不传=不动，否则停用过的标签会被 PUT 静默改回启用（R234 同类坑）
                if enabled is not None:
                    row.enabled = 1 if enabled else 0
                session.flush()
                cat_name = None
                if row.category_id is not None:
                    c = session.query(TagCategory).filter(TagCategory.id == row.category_id).first()
                    cat_name = c.name if c else None
                return row.to_dict(cat_name)
        except BaseException:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.error(f"更新标签失败: {exc}")
            raise ExceptionFactory.database_error(f"更新标签失败: {exc}")

    @staticmethod
    def delete_tag(tag_id: int) -> dict:
        try:
            with DatabaseFactory.session_scope() as session:
                row = session.query(Tag).filter(Tag.id == tag_id).first()
                if not row:
                    raise ExceptionFactory.not_found(f"标签不存在：{tag_id}")
                # 从所有文件的标签数组里摘掉它 —— 否则文件会挂着一个
                # 已不存在的标签 id，前端渲染成空白 chip
                affected = 0
                for f in session.query(AnalysisFile).all():
                    ids = f.to_dict()["tag_ids"]
                    if tag_id in ids:
                        ids = [i for i in ids if i != tag_id]
                        import json

                        f.tag_ids_json = json.dumps(ids, ensure_ascii=False) if ids else None
                        affected += 1
                session.delete(row)
                return {"id": tag_id, "deleted": True, "unlinked_from_files": affected}
        except BaseException:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.error(f"删除标签失败: {exc}")
            raise ExceptionFactory.database_error(f"删除标签失败: {exc}")

    # ---------------------------------------------------------------- 文件

    @staticmethod
    def list_files(
        business_id: Optional[int] = None,
        tag_id: Optional[int] = None,
        status: Optional[str] = None,
        keyword: Optional[str] = None,
        task_name: Optional[str] = None,
        created_from: Optional[str] = None,
        created_to: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict:
        """``task_name`` / ``created_from`` / ``created_to`` 是参考站文件管理工具条的
        两个筛选（任务名称、创建时间范围）。日期按 ``YYYY-MM-DD`` 收，**按天**过滤：
        ``created_to`` 当天整天都算（`< 次日 0 点`），否则选「今天」会查不到今天下午的记录。
        """
        from datetime import datetime, timedelta

        def _day(raw: str, field: str):
            try:
                return datetime.strptime(str(raw).strip(), "%Y-%m-%d")
            except ValueError:
                raise ExceptionFactory.validation(f"{field} 需要 YYYY-MM-DD：{raw}")

        try:
            with DatabaseFactory.session_scope() as session:
                biz = {b.id: b.name for b in session.query(Business).all()}
                tag = {t.id: t.name for t in session.query(Tag).all()}
                # 软删除的记录不进列表（第 56 轮）：它们在回收站里。
                q = session.query(AnalysisFile).filter(AnalysisFile.deleted_at.is_(None))
                if business_id is not None:
                    q = q.filter(AnalysisFile.business_id == business_id)
                if status:
                    q = q.filter(AnalysisFile.status == status)
                if keyword:
                    q = q.filter(AnalysisFile.file_name.ilike(f"%{keyword}%"))
                if task_name:
                    q = q.filter(AnalysisFile.task_name.ilike(f"%{task_name}%"))
                if created_from:
                    q = q.filter(AnalysisFile.created_at >= _day(created_from, "创建时间起"))
                if created_to:
                    q = q.filter(
                        AnalysisFile.created_at < _day(created_to, "创建时间止") + timedelta(days=1)
                    )
                if tag_id is not None:
                    # 标签存在 JSON 数组里：能用 LIKE 粗筛，但为准确起见在内存里过滤后
                    # 再分页（标签数量少，代价可接受）。**先过滤再切片**，
                    # 否则会出现「总数说 10、这页 3 条」的怪现象。
                    rows = q.order_by(AnalysisFile.id.desc()).all()
                    rows = [
                        r for r in rows
                        if tag_id in (r.to_dict()["tag_ids"])
                    ]
                    total = len(rows)
                    page = rows[offset : offset + limit]
                else:
                    total = q.count()
                    page = q.order_by(AnalysisFile.id.desc()).offset(offset).limit(limit).all()
                # 第 210 轮：解析详情要真值 —— 批量取关联文档的状态/分块数/正文长度。
                # 只取长度不取正文（正文可能很大），一条 SQL 解决，不按行 N+1。
                doc_ids = [r.document_id for r in page if r.document_id]
                parsed = {}
                if doc_ids:
                    from sqlalchemy import func

                    for did, st, chunks, meta_raw, chars in (
                        session.query(
                            Document.id,
                            Document.status,
                            Document.chunk_count,
                            Document.metadata_json,
                            func.length(Document.content),
                        )
                        .filter(Document.id.in_(doc_ids))
                        .all()
                    ):
                        meta = {}
                        if meta_raw:
                            try:
                                import json as _json

                                meta = _json.loads(meta_raw) or {}
                            except (ValueError, TypeError):
                                meta = {}
                        parsed[did] = {
                            "status": st or "pending",
                            "chunks": chunks or 0,
                            # 字数优先用解析时记下的源文本字数；老文档没这个值时才退回正文长度
                            "chars": meta.get("source_chars") if meta.get("source_chars") is not None else chars,
                            "language": meta.get("language") or "",
                        }
                import os

                items = []
                for r in page:
                    d = r.to_dict(biz.get(r.business_id), parse=parsed.get(r.document_id))
                    # 原件是不是还在磁盘上，按事实判断；路径写着但文件没了也得说没有
                    d["has_original"] = bool(r.file_path and os.path.isfile(r.file_path))
                    d["tags"] = [
                        {"id": tid, "name": tag.get(tid, f"#{tid}")} for tid in d["tag_ids"]
                    ]
                    items.append(d)
                return {
                    "items": items,
                    "total": total,
                    "limit": limit,
                    "offset": offset,
                    "has_more": offset + len(items) < total,
                }
        except BaseException:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.error(f"获取文件列表失败: {exc}")
            raise ExceptionFactory.database_error(f"获取文件列表失败: {exc}")

    @staticmethod
    def create_file(
        file_name: str,
        task_name: Optional[str] = None,
        business_id: Optional[int] = None,
        file_size: int = 0,
        file_type: Optional[str] = None,
        tag_ids: Optional[List[int]] = None,
        summary: Optional[str] = None,
        source: Optional[str] = None,
    ) -> dict:
        import json
        import os

        file_name = (file_name or "").strip()
        if not file_name:
            raise ExceptionFactory.validation("文件名不能为空")
        try:
            with DatabaseFactory.session_scope() as session:
                if business_id is not None:
                    if not session.query(Business).filter(Business.id == business_id).first():
                        raise ExceptionFactory.validation(f"业务不存在：{business_id}")
                ext = (file_type or os.path.splitext(file_name)[1].lstrip(".")).lower() or None
                row = AnalysisFile(
                    file_name=file_name,
                    task_name=(task_name or "").strip() or None,
                    file_size=int(file_size or 0),
                    file_type=ext,
                    business_id=business_id,
                    tag_ids_json=json.dumps(tag_ids, ensure_ascii=False) if tag_ids else None,
                    summary=summary,
                    status="pending",
                    source=(source or "local"),
                )
                session.add(row)
                session.flush()
                d = row.to_dict()
                if business_id is not None:
                    b = session.query(Business).filter(Business.id == business_id).first()
                    d["business_name"] = b.name if b else ""
                return d
        except BaseException:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.error(f"创建文件失败: {exc}")
            raise ExceptionFactory.database_error(f"创建文件失败: {exc}")

    @staticmethod
    def update_file(
        file_id: int,
        business_id: Optional[int] = None,
        tag_ids: Optional[List[int]] = None,
        status: Optional[str] = None,
        summary: Optional[str] = None,
        events: Optional[str] = None,
        persons: Optional[str] = None,
        organizations: Optional[str] = None,
        business_id_provided: Optional[bool] = None,
    ) -> dict:
        """`business_id_provided` 区分「没传」与「显式传 null」。

        只判断 `business_id is not None` 会把「（不归业务）」静默当成「没改」：
        下拉里选了、保存也提示成功，重新打开仍是原业务。
        """
        import json

        try:
            with DatabaseFactory.session_scope() as session:
                row = session.query(AnalysisFile).filter(AnalysisFile.id == file_id).first()
                if not row:
                    raise ExceptionFactory.not_found(f"文件不存在：{file_id}")
                provided = business_id is not None if business_id_provided is None else business_id_provided
                if provided:
                    if business_id is not None:
                        if not session.query(Business).filter(Business.id == business_id).first():
                            raise ExceptionFactory.validation(f"业务不存在：{business_id}")
                    row.business_id = business_id
                if tag_ids is not None:
                    row.tag_ids_json = json.dumps(tag_ids, ensure_ascii=False) if tag_ids else None
                if status is not None:
                    if status not in ("pending", "analyzing", "completed", "failed"):
                        raise ExceptionFactory.validation(f"状态非法：{status}")
                    row.status = status
                if summary is not None:
                    row.summary = summary
                # 第 212 轮：编辑弹窗的三个抽取字段（空串按「清空」处理，不写回 None）
                if events is not None:
                    row.events = events
                if persons is not None:
                    row.persons = persons
                if organizations is not None:
                    row.organizations = organizations
                session.flush()
                d = row.to_dict()
                if row.business_id is not None:
                    b = session.query(Business).filter(Business.id == row.business_id).first()
                    d["business_name"] = b.name if b else ""
                tag = {t.id: t.name for t in session.query(Tag).all()}
                d["tags"] = [{"id": tid, "name": tag.get(tid, f"#{tid}")} for tid in d["tag_ids"]]
                return d
        except BaseException:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.error(f"更新文件失败: {exc}")
            raise ExceptionFactory.database_error(f"更新文件失败: {exc}")

    @staticmethod
    def delete_file(file_id: int) -> dict:
        try:
            with DatabaseFactory.session_scope() as session:
                row = session.query(AnalysisFile).filter(AnalysisFile.id == file_id).first()
                if not row:
                    raise ExceptionFactory.not_found(f"文件不存在：{file_id}")
                if row.deleted_at is not None:
                    raise ExceptionFactory.validation(f"文件 #{file_id} 已在回收站里")
                # 软删除（第 56 轮）：只打时间戳，进回收站可恢复。
                row.deleted_at = utc_now()
                return {"id": file_id, "deleted": True}
        except BaseException:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.error(f"删除文件失败: {exc}")
            raise ExceptionFactory.database_error(f"删除文件失败: {exc}")

    @staticmethod
    def upload_files(
        files: list,
        task_name: Optional[str] = None,
        business_id: Optional[int] = None,
        tag_ids: Optional[List[int]] = None,
    ) -> dict:
        """把**原件**落到磁盘并解析出文本（第 217 轮）。

        以前上传只登记文件名与大小，原件根本没存 —— 于是「下载」只能是句提示，
        三个进度列也永远没有真值。这里存的是原件本身，不是名字。

        解析失败（格式不支持 / 空文件）**照样登记成功**，只是 ``parsed_chars=0``
        并在结果里写明原因 —— 上传成功和解析成功是两件事，不能混成一个结论。
        """
        import json
        import uuid
        from pathlib import Path

        root = Path("data/analysis_uploads")
        root.mkdir(parents=True, exist_ok=True)
        out = []
        for name, data in files:
            ext = Path(name).suffix.lower()
            stored = root / f"{uuid.uuid4().hex}{ext}"
            stored.write_bytes(data)
            text = ""
            parse_note = ""
            try:
                from ..rag.indexing import load_single_document

                docs = load_single_document(stored)
                text = "\n".join((d.page_content or "") for d in docs)[:500000]
                if not text.strip():
                    parse_note = "原件里没有可提取的文本"
            except Exception as exc:  # noqa: BLE001 解析失败不影响登记
                parse_note = f"未解析出文本：{exc}"
                logger.warning(f"分析文件解析失败 {name}: {exc}")
            with DatabaseFactory.session_scope() as session:
                if business_id is not None:
                    if not session.query(Business).filter(Business.id == business_id).first():
                        raise ExceptionFactory.validation(f"业务不存在：{business_id}")
                row = AnalysisFile(
                    file_name=(name or "").strip() or stored.name,
                    file_path=str(stored.resolve()),
                    file_size=len(data),
                    file_type=ext.lstrip(".") or None,
                    business_id=business_id,
                    task_name=(task_name or "").strip() or None,
                    tag_ids_json=json.dumps(tag_ids, ensure_ascii=False) if tag_ids else None,
                    source="local",
                    content=text or None,
                    parsed_chars=len(text) if text else 0,
                    status="pending",
                )
                session.add(row)
                session.flush()
                d = row.to_dict()
                d["has_original"] = True
                d["parse_note"] = parse_note
                out.append(d)
        return {"items": out, "total": len(out)}

    @staticmethod
    def download_path(file_id: int):
        """返回 (磁盘路径, 展示文件名)。没有原件就报 404 —— 不假装能下载。"""
        import os

        with DatabaseFactory.session_scope() as session:
            row = session.query(AnalysisFile).filter(AnalysisFile.id == file_id).first()
            if not row:
                raise ExceptionFactory.not_found(f"文件不存在：{file_id}")
            if not row.file_path or not os.path.isfile(row.file_path):
                raise ExceptionFactory.not_found(
                    "这条记录没有原件（只登记了文件名与大小），无法下载"
                )
            return str(row.file_path), row.file_name

    @staticmethod
    def file_content(file_id: int) -> dict:
        """解析后的正文（第 231 轮，「查看原文」在弹窗里就地展开用）。

        只返回**真解析出来的**文本：只登记了元数据、解析失败、或原件里没有可提取文字的，
        ``content`` 就是空串、``parsed_chars`` 是 0，前端显示 `-` ——
        不拿文件名或原件二进制冒充正文。
        """
        with DatabaseFactory.session_scope() as session:
            row = session.query(AnalysisFile).filter(AnalysisFile.id == file_id).first()
            if not row:
                raise ExceptionFactory.not_found(f"文件不存在：{file_id}")
            text = row.content or ""
            return {
                "file_id": row.id,
                "content": text,
                "parsed_chars": (row.parsed_chars or 0) or len(text),
            }


    @staticmethod
    def link_to_knowledge_base(file_id: int, knowledge_base_id: int, document_id: int) -> dict:
        """把分析文件与一份知识库文档关联起来。

        **必须真的写回** —— 只在上传成功后弹一句「已提交」、却不落关联，
        界面会永远显示「未入库」，用户以为没成功、反复点。
        """
        try:
            with DatabaseFactory.session_scope() as session:
                row = session.query(AnalysisFile).filter(AnalysisFile.id == file_id).first()
                if not row:
                    raise ExceptionFactory.not_found(f"文件不存在：{file_id}")
                row.knowledge_base_id = knowledge_base_id
                row.document_id = document_id
                session.flush()
                d = row.to_dict()
                return d
        except BaseException:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.error(f"关联知识库失败: {exc}")
            raise ExceptionFactory.database_error(f"关联知识库失败: {exc}")

    @staticmethod
    def unlink_knowledge_base(file_id: int) -> dict:
        try:
            with DatabaseFactory.session_scope() as session:
                row = session.query(AnalysisFile).filter(AnalysisFile.id == file_id).first()
                if not row:
                    raise ExceptionFactory.not_found(f"文件不存在：{file_id}")
                row.knowledge_base_id = None
                row.document_id = None
                session.flush()
                return row.to_dict()
        except BaseException:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.error(f"解除知识库关联失败: {exc}")
            raise ExceptionFactory.database_error(f"解除知识库关联失败: {exc}")
