"""内容生成API。

按模板生成内容：模板用 ``{{变量}}`` 声明占位符，前端自动生成表单；
生成走流式 SSE，完成后落库为「生成记录」，便于回看与复用参数。
"""

import json
import re
import time
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, BackgroundTasks, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from ..content import (
    LENGTH_PRESETS,
    TONE_PRESETS,
    get_template,
    list_categories,
    list_templates,
    render_prompt,
)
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
from ..models import ContentRecord
from ..models.base import parse_json
from ..utils.helpers import utc_now

logger = get_logger(__name__)

router = APIRouter(prefix="/api/content", tags=["内容生成"])

# 生成类任务普遍比问答更长，给更宽的超时
TIMEOUT = model_timeout(180.0)


def _json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False)


class GenerateRequest(BaseModel):
    """内容生成请求。"""

    template_id: str = Field(..., description="模板 ID")
    values: Dict[str, str] = Field(default_factory=dict, description="模板变量取值")
    # 参照图上的固定项：每个模板都要的通用要求。与模板变量同名时只渲染一次
    # （见 _build_user_prompt 的 _already_handled），不会重复发给模型。
    title: Optional[str] = Field(None, max_length=2000, description="标题")
    outline: Optional[str] = Field(None, description="写作要点")
    language: Optional[str] = Field(None, max_length=40, description="输出语言")
    format: Optional[str] = Field(None, max_length=100, description="文本格式名称")
    kb_ids: List[int] = Field(default_factory=list, description="引用素材：知识库 ID 列表")
    tone: Optional[str] = Field(None, description="语气预设")
    length: Optional[str] = Field(None, description="篇幅预设")
    temperature: float = Field(0.7, ge=0, le=2, description="采样温度，越高越发散")
    model: Optional[str] = Field(None, description="指定文本模型；不传则用全局默认")
    save: bool = Field(True, description="是否保存到生成记录")


@router.get("/templates", summary="模板库")
def get_templates():
    """返回全部内容模板、分类与软参数预设。

    变量由后端从模板提示词中解析，因此新增模板无需改动前端。
    """
    # 统一字段名：内置模板用 id 作标识，这里补上 key，避免消费端要区分两套字段
    builtin = [
        {**t, "key": t.get("id"), "source": "builtin", "source_name": "内置", "editable": False}
        for t in list_templates()
    ]
    custom = _custom_templates()
    return {
        "status": "success",
        "data": {
            "templates": builtin + custom,
            "categories": list_categories(),
            "tones": TONE_PRESETS,
            "lengths": LENGTH_PRESETS,
            "builtin_count": len(builtin),
            "custom_count": len(custom),
        },
    }


#: 单段材料的注入上限。知识库段落可以很长，整段塞进提示词会把
#: 「写作要求」挤到上下文深处；截断点让每段都有份。
MAX_REFERENCE_CHARS = 600
#: 一次生成最多引用几段 —— 再多也只是重复同样的信息。
MAX_REFERENCE_SEGMENTS = 8


async def _reference_context(kb_ids: List[int], query: str) -> List[tuple]:
    """按所选知识库逐个检索，返回 ``[(来源, 段落)]``。

    为什么要逐个库检索：``retrieve_with_strategy`` 只接受单个 ``kb_id``，
    而「引用素材」允许多选。合并成一次查询会丢掉归属 —— 用户看不出
    某段材料来自哪个库，出问题也就无从排查。

    一段都没检索到时报 400 而不是静默生成：用户**明确选了素材**，
    静默丢掉这个选择等于「引用入口是假的」，成稿还会看起来像是
    参考过材料。
    """
    from .rag_chat_api import retrieve_with_strategy

    refs: List[tuple] = []
    seen = set()
    for kb_id in kb_ids:
        hits, _mode, _applied, _note = await retrieve_with_strategy(query, top_k=3, kb_id=kb_id)
        for hit in hits:
            content = (hit.get("content") or "").strip()
            if not content:
                continue
            # 同一份材料可能被多个库收录：按去空白后的前 200 字去重，
            # 不按 id —— 两个库里是两条记录，内容却是同一段。
            key = re.sub(r"\s+", "", content)[:200]
            if key in seen:
                continue
            seen.add(key)
            if len(content) > MAX_REFERENCE_CHARS:
                content = content[:MAX_REFERENCE_CHARS].rstrip() + "…"
            refs.append((hit.get("source") or f"知识库 #{kb_id}", content))
            if len(refs) >= MAX_REFERENCE_SEGMENTS:
                return refs
    if not refs:
        raise ExceptionFactory.validation(
            "所选知识库里没有检索到与本次写作相关的段落：请确认文档已入库，或换一个知识库"
        )
    return refs


