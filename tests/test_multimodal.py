"""多模态图片处理测试。

视觉大模型 HTTP 调用全部以桩替代，不发起真实请求；
覆盖：OCR、图像分析（JSON 解析与降级）、输入归一化、未配置报错；
第 119 轮起还钉住「表格处理器与工厂不许回来」（多模态只有 ImageProcessor 一条链路）。
"""

import base64
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from app.core.exceptions import BaseException
from app.multimodal import ImageProcessor, ModalityType

# 1x1 红色 PNG，足够触发真实字节流，又不依赖外部图片资源
PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


@pytest.fixture()
def vision_env(monkeypatch):
    """配置好视觉模型环境变量。"""
    monkeypatch.setenv("VISION_URL", "https://vision.example.com")
    monkeypatch.setenv("VISION_KEY", "sk-test")
    monkeypatch.setenv("VISION_MODEL", "vl-test")
    return monkeypatch


def _fake_response(text: str):
    class _Resp:
        status_code = 200
        text = ""

        def json(self):
            return {"choices": [{"message": {"content": text}}]}

    return _Resp()


class TestImageOCR:
    def test_requires_vision_config(self, monkeypatch):
        # 清掉所有可能让视觉配置意外可用的环境变量（含真实 .env 注入的内网地址）
        for k in (
            "VISION_URL",
            "VISION_KEY",
            "COMPANY_MULTIMODAL_URL",
            "COMPANY_MULTIMODAL_KEY",
            "AI_PROVIDER",
        ):
            monkeypatch.delenv(k, raising=False)
        with pytest.raises(BaseException, match="视觉模型未配置"):
            ImageProcessor().extract_text(PNG_BYTES)

    def test_ocr_returns_text_and_payload_shape(self, vision_env, monkeypatch):
        captured = {}

        def fake_post(url, json=None, headers=None, timeout=None):
            captured["url"] = url
            captured["json"] = json
            captured["headers"] = headers
            return _fake_response("图中文字ABC")

        monkeypatch.setattr("app.multimodal.httpx.post", fake_post)

        assert ImageProcessor().extract_text(PNG_BYTES) == "图中文字ABC"
        assert captured["url"] == "https://vision.example.com/v1/chat/completions"
        assert captured["json"]["model"] == "vl-test"
        assert captured["headers"]["Authorization"] == "Bearer sk-test"
        content = captured["json"]["messages"][0]["content"]
        assert content[0]["type"] == "image_url"
        assert content[0]["image_url"]["url"].startswith("data:image/jpeg;base64,")
        assert content[1]["type"] == "text"

    def test_ocr_from_path_uses_suffix_mime(self, vision_env, monkeypatch, tmp_path):
        img = tmp_path / "a.png"
        img.write_bytes(PNG_BYTES)
        captured = {}

        def fake_post(url, json=None, headers=None, timeout=None):
            captured["json"] = json
            return _fake_response("x")

        monkeypatch.setattr("app.multimodal.httpx.post", fake_post)
        ImageProcessor().extract_text(str(img))
        data_url = captured["json"]["messages"][0]["content"][0]["image_url"]["url"]
        assert data_url.startswith("data:image/png;base64,")

    def test_http_error_raises_llm_error(self, vision_env, monkeypatch):
        class _Err:
            status_code = 500
            text = "boom"

        monkeypatch.setattr("app.multimodal.httpx.post", lambda *a, **k: _Err())
        with pytest.raises(BaseException, match="500"):
            ImageProcessor().extract_text(PNG_BYTES)


class TestImageAnalyze:
    def test_parses_json_with_code_fence(self, vision_env, monkeypatch):
        payload = json.dumps({"description": "一只猫", "objects": ["猫"], "text": ""}, ensure_ascii=False)
        monkeypatch.setattr(
            "app.multimodal.httpx.post",
            lambda *a, **k: _fake_response(f"```json\n{payload}\n```"),
        )
        result = ImageProcessor().analyze_image(PNG_BYTES)
        assert result == {"description": "一只猫", "objects": ["猫"], "text": ""}

    def test_fallback_on_non_json(self, vision_env, monkeypatch):
        monkeypatch.setattr(
            "app.multimodal.httpx.post",
            lambda *a, **k: _fake_response("这是一段纯文本描述"),
        )
        result = ImageProcessor().analyze_image(PNG_BYTES)
        assert result["description"] == "这是一段纯文本描述"
        assert result["objects"] == []
        assert result["text"] == ""


