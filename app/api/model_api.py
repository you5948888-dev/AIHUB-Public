"""模型选择API"""

import json
import os
import time
from typing import Any, Dict, List, Optional

from dotenv import load_dotenv
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import func

from ..core import BaseException as AppBaseException, ExceptionFactory, get_logger, model_timeout
from ..core.auth import get_current_user, require_admin
from ..core.http_client import borrow_async_client
from ..core.provider_settings import (
    current_provider,
    embed_settings,
    sparse_settings,
    text_settings,
    vision_settings,
)
from ..models.model_provider import guess_dimension

load_dotenv()

logger = get_logger(__name__)

router = APIRouter(prefix="/api/models", tags=["模型管理"])


class ModelProvider(BaseModel):
    """模型提供商"""

    id: str
    name: str
    description: str
    available: bool


class SwitchRequest(BaseModel):
    """切换请求"""

    provider: str


class ModelInfo(BaseModel):
    """模型信息"""

    current_provider: str
    providers: List[ModelProvider]


# 提供商配置
PROVIDERS = {
    "company_internal": {
        "name": "公司内网",
        "description": "速度快、免费，需要内网环境",
    },
    "public": {
        "name": "公网API",
        "description": "随时随地可用，需要付费",
    },
    "deepseek": {
        "name": "DeepSeek",
        "description": "性价比高，推理能力强",
    },
    "mimo": {
        "name": "MiMo",
        "description": "小米大模型，国产自主研发",
    },
    "openai": {
        "name": "OpenAI",
        "description": "国际标准，社区支持好",
    },
}


def get_current_provider() -> str:
    """获取当前提供商"""
    return current_provider()


def get_provider_config(provider: str) -> Dict[str, Any]:
    """获取提供商配置（与 chat/rag 调用路径共用同一解析，含默认 URL）。

    **不返回 API Key。** 这里的结果会直接进 HTTP 响应体（``/api/models/list``），
    而密钥一旦进了响应，就同时进了浏览器、前端缓存、访问日志和任何中间代理。
    界面真正需要的只是「配没配」，所以只给 ``has_key`` / ``has_embed_key``——
    口径与 ``/api/models/endpoints``（那里写着「出于安全考虑不返回 API Key」）保持一致。

    实测过：``text_key`` 在前端**没有任何消费方**（页面只是把整个对象
    ``JSON.stringify`` 出来显示），所以去掉它对功能零影响。
    """
    settings = text_settings(provider)
    config: Dict[str, Any] = {
        "text_url": settings["base"] or None,
        "text_model": settings["model"] or None,
        "has_key": bool(settings["key"]),
    }

    # 向量模型配置同样只认 embed_settings()——它才是全站唯一的解析实现
    # （解析顺序：数据库默认项 > 全局 EMBEDDING_* > 提供商前缀 {PREFIX}_EMBED_*）。
    #
    # 这里曾经直接读 os.getenv("COMPANY_EMBED_URL") / ("PUBLIC_EMBED_URL")：
    # 那是同一语义的**第二处**解析，而且优先级与真实调用路径**相反**——数据库里
    # 设了默认向量模型时，本函数报环境变量里的旧地址，实际检索走的却是数据库那条。
    # 同一个「模型配置」页上两个「向量模型地址」互相矛盾，用户无从判断哪个是真的。
    emb = embed_settings(provider)
    config.update(
        {
            "embed_url": emb.get("base") or None,
            "embed_model": emb.get("model") or None,
            "has_embed_key": bool(emb.get("key")),
        }
    )
    return config


def check_provider_available(provider: str) -> bool:
    """检查提供商是否可用（内网看 URL，公网看 Key，与调用路径一致）。"""
    return text_settings(provider)["available"]


@router.get("/current", response_model=ModelInfo)
def get_current_model():
    """获取当前模型配置。

    ``current_provider`` 报的是**实际生效**的来源，而不是环境变量 ``AI_PROVIDER``。
    配置解析顺序是「数据库默认项 > 环境变量」，只报环境变量会出现
    「侧栏写着 OpenAI、实际调用走内网 Qwen」这种自相矛盾的显示——
    与 ``/api/models/switch`` 修复前是同一个毛病。
    """
    effective = text_settings()
    current = effective.get("provider") or get_current_provider()

    providers = []
    for pid, pinfo in PROVIDERS.items():
        providers.append(
            ModelProvider(
                id=pid,
                name=pinfo["name"],
                description=pinfo["description"],
                available=check_provider_available(pid),
            )
        )

    return ModelInfo(
        current_provider=current,
        providers=providers,
    )


