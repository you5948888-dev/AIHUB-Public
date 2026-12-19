"""索引问题的独立向量集合。

**为什么与文档 chunk 分开存**

两者语义不同：
- 文档 chunk 集合用于「给定问题，找相关段落」——检索的是**内容**
- 索引问题集合用于「给定用户问法，找是否已有确认过的答案」——检索的是**意图**

混在一个集合里，索引问题会污染文档检索结果，反之亦然。

**距离度量用 COSINE**：文本向量的模长受长度影响，余弦只看向量方向，
对「同一意思、不同长度」的问法更稳。

**关于底层存储**：当前用项目既有的 Chroma（与文档向量同一持久化目录，
但**不同 collection**）。若要换成 Milvus，只需替换本模块的实现——
调用方只依赖 ``add / remove / search`` 三个方法。
"""

from typing import Any, Dict, List, Optional

from ..core import get_logger

logger = get_logger("rag.index_question_store")

# 索引问题专用集合名。刻意不叫 "aihub"，与文档集合区分开
COLLECTION_NAME = "index_questions"


class IndexQuestionVectorStore:
    """索引问题的向量存储。

    每个索引问题存一条向量，metadata 带 question_id 与知识库归属，
    检索命中后据此取回绑定的 chunk。
    """

    def __init__(self, kb_id: Optional[int] = None) -> None:
        self.kb_id = kb_id

    def _collection_name(self) -> str:
        """按知识库分集合。

        与文档集合同样的隔离思路：不同知识库可能用不同向量模型，
        维度不同无法共用一个集合。
        """
        from ..models import DEFAULT_KB_ID

        if not self.kb_id or self.kb_id == DEFAULT_KB_ID:
            return COLLECTION_NAME
        return f"{COLLECTION_NAME}_kb_{self.kb_id}"

    def _store(self):
        """构造 Chroma 实例（cosine 距离）。

        连接方式与文档向量共用一处解析（第 133 轮）：本地是目录，HTTP 是
        共享客户端。索引问题若继续只写本地目录，多副本下会出现
        「文档检索得到、索引问题检索不到」的半套数据。
        """
        from langchain_chroma import Chroma

        from ..core.vectorstore_settings import vectorstore_target
        from .indexing import chroma_connection, ensure_directories, get_embedding_model

        ensure_directories()
        return Chroma(
            **chroma_connection(vectorstore_target()),
            embedding_function=get_embedding_model(self.kb_id),
            collection_name=self._collection_name(),
            collection_metadata={"hnsw:space": "cosine"},  # 余弦距离
        )

    def add(self, question_id: int, text: str, kb_id: Optional[int] = None) -> bool:
        """写入（或覆盖）一个索引问题的向量。

        先删后加：同一个 question_id 改了文本时，旧向量必须清掉，
        否则会残留一个永远匹配不上的「幽灵问题」。
        """
        from langchain_core.documents import Document as LCDocument

        content = (text or "").strip()
        if not content:
            return False

        try:
            self.remove(question_id)
            store = self._store()
            store.add_documents(
                [
                    LCDocument(
                        page_content=content,
                        metadata={
                            "question_id": question_id,
                            "kb_id": kb_id if kb_id is not None else (self.kb_id or 0),
                            "doc_type": "index_question",
                        },
                    )
                ]
            )
            return True
        except Exception as exc:  # noqa: BLE001
            # 向量化失败不该阻断索引问题的创建——字面匹配仍可用
            logger.warning(f"索引问题向量化失败（id={question_id}，将回退字面匹配）: {exc}")
            return False

    def remove(self, question_id: int) -> bool:
        """删除某个索引问题的向量。"""
        try:
            store = self._store()
            store.delete(where={"question_id": question_id})
            return True
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"删除索引问题向量失败（可能本就不存在）: {exc}")
            return False

    def search(self, query: str, top_k: int = 5) -> List[Dict[str, Any]]:
        """按语义相似度检索索引问题。

        Returns:
            ``[{"question_id": int, "score": float, "distance": float, "question": str}]``

        ``score`` 已转成「越大越相似」，调用方不必关心底层是距离还是相似度——
        这个转换只该在一处做，否则迟早有人读反。
        """
        text = (query or "").strip()
        if not text:
            return []

        try:
            store = self._store()
            hits = store.similarity_search_with_score(text, k=max(top_k, 1))
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"索引问题向量检索失败（回退字面匹配）: {exc}")
            return []

        out = []
        for doc, distance in hits:
            meta = doc.metadata or {}
            qid = meta.get("question_id")
            if qid is None:
                continue
            dist = float(distance)
            out.append(
                {
                    "question_id": int(qid),
                    "question": doc.page_content or "",
                    "distance": round(dist, 4),
                    # cosine 距离 ∈ [0,2]，转成相似度 ∈ [0,1]
                    "score": round(max(0.0, 1.0 - dist), 4),
                }
            )
        return out

    def count(self) -> int:
        """当前集合里的向量条数。"""
        try:
            return self._store()._collection.count()
        except Exception:  # noqa: BLE001
            return 0


def sync_question(question_id: int, text: str, kb_id: Optional[int] = None) -> bool:
    """便捷函数：把索引问题同步进向量集合。"""
    return IndexQuestionVectorStore(kb_id).add(question_id, text, kb_id)


def remove_question(question_id: int, kb_id: Optional[int] = None) -> bool:
    """便捷函数：从向量集合移除索引问题。"""
    return IndexQuestionVectorStore(kb_id).remove(question_id)


def search_questions(query: str, kb_id: Optional[int] = None, top_k: int = 5) -> List[Dict[str, Any]]:
    """便捷函数：按语义检索索引问题。"""
    return IndexQuestionVectorStore(kb_id).search(query, top_k)
