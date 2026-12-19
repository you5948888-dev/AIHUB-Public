"""LLM 提供商解析（OpenAI 兼容接口）。

统一「模型切换」的运行时来源：
- `AI_PROVIDER` 环境变量选择提供商；
- 每个提供商通过 `{PREFIX}_TEXT_URL` / `{PREFIX}_TEXT_KEY` / `{PREFIX}_TEXT_MODEL`
  （或对应简化名）环境变量配置，缺省 URL 时回退到各提供商官方兼容端点；
- chat / rag_chat / model_api / translate 工具共用此处，
  保证 `/api/models/switch` 切换后所有调用路径行为一致。

所有提供商均按 OpenAI 兼容协议（`POST {base}/v1/chat/completions`）调用。
"""

import os
from typing import Any, Dict, Optional

# 提供商默认值：default_url 为空表示必须由环境变量显式给出。
PROVIDER_DEFAULTS: Dict[str, Dict[str, str]] = {
    "company_internal": {
        "url_env": "COMPANY_TEXT_URL",
        "key_env": "COMPANY_TEXT_KEY",
        "model_env": "COMPANY_TEXT_MODEL",
        "default_url": "http://company-gateway.invalid",
        "default_model": "Qwen3-32B-FP8",
    },
    "public": {
        "url_env": "PUBLIC_TEXT_URL",
        "key_env": "PUBLIC_TEXT_KEY",
        "model_env": "PUBLIC_TEXT_MODEL",
        # 阿里云百炼 DashScope 的 OpenAI 兼容端点
        "default_url": "https://dashscope.aliyuncs.com/compatible-mode",
        "default_model": "qwen-turbo",
    },
    "deepseek": {
        "url_env": "DEEPSEEK_URL",
        "key_env": "DEEPSEEK_KEY",
        "model_env": "DEEPSEEK_MODEL",
        "default_url": "https://api.deepseek.com",
        "default_model": "deepseek-chat",
    },
    "mimo": {
        "url_env": "MIMO_URL",
        "key_env": "MIMO_KEY",
        "model_env": "MIMO_MODEL",
        "default_url": "",
        "default_model": "mimo-chat",
    },
    "openai": {
        "url_env": "OPENAI_URL",
        "key_env": "OPENAI_KEY",
        "model_env": "OPENAI_MODEL",
        "default_url": "https://api.openai.com",
        "default_model": "gpt-3.5-turbo",
    },
}

DEFAULT_PROVIDER = "company_internal"


def current_provider() -> str:
    """返回当前生效的提供商（非法值回退默认）。"""
    provider = os.getenv("AI_PROVIDER", DEFAULT_PROVIDER)
    return provider if provider in PROVIDER_DEFAULTS else DEFAULT_PROVIDER


def _db_default(kind: str) -> Optional[Dict[str, Any]]:
    """取数据库中该类型模型的默认配置。

    解析优先级是「数据库默认项 > 环境变量」：这样界面上的切换立即生效，
    同时保留环境变量这条既有的部署方式（未配置数据库时行为不变）。

    导入放在函数内：provider_settings 位于 core，直接导入 models 会形成循环依赖。
    """
    try:
        from ..models.model_provider import ModelProvider
        from .database import DatabaseFactory

        with DatabaseFactory.session_scope() as session:
            row = (
                session.query(ModelProvider)
                .filter(
                    ModelProvider.kind == kind,
                    ModelProvider.is_default == 1,
                    ModelProvider.enabled == 1,
                )
                .first()
            )
            if not row:
                return None
            return {
                "provider": row.provider or "custom",
                "base": (row.base or "").rstrip("/"),
                "key": row.api_key or "",
                "model": row.model or "",
                "source": "database",
                "config_id": row.id,
                # 第 806 轮：高级设置的模型参数表（温度/max_tokens…），调用时并进请求体
                "params": row.params_map() if hasattr(row, "params_map") else {},
            }
    except Exception:  # noqa: BLE001
        # 数据库未初始化或查询失败时静默回退，不影响调用方
        return None


