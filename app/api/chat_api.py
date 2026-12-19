"""AI 对话 API（OpenAI 兼容接口，多提供商）。

说明：
- 提供商由 `AI_PROVIDER` 决定，连接配置统一走 `app.core.provider_settings`，
  与 `/api/models/switch`、翻译工具、RAG 问答共用同一解析逻辑。
- 内网 vLLM 必须使用服务端真实暴露的模型名（而非 .env 里手写、可能对不上的名字），
  因此会先请求 `/v1/models` 拿到真实模型 id 并缓存；缓存按提供商隔离，切换后自动失效。
- 用 httpx 做异步请求（openai 包未安装，仅依赖 FastAPI 自带的 httpx）。
"""

from typing import Dict, List, Optional

import httpx
from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from ..core import BaseException, describe_exception, upstream_failure
from ..core.http_client import borrow_async_client
from ..core.provider_settings import current_provider, text_settings
from ..core.provider_settings import chat_headers, chat_url
from ..core.provider_settings import apply_model_params as _apply_params

router = APIRouter(prefix="/api/chat", tags=["AI 对话"])

TIMEOUT = httpx.Timeout(connect=8.0, read=300.0, write=30.0, pool=8.0)

# 服务端真实模型列表缓存：按提供商隔离，切换 AI_PROVIDER 后自动重新拉取
_served_models_cache: Dict[str, List[str]] = {}


def served_models(provider: Optional[str] = None) -> List[str]:
    """获取服务端真实可用的模型 id 列表（按提供商缓存）。"""
    settings = text_settings(provider)
    key = settings["provider"]
    if key in _served_models_cache:
        return _served_models_cache[key]
    try:
        resp = httpx.get(
            f"{settings['base']}/v1/models",
            headers=chat_headers(settings),
            timeout=8.0,
        )
        resp.raise_for_status()
        ids = [m["id"] for m in resp.json().get("data", [])]
        _served_models_cache[key] = ids or [settings["model"]]
    except Exception:
        _served_models_cache[key] = [settings["model"]]
    return _served_models_cache[key]


def resolve_model(requested: Optional[str] = None, provider: Optional[str] = None) -> str:
    """确定本次调用使用的模型名。

    请求指定了模型就直接采用——界面上的模型来自「模型配置」，
    它可能属于另一个服务商，不应要求出现在当前服务的模型列表里。
    未指定时才回退到配置的模型，再退回服务端实际提供的第一个模型。
    """
    if requested:
        return requested
    settings = text_settings(provider)
    ids = served_models(provider)
    if settings["model"] in ids:
        return settings["model"]
    return ids[0] if ids else settings["model"]


class ChatMessage(BaseModel):
    role: str
    content: str


class ChatRequest(BaseModel):
    messages: List[ChatMessage]
    model: Optional[str] = None
    temperature: float = 0.7
    max_tokens: int = 2048


def _payload(req: ChatRequest, model: str) -> dict:
    return {
        "model": model,
        "messages": [m.model_dump() for m in req.messages],
        "temperature": req.temperature,
        "max_tokens": req.max_tokens,
        "stream": False,
    }


def _check_available(settings: Dict[str, str]) -> None:
    """提供商配置不完整时直接报 400，避免打到空地址。"""
    if not settings["available"]:
        raise HTTPException(
            status_code=400,
            detail=f"提供商 {settings['provider']} 未完整配置，请在 .env 中补齐 URL/KEY 后重试",
        )


def _call_target(requested_model: Optional[str] = None) -> Dict[str, object]:
    """解析「这次要打到哪、用什么模型、带什么头」。

    非流式对话、流式对话、工作流的「大模型」节点**共用这一条解析路径**。

    各写一份的代价已经出现过一次：工作流节点曾用 ``ai_models.clients.TextClient``
    取地址，那条路读 config.yaml 时**不替换环境变量**，拿到的是字面量
    ``${COMPANY_TEXT_URL}``，于是节点必然调不通，报错还是一句 httpx 的
    「Request URL is missing an 'http://' or 'https://' protocol」——
    而同一时刻对话功能是好的，因为对话走的是 ``text_settings``。
    **同一份配置被两条路解析出两个结果，只有其中一条是对的。**
    """
    settings = text_settings(model=requested_model)
    _check_available(settings)
    return {
        "model": resolve_model(requested_model),
        "settings": settings,
        "headers": chat_headers(settings),
        "url": chat_url(settings),
    }


