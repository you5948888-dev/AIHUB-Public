"""高级检索模块。

实现生产链路在用的三种检索：
- 向量检索
- BM25检索
- 混合检索（含多路分数归一化）

第 118 轮删掉了零消费的 ``QueryRewriter`` / ``ContextCompressor`` 与
``rewrite_query`` / ``compress_context`` / ``create_hybrid_retriever``：
它们只被测试钉着，问答与检索调试走的都是 ``HybridRetriever.search()``。
"""

import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any, Dict, List, Tuple

from ..core import get_logger

logger = get_logger(__name__)


@dataclass
class RetrievalResult:
    """检索结果。"""

    content: str
    score: float
    source: str = ""
    metadata: Dict[str, Any] = None

    def __post_init__(self):
        if self.metadata is None:
            self.metadata = {}


class BM25Retriever:
    """BM25检索器。

    实现经典的BM25算法，支持中文分词。
    """

    def __init__(self, k1: float = 1.5, b: float = 0.75):
        """初始化BM25检索器。

        Args:
            k1: 词频饱和参数
            b: 文档长度归一化参数
        """
        self.k1 = k1
        self.b = b
        self.logger = get_logger("retrieval.bm25")

        # 索引数据
        self.documents: List[str] = []
        self.doc_ids: List[str] = []
        self.tokenized_docs: List[List[str]] = []
        self.doc_freqs: List[Counter] = []
        self.idf: Dict[str, float] = {}
        self.avgdl: float = 0
        self.doc_count: int = 0

    def build_index(self, documents: List[Tuple[str, str]]) -> None:
        """构建索引。

        Args:
            documents: [(doc_id, content), ...] 文档列表
        """
        self.logger.info(f"构建BM25索引: {len(documents)} 个文档")

        self.documents = [d[1] for d in documents]
        self.doc_ids = [d[0] for d in documents]
        self.doc_count = len(documents)

        # 分词
        self.tokenized_docs = [self._tokenize(doc) for doc in self.documents]

        # 计算文档频率
        self.doc_freqs = [Counter(tokens) for tokens in self.tokenized_docs]

        # 计算平均文档长度
        total_len = sum(len(tokens) for tokens in self.tokenized_docs)
        self.avgdl = total_len / self.doc_count if self.doc_count > 0 else 0

        # 计算IDF
        self._calculate_idf()

        self.logger.info(f"索引构建完成: {len(self.idf)} 个唯一词项")

    def search(self, query: str, top_k: int = 10) -> List[RetrievalResult]:
        """检索。

        Args:
            query: 查询文本
            top_k: 返回数量

        Returns:
            检索结果列表
        """
        if not self.tokenized_docs:
            return []

        query_tokens = self._tokenize(query)

        # 计算每个文档的BM25分数
        scores = []
        for i, doc_tokens in enumerate(self.tokenized_docs):
            score = self._calculate_bm25_score(query_tokens, doc_tokens, i)
            scores.append((score, i))

        # 排序并返回top_k
        scores.sort(reverse=True)

        results = []
        for score, idx in scores[:top_k]:
            if score > 0:
                results.append(
                    RetrievalResult(
                        content=self.documents[idx],
                        score=score,
                        source=self.doc_ids[idx],
                        metadata={"bm25_score": score},
                    )
                )

        return results

    def _tokenize(self, text: str) -> List[str]:
        """中文分词。

        使用简单规则分词：2-gram + 单字
        """
        text = text.lower()
        text = re.sub(r"[^\w\u4e00-\u9fff]+", " ", text)

        # 提取中文词
        chinese_runs = re.findall(r"[\u4e00-\u9fff]+", text)

        tokens = []
        for run in chinese_runs:
            # 2-gram
            for i in range(len(run) - 1):
                tokens.append(run[i : i + 2])
            # 3-gram（补充更长的词组，提升中文匹配精度）
            for i in range(len(run) - 2):
                tokens.append(run[i : i + 3])
            # 单字
            tokens.extend(list(run))

        # 提取英文词
        english_words = re.findall(r"[a-z]+", text)
        tokens.extend(english_words)

        return tokens

    def _calculate_idf(self) -> None:
        """计算IDF。"""
        df = Counter()
        for doc_tokens in self.tokenized_docs:
            unique_tokens = set(doc_tokens)
            for token in unique_tokens:
                df[token] += 1

        for token, freq in df.items():
            # IDF公式：log((N - n + 0.5) / (n + 0.5) + 1)
            self.idf[token] = math.log((self.doc_count - freq + 0.5) / (freq + 0.5) + 1)

    def _calculate_bm25_score(self, query_tokens: List[str], doc_tokens: List[str], doc_idx: int) -> float:
        """计算BM25分数。"""
        doc_len = len(doc_tokens)
        doc_freq = self.doc_freqs[doc_idx]

        score = 0.0
        for token in query_tokens:
            if token not in doc_freq:
                continue

            tf = doc_freq[token]
            idf = self.idf.get(token, 0)

            # BM25公式
            tf_norm = (tf * (self.k1 + 1)) / (tf + self.k1 * (1 - self.b + self.b * doc_len / self.avgdl))

            score += idf * tf_norm

        return score


