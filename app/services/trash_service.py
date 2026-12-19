"""回收站服务（第 56 轮）。

**为什么要软删除**：删除是不可逆的，而用户点「删除」时并不知道自己删的是什么
（列表里往往只有一行文字）。企业系统里「误删 → 找回来」是刚需，
所以删除先只打时间戳（`deleted_at`），进回收站；真要清掉再走「彻底删除」。

三类对象进回收站：知识库文档 / 生成记录 / 文件分析文件。

三条容易写成假象的地方（本模块的判据）：

1. **软删除不能动磁盘文件**。文档删除原来会 `unlink` 源文件——
   那样「恢复」出来的是一个指向空路径的记录，点开就报错。
   文件只在**彻底删除**时 unlink。
2. **恢复要检查重名/重父**：文件分析文件恢复时，它归属的业务可能已被删除——
   那时 `business_id` 指向不存在的行，列表里显示成空白。这里**恢复时校验**，
   父对象不在就把它归到「未分组」，并如实说明。
3. **列表查询必须过滤** `deleted_at IS NULL`，否则删了还在列表里。
   这条要靠各列表自己改——本模块只保证回收站这一侧。
"""

from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from ..core import BaseException, ExceptionFactory, get_logger
from ..core.database import DatabaseFactory
from ..models import AnalysisFile, Business, ContentRecord, Document
from ..utils.helpers import utc_now

logger = get_logger(__name__)

#: 回收站支持的类别 → (模型, 展示名字段, 中文名)。
#: 加一处即可支持新类型；接口与前端都按这张表工作，不各写一份。
TRASH_TYPES: dict = {
    "document": (Document, "file_name", "知识库文档"),
    "content_record": (ContentRecord, "template_name", "生成记录"),
    "analysis_file": (AnalysisFile, "file_name", "分析文件"),
}


def _label(model, field: str, obj) -> str:
    """取一条记录的人类可读名字；取不到就退回 `#id`。"""
    try:
        v = getattr(obj, field, None)
    except Exception:  # noqa: BLE001
        v = None
    return str(v) if v else f"#{getattr(obj, 'id', '?')}"