async def call_text_once(
    messages: List[dict],
    model: Optional[str] = None,
    temperature: float = 0.7,
    max_tokens: int = 2048,
) -> dict:
    """单轮非流式调用文本模型。

    这是「问一次、要一个完整答案」的**唯一**实现，工作流的「大模型」节点走它。

    Returns:
        ``{"content", "model", "provider", "usage"}``
    """
    target = _call_target(model)
    payload = {
        "model": target["model"],
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
    }
    try:
        async with borrow_async_client() as client:
            resp = await client.post(target["url"], json=payload, headers=target["headers"], timeout=TIMEOUT)
        resp.raise_for_status()
        data = resp.json()
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            # 上游 200 但结构不对：必须报出来，不能把「解析不了」当成空答案
            raise HTTPException(
                status_code=502, detail="模型返回的结构无法解析（缺少 choices[0].message.content）"
            )
        return {
            "content": content,
            "model": target["model"],
            "provider": target["settings"]["provider"],
            "usage": data.get("usage", {}),
        }
    except httpx.HTTPStatusError as e:
        # 上游可能是网关的 HTML 错误页；原文只进日志，给用户的是人话。
        raise HTTPException(
            status_code=502,
            detail=upstream_failure(e.response.status_code, e.response.text),
        )
    except BaseException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=describe_exception(e))


@router.get("/models")
def get_models():
    """返回当前提供商可用的模型列表及实际选中的模型。"""
    settings = text_settings()
    ids = served_models()
    return {
        "provider": current_provider(),
        "base_url": settings["base"],
        "available": ids,
        "current": resolve_model(),
        "env_model": settings["model"],
    }


@router.post("")
async def chat(req: ChatRequest):
    """非流式对话，返回完整回复。"""
    if not req.messages:
        raise HTTPException(status_code=400, detail="messages 不能为空")
    target = _call_target(req.model)
    payload = _payload(req, target["model"])
    # 第 806 轮：高级设置的模型参数（温度/最大 token…）在这里生效
    payload = _apply_params(payload, target)
    try:
        async with borrow_async_client() as client:
            resp = await client.post(target["url"], json=payload, headers=target["headers"], timeout=TIMEOUT)
        resp.raise_for_status()
        data = resp.json()
        content = data["choices"][0]["message"]["content"]
        return {
            "reply": content,
            "model": target["model"],
            "provider": target["settings"]["provider"],
            "usage": data.get("usage", {}),
        }
    except httpx.HTTPStatusError as e:
        # 上游可能是网关的 HTML 错误页；原文只进日志，给用户的是人话。
        raise HTTPException(
            status_code=502,
            detail=upstream_failure(e.response.status_code, e.response.text),
        )
    except BaseException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=describe_exception(e))


@router.post("/stream")
async def chat_stream(req: ChatRequest):
    """流式对话，返回 SSE 文本片段。"""
    if not req.messages:
        raise HTTPException(status_code=400, detail="messages 不能为空")
    target = _call_target(req.model)
    model = target["model"]
    settings = target["settings"]
    payload = _payload(req, model)
    payload = _apply_params(payload, settings)
    payload["stream"] = True

    async def event_gen():
        # 先返回一个元信息行，前端可用它来展示模型名等
        yield f"data: {json_dumps({'type': 'meta', 'model': model, 'provider': settings['provider']})}\n\n"
        try:
            async with borrow_async_client() as client:
                async with client.stream(
                    "POST",
                    target["url"],
                    json=payload,
                    headers=target["headers"],
                    timeout=TIMEOUT,
                ) as resp:
                    if resp.status_code != 200:
                        body = (await resp.aread()).decode(errors="ignore")
                        message = upstream_failure(resp.status_code, body)
                        yield f"data: {json_dumps({'type': 'error', 'detail': message})}\n\n"
                        return
                    async for line in resp.aiter_lines():
                        if not line or not line.startswith("data:"):
                            continue
                        chunk = line[len("data:") :].strip()
                        if chunk == "[DONE]":
                            break
                        yield f"data: {chunk}\n\n"
        except Exception as e:
            yield f"data: {json_dumps({'type': 'error', 'detail': describe_exception(e)})}\n\n"
        finally:
            yield "data: [DONE]\n\n"

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def json_dumps(obj) -> str:
    import json

    return json.dumps(obj, ensure_ascii=False)


@router.get("/magic-words", summary="内置魔法词目录（照参考站）")
def magic_words():
    """产品预置的魔法词清单：17 个分类、每条含示例问题 / 触发指令 / 描述。

    与用户的提示词库（/api/prompts）分开：那套是用户自己建的，
    这套是产品内置、随代码发布，语义只有一处来源。
    """
    from ..data.magic_words import MAGIC_CATEGORIES, MAGIC_WORDS

    return {
        "status": "success",
        "data": {
            "categories": MAGIC_CATEGORIES,
            "items": MAGIC_WORDS,
            "total": len(MAGIC_WORDS),
        },
    }