def _build_user_prompt(
    tpl: dict,
    values: Dict[str, str],
    tone: Optional[str],
    length: Optional[str],
    title: Optional[str] = None,
    outline: Optional[str] = None,
    language: Optional[str] = None,
    format_name: Optional[str] = None,
    references: Optional[List[tuple]] = None,
) -> str:
    """渲染模板并附加固定项、软参数与参考资料。

    语气/篇幅这类"软参数"不放进模板正文，而是作为补充要求追加——
    这样同一模板可以复用，不必为每种语气各写一份。

    **但模板自己已经声明了同名变量时不能再追加。** 12 个内置模板里有 3 个
    把「语气」「篇幅」写进了 ``variables``，正文里就有「语气要求：{{语气}}」；
    若此时再追加一句「补充要求：语气：xxx」，模型会同时收到两条互相矛盾的
    指令。实测渲染结果：

        语气要求：活泼幽默
        篇幅要求：简短（100 字内）
        ...
        补充要求：语气：专业严谨；篇幅：详细（600 字以上）。

    所以这里按变量名与原始占位符双重判断，模板管过的就不再插手。
    """
    text = render_prompt(tpl["prompt"], values)
    raw_prompt = tpl.get("prompt") or ""
    declared = {str(v).strip() for v in (tpl.get("variables") or [])}

    def _already_handled(name: str) -> bool:
        return name in declared or f"{{{{{name}}}}}" in raw_prompt

    extras = []
    for name, value in (
        ("标题", title),
        ("写作要点", outline),
        ("输出语言", language),
        ("文本格式", format_name),
        ("语气", tone),
        ("篇幅", length),
    ):
        value = (value or "").strip()
        if value and not _already_handled(name):
            extras.append(f"{name}：{value}")
    if extras:
        text += "\n\n补充要求：" + "；".join(extras) + "。"

    if references:
        lines = ["参考资料（请优先依据以下材料写作；材料里没有的事实不要编造）："]
        for index, (source, content) in enumerate(references, 1):
            lines.append(f"[{index}] {source}：{content}")
        text += "\n\n" + "\n".join(lines)
    return text


def _save_record(
    tpl: dict,
    payload: GenerateRequest,
    output: str,
    model: str,
    elapsed_ms: int,
) -> Optional[int]:
    """保存生成记录；失败不影响本次生成结果返回。"""
    try:
        with DatabaseFactory.session_scope() as session:
            record = ContentRecord(
                template_id=tpl["id"],
                template_name=tpl["name"],
                category=tpl["category"],
                params_json=json.dumps(
                    {
                        "values": payload.values,
                        "tone": payload.tone,
                        "length": payload.length,
                        "title": payload.title,
                        "outline": payload.outline,
                        "language": payload.language,
                        "format": payload.format,
                        "kb_ids": payload.kb_ids,
                    },
                    ensure_ascii=False,
                ),
                output=output,
                model=model,
                char_count=len(output),
                elapsed_ms=elapsed_ms,
            )
            session.add(record)
            session.flush()
            return record.id
    except Exception as exc:  # noqa: BLE001
        logger.error(f"保存生成记录失败: {exc}")
        return None


