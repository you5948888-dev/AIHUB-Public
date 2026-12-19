"""多模态能力 API 路由。

把 ``app.multimodal.ImageProcessor`` 的视觉能力（OCR 与内容分析）以 HTTP 形式暴露，
供前端「图片理解」入口直接调用，同时也是运行时工具之外的独立通道。

设计要点：
- 只做协议适配（字节流 → 处理器），业务逻辑留在 ``ImageProcessor``；
- 上传体积与类型在入口处收敛，避免把非法数据透传到视觉模型；
- 处理器抛出的领域异常（``BaseException`` 子类）交给全局异常处理器映射状态码。
"""

import base64
from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, File, HTTPException, UploadFile

from ..core import get_logger
from ..core.http_client import borrow_async_client
from ..core.provider_settings import chat_headers, kind_settings, vision_settings
from ..multimodal import ImageProcessor

logger = get_logger(__name__)

router = APIRouter(prefix="/api/multimodal", tags=["多模态"])

#: 单张图片上限（10MB）。视觉接口对 data URL 有体积限制，这里提前拦截。
MAX_IMAGE_BYTES = 10 * 1024 * 1024

#: 允许的图片 MIME / 后缀，防止把任意文件送进视觉模型。
ALLOWED_SUFFIXES = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}

_processor = ImageProcessor()


#: 第 823 轮：语音/图片生成的单次上限
MAX_TTS_CHARS = 2000
MAX_STT_BYTES = 20 * 1024 * 1024
ALLOWED_AUDIO_SUFFIXES = {".mp3", ".wav", ".m4a", ".webm", ".ogg", ".flac", ".mp4"}


def _endpoint(settings: Dict[str, Any], path: str) -> str:
    """拼出 OpenAI 兼容端点：base 带不带 /v1 都接受。"""
    base = (settings.get("base") or "").rstrip("/")
    if base.endswith("/v1"):
        base = base[:-3]
    return f"{base}/v1/{path.lstrip('/')}"


def _require(settings: Dict[str, Any], what: str) -> None:
    if not settings.get("available"):
        raise HTTPException(
            status_code=400,
            detail=f"{what}模型未配置：请先在「模型设置」里添加可用的{what}配置",
        )


@router.get("/capabilities", summary="查询多模态能力与配置状态")
def capabilities() -> Dict[str, Any]:
    """返回视觉能力清单与当前配置是否可用。

    前端据此决定「图片理解」入口是否可点击，并给出缺失配置的提示文案。
    """
    settings = vision_settings()
    def _state(kind: str) -> Dict[str, Any]:
        st = kind_settings(kind)
        return {
            "available": bool(st.get("available")),
            "model": st.get("model", ""),
            "provider": st.get("provider", ""),
        }

    return {
        "status": "success",
        "data": {
            "image": {
                "available": bool(settings.get("available")),
                "model": settings.get("model", ""),
                "provider": settings.get("provider", ""),
                "operations": ["ocr", "analyze", "generate"],
                "max_bytes": MAX_IMAGE_BYTES,
                "allowed_suffixes": sorted(ALLOWED_SUFFIXES),
            },
            # 第 823 轮：三类此前只有配置、没有调用能力
            "stt": {**_state("stt"), "operations": ["transcribe"],
                    "max_bytes": MAX_STT_BYTES, "allowed_suffixes": sorted(ALLOWED_AUDIO_SUFFIXES)},
            "tts": {**_state("tts"), "operations": ["speak"], "max_chars": MAX_TTS_CHARS},
            "tti": {**_state("tti"), "operations": ["generate"]},
        },
    }


def _validate(file: UploadFile, payload: bytes) -> None:
    """入口校验：后缀与体积。"""
    suffix = ""
    if file.filename:
        dot = file.filename.rfind(".")
        suffix = file.filename[dot:].lower() if dot >= 0 else ""
    if suffix and suffix not in ALLOWED_SUFFIXES:
        raise HTTPException(
            status_code=400,
            detail=f"不支持的图片格式 {suffix}，仅支持 {'/'.join(sorted(ALLOWED_SUFFIXES))}",
        )
    if not payload:
        raise HTTPException(status_code=400, detail="图片内容为空")
    if len(payload) > MAX_IMAGE_BYTES:
        raise HTTPException(
            status_code=400,
            detail=f"图片过大（{len(payload)} 字节），上限 {MAX_IMAGE_BYTES} 字节",
        )


@router.post("/ocr", summary="图片文字识别（OCR）")
async def ocr(file: UploadFile = File(..., description="图片文件")):
    """提取图片中的全部文字，按原有阅读顺序返回。"""
    payload = await file.read()
    _validate(file, payload)
    text = _processor.extract_text(payload)
    return {
        "status": "success",
        "data": {
            "filename": file.filename,
            "text": text,
            "chars": len(text),
        },
    }


