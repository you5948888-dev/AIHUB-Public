"""演示文稿API。

流程：主题 → 模型生成大纲（JSON）→ 落库 → 前端逐页编辑 → 导出单文件 HTML。
"""

import html
import json
import re
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, File, Query, UploadFile

from ..core.auth import get_current_user
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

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
from ..models import (
    BUILTIN_TEMPLATES,
    PPT_THEMES,
    SLIDE_LAYOUTS,
    PPTTemplate,
    Presentation,
    find_template,
)
from ..core.text_extract import (ext_of, extract_text)
from ..models import (
    MATERIAL_EXTENSIONS,
    MAX_MATERIAL_BYTES,
    MAX_MATERIAL_CHARS,
    MAX_MATERIALS,
    PptMaterial,
)
from ..ppt import render_presentation
from ..utils.helpers import content_disposition_attachment

logger = get_logger(__name__)

router = APIRouter(prefix="/api/ppt", tags=["演示文稿"])

TIMEOUT = model_timeout(180.0)
MAX_SLIDES = 30

_SYSTEM_PROMPT = "你是一位资深演示文稿策划。请只输出 JSON，不要输出任何解释文字或 Markdown 代码块标记。"
#: 没选知识库时提示词里那一格写什么。写成一句话而不是空字符串，
#: 模型才不会把「参考资料：」当成一个空章节去编内容。
NO_KB_CONTEXT = "（本轮未选择知识库，按通识撰写；不要编造具体数据与出处）"

_USER_TEMPLATE = """请为以下主题设计一份演示文稿大纲。

主题：{topic}
目标听众：{audience}
页数：{slide_count} 页左右

参考资料（来自用户所选知识库，只用于支撑内容与数据，不要照抄原文，也不要把它写进标题）：
{context}
{extra}
输出 JSON，结构严格如下：
{{"title": "演示文稿标题", "slides": [{{"layout": "cover", "title": "页标题", "points": ["要点1", "要点2"], "notes": "演讲备注"}}]}}

layout 只能取以下值，请根据该页用途选择：
- cover：封面页（第一页固定用它，points 只放一句副标题）
- toc：目录页（points 列出各章节名）
- section：章节页（进入新章节时用，points 放一句本章引言）
- content：内容页（最常用，points 放 3-5 条要点）
- two_col：双栏对照页（用于对比，可另给 left_title / right_title 两个字段）
- quote：引用页（用于强调观点，points 第一条放引文、第二条放出处）
- end：结尾页（最后一页固定用它，points 放一句致谢语）

要求：
- 每页 points 控制在 3-5 条，每条不超过 30 字
- 结构遵循「背景 → 核心内容 → 结论」的逻辑推进
- 适当使用 section 与 two_col 让节奏有变化，不要通篇 content
- notes 写明该页的讲解要点，供演讲者参考"""


class GenerateRequest(BaseModel):
    """生成演示文稿。"""

    topic: str = Field(..., min_length=1, description="主题")
    audience: str = Field("通用听众", description="目标听众")
    slide_count: int = Field(8, ge=3, le=MAX_SLIDES, description="期望页数")
    theme: str = Field("blue", description="配色主题")
    template_key: str = Field("business", description="模板 key；决定版式与风格")
    model: Optional[str] = Field(None, description="指定文本模型；不传则用全局默认")
    extra: str = Field("", description="补充要求")
    # 第 246 轮：参考站生成框上有「选择知识库」。选了就必须真的用它检索 ——
    # 收下字段却不用（或静默忽略）比没有这个入口更糟。
    knowledge_base_ids: List[int] = Field(default_factory=list, description="作为参考资料的知库 id")
    material_ids: List[int] = Field(default_factory=list, description="上传的素材 id（纯文本类）")


class SlideModel(BaseModel):
    """单页幻灯片。

    字段需与渲染器支持的各版式对齐——Pydantic 会丢弃未声明的字段，
    少一个字段就意味着该版式的专属内容在保存时被静默抹掉。
    """

    title: str = ""
    points: List[str] = Field(default_factory=list)
    notes: str = ""
    layout: str = ""  # cover / toc / section / content / two_col / quote / end
    subtitle: str = ""  # 封面副标题
    left_title: str = ""  # 双栏左标题
    right_title: str = ""  # 双栏右标题
    left: List[str] = Field(default_factory=list)  # 双栏左内容
    right: List[str] = Field(default_factory=list)  # 双栏右内容
    quote: str = ""  # 引用正文
    source: str = ""  # 引用出处
    section_no: str = ""  # 章节序号