@router.post("/generate", summary="生成内容（流式）")
async def generate_content(payload: GenerateRequest):
    """按模板流式生成内容。

    事件类型：``meta``（模型与渲染后的提示词）/ ``delta``（内容片段）/
    ``done``（字数、耗时、记录 ID）/ ``error``。
    """
    tpl = get_template(payload.template_id)
    if not tpl:
        raise ExceptionFactory.not_found(f"模板不存在: {payload.template_id}")

    settings = text_settings(model=payload.model)
    if not settings["available"]:
        raise ExceptionFactory.business("文本模型未配置，无法生成内容")

    missing = [v for v in tpl["variables"] if not (payload.values.get(v) or "").strip()]
    if missing:
        raise ExceptionFactory.validation("以下参数未填写：" + "、".join(missing))

    references: List[tuple] = []
    if payload.kb_ids:
        # 素材检索的查询词：标题 + 要点；都没填就退回模板名 ——
        # 空查询在检索里没有意义（BM25 直接空结果，向量也不稳）。
        query = " ".join(x.strip() for x in (payload.title, payload.outline) if (x or "").strip())
        references = await _reference_context(payload.kb_ids, query or tpl["name"])

    user_prompt = _build_user_prompt(
        tpl,
        payload.values,
        payload.tone,
        payload.length,
        title=payload.title,
        outline=payload.outline,
        language=payload.language,
        format_name=payload.format,
        references=references,
    )
    model = settings["model"]

    headers = {"Content-Type": "application/json"}
    if settings["key"]:
        headers["Authorization"] = f"Bearer {settings['key']}"

    request_body = {
        "model": model,
        "messages": [
            {
                "role": "system",
                "content": "你是一位专业的内容创作助手。直接输出可用的成稿，" "不要附加解释、寒暄或对任务的复述。",
            },
            {"role": "user", "content": user_prompt},
        ],
        "temperature": payload.temperature,
        "stream": True,
    }

    async def event_gen():
        yield f"data: {_json({'type': 'meta', 'model': model, 'template': tpl['name'], 'prompt': user_prompt})}\n\n"

        collected: List[str] = []
        started = time.time()

        try:
            async with borrow_async_client() as client:
                async with client.stream(
                    "POST",
                    chat_url(settings),
                    json=request_body,
                    headers=headers,
                    timeout=TIMEOUT,
                ) as resp:
                    if resp.status_code != 200:
                        body = (await resp.aread()).decode(errors="ignore")
                        message = upstream_failure(resp.status_code, body)
                        yield f"data: {_json({'type': 'error', 'detail': message})}\n\n"
                        return
                    async for line in resp.aiter_lines():
                        if not line or not line.startswith("data:"):
                            continue
                        chunk = line[len("data:") :].strip()
                        if chunk == "[DONE]":
                            break
                        try:
                            obj = json.loads(chunk)
                        except (ValueError, TypeError):
                            continue
                        delta = ((obj.get("choices") or [{}])[0].get("delta") or {}).get("content") or ""
                        if delta:
                            collected.append(delta)
                            yield f"data: {_json({'type': 'delta', 'text': delta})}\n\n"
        except Exception as exc:  # noqa: BLE001
            yield f"data: {_json({'type': 'error', 'detail': describe_exception(exc)})}\n\n"
        finally:
            output = "".join(collected)
            elapsed = int((time.time() - started) * 1000)
            record_id = None
            if output and payload.save:
                record_id = _save_record(tpl, payload, output, model, elapsed)
            yield f"data: {_json({'type': 'done', 'record_id': record_id, 'chars': len(output), 'time_ms': elapsed, 'references': len(references)})}\n\n"
            yield "data: [DONE]\n\n"

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/records", summary="生成记录列表")
def list_records(
    limit: int = Query(50, ge=1, le=200, description="返回条数"),
    offset: int = Query(0, ge=0),
    category: Optional[str] = Query(None, description="按分类筛选"),
    template_id: Optional[str] = Query(None, description="按模板筛选"),
):
    """分页返回生成记录，默认不含正文以减小载荷。"""
    try:
        with DatabaseFactory.session_scope() as session:
            # 软删除的记录不进列表（第 56 轮）：它们在回收站里。
            query = session.query(ContentRecord).filter(ContentRecord.deleted_at.is_(None))
            if category:
                query = query.filter(ContentRecord.category == category)
            if template_id:
                query = query.filter(ContentRecord.template_id == template_id)
            total = query.count()
            rows = (
                query.order_by(ContentRecord.created_at.desc(), ContentRecord.id.desc())
                .offset(offset)
                .limit(limit)
                .all()
            )
            items = [r.to_dict(with_output=False) for r in rows]
        return {"status": "success", "data": {"items": items, "total": total}}
    except Exception as exc:
        if isinstance(exc, BaseException):
            raise
        logger.error(f"查询生成记录失败: {exc}")
        raise ExceptionFactory.database_error(f"查询生成记录失败: {exc}")


@router.get("/records/{record_id}", summary="生成记录详情")
def get_record(record_id: int):
    """返回单条记录的完整内容（含正文与参数）。"""
    try:
        with DatabaseFactory.session_scope() as session:
            record = session.query(ContentRecord).filter(ContentRecord.id == record_id).first()
            if not record:
                raise ExceptionFactory.not_found(f"生成记录不存在: {record_id}")
            return {"status": "success", "data": record.to_dict()}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"查询生成记录失败: {exc}")
        raise ExceptionFactory.database_error(f"查询生成记录失败: {exc}")