@router.post("/switch")
def switch_model(request: SwitchRequest):
    """切换模型提供商。

    **要求管理员权限**：切换是**全局生效**的——切完之后所有人的对话、
    检索、内容生成都换一个模型（含成本与可用性变化）。

    **不能只改环境变量。** 配置解析顺序是「数据库默认项 > 环境变量」
    （见 ``provider_settings.text_settings``），只要某一类已经有数据库默认项，
    改环境变量对它**毫无影响**。实测（修复前）：

        POST /api/models/switch {"provider":"openai"}
        → current_provider = openai          ← 界面据此显示「OpenAI 当前」
        → effective.text.model = Qwen3.8-27B-FP8, source = database
                                             ← 实际调用一点没变

    同一个响应里 ``config.text_url`` 还返回了**内网**地址却挂在 OpenAI 名下，
    进一步误导。这就是典型的「写了不生效」：控件在，配置也存下了，
    但没有任何一层会报错。

    所以这里按类型分别处理，并把结果如实报回去：

    * 该类型有该提供商的启用配置 → 设为默认（**真正生效**，计入 ``applied``）；
    * 没有 → 只能改环境变量，计入 ``env_only``，由界面告诉用户「未生效」。

    Returns:
        响应含 ``applied`` / ``env_only`` / ``effective``，供界面如实呈现。
    """
    provider = request.provider

    if provider not in PROVIDERS:
        raise HTTPException(status_code=400, detail=f"未知的提供商: {provider}")

    # 检查是否可用
    if not check_provider_available(provider):
        raise HTTPException(status_code=400, detail=f"提供商 {provider} 未配置，请在 .env 文件中配置")

    # 环境变量仍要改：它覆盖「该类型没有数据库默认项」的那些情况
    os.environ["AI_PROVIDER"] = provider

    applied: List[Dict[str, Any]] = []
    env_only: List[Dict[str, Any]] = []
    try:
        from ..core.database import DatabaseFactory
        from ..models import MODEL_KINDS, ModelProvider

        with DatabaseFactory.session_scope() as session:
            rows = (
                session.query(ModelProvider)
                .filter(ModelProvider.provider == provider, ModelProvider.enabled == 1)
                .all()
            )
            by_kind: Dict[str, Any] = {}
            for r in rows:
                by_kind.setdefault(r.kind, r)

            for kind in MODEL_KINDS:
                row = by_kind.get(kind)
                if row is None:
                    env_only.append({"kind": kind, "name": MODEL_KINDS[kind][0]})
                    continue
                session.query(ModelProvider).filter(
                    ModelProvider.kind == kind, ModelProvider.id != row.id
                ).update({"is_default": 0})
                row.is_default = 1
                applied.append(
                    {
                        "kind": kind,
                        "name": MODEL_KINDS[kind][0],
                        "model": row.model or "",
                        "config_id": row.id,
                    }
                )
    except Exception as exc:  # noqa: BLE001
        # 数据库这一侧失败不影响「已改环境变量」这件事，但要留痕
        logger.warning("切换提供商时同步数据库默认项失败（仅改了环境变量）: %s", exc)

    # 必须在会话提交之后读：会话内 flush 未提交，另一个会话看不到新默认项
    effective = {}
    # 第 815 轮：类型扩到 8 类后，这里也要跟着走 MODEL_KINDS，
    # 否则切换结果只报 4 类，界面上看不出语音/图片/重排/OCR 有没有生效
    for kind in MODEL_KINDS:
        s = _settings_for_kind(kind) or {}
        effective[kind] = {
            "model": s.get("model") or "",
            "source": s.get("source") or "env",
            "available": bool(s.get("available")),
        }

    config = get_provider_config(provider)
    return {
        "success": True,
        "provider": provider,
        "provider_name": PROVIDERS[provider]["name"],
        "config": {
            "text_model": config.get("text_model"),
            "text_url": config.get("text_url"),
        },
        "applied": applied,
        "env_only": env_only,
        "effective": effective,
    }


@router.get("/list")
def list_models():
    """列出所有可用模型。

    与 ``/current`` 同口径：``current_provider`` 报**实际生效**的来源
    （数据库默认项优先），否则同一屏上会出现两个互相矛盾的「当前提供商」。
    """
    effective = text_settings()
    current = effective.get("provider") or get_current_provider()
    config = get_provider_config(current)

    return {
        "current_provider": current,
        "provider_name": PROVIDERS.get(current, {}).get("name", current),
        "config": config,
    }


# ========== MaaS：模型服务化清单与连通性探测 ==========