def apply_model_params(payload: dict, settings: dict) -> dict:
    """把某个模型的「高级设置 / 模型参数」合并进请求体。

    第 806 轮：参数表（温度 temperature、输出最大Token数 max_tokens、top_p…）
    以前只在界面上好看，调用时不读 —— 填了等于没填。这里统一合并：
    参数名就是请求体的字段名，默认值就是取值；空值跳过，不覆盖已有默认。
    """
    params = (settings or {}).get("params") or {}
    if not isinstance(params, dict):
        return payload
    for key, value in params.items():
        k = str(key or "").strip()
        if not k or value is None or value == "":
            continue
        payload[k] = value
    return payload


def apply_model_params(payload: dict, settings: dict) -> dict:
    """把某个模型的「高级设置 / 模型参数」合并进请求体。

    第 806 轮：参数表（温度 temperature、输出最大Token数 max_tokens、top_p…）
    以前只在界面上好看，调用时不读 —— 填了等于没填。这里统一合并：
    参数名就是请求体的字段名，默认值就是取值；空值跳过，不覆盖已有默认。
    """
    params = (settings or {}).get("params") or {}
    if not isinstance(params, dict):
        return payload
    for key, value in params.items():
        k = str(key or "").strip()
        if not k or value is None or value == "":
            continue
        payload[k] = value
    return payload


def chat_completions_url(base: str) -> str:
    """构造 OpenAI 兼容的 chat completions 地址。

    ``base`` 带不带 ``/v1`` 在真实部署里都出现过（有的填到根、有的填到 /v1）。
    这里统一处理——少一个 ``/v1`` 就是 404，而报错往往只说「模型调用失败」，
    排查起来要翻到请求地址才看得出。
    """
    b = (base or "").strip().rstrip("/")
    if not b:
        return ""
    if b.endswith("/v1"):
        return f"{b}/chat/completions"
    return f"{b}/v1/chat/completions"


def chat_url(settings: Dict[str, Any]) -> str:
    """chat completions 地址。

    Azure OpenAI 与 OpenAI 兼容协议**路径不同**：Azure 走
    ``{endpoint}/openai/deployments/{deployment}/chat/completions?api-version=xxx``，
    其余走 ``{base}/v1/chat/completions``。配置里没有 Azure 三件套时按普通兼容路径处理。
    """
    provider = (settings.get("provider") or "").lower()
    endpoint = (settings.get("azure_endpoint") or "").strip().rstrip("/")
    deployment = (settings.get("deployment_name") or "").strip()
    version = (settings.get("api_version") or "").strip() or "2024-05-01-preview"
    if provider == "azure" and endpoint and deployment:
        return (
            f"{endpoint}/openai/deployments/{deployment}/chat/completions"
            f"?api-version={version}"
        )
    return chat_completions_url(settings.get("base") or "")


def chat_headers(settings: Dict[str, Any]) -> Dict[str, str]:
    """调用头：Azure 用 ``api-key``，其余用 ``Authorization: Bearer``。"""
    provider = (settings.get("provider") or "").lower()
    key = settings.get("key") or ""
    if provider == "azure":
        return {"api-key": key, "Content-Type": "application/json"}
    return {"Authorization": f"Bearer {key}"}


def _availability(base: str, key: str, provider: str) -> bool:
    """判断配置是否具备发起调用的最小条件。

    内网与自定义地址可能免鉴权（走内网鉴权或本地服务），
    因此只要求填了地址；其余公网提供商一律要求 API Key。
    """
    if not base:
        return False
    return bool(key) or provider in ("company_internal", "custom")


def _db_by_model(kind: str, model: str) -> Optional[Dict[str, Any]]:
    """按模型名取该类型的配置。

    用于「界面指定了模型」的场景：模型可能来自不同服务商
    （内网的某个模型、公网的另一个），地址与密钥都不同，必须查表而不是猜。
    """
    name = (model or "").strip()
    if not name:
        return None
    try:
        from ..models.model_provider import ModelProvider
        from .database import DatabaseFactory

        with DatabaseFactory.session_scope() as session:
            row = (
                session.query(ModelProvider)
                .filter(
                    ModelProvider.kind == kind,
                    ModelProvider.model == name,
                    ModelProvider.enabled == 1,
                )
                .first()
            )
            if not row:
                return None
            return {
                "provider": row.provider or "custom",
                "base": (row.base or "").rstrip("/"),
                "key": row.api_key or "",
                "model": row.model or "",
                "source": "database",
                "config_id": row.id,
                # 第 806 轮：高级设置的模型参数表（温度/max_tokens…），调用时并进请求体
                "params": row.params_map() if hasattr(row, "params_map") else {},
            }
    except Exception:  # noqa: BLE001
        return None