@router.delete("/records/{record_id}", summary="删除生成记录")
def delete_record(record_id: int):
    """删除一条生成记录（第 56 轮起为软删除：进回收站，可恢复）。"""
    try:
        with DatabaseFactory.session_scope() as session:
            record = session.query(ContentRecord).filter(ContentRecord.id == record_id).first()
            if not record:
                raise ExceptionFactory.not_found(f"生成记录不存在: {record_id}")
            if record.deleted_at is not None:
                raise ExceptionFactory.validation(f"生成记录 #{record_id} 已在回收站里")
            # 软删除：只打时间戳。永久删除走回收站，否则回收站是空的。
            record.deleted_at = utc_now()
        return {"status": "success", "data": {"id": record_id}}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"删除生成记录失败: {exc}")
        raise ExceptionFactory.database_error(f"删除生成记录失败: {exc}")


class RecordUpdateRequest(BaseModel):
    """保存画布上编辑过的正文。"""

    content: str = Field(..., description="编辑后的正文")


class RecordSyncKbRequest(BaseModel):
    """把一条生成记录同步进知识库。"""

    kb_id: Optional[int] = Field(None, description="目标知识库；不传进默认库")


@router.post("/records/{record_id}/sync-kb", summary="把生成记录同步进知识库")
def sync_record_to_kb(
    record_id: int,
    background_tasks: BackgroundTasks,
    payload: Optional[RecordSyncKbRequest] = None,
):
    """把一条生成记录的正文写成 Markdown 文档，走正常上传/入库链路。

    参考站「我的报告」有「同步知识库」，库里原来没有对应接口——点了什么都不发生。
    这里复用 ``KnowledgeBaseService.save_uploads`` + 入库队列，不另写一套解析与向量化：
    两条路径行为一旦分叉，「从上传进去的」和「从报告同步进去的」文档质量就会不一致。
    """
    from ..services import ingest_queue
    from ..services.knowledge_base_service import KnowledgeBaseService

    kb_id = payload.kb_id if payload else None
    try:
        with DatabaseFactory.session_scope() as session:
            record = session.query(ContentRecord).filter(ContentRecord.id == record_id).first()
            if not record:
                raise ExceptionFactory.not_found(f"生成记录不存在: {record_id}")
            if record.deleted_at is not None:
                raise ExceptionFactory.validation(f"生成记录 #{record_id} 已在回收站里，不能同步")
            body = (record.output or "").strip()
            if not body:
                raise ExceptionFactory.validation("这条记录还没有正文，先编辑或生成内容再同步")
            # 标题优先用生成时填的主题（params.topic），退到模板名，再退到记录号
            params = parse_json(record.params_json) if record.params_json else {}
            title = str(params.get("topic") or record.template_name or f"记录 {record.id}")
            template_name = record.template_name or ""

        # 文件名既是知识库里的标题，也要过一遍非法字符（Windows 上 : \ / 等不能落盘）
        safe = re.sub(r'[\\/:*?"<>|]+', "_", title).strip()[:80] or f"record_{record_id}"
        content = f"# {title}\n\n{body}\n"
        documents = KnowledgeBaseService.save_uploads(
            [(f"{safe}.md", content.encode("utf-8"))],
            knowledge_base_id=kb_id,
        )
        tasks = ingest_queue.enqueue([d["id"] for d in documents])
        mode = ingest_queue.dispatch(background_tasks, [t["id"] for t in tasks])
        logger.info(f"生成记录 #{record_id}（{template_name or '-'}）已同步进知识库: {documents[0]['id']}")
        return {
            "status": "success",
            "data": {"document": documents[0], "tasks": tasks, "mode": mode, "title": title},
            "message": f"已同步为知识库文档「{safe}.md」，后台入库中",
        }
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"同步生成记录到知识库失败: {exc}")
        raise ExceptionFactory.business(f"同步生成记录到知识库失败: {exc}")


@router.put("/records/{record_id}", summary="保存编辑后的正文")
def update_record(record_id: int, payload: RecordUpdateRequest):
    """把画布上的改动写回生成记录（工具栏「保存」的出口）。"""
    try:
        with DatabaseFactory.session_scope() as session:
            record = session.query(ContentRecord).filter(ContentRecord.id == record_id).first()
            if not record:
                raise ExceptionFactory.not_found(f"生成记录不存在: {record_id}")
            if record.deleted_at is not None:
                raise ExceptionFactory.validation(f"生成记录 #{record_id} 已在回收站里，不能编辑")
            record.output = payload.content
            record.char_count = len(payload.content)
            session.flush()
            return {"status": "success", "data": record.to_dict(with_output=False)}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"保存生成记录失败: {exc}")
        raise ExceptionFactory.database_error(f"保存生成记录失败: {exc}")


