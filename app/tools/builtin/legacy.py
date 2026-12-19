"""内置工具模块。

提供常用的内置工具：
- 检索工具
- 知识库查询工具
- 学分计算工具
"""

from typing import Any, Dict, List

from ...core import get_config, get_logger
from ...core.database import DatabaseFactory
from ..base import BaseTool, ToolParameter, register_tool

logger = get_logger(__name__)


class KnowledgeSearchTool(BaseTool):
    """知识库检索工具。"""

    name = "search_knowledge_base"
    description = (
        "在知识库中检索相关信息，用于回答用户问题。"
        "不传 kb_id 时向量召回只看默认知识库（BM25 降级覆盖全部文档）；"
        "要检索指定知识库就传它的 kb_id"
    )

    def get_parameters(self) -> List[ToolParameter]:
        return [
            ToolParameter(name="query", type="string", description="检索关键词或问题", required=True),
            ToolParameter(name="top_k", type="integer", description="返回结果数量，默认6", required=False),
            ToolParameter(name="kb_id", type="integer", description="指定知识库；不传则用默认库", required=False),
        ]

    def execute(self, **kwargs) -> str:
        """执行检索。

        第 115 轮 W26：这里原先调 ``QAService.answer_question()`` 并取回
        ``result["answer"]``，而那个 answer 是 ``QAAgent.process()`` 的占位串
        「正在处理问题: …」—— 工具把占位符当检索结果交给了大模型，
        模型再照着它作答，等于整条链在编造「检索到过」。
        现在与智能体侧同一个入口（``retrieve_with_mode``，见
        ``app/agents/runner.py::_retrieve``），检索不到就如实说检索不到。
        """
        query = (kwargs.get("query") or "").strip()
        if not query:
            return "检索失败: query 不能为空"
        try:
            top_k = max(1, min(int(kwargs.get("top_k") or 6), 30))
        except (TypeError, ValueError):
            return f"检索失败: top_k 不是整数（{kwargs.get('top_k')!r}）"
        raw_kb = kwargs.get("kb_id")
        try:
            kb_id = None if raw_kb in (None, "") else int(raw_kb)
        except (TypeError, ValueError):
            return f"检索失败: kb_id 不是整数（{raw_kb!r}）"

        try:
            from ...api.rag_chat_api import retrieve_with_mode

            hits, mode = retrieve_with_mode(query, top_k, kb_id)
        except Exception as e:
            logger.error(f"知识库检索失败: {e}")
            return f"检索失败: {str(e)}"

        parts = []
        for i, hit in enumerate(hits or [], 1):
            text = (hit.get("content") or hit.get("text") or "").strip()
            if not text:
                continue
            source = hit.get("source") or "未知来源"
            parts.append(f"[{i}] 来源：{source}\n{text}")
        if not parts:
            # 空手而回必须说空手：返回空串会让大模型以为「没有这段」而不是「没检索到」，
            # 前者它会自己编，后者它会告诉用户没资料。
            return f"知识库中没有检索到与「{query}」相关的内容（检索方式：{mode}）"
        return f"（检索方式：{mode}，{len(parts)} 条）\n\n" + "\n\n".join(parts)


class MajorInfoTool(BaseTool):
    """专业信息查询工具。"""

    name = "get_major_info"
    description = "获取专业详细信息，包括培养方案、学分要求等"

    # 专业信息缓存
    MAJOR_INFO = {
        "人工智能": {
            "学院": "计算机学院",
            "学制": "4年",
            "最低学分": 160,
            "主要课程": ["机器学习", "深度学习", "计算机视觉", "自然语言处理"],
            "就业方向": ["AI工程师", "算法工程师", "数据科学家"],
        },
        "计算机科学与技术": {
            "学院": "计算机学院",
            "学制": "4年",
            "最低学分": 160,
            "主要课程": ["数据结构", "操作系统", "计算机网络", "数据库"],
            "就业方向": ["软件工程师", "系统架构师", "技术经理"],
        },
        "软件工程": {
            "学院": "计算机学院",
            "学制": "4年",
            "最低学分": 160,
            "主要课程": ["软件工程", "项目管理", "软件测试", "Web开发"],
            "就业方向": ["软件工程师", "项目经理", "测试工程师"],
        },
    }

    def get_parameters(self) -> List[ToolParameter]:
        return [
            ToolParameter(
                name="major_name",
                type="string",
                description="专业名称",
                required=True,
                enum=list(self.MAJOR_INFO.keys()),
            ),
        ]

    def execute(self, **kwargs) -> str:
        """查询专业信息。"""
        major_name = kwargs.get("major_name", "")

        # 模糊匹配
        for key in self.MAJOR_INFO:
            if key in major_name or major_name in key:
                info = self.MAJOR_INFO[key]
                return self._format_info(key, info)

        return f"未找到专业: {major_name}"

    def _format_info(self, name: str, info: dict) -> str:
        """格式化专业信息。"""
        lines = [f"【{name}专业】"]
        for key, value in info.items():
            if isinstance(value, list):
                lines.append(f"- {key}: {', '.join(value)}")
            else:
                lines.append(f"- {key}: {value}")
        return "\n".join(lines)


class CreditCalculatorTool(BaseTool):
    """学分计算工具。"""

    name = "calculate_credits"
    description = "计算毕业学分要求和已修学分"

    def get_parameters(self) -> List[ToolParameter]:
        return [
            ToolParameter(name="major", type="string", description="专业名称", required=True),
            ToolParameter(name="completed_credits", type="number", description="已修学分（可选）", required=False),
        ]

    def execute(self, **kwargs) -> str:
        """计算学分。"""
        major = kwargs.get("major", "")
        completed = kwargs.get("completed_credits")

        # 默认学分要求
        required = 160

        result = f"【{major}毕业学分要求】\n"
        result += f"- 最低学分要求: {required}\n"

        if completed is not None:
            remaining = required - completed
            progress = (completed / required) * 100
            result += f"- 已修学分: {completed}\n"
            result += f"- 剩余学分: {remaining}\n"
            result += f"- 完成进度: {progress:.1f}%"

        return result


class DateTimeTool(BaseTool):
    """日期时间工具。"""

    name = "get_current_datetime"
    description = "获取当前日期和时间"

    def get_parameters(self) -> List[ToolParameter]:
        return []

    def execute(self, **kwargs) -> str:
        """获取当前时间。"""
        from datetime import datetime

        now = datetime.now()
        return now.strftime("%Y年%m月%d日 %H:%M:%S")


# 注册内置工具
def register_builtin_tools():
    """注册所有内置工具。"""
    register_tool(KnowledgeSearchTool())
    register_tool(MajorInfoTool())
    register_tool(CreditCalculatorTool())
    register_tool(DateTimeTool())
    logger.info("内置工具注册完成")
