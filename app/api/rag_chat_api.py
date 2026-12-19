"""RAG 流式问答接口（对应 API 文档「三、问答接口」）。

文档约定的端点：
- POST /chat/stream  —— 流式问答，SSE 输出检索来源与回答分块
- POST /chat/answer   —— 非流式问答（便利接口）

请求体：
{
  "query": "人工智能专业毕业学分要求是什么？",
  "kb_id": 1,
  "options": {"top_k": 6, "strategy": "mmr"}
}

基础召回：优先读本地 Chroma 向量库（若已建索引且可用）；否则从 DB 文档内容构建 BM25
索引，保证没有向量索引时依然可用。``options.strategy`` 在召回结果之上做加工
（见 app/rag/retrieval_strategies.py），实际生效的策略与降级说明随 SSE 的 meta 事件返回。
"""

import json
import re
import time
from typing import Any, Dict, List, Optional

import httpx
from fastapi import APIRouter, HTTPException
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, field_validator

from ..core import BaseException, describe_exception, get_logger, upstream_failure
from ..core.database import DatabaseFactory
from ..core.http_client import borrow_async_client
from ..core.provider_settings import chat_headers, chat_url
from ..monitoring.prometheus import track_rag_query
from ..models import Document

logger = get_logger("rag_chat")

router = APIRouter(prefix="/chat", tags=["RAG 问答"])

# 复用聊天模型的真实模型名解析逻辑与提供商解析（切换 AI_PROVIDER 后自动生效）
from ..core.provider_settings import embed_settings, text_settings
from .chat_api import TIMEOUT, resolve_model

# 「要不要走向量检索」由 embed_settings() **实时**判定，不在这里缓存环境变量。
#
# 这里曾经是 `EMBEDDING_API = os.getenv("COMPANY_EMBED_URL", "")`——模块级、
# 导入时求值一次、且只认 company 前缀。它和 embed_settings() 是同一个语义的
# 两处解析，实测有两种错法：
#   ① 只配了全局 EMBEDDING_URL 时，embed_settings() 报 available=True、
#      base=http://global-embed:9100/v1，而这里取到空串 → 向量检索被
#      **静默跳过**，用户只看到「检索不准」，没有任何报错；
#   ② AI_PROVIDER=public 且两个前缀都配了地址时，embed_settings() 给的是
#      public 的地址，这里给的却是 company 的地址——拿 A 提供商的门禁去
#      决定 B 提供商的检索要不要走。


class RAGOptions(BaseModel):
    """RAG 检索选项。

    第 114 轮 W10：这里原来有 ``search_type`` / ``multi_query`` / ``hyde`` / ``rerank``
    四个旋钮，**链路一个都不读** —— ``_retrieve()`` 只取 ``top_k``，检索方式由
    「索引问题 → 向量 → BM25」三级互斥回退自己决定。真正的加工策略是
    ``retrieve_with_strategy(strategy=...)``，而问答路径没把策略传进去。
    现在四个假旋钮收缩成一个真旋钮 ``strategy``，取值来自唯一真源
    ``app/rag/retrieval_strategies.py::RETRIEVAL_STRATEGIES``，声明与消费同一处。
    """

    top_k: int = Field(6, ge=1, le=30)
    strategy: str = Field("none", description="召回后的加工策略：none/mmr/multi_query/rerank/parent_child")
    # 第 816 轮：前端「检索策略」弹窗有 11 项，原先后端一个都不认（只存 localStorage）。
    # 默认值与前端 KB_STRATEGY_DEFAULT 对齐；都不传时行为与以前完全一致。
    dense_weight: float = Field(0.7, ge=0, le=1)
    sparse_weight: float = Field(0.3, ge=0, le=1)
    fusion_method: str = Field("rrf")
    per_path_k: int = Field(20, ge=1, le=200)
    total_candidate_cap: int = Field(60, ge=1, le=500)
    enable_rerank: bool = False
    rerank_top_n: int = Field(8, ge=1, le=50)
    min_score: float = Field(0.0, ge=0)
    max_context_chars: int = Field(6000, ge=200, le=200000)
    enable_rewrite: bool = False
    enable_multi_query: bool = False
    enable_hyde: bool = False

    @field_validator("strategy")
    @classmethod
    def _known_strategy(cls, value: str) -> str:
        # 延迟导入与 retrieve_with_strategy 同一口径，避免 rag <-> api 的导入环
        from ..rag.retrieval_strategies import RETRIEVAL_STRATEGIES

        if value not in RETRIEVAL_STRATEGIES:
            raise ValueError(f"未知检索策略: {value}（可选: {'、'.join(RETRIEVAL_STRATEGIES)}）")
        return value


