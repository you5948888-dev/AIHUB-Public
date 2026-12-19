"""进程内复用的异步 HTTP 客户端（第 122 轮 W63）。

``httpx.AsyncClient()`` 构造一次约 **30 ms**（实测），其中约 8 ms 是
``ssl.create_default_context()`` 加载 CA 包，其余是 transport / 连接池 /
环境代理嗅探的初始化。请求路径上**每个请求**都新建一次，等于给每个请求
加 30 ms 纯 CPU；并发时被 GIL 串行化——第 122 轮实测 c16 时 RAG 吞吐
钉在 ~23 rps，连不碰数据库的纯异步探针都被拖到 618 ms。

客户端本身就是为并发设计的（连接池），可以安全复用。这里按**事件循环**
缓存：测试里每个 ``TestClient`` 会新建一个循环，跨循环复用会报
「Event loop is closed / bound to a different event loop」，检测到循环变了
就重建。

超时仍然由调用点给：``async with borrow_async_client() as client``
之后在请求上写 ``timeout=...``——不同端点的超时差别很大（探测 15 s、
生成 300 s），把超时做成共享客户端的属性会互相污染。
"""

from __future__ import annotations

import asyncio
import threading
from contextlib import asynccontextmanager
from typing import Optional

import httpx

#: 共享客户端的兜底超时。只用于**没有显式给超时**的请求；
#: 取值与对话接口一致（``app/api/chat_api.py::TIMEOUT``）。
DEFAULT_TIMEOUT = httpx.Timeout(connect=8.0, read=300.0, write=30.0, pool=8.0)

#: 连接池上限。SSE 长连接会一直占着连接，给足余量，
#: 否则高并发流式问答会卡在 pool 等待上（表现像上游变慢）。
MAX_CONNECTIONS = 200
MAX_KEEPALIVE_CONNECTIONS = 50

_lock = threading.Lock()
_client: Optional[httpx.AsyncClient] = None
_client_loop: Optional[asyncio.AbstractEventLoop] = None


def _client_for_loop() -> httpx.AsyncClient:
    """取当前事件循环可用的共享客户端（不存在 / 已关闭 / 换了循环则重建）。"""
    global _client, _client_loop
    loop = asyncio.get_running_loop()
    client = _client
    if client is not None and not client.is_closed and _client_loop is loop:
        return client

    with _lock:
        client = _client
        if client is not None and not client.is_closed and _client_loop is loop:
            return client
        client = httpx.AsyncClient(
            timeout=DEFAULT_TIMEOUT,
            limits=httpx.Limits(
                max_connections=MAX_CONNECTIONS,
                max_keepalive_connections=MAX_KEEPALIVE_CONNECTIONS,
            ),
        )
        _client, _client_loop = client, loop
        return client


@asynccontextmanager
async def borrow_async_client():
    """借出共享客户端；退出时**不关闭**。

    关闭一次就等于让后续每个请求重新付 30 ms 的构造成本，
    所以 ``async with`` 只负责作用域，不负责生命周期。
    """
    yield _client_for_loop()


async def aclose_shared_async_client() -> None:
    """关闭共享客户端（应用关闭 / 测试收尾用）。"""
    global _client, _client_loop
    client, _client, _client_loop = _client, None, None
    if client is not None and not client.is_closed:
        await client.aclose()