def _db_for_provider(kind: str, provider: str) -> Optional[Dict[str, Any]]:
    """取该类型下**指定提供商**的启用配置（有多个时优先 ``is_default``）。

    与 ``_db_default`` 的分工：
    - ``_db_default`` 回答「现在用的是哪一条」——不看提供商；
    - ``_db_for_provider`` 回答「X 提供商的地址是什么」——只看 X 的。

    修复前没有这个函数，``text_settings("openai")`` 会走 ``_db_default``
    拿到**数据库默认项**（可能是内网），于是界面上「OpenAI」的名字下面
    挂着内网地址、``available`` 也显示为真——明明一条 OpenAI 配置都没有。
    """
    try:
        from ..models.model_provider import ModelProvider
        from .database import DatabaseFactory

        with DatabaseFactory.session_scope() as session:
            row = (
                session.query(ModelProvider)
                .filter(
                    ModelProvider.kind == kind,
                    ModelProvider.provider == provider,
                    ModelProvider.enabled == 1,
                )
                .order_by(ModelProvider.is_default.desc(), ModelProvider.id.desc())
                .first()
            )
            if not row:
                return None
            return {
                "provider": row.provider or "custom",
                "base": (row.base or "").rstrip("/"),
                "key": row.api_key or "",
                "model": row.model or "",
                "source": "database",
                "config_id": row.id,
                # 第 806 轮：高级设置的模型参数表（温度/max_tokens…），调用时并进请求体
                "params": row.params_map() if hasattr(row, "params_map") else {},
            }
    except Exception:  # noqa: BLE001
        return None


def text_settings(provider: Optional[str] = None, model: Optional[str] = None) -> Dict[str, str]:
    """解析文本模型连接配置。

    优先级：
    1. **界面指定的模型**（``model`` 参数）——查表拿到该模型对应的地址与密钥；
       若表里没有该模型，则沿用全局配置的地址、只替换模型名
       （同一服务商下的模型切换属于这种情况）
    2. 数据库中 text 类型的默认配置
    3. 环境变量

    ``provider`` 参数表示「**我明确要这个提供商的配置**」：此时只查该提供商的
    数据库配置，再退回它的环境变量——**不会**被别的提供商的数据库默认项顶掉。
    不传 ``provider`` 时才是「当前生效的配置」（数据库默认项 > 环境变量）。

    Returns:
        {"provider", "base", "key", "model", "available", "source"}
        - base: OpenAI 兼容服务根地址（不含 /v1）
        - available: 是否已具备发起调用的最小配置
    """
    wanted = (model or "").strip()
    if wanted:
        row = _db_by_model("text", wanted)
        if row:
            return {
                "provider": row["provider"],
                "base": row["base"],
                "key": row["key"],
                "model": row["model"],
                "available": _availability(row["base"], row["key"], row["provider"]),
                "source": "database",
                "config_id": row["config_id"],
                "model_overridden": True,
                "params": row.get("params") or {},
            }

    explicit = (provider or "").strip()
    # 明确指定提供商 → 只看该提供商；未指定 → 看「当前生效的默认项」
    db = _db_for_provider("text", explicit) if explicit else _db_default("text")
    if db:
        result = {
            "provider": db["provider"],
            "base": db["base"],
            "key": db["key"],
            "model": db["model"],
            "available": _availability(db["base"], db["key"], db["provider"]),
            "source": "database",
            "config_id": db["config_id"],
            "params": db.get("params") or {},
        }
        if wanted and wanted != db["model"]:
            # 表里没登记该模型：沿用地址与密钥，只换模型名
            result["model"] = wanted
            result["model_overridden"] = True
        return result

    provider = explicit or current_provider()
    spec = PROVIDER_DEFAULTS.get(provider)
    if spec is None:
        return {"provider": provider, "base": "", "key": "", "model": "", "available": False, "source": "env"}

    base = os.getenv(spec["url_env"], spec["default_url"]).rstrip("/")
    key = os.getenv(spec["key_env"], "")
    model_name = wanted or os.getenv(spec["model_env"], spec["default_model"])

    # 内网按地址判断可用（走内网鉴权可能免 key）；公网一律要求 API Key
    available = bool(base) if provider == "company_internal" else bool(base and key)
    return {
        "provider": provider,
        "base": base,
        "key": key,
        "model": model_name,
        "available": available,
        "source": "env",
    }


