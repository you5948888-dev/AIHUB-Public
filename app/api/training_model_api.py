"""训练模型登记 API（第 216 轮）。

**这不是训练接口**：只保存配置（模型名称 / 简介 / 数据集 / 基础模型 / 微调方法），
状态恒为「未训练」，进度与 GPU 占用一律为空 —— 没有训练执行器，就不编这些数。
"""

from typing import Optional

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from ..core import BaseException, ExceptionFactory, get_logger
from ..core.database import DatabaseFactory
from ..models.training_model import TRAINING_STATUS_TEXT, TrainingModel

logger = get_logger(__name__)

router = APIRouter(prefix="/api/training-models", tags=["训练模型"])


class TrainingModelIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=25, description="模型名称（参考站 0/25）")
    intro: Optional[str] = Field(None, max_length=300, description="模型简介（参考站 0/300）")
    dataset_name: Optional[str] = Field(None, max_length=200)
    base_model: Optional[str] = Field(None, max_length=100)
    method: Optional[str] = Field(None, max_length=50)


def _task_id(mid: int) -> str:
    """任务 ID 由主键派生：同一行永远是同一个 ID，不需要额外分配器。"""
    return f"TM{mid:06d}"


@router.get("", summary="训练模型列表")
def list_training_models(
    name: Optional[str] = Query(None, description="按模型名称模糊搜索"),
    base_model: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    try:
        with DatabaseFactory.session_scope() as session:
            q = session.query(TrainingModel)
            if name:
                q = q.filter(TrainingModel.name.ilike(f"%{name}%"))
            if base_model:
                q = q.filter(TrainingModel.base_model == base_model)
            if status:
                if status not in TRAINING_STATUS_TEXT:
                    raise ExceptionFactory.validation(f"状态非法：{status}")
                q = q.filter(TrainingModel.status == status)
            total = q.count()
            rows = (
                q.order_by(TrainingModel.id.desc()).offset(offset).limit(limit).all()
            )
            items = [r.to_dict() for r in rows]
            return {
                "status": "success",
                "data": {
                    "items": items,
                    "total": total,
                    "limit": limit,
                    "offset": offset,
                    "has_more": offset + len(items) < total,
                },
            }
    except BaseException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.error(f"获取训练模型列表失败: {exc}")
        raise ExceptionFactory.database_error(f"获取训练模型列表失败: {exc}")


@router.post("", summary="登记一条模型配置（不会开始训练）")
def create_training_model(payload: TrainingModelIn):
    try:
        with DatabaseFactory.session_scope() as session:
            row = TrainingModel(
                name=payload.name.strip(),
                intro=(payload.intro or "").strip() or None,
                dataset_name=(payload.dataset_name or "").strip() or None,
                base_model=(payload.base_model or "").strip() or None,
                method=(payload.method or "").strip() or None,
                status="untrained",
            )
            session.add(row)
            session.flush()
            row.task_id = _task_id(row.id)
            session.flush()
            return {"status": "success", "data": row.to_dict()}
    except BaseException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.error(f"登记训练模型失败: {exc}")
        raise ExceptionFactory.database_error(f"登记训练模型失败: {exc}")


@router.delete("/{model_id}", summary="删除模型配置")
def delete_training_model(model_id: int):
    try:
        with DatabaseFactory.session_scope() as session:
            row = session.query(TrainingModel).filter(TrainingModel.id == model_id).first()
            if not row:
                raise ExceptionFactory.not_found(f"模型不存在：{model_id}")
            session.delete(row)
            return {"status": "success", "data": {"id": model_id, "deleted": True}}
    except BaseException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.error(f"删除训练模型失败: {exc}")
        raise ExceptionFactory.database_error(f"删除训练模型失败: {exc}")


@router.post("/{model_id}/clone", summary="克隆一条模型配置")
def clone_training_model(model_id: int):
    """复制配置，名称加「-副本」。**状态仍是未训练** —— 克隆的是配置，不是训练结果。"""
    try:
        with DatabaseFactory.session_scope() as session:
            src = session.query(TrainingModel).filter(TrainingModel.id == model_id).first()
            if not src:
                raise ExceptionFactory.not_found(f"模型不存在：{model_id}")
            row = TrainingModel(
                name=(src.name or "")[:20] + "-副本",
                intro=src.intro,
                dataset_name=src.dataset_name,
                base_model=src.base_model,
                method=src.method,
                status="untrained",
            )
            session.add(row)
            session.flush()
            row.task_id = _task_id(row.id)
            session.flush()
            return {"status": "success", "data": row.to_dict()}
    except BaseException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.error(f"克隆训练模型失败: {exc}")
        raise ExceptionFactory.database_error(f"克隆训练模型失败: {exc}")