class RAGQueryRequest(BaseModel):
    """RAG 问答请求。"""

    query: str = Field(..., description="用户问题")
    # 第 114 轮 W10：删掉了 conversation_id。这两个端点从不读写会话历史
    # （落库的是 /api/chat 一侧），收下不读 = 让调用方以为问进了某个会话。
    kb_id: Optional[int] = Field(None, description="指定知识库；不传则用默认库")
    # 第 792 轮：多知识库问答——给了 kb_ids 就按这几个库一起检索（kb_id 仍兼容）
    kb_ids: Optional[List[int]] = Field(None, description="多知识库；优先于 kb_id")
    model: Optional[str] = Field(None, description="指定文本模型；不传则用全局默认")
    options: RAGOptions = Field(default_factory=RAGOptions)


# ========== 检索 ==========


def _norm_kbs(kb_id: Optional[int] = None, kb_ids: Optional[List[int]] = None):
    """把「单库 / 多库」统一成 id 列表；None 表示全部知识库。"""
    if kb_ids:
        out = []
        for x in kb_ids:
            try:
                out.append(int(x))
            except (TypeError, ValueError):
                continue
        return out or None
    return [int(kb_id)] if kb_id is not None else None


def _kb_corpus(kb_id: Optional[int] = None, kb_ids: Optional[List[int]] = None) -> List[dict]:
    """从 DB 文档内容构建检索语料（含来源文件名）。

    ``kb_id`` / ``kb_ids`` 都为空表示「全部知识库」；给了就只取这些库。
    **软删除的文档一律不进语料** —— 它们已经进了回收站，
    再被引用等于「删了还能出现在成稿里」。
    """
    try:
        with DatabaseFactory.session_scope() as session:
            query = session.query(Document).filter(
                Document.content.isnot(None),
                Document.status.in_(["completed", "processing"]),
                Document.deleted_at.is_(None),
            )
            _ids = _norm_kbs(kb_id, kb_ids)
            if _ids:
                query = query.filter(Document.knowledge_base_id.in_(_ids))
            docs = query.limit(200).all()
    except Exception:
        return []

    corpus = []
    for doc in docs:
        chunks = doc.chunk_count or 0
        content = doc.content or ""
        if chunks > 0 and len(content) > 20:
            corpus.append({"id": f"doc_{doc.id}", "source": doc.file_name, "content": content})
    return corpus


def retrieve_with_mode(query: str, top_k: int = 5, kb_id: Optional[int] = None,
                       fusion: Optional[dict] = None, kb_ids: Optional[List[int]] = None) -> tuple:
    """执行检索，并标明实际使用的检索方式。

    返回 ``(results, mode)``，其中 mode 为 ``"vector"`` 或 ``"bm25"``。

    之所以要区分：两种检索的 score 语义**相反**——向量检索（Chroma）
    返回的是**距离**（越小越相似），BM25 返回的是**相似度**（越大越相似）。
    知识库「检索调试」必须据此正确展示，否则会把最差的结果标成最佳。
    """
    # 索引问题是人工确认过的映射，命中即精准，优先于语义召回
    index_hits = _index_question_hits(query, kb_id, top_k)
    if index_hits:
        return index_hits, "index_question"

    vector_hits = _vector_search(query, top_k, kb_id, kb_ids)
    if vector_hits:
        return vector_hits, "vector"
    return _bm25_search(query, top_k, kb_id, fusion), "bm25"