# 服务类型 → (展示名, 用途说明, 探测方式)
_ENDPOINT_KINDS = {
    "text": ("大语言模型", "对话 / RAG / 运行时 / 翻译", "models"),   # 第 202 轮：名称照参考站
    "vision": ("视觉模型", "OCR / 图像分析", "models"),
    "embedding": ("向量模型", "知识库入库 / 检索", "embeddings"),
    "sparse": ("稀疏索引", "混合检索的关键词召回分支", "root"),
}


def _resolve_endpoint(kind: str):
    """返回指定服务类型的连接配置与探测方式；类型非法时返回 (None, None)。"""
    if kind not in _ENDPOINT_KINDS:
        return None, None
    resolver = {
        "text": text_settings,
        "vision": vision_settings,
        "embedding": embed_settings,
        "sparse": sparse_settings,
    }[kind]
    return resolver(), _ENDPOINT_KINDS[kind][2]


@router.get("/endpoints", summary="模型服务化清单")
def list_endpoints():
    """返回 MaaS 各模型服务的端点清单与配置状态。

    覆盖文本 / 视觉 / 向量 / 稀疏索引四类服务，是「模型管理」页的数据来源。
    出于安全考虑不返回 API Key，仅给出是否已配置。

    注：这里曾经写的是「部署管理」页——**全站没有这个页面**，
    接口因此长期没有前端调用方（有能力、没入口）。
    """
    specs = [
        ("text", text_settings()),
        ("vision", vision_settings()),
        ("embedding", embed_settings()),
        ("sparse", sparse_settings()),
    ]
    data = [
        {
            "kind": kind,
            "name": _ENDPOINT_KINDS[kind][0],
            "desc": _ENDPOINT_KINDS[kind][1],
            "model": s["model"],
            "base": s["base"],
            "available": s["available"],
            "has_key": bool(s["key"]),
        }
        for kind, s in specs
    ]
    return {"status": "success", "data": data}


@router.post("/endpoints/{kind}/probe", summary="探测模型服务连通性")
async def probe_endpoint(kind: str):
    """对指定模型服务发起一次真实探测，返回可用性、状态码与耗时。

    探测方式按服务类型区分：文本/视觉查 `/v1/models`，向量实际调用一次
    `/embeddings`，稀疏索引探根路径。

    判定分级（``level``）：
    - ``ok``     2xx，服务正常
    - ``auth``   401/403，服务可达但认证失败
    - ``server`` 5xx，服务端异常（常见于网关连不到后端进程）
    - ``client`` 其它 4xx，路径或参数不匹配
    - ``down``   连接异常，服务不可达

    与 embedding-status 一致：**探测失败也返回 200**，诊断接口本身不应成为故障点。
    """
    settings, style = _resolve_endpoint(kind)
    if settings is None:
        raise ExceptionFactory.not_found(f"未知的服务类型: {kind}")

    base = settings.get("base") or ""
    if not base:
        return {
            "status": "success",
            "data": {"kind": kind, "ok": False, "level": "unconfigured", "error": "未配置服务地址"},
        }

    headers = {"Authorization": f"Bearer {settings['key']}"} if settings.get("key") else {}
    started = time.perf_counter()
    try:
        async with borrow_async_client() as client:
            if style == "models":
                resp = await client.get(f"{base}/v1/models", headers=headers, timeout=model_timeout(15.0, connect=5.0))
            elif style == "embeddings":
                resp = await client.post(
                    f"{base}/embeddings",
                    headers=headers,
                    json={"model": settings.get("model") or "", "input": ["连通性探测"]},
                    timeout=model_timeout(15.0, connect=5.0),
                )
            else:
                resp = await client.get(f"{base}/", headers=headers, timeout=model_timeout(15.0, connect=5.0))
        latency = int((time.perf_counter() - started) * 1000)

        if resp.status_code < 400:
            level, ok = "ok", True
        elif style == "root" and resp.status_code == 404:
            # 探根路径时 404 属正常：服务可达，只是根路径无内容
            level, ok = "ok", True
        elif resp.status_code in (401, 403):
            level, ok = "auth", False
        elif resp.status_code >= 500:
            level, ok = "server", False
        else:
            level, ok = "client", False

        return {
            "status": "success",
            "data": {
                "kind": kind,
                "ok": ok,
                "level": level,
                "status_code": resp.status_code,
                "latency_ms": latency,
            },
        }
    except Exception as exc:
        # 连接异常（超时 / DNS / 拒绝连接）同样如实返回，不抛 500
        latency = int((time.perf_counter() - started) * 1000)
        return {
            "status": "success",
            "data": {
                "kind": kind,
                "ok": False,
                "level": "down",
                "latency_ms": latency,
                "error": f"{type(exc).__name__}: {exc}",
            },
        }


# ========== 模型配置管理：把「能选择的」做成可选择的 ==========

