"""RAG 子包：索引、检索策略与表格抽取。

第 115 轮删掉了这里的 ``RAGEngine``（连同 ``Document`` / ``Chunk`` 两个同名数据类）：
它把「子串包含」称作关键词检索、把「三级回退」称作混合检索，自称的功能没有一项在
生产链路上跑过 —— 真正服务问答的是 ``app/api/rag_chat_api.py`` 的
``retrieve_with_strategy()``，索引走 ``app/rag/indexing.py``。
留着它只会让新人把 ``app/rag/`` 当成入口照抄（``docs/代码审计.md`` W8）。
"""