async def retrieve_with_strategy(
    query: str,
    top_k: int = 5,
    kb_id: Optional[int] = None,
    fusion: Optional[dict] = None,
    strategy: str = "none",
    model: Optional[str] = None,
    kb_ids: Optional[List[int]] = None,
    recall_k: Optional[int] = None,
) -> tuple:
    """带策略加工的检索。

    基础召回仍走 :func:`retrieve_with_mode`（索引问题 → 向量 → BM25），
    策略只在召回结果之上做加工。这样即使策略出问题，最坏情况也是
    「退回未加工的结果」，而不是检索完全失败。

    Returns:
        ``(hits, mode, applied, note)``——``applied`` 是实际生效的策略，
        ``note`` 说明做了什么（含降级原因），供界面展示。
    """
    # 策略需要**比目标条数更多的候选**才有选择余地——
    # 只给 top_k 条的话，MMR 无冗余可去、重排序也无从重排，
    # 策略就成了摆设（这正是第一版的问题）
    if not recall_k:
        recall_k = top_k if (strategy or "none") == "none" else max(top_k * 3, 10)

    # 检索是**同步**的：查索引问题表（DB）、调嵌入接口（阻塞 HTTP）、查 Chroma。
    # 直接在这个 async 函数里调，等于把整条 RAG 链压到事件循环线程上 ——
    # 第 122 轮实测：c16 时 RAG P95 1222ms，而同一时刻只做纯异步的探针
    # 也被拖到同量级。丢进线程池之后循环还能继续接别的请求。
    started = time.perf_counter()
    hits, mode = await run_in_threadpool(retrieve_with_mode, query, recall_k, kb_id, fusion, kb_ids)
    if (strategy or "none") == "none" or not hits:
        result = hits[:top_k]
        track_rag_query(mode, time.perf_counter() - started, len(result))
        return result, mode, "none", ""

    from ..rag.retrieval_strategies import apply_strategy

    def _recall(q: str):
        return retrieve_with_mode(q, recall_k, kb_id, fusion)[0]

    # mode 决定 score 语义：vector 是距离（越小越好），其余是相似度
    score_kind = "distance" if mode == "vector" else "similarity"
    hits, applied, note = await apply_strategy(query, hits, top_k, strategy, _recall, model, score_kind)
    track_rag_query(mode, time.perf_counter() - started, len(hits))
    return hits, mode, applied, note


async def _retrieve(
    query: str, options: RAGOptions, kb_id: Optional[int] = None, model: Optional[str] = None,
    kb_ids: Optional[List[int]] = None,
) -> tuple:
    """执行检索，返回 ``(命中, 召回方式, 生效策略, 策略说明)``。

    第 114 轮 W10：以前这里直接调 ``retrieve_with_mode``，请求里的策略旋钮一个不传；
    现在走 ``retrieve_with_strategy``，``options.strategy`` 真的有对应加工，
    降级也照样返回结果（``applied``/``note`` 会写明降级原因，界面据此展示）。
    """
    # 第 816 轮：把弹窗里的参数真正用上——
    # ① 权重折成 fusion（后端混合检索认 vector/bm25/lexical 三个权重）
    fusion = {
        "vector_weight": float(options.dense_weight),
        "bm25_weight": float(options.sparse_weight),
    }
    # ② 高级能力勾了就换策略（显式 strategy 优先）
    strategy = options.strategy
    if (strategy or "none") == "none":
        if options.enable_rewrite or options.enable_multi_query or options.enable_hyde:
            strategy = "multi_query"
        elif options.enable_rerank:
            strategy = "rerank"
    # ③ 每路召回数 / 候选上限折成 recall_k
    recall_k = min(max(int(options.per_path_k), int(options.top_k)), int(options.total_candidate_cap))
    hits, mode, applied, note = await retrieve_with_strategy(
        query, options.top_k, kb_id, fusion=fusion, strategy=strategy, model=model,
        kb_ids=kb_ids, recall_k=recall_k,
    )
    # ④ 最低分过滤（向量 mode 是距离、越小越好；其余是相似度、越大越好）
    if options.min_score and hits:
        if mode == "vector":
            hits = [h for h in hits if float(h.get("score") or 0) <= float(options.min_score)]
        else:
            hits = [h for h in hits if float(h.get("score") or 0) >= float(options.min_score)]
    return hits, mode, applied, note


