"""LangGraph工作流引擎"""

import inspect
import operator
from typing import Annotated, Any, Dict, List, Optional, TypedDict

from langgraph.graph import END, StateGraph

from ..core import get_logger

# 走 get_logger 而不是 `logging.getLogger(__name__)`（第 30 轮）。
# 本应用的日志级别是**按 logger 逐个设置**的（见 app/core/logger.py：
# 只调本应用 logger 的级别，不动 root，否则 sqlalchemy/httpx 的 INFO 会一起涌出来）。
# 自己 `logging.getLogger` 出来的 logger 不在那份名单里，级别只能靠
# 继承父级碰运气 —— 父级改名或调级，这里的日志就会**无声消失**，
# 而症状只是「少了几行」，没有任何报错。
# 全仓只有这一处绕过，由 tests/test_logging_wired.py 钉住。
logger = get_logger(__name__)


class WorkflowState(TypedDict):
    """工作流状态。

    这里列出的键就是 LangGraph 的**通道**：节点返回值里出现未声明的键会被
    丢掉（甚至直接报错），所以「节点往状态里写什么」必须先在类型里声明。
    ``needs_review`` 就是为此而加——「人工审核」节点要把自己的判定写进来，
    ``needs_review`` 条件边才有判据，否则那个条件永远为假。
    """

    messages: Annotated[List[dict], operator.add]
    current_step: str
    results: Dict[str, Any]
    error: Optional[str]
    needs_review: Optional[bool]
    # 工作流入参。节点的提示词里写 ``{{query}}`` 时要靠它解析——
    # 不留在状态里，``{{query}}`` 就没有来源，只能原样发给模型。
    inputs: Dict[str, Any]


