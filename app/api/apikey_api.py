"""API 密钥API（MaaS 对外调用凭证管理）。

安全约定：完整密钥仅在创建时返回一次，此后只返回前缀与用量，
数据库中存的是 SHA-256 哈希——与主流云平台一致。

**整个模块要求管理员权限。** 密钥是「全平台生效」的凭据：拿到任意一把
就能以平台身份调用模型，且 ``GET`` 会列出全部密钥的前缀。第 25 轮取证
确认此前任何登录用户都能创建 / 吊销密钥（实测 200）。
"""

from typing import Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from ..core import BaseException, ExceptionFactory, get_logger
from ..core.auth import require_admin
from ..core.database import DatabaseFactory
from ..models import ApiKey, generate_key, hash_key

logger = get_logger(__name__)

router = APIRouter(prefix="/api/apikeys", tags=["API 密钥"], dependencies=[Depends(require_admin)])


class ApiKeyCreate(BaseModel):
    """创建密钥。"""

    name: str = Field(..., min_length=1, max_length=100)
    quota: int = Field(0, ge=0, description="调用次数上限，0 表示不限")
    description: Optional[str] = Field(None, max_length=255)


class ApiKeyUpdate(BaseModel):
    """更新密钥（仅允许改名称、配额、启停）。"""

    name: Optional[str] = Field(None, min_length=1, max_length=100)
    quota: Optional[int] = Field(None, ge=0)
    enabled: Optional[bool] = None
    description: Optional[str] = Field(None, max_length=255)


@router.get("", summary="密钥列表")
def list_keys():
    """返回全部密钥（不含密钥本身，仅前缀与用量）。"""
    try:
        with DatabaseFactory.session_scope() as session:
            rows = session.query(ApiKey).order_by(ApiKey.created_at.desc(), ApiKey.id.desc()).all()
            return {"status": "success", "data": [k.to_dict() for k in rows]}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"查询密钥失败: {exc}")
        raise ExceptionFactory.database_error(f"查询密钥失败: {exc}")


@router.post("", summary="创建密钥")
def create_key(payload: ApiKeyCreate):
    """创建一条密钥。

    **响应中的 ``key`` 字段是完整明文，仅此一次返回**，请立即保存。
    之后任何接口都只返回前缀。
    """
    try:
        raw = generate_key()
        with DatabaseFactory.session_scope() as session:
            record = ApiKey(
                name=payload.name.strip(),
                key_hash=hash_key(raw),
                key_prefix=raw[:12] + "…",
                quota=payload.quota,
                description=(payload.description or "").strip() or None,
            )
            session.add(record)
            session.flush()
            data = record.to_dict()
        data["key"] = raw  # 仅此一次
        return {"status": "success", "data": data, "message": "密钥仅显示一次，请立即保存"}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"创建密钥失败: {exc}")
        raise ExceptionFactory.database_error(f"创建密钥失败: {exc}")


@router.put("/{key_id}", summary="更新密钥")
def update_key(key_id: int, payload: ApiKeyUpdate):
    """更新密钥的名称、配额或启停状态。"""
    try:
        with DatabaseFactory.session_scope() as session:
            record = session.query(ApiKey).filter(ApiKey.id == key_id).first()
            if not record:
                raise ExceptionFactory.not_found(f"密钥不存在: {key_id}")
            if payload.name is not None:
                record.name = payload.name.strip()
            if payload.quota is not None:
                record.quota = payload.quota
            if payload.enabled is not None:
                record.enabled = payload.enabled
            if payload.description is not None:
                record.description = payload.description.strip() or None
            session.flush()
            return {"status": "success", "data": record.to_dict()}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"更新密钥失败: {exc}")
        raise ExceptionFactory.database_error(f"更新密钥失败: {exc}")


@router.delete("/{key_id}", summary="吊销密钥")
def delete_key(key_id: int):
    """删除（吊销）一条密钥，立即失效。"""
    try:
        with DatabaseFactory.session_scope() as session:
            record = session.query(ApiKey).filter(ApiKey.id == key_id).first()
            if not record:
                raise ExceptionFactory.not_found(f"密钥不存在: {key_id}")
            session.delete(record)
            return {"status": "success", "data": {"id": key_id}}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"删除密钥失败: {exc}")
        raise ExceptionFactory.database_error(f"删除密钥失败: {exc}")