class TestImageProcessAndFactory:
    def test_process_bytes(self):
        result = ImageProcessor().process(PNG_BYTES)
        assert result["type"] == "image"
        assert result["size"] == len(PNG_BYTES)

    def test_process_path(self, tmp_path):
        img = tmp_path / "b.png"
        img.write_bytes(PNG_BYTES)
        result = ImageProcessor().process(str(img))
        assert result["format"] == ".png"
        assert result["size"] == len(PNG_BYTES)

    def test_process_missing_file_raises(self):
        with pytest.raises(BaseException):
            ImageProcessor().process("no_such_file_xyz.png")

    def test_load_image_rejects_bad_input(self):
        with pytest.raises(BaseException):
            ImageProcessor()._load_image(12345)


class TestTableChainStaysDeleted:
    """第 119 轮：表格处理器、工厂与便捷函数整簇删除。

    生产里表格走 ``services/`` 的文档分析链路；这里那套只被测试调用，
    留着就是同一语义的第二条实现（裁定见 ``decisions.md`` D27）。
    """

    def test_table_and_factory_names_are_gone(self):
        import app.multimodal as mm

        for name in ("TableProcessor", "ModalityFactory", "process_image", "process_table"):
            assert not hasattr(mm, name), f"{name} 又回来了：多模态不该有第二条表格链路"

    def test_modality_enum_only_declares_image(self):
        assert {m.value for m in ModalityType} == {"image"}, (
            "声明了没有处理器的模态 = 向文档承诺链路做不到的事"
        )


class TestMultimodalAPI:
    """多模态 HTTP 接口。

    重点验证：能力自省、上传校验（类型/空/超限）、视觉调用路径不真发请求。
    """

    @pytest.fixture()
    def client(self):
        from fastapi.testclient import TestClient

        from app.main import app

        return TestClient(app)

    def test_capabilities_endpoint(self, client, monkeypatch):
        monkeypatch.delenv("VISION_URL", raising=False)
        resp = client.get("/api/multimodal/capabilities")
        assert resp.status_code == 200
        data = resp.json()["data"]["image"]
        # 第 823 轮：视觉侧多了一个「图片生成」能力（走 tti 配置，端点是 /images/generations）
        assert data["operations"] == ["ocr", "analyze", "generate"]
        # 语音识别 / 语音合成 / 图片生成三类也要在能力清单里露面，否则前端无从判断可用性
        root = resp.json()["data"]
        for kind in ("stt", "tts", "tti"):
            assert kind in root, f"capabilities 缺 {kind}"
            assert "operations" in root[kind]
            assert isinstance(root[kind]["available"], bool)
        assert data["max_bytes"] > 0
        assert ".png" in data["allowed_suffixes"]
        assert isinstance(data["available"], bool)

    def test_ocr_rejects_unsupported_suffix(self, client):
        resp = client.post(
            "/api/multimodal/ocr",
            files={"file": ("note.exe", b"MZ", "application/octet-stream")},
        )
        assert resp.status_code == 400
        assert "不支持" in resp.json()["detail"]

    def test_ocr_rejects_empty_file(self, client):
        resp = client.post(
            "/api/multimodal/ocr",
            files={"file": ("empty.png", b"", "image/png")},
        )
        assert resp.status_code == 400

    def test_ocr_rejects_oversize(self, client, monkeypatch):
        import app.api.multimodal_api as api

        monkeypatch.setattr(api, "MAX_IMAGE_BYTES", 8)
        resp = client.post(
            "/api/multimodal/ocr",
            files={"file": ("big.png", PNG_BYTES * 4, "image/png")},
        )
        assert resp.status_code == 400
        assert "过大" in resp.json()["detail"]

    def test_ocr_success(self, client, vision_env, monkeypatch):
        import app.multimodal as mm

        monkeypatch.setattr(mm.httpx, "post", lambda *a, **k: _fake_response("识别的文字"))
        resp = client.post(
            "/api/multimodal/ocr",
            files={"file": ("a.png", PNG_BYTES, "image/png")},
        )
        assert resp.status_code == 200
        data = resp.json()["data"]
        assert data["text"] == "识别的文字"
        assert data["chars"] == len("识别的文字")

    def test_analyze_success(self, client, vision_env, monkeypatch):
        import app.multimodal as mm

        payload = json.dumps({"description": "一只猫", "objects": ["猫"], "text": ""})
        monkeypatch.setattr(mm.httpx, "post", lambda *a, **k: _fake_response(payload))
        resp = client.post(
            "/api/multimodal/analyze",
            files={"file": ("cat.jpg", PNG_BYTES, "image/jpeg")},
        )
        assert resp.status_code == 200
        data = resp.json()["data"]
        assert data["description"] == "一只猫"
        assert data["objects"] == ["猫"]


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