class UpdateRequest(BaseModel):
    """更新演示文稿。"""

    title: Optional[str] = None
    theme: Optional[str] = None
    slides: Optional[List[SlideModel]] = None


def _extract_json(text: str) -> Optional[dict]:
    """从模型输出中提取 JSON 对象。

    模型常把 JSON 包在 ```json 代码块里，或前后附带说明文字，
    直接 ``json.loads`` 会失败。这里按「代码块 → 首尾花括号 → 原文」
    逐级兜底，尽量把可用结果捞出来而不是直接报错。
    """
    if not text:
        return None
    candidates: List[str] = []
    match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    if match:
        candidates.append(match.group(1))
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        candidates.append(text[start : end + 1])
    candidates.append(text.strip())

    for candidate in candidates:
        try:
            obj = json.loads(candidate)
        except (ValueError, TypeError):
            continue
        if isinstance(obj, dict):
            return obj
    return None


def _normalize_slides(raw: Any) -> List[dict]:
    """把模型返回的 slides 规范化为统一结构，剔除脏数据。

    除标题与要点外，还保留版式与双栏/引用所需的字段——
    这些是渲染器按版式出图所必需的，丢掉就只能退化成同一种版式。
    """
    slides: List[dict] = []
    if not isinstance(raw, list):
        return slides
    for item in raw[:MAX_SLIDES]:
        if not isinstance(item, dict):
            continue
        points = item.get("points") or []
        if isinstance(points, str):
            points = [points]
        layout = str(item.get("layout") or "").strip()
        slide = {
            "title": str(item.get("title") or "").strip(),
            "points": [str(p).strip() for p in points if str(p).strip()][:8],
            "notes": str(item.get("notes") or "").strip(),
            "layout": layout if layout in SLIDE_LAYOUTS else "",
        }
        # 按需保留各版式的专属字段，避免写入一堆空键
        for key in ("subtitle", "left_title", "right_title", "quote", "source", "section_no"):
            value = str(item.get(key) or "").strip()
            if value:
                slide[key] = value
        for key in ("left", "right"):
            value = item.get(key)
            if isinstance(value, list) and value:
                slide[key] = [str(v).strip() for v in value if str(v).strip()][:6]
        slides.append(slide)
    return slides


@router.get("/themes", summary="配色主题清单")
def list_themes():
    """返回可选配色主题。"""
    return {
        "status": "success",
        "data": [{"key": k, "name": v[0], "accent": v[1]} for k, v in PPT_THEMES.items()],
    }


@router.get("/layouts", summary="版式清单")
def list_layouts():
    """返回可用的幻灯片版式。

    版式决定单页结构，模板决定整体风格，两者正交。
    """
    return {
        "status": "success",
        "data": [{"key": k, "name": v[0], "desc": v[1]} for k, v in SLIDE_LAYOUTS.items()],
    }


@router.get("/templates", summary="模板列表")
def list_templates(category: Optional[str] = Query(None, description="按分类筛选")):
    """返回内置模板与自定义模板。

    内置模板用常量定义（升级后总是最新的），自定义模板存库，这里合并返回。
    """
    try:
        builtin = [{**t, "id": None, "is_builtin": True, "based_on": ""} for t in BUILTIN_TEMPLATES]
        with DatabaseFactory.session_scope() as session:
            custom = [r.to_dict() for r in session.query(PPTTemplate).order_by(PPTTemplate.id.desc()).all()]

        items = builtin + custom
        if category:
            items = [t for t in items if t.get("category") == category]
        categories = sorted({t.get("category") or "未分类" for t in builtin + custom})
        return {
            "status": "success",
            "data": {"items": items, "total": len(items), "categories": categories},
        }
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"查询模板失败: {exc}")
        raise ExceptionFactory.database_error(f"查询模板失败: {exc}")


class TemplateRequest(BaseModel):
    """创建 / 更新模板。"""

    name: str = Field(..., min_length=1, max_length=200)
    category: Optional[str] = Field("自定义", max_length=50)
    description: Optional[str] = None
    theme: str = Field("blue")
    style: Dict[str, Any] = Field(default_factory=dict)
    based_on: Optional[str] = Field(None, max_length=50)


