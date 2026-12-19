"""检索优化模块。

只保留**生产链路在用**的一份实现：``advanced_retriever`` 里的
``HybridRetriever`` / ``BM25Retriever`` / ``RetrievalResult``。

第 115 轮删掉了同目录里的四份骨架实现：

* ``context_compression.py`` —— 与 ``advanced_retriever`` 同名的简版（``Simple*`` 别名），
  行为不同、名字相近，改错文件就会改到没人跑的那一份（W21）；
* ``retrieval_cache.py`` / ``retrieval_timing.py`` —— 检索缓存与计时，没人调用；
* ``vector_store.py`` —— 第二套向量库抽象，真实后端只有 Chroma
  （``app/rag/indexing.py``），Milvus 只存在于 compose 服务端。

第 118 轮又删掉了 ``advanced_retriever`` 里的 ``QueryRewriter`` /
``ContextCompressor`` 及三个便捷函数：类与函数都只被测试引用，
生产检索（``api/rag_chat_api.py`` 自建 ``HybridRetriever``）从未调用。
"""

from .advanced_retriever import BM25Retriever, HybridRetriever, RetrievalResult

__all__ = [
    "BM25Retriever",
    "HybridRetriever",
    "RetrievalResult",
]