def _vector_search(query: str, top_k: int, kb_id: Optional[int] = None,
                   kb_ids: Optional[List[int]] = None) -> List[dict]:
    """尝试从 Chroma 向量库检索，失败/无索引时返回空列表。

    Chroma 的 ``similarity_search_with_score`` 在切块存在重叠时，
    可能返回内容完全一致的多个块（同分同文）。这里按内容前缀去重，
    避免把重复上下文灌进提示词、挤占 token 配额。
    """
    if not embed_settings().get("available"):
        # 降级要留痕：否则「检索不准」永远查不出是向量这一路根本没走
        logger.info("未配置可用的向量模型，跳过向量检索（降级 BM25）")
        return []
    try:
        from ..rag.indexing import get_vectorstore

        _ids = _norm_kbs(kb_id, kb_ids)
        # 多库：Chroma 集合是按库分的，只能逐库查完再合并（距离升序 = 越靠前越相似）
        if _ids and len(_ids) > 1:
            merged: List[dict] = []
            for _kid in _ids:
                merged.extend(_vector_search(query, top_k, _kid))
            merged.sort(key=lambda r: r.get("score", 0))
            return merged[:top_k]
        vs = get_vectorstore(_ids[0] if _ids else kb_id)
        # 多取一些再做去重，保证去重后仍能达到期望条数
        hits = vs.similarity_search_with_score(query, k=max(top_k * 3, top_k + 5))
        results = []
        seen: set = set()
        for doc, score in hits:
            content = doc.page_content or ""
            key = re.sub(r"\s+", "", content)[:200]
            if not key or key in seen:
                continue
            seen.add(key)
            meta = doc.metadata or {}
            source = meta.get("source_file") or meta.get("file_path") or doc.metadata.get("drug_id", "")
            results.append(
                {
                    "content": content,
                    "source": str(source)[-60:],
                    # 第 828 轮：父子分块时把父块内容一起带出，供组装上下文用
                    "parent": meta.get("parent_content") or "",
                    "score": round(float(score), 4),
                    "breakdown": {
                        "vector_distance": round(float(score), 4),
                        "mode": "vector",
                        # 向量检索返回的是距离，越小越相似——这点必须写明，
                        # 否则很容易把它当成「分数越高越好」而读反
                        "explain": f"向量距离 {float(score):.4f}（越小越相似）",
                    },
                }
            )
            if len(results) >= top_k:
                break
        return results
    except Exception as e:
        # 维度不符是「换过向量模型」的典型症状，且会一直失败下去——
        # 静默降级到 BM25 会让用户以为只是「没检索到」，所以这里显式告警。
        msg = str(e)
        if "dimension" in msg.lower():
            logger.warning(
                f"向量检索失败：库内向量维度与当前模型不符，已降级 BM25。"
                f"请在知识库页面确认向量模型，或清空文档后重新入库。原始错误: {msg}"
            )
        else:
            logger.debug(f"向量检索不可用，降级 BM25: {e}")
        return []


def _bm25_search(
    query: str,
    top_k: int,
    kb_id: Optional[int] = None,
    fusion: Optional[dict] = None,
) -> List[dict]:
    """基于 DB 语料的混合检索（BM25 + 词重叠），保证无向量环境仍可用。

    返回结果带 **分数拆解**：只给一个最终分，用户看不出「为什么这条排第一」，
    调权重时也就无从下手。
    """
    from ..retrieval.advanced_retriever import HybridRetriever

    corpus = _kb_corpus(kb_id)
    if not corpus:
        return []

    fusion = fusion or {}
    weights = {
        "vector": float(fusion.get("vector_weight", 0.6)),
        "bm25": float(fusion.get("bm25_weight", 0.3)),
        "lexical": float(fusion.get("lexical_weight", 0.1)),
    }
    retriever = HybridRetriever(
        vector_weight=weights["vector"],
        bm25_weight=weights["bm25"],
        lexical_weight=weights["lexical"],
    )
    retriever.build_index([(c["id"], c["content"]) for c in corpus])

    results = retriever.search(query, top_k=top_k)
    out = []
    id_idx = {c["id"]: c for c in corpus}
    for r in results:
        src = id_idx.get(r.source, {}).get("source", "")
        meta = r.metadata or {}
        out.append(
            {
                "content": r.content,
                "source": src,
                "score": round(r.score, 4),
                "breakdown": {
                    "vector": round(float(meta.get("vector_score", 0)), 4),
                    "bm25": round(float(meta.get("bm25_score", 0)), 4),
                    "lexical": round(float(meta.get("lexical_score", 0)), 4),
                    "weights": weights,
                    "mode": "hybrid",
                    "explain": _explain_score(meta, weights),
                },
            }
        )
    return out