class TrashService:
    """回收站：列出 / 恢复 / 彻底删除 / 清空 / 过期清理。"""

    #: 默认保留天数。配置键 ``trash.retention_days``。
    #: **0 或负数 = 永久保留**（不做自动清理）——这是个有意的逃生门：
    #: 有些部署把回收站当归档用，自动删掉它们的东西是数据事故。
    DEFAULT_RETENTION_DAYS = 30

    @staticmethod
    def retention_days() -> int:
        """当前保留天数（<=0 表示永久保留）。"""
        try:
            from ..core.config import ConfigFactory

            v = ConfigFactory().get("trash.retention_days", TrashService.DEFAULT_RETENTION_DAYS)
            return int(v)
        except Exception as exc:  # noqa: BLE001
            # 配置读不出来时**不猜**：退回默认值并留痕。
            # 猜成 0（永久保留）会让回收站无限膨胀；猜成很大的天数会误删。
            logger.warning(f"读取回收站保留天数失败，退回默认 {TrashService.DEFAULT_RETENTION_DAYS}: {exc}")
            return TrashService.DEFAULT_RETENTION_DAYS

    @staticmethod
    def cleanup_expired(now: Optional[datetime] = None) -> dict:
        """清理超过保留期的条目。返回各类别清理条数与保留天数。

        判据：**保留天数 <=0 时什么都不做**（永久保留），
        且返回值里要带上这个事实，别让调用方以为「清理了 0 条 = 没问题」。
        """
        days = TrashService.retention_days()
        if days <= 0:
            return {"purged": {k: 0 for k in TRASH_TYPES}, "total": 0,
                    "retention_days": days, "skipped": True,
                    "reason": "保留天数为 0（永久保留），未执行自动清理"}
        cutoff = (now or utc_now()) - timedelta(days=days)
        purged: dict = {}
        for k, (model, field, cn) in TRASH_TYPES.items():
            n = 0
            with DatabaseFactory.session_scope() as session:
                rows = (
                    session.query(model)
                    .filter(model.deleted_at.isnot(None), model.deleted_at < cutoff)
                    .all()
                )
                for obj in rows:
                    if k == "document" and getattr(obj, "file_path", None):
                        try:
                            p = Path(obj.file_path)
                            if p.exists():
                                p.unlink()
                        except OSError as exc:  # noqa: BLE001
                            logger.warning(f"清理过期文档时未能移除文件 {obj.file_path}: {exc}")
                    session.delete(obj)
                    n += 1
                session.flush()
            purged[k] = n
        total = sum(purged.values())
        if total:
            logger.info(f"回收站过期清理（保留 {days} 天）：{purged}")
        return {"purged": purged, "total": total, "retention_days": days, "skipped": False}

    @staticmethod
    def _check_kind(kind: str):
        if kind not in TRASH_TYPES:
            raise ExceptionFactory.validation(
                f"不支持的回收站类别: {kind}（可用：{', '.join(TRASH_TYPES)}）"
            )
        return TRASH_TYPES[kind]

    @staticmethod
    def list_trash(kind: Optional[str] = None) -> dict:
        """列出回收站里的条目（按删除时间倒序）。

        `kind` 为空时列出全部类别。返回 `items` 与按类别的计数 `counts` ——
        计数要**如实反映过滤前**的数量，否则「全部」页签上的角标会随筛选变化。

        未知 `kind` **必须报错**：静默返回空列表会被读成「回收站是空的」，
        而真相是「你问的类别不存在」——两者完全不是一回事。
        """
        if kind is not None:
            TrashService._check_kind(kind)
        items: list = []
        counts: dict = {k: 0 for k in TRASH_TYPES}
        with DatabaseFactory.session_scope() as session:
            for k, (model, field, cn) in TRASH_TYPES.items():
                if kind and k != kind:
                    # 计数仍要算全，只是不放进 items
                    counts[k] = session.query(model).filter(model.deleted_at.isnot(None)).count()
                    continue
                rows = (
                    session.query(model)
                    .filter(model.deleted_at.isnot(None))
                    .order_by(model.deleted_at.desc())
                    .all()
                )
                counts[k] = len(rows)
                for obj in rows:
                    items.append({
                        "kind": k,
                        "kind_label": cn,
                        "id": obj.id,
                        "label": _label(model, field, obj),
                        "deleted_at": obj.deleted_at.strftime("%Y-%m-%d %H:%M:%S")
                        if obj.deleted_at else "",
                    })
        items.sort(key=lambda x: x["deleted_at"], reverse=True)
        # 保留策略随列表一起给出：前端要如实显示「N 天后自动清理」，
        # 而不是自己写死一个数字（写死就会与后端配置分叉）。
        return {
            "items": items,
            "total": len(items),
            "counts": counts,
            "retention_days": TrashService.retention_days(),
        }

    @staticmethod
    def restore(kind: str, item_id: int) -> dict:
        """把一条记录从回收站恢复。

        返回 `{"kind","id","label","note"}`；`note` 非空时表示恢复过程中
        有需要用户知道的事（例如原归属业务已不存在，已归入「未分组」）。
        """
        model, field, cn = TrashService._check_kind(kind)
        note = ""
        with DatabaseFactory.session_scope() as session:
            obj = session.query(model).filter(model.id == item_id).first()
            if obj is None:
                raise ExceptionFactory.not_found(f"{cn}不存在: {item_id}")
            if obj.deleted_at is None:
                # 不在回收站里的记录调用恢复：如实说清，不要假装成功
                raise ExceptionFactory.validation(
                    f"{cn} #{item_id} 不在回收站里（可能已被恢复或从未删除）"
                )
            obj.deleted_at = None
            # 文件分析文件：原业务可能已被删除，那时 business_id 指向不存在的行
            if kind == "analysis_file" and getattr(obj, "business_id", None):
                exists = (
                    session.query(Business).filter(Business.id == obj.business_id).first()
                )
                if exists is None:
                    obj.business_id = None
                    note = "原归属业务已不存在，已归入「未分组」"
            session.flush()
            label = _label(model, field, obj)
        logger.info(f"回收站恢复 {kind}#{item_id}")
        return {"kind": kind, "id": item_id, "label": label, "note": note}

    @staticmethod
    def purge(kind: str, item_id: int) -> dict:
        """彻底删除一条记录（不可恢复）。

        文档会同时 unlink 磁盘文件 —— 这是**唯一**该删文件的地方。
        """
        model, field, cn = TrashService._check_kind(kind)
        removed_file = False
        with DatabaseFactory.session_scope() as session:
            obj = session.query(model).filter(model.id == item_id).first()
            if obj is None:
                raise ExceptionFactory.not_found(f"{cn}不存在: {item_id}")
            if obj.deleted_at is None:
                # 不在回收站里的记录不允许直接彻底删除：
                # 那等于给了一条「绕过回收站直接抹掉」的路，回收站就白做了。
                raise ExceptionFactory.validation(
                    f"{cn} #{item_id} 不在回收站里，请先删除再彻底删除"
                )
            label = _label(model, field, obj)
            if kind == "document" and getattr(obj, "file_path", None):
                try:
                    p = Path(obj.file_path)
                    if p.exists():
                        p.unlink()
                        removed_file = True
                except OSError as exc:  # 文件删不掉不该拦住记录删除，但要留痕
                    logger.warning(f"彻底删除文档时未能移除文件 {obj.file_path}: {exc}")
            session.delete(obj)
            session.flush()
        logger.info(f"回收站彻底删除 {kind}#{item_id}（移除文件={removed_file}）")
        return {"kind": kind, "id": item_id, "label": label, "removed_file": removed_file}

    @staticmethod
    def batch(kind: str, ids: list, action: str) -> dict:
        """批量恢复 / 批量彻底删除。

        **逐条容错**：一条失败不拖垮整批 —— 否则用户面对「整批失败」时
        既不知道哪几条成了、也不知道为什么失败。返回成功数与逐条失败明细，
        两边都给：只给成功数，失败的那几条就「消失」了。
        """
        model, field, cn = TrashService._check_kind(kind)
        if action not in ("restore", "purge"):
            raise ExceptionFactory.validation(
                f"不支持的操作: {action}（可用：restore / purge）"
            )
        if not isinstance(ids, list) or not ids:
            raise ExceptionFactory.validation("ids 不能为空")
        ok: list = []
        failed: list = []
        for item_id in ids:
            try:
                if action == "restore":
                    TrashService.restore(kind, int(item_id))
                else:
                    TrashService.purge(kind, int(item_id))
                ok.append(int(item_id))
            except BaseException as exc:
                # 只接**业务异常**（不存在 / 不在回收站）；系统错误照常往上抛 ——
                # 数据库挂了就该整批失败并报出来，而不是把它伪装成「1 条失败」。
                failed.append({
                    "id": item_id,
                    "error": getattr(exc, "message", None) or str(exc),
                })
        return {
            "action": action,
            "kind": kind,
            "succeeded": len(ok),
            "succeeded_ids": ok,
            "failed": failed,
            "total": len(ok) + len(failed),
        }

    @staticmethod
    def empty(kind: Optional[str] = None) -> dict:
        """清空回收站（可只清某一类）。返回各类别实际删除的条数。"""
        purged: dict = {}
        kinds = [kind] if kind else list(TRASH_TYPES)
        for k in kinds:
            model, field, cn = TrashService._check_kind(k)
            n = 0
            with DatabaseFactory.session_scope() as session:
                rows = session.query(model).filter(model.deleted_at.isnot(None)).all()
                for obj in rows:
                    if k == "document" and getattr(obj, "file_path", None):
                        try:
                            p = Path(obj.file_path)
                            if p.exists():
                                p.unlink()
                        except OSError as exc:  # noqa: BLE001
                            logger.warning(f"清空回收站时未能移除文件 {obj.file_path}: {exc}")
                    session.delete(obj)
                    n += 1
                session.flush()
            purged[k] = n
        total = sum(purged.values())
        logger.info(f"回收站已清空：{purged}")
        return {"purged": purged, "total": total}


#: 供其它模块复用的「软删除」原语。各删除路径都走它，
#: 免得每处各写一遍 `xxx.deleted_at = utc_now()`（漏一处就是删不掉）。
def soft_delete(obj) -> None:
    """给一条记录打上删除时间戳（不落库；调用方负责 flush/commit）。"""
    obj.deleted_at = utc_now()
