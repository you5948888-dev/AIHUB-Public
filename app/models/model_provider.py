"""模型服务配置。

此前四类模型（文本 / 视觉 / 向量 / 稀疏）只能通过环境变量配置，
界面上既看不到有哪些模型、也无法切换——「能选择的」没有做成可选择的。

这里把模型服务变成可管理的实体：
- 每类模型可以配置多个，其中一个为**默认**（该类实际调用时使用）
- 支持连通性探测，把结果（可用/失败 + 耗时）记下来供界面展示
- 支持把现有环境变量配置导入为一条记录，便于在界面上接管

解析顺序：**数据库中的默认项优先，回退到环境变量**。
这样界面上的切换立即生效，同时不破坏既有的环境变量部署方式。
"""

import json
from datetime import datetime
from typing import Optional

from sqlalchemy import Column, DateTime, Integer, String, Text

from ..core.database import Base
from ..utils.helpers import utc_now
from .base import fmt_datetime

# 模型服务类型：key -> (展示名, 用途)
MODEL_KINDS = {
    # 第 677 轮：键名与顺序照参考站「添加模型 / 模型类型」下拉——
    # 大语言模型 / 向量模型 / 语音识别 / 语音合成 / 视觉模型 / 图片生成。
    # sparse（稀疏索引）是内部类型，只存在于配置树，不进这个下拉。
    "text": ("大语言模型", "对话 / RAG 问答 / 智能体 / 内容生成"),
    "embedding": ("向量模型", "知识库入库与检索"),
    "stt": ("语音识别", "语音转文字（参考站有这一类，本仓调用链路暂未消费）"),
    "tts": ("语音合成", "文字转语音（同上）"),
    "vision": ("视觉模型", "图片理解 / OCR"),
    "tti": ("图片生成", "文生图（同上）"),
    # 第 815 轮：前端「模型类型」筛选列了 8 类，后端原先只有 6 类（+sparse）——
    # 这两类在界面上能选、能筛，但库表里根本没有对应 kind，于是永远筛不出东西。
    "reranker": ("重排模型", "二次召回时按「候选分段 × 用户问题」重新排序"),
    "ocr": ("OCR模型", "扫描件/图片里的文字识别"),
    "sparse": ("稀疏索引", "仅界面可配与连通探测；当前检索链路不消费（第 113 轮 W3）"),
}

# 可选提供商（第 314 轮：照参考站「模型设置」左树实测的 22 个，顺序就是参考站顺序）。
# 只影响**可选项清单与展示名**：运行时走哪一家仍由 model_providers 表里的配置决定，
# 所以增减这里的条目不会改变任何一次模型调用的落点。
# 老数据里出现过的 company_internal / mimo / custom 仍能正常显示（to_dict 有回退），
# 只是不再出现在「添加模型」的可选清单里 —— 参考站没有这三项。
MODEL_PROVIDERS = {
    # ---- 在线模型（18）----
    "public": "阿里云百炼",
    "anthropic": "Anthropic",
    "bedrock": "Amazon Bedrock",
    "azure": "Azure OpenAI",
    "deepseek": "DeepSeek",
    "gemini": "Gemini",
    "kimi": "Kimi",
    "ocr": "OCR",
    "openai": "OpenAI",
    "qwen": "通义千问",
    "siliconflow": "SILICONFLOW",
    "tei": "Text Embeddings Inference",
    "tencent": "腾讯云",
    "hunyuan": "腾讯混元",
    "volcano": "火山引擎",
    "qianfan": "千帆大模型",
    "spark": "讯飞星火",
    "zhipu": "智谱AI",
    # ---- 私有模型（4）----
    "local": "本地模型",
    "vllm": "vLLM",
    "ollama": "Ollama",
    "xorbits": "Xorbits Inference",
}

# 左树两组的成员与顺序（参考站：在线 18 / 私有 4）。前端按这个分组渲染，
# 不在组里的 key（历史遗留）落到「其他」组，不会被悄悄丢掉。
MODEL_PROVIDER_GROUPS = {
    "online": [
        "public", "anthropic", "bedrock", "azure", "deepseek", "gemini", "kimi", "ocr",
        "openai", "qwen", "siliconflow", "tei", "tencent", "hunyuan", "volcano",
        "qianfan", "spark", "zhipu",
    ],
    "local": ["local", "vllm", "ollama", "xorbits"],
}


def provider_group(key: str) -> str:
    """provider key → 'online' / 'local' / 'other'。"""
    for g, keys in MODEL_PROVIDER_GROUPS.items():
        if key in keys:
            return g
    return "other"

# 探测状态
PROBE_STATUS = {
    "unknown": "未探测",
    "ok": "可用",
    "fail": "不可用",
}

# 权限（参考站「添加模型」第二屏的「权限」单选：私有 / 公用）
VISIBILITY = {
    "private": "私有",
    "public": "公用",
}

# 常见向量模型的维度。
#
# 维度是硬约束：同一个向量集合里混入不同维度的向量会直接报错，
# 因此必须在配置阶段就掌握维度，而不是等检索时才发现。
KNOWN_DIMENSIONS = {
    "bge-base-zh-v1.5": 768,
    "bge-large-zh-v1.5": 1024,
    "bge-small-zh-v1.5": 512,
    "bge-m3": 1024,
    "bgem3": 1024,
    "bge-large-en-v1.5": 1024,
    "m3e-base": 768,
    "text2vec-base-chinese": 768,
    "text-embedding-3-small": 1536,
    "text-embedding-3-large": 3072,
    "text-embedding-ada-002": 1536,
    "qwen3-embedding": 1024,
    "gte-large-zh": 1024,
}


