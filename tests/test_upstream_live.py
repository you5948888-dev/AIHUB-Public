"""真实上游联调脚本的守卫（H2）。

这里**绝不发起真实网络请求**：默认路径必须跳过；真实链路只用注入的假传输层验证
「状态 / 耗时 / token 数 / 脱敏片段」的组装逻辑。真实调用只属于 `--live`。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts import verify_upstream_live as VUL  # noqa: E402


class TestDefaultIsSkip:
    def test_without_live_it_does_not_call_anything(self, monkeypatch, capsys):
        monkeypatch.setattr(VUL, "probe_live", lambda *a, **k: (_ for _ in ()).throw(AssertionError("不许联网")))
        rc = VUL.main([])
        out = capsys.readouterr().out
        assert rc == 0
        assert "跳过" in out and "--live" in out


class TestRedaction:
    def test_configured_secret_and_token_shapes_are_removed(self):
        secret = "super-secret-key-value"
        text = f"Authorization: Bearer abc.def.ghi key={secret} sk-1234567890abcdef"
        out = VUL.redact_text(text, {secret})
        assert secret not in out
        assert "abc.def.ghi" not in out
        assert "sk-1234567890abcdef" not in out
        assert "***" in out

    def test_snippet_is_truncated_after_redaction(self):
        out = VUL.snippet("x" * 1000, set(), limit=20)
        assert len(out) <= 20 + len("…（截断）")
        assert out.endswith("…（截断）")


class TestProbeWithFakeTransport:
    def _settings(self, monkeypatch):
        monkeypatch.setattr(
            "app.core.provider_settings.text_settings",
            lambda *a, **k: {
                "provider": "fake",
                "base": "http://fake.local",
                "key": "fake-key",
                "model": "fake-chat",
                "available": True,
            },
        )
        monkeypatch.setattr(
            "app.core.provider_settings.embed_settings",
            lambda *a, **k: {
                "provider": "fake",
                "base": "http://fake.local/v1",
                "key": "fake-key",
                "model": "fake-embed",
                "available": True,
            },
        )
        monkeypatch.delenv("RERANK_URL", raising=False)

    def test_chain_reports_status_latency_and_tokens(self, monkeypatch):
        self._settings(monkeypatch)

        def fake(url, payload, headers, stream):
            if stream:
                body = (
                    'data: {"choices":[{"delta":{"content":"正"}}]}\n'
                    'data: {"choices":[{"delta":{"content":"常"}}],"usage":{"prompt_tokens":4,"completion_tokens":2,"total_tokens":6}}\n'
                    "data: [DONE]"
                )
                return VUL.HttpCall(200, 25.0, body, ttft_ms=8.0)
            if url.endswith("/embeddings"):
                return VUL.HttpCall(200, 12.0, '{"data":[{"embedding":[0.1,0.2,0.3]}],"usage":{"prompt_tokens":3}}')
            return VUL.HttpCall(
                200,
                10.0,
                '{"choices":[{"message":{"content":"正常"}}],"usage":{"prompt_tokens":5,"completion_tokens":2,"total_tokens":7}}',
            )

        steps = {s.name: s for s in VUL.probe_live(transport=fake)}
        assert steps["chat"].status == "ok"
        assert steps["chat"].tokens == {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7}
        assert steps["embedding"].status == "ok"
        assert "dim=3" in steps["embedding"].detail
        assert steps["rerank"].status == "skipped"
        assert steps["chat_stream"].status == "ok"
        assert steps["chat_stream"].ttft_ms == 8.0
        assert steps["chat_stream"].tokens == {"prompt_tokens": 4, "completion_tokens": 2, "total_tokens": 6}

    def test_failure_snippet_never_leaks_the_key(self, monkeypatch):
        self._settings(monkeypatch)
        monkeypatch.setenv("RERANK_URL", "http://fake.local")
        monkeypatch.setenv("RERANK_KEY", "rerank-secret-value")

        def fake(url, payload, headers, stream):
            if url.endswith("/rerank"):
                return VUL.HttpCall(500, 5.0, '{"error":"bad key rerank-secret-value"}')
            if stream:
                return VUL.HttpCall(200, 20.0, "data: [DONE]")
            if url.endswith("/embeddings"):
                return VUL.HttpCall(200, 8.0, '{"data":[{"embedding":[0.1]}]}')
            return VUL.HttpCall(200, 8.0, '{"choices":[{"message":{"content":"正常"}}]}')

        steps = {s.name: s for s in VUL.probe_live(transport=fake)}
        assert steps["rerank"].status == "failed"
        assert "rerank-secret-value" not in steps["rerank"].snippet
        assert "***" in steps["rerank"].snippet
        assert "fake-key" not in steps["rerank"].snippet


class TestNoConfig:
    def test_live_without_any_config_is_not_measured(self, monkeypatch, capsys):
        monkeypatch.setattr(
            "app.core.provider_settings.text_settings",
            lambda *a, **k: {"available": False},
        )
        monkeypatch.setattr(
            "app.core.provider_settings.embed_settings",
            lambda *a, **k: {"available": False},
        )
        monkeypatch.delenv("RERANK_URL", raising=False)
        rc = VUL.main(["--live"])
        err = capsys.readouterr().err
        assert rc == 4
        assert "没量成" in err