@router.post("/templates", summary="创建模板")
def create_template(payload: TemplateRequest):
    """创建自定义模板（通常基于某个内置模板调整）。"""
    if payload.theme not in PPT_THEMES:
        raise ExceptionFactory.validation(f"未知的配色主题: {payload.theme}")
    try:
        with DatabaseFactory.session_scope() as session:
            name = payload.name.strip()
            # 内置模板名也要占用——否则自定义模板可以与内置重名，界面上无法分辨
            if any(t["name"] == name for t in BUILTIN_TEMPLATES):
                raise ExceptionFactory.validation(f"该名称与内置模板重复: {name}")
            exists = session.query(PPTTemplate).filter(PPTTemplate.name == name).first()
            if exists:
                raise ExceptionFactory.validation(f"模板名称已存在: {payload.name}")
            row = PPTTemplate(
                name=name,
                category=(payload.category or "自定义").strip(),
                description=(payload.description or "").strip() or None,
                theme=payload.theme,
                style_json=json.dumps(payload.style or {}, ensure_ascii=False),
                based_on=(payload.based_on or "").strip() or None,
            )
            session.add(row)
            session.flush()
            return {"status": "success", "data": row.to_dict()}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"创建模板失败: {exc}")
        raise ExceptionFactory.database_error(f"创建模板失败: {exc}")


@router.put("/templates/{template_id}", summary="更新模板")
def update_template(template_id: int, payload: TemplateRequest):
    """更新自定义模板；内置模板不可修改。"""
    if payload.theme not in PPT_THEMES:
        raise ExceptionFactory.validation(f"未知的配色主题: {payload.theme}")
    try:
        with DatabaseFactory.session_scope() as session:
            row = session.query(PPTTemplate).filter(PPTTemplate.id == template_id).first()
            if not row:
                raise ExceptionFactory.not_found(f"模板不存在: {template_id}")
            dup = (
                session.query(PPTTemplate)
                .filter(PPTTemplate.name == payload.name.strip(), PPTTemplate.id != template_id)
                .first()
            )
            if dup:
                raise ExceptionFactory.validation(f"模板名称已存在: {payload.name}")
            if any(t["name"] == payload.name.strip() for t in BUILTIN_TEMPLATES):
                raise ExceptionFactory.validation(f"该名称与内置模板重复: {payload.name}")
            row.name = payload.name.strip()
            row.category = (payload.category or "自定义").strip()
            row.description = (payload.description or "").strip() or None
            row.theme = payload.theme
            row.style_json = json.dumps(payload.style or {}, ensure_ascii=False)
            session.flush()
            return {"status": "success", "data": row.to_dict()}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"更新模板失败: {exc}")
        raise ExceptionFactory.database_error(f"更新模板失败: {exc}")


@router.delete("/templates/{template_id}", summary="删除模板")
def delete_template(template_id: int):
    """删除自定义模板；已被文稿引用的模板拒绝删除。"""
    try:
        with DatabaseFactory.session_scope() as session:
            row = session.query(PPTTemplate).filter(PPTTemplate.id == template_id).first()
            if not row:
                raise ExceptionFactory.not_found(f"模板不存在: {template_id}")
            key = f"custom:{template_id}"
            used = session.query(Presentation).filter(Presentation.template_key == key).count()
            if used:
                raise ExceptionFactory.validation(f"该模板已被 {used} 份演示文稿使用，请先改用其他模板")
            session.delete(row)
        return {"status": "success", "data": {"id": template_id}}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"删除模板失败: {exc}")
        raise ExceptionFactory.database_error(f"删除模板失败: {exc}")


@router.get("/templates/{template_key}/preview", summary="模板预览")
def preview_template(template_key: str):
    """用示例内容渲染一份预览 HTML，用于直观比较模板效果。"""
    sample = {
        "title": "模板预览",
        "theme": "blue",
        "slides": [
            {"layout": "cover", "title": "演示文稿标题", "points": ["副标题 · 一句话说明主题"]},
            {"layout": "toc", "title": "目录", "points": ["背景与现状", "核心方案", "实施路径", "预期收益"]},
            {"layout": "section", "title": "核心方案", "points": ["本章说明整体思路"]},
            {
                "layout": "content",
                "title": "三个关键动作",
                "points": ["统一入口，减少切换成本", "沉淀模板，复用最佳实践", "数据回流，持续优化效果"],
            },
            {
                "layout": "two_col",
                "title": "方案对比",
                "points": ["交付更快", "成本更低", "维护更简单", "定制能力弱", "依赖平台", "迁移成本高"],
                "left_title": "优势",
                "right_title": "局限",
            },
            {"layout": "quote", "title": "", "points": ["好的工具应当让人忘记它的存在", "— 产品设计原则"]},
            {"layout": "end", "title": "谢谢观看", "points": ["欢迎交流指正"]},
        ],
    }
    template = find_template(template_key)
    return HTMLResponse(render_presentation(sample, template))