# 视觉模型缺省端点：DashScope 兼容模式的 qwen-vl-max 是公网最常用的视觉模型
VISION_DEFAULT_URL = "https://dashscope.aliyuncs.com/compatible-mode"
VISION_DEFAULT_MODEL = "qwen-vl-max"

# 提供商 → MULTIMODAL 环境变量前缀（与 config/config.yaml 的命名约定一致）
_PROVIDER_ENV_PREFIX = {
    "company_internal": "COMPANY",
    "public": "PUBLIC",
    "deepseek": "DEEPSEEK",
    "mimo": "MIMO",
    "openai": "OPENAI",
}


def kind_settings(kind: str, provider: Optional[str] = None, model: Optional[str] = None) -> Dict[str, Any]:
    """按模型类型取当前生效的连接配置（stt / tts / tti 这类用）。

    第 823 轮：参考站的「语音识别 / 语音合成 / 图片生成」原先只能存配置，
    调用链路上没有任何地方读它们 —— 这里补一个和 text_settings/vision_settings
    同口径的入口：数据库默认项优先，没配就返回 available=False（不抛异常）。
    """
    try:
        db = _db_for_provider(kind, provider) if (provider or "").strip() else _db_default(kind)
    except Exception:
        db = None
    if db:
        return {
            "provider": db["provider"],
            "base": db["base"],
            "key": db["key"],
            "model": (model or "").strip() or db["model"],
            "available": _availability(db["base"], db["key"], db["provider"]),
            "source": "database",
            "config_id": db["config_id"],
            "params": db.get("params") or {},
        }
    return {
        "provider": provider or "",
        "base": "",
        "key": "",
        "model": (model or "").strip(),
        "available": False,
        "source": "none",
        "params": {},
    }


def vision_settings(provider: Optional[str] = None) -> Dict[str, str]:
    """解析视觉（多模态）模型连接配置。

    解析优先级（与文本配置保持同一套命名约定）：
    1. 全局 `VISION_URL` / `VISION_KEY` / `VISION_MODEL`
    2. 当前提供商的 `{PREFIX}_MULTIMODAL_URL` / `{PREFIX}_MULTIMODAL_KEY` / `{PREFIX}_MULTIMODAL_MODEL`
       （company_internal 对应 config.yaml 里已有的 `COMPANY_MULTIMODAL_*`）
    3. DashScope 兼容端点 + qwen-vl-max 缺省值

    可用性判断同 text_settings：内网按地址即可，公网要求 API Key。

    Returns:
        {"provider", "base", "key", "model", "available"}，含义同 text_settings
    """
    provider = provider or current_provider()
    prefix = _PROVIDER_ENV_PREFIX.get(provider, provider.upper())

    db = _db_default("vision")
    if db:
        return {
            "provider": db["provider"],
            "base": db["base"],
            "key": db["key"],
            "model": db["model"],
            "available": _availability(db["base"], db["key"], db["provider"]),
            "source": "database",
            "config_id": db["config_id"],
        }

    explicit_base = os.getenv("VISION_URL") or os.getenv(f"{prefix}_MULTIMODAL_URL", "")
    base = (explicit_base or VISION_DEFAULT_URL).rstrip("/")
    key = os.getenv("VISION_KEY") or os.getenv(f"{prefix}_MULTIMODAL_KEY", "")
    model = os.getenv("VISION_MODEL") or os.getenv(f"{prefix}_MULTIMODAL_MODEL", "") or VISION_DEFAULT_MODEL

    # 内网「免 key 按地址可用」仅适用于显式配置的内网地址；
    # 回落到公网缺省端点时必须持有 API Key，否则调用必然 401
    available = bool(key) or (provider == "company_internal" and bool(explicit_base))
    return {"provider": provider, "base": base, "key": key, "model": model, "available": available, "source": "env"}