def _explain_score(meta: dict, weights: dict) -> str:
    """把加权过程写成一行可读的算式。"""
    parts = []
    for key, label in (("vector_score", "向量"), ("bm25_score", "BM25"), ("lexical_score", "词汇")):
        value = float(meta.get(key, 0) or 0)
        weight = weights.get({"vector_score": "vector", "bm25_score": "bm25", "lexical_score": "lexical"}[key], 0)
        if value > 0:
            parts.append(f"{label} {value:.3f}×{weight:g}")
    return " + ".join(parts) if parts else "无有效信号"


# ========== 索引问题匹配 ==========


def _normalize_question(text: str) -> str:
    """归一化问题文本，用于匹配。

    去掉空白与常见标点、统一小写——用户问「服务端口是多少？」和
    「服务端口是多少」应该视为同一个问题。
    """
    text = (text or "").lower()
    text = re.sub(r'[\s，。？！、；：,.\?!;:（）()\[\]【】"\'“”‘’]+', "", text)
    return text


def _index_question_hits(query: str, kb_id: Optional[int], top_k: int) -> List[dict]:
    """匹配索引问题，命中后返回**绑定的 chunk 内容**。

    两路匹配，向量优先：

    1. **语义匹配**（向量）——索引问题创建时已向量化，这里用余弦相似度找
       「意思最接近」的问题。用户问「端口是多少」与索引问题「服务监听哪个端口」
       字面不同但语义一致，只有向量能匹配上。
    2. **字面匹配**（兜底）——向量不可用时（模型未配置、集合为空）退回
       精确/包含/2-gram 重叠，保证功能不至于完全失效。

    命中后取回该问题绑定的段落内容作为答案。多绑定时按绑定顺序取第一条，
    其余作为候选来源一并返回，便于追溯。
    """
    from ..models import KBIndexQuestion, KBIndexQuestionLink

    # ---- 取候选索引问题 ----
    try:
        with DatabaseFactory.session_scope() as session:
            rows = session.query(KBIndexQuestion).filter(KBIndexQuestion.enabled == 1).all()
            candidates = [
                {
                    "id": r.id,
                    "kb_id": r.knowledge_base_id,
                    "question": r.question or "",
                    "answer": r.answer or "",
                }
                for r in rows
            ]
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"读取索引问题失败（跳过该路召回）: {exc}")
        return []

    if not candidates:
        return []

    norm_query = _normalize_question(query)
    if not norm_query:
        return []

    # 知识库归属：空值视为默认库，跨库不匹配
    def _in_scope(item) -> bool:
        return not (kb_id and item["kb_id"] and item["kb_id"] != kb_id)

    scoped = [c for c in candidates if _in_scope(c)]
    if not scoped:
        return []

    by_id = {c["id"]: c for c in scoped}

    # ---- 第一路：向量语义匹配 ----
    scored: List[tuple] = []
    try:
        from ..rag.index_question_store import search_questions

        for hit in search_questions(query, kb_id, top_k * 2):
            item = by_id.get(hit["question_id"])
            if item is None:
                continue
            score = hit["score"]
            # 余弦相似度低于 0.5 视为不相关——宁可回落文档检索，
            # 也不要拿一个勉强像的问题去回答
            if score < 0.5:
                continue
            scored.append((score, "semantic", item, hit.get("distance")))
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"索引问题向量检索不可用，改走字面匹配: {exc}")

    # ---- 第二路：字面匹配兜底 ----
    if not scored:
        for item in scoped:
            norm_q = _normalize_question(item["question"])
            if not norm_q:
                continue
            if norm_q == norm_query:
                scored.append((1.0, "exact", item, None))
            elif norm_q in norm_query or norm_query in norm_q:
                scored.append((0.9, "contains", item, None))
            else:
                q_grams = {norm_query[i : i + 2] for i in range(max(len(norm_query) - 1, 1))}
                c_grams = {norm_q[i : i + 2] for i in range(max(len(norm_q) - 1, 1))}
                overlap = len(q_grams & c_grams) / len(q_grams) if q_grams else 0
                if overlap >= 0.5:
                    scored.append((round(overlap * 0.8, 4), "similar", item, None))

    if not scored:
        return []

    scored.sort(key=lambda x: -x[0])

    # ---- 取回绑定内容 ----
    hits = []
    matched_ids = []
    try:
        with DatabaseFactory.session_scope() as session:
            for score, kind, item, distance in scored[:top_k]:
                links = (
                    session.query(KBIndexQuestionLink)
                    .filter(KBIndexQuestionLink.question_id == item["id"])
                    .order_by(KBIndexQuestionLink.id.asc())
                    .all()
                )
                # 有绑定就用绑定段落的内容，否则用问题自带的答案
                content = item["answer"]
                sources = []
                if links:
                    from ..models import Document

                    doc_ids = [l.document_id for l in links]
                    names = {}
                    for d in session.query(Document).filter(Document.id.in_(doc_ids)).all():
                        names[d.id] = d.file_name
                    sources = [
                        {
                            "document_id": l.document_id,
                            "document_name": names.get(l.document_id, f"文档 #{l.document_id}"),
                            "chunk_index": l.chunk_index,
                        }
                        for l in links
                    ]
                    # 绑定了段落但没有手写答案时，用首个绑定段落的内容
                    if not (content or "").strip() and links:
                        content = _chunk_content(links[0].document_id, links[0].chunk_index)

                hits.append(
                    {
                        "content": content,
                        "source": f"索引问题：{item['question'][:40]}",
                        "score": round(score, 4),
                        "hit_type": "index_question",
                        "breakdown": {
                            "mode": "index_question",
                            "match": kind,
                            "distance": distance,
                            "bindings": len(sources),
                            "explain": {
                                "semantic": f"语义相似度 {score:.3f}（余弦）",
                                "exact": "与索引问题完全一致（人工确认的映射）",
                                "contains": "与索引问题部分重合",
                                "similar": "与索引问题用词接近",
                            }.get(kind, ""),
                        },
                        "bound_sources": sources,
                    }
                )
                matched_ids.append(item["id"])

            # 累计命中次数，便于识别高频问题
            if matched_ids:
                for qid in matched_ids:
                    row = session.query(KBIndexQuestion).filter(KBIndexQuestion.id == qid).first()
                    if row:
                        row.hit_count = (row.hit_count or 0) + 1
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"取回索引问题绑定失败: {exc}")
        return []

    return hits