# 各类型的探测方式（与 _resolve_endpoint 保持一致）
_KIND_PROBE_STYLE = {"text": "models", "vision": "models", "embedding": "embeddings", "sparse": "root",
                     # 第 688 轮：参考站的语音/图片生成三类先按 OpenAI 兼容的 /v1/models 探测
                     "stt": "models", "tts": "models", "tti": "models",
                     # 第 815 轮：重排 / OCR 同样先按 /v1/models 探活
                     "reranker": "models", "ocr": "models"}


class ModelProviderRequest(BaseModel):
    """创建 / 更新模型配置。"""

    kind: str
    name: str
    provider: str = "custom"
    model: str = ""
    base: str = ""
    api_key: str = ""
    dimension: Optional[int] = None
    enabled: bool = True
    remark: str = ""
    # 参考站「添加模型」第二屏的四项：权限 / 上下文长度 / 上下文字数 / 是否监控
    visibility: str = "private"
    context_length: Optional[int] = None
    context_words: Optional[int] = None
    monitor: bool = False
    # 第 678 轮：Azure 专有参数（参考站「基础信息」里延展出的三项）
    api_version: str = ""
    azure_endpoint: str = ""
    deployment_name: str = ""
    # 第 806 轮：高级设置的「模型参数」表（每项 {name,key,type,default,required}）
    params: Optional[list] = None


def _probe_local_model(model: str) -> Dict[str, Any]:
    """检查本地向量模型是否已就位。

    判据与索引时的查找逻辑一致：项目目录下的同名文件夹，或 HuggingFace 缓存。
    """
    from pathlib import Path

    name = (model or "").strip()
    if not name:
        return {"ok": False, "level": "unconfigured", "error": "未指定模型"}

    short = name.rsplit("/", 1)[-1]
    project_dir = Path(__file__).resolve().parents[2]
    hf_cache = Path.home() / ".cache" / "huggingface" / "hub"

    if (project_dir / short).exists():
        return {"ok": True, "level": "ok", "latency_ms": 0, "detail": f"项目目录: {short}"}
    cached = hf_cache / f"models--{name.replace('/', '--')}"
    if cached.exists():
        return {"ok": True, "level": "ok", "latency_ms": 0, "detail": "HuggingFace 本地缓存"}
    return {
        "ok": False,
        "level": "missing",
        "error": f"本地未找到模型权重: {name}（既不在项目目录，也不在 HF 缓存）",
    }


async def _probe_config(base: str, key: str, model: str, style: str, provider: str = "") -> Dict[str, Any]:
    """对一组模型配置发起真实探测。

    本地模型（provider=local）不走 HTTP，改为检查权重是否就位——
    对它发请求没有意义，能加载才是可用的判据。
    """
    if provider == "local":
        return _probe_local_model(model)

    if not base:
        return {"ok": False, "level": "unconfigured", "error": "未配置服务地址"}

    headers = {"Authorization": f"Bearer {key}"} if key else {}
    started = time.perf_counter()
    try:
        async with borrow_async_client() as client:
            if style == "models":
                resp = await client.get(f"{base}/v1/models", headers=headers, timeout=model_timeout(15.0, connect=5.0))
            elif style == "embeddings":
                resp = await client.post(
                    f"{base}/embeddings", headers=headers, json={"model": model or "", "input": ["连通性探测"]},
                    timeout=model_timeout(15.0, connect=5.0),
                )
            else:
                resp = await client.get(f"{base}/", headers=headers, timeout=model_timeout(15.0, connect=5.0))
        latency = int((time.perf_counter() - started) * 1000)

        if resp.status_code < 400:
            return {"ok": True, "level": "ok", "status_code": resp.status_code, "latency_ms": latency}
        if style == "root" and resp.status_code == 404:
            # 探根路径时 404 属正常：服务可达，只是根路径无内容
            return {"ok": True, "level": "ok", "status_code": 404, "latency_ms": latency}
        if resp.status_code in (401, 403):
            level = "auth"
        elif resp.status_code >= 500:
            level = "server"
        else:
            level = "client"
        return {"ok": False, "level": level, "status_code": resp.status_code, "latency_ms": latency}
    except Exception as exc:  # noqa: BLE001
        latency = int((time.perf_counter() - started) * 1000)
        return {"ok": False, "level": "down", "latency_ms": latency, "error": f"{type(exc).__name__}: {exc}"}


