"""提示词管理API（Prompt IDE）。

：提示词有多份不可变版本，可回滚、对比、在线调试。
变量解析复用内容生成模块的 ``{{变量}}`` 约定，两处保持一致。
"""

import difflib
import json
import time
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from ..content.templates import extract_variables, render_prompt
from ..core import (
    BaseException,
    ExceptionFactory,
    describe_exception,
    get_logger,
    model_timeout,
    upstream_failure,
)
from ..core.provider_settings import chat_headers, chat_url
from ..core.provider_settings import chat_headers, chat_url
from ..core.database import DatabaseFactory
from ..core.http_client import borrow_async_client
from ..core.provider_settings import text_settings
from ..models import Prompt, PromptVersion

logger = get_logger(__name__)

router = APIRouter(prefix="/api/prompts", tags=["提示词管理"])

DEBUG_TIMEOUT = model_timeout(120.0)


class PromptCreate(BaseModel):
    """创建提示词。"""

    name: str = Field(..., min_length=1, max_length=200)
    description: Optional[str] = None
    category: Optional[str] = Field(None, max_length=50)
    tags: List[str] = Field(default_factory=list)
    content: Optional[str] = Field(None, description="首个版本的内容，留空则只建空壳")
    note: Optional[str] = Field(None, max_length=255)


class PromptUpdate(BaseModel):
    """更新提示词元信息。"""

    name: Optional[str] = Field(None, min_length=1, max_length=200)
    description: Optional[str] = None
    category: Optional[str] = Field(None, max_length=50)
    tags: Optional[List[str]] = None


class VersionCreate(BaseModel):
    """新建版本。"""

    content: str = Field(..., min_length=1)
    note: Optional[str] = Field(None, max_length=255)
    model: Optional[str] = Field(None, max_length=100)
    temperature: Optional[float] = Field(None, ge=0, le=2)
    activate: bool = Field(True, description="是否立即设为当前版本")


class DebugRequest(BaseModel):
    """调试请求。"""

    values: Dict[str, str] = Field(default_factory=dict, description="变量取值")
    version: Optional[int] = Field(None, description="指定版本，默认用当前版本")
    temperature: Optional[float] = Field(None, ge=0, le=2)
    model: Optional[str] = Field(None, description="指定文本模型；不传则用提示词绑定或全局默认")


def _get_prompt(session, prompt_id: int) -> Prompt:
    """取提示词，不存在时抛领域异常。"""
    prompt = session.query(Prompt).filter(Prompt.id == prompt_id).first()
    if not prompt:
        raise ExceptionFactory.not_found(f"提示词不存在: {prompt_id}")
    return prompt


def _get_version(session, prompt_id: int, version: int) -> PromptVersion:
    """取指定版本。"""
    row = (
        session.query(PromptVersion)
        .filter(PromptVersion.prompt_id == prompt_id, PromptVersion.version == version)
        .first()
    )
    if not row:
        raise ExceptionFactory.not_found(f"版本不存在: v{version}")
    return row


@router.get("", summary="提示词列表")
def list_prompts(
    category: Optional[str] = Query(None),
    keyword: Optional[str] = Query(None, description="按名称 / 描述模糊搜索"),
):
    """返回提示词列表，并附当前版本的内容摘要。"""
    try:
        with DatabaseFactory.session_scope() as session:
            query = session.query(Prompt)
            if category:
                query = query.filter(Prompt.category == category)
            if keyword:
                like = f"%{keyword.strip()}%"
                query = query.filter((Prompt.name.like(like)) | (Prompt.description.like(like)))
            rows = query.order_by(Prompt.updated_at.desc(), Prompt.id.desc()).all()
            items = []
            for p in rows:
                data = p.to_dict()
                current = None
                if p.current_version:
                    current = (
                        session.query(PromptVersion)
                        .filter(PromptVersion.prompt_id == p.id, PromptVersion.version == p.current_version)
                        .first()
                    )
                if current:
                    data["current_content"] = current.content
                    data["variables"] = current.to_dict()["variables"]
                else:
                    data["current_content"] = ""
                    data["variables"] = []
                items.append(data)
            categories = [r[0] for r in session.query(Prompt.category).distinct().all() if r[0]]
        return {"status": "success", "data": {"items": items, "total": len(items), "categories": categories}}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"查询提示词失败: {exc}")
        raise ExceptionFactory.database_error(f"查询提示词失败: {exc}")


