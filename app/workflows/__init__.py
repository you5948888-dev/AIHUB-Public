"""工作流引擎模块。

只暴露**生产链路在用**的那一个引擎：``app/api/workflow_api.py`` 走
``LangGraphEngine``（第 115 轮删掉了同目录里另外三套骨架实现 ——
``engine.py`` / ``nodes.py`` / ``scheduler.py`` 与画布序列化 ``canvas.py``，
它们从 ``app.main`` 走 import 图一步都到不了，却让整个包看起来有四套引擎）。
"""

from .langgraph_engine import LangGraphEngine, get_langgraph_engine

__all__ = [
    "LangGraphEngine",
    "get_langgraph_engine",
]
