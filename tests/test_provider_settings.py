"""提供商解析与模型切换链路测试。

覆盖：
- text_settings 的环境变量解析与默认值回退；
- current_provider 的非法值兜底；
- /api/models/switch 切换后 chat 路径解析跟随生效（统一来源）。
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from app.core.provider_settings import (
    current_provider,
    embed_settings,
    sparse_settings,
    text_settings,
    vision_settings,
)


@pytest.fixture()
def clean_env(monkeypatch):
    """清除所有提供商相关环境变量，保证用例间隔离。"""
    keys = [
        "AI_PROVIDER",
        "COMPANY_TEXT_URL",
        "COMPANY_TEXT_KEY",
        "COMPANY_TEXT_MODEL",
        "PUBLIC_TEXT_URL",
        "PUBLIC_TEXT_KEY",
        "PUBLIC_TEXT_MODEL",
        "DEEPSEEK_URL",
        "DEEPSEEK_KEY",
        "DEEPSEEK_MODEL",
        "MIMO_URL",
        "MIMO_KEY",
        "MIMO_MODEL",
        "OPENAI_URL",
        "OPENAI_KEY",
        "OPENAI_MODEL",
        "VISION_URL",
        "VISION_KEY",
        "VISION_MODEL",
        "COMPANY_MULTIMODAL_URL",
        "COMPANY_MULTIMODAL_KEY",
        "COMPANY_MULTIMODAL_MODEL",
        "PUBLIC_MULTIMODAL_URL",
        "PUBLIC_MULTIMODAL_KEY",
        "PUBLIC_MULTIMODAL_MODEL",
        "EMBEDDING_URL",
        "EMBEDDING_KEY",
        "EMBEDDING_API_MODEL",
        "EMBEDDING_MODEL",
        "COMPANY_EMBED_URL",
        "COMPANY_EMBED_KEY",
        "COMPANY_EMBED_MODEL",
        "PUBLIC_EMBED_URL",
        "PUBLIC_EMBED_KEY",
        "PUBLIC_EMBED_MODEL",
        "SPARSE_URL",
        "SPARSE_KEY",
        "SPARSE_API_MODEL",
        "COMPANY_M3_URL",
        "COMPANY_M3_KEY",
        "COMPANY_M3_MODEL",
        "PUBLIC_M3_URL",
        "PUBLIC_M3_MODEL",
    ]
    for k in keys:
        monkeypatch.delenv(k, raising=False)
    return monkeypatch


class TestTextSettings:
    def test_default_provider_is_company(self, clean_env):
        assert current_provider() == "company_internal"
        s = text_settings()
        assert s["provider"] == "company_internal"
        assert s["base"] == "http://company-gateway.invalid"
        assert s["model"] == "Qwen3-32B-FP8"
        assert s["available"] is True

    def test_invalid_provider_falls_back(self, clean_env):
        clean_env.setenv("AI_PROVIDER", "nonexistent")
        assert current_provider() == "company_internal"

    def test_public_defaults_and_key_requirement(self, clean_env):
        s = text_settings("public")
        assert s["base"] == "https://dashscope.aliyuncs.com/compatible-mode"
        assert s["model"] == "qwen-turbo"
        assert s["available"] is False  # 公网必须有 Key

        clean_env.setenv("PUBLIC_TEXT_KEY", "sk-test")
        s = text_settings("public")
        assert s["available"] is True

    def test_deepseek_default_url(self, clean_env):
        clean_env.setenv("DEEPSEEK_KEY", "sk-x")
        s = text_settings("deepseek")
        assert s["base"] == "https://api.deepseek.com"
        assert s["available"] is True

    def test_env_override_url(self, clean_env):
        clean_env.setenv("OPENAI_KEY", "sk-x")
        clean_env.setenv("OPENAI_URL", "https://my-gateway.example.com/")
        s = text_settings("openai")
        assert s["base"] == "https://my-gateway.example.com"  # 末尾斜杠被剥掉

    def test_mimo_unavailable_without_url(self, clean_env):
        clean_env.setenv("MIMO_KEY", "sk-x")
        s = text_settings("mimo")
        assert s["available"] is False

    def test_unknown_provider(self, clean_env):
        s = text_settings("ghost")
        assert s["available"] is False
        assert s["base"] == ""


class TestSwitchPropagation:
    """切换 AI_PROVIDER 后，调用路径读取的配置应跟随变化。"""

    def test_switch_propagates_to_text_settings(self, clean_env):
        from app.core.provider_settings import current_provider as cp
        from app.core.provider_settings import text_settings as ts

        clean_env.setenv("PUBLIC_TEXT_KEY", "sk-public")

        assert cp() == "company_internal"
        clean_env.setenv("AI_PROVIDER", "public")
        assert cp() == "public"
        assert ts()["base"] == "https://dashscope.aliyuncs.com/compatible-mode"
        assert ts()["available"] is True


class TestModelAPI:
    """模型管理接口（需应用 lifespan 初始化数据库）。"""

    @pytest.fixture(scope="class")
    @staticmethod
    def client(tmp_path_factory):
        import os

        db_path = tmp_path_factory.mktemp("model_api_db") / "t.db"
        old = os.environ.get("DATABASE_URL")
        os.environ["DATABASE_URL"] = f"sqlite:///{db_path.as_posix()}"

        from fastapi.testclient import TestClient

        from app.main import app

        with TestClient(app) as c:
            yield c

        if old is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = old

    def test_current(self, client):
        resp = client.get("/api/models/current")
        assert resp.status_code == 200
        body = resp.json()
        assert body["current_provider"] in {p["id"] for p in body["providers"]}

    def test_switch_unknown_provider_rejected(self, client):
        resp = client.post("/api/models/switch", json={"provider": "ghost"})
        assert resp.status_code == 400

    def test_switch_unconfigured_provider_rejected(self, client, monkeypatch):
        # mimo 无默认 URL 且未配置 Key，切换应被拒绝
        for k in ("MIMO_URL", "MIMO_KEY", "MIMO_MODEL"):
            monkeypatch.delenv(k, raising=False)
        resp = client.post("/api/models/switch", json={"provider": "mimo"})
        assert resp.status_code == 400


class TestVisionSettings:
    """视觉模型配置解析：VISION_* 优先，回落 {PREFIX}_MULTIMODAL_*，最后公网缺省。"""

    def test_defaults_and_key_requirement(self, clean_env):
        s = vision_settings()
        assert s["base"] == "https://dashscope.aliyuncs.com/compatible-mode"
        assert s["model"] == "qwen-vl-max"
        assert s["available"] is False  # 公网缺省端点无 Key 不可用

        clean_env.setenv("VISION_KEY", "sk-v")
        s = vision_settings()
        assert s["available"] is True

    def test_env_override(self, clean_env):
        clean_env.setenv("VISION_URL", "http://10.0.0.1:9000/")
        clean_env.setenv("VISION_KEY", "k")
        clean_env.setenv("VISION_MODEL", "Qwen2-VL-7B")
        s = vision_settings()
        assert s["base"] == "http://10.0.0.1:9000"  # 尾部斜杠被裁掉
        assert s["model"] == "Qwen2-VL-7B"

    def test_company_multimodal_fallback(self, clean_env):
        """company_internal 下 COMPANY_MULTIMODAL_* 生效且内网地址免 Key。"""
        clean_env.setenv("COMPANY_MULTIMODAL_URL", "http://10.0.0.2:8000")
        clean_env.setenv("COMPANY_MULTIMODAL_MODEL", "qwen2.5-vl-32b-Instruct")
        s = vision_settings()
        assert s["provider"] == "company_internal"
        assert s["base"] == "http://10.0.0.2:8000"
        assert s["model"] == "qwen2.5-vl-32b-Instruct"
        assert s["available"] is True  # 显式内网地址免 Key

    def test_vision_env_takes_priority_over_provider_vars(self, clean_env):
        clean_env.setenv("COMPANY_MULTIMODAL_URL", "http://10.0.0.2:8000")
        clean_env.setenv("VISION_URL", "http://10.0.0.3:9000")
        clean_env.setenv("VISION_KEY", "k")
        s = vision_settings()
        assert s["base"] == "http://10.0.0.3:9000"


class TestEmbedSettings:
    """向量模型（远程 OpenAI 兼容 embedding 服务）配置解析。

    回归背景：`.env` 里已配置 COMPANY_EMBED_*，但索引模块曾经只走本地模型路径，
    导致「配置了远程向量服务却仍报本地模型缺失」。
    """

    def test_unconfigured_is_unavailable(self, clean_env):
        """未配置任何远程地址时不可用，交由调用方回退本地模型。"""
        s = embed_settings()
        assert s["available"] is False
        assert s["base"] == ""

    def test_company_embed_vars(self, clean_env):
        """company_internal 下 COMPANY_EMBED_* 生效，内网地址免 Key。"""
        clean_env.setenv("AI_PROVIDER", "company_internal")
        clean_env.setenv("COMPANY_EMBED_URL", "http://192.0.2.10:50180/v1")
        clean_env.setenv("COMPANY_EMBED_MODEL", "BAAI/bgem3")
        s = embed_settings()
        assert s["available"] is True
        assert s["base"] == "http://192.0.2.10:50180/v1"
        assert s["model"] == "BAAI/bgem3"

    def test_trailing_slash_stripped(self, clean_env):
        """尾部斜杠被裁掉，避免拼接出双斜杠。"""
        clean_env.setenv("COMPANY_EMBED_URL", "http://10.0.0.1:8000/v1/")
        clean_env.setenv("COMPANY_EMBED_MODEL", "m")
        assert embed_settings()["base"] == "http://10.0.0.1:8000/v1"

    def test_global_env_takes_priority(self, clean_env):
        """全局 EMBEDDING_* 优先于提供商前缀变量。"""
        clean_env.setenv("COMPANY_EMBED_URL", "http://10.0.0.1:8000/v1")
        clean_env.setenv("COMPANY_EMBED_MODEL", "company-model")
        clean_env.setenv("EMBEDDING_URL", "http://10.0.0.9:9000/v1")
        clean_env.setenv("EMBEDDING_API_MODEL", "global-model")
        s = embed_settings()
        assert s["base"] == "http://10.0.0.9:9000/v1"
        assert s["model"] == "global-model"

    def test_missing_model_makes_unavailable(self, clean_env):
        """只有地址没有模型名时不可用（无法发起调用）。"""
        clean_env.setenv("COMPANY_EMBED_URL", "http://10.0.0.1:8000/v1")
        assert embed_settings()["available"] is False

    def test_public_requires_key(self, clean_env):
        """公网提供商必须有 Key，否则判定不可用。"""
        clean_env.setenv("AI_PROVIDER", "public")
        clean_env.setenv("PUBLIC_EMBED_URL", "https://api.example.com/v1")
        clean_env.setenv("PUBLIC_EMBED_MODEL", "text-embedding-v2")
        assert embed_settings()["available"] is False

        clean_env.setenv("PUBLIC_EMBED_KEY", "sk-x")
        assert embed_settings()["available"] is True


class TestSparseSettings:
    """稀疏索引服务配置解析（混合检索的关键词召回分支）。"""

    def test_unconfigured(self, clean_env):
        s = sparse_settings()
        assert s["available"] is False
        assert s["base"] == ""

    def test_company_m3_vars(self, clean_env):
        """company_internal 下 COMPANY_M3_* 生效，内网地址免 Key。"""
        clean_env.setenv("AI_PROVIDER", "company_internal")
        clean_env.setenv("COMPANY_M3_URL", "http://192.0.2.11:50183/")
        clean_env.setenv("COMPANY_M3_MODEL", "BGE-M3")
        s = sparse_settings()
        assert s["available"] is True
        # 尾部斜杠被裁掉，避免拼接出双斜杠
        assert s["base"] == "http://192.0.2.11:50183"
        assert s["model"] == "BGE-M3"

    def test_global_env_priority(self, clean_env):
        clean_env.setenv("COMPANY_M3_URL", "http://10.0.0.1:9000")
        clean_env.setenv("SPARSE_URL", "http://10.0.0.9:8000")
        clean_env.setenv("SPARSE_API_MODEL", "m3-global")
        s = sparse_settings()
        assert s["base"] == "http://10.0.0.9:8000"
        assert s["model"] == "m3-global"


ROOT = Path(__file__).parent.parent


def _code_only(rel: str) -> str:
    """读源码，但**去掉整行注释**后再断言。

    守卫要检查的是代码，不是注释。修复时为了说明「这里曾经怎么写」，注释里会
    引用旧写法（``os.getenv("COMPANY_EMBED_URL")`` 之类），直接全文搜就会把
    注释当成违规——这个坑踩过一次，所以统一走这个函数。

    只去整行注释（``^\\s*#``），不去行尾注释：行尾注释的判定要理解字符串字面量，
    宁可漏也不误伤。
    """
    lines = (ROOT / rel).read_text(encoding="utf-8").splitlines()
    return "\n".join(line for line in lines if not line.strip().startswith("#"))


class TestConfigHasOneSource:
    """「同一语义只允许一处解析」——用断言把「只有一处」钉住。

    第 15 轮抓到活样本：文本模型配置被 ``chat_api`` 与 ``ai_models.TextClient``
    两处解析，结果不同（后者不替换 ``${VAR}``），且分叉那侧不报警、只是「调不通」。
    第 16 轮横向排查出三处同类，逐个钉住：

    - 向量模型「要不要走检索」的门禁（``rag_chat_api``）；
    - 「当前提供商」的展示（``monitor_api``）；
    - 模型配置页的向量地址（``model_api``）。

    为什么要断言**源码**而不只是行为：这类缺陷的表现就是「多出一条解析路径」，
    行为用例只覆盖当前走的那条，多出来的那条没人走、也就没人报错。
    """

    def test_embedding_gate_does_not_read_env_itself(self):
        """「要不要走向量检索」只由 embed_settings() 决定，不得自己读环境变量。"""
        src = _code_only("app/api/rag_chat_api.py")
        assert "EMBEDDING_API" not in src, "又出现了模块级的向量地址常量"
        assert "COMPANY_EMBED_URL" not in src, "向量地址应走 embed_settings()，不自己读环境变量"
        assert 'embed_settings().get("available")' in src, "门禁必须落在 embed_settings() 上"

    def test_monitor_reports_the_live_provider(self):
        """监控页报的「当前提供商」必须与 current_provider() 同源。"""
        src = _code_only("app/api/monitor_api.py")
        assert 'get_config("llm.provider"' not in src, "config.yaml 里没有 llm 段，这个键恒为硬编码兜底"
        assert 'get_config("cache.enabled"' not in src, "config.yaml 里没有 cache 段，这个键恒为 True"
        assert '"llm_provider": current_provider()' in src

    def test_model_api_embed_config_goes_through_embed_settings(self):
        """模型配置页的向量地址必须与检索路径同源。"""
        src = _code_only("app/api/model_api.py")
        assert 'os.getenv("COMPANY_EMBED_URL")' not in src
        assert 'os.getenv("PUBLIC_EMBED_URL")' not in src
        assert "emb = embed_settings(provider)" in src

    def test_model_api_embed_url_follows_database_default(self, clean_env, monkeypatch):
        """行为面：数据库里设了默认向量模型时，模型配置页必须报那一个。

        修复前这里直接读 ``os.getenv("COMPANY_EMBED_URL")``，于是页面报的是
        环境变量里的旧地址，实际检索走数据库那条——同一屏两个「向量模型地址」
        互相矛盾，用户无从判断哪个是真的。
        """
        from app.api.model_api import get_provider_config

        monkeypatch.setenv("COMPANY_EMBED_URL", "http://env-old:9000/v1")
        monkeypatch.setenv("COMPANY_EMBED_MODEL", "env-old-model")
        monkeypatch.setattr(
            "app.core.provider_settings._db_default",
            lambda kind: (
                {
                    "provider": "company_internal",
                    "base": "http://db-new:9100/v1",
                    "key": "",
                    "model": "db-new-model",
                    "source": "database",
                    "config_id": 1,
                }
                if kind == "embedding"
                else None
            ),
        )

        cfg = get_provider_config("company_internal")
        assert cfg["embed_url"] == "http://db-new:9100/v1", "应跟随真实解析顺序（数据库默认项优先）"
        assert cfg["embed_model"] == "db-new-model"

    def test_info_endpoint_reports_real_values(self):
        """行为面：/info 报的提供商就是实际生效的那个，缓存后端问的是活对象。"""
        from app.api.monitor_api import system_info

        # /info 是零 await 的同步端点（第 122 轮 W59 改为 def，走线程池）
        info = system_info()
        assert info["config"]["llm_provider"] == current_provider()
        assert info["config"]["cache_backend"] in ("memory", "redis")

    def test_llm_evaluation_failure_is_logged_not_swallowed(self):
        """评估器拿不到 LLM 时必须留痕。

        ``LLMFactory`` 是「当前该用哪个模型」的第四条实现，读的是 config.yaml 里
        不存在的 ``llm`` 段，实测必然抛错。原来的 ``except Exception: self._llm = None``
        把原因整个吞掉，评估页的「LLM 评估」于是永远静默退化成规则评估。
        """
        import app.evaluation.rag_evaluator as mod
        from app.evaluation import RAGEvaluator

        class Boom:
            @staticmethod
            def get_llm():
                raise RuntimeError("通义千问API Key未配置")

        calls: list = []
        orig = mod.LLMFactory
        mod.LLMFactory = Boom
        try:
            ev = RAGEvaluator()
            ev.logger.warning = lambda msg, *a, **kw: calls.append(msg)
            assert ev._get_llm() is None
            assert ev._get_llm() is None
        finally:
            mod.LLMFactory = orig

        assert len(calls) == 1, f"应恰好留一条降级日志（不刷屏），实际 {len(calls)} 条：{calls}"
        assert "退回规则法" in calls[0]


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