@router.post("", summary="创建提示词")
def create_prompt(payload: PromptCreate):
    """创建提示词；若提供 content 则同时生成 v1。"""
    try:
        with DatabaseFactory.session_scope() as session:
            prompt = Prompt(
                name=payload.name.strip(),
                description=(payload.description or "").strip() or None,
                category=(payload.category or "").strip() or None,
                tags_json=json.dumps(payload.tags, ensure_ascii=False) if payload.tags else None,
            )
            session.add(prompt)
            session.flush()

            if payload.content and payload.content.strip():
                content = payload.content.strip()
                session.add(
                    PromptVersion(
                        prompt_id=prompt.id,
                        version=1,
                        content=content,
                        variables_json=json.dumps(extract_variables(content), ensure_ascii=False),
                        note=(payload.note or "初始版本").strip(),
                    )
                )
                prompt.current_version = 1

            session.flush()
            return {"status": "success", "data": prompt.to_dict()}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"创建提示词失败: {exc}")
        raise ExceptionFactory.database_error(f"创建提示词失败: {exc}")


@router.get("/{prompt_id}", summary="提示词详情")
def get_prompt(prompt_id: int):
    """返回提示词及其当前版本内容。"""
    try:
        with DatabaseFactory.session_scope() as session:
            prompt = _get_prompt(session, prompt_id)
            data = prompt.to_dict()
            current = None
            if prompt.current_version:
                current = (
                    session.query(PromptVersion)
                    .filter(PromptVersion.prompt_id == prompt_id, PromptVersion.version == prompt.current_version)
                    .first()
                )
            data["current"] = current.to_dict() if current else None
            return {"status": "success", "data": data}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"查询提示词失败: {exc}")
        raise ExceptionFactory.database_error(f"查询提示词失败: {exc}")


@router.put("/{prompt_id}", summary="更新提示词元信息")
def update_prompt(prompt_id: int, payload: PromptUpdate):
    """更新名称、描述、分类或标签（不改内容，内容走版本）。"""
    import json

    try:
        with DatabaseFactory.session_scope() as session:
            prompt = _get_prompt(session, prompt_id)
            if payload.name is not None:
                prompt.name = payload.name.strip()
            if payload.description is not None:
                prompt.description = payload.description.strip() or None
            if payload.category is not None:
                prompt.category = payload.category.strip() or None
            if payload.tags is not None:
                prompt.tags_json = json.dumps(payload.tags, ensure_ascii=False) if payload.tags else None
            session.flush()
            return {"status": "success", "data": prompt.to_dict()}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"更新提示词失败: {exc}")
        raise ExceptionFactory.database_error(f"更新提示词失败: {exc}")


@router.delete("/{prompt_id}", summary="删除提示词")
def delete_prompt(prompt_id: int):
    """删除提示词及其全部版本。"""
    found = False
    try:
        with DatabaseFactory.session_scope() as session:
            prompt = session.query(Prompt).filter(Prompt.id == prompt_id).first()
            if prompt:
                # 显式删版本：SQLite 默认不启用外键级联
                session.query(PromptVersion).filter(PromptVersion.prompt_id == prompt_id).delete()
                session.delete(prompt)
                found = True
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"删除提示词失败: {exc}")
        raise ExceptionFactory.database_error(f"删除提示词失败: {exc}")

    if not found:
        raise ExceptionFactory.not_found(f"提示词不存在: {prompt_id}")
    return {"status": "success", "data": {"id": prompt_id}}


@router.get("/{prompt_id}/versions", summary="版本列表")
def list_versions(prompt_id: int):
    """按版本号倒序返回全部版本。"""
    try:
        with DatabaseFactory.session_scope() as session:
            prompt = _get_prompt(session, prompt_id)
            rows = (
                session.query(PromptVersion)
                .filter(PromptVersion.prompt_id == prompt_id)
                .order_by(PromptVersion.version.desc())
                .all()
            )
            return {
                "status": "success",
                "data": {
                    "current_version": prompt.current_version or 0,
                    "items": [r.to_dict() for r in rows],
                },
            }
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"查询版本失败: {exc}")
        raise ExceptionFactory.database_error(f"查询版本失败: {exc}")


@router.post("/{prompt_id}/versions", summary="新建版本")
def create_version(prompt_id: int, payload: VersionCreate):
    """新建一个版本，版本号自动递增；默认立即激活。

    版本内容不可变——这是「可回滚」的前提。
    """
    import json

    try:
        with DatabaseFactory.session_scope() as session:
            prompt = _get_prompt(session, prompt_id)
            latest = (
                session.query(PromptVersion)
                .filter(PromptVersion.prompt_id == prompt_id)
                .order_by(PromptVersion.version.desc())
                .first()
            )
            next_version = (latest.version + 1) if latest else 1
            content = payload.content.strip()
            row = PromptVersion(
                prompt_id=prompt_id,
                version=next_version,
                content=content,
                variables_json=json.dumps(extract_variables(content), ensure_ascii=False),
                note=(payload.note or "").strip() or None,
                model=(payload.model or "").strip() or None,
                temperature=payload.temperature,
            )
            session.add(row)
            if payload.activate:
                prompt.current_version = next_version
            session.flush()
            return {"status": "success", "data": row.to_dict()}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"新建版本失败: {exc}")
        raise ExceptionFactory.database_error(f"新建版本失败: {exc}")