@router.get("/list", summary="演示文稿列表")
def list_presentations(limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0)):
    """返回演示文稿列表（不含幻灯片内容）。

    响应里带上 ``limit`` / ``offset`` / ``has_more``：调用方据此判断
    「是不是被截断了」。此前只返回 ``items`` + ``total``，前端拿
    ``total`` 显示「共 N 份」、却只渲染 ``limit`` 条，界面上看不出少了东西
    （实测 130 份时只显示 100 行，且毫无提示）。
    """
    try:
        with DatabaseFactory.session_scope() as session:
            query = session.query(Presentation)
            total = query.count()
            rows = (
                query.order_by(Presentation.created_at.desc(), Presentation.id.desc()).offset(offset).limit(limit).all()
            )
            return {
                "status": "success",
                "data": {
                    "items": [p.to_dict(with_slides=False) for p in rows],
                    "total": total,
                    "limit": limit,
                    "offset": offset,
                    "has_more": offset + len(rows) < total,
                },
            }
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"查询演示文稿失败: {exc}")
        raise ExceptionFactory.database_error(f"查询演示文稿失败: {exc}")


@router.post("/materials", summary="上传 PPT 素材（纯文本）")
async def upload_material(file: UploadFile = File(..., description="支持 " + "/".join(
    e.lstrip(".") for e in MATERIAL_EXTENSIONS
)), user: Optional[dict] = Depends(get_current_user)):
    """接收一份素材：白名单校验 → 抽文本（txt/pdf/docx）→ 截断到上限 → 落库。

    抽取走 `app/core/text_extract.py`（pdfplumber / python-docx，纯解析、不带模型），
    绕开 `app/rag/indexing.py` 那条会 import torch 的重依赖链。
    不支持的格式**明确拒绝**，不做「收下但解析不出内容」。
    """
    name = file.filename or "unnamed.txt"
    ext = ext_of(name)
    # 大小上限要在**读进内存之前**判：`file.size` 是 Starlette 给的上传长度。
    declared = getattr(file, "size", None)
    if declared is not None and declared > MAX_MATERIAL_BYTES:
        raise ExceptionFactory.validation(
            f"文件太大（{declared} 字节），上限 {MAX_MATERIAL_BYTES // (1024 * 1024)} MB"
        )
    raw = await file.read()
    if not raw:
        raise ExceptionFactory.validation("文件是空的")
    if len(raw) > MAX_MATERIAL_BYTES:  # 客户端没给 size 时的兜底
        raise ExceptionFactory.validation(
            f"文件太大（{len(raw)} 字节），上限 {MAX_MATERIAL_BYTES // (1024 * 1024)} MB"
        )
    # 抽取统一走 `app/core/text_extract.py`：txt 走内存解码，pdf/docx 走 pdfplumber/python-docx，
    # 都不 import torch —— 这一点由 tests/test_ppt_materials.py 的 AST 守卫钉住。
    try:
        text = extract_text(name, raw)
    except ValueError as exc:
        raise ExceptionFactory.validation(str(exc))

    truncated = len(text) > MAX_MATERIAL_CHARS
    if truncated:
        text = text[:MAX_MATERIAL_CHARS]
    try:
        with DatabaseFactory.session_scope() as session:
            existing = session.query(PptMaterial).count()
            if existing >= MAX_MATERIALS:
                raise ExceptionFactory.validation(
                    f"素材已有 {existing} 条，达到上限 {MAX_MATERIALS}；请先删掉一些再传"
                )
            # 第 819 轮：记住上传人（鉴权关闭时两者都为空，行为与以前一致）
            _uid = (user or {}).get("user_id") or (user or {}).get("id")
            _uname = (user or {}).get("username")
            row = PptMaterial(
                file_name=name, ext=ext, size=len(raw), content=text,
                owner_id=_uid, owner=_uname,
            )
            session.add(row)
            session.flush()
            data = row.to_dict()
        data["truncated"] = truncated
        return {"success": True, "data": data}
    except BaseException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.error(f"保存素材失败: {exc}")
        raise ExceptionFactory.database_error(f"保存素材失败: {exc}")