class LangGraphEngine:
    """LangGraph工作流引擎"""

    def __init__(self):
        self.workflows: Dict[str, Any] = {}
        self.nodes: Dict[str, callable] = {}
        # 原始定义。**必须留一份**：``self.workflows`` 存的是 compile() 之后的
        # StateGraph，节点与边的结构已经不可读了——而「画布打开工作流」要的
        # 正是那份结构。此前没有它，``list_workflows()`` 只能拼出
        # ``{"id": ..., "name": ...}``，于是内置示例在清单里有、点开却是空画布。
        self.definitions: Dict[str, dict] = {}

    def register_node(self, node_id: str, node_func: callable):
        """注册节点函数"""
        self.nodes[node_id] = node_func

    def create_workflow(self, workflow_id: str, definition: dict):
        """创建工作流"""
        # 创建状态图
        workflow = StateGraph(WorkflowState)

        # 添加节点。每个节点都套一层异常兜底（``_wrap_node``）：
        # 节点抛异常时不再让整张图炸掉，而是把错误写进 state.error，
        # 让 ``has_error`` 条件边有机会把它接住。
        for node in definition.get("nodes", []):
            node_id = node["id"]
            raw = self.nodes.get(node_id) or self._create_default_node(node)
            workflow.add_node(node_id, self._wrap_node(node_id, raw))

        # 添加边
        #
        # **判据是「值非空」，不是「键存在」。**
        # 这里原先写的是 ``if "condition" in edge``。而 ``EdgeSpec`` 的
        # ``condition`` 有默认值 ``None``，``model_dump()`` **总是**会带上这个键——
        # 于是从画布保存的每一条边、以及任何经过 ``WorkflowDefinition`` 往返的
        # 模板定义，**全部**被当成条件边。
        # 后果：一个节点只要有两条出边，就会对同一节点调用两次
        # ``add_conditional_edges``，LangGraph 直接抛
        # 「Branch with name `condition_func` already exists」——
        # 也就是「有分叉的工作流一执行就失败」。
        # 「条件分支」节点的出边不是普通连线，而是它的两条分支。
        # **顺序即语义**：第 1 条走「成立」，第 2 条走「不成立」；
        # 只连了一条时，不成立就直接结束。
        node_map = {n["id"]: n for n in definition.get("nodes", [])}
        routers = {nid for nid, n in node_map.items() if n.get("type") == "condition"}
        router_outs: Dict[str, List[str]] = {rid: [] for rid in routers}

        for edge in definition.get("edges", []):
            source = edge["from"]
            target = edge["to"]

            if source in routers:
                router_outs[source].append(target)
                continue

            if edge.get("condition"):
                # 条件边：去向由 targets 给出（真/假各一条），
                # 缺省时退回「成立去 to、不成立结束」
                workflow.add_conditional_edges(
                    source,
                    self._create_condition(edge["condition"]),
                    self._path_map(edge, target),
                )
            else:
                # 普通边
                workflow.add_edge(source, target)

        for rid, outs in router_outs.items():
            expr = str((node_map[rid].get("config") or {}).get("expression") or "has_error")
            workflow.add_conditional_edges(
                rid,
                self._create_condition(expr),
                {
                    True: outs[0] if outs else END,
                    False: outs[1] if len(outs) > 1 else END,
                },
            )

        # 设置入口
        entry = definition.get("entry")
        if entry:
            workflow.set_entry_point(entry)

        # 编译
        self.workflows[workflow_id] = workflow.compile()
        # 编译成功才留定义：编译失败的定义留在手里只会让人以为「它是好的」
        self.definitions[workflow_id] = definition

    def _create_default_node(self, node_config: dict):
        """创建默认节点"""
        node_type = node_config.get("type", "default")

        async def default_node(state: WorkflowState):
            """默认节点处理"""
            return {
                "current_step": node_config["id"],
                "results": {
                    **state.get("results", {}),
                    node_config["id"]: {
                        "status": "completed",
                        "type": node_type,
                    },
                },
                "messages": state.get("messages", [])
                + [{"role": "system", "content": f"执行节点: {node_config['id']}"}],
            }

        return default_node

    def _create_condition(self, condition: str):
        """创建条件函数。

        分支名取 ``condition_func`` 的 ``__name__``，所以**名字必须随条件变化**——
        同一个节点挂两条条件边时，两个函数都叫 ``condition_func`` 会让
        LangGraph 抛「Branch with name ... already exists」。
        条件名一起进函数名，既消掉冲突，也让编译产物里能看出是哪条分支。

        判定依据必须与 ``known_conditions()`` 完全一致——那份清单是界面下拉的
        数据源，这里多认一个、少认一个，都会变成「选了不生效」或者
        「能生效但界面上选不到」。

        只有 ``has_error`` / ``needs_review`` 有实际语义，**其余一律返回 True**。
        这一点必须让界面知道（``known_conditions()`` 里如实写出来），
        否则用户会以为自己写的表达式生效了。
        """

        def condition_func(state: WorkflowState):
            """条件判断"""
            if condition == "has_error":
                # ``_wrap_node`` 会在节点抛异常时把错误写进 state.error，
                # 所以这个条件**真的**能成立，错误分支不是装饰品。
                return state.get("error") is not None
            elif condition == "needs_review":
                # 由「人工审核」节点按自身配置写入 state.needs_review。
                # 旧写法是 ``current_step == "review"``，它要求条件边挂在审核
                # 节点的**上游**，于是永远为假——内置示例里的审核分支从未走到过。
                return bool(state.get("needs_review"))
            return True

        safe = "".join(ch if ch.isalnum() else "_" for ch in str(condition)) or "none"
        condition_func.__name__ = f"condition_{safe}"
        return condition_func

    def _wrap_node(self, node_id: str, func):
        """给节点套一层异常兜底：出错写进 ``state.error``，而不是让整张图炸掉。

        没有这一层，``has_error`` 条件**永远不可能为真**——因为没有任何代码
        往 ``state.error`` 里写东西，那条条件边就是装饰品。有这一层之后：

        - 节点失败 → ``state.error`` 有值 → ``has_error`` 条件边真的能分流；
        - 失败信息带节点名，界面直接可读；
        - ``execute_workflow`` 会把 error 如实带进结果，不会假装成功。
        """

        async def wrapped(state: WorkflowState):
            try:
                result = func(state)
                if inspect.isawaitable(result):
                    result = await result
                return result
            except Exception as exc:  # noqa: BLE001
                logger.error("工作流节点执行失败 id=%s: %s", node_id, exc)
                return {
                    "current_step": node_id,
                    "error": f"节点「{node_id}」执行失败：{exc}",
                }

        wrapped.__name__ = f"node_{node_id}"
        return wrapped

    @staticmethod
    def _path_map(edge: dict, target: str) -> dict:
        """把边的 ``targets`` 归一化成 LangGraph 的 ``path_map``。

        ``path_map`` 的键必须与条件函数的**返回值同类型**（bool），而它经
        JSON 往返一圈后键会变成字符串 ``"True"`` / ``"False"``。拿字符串当键
        LangGraph 匹配不到，条件成立时这条边就没有去向——表现为工作流
        执行到一半莫名其妙停住，且没有任何报错。

        没给 ``targets`` 时保持旧语义：条件成立去 ``to``，不成立结束。
        """
        raw = edge.get("targets") or {}
        path_map: Dict[Any, str] = {}
        for key, value in raw.items():
            if isinstance(key, str) and key.strip().lower() in ("true", "false"):
                path_map[key.strip().lower() == "true"] = value
            else:
                path_map[key] = value
        if not path_map:
            return {True: target, False: END}
        # 条件只有真/假两种结果，缺哪一半就补上，避免执行到一半没有去向
        path_map.setdefault(True, target)
        path_map.setdefault(False, END)
        return path_map

    @staticmethod
    def known_conditions() -> List[dict]:
        """引擎**真正认得**的条件清单（供界面只列能生效的选项）。

        这份清单是「界面上的选项」与「引擎里的分支」之间唯一的契约。
        加一个条件必须同时改 ``_create_condition``，否则界面上选了却不生效——
        正是「写了不生效」那一类缺陷。
        """
        return [
            {
                "key": "has_error",
                "name": "执行出错",
                "desc": "本步之前的任一节点执行失败时走这条分支",
            },
            {
                "key": "needs_review",
                "name": "需要人工审核",
                "desc": "上游「人工审核」节点判定需要人工介入时走这条分支（可在属性面板切为自动通过）",
            },
        ]

    async def execute_workflow(self, workflow_id: str, inputs: dict) -> dict:
        """执行工作流"""
        if workflow_id not in self.workflows:
            return {"error": f"工作流不存在: {workflow_id}"}

        app = self.workflows[workflow_id]

        # 初始化状态
        initial_state = {
            "messages": inputs.get("messages", []),
            "current_step": "start",
            "results": inputs.get("results", {}),
            "error": None,
            "needs_review": False,
            "inputs": inputs,
        }

        try:
            # 执行工作流
            result = await app.ainvoke(initial_state)
            return result
        except Exception as e:
            return {"error": str(e)}

    def list_workflows(self) -> List[dict]:
        """列出所有工作流。

        返回**完整定义**而不只是 id/name：调用方（``GET /api/workflows/{id}``
        的回退分支、``GET /api/workflows`` 的合并分支）都要拿它当定义用。
        只给 ``{"id", "name"}`` 会让内置示例在清单里出现、点开却是空画布——
        接口层再 `setdefault` 补 version/status，看着就像「这个工作流本来就是空的」。
        """
        out: List[dict] = []
        for wf_id in self.workflows.keys():
            definition = self.definitions.get(wf_id) or {}
            item = {"id": wf_id, "name": definition.get("name") or wf_id}
            for key in ("description", "entry", "nodes", "edges"):
                if key in definition:
                    item[key] = definition[key]
            out.append(item)
        return out


# 全局工作流引擎实例
_engine = None


def get_langgraph_engine() -> LangGraphEngine:
    """获取LangGraph引擎实例"""
    global _engine
    if _engine is None:
        _engine = LangGraphEngine()
    return _engine
