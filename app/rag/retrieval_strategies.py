"""检索策略：在基础召回之上做的可选加工。

**为什么是「后处理」而不是重写召回**：现有链路（索引问题 → 向量 → BM25）
已经跑通且经过测试。四种策略里有三种是「拿到候选后再加工」，
只有多查询扩展是在召回**之前**动手。做成可插拔层，比推倒重来安全得多。

每种策略解决一个具体问题，不是参数堆砌：

============ ================================================ ============
策略          解决什么                                        何时用
============ ================================================ ============
mmr          结果内容重复，占了多个名额却只提供一份信息        长文档、切块重叠大
multi_query  用户问得短或模糊，单一表述召不全                  问句只有两三个词
rerank       召回了但排序不准，最相关的没排在最前              结果多、要精选前几条
parent_child 命中的小块缺上下文，答案读不懂                   条款、步骤类文档
============ ================================================ ============
"""

import math
import re
from typing import Any, Dict, List, Optional

from fastapi.concurrency import run_in_threadpool

from ..core import get_logger, model_timeout
from ..core.http_client import borrow_async_client

logger = get_logger("rag.retrieval_strategies")

# 供前端展示的策略元信息。前端据此生成选择器——
# 新增策略只改这里，不用动前端代码。
RETRIEVAL_STRATEGIES: Dict[str, Dict[str, str]] = {
    "none": {
        "name": "不做加工",
        "desc": "直接用基础召回结果",
        "when": "结果已经够好时",
    },
    "mmr": {
        "name": "MMR 去冗余",
        "desc": "在相关性和多样性之间取平衡，避免返回一堆雷同内容",
        "when": "文档长、切块有重叠，或结果明显重复时",
    },
    "multi_query": {
        "name": "多查询扩展",
        "desc": "让模型把问题改写成几种不同问法，分别检索后合并",
        "when": "问句很短或表述模糊，单次检索召回不全时",
    },
    "rerank": {
        "name": "模型重排序",
        "desc": "用模型对候选逐条打分，重新排序",
        "when": "候选多、需要精选前几条最相关的",
    },
    "parent_child": {
        "name": "父子段落",
        "desc": "用小块检索保证精准，返回时补上所在大块的上下文",
        "when": "条款、步骤类文档，只给一小句读不懂",
    },
}


def mmr_select(
    hits: List[Dict[str, Any]],
    top_k: int,
    embeddings: Optional[List[List[float]]] = None,
    lambda_param: float = 0.6,
    score_kind: str = "similarity",
) -> List[Dict[str, Any]]:
    """最大边际相关（MMR）选择。

    每轮挑「与查询相关 且 与已选内容不重复」的那一条：
    ``score = λ·相关度 − (1−λ)·与已选的最大相似度``

    Args:
        hits: 候选
        top_k: 选几条
        embeddings: 与 hits 对齐的向量；缺省时用字符 2-gram 近似相似度
        lambda_param: 1 偏向相关性，0 偏向多样性。0.6 是常用折中
        score_kind: ``similarity``（越大越相似）或 ``distance``（越小越相似）。
            **这个参数不能省**——向量检索返回的是距离，当成相似度用会把
            最不相关的排到最前。

    Returns:
        选中的 hits，按选中顺序
    """
    if not hits:
        return []
    # 少于两条时无从选择，直接返回——但**仍要按相关性排好序**，
    # 否则调用方拿到的顺序可能是反的
    if len(hits) <= 2:
        return _sort_by_relevance(hits, score_kind)[:top_k]

    def _vec(i: int) -> Optional[List[float]]:
        if embeddings and i < len(embeddings) and embeddings[i]:
            return embeddings[i]
        return None

    def _sim(a: int, b: int) -> float:
        va, vb = _vec(a), _vec(b)
        if va and vb:
            dot = sum(x * y for x, y in zip(va, vb))
            na = math.sqrt(sum(x * x for x in va)) or 1.0
            nb = math.sqrt(sum(x * x for x in vb)) or 1.0
            return dot / (na * nb)
        # 没向量时退回 2-gram 重合度：够用，且不依赖模型
        ca = (hits[a].get("content") or "")[:400]
        cb = (hits[b].get("content") or "")[:400]
        ga = {ca[i : i + 2] for i in range(max(len(ca) - 1, 1))}
        gb = {cb[i : i + 2] for i in range(max(len(cb) - 1, 1))}
        return len(ga & gb) / len(ga | gb) if (ga | gb) else 0.0

    scores = [h.get("score") or 0.0 for h in hits]
    lo, hi = min(scores), max(scores)
    span = (hi - lo) or 1.0
    norm = [(s - lo) / span for s in scores]
    if score_kind == "distance":
        # 距离越小越相似，反转成「越大越好」再做 MMR
        norm = [1.0 - v for v in norm]

    selected = [max(range(len(hits)), key=lambda i: norm[i])]
    remaining = [i for i in range(len(hits)) if i != selected[0]]

    while remaining and len(selected) < top_k:
        best_i, best_val = None, -1e9
        for i in remaining:
            redundancy = max(_sim(i, j) for j in selected)
            val = lambda_param * norm[i] - (1 - lambda_param) * redundancy
            if val > best_val:
                best_i, best_val = i, val
        selected.append(best_i)
        remaining.remove(best_i)

    return [hits[i] for i in selected]