@router.post("/{prompt_id}/versions/{version}/activate", summary="激活版本")
def activate_version(prompt_id: int, version: int):
    """把指定版本设为当前版本（回滚）。"""
    try:
        with DatabaseFactory.session_scope() as session:
            prompt = _get_prompt(session, prompt_id)
            row = _get_version(session, prompt_id, version)
            prompt.current_version = row.version
            session.flush()
            return {"status": "success", "data": {"prompt_id": prompt_id, "current_version": row.version}}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"激活版本失败: {exc}")
        raise ExceptionFactory.database_error(f"激活版本失败: {exc}")


@router.get("/{prompt_id}/diff", summary="版本对比")
def diff_versions(
    prompt_id: int,
    from_version: int = Query(..., alias="from", description="起始版本号"),
    to_version: int = Query(..., alias="to", description="目标版本号"),
):
    """对比两个版本的差异，返回逐行 diff。

    用行级 diff 而非字符级：提示词通常按行组织，
    行级差异更符合阅读习惯，也便于前端着色。
    """
    try:
        with DatabaseFactory.session_scope() as session:
            _get_prompt(session, prompt_id)
            old = _get_version(session, prompt_id, from_version)
            new = _get_version(session, prompt_id, to_version)
            old_lines = (old.content or "").splitlines()
            new_lines = (new.content or "").splitlines()
            diff = list(
                difflib.unified_diff(
                    old_lines, new_lines, lineterm="", n=2, fromfile=f"v{from_version}", tofile=f"v{to_version}"
                )
            )
            added = sum(1 for line in diff if line.startswith("+") and not line.startswith("+++"))
            removed = sum(1 for line in diff if line.startswith("-") and not line.startswith("---"))
            return {
                "status": "success",
                "data": {
                    "from_version": from_version,
                    "to_version": to_version,
                    "diff": diff,
                    "added": added,
                    "removed": removed,
                    "unchanged": len(old_lines) + len(new_lines) - added - removed,
                },
            }
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"版本对比失败: {exc}")
        raise ExceptionFactory.database_error(f"版本对比失败: {exc}")


@router.post("/{prompt_id}/debug", summary="在线调试")
async def debug_prompt(prompt_id: int, payload: DebugRequest):
    """用指定变量渲染提示词并实际调用一次模型，返回输出。

    调试是提示词管理的核心闭环——改完能立刻看到效果，
    否则只能靠盲改。
    """
    try:
        with DatabaseFactory.session_scope() as session:
            prompt = _get_prompt(session, prompt_id)
            version_no = payload.version or prompt.current_version
            if not version_no:
                raise ExceptionFactory.validation("该提示词还没有任何版本，请先保存一版内容")
            row = _get_version(session, prompt_id, version_no)
            content = row.content or ""
            variables = row.to_dict()["variables"]
            model_hint = row.model
            temp = payload.temperature if payload.temperature is not None else (row.temperature or 0.7)
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"调试准备失败: {exc}")
        raise ExceptionFactory.database_error(f"调试准备失败: {exc}")

    missing = [v for v in variables if not (payload.values.get(v) or "").strip()]
    if missing:
        raise ExceptionFactory.validation("以下变量未填写：" + "、".join(missing))

    rendered = render_prompt(content, payload.values)
    # 模型优先级：本次指定 > 提示词绑定 > 全局默认
    wanted = (payload.model or model_hint or "").strip()
    settings = text_settings(model=wanted)
    if not settings["available"]:
        raise ExceptionFactory.business("文本模型未配置，无法调试")

    model = (wanted or settings["model"]).strip()
    headers = {"Content-Type": "application/json"}
    if settings.get("key"):
        headers["Authorization"] = f"Bearer {settings['key']}"

    body = {
        "model": model,
        "messages": [{"role": "user", "content": rendered}],
        "temperature": temp,
        "max_tokens": 2048,
        "stream": False,
    }

    import time

    started = time.time()
    endpoint = chat_url(settings)
    try:
        async with borrow_async_client() as client:
            resp = await client.post(endpoint, json=body, headers=headers, timeout=DEBUG_TIMEOUT)
    except Exception as exc:  # noqa: BLE001
        raise ExceptionFactory.business(describe_exception(exc))

    elapsed = int((time.time() - started) * 1000)
    if resp.status_code != 200:
        raise ExceptionFactory.business(upstream_failure(resp.status_code, resp.text, url=endpoint))

    result = resp.json()
    output = ((result.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    usage = result.get("usage") or {}

    return {
        "status": "success",
        "data": {
            "version": version_no,
            "model": model,
            "rendered_prompt": rendered,
            "output": output,
            "usage": usage,
            "elapsed_ms": elapsed,
        },
    }