@router.get("/materials", summary="素材列表")
async def list_materials(limit: int = Query(50, ge=1, le=200)):
    """按上传时间倒序返回素材元信息（**不带正文**）。"""
    try:
        with DatabaseFactory.session_scope() as session:
            rows = (
                session.query(PptMaterial)
                .order_by(PptMaterial.id.desc())
                .limit(limit)
                .all()
            )
            return {"success": True, "data": {"items": [r.to_dict() for r in rows]}}
    except BaseException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.error(f"查询素材失败: {exc}")
        raise ExceptionFactory.database_error(f"查询素材失败: {exc}")


@router.delete("/materials/{material_id}", summary="删除素材")
async def delete_material(material_id: int, user: Optional[dict] = Depends(get_current_user)):
    try:
        with DatabaseFactory.session_scope() as session:
            row = session.query(PptMaterial).filter(PptMaterial.id == material_id).first()
            if not row:
                raise ExceptionFactory.not_found("素材不存在")
            # 第 819 轮：只能删自己上传的（管理员除外）；老数据没有 owner，按「公共」放行
            uid = (user or {}).get("user_id") or (user or {}).get("id")
            is_admin = bool((user or {}).get("is_admin"))
            if row.owner_id and uid and int(row.owner_id) != int(uid) and not is_admin:
                # 用项目自己的异常工厂（HTTPException 会被下面的 except 包成 500）
                raise ExceptionFactory.forbidden("只能删除自己上传的素材")
            session.delete(row)
        return {"success": True, "data": {"id": material_id}}
    except BaseException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.error(f"删除素材失败: {exc}")
        raise ExceptionFactory.database_error(f"删除素材失败: {exc}")


@router.post("/generate", summary="生成演示文稿大纲")
async def generate_presentation(payload: GenerateRequest):
    """调用模型生成演示文稿大纲并落库。

    同步返回（而非流式）：大纲需要完整 JSON 才能解析，
    逐段返回的文本无法直接使用。
    """
    settings = text_settings(model=payload.model)
    if not settings["available"]:
        raise ExceptionFactory.business("文本模型未配置，无法生成演示文稿")

    if payload.theme not in PPT_THEMES:
        raise ExceptionFactory.validation(f"未知的主题: {payload.theme}")

    extra = f"补充要求：{payload.extra.strip()}" if payload.extra.strip() else ""
    # 选了知识库就先检索：`_reference_context` 在「一段都没检索到」时抛 400，
    # 用户不会拿到一份看起来像参考过材料、实际没参考的稿子。
    parts: List[str] = []
    if payload.knowledge_base_ids:
        from .content_api import _reference_context

        refs = await _reference_context(
            payload.knowledge_base_ids, payload.topic.strip() or "演示文稿"
        )
        parts.append("\n\n".join(f"[{src}] {text}" for src, text in refs))
    if payload.material_ids:
        # 素材是用户自己传的文件：缺了就直接报错，别静默少给一段材料。
        with DatabaseFactory.session_scope() as session:
            rows = (
                session.query(PptMaterial)
                .filter(PptMaterial.id.in_(payload.material_ids))
                .all()
            )
            found = {row.id: row for row in rows}
        missing = [str(i) for i in payload.material_ids if i not in found]
        if missing:
            raise ExceptionFactory.validation(
                f"素材不存在（可能已被删除）：#{'、#'.join(missing)}"
            )
        for mid in payload.material_ids:  # 按用户挑选的顺序拼，不按数据库返回顺序
            row = found[mid]
            parts.append(f"[素材 {row.file_name}]\n{row.content}")
    context = "\n\n".join(parts) if parts else NO_KB_CONTEXT
    user_prompt = _USER_TEMPLATE.format(
        topic=payload.topic.strip(),
        audience=payload.audience.strip() or "通用听众",
        slide_count=payload.slide_count,
        extra=extra,
        context=context,
    )

    headers = {"Content-Type": "application/json"}
    if settings.get("key"):
        headers["Authorization"] = f"Bearer {settings['key']}"

    body = {
        "model": settings["model"],
        "messages": [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.5,
        "max_tokens": 4096,
        "stream": False,
    }

    endpoint = chat_url(settings)
    try:
        async with borrow_async_client() as client:
            resp = await client.post(endpoint, json=body, headers=headers, timeout=TIMEOUT)
    except Exception as exc:  # noqa: BLE001
        raise ExceptionFactory.business(describe_exception(exc))

    if resp.status_code != 200:
        raise ExceptionFactory.business(upstream_failure(resp.status_code, resp.text, url=endpoint))

    content = ((resp.json().get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    parsed = _extract_json(content)
    if not parsed:
        raise ExceptionFactory.business("模型未返回可解析的 JSON 大纲，请重试或调整主题描述")

    slides = _normalize_slides(parsed.get("slides"))
    if not slides:
        raise ExceptionFactory.business("模型返回的大纲中没有任何页面，请重试")

    title = str(parsed.get("title") or payload.topic).strip()[:200]

    try:
        with DatabaseFactory.session_scope() as session:
            record = Presentation(
                title=title,
                topic=payload.topic.strip(),
                theme=payload.theme,
                template_key=payload.template_key,
                slides_json=json.dumps(slides, ensure_ascii=False),
                slide_count=len(slides),
                model=settings["model"],
            )
            session.add(record)
            session.flush()
            return {"status": "success", "data": record.to_dict()}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"保存演示文稿失败: {exc}")
        raise ExceptionFactory.database_error(f"保存演示文稿失败: {exc}")


@router.get("/{pres_id}", summary="演示文稿详情")
def get_presentation(pres_id: int):
    """返回演示文稿及其全部幻灯片。"""
    try:
        with DatabaseFactory.session_scope() as session:
            record = session.query(Presentation).filter(Presentation.id == pres_id).first()
            if not record:
                raise ExceptionFactory.not_found(f"演示文稿不存在: {pres_id}")
            return {"status": "success", "data": record.to_dict()}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"查询演示文稿失败: {exc}")
        raise ExceptionFactory.database_error(f"查询演示文稿失败: {exc}")


@router.put("/{pres_id}", summary="更新演示文稿")
def update_presentation(pres_id: int, payload: UpdateRequest):
    """更新标题、主题或整份幻灯片（前端编辑后整体提交）。"""
    try:
        with DatabaseFactory.session_scope() as session:
            record = session.query(Presentation).filter(Presentation.id == pres_id).first()
            if not record:
                raise ExceptionFactory.not_found(f"演示文稿不存在: {pres_id}")
            if payload.title is not None:
                record.title = payload.title.strip()[:200]
            if payload.theme is not None:
                if payload.theme not in PPT_THEMES:
                    raise ExceptionFactory.validation(f"未知的主题: {payload.theme}")
                record.theme = payload.theme
            if payload.slides is not None:
                slides = _normalize_slides([s.model_dump() for s in payload.slides])
                record.slides_json = json.dumps(slides, ensure_ascii=False)
                record.slide_count = len(slides)
            session.flush()
            return {"status": "success", "data": record.to_dict()}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"更新演示文稿失败: {exc}")
        raise ExceptionFactory.database_error(f"更新演示文稿失败: {exc}")