def guess_dimension(model: str) -> Optional[int]:
    """按模型名推断向量维度，识别不了返回 None。

    名称可能带路径或大小写差异（``BAAI/bge-base-zh-v1.5``、``BGE-M3``），
    所以先归一化再匹配；匹配用「包含」而非全等，以覆盖带前缀的写法。
    """
    name = (model or "").strip().lower().replace("_", "-")
    if not name:
        return None
    # 去掉仓库前缀，如 BAAI/bge-base-zh-v1.5 -> bge-base-zh-v1.5
    name = name.rsplit("/", 1)[-1]
    if name in KNOWN_DIMENSIONS:
        return KNOWN_DIMENSIONS[name]
    for key, dim in KNOWN_DIMENSIONS.items():
        if key in name:
            return dim
    return None


class ModelProvider(Base):
    """一条模型服务配置。"""

    __tablename__ = "model_providers"

    id = Column(Integer, primary_key=True, autoincrement=True)
    kind = Column(String(20), nullable=False, index=True)  # text / vision / embedding / sparse
    name = Column(String(200), nullable=False)  # 展示名，如「内网 Qwen3-32B」
    provider = Column(String(50), default="custom")  # 见 MODEL_PROVIDERS
    model = Column(String(200), nullable=True)  # 模型 ID
    base = Column(String(500), nullable=True)  # OpenAI 兼容服务根地址；本地模型留空
    api_key = Column(String(500), nullable=True)
    dimension = Column(Integer, nullable=True)  # 向量维度（仅 embedding 有意义）
    enabled = Column(Integer, default=1)
    is_default = Column(Integer, default=0)  # 每类只有一个默认
    remark = Column(Text, nullable=True)

    # 参考站「添加模型」第二屏上那几项（此前只存在于参考站，本仓没有落处）
    # 0018：visibility / monitor 是 NOT NULL + server_default（老数据按默认值补齐），
    # 模型这边必须跟着写 nullable=False + server_default，否则 compare_metadata 会报「缺一条迁移」。
    visibility = Column(
        String(16), nullable=False, default="private", server_default="private"
    )  # private 私有 / public 公用
    context_length = Column(Integer, nullable=True)  # 模型上下文长度（tokens）
    context_words = Column(Integer, nullable=True)  # 模型上下文字数
    monitor = Column(Integer, nullable=False, default=0, server_default="0")  # 是否监控
    creator = Column(String(64), nullable=True)  # 创建者
    # 第 678 轮：Azure OpenAI 的专有连接参数（参考站「添加模型 / 基础信息」延展出的四项里的三项，
    # 第四项 API Key 复用上面的 api_key）。用户要求 1:1，所以它们必须真的落库、真的进调用。
    api_version = Column(String(32), nullable=True)      # 例如 2024-05-01-preview
    azure_endpoint = Column(String(500), nullable=True)  # 例如 https://xxx.openai.azure.com
    deployment_name = Column(String(200), nullable=True)  # 部署名
    # 第 806 轮：高级设置的「模型参数」表（温度 / max_tokens…），JSON 文本
    params_json = Column(Text, nullable=True)

    # 最近一次探测结果
    last_status = Column(String(20), default="unknown")
    last_latency_ms = Column(Integer, nullable=True)
    last_checked_at = Column(DateTime, nullable=True)
    last_error = Column(Text, nullable=True)

    source = Column(String(20), default="manual")  # manual / env（由环境变量导入）
    created_at = Column(DateTime, default=utc_now, index=True)
    updated_at = Column(DateTime, default=utc_now, onupdate=utc_now)

    def params_dict(self) -> list:
        """解析高级设置的模型参数表；坏数据一律当空表，别让 500 冒到页面上。"""
        try:
            raw = json.loads(self.params_json or "[]")
            return raw if isinstance(raw, list) else []
        except Exception:
            return []

    def params_map(self) -> dict:
        """把参数表折成 {参数名: 默认值}，供调用时合并进请求体。"""
        out = {}
        for p in self.params_dict():
            if not isinstance(p, dict):
                continue
            key = str(p.get("key") or "").strip()
            if not key:
                continue
            out[key] = p.get("default")
        return out

    def to_dict(self, mask_key: bool = True) -> dict:
        """序列化为字典。

        Args:
            mask_key: 是否隐藏密钥内容，只返回「是否已配置」
        """
        return {
            "id": self.id,
            "kind": self.kind,
            "kind_name": MODEL_KINDS.get(self.kind, (self.kind, ""))[0],
            "name": self.name,
            "provider": self.provider or "custom",
            "provider_name": MODEL_PROVIDERS.get(self.provider or "custom", self.provider or "自定义"),
            "model": self.model or "",
            "base": self.base or "",
            "api_version": self.api_version or "",
            "azure_endpoint": self.azure_endpoint or "",
            "deployment_name": self.deployment_name or "",
            "params": self.params_dict(),
            "dimension": self.dimension,
            "is_local": (self.provider or "") == "local",
            "has_key": bool(self.api_key),
            "api_key": "" if mask_key else (self.api_key or ""),
            "enabled": bool(self.enabled),
            "is_default": bool(self.is_default),
            "remark": self.remark or "",
            "visibility": self.visibility or "private",
            "visibility_text": VISIBILITY.get(self.visibility or "private", "私有"),
            "context_length": self.context_length,
            "context_words": self.context_words,
            "monitor": bool(self.monitor),
            "creator": self.creator or "",
            "last_status": self.last_status or "unknown",
            "last_status_name": PROBE_STATUS.get(self.last_status or "unknown", "未探测"),
            "last_latency_ms": self.last_latency_ms,
            "last_checked_at": fmt_datetime(self.last_checked_at),
            "last_error": self.last_error or "",
            "source": self.source or "manual",
            "created_at": fmt_datetime(self.created_at),
            "updated_at": fmt_datetime(self.updated_at),
        }