@router.post("/analyze", summary="图片内容分析")
async def analyze(file: UploadFile = File(..., description="图片文件")):
    """分析图片：整体描述 + 主要对象 + 图中文字。"""
    payload = await file.read()
    _validate(file, payload)
    result = _processor.analyze_image(payload)
    return {
        "status": "success",
        "data": {
            "filename": file.filename,
            "description": result.get("description", ""),
            "objects": result.get("objects", []),
            "text": result.get("text", ""),
        },
    }


# ========== 第 823 轮：语音识别 / 语音合成 / 图片生成 ==========


@router.post("/stt", summary="语音识别（音频 → 文本）")
async def speech_to_text(file: UploadFile = File(..., description="音频文件")):
    """把一段音频转成文字（OpenAI 兼容 /v1/audio/transcriptions）。"""
    settings = kind_settings("stt")
    _require(settings, "语音识别")
    payload = await file.read()
    if not payload:
        raise HTTPException(status_code=400, detail="音频内容为空")
    if len(payload) > MAX_STT_BYTES:
        raise HTTPException(status_code=400, detail=f"音频过大，上限 {MAX_STT_BYTES // (1024 * 1024)}MB")
    name = file.filename or "audio.wav"
    files = {"file": (name, payload, file.content_type or "application/octet-stream")}
    data = {"model": settings.get("model") or "whisper-1"}
    try:
        async with borrow_async_client() as client:
            resp = await client.post(_endpoint(settings, "audio/transcriptions"),
                                     files=files, data=data,
                                     headers=chat_headers(settings), timeout=120)
        resp.raise_for_status()
        body = resp.json()
        return {"status": "success", "data": {"text": body.get("text", ""), "model": data["model"]}}
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.error(f"语音识别失败: {exc}")
        raise HTTPException(status_code=502, detail=f"语音识别失败: {exc}")


@router.post("/tts", summary="语音合成（文本 → 音频）")
async def text_to_speech(payload: Dict[str, Any] = Body(..., description="{'text': ..., 'voice': ...}")):
    """把一段文本合成语音（OpenAI 兼容 /v1/audio/speech），返回 base64 音频。"""
    settings = kind_settings("tts")
    _require(settings, "语音合成")
    text = str(payload.get("text") or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="text 不能为空")
    if len(text) > MAX_TTS_CHARS:
        raise HTTPException(status_code=400, detail=f"文本过长，上限 {MAX_TTS_CHARS} 字")
    body = {
        "model": settings.get("model") or "tts-1",
        "input": text,
        "voice": str(payload.get("voice") or "alloy"),
    }
    try:
        async with borrow_async_client() as client:
            resp = await client.post(_endpoint(settings, "audio/speech"), json=body,
                                     headers=chat_headers(settings), timeout=120)
        resp.raise_for_status()
        audio = resp.content
        return {
            "status": "success",
            "data": {
                "audio_base64": base64.b64encode(audio).decode("ascii"),
                "content_type": resp.headers.get("content-type", "audio/mpeg"),
                "bytes": len(audio),
                "model": body["model"],
                "voice": body["voice"],
            },
        }
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.error(f"语音合成失败: {exc}")
        raise HTTPException(status_code=502, detail=f"语音合成失败: {exc}")


@router.post("/tti", summary="图片生成（文本 → 图片）")
async def text_to_image(payload: Dict[str, Any] = Body(..., description="{'prompt': ..., 'size': ...}")):
    """按提示词生成图片（OpenAI 兼容 /v1/images/generations）。"""
    settings = kind_settings("tti")
    _require(settings, "图片生成")
    prompt = str(payload.get("prompt") or "").strip()
    if not prompt:
        raise HTTPException(status_code=400, detail="prompt 不能为空")
    body: Dict[str, Any] = {
        "model": settings.get("model") or "dall-e-3",
        "prompt": prompt,
        "n": int(payload.get("n") or 1),
    }
    if payload.get("size"):
        body["size"] = str(payload["size"])
    try:
        async with borrow_async_client() as client:
            resp = await client.post(_endpoint(settings, "images/generations"), json=body,
                                     headers=chat_headers(settings), timeout=180)
        resp.raise_for_status()
        data = resp.json().get("data") or []
        return {"status": "success", "data": {"images": data, "model": body["model"]}}
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.error(f"图片生成失败: {exc}")
        raise HTTPException(status_code=502, detail=f"图片生成失败: {exc}")