# ========== 自定义模板 CRUD ==========
#
# 内置模板是常量，只读；自定义模板存库，可增删改。
# 列表接口把两者合并，用 source 区分。


def _custom_templates() -> List[dict]:
    """读取全部自定义模板，失败时返回空（不影响内置模板可用）。"""
    from ..models import ContentTemplate

    try:
        with DatabaseFactory.session_scope() as session:
            rows = session.query(ContentTemplate).order_by(ContentTemplate.id.desc()).all()
            return [r.to_dict() for r in rows]
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"读取自定义模板失败（仅返回内置模板）: {exc}")
        return []


class TemplateRequest(BaseModel):
    """创建 / 更新自定义模板。"""

    key: Optional[str] = Field(None, max_length=64, description="唯一标识；不传则按名称生成")
    name: str = Field(..., min_length=1, max_length=200)
    category: Optional[str] = Field(None, max_length=64)
    description: Optional[str] = None
    prompt: str = Field(..., min_length=1, description="用 {{变量}} 声明占位符")
    icon: Optional[str] = Field(None, max_length=20)
    enabled: bool = True
    #: 标题层级格式规格（第 50 轮，对应参考 UI 的「文本模板」弹窗）。
    #: 用 Dict 而不是强类型：字段是「层级 → 格式」的映射，
    #: 层级名可增删，强类型会把「加一个层级」变成一次接口变更。
    format_spec: Optional[Dict[str, Dict[str, Any]]] = Field(
        None, description="标题层级格式：{层级名: {font,size,align,indent,line,bold}}"
    )


def _slugify(text: str) -> str:
    """把名称转成可用的 key。

    中文无法转拼音，退化为短随机后缀。**不能用时间戳**——
    同一秒内创建两个模板会撞 key，而这是完全可能发生的（批量建模板、测试）。
    """
    import uuid

    ascii_part = re.sub(r"[^a-z0-9]+", "_", (text or "").lower()).strip("_")
    return (ascii_part[:24] or "tpl") + "_" + uuid.uuid4().hex[:6]


@router.post("/templates", summary="新建自定义模板")
def create_template(payload: TemplateRequest):
    """新增模板。变量会从提示词里自动解析，前端据此生成表单。"""
    from ..content.templates import extract_variables
    from ..models import ContentTemplate

    variables = extract_variables(payload.prompt)
    if not variables:
        raise ExceptionFactory.validation("提示词里至少要有一个 {{变量}} 占位符，否则模板无法参数化")

    key = (payload.key or "").strip() or _slugify(payload.name)
    try:
        with DatabaseFactory.session_scope() as session:
            exists = session.query(ContentTemplate).filter(ContentTemplate.key == key).first()
            if exists:
                raise ExceptionFactory.validation(f"模板标识已存在: {key}")

            row = ContentTemplate(
                key=key,
                name=payload.name.strip(),
                category=(payload.category or "").strip() or None,
                description=payload.description,
                prompt=payload.prompt,
                icon=payload.icon,
                enabled=1 if payload.enabled else 0,
                format_spec_json=(
                    json.dumps(payload.format_spec, ensure_ascii=False)
                    if payload.format_spec else None
                ),
            )
            session.add(row)
            session.flush()
            data = row.to_dict()
    except BaseException:
        raise
    except Exception as exc:
        raise ExceptionFactory.database_error(f"新建模板失败: {exc}")

    return {"status": "success", "data": data, "message": f"已创建，识别到 {len(variables)} 个变量"}