@router.delete("/{pres_id}", summary="删除演示文稿")
def delete_presentation(pres_id: int):
    """删除演示文稿。"""
    try:
        with DatabaseFactory.session_scope() as session:
            record = session.query(Presentation).filter(Presentation.id == pres_id).first()
            if not record:
                raise ExceptionFactory.not_found(f"演示文稿不存在: {pres_id}")
            session.delete(record)
            return {"status": "success", "data": {"id": pres_id}}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"删除演示文稿失败: {exc}")
        raise ExceptionFactory.database_error(f"删除演示文稿失败: {exc}")


@router.get("/{pres_id}/export", summary="导出为单文件 HTML")
def export_presentation(pres_id: int, download: bool = Query(False, description="以附件形式下载，而不是在浏览器里打开")):
    """导出为自包含的单文件 HTML，支持方向键翻页，可直接分享或打印为 PDF。

    渲染时套用文稿记录的模板（版式 + 风格），未指定模板则用默认风格。

    ``download=1`` 时带上 ``Content-Disposition: attachment``：
    按钮上写的是「导出 HTML」，用户的预期是**落成一个文件**，而不是
    在新标签页里打开一坨 HTML 再自己另存。带 ``download`` 参数时前端
    用 ``<a download>`` 触发，也顺带绕开了弹窗拦截。
    """
    try:
        with DatabaseFactory.session_scope() as session:
            record = session.query(Presentation).filter(Presentation.id == pres_id).first()
            if not record:
                raise ExceptionFactory.not_found(f"演示文稿不存在: {pres_id}")
            data = record.to_dict()
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"导出演示文稿失败: {exc}")
        raise ExceptionFactory.database_error(f"导出演示文稿失败: {exc}")

    template = find_template(data.get("template_key") or "")
    headers = {}
    if download:
        headers["Content-Disposition"] = content_disposition_attachment(f"{data.get('title') or '演示文稿'}.html")
    return HTMLResponse(render_presentation(data, template), headers=headers)