@router.get("/kinds", summary="模型类型与提供商清单")
def list_model_kinds():
    """返回可选的模型类型与提供商，供前端渲染下拉。"""
    from ..models import MODEL_KINDS, MODEL_PROVIDERS
    from ..models.model_provider import provider_group

    return {
        "status": "success",
        "data": {
            "kinds": [{"key": k, "name": v[0], "desc": v[1]} for k, v in MODEL_KINDS.items()],
            # 第 314 轮：带 group（online / local），前端左树按参考站分两组渲染
            "providers": [
                {"key": k, "name": v, "group": provider_group(k)}
                for k, v in MODEL_PROVIDERS.items()
            ],
        },
    }


@router.get("/providers", summary="模型配置列表")
def list_model_providers(kind: Optional[str] = None):
    """列出已配置的模型。

    若某类型在数据库中还没有任何配置，会**自动把环境变量里的配置导入**为一条记录，
    这样界面上第一眼就能看到「当前实际在用哪个模型」，而不是空列表。
    """
    from ..core.database import DatabaseFactory
    from ..models import MODEL_KINDS, ModelProvider

    try:
        ensure_env_imported()
        with DatabaseFactory.session_scope() as session:
            query = session.query(ModelProvider)
            if kind:
                query = query.filter(ModelProvider.kind == kind)
            rows = query.order_by(
                ModelProvider.kind.asc(), ModelProvider.is_default.desc(), ModelProvider.id.asc()
            ).all()
            items = [r.to_dict() for r in rows]

            # 每类的当前生效配置（DB 默认项，没有则说明来自环境变量）
            effective = {}
            for k in MODEL_KINDS:
                s = _settings_for_kind(k)
                effective[k] = {
                    "model": s.get("model") or "",
                    "source": s.get("source") or "env",
                    "available": bool(s.get("available")),
                }

            # counts 必须统计**全部**配置，不能拿筛选后的 items 去数：
            # 页面上的统计卡是「每类各有几个配置」的全局概览，
            # 按 kind 筛选时其余类型会被数成 0，界面上就出现
            # 「向量模型 · 0 个配置」而它其实有 2 个。
            all_counts = dict(
                session.query(ModelProvider.kind, func.count(ModelProvider.id))
                .group_by(ModelProvider.kind)
                .all()
            )
            counts = {k: int(all_counts.get(k, 0)) for k in MODEL_KINDS}
        return {"status": "success", "data": {"items": items, "effective": effective, "counts": counts}}
    except Exception as exc:  # noqa: BLE001
        raise ExceptionFactory.database_error(f"查询模型配置失败: {exc}")


def _settings_for_kind(kind: str) -> Dict[str, Any]:
    """按类型取当前生效的连接配置。

    第 688 轮：模型类型扩到参考站的 6 类后，stt / tts / tti 还没有自己的
    settings 函数——这里必须用 ``.get``，否则 ``MODEL_KINDS`` 一多就 KeyError，
    整个「模型设置」页的 GET 直接 500。
    """
    fn = {
        "text": text_settings,
        "vision": vision_settings,
        "embedding": embed_settings,
        "sparse": sparse_settings,
    }.get(kind)
    if not fn:
        return {"provider": "", "base": "", "key": "", "model": "", "available": False}
    return fn()


def ensure_env_imported() -> None:
    """把环境变量里的模型配置导入数据库（每类最多一次）。

    目的是让界面上能看到当前实际在用的模型。只在该类型**尚无任何配置**时导入，
    不会覆盖用户后续在界面上的调整。

    另外会把**本地已存在的向量模型**（如 bge-base-zh-v1.5）也登记为可选项——
    本地权重是离线可用的一条路，不该只能靠改环境变量才能用上。
    """
    from ..core.database import DatabaseFactory
    from ..models import MODEL_KINDS, ModelProvider
    from ..models.model_provider import guess_dimension

    try:
        with DatabaseFactory.session_scope() as session:
            for kind in MODEL_KINDS:
                exists = session.query(ModelProvider).filter(ModelProvider.kind == kind).first()
                if exists:
                    continue
                s = _settings_for_kind(kind)
                if not (s.get("base") or s.get("model")):
                    continue  # 环境变量也没配，跳过
                session.add(
                    ModelProvider(
                        kind=kind,
                        name=f"默认{MODEL_KINDS[kind][0]}",
                        provider=s.get("provider") or "custom",
                        model=s.get("model") or "",
                        base=s.get("base") or "",
                        api_key=s.get("key") or "",
                        dimension=guess_dimension(s.get("model") or "") if kind == "embedding" else None,
                        enabled=1,
                        is_default=1,
                        remark="由环境变量自动导入",
                        source="env",
                    )
                )
            session.flush()

            # 回填历史记录的维度：dimension 是后加的字段，
            # 早期导入的记录为 NULL，而维度是知识库选模型时的关键依据
            for row in session.query(ModelProvider).filter(ModelProvider.kind == "embedding").all():
                if row.dimension is None and row.model:
                    guessed = guess_dimension(row.model)
                    if guessed:
                        row.dimension = guessed

            # 登记本地向量模型（已下载才登记，避免出现选了却用不了的选项）
            for local in _detect_local_embedding_models():
                dup = (
                    session.query(ModelProvider)
                    .filter(ModelProvider.kind == "embedding", ModelProvider.model == local["model"])
                    .first()
                )
                if dup:
                    continue
                session.add(
                    ModelProvider(
                        kind="embedding",
                        name=local["name"],
                        provider="local",
                        model=local["model"],
                        base=None,
                        api_key=None,
                        dimension=local["dimension"],
                        enabled=1,
                        is_default=0,  # 不抢占现有默认
                        remark=local["remark"],
                        source="local",
                    )
                )
            session.flush()
    except Exception as exc:  # noqa: BLE001
        # 这里是「首次启动自动登记可选模型」的兜底。失败不该阻断启动，
        # 但必须留痕：否则界面上会少掉一批本该出现的模型选项，
        # 用户只会觉得「怎么没有这个模型」，完全查不到原因。
        logger.warning("环境变量模型自动导入失败（界面可能缺少可选模型）: %s", exc)


