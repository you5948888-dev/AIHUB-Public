"""向量库连接方式的唯一解析处：本地目录 or Chroma HTTP 服务。

**第 133 轮（W71）**：Chroma 的本地模式是**嵌入式**的——它把索引写成
SQLite 目录，进程内直接读写。单副本时没问题，多副本时每个副本各开一份
目录、各写各的：A 副本上传的文档，B 副本永远检索不到，而两边界面都显示
「已入库」。这个偏差不会报错，只会让人偶尔发现「刚传的资料问不到」。

Chroma 的 HTTP 模式让所有副本连同一台服务，索引才是真的共享。
两种模式的差别只在一处：构造 ``Chroma`` 时给 ``persist_directory``
还是给 ``client``。所以这里只做一件事——把「用哪种、连哪里」解析成一个
不可变对象，由 ``app/rag/indexing.py`` 统一消费。

优先级：环境变量 ``AF_CHROMA_*`` > ``config.yaml`` 的 ``vectorstore.*`` >
下面的默认值。环境变量优先是为了「同一份镜像、不同部署不同服务」；
默认值 ``local`` 保证单机开发不需要任何额外服务。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

from .config import get_config

__all__ = [
    "VectorstoreTarget",
    "vectorstore_target",
    "describe_vectorstore",
    "ensure_vectorstore_shared_across_replicas",
]

_MODES = ("local", "http")
_DEFAULT_HOST = "127.0.0.1"
_DEFAULT_PORT = 8000  # Chroma 服务端默认端口


@dataclass(frozen=True)
class VectorstoreTarget:
    """一次解析得到的连接目标。

    冻结（可哈希）是有用途的：``indexing`` 用它当客户端缓存键的一部分，
    模式/地址一变就自然落到新键，不会把本地客户端拿去查远程集合。
    """

    mode: str
    host: str
    port: int
    ssl: bool

    @property
    def is_remote(self) -> bool:
        return self.mode == "http"


def _env(name: str) -> str | None:
    raw = os.getenv(name)
    if raw is None:
        return None
    raw = raw.strip()
    return raw or None


def _parse_bool(value: Any, origin: str) -> bool:
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off", ""):
        return False
    raise ValueError(
        f"向量库配置 {origin}={value!r} 不是布尔值：可写 true/false（或 1/0、yes/no）。"
    )


def _parse_port(value: Any, origin: str) -> int:
    try:
        port = int(str(value).strip())
    except (TypeError, ValueError):
        raise ValueError(
            f"向量库配置 {origin}={value!r} 不是端口号（应为 1–65535 的整数）。"
        ) from None
    if not 1 <= port <= 65535:
        raise ValueError(
            f"向量库配置 {origin}={port} 超出范围（1–65535）。"
            f"Chroma 服务端默认端口是 {_DEFAULT_PORT}；"
            "写错会连到别的服务，或者直接连不上。"
        )
    return port


def vectorstore_target() -> VectorstoreTarget:
    """解析当前生效的连接目标；配置写错时抛 ``ValueError`` 并说明怎么改。

    这里**不做连通性探测**：调用发生在每次取客户端时，探活会把一次
    「建连接」变成两次网络往返，且探活失败与真用失败是两件事。
    """
    section = get_config("vectorstore", {}) or {}

    mode = (_env("AF_CHROMA_MODE") or section.get("mode") or "local").strip().lower()
    if mode not in _MODES:
        raise ValueError(
            f"向量库模式 {mode!r} 不认识：只支持 {' / '.join(_MODES)}。"
            "多副本部署必须用 http（各副本连同一台 Chroma 服务）；"
            "local 是嵌入式目录，只适合单进程。"
            "改 config.yaml 的 vectorstore.mode，或设置环境变量 AF_CHROMA_MODE。"
        )

    env_host = _env("AF_CHROMA_HOST")
    host = (env_host or str(section.get("host") or _DEFAULT_HOST)).strip()

    env_port = _env("AF_CHROMA_PORT")
    if env_port is not None:
        port = _parse_port(env_port, "AF_CHROMA_PORT")
    else:
        port = _parse_port(section.get("port", _DEFAULT_PORT), "vectorstore.port")

    env_ssl = _env("AF_CHROMA_SSL")
    if env_ssl is not None:
        ssl = _parse_bool(env_ssl, "AF_CHROMA_SSL")
    else:
        ssl = _parse_bool(section.get("ssl", False), "vectorstore.ssl")

    return VectorstoreTarget(mode=mode, host=host, port=port, ssl=ssl)


def ensure_vectorstore_shared_across_replicas(replicas: int) -> None:
    """多副本部署**不许**用本地向量库，启动即报错。

    证据（第 133 轮）：local 是嵌入式目录，每个副本各开一份、各写各的。
    A 副本上传的文档 B 副本检索不到，而两边状态接口都显示「已入库」——
    不报错、不告警，只是偶尔「刚传的资料问不到」。与第 124 轮 JWT 临时密钥
    同一类：单副本开发机上永远复现不出来，扩副本时没人会回去翻文档。
    """
    if replicas <= 1:
        return
    if vectorstore_target().is_remote:
        return
    raise RuntimeError(
        f"检测到 {replicas} 个副本，但向量库用的是 local（嵌入式目录）。"
        "每个副本会各写一份 vectorstore/：A 副本上传的文档 B 副本检索不到，"
        "两边界面却都显示「已入库」。请二选一："
        "① 起一台 Chroma 服务（chroma run --path <共享目录> --port 8000），"
        "所有副本设 AF_CHROMA_MODE=http 与同一组 AF_CHROMA_HOST / AF_CHROMA_PORT；"
        "② 若确实只有一个进程在用知识库，把副本数配回 1。"
        f"（当前副本数口径：AF_RATE_LIMIT_REPLICAS / rate_limit.replicas = {replicas}）"
    )


def describe_vectorstore() -> dict[str, Any]:
    """给 ``GET /api/kb/status`` 的只读描述。

    配置写错时**不抛异常**，把原因原样带出去：状态接口自己 500 的话，
    用户连「哪一项写错了」都看不到，而这里正是唯一会告诉他的地方。
    """
    try:
        target = vectorstore_target()
    except ValueError as exc:
        return {"mode": "invalid", "error": str(exc)}

    if not target.is_remote:
        return {"mode": "local"}
    return {
        "mode": "http",
        "host": target.host,
        "port": target.port,
        "ssl": target.ssl,
    }