def embed_settings(provider: Optional[str] = None, model_override: Optional[str] = None) -> Dict[str, str]:
    """解析向量模型（Embedding）连接配置。

    解析优先级：
    1. 数据库中 embedding 类型的默认配置
    2. 全局 `EMBEDDING_URL` / `EMBEDDING_KEY` / `EMBEDDING_API_MODEL`
    3. 当前提供商的 `{PREFIX}_EMBED_URL` / `{PREFIX}_EMBED_KEY` / `{PREFIX}_EMBED_MODEL`

    注意与本地模型的区分：本函数只描述**远程 OpenAI 兼容 embedding 服务**。
    若未配置任何远程地址，返回 ``available=False``，调用方应回退到本地模型
    （见 ``app/rag/indexing.py`` 的 ``resolve_embedding_model_name``）。

    Args:
        model_override: 知识库指定的向量模型名。**仅在远程服务可用时生效**——
            本地模型是固定权重，套用远程模型名没有意义。

    Returns:
        {"provider", "base", "key", "model", "available", "model_overridden"}
    """
    provider = provider or current_provider()
    prefix = _PROVIDER_ENV_PREFIX.get(provider, provider.upper())

    db = _db_default("embedding")
    if db:
        result = {
            "provider": db["provider"],
            "base": db["base"],
            "key": db["key"],
            "model": db["model"],
            "available": bool(db["base"])
            and bool(db["model"])
            and _availability(db["base"], db["key"], db["provider"]),
            "source": "database",
            "config_id": db["config_id"],
        }
    else:
        base = (os.getenv("EMBEDDING_URL") or os.getenv(f"{prefix}_EMBED_URL", "")).rstrip("/")
        key = os.getenv("EMBEDDING_KEY") or os.getenv(f"{prefix}_EMBED_KEY", "")
        model = os.getenv("EMBEDDING_API_MODEL") or os.getenv(f"{prefix}_EMBED_MODEL", "")
        result = {
            "provider": provider,
            "base": base,
            "key": key,
            "model": model,
            "available": bool(base) and bool(model) and (bool(key) or provider == "company_internal"),
            "source": "env",
        }

    override = (model_override or "").strip()
    if override and result["base"]:
        # 只有走远程服务时，指定模型名才有意义
        result["model"] = override
        result["model_overridden"] = True
    else:
        result["model_overridden"] = False
    return result


def sparse_settings(provider: Optional[str] = None) -> Dict[str, str]:
    """解析稀疏索引服务配置（如 BGE-M3 的稀疏向量分支）。

    稀疏向量用于混合检索的关键词召回分支，与稠密向量互补。
    命名约定与 embed 一致：全局 `SPARSE_URL` / `SPARSE_API_MODEL`，
    或提供商前缀 `{PREFIX}_M3_*`（company_internal 即 `COMPANY_M3_*`）。

    Returns:
        {"provider", "base", "key", "model", "available"}，含义同 text_settings
    """
    provider = provider or current_provider()
    prefix = _PROVIDER_ENV_PREFIX.get(provider, provider.upper())

    db = _db_default("sparse")
    if db:
        return {
            "provider": db["provider"],
            "base": db["base"],
            "key": db["key"],
            "model": db["model"],
            "available": _availability(db["base"], db["key"], db["provider"]),
            "source": "database",
            "config_id": db["config_id"],
        }

    base = (os.getenv("SPARSE_URL") or os.getenv(f"{prefix}_M3_URL", "")).rstrip("/")
    key = os.getenv("SPARSE_KEY") or os.getenv(f"{prefix}_M3_KEY", "")
    model = os.getenv("SPARSE_API_MODEL") or os.getenv(f"{prefix}_M3_MODEL", "")

    available = bool(base) and (bool(key) or provider == "company_internal")
    return {"provider": provider, "base": base, "key": key, "model": model, "available": available, "source": "env"}