def _chunk_content(document_id: int, chunk_index: Optional[int]) -> str:
    """取绑定段落的内容，供命中时直接返回。"""
    try:
        from ..api.knowledge_base_api import _document_chunks_for_bind

        chunks = _document_chunks_for_bind(document_id)
        if not chunks:
            return ""
        if chunk_index is None:
            return "\n\n".join(c["content"] for c in chunks[:10])
        if 0 <= chunk_index < len(chunks):
            return chunks[chunk_index]["content"]
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"读取绑定段落失败: {exc}")
    return ""


# ========== 流式应答 ==========


def _system_prompt(contexts: List[dict]) -> str:
    """构造系统提示词，注入检索上下文与来源。"""
    if not contexts:
        return "你是一个专业的智能问答助手，请如实、简洁地回答用户问题。如果不知道答案，请明确说明。"
    # 第 828 轮：父子分块的命中块带 parent（父块完整段落），有就优先用它补上下文
    def _body(c: dict) -> str:
        return str(c.get("parent") or c.get("content") or "")[:1800]

    ctx_text = "\n\n".join(f"[来源 {i + 1}] {_body(c)}" for i, c in enumerate(contexts))
    sources = "、".join({c["source"] for c in contexts if c["source"]}) or "知识库"
    return (
        "你是 AIHUB 智能问答助手。请严格依据以下知识库上下文回答用户问题；"
        "如果上下文不足以完全回答，请基于上下文作答并说明。回答时保持准确、条理清晰。\n\n"
        f"【知识库上下文】\n{ctx_text}\n\n"
        f"【本次检索来源】{sources}\n"
        "回答完毕请换行给出：※来源：<文件名>"
    )


def _json(obj) -> str:
    return json.dumps(obj, ensure_ascii=False)