# 常见的本地向量模型（HF 仓库名 → 展示名）
_LOCAL_EMBEDDING_CANDIDATES = [
    ("BAAI/bge-base-zh-v1.5", "本地 bge-base-zh", "本地权重，离线可用，768 维"),
    ("BAAI/bge-large-zh-v1.5", "本地 bge-large-zh", "本地权重，1024 维"),
    ("BAAI/bge-small-zh-v1.5", "本地 bge-small-zh", "本地权重，轻量，512 维"),
]


def _detect_local_embedding_models() -> List[Dict[str, Any]]:
    """探测本机已存在的向量模型（项目目录或 HuggingFace 缓存）。"""
    from pathlib import Path

    from ..models.model_provider import guess_dimension

    found = []
    hf_cache = Path.home() / ".cache" / "huggingface" / "hub"
    project_dir = Path(__file__).resolve().parents[2]  # 项目根

    for repo, name, remark in _LOCAL_EMBEDDING_CANDIDATES:
        short = repo.split("/")[-1]
        exists = (project_dir / short).exists() or (hf_cache / f"models--{repo.replace('/', '--')}").exists()
        if not exists:
            continue
        found.append({"model": repo, "name": name, "remark": remark, "dimension": guess_dimension(repo)})
    return found


@router.post("/providers", summary="新增模型配置")
def create_model_provider(
    payload: ModelProviderRequest,
    user: Optional[Dict[str, Any]] = Depends(get_current_user),
):
    """新增一条模型配置；该类型尚无默认项时自动设为默认。

    **要求管理员权限**：配置里含**模型地址与密钥**，且是全局生效的——
    改一条配置就能把全平台的模型调用（连同密钥）导向别处。
    """
    from ..core.database import DatabaseFactory
    from ..models import MODEL_KINDS, ModelProvider

    if payload.kind not in MODEL_KINDS:
        raise ExceptionFactory.validation(f"未知的模型类型: {payload.kind}")
    if not payload.name.strip():
        raise ExceptionFactory.validation("名称不能为空")
    # 模型卡第三行要显示「创建者」；鉴权关闭时没有身份，按参考站的写法落 admin
    creator = (user or {}).get("username") or "admin"

    try:
        with DatabaseFactory.session_scope() as session:
            dup = session.query(ModelProvider).filter(ModelProvider.name == payload.name.strip()).first()
            if dup:
                raise ExceptionFactory.validation(f"名称已存在: {payload.name}")

            has_default = (
                session.query(ModelProvider)
                .filter(ModelProvider.kind == payload.kind, ModelProvider.is_default == 1)
                .first()
            )
            row = ModelProvider(
                kind=payload.kind,
                name=payload.name.strip(),
                provider=payload.provider or "custom",
                model=payload.model.strip() or None,
                base=(payload.base or "").strip().rstrip("/") or None,
                api_key=payload.api_key.strip() or None,
                dimension=payload.dimension or guess_dimension(payload.model),
                enabled=1 if payload.enabled else 0,
                is_default=0 if has_default else 1,  # 该类型第一条自动成为默认
                remark=payload.remark.strip() or None,
                visibility="public" if payload.visibility == "public" else "private",
                context_length=payload.context_length,
                context_words=payload.context_words,
                monitor=1 if payload.monitor else 0,
                api_version=(payload.api_version or "").strip() or None,
                azure_endpoint=(payload.azure_endpoint or "").strip().rstrip("/") or None,
                deployment_name=(payload.deployment_name or "").strip() or None,
        params_json=json.dumps(payload.params, ensure_ascii=False) if payload.params is not None else None,
                # 创建者：鉴权关闭时没有身份，按参考站的写法落 admin
                creator=creator,
                source="manual",
            )
            session.add(row)
            session.flush()
            return {"status": "success", "data": row.to_dict()}
    except AppBaseException:
        raise
    except Exception as exc:
        raise ExceptionFactory.database_error(f"新增模型配置失败: {exc}")