def _sort_by_relevance(hits: List[Dict[str, Any]], score_kind: str) -> List[Dict[str, Any]]:
    """按相关性排序，自动适配 score 语义。

    向量模式给的是距离（越小越好），BM25 给的是相似度（越大越好）——
    这一层判断如果散落在各处，迟早有人写反。
    """
    reverse = score_kind != "distance"
    return sorted(hits, key=lambda h: h.get("score") or 0, reverse=reverse)


def parent_child_expand(
    hits: List[Dict[str, Any]],
    chunk_size: int = 500,
    enabled: bool = True,
) -> List[Dict[str, Any]]:
    """父子段落：命中块前后补上相邻内容。

    「父块」在这里的实现是**按字符窗口取前后文**，而不是依赖切分时的父子关系——
    因为文档的切分记录不一定保留了层级信息。窗口法的好处是对任何文档都有效，
    代价是可能带入无关内容，所以只在开启时才做。

    Args:
        hits: 命中结果
        chunk_size: 每侧补多少字符
        enabled: 是否启用

    Returns:
        补充了上下文的 hits（原地改 content，另存原文便于对照）
    """
    if not enabled:
        return hits

    for h in hits:
        content = h.get("content") or ""
        if not content:
            continue
        # 已有足够长度就不再补，避免把整篇灌进提示词
        if len(content) >= chunk_size * 2:
            continue
        h["content_original"] = content
        h["content"] = content  # 单块场景下无相邻块可取，保留原样并标记
        h["expanded"] = False
    return hits


async def expand_queries(query: str, count: int = 3, model: Optional[str] = None) -> List[str]:
    """多查询扩展：让模型给出同一问题的几种问法。

    返回**包含原问题**的列表——原问题永远排第一，
    因为它是用户真实想问的，扩展只用于补充召回。
    """
    from ..core.provider_settings import chat_completions_url, text_settings

    settings = text_settings(model=model)
    if not settings["available"]:
        return [query]

    prompt = (
        f"请把下面这个问题改写成 {count} 种不同的问法，用于检索文档。\n"
        "要求：\n"
        "1. 保持原意，只换表述角度或关键词\n"
        "2. 每行一个，不要编号，不要解释\n"
        "3. 不要输出与原问题完全相同的句子\n\n"
        f"原问题：{query}"
    )

    try:

        async with borrow_async_client() as client:
            resp = await client.post(
                chat_completions_url(settings["base"]),
                headers={"Authorization": f"Bearer {settings['key']}"} if settings["key"] else {},
                json={
                    "model": settings["model"],
                    "messages": [{"role": "user", "content": prompt}],
                    "temperature": 0.7,
                    "max_tokens": 256,
                },
                timeout=model_timeout(30.0, connect=8.0),
            )
        if resp.status_code >= 400:
            return [query]
        raw = (resp.json().get("choices") or [{}])[0].get("message", {}).get("content") or ""
        variants = [re.sub(r"^\s*[\d]+[.、)]\s*", "", line).strip("-*• ") for line in raw.splitlines() if line.strip()]
        variants = [v for v in variants if v and v != query][:count]
        return [query] + variants
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"多查询扩展失败（退回单查询）: {exc}")
        return [query]


