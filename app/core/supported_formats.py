"""支持的文档格式 —— **唯一权威源**（第 30 轮）。

## 为什么需要这个模块

第 30 轮取证：「支持的文档格式」这**一个事实**在本仓里被声明了**四处**：

| # | 位置 | 值 | 谁在用 |
|---|------|-----|--------|
| 1 | `config.yaml` → `supported_extensions` | 8 个 | **没有任何代码读** |
| 2 | `app/rag/indexing.py` → `SUPPORTED_EXTENSIONS` | 8 个 | 后端校验 + 错误提示文案 |
| 3 | `templates/index.html` → `input accept="…"` | 8 个 | 文件选择框的过滤 |
| 4 | `templates/index.html` → 上传卡片说明文字 | **7 个（漏 `.markdown`）** | 用户读的那句话 |

四处当前「几乎一致」，但那是靠人肉同步维持的，而且**第 4 处已经错了**：
界面上写着「支持 pdf/txt/md/doc/docx/xls/xlsx」，而 `.markdown` 其实是支持的 ——
**界面给出了一个错误的事实**（本项目最反复的一类缺陷）。
第 1 处更微妙：它看上去是配置项，改它却什么都不会发生。

判据（第 15 轮拿到活样本、第 29 轮再次印证）：

> **同一份事实如果能在两个地方被读到，就必须显式指定哪个是权威，
> 并且只保留一处实现。**

## 本模块的定位

- **权威源**是 ``config.yaml`` 的 ``supported_extensions``（运维改这里）；
- **唯一实现**是本模块的 :func:`supported_formats`（解析 + 兜底 + 留痕）；
- 后端校验（``indexing``）与前端展示（``accept`` / 说明文字）都从它派生。

**为什么单独一个模块、而不是直接写在 ``indexing.py`` 里**：
``indexing.py`` 顶层 `import torch` / `sentence_transformers`，是重型模块。
把格式清单放在那里，任何想回答「支持哪些格式」的**查询接口**都会被迫
拖进模型依赖 —— 那正是第 25 轮踩过的坑（「查询接口别依赖含模型加载的模块」，
缺 torch 的环境会把整个接口拖成 500）。本模块只依赖 ``app.core.config``。
"""

from typing import List

from .config import get_config
from .logger import get_logger

logger = get_logger(__name__)

# 兜底清单。判据：**配置缺失 / 写坏时，系统仍然要能工作**，
# 而且兜底值必须与 ``config.yaml`` 里写的一致（改一处即可，
# 两者不一致会被 tests/test_supported_formats.py 抓到）。
DEFAULT_SUPPORTED_FORMATS: List[str] = [
    ".pdf",
    ".txt",
    ".md",
    ".markdown",
    ".doc",
    ".docx",
    ".xls",
    ".xlsx",
]

# 解析管线**真正认识**的扩展名。
#
# 为什么需要它：把 ``supported_extensions`` 接线之后，配置就成了
# 「宣称支持什么」的权威源 —— 但解析器只有固定的几条分支
# （``indexing.parse_file`` 里 ``.pdf`` 走表格抽取，其余走
# ``load_via_langchain_loader``，最后那个 ``else`` 直接抛
# 「不支持的文档类型」）。若运维往配置里加 ``.csv``：
#
#   上传被放行 → 入库在解析时炸「不支持的文档类型: .csv」
#
# 而界面刚刚**承诺过**「支持 csv」。那就又变成了「界面在说一个错误的事实」——
# 也就是本轮要修的那个缺陷，只不过换了个地方长出来。
#
# 所以对外宣称的清单 = **配置 ∩ 解析器真的认识**。
# 差集不静默丢掉：每一个被忽略的条目都会打一条 warning（降级必须留痕），
# 运维能立刻知道「我配的那个为什么没生效」。
#
# 这份集合与 ``indexing.load_via_langchain_loader`` 的分支必须一致，
# 由 ``tests/test_supported_formats.py`` 用 AST 把两边钉住 ——
# 只在一边加格式会让测试红，而不是让线上悄悄不支持。
PARSER_EXTENSIONS = frozenset(
    {".pdf", ".txt", ".md", ".markdown", ".doc", ".docx", ".xls", ".xlsx"}
)