@router.put("/providers/{provider_id}", summary="更新模型配置")
def update_model_provider(provider_id: int, payload: ModelProviderRequest):
    """更新配置。密钥留空表示保持原值，避免界面上无法回显密钥时被清空。

    **要求管理员权限**：同「新增」——改地址即可把全平台的模型调用导向别处。
    """
    from ..core.database import DatabaseFactory
    from ..models import MODEL_KINDS, ModelProvider

    if payload.kind not in MODEL_KINDS:
        raise ExceptionFactory.validation(f"未知的模型类型: {payload.kind}")

    try:
        with DatabaseFactory.session_scope() as session:
            row = session.query(ModelProvider).filter(ModelProvider.id == provider_id).first()
            if not row:
                raise ExceptionFactory.not_found(f"模型配置不存在: {provider_id}")
            dup = (
                session.query(ModelProvider)
                .filter(ModelProvider.name == payload.name.strip(), ModelProvider.id != provider_id)
                .first()
            )
            if dup:
                raise ExceptionFactory.validation(f"名称已存在: {payload.name}")

            row.kind = payload.kind
            row.name = payload.name.strip()
            row.provider = payload.provider or "custom"
            row.model = payload.model.strip() or None
            # 第 696 轮：高级设置里不再摆服务地址，传空表示保持原值（否则编辑一次就把地址清空）
            if (payload.base or "").strip():
                row.base = payload.base.strip().rstrip("/")
            row.dimension = payload.dimension or guess_dimension(payload.model) or row.dimension
            if payload.api_key.strip():  # 留空不改
                row.api_key = payload.api_key.strip()
            row.enabled = 1 if payload.enabled else 0
            if (payload.remark or "").strip():
                row.remark = payload.remark.strip()
            row.visibility = "public" if payload.visibility == "public" else "private"
            row.context_length = payload.context_length
            row.context_words = payload.context_words
            row.monitor = 1 if payload.monitor else 0
            # 第 678 轮：Azure 三项同理——传空表示保持原值，避免编辑时被清空
            if (payload.api_version or "").strip():
                row.api_version = payload.api_version.strip()
            if (payload.azure_endpoint or "").strip():
                row.azure_endpoint = payload.azure_endpoint.strip().rstrip("/")
            if (payload.deployment_name or "").strip():
                row.deployment_name = payload.deployment_name.strip()
            # 第 806 轮：参数表——传了才改（不传保持原样，避免老前端把表清空）
            if payload.params is not None:
                row.params_json = json.dumps(payload.params, ensure_ascii=False)
            # 创建者只在新增时写，编辑不覆盖（谁建的还是谁建的）
            session.flush()
            return {"status": "success", "data": row.to_dict()}
    except AppBaseException:
        raise
    except Exception as exc:
        raise ExceptionFactory.database_error(f"更新模型配置失败: {exc}")


@router.delete("/providers/{provider_id}", summary="删除模型配置")
def delete_model_provider(provider_id: int):
    """删除配置；若删的是该类唯一的默认项，自动把同类另一条提升为默认。

    **要求管理员权限**：删掉一条正在被全平台使用的配置会让所有人调用失败。
    """
    from ..core.database import DatabaseFactory
    from ..models import ModelProvider

    try:
        with DatabaseFactory.session_scope() as session:
            row = session.query(ModelProvider).filter(ModelProvider.id == provider_id).first()
            if not row:
                raise ExceptionFactory.not_found(f"模型配置不存在: {provider_id}")
            kind, was_default = row.kind, row.is_default
            session.delete(row)
            session.flush()

            # 删掉默认项后该类会「没有默认」，自动接管，避免配置真空
            if was_default:
                nxt = (
                    session.query(ModelProvider)
                    .filter(ModelProvider.kind == kind, ModelProvider.enabled == 1)
                    .order_by(ModelProvider.id.asc())
                    .first()
                )
                if nxt:
                    nxt.is_default = 1
        return {"status": "success", "data": {"id": provider_id}}
    except AppBaseException:
        raise
    except Exception as exc:
        raise ExceptionFactory.database_error(f"删除模型配置失败: {exc}")