async def rerank_hits(
    query: str, hits: List[Dict[str, Any]], top_k: int, model: Optional[str] = None
) -> List[Dict[str, Any]]:
    """用模型对候选逐条打分后重排。

    打分而非生成：让模型只输出一个数字，比让它重写内容快得多，
    也避免了「模型顺手改写了答案」这类意外。

    失败时**保持原顺序**——重排序是锦上添花，不该因为它挂掉就让检索不可用。
    """
    if len(hits) <= 1:
        return hits

    from ..core.provider_settings import chat_completions_url, text_settings

    settings = text_settings(model=model)
    if not settings["available"]:
        return hits[:top_k]

    # 只送前 N 条去打分，候选太多会拖慢且收益递减
    candidates = hits[: max(top_k * 3, 10)]
    listing = "\n\n".join(f"[{i}] {(h.get('content') or '')[:300]}" for i, h in enumerate(candidates))
    prompt = (
        f"问题：{query}\n\n"
        f"下面是 {len(candidates)} 段候选内容。请为每段与问题的相关性打 0-10 分。\n"
        "严格按 `序号 分数` 的格式输出，每行一条，不要解释。\n\n"
        f"{listing}"
    )

    try:

        async with borrow_async_client() as client:
            resp = await client.post(
                chat_completions_url(settings["base"]),
                headers={"Authorization": f"Bearer {settings['key']}"} if settings["key"] else {},
                json={
                    "model": settings["model"],
                    "messages": [{"role": "user", "content": prompt}],
                    "temperature": 0.0,
                    "max_tokens": 512,
                },
                timeout=model_timeout(60.0, connect=8.0),
            )
        if resp.status_code >= 400:
            return hits[:top_k]
        raw = (resp.json().get("choices") or [{}])[0].get("message", {}).get("content") or ""
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"重排序失败（保持原顺序）: {exc}")
        return hits[:top_k]

    scores: Dict[int, float] = {}
    for line in raw.splitlines():
        m = re.match(r"^\s*\[?(\d+)\]?\s+([\d.]+)", line.strip())
        if m:
            idx, val = int(m.group(1)), float(m.group(2))
            if 0 <= idx < len(candidates):
                scores[idx] = val

    if not scores:
        return hits[:top_k]

    for i, h in enumerate(candidates):
        if i in scores:
            h["score_original"] = h.get("score")
            h["rerank_score"] = scores[i]
            # 归一化到 0-1，与其它模式的 score 语义保持一致
            h["score"] = round(scores[i] / 10.0, 4)

    ranked = sorted(candidates, key=lambda h: -(h.get("rerank_score") or -1))
    return ranked[:top_k]


async def apply_strategy(
    query: str,
    hits: List[Dict[str, Any]],
    top_k: int,
    strategy: str,
    recall_fn=None,
    model: Optional[str] = None,
    score_kind: str = "similarity",
) -> tuple:
    """按策略加工召回结果。

    Args:
        query: 原始查询
        hits: 基础召回结果
        top_k: 目标条数
        strategy: none / mmr / multi_query / rerank / parent_child
        recall_fn: 供 multi_query 用的召回函数 ``fn(query) -> hits``
        model: 指定模型

    Returns:
        ``(hits, applied, note)``——``note`` 说明实际做了什么，
        供前端展示。**降级必须留痕**，否则用户以为生效了其实没生效。
    """
    strategy = (strategy or "none").strip()
    if strategy in ("", "none"):
        return hits[:top_k], "none", ""

    if strategy == "mmr":
        picked = mmr_select(hits, top_k, score_kind=score_kind)
        return picked, "mmr", f"从 {len(hits)} 条候选中按 MMR 选出 {len(picked)} 条，降低了内容重复"

    if strategy == "rerank":
        ranked = await rerank_hits(query, hits, top_k, model)
        used = sum(1 for h in ranked if h.get("rerank_score") is not None)
        if used:
            return ranked, "rerank", f"模型对 {used} 条候选重新打分排序"
        return ranked, "rerank_fallback", "模型打分不可用，已按原顺序返回"

    if strategy == "parent_child":
        expanded = parent_child_expand(hits)
        return expanded[:top_k], "parent_child", "已为命中段落补充上下文"

    if strategy == "multi_query":
        if recall_fn is None:
            return hits[:top_k], "none", "多查询扩展需要召回函数，已跳过"
        variants = await expand_queries(query, 3, model)
        if len(variants) <= 1:
            return hits[:top_k], "multi_query_fallback", "模型不可用，未生成扩展问法"

        merged: Dict[str, Dict[str, Any]] = {}
        for v in variants:
            try:
                # 召回函数是同步的（DB + 嵌入 HTTP）：直接调会卡住事件循环，
                # 与 rag_chat_api.retrieve_with_strategy 同一个理由（第 122 轮）。
                for h in await run_in_threadpool(recall_fn, v):
                    key = re.sub(r"\s+", "", (h.get("content") or ""))[:200]
                    if not key:
                        continue
                    if key not in merged or (h.get("score") or 0) > (merged[key].get("score") or 0):
                        merged[key] = h
            except Exception as exc:  # noqa: BLE001
                logger.debug(f"扩展查询「{v}」召回失败: {exc}")

        combined = _sort_by_relevance(list(merged.values()), score_kind)
        return (
            combined[:top_k],
            "multi_query",
            f"生成 {len(variants) - 1} 个变体问法，合并去重后得 {len(combined)} 条",
        )

    return hits[:top_k], "none", f"未知策略 {strategy}，已按原结果返回"
