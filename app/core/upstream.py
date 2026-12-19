"""上游服务错误的统一「人话化」。

**为什么需要这个模块**

实测公司内网的模型网关在超时时返回的是 **nginx 的 HTML 错误页**，
而各调用点此前是这么写的::

    raise ExceptionFactory.business(f"模型返回 {resp.status_code}：{resp.text[:200]}")

于是用户看到的提示是::

    模型返回 504：<html>
    <head><title>504 Gateway Time-out</title></head>
    <body><center><h1>504 Gateway Time-out</h1></center>
    <hr><center>nginx/1.25.2</center></body>
    </html>

一坨 HTML 既看不出发生了什么，也不知道下一步该做什么，还把真正的
状态码埋在了标签里。同类写法在 6 处调用点上重复出现（对话 / 流式对话 /
知识库问答 / 内容生成 / 提示词调试 / 演示文稿），因此抽到这里统一处理。

**分流原则**

- **给用户看的**：一句话说明发生了什么 + HTTP 状态码 + 该怎么做；
- **给运维看的**：完整响应体（截断）写进日志，并通过异常的 ``detail`` 字段保留，
  需要排查时可在服务端日志与运行追踪里找到，不再挤占用户界面。

这样「错误信息可读」与「排查信息不丢」两件事同时成立。
"""

from __future__ import annotations

import re
from typing import Optional

from .logger import get_logger

logger = get_logger(__name__)

# 保留给日志 / 诊断字段的最大长度
_MAX_DETAIL = 500
# 展示在用户界面上的上游原文上限（比日志短得多：界面只够看个大概）
_MAX_DISPLAY = 160
# 从 HTML 错误页里提取 <title> 的上限
_MAX_TITLE = 80

# 上游状态码 → (用户可读的原因, 建议动作)
_STATUS_HINTS = {
    400: ("拒绝了本次请求", "请检查模型名称与请求参数"),
    401: ("拒绝了当前密钥", "请在「模型配置」里核对 API Key"),
    403: ("不允许当前密钥访问该模型", "请核对密钥的模型授权范围"),
    404: ("找不到该模型或接口地址", "请核对模型名称与 base 地址"),
    408: ("等待请求超时", "请稍后重试，或换用更快的模型"),
    413: ("认为请求内容过大", "请减少页数或缩短输入后重试"),
    422: ("认为请求参数不合法", "请检查模型名称与采样参数"),
    429: ("触发了限流", "请稍后重试，或降低并发"),
    500: ("内部错误", "请稍后重试；持续出现请联系模型服务方"),
    502: ("的网关连不上后端服务", "请确认模型服务进程已启动"),
    503: ("暂不可用", "请稍后重试"),
    504: ("的网关等待模型响应超时", "请稍后重试，或换用更快的模型 / 减少页数"),
}

# 网关错误页的典型标签；命中即认为「这不是给人看的正文」
_HTML_RE = re.compile(r"<\s*(!doctype|html|head|body|center|title|h1)\b", re.I)
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)


def looks_like_html(body: str) -> bool:
    """判断响应体是不是 HTML 页面（网关 / nginx 错误页的典型特征）。"""
    return bool(body) and bool(_HTML_RE.search(body[:600]))


def html_title(body: str) -> str:
    """从 HTML 错误页里取出 ``<title>`` 文本（通常正好是真正的错因）。"""
    match = _TITLE_RE.search(body or "")
    return " ".join(match.group(1).split())[:_MAX_TITLE] if match else ""


def summarize_body(body: str) -> str:
    """把上游响应体压成一句可读摘要。

    HTML 页面**一律不展示正文**——标签、样式、``<center>`` 对用户没有任何
    信息量，只有 ``<title>`` 值得保留（实测 nginx 那里写的就是
    ``504 Gateway Time-out``，正好是错因）。
    """
    if not body:
        return ""
    if looks_like_html(body):
        title = html_title(body)
        return f"上游网关返回：{title}" if title else "上游返回的是 HTML 错误页（原始内容已记入服务端日志）"
    return f"上游返回：{' '.join(body.split())[:_MAX_DISPLAY]}"


def describe(
    status: Optional[int],
    body: str = "",
    *,
    subject: str = "模型服务",
) -> str:
    """把一次「上游返回非 2xx」翻译成用户可读的几句话。

    句式固定为「谁怎么了 → 上游说了什么 → 该怎么办」，例如::

        模型服务网关等待模型响应超时（HTTP 504）。上游网关返回：504 Gateway Time-out。
        请稍后重试，或换用更快的模型 / 减少页数。
    """
    code = int(status) if status else 0
    reason, advice = _STATUS_HINTS.get(code, (f"返回异常状态 {status}", "请稍后重试；持续出现请联系模型服务方"))
    head = f"{subject}{reason}" + (f"（HTTP {code}）" if code else "")
    summary = summarize_body(body)
    middle = f"{summary}。" if summary else ""
    return f"{head}。{middle}{advice}。"


def describe_exception(exc: Exception, *, subject: str = "模型服务") -> str:
    """把连接层异常（超时 / 拒连 / DNS 失败）翻译成用户可读的一句话。"""
    name = type(exc).__name__
    if "Timeout" in name:
        return f"等待{subject}响应超时：{exc}。请稍后重试，或换用更快的模型。"
    if "Connect" in name or "Connection" in name:
        return f"无法连接{subject}：{exc}。请核对服务地址，并确认服务已启动。"
    return f"调用{subject}失败：{exc}"


def model_timeout(
    read: float = 180.0,
    *,
    connect: float = 10.0,
    write: float = 30.0,
    pool: float = 10.0,
):
    """构造**分阶段**的 httpx 超时。

    不要用标量超时：httpx 会把一个标量同时用作 connect / read / write / pool，
    于是「地址写错、服务没起」这类**根本连不上**的情况，也要等到 read
    那么久才报错——实测把 ``timeout=180.0`` 用在连不通的地址上，用户要等
    整整三分钟才看到第一句「无法连接」。

    连不上应当**尽快**失败（connect），已经连上的长推理才需要**耐心**等（read）。
    这两件事的合理量级相差一个数量级，所以必须分开设置。
    """
    import httpx

    return httpx.Timeout(connect=connect, read=read, write=write, pool=pool)


def log_upstream(
    *,
    subject: str = "模型服务",
    status: Optional[int] = None,
    body: str = "",
    url: str = "",
) -> None:
    """把上游失败按 warning 级别写进日志（含截断后的原始响应体）。"""
    logger.warning(f"上游调用失败 subject={subject} status={status} url={url} detail={(body or '')[:_MAX_DETAIL]}")


def upstream_failure(
    status: Optional[int],
    body: str = "",
    *,
    subject: str = "模型服务",
    url: str = "",
) -> str:
    """统一处理一次「上游返回非 2xx」：记日志 + 返回用户可读消息。

    **原始响应体只进日志，不进返回值**——返回值会被放进响应的
    ``message`` / ``detail`` 字段，而那里是要展示给用户的。
    """
    log_upstream(subject=subject, status=status, body=body, url=url)
    return describe(status, body, subject=subject)