class HybridRetriever:
    """混合检索器。

    融合向量检索和BM25检索的结果。
    """

    def __init__(
        self,
        vector_weight: float = 0.6,
        bm25_weight: float = 0.3,
        lexical_weight: float = 0.1,
    ):
        """初始化混合检索器。

        Args:
            vector_weight: 向量检索权重
            bm25_weight: BM25检索权重
            lexical_weight: 词汇匹配权重
        """
        self.vector_weight = vector_weight
        self.bm25_weight = bm25_weight
        self.lexical_weight = lexical_weight
        self.bm25 = BM25Retriever()
        self.logger = get_logger("retrieval.hybrid")

    def build_index(self, documents: List[Tuple[str, str]]) -> None:
        """构建索引。"""
        self.bm25.build_index(documents)

    def search(
        self,
        query: str,
        vector_results: List[RetrievalResult] = None,
        top_k: int = 10,
    ) -> List[RetrievalResult]:
        """混合检索。

        Args:
            query: 查询文本
            vector_results: 向量检索结果
            top_k: 返回数量

        Returns:
            混合检索结果
        """
        # BM25检索
        bm25_results = self.bm25.search(query, top_k * 2)

        # 合并结果
        all_docs = {}

        # 添加向量检索结果
        if vector_results:
            for result in vector_results:
                doc_id = result.source
                if doc_id not in all_docs:
                    all_docs[doc_id] = {
                        "content": result.content,
                        "vector_score": result.score,
                        "bm25_score": 0,
                        "lexical_score": 0,
                        "source": doc_id,
                    }

        # 添加BM25检索结果
        for result in bm25_results:
            doc_id = result.source
            if doc_id not in all_docs:
                all_docs[doc_id] = {
                    "content": result.content,
                    "vector_score": 0,
                    "bm25_score": result.score,
                    "lexical_score": 0,
                    "source": doc_id,
                }
            else:
                all_docs[doc_id]["bm25_score"] = result.score

        # 计算词汇匹配分数
        query_tokens = set(self.bm25._tokenize(query))
        for doc_id, doc_info in all_docs.items():
            doc_tokens = set(self.bm25._tokenize(doc_info["content"][:200]))
            if query_tokens and doc_tokens:
                overlap = len(query_tokens & doc_tokens) / len(query_tokens)
                doc_info["lexical_score"] = overlap

        # 归一化分数
        self._normalize_scores(all_docs)

        # 计算最终分数
        results = []
        for doc_id, doc_info in all_docs.items():
            final_score = (
                self.vector_weight * doc_info["vector_score"]
                + self.bm25_weight * doc_info["bm25_score"]
                + self.lexical_weight * doc_info["lexical_score"]
            )

            results.append(
                RetrievalResult(
                    content=doc_info["content"],
                    score=final_score,
                    source=doc_id,
                    metadata={
                        "vector_score": doc_info["vector_score"],
                        "bm25_score": doc_info["bm25_score"],
                        "lexical_score": doc_info["lexical_score"],
                    },
                )
            )

        # 排序
        results.sort(key=lambda x: x.score, reverse=True)

        return results[:top_k]

    def _normalize_scores(self, all_docs: Dict) -> None:
        """归一化分数到 0-1 范围。

        注意只有一个有效值的情况：此时 min == max，min-max 归一化会把它算成 0，
        于是**唯一相关的那条结果**分数归零、排序失真。
        这种「单点」场景应视为该维度的最强信号，置 1.0。
        """
        for score_key in ["vector_score", "bm25_score"]:
            scores = [d[score_key] for d in all_docs.values() if d[score_key] > 0]
            if not scores:
                continue

            max_score = max(scores)
            min_score = min(scores)

            if max_score == min_score:
                for doc_info in all_docs.values():
                    if doc_info[score_key] > 0:
                        doc_info[score_key] = 1.0
                continue

            range_score = max_score - min_score
            for doc_info in all_docs.values():
                if doc_info[score_key] > 0:
                    doc_info[score_key] = (doc_info[score_key] - min_score) / range_score