@router.post("/stream")
async def rag_stream(req: RAGQueryRequest):
    """流式 RAG 问答，SSE 输出：检索来源事件 + 回答分块 + 完成标记。"""
    if not req.query.strip():
        raise HTTPException(status_code=400, detail="query 不能为空")

    applied_strategy, strategy_note, retrieval_mode = "none", "", ""
    try:
        contexts, retrieval_mode, applied_strategy, strategy_note = await _retrieve(
            req.query, req.options, req.kb_id, req.model, req.kb_ids
            )
    except Exception as e:
        logger.error(f"检索失败: {e}")
        contexts = []

    settings = text_settings(model=req.model)
    if not settings["available"]:
        raise HTTPException(
            status_code=400,
            detail=f"提供商 {settings['provider']} 未完整配置，请在 .env 中补齐 URL/KEY 后重试",
        )
    model = resolve_model()
    headers = chat_headers(settings)
    messages = [
        {"role": "system", "content": _system_prompt(contexts)},
        {"role": "user", "content": req.query},
    ]
    payload = {
        "model": model,
        "messages": messages,
        "temperature": 0.4,
        "max_tokens": 2048,
        "stream": True,
    }

    async def event_gen():
        yield f"data: {_json({'type': 'meta', 'model': model, 'retrieval_mode': retrieval_mode, 'strategy': applied_strategy, 'strategy_note': strategy_note, 'sources': [c.get('source') for c in contexts[:6]]})}\n\n"
        # 检索来源事件
        if contexts:
            yield f"data: {_json({'type': 'retrieval', 'count': len(contexts), 'sources': contexts[:6]})}\n\n"

        try:
            started = time.time()
            async with borrow_async_client() as client:
                async with client.stream(
                    "POST",
                    chat_url(settings),
                    json=payload,
                    headers=headers,
                    timeout=TIMEOUT,
                ) as resp:
                    if resp.status_code != 200:
                        body = await resp.aread()
                        yield f"data: {_json({'type': 'error', 'detail': body[:400].decode(errors='ignore')})}\n\n"
                        return
                    async for line in resp.aiter_lines():
                        if not line or not line.startswith("data:"):
                            continue
                        chunk = line[len("data:") :].strip()
                        if chunk == "[DONE]":
                            break
                        yield f"data: {chunk}\n\n"
            yield f"data: {_json({'type': 'done', 'time_ms': int((time.time() - started) * 1000)})}\n\n"
        except Exception as e:
            yield f"data: {_json({'type': 'error', 'detail': str(e)})}\n\n"
        finally:
            yield "data: [DONE]\n\n"

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/answer")
async def rag_answer(req: RAGQueryRequest):
    """非流式 RAG 问答，返回完整回答与检索来源。"""
    if not req.query.strip():
        raise HTTPException(status_code=400, detail="query 不能为空")

    applied_strategy, strategy_note, retrieval_mode = "none", "", ""
    try:
        contexts, retrieval_mode, applied_strategy, strategy_note = await _retrieve(
            req.query, req.options, req.kb_id, req.model, req.kb_ids
            )
    except Exception:
        contexts = []

    settings = text_settings(model=req.model)
    if not settings["available"]:
        raise HTTPException(
            status_code=400,
            detail=f"提供商 {settings['provider']} 未完整配置，请在 .env 中补齐 URL/KEY 后重试",
        )
    model = resolve_model()
    headers = chat_headers(settings)
    messages = [
        {"role": "system", "content": _system_prompt(contexts)},
        {"role": "user", "content": req.query},
    ]
    payload = {
        k: v
        for k, v in {
            "model": model,
            "messages": messages,
            "temperature": 0.4,
            "max_tokens": 2048,
            "stream": False,
        }.items()
    }
    # 第 806 轮：模型参数表（温度/max_tokens…）覆盖上面的写死值
    _params = (settings or {}).get("params") or {}
    if isinstance(_params, dict):
        for _k, _v in _params.items():
            if str(_k or "").strip() and _v is not None and _v != "":
                payload[str(_k).strip()] = _v

    try:
        async with borrow_async_client() as client:
            resp = await client.post(
                chat_url(settings), json=payload, headers=headers, timeout=TIMEOUT
            )
        resp.raise_for_status()
        data = resp.json()
        content = data["choices"][0]["message"]["content"]
        return {
            "status": "success",
            "data": {
                "answer": content,
                "model": model,
                "sources": [c.get("source") for c in contexts[:6]],
                "retrieval_count": len(contexts),
                "retrieval_mode": retrieval_mode,
                "strategy": applied_strategy,
                "strategy_note": strategy_note,
                "usage": data.get("usage", {}),
            },
        }
    except httpx.HTTPStatusError as e:
        raise HTTPException(
            status_code=502,
            detail=upstream_failure(e.response.status_code, e.response.text),
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=describe_exception(e))
