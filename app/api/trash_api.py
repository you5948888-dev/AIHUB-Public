"""回收站接口（第 56 轮）。

删除先只打时间戳，进回收站；「彻底删除」才真删（文档还会 unlink 磁盘文件）。
路径：

    GET    /api/trash                      列出（可按 kind 过滤）
    POST   /api/trash/{kind}/{item_id}/restore   恢复
    DELETE /api/trash/{kind}/{item_id}     彻底删除
    DELETE /api/trash                      清空（可按 kind）

`kind` 取值见 `TrashService.TRASH_TYPES`：
`document` / `content_record` / `analysis_file`。
"""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from ..core import BaseException, get_logger
from ..core.auth import require_admin
from ..services.trash_service import TRASH_TYPES, TrashService

logger = get_logger(__name__)

# 回收站整组走管理员：恢复与彻底删除是**破坏性且全局**的操作
# （回收站里是所有人的记录，不区分归属），不该由普通用户触发。
router = APIRouter(
    prefix="/api/trash", tags=["回收站"], dependencies=[Depends(require_admin)]
)


@router.get("", summary="列出回收站")
def list_trash(kind: Optional[str] = Query(None, description="按类别过滤，空为全部")):
    """列出回收站条目。`counts` 是**各类别的全量计数**（不受 kind 过滤影响）。"""
    try:
        return {"status": "success", "data": TrashService.list_trash(kind)}
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"列出回收站失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/kinds", summary="支持的回收站类别")
def list_kinds():
    """回收站支持的类别清单 —— 前端按它渲染页签，不写死。"""
    return {
        "status": "success",
        "data": [{"kind": k, "label": v[2]} for k, v in TRASH_TYPES.items()],
    }


@router.post("/{kind}/{item_id}/restore", summary="从回收站恢复")
def restore(kind: str, item_id: int):
    try:
        return {"status": "success", "data": TrashService.restore(kind, item_id)}
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"恢复失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.delete("/{kind}/{item_id}", summary="彻底删除（不可恢复）")
def purge(kind: str, item_id: int):
    try:
        return {"status": "success", "data": TrashService.purge(kind, item_id)}
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"彻底删除失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/cleanup", summary="清理超过保留期的条目")
def cleanup():
    """按 ``trash.retention_days`` 清理过期条目（应用启动时也会自动执行一次）。

    保留天数 <=0 表示永久保留：此时**不清理**，并如实返回 ``skipped=true`` ——
    「清理了 0 条」与「根本没清理」是两回事，不能混成一个数字。
    """
    try:
        return {"status": "success", "data": TrashService.cleanup_expired()}
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"回收站过期清理失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/{kind}/batch", summary="批量恢复 / 批量彻底删除")
def batch(kind: str, payload: dict):
    """逐条容错：一条失败不拖垮整批。

    返回 ``succeeded``（成功数）与 ``failed``（逐条失败明细）——
    两边都给：只给成功数，失败的那几条就「消失」了。
    """
    ids = (payload or {}).get("ids")
    action = (payload or {}).get("action") or "restore"
    try:
        return {"status": "success", "data": TrashService.batch(kind, ids, action)}
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"批量操作失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.delete("", summary="清空回收站")
def empty(kind: Optional[str] = Query(None, description="只清某一类；空为全部")):
    try:
        return {"status": "success", "data": TrashService.empty(kind)}
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"清空回收站失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))