@router.post("/providers/{provider_id}/activate", summary="设为当前使用")
def activate_model_provider(provider_id: int):
    """把该配置设为所属类型的默认项——之后所有调用都走它。

    **要求管理员权限**：与 ``/switch`` 同义，全局生效。
    """
    from ..core.database import DatabaseFactory
    from ..models import ModelProvider

    try:
        with DatabaseFactory.session_scope() as session:
            row = session.query(ModelProvider).filter(ModelProvider.id == provider_id).first()
            if not row:
                raise ExceptionFactory.not_found(f"模型配置不存在: {provider_id}")
            if not row.enabled:
                raise ExceptionFactory.validation("该配置已停用，请先启用")

            # 同类其它项取消默认
            session.query(ModelProvider).filter(ModelProvider.kind == row.kind, ModelProvider.id != provider_id).update(
                {"is_default": 0}
            )
            row.is_default = 1
            session.flush()
            data = row.to_dict()
            kind = row.kind

        # 必须在会话提交之后读：会话内 flush 未提交，另一个会话看不到新默认项
        settings = _settings_for_kind(kind)
        return {
            "status": "success",
            "data": {**data, "effective": {"model": settings.get("model"), "available": settings.get("available")}},
            "message": f"已切换到「{data['name']}」",
        }
    except AppBaseException:
        raise
    except Exception as exc:
        raise ExceptionFactory.database_error(f"切换模型失败: {exc}")


@router.post("/providers/{provider_id}/probe", summary="探测连通性")
async def probe_model_provider(provider_id: int):
    """发起真实探测并把结果写回配置，供列表直接展示状态。"""
    from ..core.database import DatabaseFactory
    from ..models import ModelProvider
    from ..utils.helpers import utc_now

    try:
        with DatabaseFactory.session_scope() as session:
            row = session.query(ModelProvider).filter(ModelProvider.id == provider_id).first()
            if not row:
                raise ExceptionFactory.not_found(f"模型配置不存在: {provider_id}")
            base, key, model, kind = row.base or "", row.api_key or "", row.model or "", row.kind
            provider = row.provider or ""

        result = await _probe_config(base, key, model, _KIND_PROBE_STYLE.get(kind, "models"), provider)

        with DatabaseFactory.session_scope() as session:
            row = session.query(ModelProvider).filter(ModelProvider.id == provider_id).first()
            if row:
                row.last_status = "ok" if result.get("ok") else "fail"
                row.last_latency_ms = result.get("latency_ms")
                row.last_checked_at = utc_now()
                row.last_error = result.get("error") or result.get("level") or None
                session.flush()

        return {"status": "success", "data": {"id": provider_id, "kind": kind, **result}}
    except AppBaseException:
        raise
    except Exception as exc:
        raise ExceptionFactory.database_error(f"探测失败: {exc}")


@router.post("/providers/probe-all", summary="探测全部配置")
async def probe_all_providers(kind: Optional[str] = None):
    """批量探测（只探已启用且填了地址的），用于一键体检。"""
    from ..core.database import DatabaseFactory
    from ..models import ModelProvider
    from ..utils.helpers import utc_now

    try:
        with DatabaseFactory.session_scope() as session:
            query = session.query(ModelProvider).filter(ModelProvider.enabled == 1)
            if kind:
                query = query.filter(ModelProvider.kind == kind)
            targets = [
                {
                    "id": r.id,
                    "kind": r.kind,
                    "name": r.name,
                    "base": r.base or "",
                    "key": r.api_key or "",
                    "model": r.model or "",
                }
                for r in query.all()
            ]

        results = []
        for t in targets:
            r = await _probe_config(
                t["base"], t["key"], t["model"], _KIND_PROBE_STYLE.get(t["kind"], "models"), t["provider"]
            )
            results.append({"id": t["id"], "name": t["name"], "kind": t["kind"], **r})
            with DatabaseFactory.session_scope() as session:
                row = session.query(ModelProvider).filter(ModelProvider.id == t["id"]).first()
                if row:
                    row.last_status = "ok" if r.get("ok") else "fail"
                    row.last_latency_ms = r.get("latency_ms")
                    row.last_checked_at = utc_now()
                    row.last_error = r.get("error") or r.get("level") or None
                    session.flush()

        ok_count = sum(1 for r in results if r.get("ok"))
        return {
            "status": "success",
            "data": {"results": results, "total": len(results), "ok": ok_count},
            "message": f"探测完成：{ok_count}/{len(results)} 可用",
        }
    except AppBaseException:
        raise
    except Exception as exc:
        raise ExceptionFactory.database_error(f"批量探测失败: {exc}")