# 缓存：解析结果只算一次。**必须提供失效入口**，
# 否则「改了配置要重启」会变成一条没人知道的口头约定。
_cache: List[str] | None = None


def _normalize(raw) -> List[str]:
    """把配置里的条目规整成「小写、带前导点」的形式。

    运维写 ``"pdf"`` / ``"PDF"`` / ``".PDF"`` 都应该能用 ——
    这类宽容是有必要的：写错一个点就静默失效，是配置项最难查的失败方式。
    """
    out: List[str] = []
    for item in raw:
        if not isinstance(item, str):
            logger.warning("supported_extensions 里有一项不是字符串（%r），已忽略", item)
            continue
        ext = item.strip().lower()
        if not ext:
            continue
        if not ext.startswith("."):
            ext = "." + ext
        if ext not in out:
            out.append(ext)
    return out


def supported_formats() -> List[str]:
    """当前支持的文档扩展名（小写、带点、去重、保持配置顺序）。

    配置缺失 / 为空 / 全是非法项时退回 :data:`DEFAULT_SUPPORTED_FORMATS`
    **并留下一条 warning** —— 「降级必须留痕」。

    **对外宣称的清单是「配置 ∩ 解析器认识」**：配置里写了但解析器没有对应
    分支的条目会被剔除，并逐个打 warning。宁可少宣称，不可多宣称 ——
    多宣称就是「界面允许、后端拒绝」，那是本轮要修的那类缺陷。
    """
    global _cache
    if _cache is not None:
        return list(_cache)

    raw = get_config("supported_extensions", None)
    if raw is None:
        logger.warning(
            "config.yaml 缺少 supported_extensions，已退回内置默认清单 %s",
            DEFAULT_SUPPORTED_FORMATS,
        )
        parsed = list(DEFAULT_SUPPORTED_FORMATS)
    elif not isinstance(raw, (list, tuple)):
        logger.warning(
            "supported_extensions 应为列表，实际是 %s，已退回内置默认清单",
            type(raw).__name__,
        )
        parsed = list(DEFAULT_SUPPORTED_FORMATS)
    else:
        parsed = _normalize(raw)
        if not parsed:
            logger.warning(
                "supported_extensions 解析后为空（原值 %r），已退回内置默认清单", raw
            )
            parsed = list(DEFAULT_SUPPORTED_FORMATS)

    unusable = [ext for ext in parsed if ext not in PARSER_EXTENSIONS]
    if unusable:
        logger.warning(
            "supported_extensions 里有解析器不认识的格式 %s，已从「支持的格式」中剔除。"
            "要让它们真的可用，需要先给 app/rag/indexing.py 加上对应的解析分支。",
            unusable,
        )
        parsed = [ext for ext in parsed if ext in PARSER_EXTENSIONS]

    if not parsed:
        logger.warning("剔除不可解析项后清单为空，已退回内置默认清单")
        parsed = list(DEFAULT_SUPPORTED_FORMATS)

    _cache = parsed
    return list(_cache)


def reset_cache() -> None:
    """丢掉缓存，下次调用重新读配置。**供测试与「改了配置」的路径使用。**"""
    global _cache
    _cache = None


def accept_attribute() -> str:
    """``<input type="file">`` 的 ``accept`` 值。

    **前端不再自己拼这个字符串** —— 拼一次就多一个来源，
    而这次的问题恰恰是「同一个清单被拼了四遍」。
    """
    return ",".join(supported_formats())


def describe() -> str:
    """给用户看的一句话说明，例如 ``pdf/txt/md/…``（去点、保留大小写顺序）。

    上传卡片上那句「支持 xxx」就是它。**它必须与 ``accept`` 同源**：
    界面上写着支持、选择框里却选不到（或反过来）是本轮修掉的那个错误事实。
    """
    return "/".join(ext.lstrip(".") for ext in supported_formats())