@router.put("/templates/{key}", summary="更新自定义模板")
def update_template(key: str, payload: TemplateRequest):
    """更新模板。内置模板不可改——避免改坏后找不回来。"""
    from ..content.templates import extract_variables
    from ..models import ContentTemplate

    if any(t["id"] == key for t in list_templates()):
        raise ExceptionFactory.validation("内置模板不可修改；如需定制请新建一个自定义模板")

    variables = extract_variables(payload.prompt)
    if not variables:
        raise ExceptionFactory.validation("提示词里至少要有一个 {{变量}} 占位符")

    try:
        with DatabaseFactory.session_scope() as session:
            row = session.query(ContentTemplate).filter(ContentTemplate.key == key).first()
            if not row:
                raise ExceptionFactory.not_found(f"模板不存在: {key}")
            row.name = payload.name.strip()
            row.category = (payload.category or "").strip() or None
            row.description = payload.description
            row.prompt = payload.prompt
            row.icon = payload.icon
            row.enabled = 1 if payload.enabled else 0
            # 只在**显式传了** format_spec 时才覆盖：不传表示「这次不动排版」，
            # 覆盖成 None 会让「改个名字」顺手把设置好的格式抹掉。
            if payload.format_spec is not None:
                row.format_spec_json = (
                    json.dumps(payload.format_spec, ensure_ascii=False)
                    if payload.format_spec else None
                )
            session.flush()
            data = row.to_dict()
    except BaseException:
        raise
    except Exception as exc:
        raise ExceptionFactory.database_error(f"更新模板失败: {exc}")

    return {"status": "success", "data": data}


@router.delete("/templates/{key}", summary="删除自定义模板")
def delete_template(key: str):
    from ..models import ContentTemplate

    if any(t["id"] == key for t in list_templates()):
        raise ExceptionFactory.validation("内置模板不可删除")

    try:
        with DatabaseFactory.session_scope() as session:
            row = session.query(ContentTemplate).filter(ContentTemplate.key == key).first()
            if not row:
                raise ExceptionFactory.not_found(f"模板不存在: {key}")
            session.delete(row)
    except BaseException:
        raise
    except Exception as exc:
        raise ExceptionFactory.database_error(f"删除模板失败: {exc}")

    return {"status": "success", "message": "已删除"}


@router.post("/templates/{key}/duplicate", summary="复制模板为自定义")
def duplicate_template(key: str, name: Optional[str] = Query(None, description="新模板名称")):
    """把内置模板复制成自定义的，再按需改——比从零写快。"""
    from ..models import ContentTemplate

    src = next((t for t in list_templates() if t["id"] == key), None)
    if not src:
        # 也可能是自定义模板，直接从库里取
        try:
            with DatabaseFactory.session_scope() as session:
                row = session.query(ContentTemplate).filter(ContentTemplate.key == key).first()
                if row:
                    src = row.to_dict()
        except Exception:  # noqa: BLE001
            src = None
    if not src:
        raise ExceptionFactory.not_found(f"模板不存在: {key}")

    new_key = _slugify(name or f"{src['name']}副本")
    try:
        with DatabaseFactory.session_scope() as session:
            session.add(
                ContentTemplate(
                    key=new_key,
                    name=(name or f"{src['name']}（副本）").strip(),
                    category=src.get("category"),
                    description=src.get("description"),
                    prompt=src.get("prompt") or "",
                    icon=src.get("icon"),
                    enabled=1,
                    # 复制粘贴要连排版一起——只复制提示词会让「副本」看起来
                    # 一模一样、导出的排版却不同
                    format_spec_json=(
                        json.dumps(src["format_spec"], ensure_ascii=False)
                        if src.get("format_spec") else None
                    ),
                )
            )
            session.flush()
            created = session.query(ContentTemplate).filter(ContentTemplate.key == new_key).first()
            data = created.to_dict()
    except BaseException:
        raise
    except Exception as exc:
        raise ExceptionFactory.database_error(f"复制模板失败: {exc}")

    return {"status": "success", "data": data, "message": "已复制为自定义模板，可自由修改"}


class TemplatePreviewRequest(BaseModel):
    """预览模板渲染效果。"""

    values: Dict[str, str] = Field(default_factory=dict)


@router.post("/templates/{key}/preview", summary="预览模板渲染")
def preview_template(key: str, payload: TemplatePreviewRequest):
    """用给定变量值渲染一遍，确认提示词写对了再保存使用。"""
    from ..content.templates import render_prompt

    tpl = next((t for t in list_templates() if t["id"] == key), None)
    if not tpl:
        custom = next((t for t in _custom_templates() if t["key"] == key), None)
        tpl = custom
    if not tpl:
        raise ExceptionFactory.not_found(f"模板不存在: {key}")

    rendered = render_prompt(tpl.get("prompt") or "", payload.values)
    missing = [v for v in (tpl.get("variables") or []) if not (payload.values.get(v) or "").strip()]
    return {
        "status": "success",
        "data": {
            "rendered": rendered,
            "missing": missing,
            "variables": tpl.get("variables") or [],
            "filled": bool(tpl.get("variables")) and not missing,
        },
    }
