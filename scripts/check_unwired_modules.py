#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""check_unwired_modules.py —— 「生产链路走不到的模块」必须是一份**有理由的清单**（W11 / C）。

第 114 轮新增。第 113 轮把 W1–W10 登记成「界面/描述里有，链路里没有」，
但那份清单是**手工数出来的**，只覆盖了当场想到的 6 处。本轮用
``scripts/_module_graph.py`` 的 import 图重跑一遍，**结果是 32 个模块**
（见 ``UNWIRED``；立尺当场量到 33，W7 把 ``app.core.validator`` 接进 lifespan
后登记表同轮撤条，才剩 32）—— 其中 ``app/ai_models/`` 整个一代提供商适配层
（11 个文件、约 600 行）第 113 轮根本没发现，``app/notification``、
``app/scheduler``、``app/prompts``、``app/utils/exporter`` 也一样。

**这不是「代码多了点」的问题**。判据是同一条：
这些模块都有绿测（第 114 轮取证时的 ``tests/test_ai_models_clients.py``、
``test_monitoring_and_retrieval.py``、``test_exporter.py``…），
于是**门 A 全绿 ≠ 生产链路是通的**，而界面与文档里那些「有开关没接线」的
条目（W1/W4/W5/W6/W7/W9/W10）正是从这批模块里长出来的。

**第 115 轮把这两张登记表删空了**（``UNWIRED`` 32→0、``REEXPORT_UNWIRED``
27→22→0）：删的是 53 个 ``app/`` 模块加 9 份专属测试，留下的只有 W18
``app.middleware.request_logging`` 一条 —— 它同轮接进了 ``app/main.py``。登记表空了不代表尺子没用：
判据 3/5 抓的是**今后新出现的**未接线模块，而 ``MEASURED_*`` 四个读数
就是「删干净」这件事的可核对证据。

## 判据

1. **可达数下限**：import 图必须真的量到东西（``_module_graph`` 解析失效时
   「没有未接线模块」与「图是空的」同形 —— 第 34 轮的老坑）；
2. **读不出来的文件必须为 0**（第 45 轮的第三种状态）；
3. **新出现的未接线模块必须为 0** —— 想新增，就得进 ``UNWIRED`` 并写清理由与编号；
4. **``UNWIRED`` 不许腐烂** —— 清单里的模块若已被接线（或已删除），必须当场撤条；
5. **再导出型死码必须为 0**：只被所在包的 ``__init__`` 导入、
   且导出的符号在 ``app/`` 里再无一处使用的模块（W9 就是这个形态）；
6. **描述常量不许骗人**：``CLAIMS`` 表逐条核 —— 常量文案承诺了某能力，
   该能力就必须在**已接线**的链路里有消费点；第 113 轮 W3
   （``MODEL_KINDS["sparse"]`` 自称「混合检索的关键词召回分支」，实际检索链路
   一次都没读它）就是这一类：**文案会被继续抄进文档和界面**，所以要用尺子钉住。

用法：
    python scripts/check_unwired_modules.py [--self-check] [--list]

退出码同共享尺子：0 通过 / 1 有失败 / 2 自检失败 / 3 没量 / 4 无环境 / 5 下限陈旧。
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import _module_graph as graph  # noqa: E402
from scripts._ui_ruler import Ruler  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"

#: 第 118 轮死码删除后现场实测：``app/`` 共 **151** 个 .py，从 ``app.main`` 可达
#: **151** 个 —— 两个数**相等**，这就是「链路里没有孤岛」的可核对证据。
#: （155 → 151：W27 删掉 qa_service 与 agents 的 base_agent/coordinator/router。）
#: 上一轮是 156 / 156，少的那个是 ``app/exceptions/__init__.py``（W30：另一套并行异常体系，
#: 20 个类里 19 个没人 raise，同轮整包删除）。
#: （176 → 177 那次是 W7 把 `app.core.validator` 接进 lifespan，登记表同轮撤条。）
#: 第 122 轮 **152 → 153 / 152 → 153**：新增 ``app/core/http_client.py``
#: （共享异步 HTTP 客户端，接进 main 的 lifespan 关闭路径，故可达）。
#: 第 124 轮 **153 → 154 / 153 → 154**：新增 ``app/core/file_lock.py``
#: （跨进程文件锁，被 billing 与 migrations 两处引用，故可达）。
#: 第 127 轮 **154 → 155 / 154 → 155**：新增 ``app/core/shared_revision.py``
#: （跨副本缓存失效版本号，被 ``core/auth.py`` 与 ``api/monitor_api.py`` 引用，故可达）。
#: 第 129 轮 **155 → 154 / 155 → 154**：删除 ``app/enterprise/rate_limiter.py``
#: （全仓零调用方的第二套限流，企业页统计改读 middleware 的真源）。
#: 第 130 轮 **154 → 151 / 154 → 151**：删除 ``enterprise/{database,cache,message_queue}.py``
#: （从未初始化的第二套 DB/缓存与没有生产者的内存队列）。
#: 取**精确值**而不是「≥」：可达数的**任何**变化都意味着接线关系变了，必须有人过目
#: （判据同 ``check_scanner_file_coverage.EXPECTED``）。
#: 第 133 轮（W71 向量库 HTTP 模式）**151 → 152 / 151 → 152**：
#: 新增 ``app/core/vectorstore_settings.py``（连接方式的唯一解析处）。
#: 第 134 轮（W72 运行态跨副本）**152 → 153 / 152 → 153**：
#: 新增 ``app/runtime/run_signals.py``（跨进程取消标记，被 ``runtime/agent.py``
#: 与 ``runtime/context.py`` 引用，故可达）。
#: 第 136 轮（W72 残项：跨副本运行租约）**153 → 154 / 153 → 154**：
#: 新增 ``app/runtime/run_lease.py``（同一 run_id 同时只允许一个执行者，
#: 被 ``runtime/agent.py`` 引用，故可达）。
#: 第 137 轮（W72 最后残项：限流/熔断读数跨副本合计）**154 → 155 / 154 → 155**：
#: 新增 ``app/core/cluster_stats.py``（被 ``middleware/rate_limit.py`` 与
#: ``enterprise/circuit_breaker.py`` 引用，故可达）。
#: 第 144 轮（登录验证码）**155 → 156 / 155 → 156**：新增 ``app/core/captcha.py``
#: （被 ``api/auth_api.py`` 取码与登录两处引用，故可达）。
#: 第 149 轮（持久化入库队列 + 独立 worker）**156 → 159 / 156 → 159**：
#: 新增 ``app/models/ingest_task.py``、``app/services/ingest_queue.py``（被
#: ``api/knowledge_base_api.py`` 与 worker 引用，故可达）与 ``app/worker.py``
#: —— 它由 ``python -m app.worker`` 在**另一个进程**启动，不经过 ``app.main``，
#: 只从 ``app.main`` 算可达会把它误判成未接线（W103）。本尺子把独立进程入口
#: 登记成**第二类生产入口**（``_module_graph.EXTRA_ENTRIES``），从这里起
#: 「可达」= 从**所有**生产入口可达。
#: 第 236 轮：R220–R234 新增 `app/models/issue_feedback.py` 时漏回填，
#:   `app/` 实测 164（登记 163）。这里只改数字，不动判据 ——
#:   「多读一个就报」这条正是它该干的事，这次是它先喊的。
MEASURED_MODULES = 164
MEASURED_REACHABLE = 164

#: 未接线登记表条数（第 115 轮删除后实测 **0**）。取**精确值**的理由同上：
#: 登记表与实际集合由 ``UNWIRED`` 双向对账钉住，但**文档里引用的数字**需要一个
#: 单一出处，否则「先量后设」的读数会腐烂 —— 本轮的 ``33`` 就是这样留在测试里
#: 假红了一次（见 ``tests/test_wiring_rulers.py::test_measured_counts_match_the_tree``）。
MEASURED_UNWIRED = 0

#: 「只被父包 ``__init__`` 再导出」型死码的登记条数（第 115 轮收尾实测 **0**）。
#: 走过的路：27（第 114 轮登记）→ **22**（本轮取证发现 27 里**有 5 条是判据自身的
#: 假阳性**——小写单例、父包函数体内调用；修判据后当场撤条，理由见
#: ``REEXPORT_UNWIRED`` 里那段注释）→ **0**（21 条随死码删除撤走，最后一条
#: ``app.middleware.request_logging`` 按 W18 接进 ``app/main.py`` 后撤走）。
#: 单一出处的理由与 ``MEASURED_UNWIRED`` 相同：文档与测试引用的数字不许各说各话。
MEASURED_REEXPORT = 0

#: 本尺子的判定条数（``main()`` 里 check/record 的次数，第 114 轮实测 **8**）。
MIN_CHECKS = 8

#: **未接线模块登记表**（模块名 → 处置与出处）。
#: 三条硬规矩：① 每条必须写「编号 + 处置 + 出处」，不许只写模块名；
#: ② 新增未接线模块 = 判失败，除非在这里登记；③ 登记项一旦不再未接线（接线或删除），
#: 本尺子判「清单腐烂」——必须同轮撤条，这样「删掉的死码」会留下痕迹而不是悄悄消失。
#:
#: 处置口径（第 114 轮裁定 D21）：
#:   * 「删」= 同轮删除模块与其专属测试；
#:   * 「存档」= 保留代码但在文件头写明「生产未接线，勿当入口」，并登记在本表；
#:   * 「接线」= 本轮或下一轮补消费点，接线后本表必须撤条（尺子会催）。
UNWIRED: dict[str, str] = {
    # **第 115 轮：本表清空。** 32 条全部按 D22 裁定删除（模块与其专属测试同轮走），
    # 逐簇出处留在这里，免得「删掉的死码」连痕迹都不留：
    #   W5  ``app.workflow``（330 行，三套工作流引擎之一）+ ``app/workflows/{engine,nodes,scheduler}.py``
    #   W6  ``app.workflows.canvas``（画布快照，只有 tests/test_workflow_canvas_cache.py 在用）
    #   W7  ``app.core.{security,cache_advanced,semantic_cache}``、``app.monitoring.{log_analyzer,tracing}``
    #   W9  ``app.agents.collaboration``（真实路径是 coordinator/router/runner）
    #   W10 ``app.retrieval.{retrieval_cache,retrieval_timing,vector_store}``（真实向量后端只有 Chroma）
    #   W12 ``app/ai_models/`` 整包 13 个文件（旧一代提供商适配层；生产走 core/provider_settings + llm_factory）
    #   W13 ``app.notification``  W14 ``app.prompts``  W15 ``app.scheduler``  W16 ``app.utils.exporter``
    #   W1  ``app.marketplace`` 整包 4 个文件（界面按钮空转的数据源；``app/tools/marketplace.py`` 是另一份，在用）
    # 六件套之外还有 ``app.agents`` 的 11 个旧一代智能体与 ``app/tools/builtin`` 的 6 个未注册工具，
    # 条目在 ``REEXPORT_UNWIRED`` 里，同轮删除。
    # （``app.core.validator`` 不属于删除：第 114 轮 W7 把它接进了 lifespan
    # —— ``check_startup()`` 跑一次、只告警不阻断 —— 登记项当时就同轮撤走了。）
    # 判据同 ``check_scanner_file_coverage.EXPECTED``：**新出现的**未接线模块必须为 0，
    # 想留就得在下面登记「编号 + 处置 + 出处」，接线或删掉之后必须同轮撤条。
}

#: **再导出型死码登记表**（模块名 → 处置与出处）。判据与 ``UNWIRED`` 完全一致，
#: 但抓的是另一种形态：模块**在 import 图上可达**（因为父包 ``__init__`` 再导出了它），
#: 可它导出的符号在 ``app/`` 里再无第二处使用 —— 于是「可达」是假的。
#: 第 113 轮的 W9 就是这个形态，本轮用尺子重跑，同类一共 **27 个**。
#: 第 115 轮取证发现这 27 里**有 5 条是判据的假阳性**（详见下面撤条注释），
#: 修判据后实测 **22** 条；本轮删完死码、接完 W18 之后是 **0** 条
#: —— 现值以 ``MEASURED_REEXPORT`` 为单一出处。
#: 本轮把「有没有人用」从**全文词匹配**换成**import 边**之后多抓出 11 个
#: （agents 的 conversation/crew_agent/reviewer/task、enterprise.cache、
#: retrieval.context_compression、tools.builtin 的 calculator/scraper/search、
#: workflows 的 engine/nodes）—— 词匹配会把它们洗白，因为**同名**：
#: 例如 ``app/agents/task.py`` 导出 ``TaskStatus``，而
#: ``app/agents/collaboration.py``、``app/scheduler/__init__.py`` 各自
#: **定义**了自己的 ``TaskStatus``、从不 import，词面上却到处都是。
REEXPORT_UNWIRED: dict[str, str] = {
    # **第 115 轮：本表清空。** 走过的三步：27 → **22** → **0**。
    #
    # 27 → 22：撤掉的 5 条是**判据自身的假阳性**，不是模块复活 ——
    # ``app.enterprise.{cache,circuit_breaker,database}``：``app/api/enterprise_api.py:12-22``
    # 当时经包名 import 小写单例 ``redis_manager / circuit_manager / db_manager``。
    # 旧导出面只认 def/class 与 ``__all__``，看不见小写单例 → 三条被误报成死码。
    # （第 130 轮备注：``cache`` / ``database`` 后来因 ``initialize()`` 从未调用、
    # 在运行时是两套空壳而删除；``circuit_breaker`` 仍在用。判据案例保留，事实以现状为准。）
    # ``app.skills.{loader,safe_math}``：``app/skills/__init__.py:209/267`` 在
    # ``get_skill_registry()`` / ``CalculatorSkill.execute`` 的**函数体内**懒 import
    # 并调用；旧判据把「引用者只有父包」当成「只是再导出」，把活路径读成了死码。
    # 两类判据都已修（见 ``_exported_symbols`` / ``_package_internal_use``），
    # 撤条同时由自检的两个合成样本钉住，不许漂回去。
    #
    # 22 → 0：21 条随死码删除撤走 —— W9 的 11 个旧一代智能体（coder/conversation/crew/
    # crew_agent/executor/function_calling_agent/planner/researcher/researcher_v2/
    # reviewer/task，真实路径是 coordinator / router / runner）、W20 的 6 个未注册工具
    # （calculator/code/enhanced_scraper/rag/scraper/search，注册表装的是 app/tools/
    # advanced.py 那一份）、W21 的 context_compression 简版（生产用 advanced_retriever
    # 里的同名实现）、W6 的第二套工作流 engine/nodes/scheduler（生产是 LangGraphEngine）；
    # 最后一条 W18 ``app.middleware.request_logging`` 在接线后撤走：它挂到 ``app/main.py``
    # 中间件链的最外层，同时补上 ``exception_handler.py`` 一直在读、此前恒为
    # ``"unknown"`` 的 ``request.state.request_id``。
    #
    # 判据不变：**新出现的**「只被父包再导出、符号无人用」的模块必须为 0，
    # 想留就得登记「编号 + 处置 + 出处」，接线或删掉后同轮撤条。
}

#: **描述常量口径表**：常量文案对能力的承诺，必须能被机械核对。
#: 每行 ``("文件", "常量名", "键", "文案里的词", "期望", "理由")``：
#:   * ``"absent"`` —— 文案里**不许**出现这个词（承诺了链路做不到的事）；
#:   * ``"wired"``  —— 出现该词时，必须能在给定前缀的**已接线**模块里找到该键的消费点。
CLAIMS = [
    (
        "app/models/model_provider.py",
        "MODEL_KINDS",
        "sparse",
        "混合检索",
        "absent",
        "W3：sparse 只在界面可配、model_api 可探测，检索链路一次都没读它；"
        "文案若继续写「混合检索的关键词召回分支」会被抄进文档与界面",
    ),
]

#: ``"wired"`` 档要求消费点出现在这些模块前缀里（检索链路）。
WIRINESS_PREFIXES = ("app/retrieval", "app/rag", "app/api/rag_chat_api.py")


def _referencers(mod_files, edges, app_dir: Path):
    """未接线模块在 app/ 内的引用者（用于把事实打进输出，不用于判定）。"""
    out: dict[str, list[str]] = {}
    for name in mod_files:
        out[name] = sorted(m for m, targets in edges.items() if name in targets)
    return out


def unwired(mod_files, edges, app_dir: Path):
    """返回 ``(未接线模块名集合, 读不出来的清单)``。"""
    reach = graph.reachable_from_entrypoints(mod_files, edges, app_dir.name)
    return sorted(set(mod_files) - reach), list(graph.UNREAD)


def reexport_only(mod_files, edges, app_dir: Path = APP):
    """**再导出型死码**：只被所在包 ``__init__``（和/或已判定死码的模块）导入，
    且导出符号在 ``app/`` 里再无第二处使用。

    判据来自 W9：``app/agents/__init__.py`` 把 crew/planner/executor 再导出，
    于是它们在 import 图里「可达」，但 ``app/`` 里没有任何代码真的用到这些符号 ——
    「可达」不等于「有人用」。这里用符号级判据补上 import 图的盲区。

    两条刻意的**保守**边界（宁漏不误报）：
    * **不能**用「引用者只有父包」直接判死 —— ``app/models/document.py`` 的引用者
      也只有父包 ``app.models``，但大家都写 ``from ..models import Document``，
      边记在**包**上、符号却真的在用。所以必须再过一道**符号级**判据。
    * 引用者允许是「父包 + 已判定的死码」（死码簇里的成员一起判，
      例如 ``crew.py`` → ``crew_agent.py``），迭代到不动点。
    """
    reach = graph.reachable_from_entrypoints(mod_files, edges, app_dir.name)
    dead = set(mod_files) - reach
    flagged: dict[str, list[str]] = {}
    changed = True
    while changed:
        changed = False
        for name, py in mod_files.items():
            if name in dead or name in flagged:
                continue
            refs = {m for m, targets in edges.items() if name in targets}
            pkg = name.rsplit(".", 1)[0]
            if not refs or not refs <= ({pkg} | dead | set(flagged)):
                continue  # 还有别的活引用者 = 真有人用
            symbols = _exported_symbols(py)
            if not symbols:
                continue
            if _symbol_users(mod_files, name, symbols, refs, dead, flagged):
                continue  # 还有活的模块**按需 import 过**这些符号 = 真有人用
            pkg_init = mod_files.get(pkg)
            if pkg_init is not None and _package_internal_use(pkg_init, symbols):
                continue  # 父包不只是再导出，它自己就在函数里调用 = 真有人用（W19）
            flagged[name] = sorted(symbols)[:4]
            changed = True
    return sorted(flagged.items())


def _symbol_users(mod_files, name, symbols, refs, dead, flagged):
    """有没有**活模块**按名字从这个模块（或它的包）把这些符号 import 走。

    第 114 轮把判据从「全文词匹配」换成「import 边」，因为词匹配对**同名**是瞎的：
    ``app/agents/task.py`` 导出 ``TaskStatus``，而 ``app/agents/collaboration.py``
    和 ``app/scheduler/__init__.py`` 各自**定义**了自己的 ``TaskStatus``、
    从不 import。词匹配看到满屏的 ``TaskStatus`` 就当「有人用」，于是 ``task.py``
    永远抓不出来 —— 这正是本尺子要抓的形态，却被口径自身吞掉了。
    """
    pkg = name.rsplit(".", 1)[0]
    last = name.rsplit(".", 1)[-1]
    skip = refs | {name} | dead | set(flagged)
    for mod, py in mod_files.items():
        if mod in skip:
            continue
        for tgt, names in _import_edges(py, mod):
            if tgt == name and ("*" in names or names & symbols):
                return True
            if tgt == pkg and ("*" in names or names & symbols or last in names):
                return True
    return False


def _import_edges(py: Path, mod_name: str) -> list[tuple[str, set[str]]]:
    """一个文件里的 import 边 → ``[(目标模块点号名, 被导入的名字集合)]``。

    ``from . import x`` 的目标是包本身、``x`` 记在名字集合里；
    裸 ``import a.b`` 用通配 ``{"*"}``（属性式用法读不出名字，宁可不报）。
    """
    out: list[tuple[str, set[str]]] = []
    is_pkg = py.name == "__init__.py"
    try:
        tree = ast.parse(py.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, SyntaxError):
        return out
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            tgt = _resolve_import(node, mod_name, is_pkg)
            if tgt:
                out.append((tgt, {a.name for a in node.names}))
        elif isinstance(node, ast.Import):
            for a in node.names:
                out.append((a.name, {"*"}))
    return out


def _resolve_import(node, mod_name: str, is_pkg: bool):
    """相对 import 解析成点号名（与 ``_module_graph`` 同口径，但这里要留名字集合）。

    **包与模块的锚点不一样**：``app/runtime/__init__.py`` 里 ``from .strategies import X``
    指的是 ``app.runtime.strategies``（包自己就是当前包），而 ``app/api/x.py`` 里同一句
    指的是 ``app.api.strategies``。早期版本一律取「去掉最后一段」，把前者算成了
    ``app.strategies`` —— 于是运行时真正在用的 ``ReactStrategy`` 被读成「无人 import」，
    ``app/runtime/strategies/*`` 四个模块全被误报成死码。
    """
    parts = mod_name.split(".")
    anchor = parts if is_pkg else parts[:-1]
    if node.level:
        if len(anchor) < node.level - 1:
            return None
        anchor = anchor[: len(anchor) - (node.level - 1)]
        return ".".join(anchor + ([node.module] if node.module else []))
    return node.module


def _exported_symbols(py: Path) -> set[str]:
    """模块导出面：顶层 def/class 名 + **全部模块级绑定名** + ``__all__`` 里列出的名字。

    第 115 轮取证抓到的**假阳性**（判据自己把活模块报成死码）：这一版原先只认
    def/class 与 ``__all__``，于是 ``circuit_manager = CircuitBreakerManager()``
    这种**小写单例**根本不在导出面里。而 ``app/api/enterprise_api.py`` 恰恰是
    这么用它的：``from ..enterprise import circuit_manager``
    —— 边记在**包**上、符号却真的在用。结果 ``enterprise/circuit_breaker``
    这个**企业治理页正在用**的模块被登记成死码。若照着登记表删，熔断器页直接 500。

    第 130 轮之后 ``enterprise/{cache,database}`` 已随「从未初始化」删除，
    但判据本身仍必须认得小写单例 —— 下一个单例模块不该再被误报一次。

    方向上的取舍要写清楚：导出面**变宽**只会让判据更**保守**（少报死码），
    绝不会有「多删」的风险 —— 误删才是不可逆的，漏删下一轮还能抓。
    """
    try:
        tree = ast.parse(py.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, SyntaxError):
        return set()
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if not node.name.startswith("_"):
                names.add(node.name)
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            target = node.targets[0].id
            if target == "__all__" and isinstance(node.value, (ast.List, ast.Tuple)):
                names |= {e.value for e in node.value.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)}
            elif not target.startswith("_"):
                names.add(target)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            if not node.target.id.startswith("_") and node.target.id != "__all__":
                names.add(node.target.id)
    return names


def _package_internal_use(pkg_init: Path, symbols: set[str]) -> set[str]:
    """父包 ``__init__.py`` 里**除 import 语句之外**真的用到这些符号的调用点。

    第 115 轮取证抓到的第二类**假阳性**：判据把「只被父包 ``__init__`` 导入」等同于
    「父包只是再导出」。但 ``app/skills/__init__.py:267`` 是在 ``get_skill_registry()``
    **函数体内**懒 import 再调用 ``load_into_registry(registry)``，
    ``:209`` 的 ``CalculatorSkill.execute`` 同理调用 ``safe_eval`` ——
    这条路径是活的（``skills_api`` / ``agent_api`` 都调 ``get_skill_registry()``），
    却被登记成「W19 技能装载器无人调用」。按那句删，技能页的自定义 skill 就再也装不上。

    **但判据不能宽到把真正的再导出也洗白**：``alias = only_symbol`` 这种模块级改名
    正是再导出闸子自己的写法（自检合成树里的 ``app/sub/__init__.py`` 就长这样）。
    所以只认**发生在 def/class 体内或调用位上的使用** —— 「拿来跑」算用，「转手交给别人」不算。
    """
    try:
        tree = ast.parse(pkg_init.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, SyntaxError):
        return set()
    used: set[str] = set()

    def collect(node: ast.AST) -> None:
        for sub in ast.walk(node):
            if isinstance(sub, (ast.Import, ast.ImportFrom)):
                continue  # 再导出本身不算使用
            if isinstance(sub, ast.Attribute):
                used.add(sub.attr)
            elif isinstance(sub, ast.Name):
                used.add(sub.id)

    for top in tree.body:
        if isinstance(top, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            collect(top)  # 函数/类体里的调用 = 真在用
        elif isinstance(top, ast.Assign) and isinstance(top.value, ast.Call):
            collect(top.value)  # 模块级 `summary = load_into_registry(...)` = 真在用
        elif isinstance(top, ast.Expr) and isinstance(top.value, ast.Call):
            collect(top.value)
    return used & symbols


def _uses_symbol(py: Path, symbols) -> bool:
    """**旧口径（只留作对照）**：全文词边界匹配「有没有出现过这个符号名」。

    它把 ``app.agents.task`` 洗白了 —— 同名枚举在别处**自己定义自己用**，
    词面一样、链路无关。现在 ``_symbol_users`` 按 import 边判；这里保留旧实现，
    ``self_check()`` 用同一棵合成树跑两个口径并**要求结论不同**，
    这样以后有人把判据换回词匹配，自检会立刻失败。
    """
    import re

    try:
        text = py.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    return any(re.search(r"\b" + re.escape(s) + r"\b", text) for s in symbols)


def claim_violations(mod_files: dict[str, Path], reachable_names: set[str], app_dir: Path = APP):
    """逐条核 ``CLAIMS``。返回 ``(违规, 判不了)``。

    「判不了」（常量解析不出来、文案取不到）**单列**，不许混进「通过」
    —— 第 45 轮的老判据。
    """
    bad, unclear = [], []
    prefixes = tuple(s.replace("\\", "/") for s in WIRINESS_PREFIXES)
    base = app_dir.parent  # 相对路径以 app 的**父目录**为基准，合成树与真实树同一口径
    for rel_file, const, key, word, expect, why in CLAIMS:
        path = ROOT / rel_file if app_dir is APP else app_dir / Path(rel_file).relative_to("app")
        if not path.exists():
            unclear.append(f"{rel_file}::{const}[{key}] 文件不存在（判不了）")
            continue
        desc = _constant_entry_text(path.read_text(encoding="utf-8"), const, key)
        if desc is None:
            unclear.append(f"{rel_file}::{const}[{key}] 解析不出文案（判不了）")
            continue
        mentioned = word in desc
        if expect == "absent":
            if mentioned:
                bad.append(f"{rel_file}::{const}[{key}] 文案写着「{word}」—— {why}")
            continue
        if expect == "wired":
            if not mentioned:
                continue  # 文案没承诺，就不必核消费点
            candidates = [
                m for m, p in mod_files.items()
                if m in reachable_names
                and str(p.relative_to(base)).replace("\\", "/").startswith(prefixes)
                and str(p.relative_to(base)).replace("\\", "/") != rel_file
            ]
            consumers = [m for m in candidates if word_in_module(mod_files[m], key)]
            if not consumers:
                bad.append(
                    f"{rel_file}::{const}[{key}] 文案承诺「{word}」，但已接线链路里"
                    f"（{', '.join(prefixes)}）没有一处按「{key}」分支/查表 —— {why}"
                )
            continue
        unclear.append(f"{rel_file}::{const}[{key}] 期望值「{expect}」不认识（判不了）")
    return bad, unclear


def word_in_module(py: Path, token: str) -> bool:
    """模块里是否把 ``token`` 当**分支/查表键**用（而不是只在自己的声明里写一遍）。"""
    import re

    try:
        text = py.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    patterns = (
        rf"==\s*[\"']{re.escape(token)}[\"']",
        rf"[\"']{re.escape(token)}[\"']\s*==",
        rf"\.get\(\s*[\"']{re.escape(token)}[\"']",
        rf"\[\s*[\"']{re.escape(token)}[\"']\s*\]",
    )
    return any(re.search(p, text) for p in patterns)


def _constant_entry_text(text: str, const: str, key: str) -> str | None:
    """取 ``CONST = { ... }`` 块里 ``"key"`` 这一项的字符串内容。

    **先按常量名把块切出来**再找键：直接全文件搜 ``"key":`` 会命中别处的同名键
    （本项目 ``"sparse"``、``"vote"`` 都不止一处），那样文案核的是别人的话。
    取不到（常量不存在、键不存在）返回 ``None`` —— 由调用方判「判不了」。
    """
    import re

    start = re.search(rf"^{const}\s*=\s*", text, re.MULTILINE)
    if not start:
        return None
    # 块尾 = 赋值行**之后**第一个「第 0 列的非空行」；模块级 dict/list 的续行一定有缩进。
    # （必须先从行尾切一次：否则单行写法 `X = {...}` 会把块尾算成同一行的 `{`，取到空块。）
    line_end = text.find("\n", start.end())
    if line_end == -1:
        line_end = len(text)
    rest = text[line_end:]
    tail = re.search(r"^[^\s#]", rest, re.MULTILINE)
    block = text[start.start(): line_end + (tail.start() if tail else len(rest))]
    entry = re.search(rf"[\"']{re.escape(key)}[\"']\s*:\s*(.+)", block)
    if not entry:
        return None
    return entry.group(1)


def self_check(app_dir: Path | None = None) -> list[str]:
    """三侧：敏感性（新增死码要报）/ 特异性（已接线不许报）/ 清单腐烂要报。"""
    problems: list[str] = []
    with __import__("tempfile").TemporaryDirectory() as td:
        root = Path(td)
        app = root / "app"
        (app / "sub").mkdir(parents=True)
        (app / "twins").mkdir()
        (app / "rt" / "str").mkdir(parents=True)
        (app / "single").mkdir()
        (app / "lazy").mkdir()
        for rel, body in {
            "__init__.py": "from .helper_x import helper_x  # 包再导出\n",
            "main.py": "from .wired import thing  # 入口\nfrom .sub import alias  # 走的是包 __init__\nfrom .twins import live  # 只用到 twins 里的一个活模块\nfrom .rt import ReactThing  # 三层：入口 → 包 → 子包 → 实现\nfrom .single_user import USE  # 经包名取小写单例的那条活路\nfrom .lazy import run  # 父包函数体内懒 import + 调用\n",
            "worker.py": "from .wired import thing  # 第二类入口：python -m app.worker\nUSE = thing\n",
            "wired.py": "thing = 1\n",
            "dead.py": "from .helper_x import helper_x  # 死码簇里的引用者\nX = 1\n",
            "helper_x.py": "def helper_x():\n    return 9\n",
            "sub/__init__.py": "from .reexported import only_symbol\n\nalias = only_symbol.__name__\n",
            "sub/reexported.py": "def only_symbol():\n    return 3\n",
            "twins/__init__.py": "from .alpha import TaskStatus\nfrom .beta import TaskStatus\nfrom . import live\n\n__all__ = ['TaskStatus']\n",
            "twins/alpha.py": "class TaskStatus:\n    DONE = 1\n",
            "twins/beta.py": "class TaskStatus:\n    DONE = 1\n",
            "twins/live.py": "from .beta import TaskStatus\n\nUSE = TaskStatus\n",
            "rt/__init__.py": "from .str import ReactThing  # 上层包再导出下层包的符号\n",
            "rt/str/__init__.py": "from .impl import ReactThing\n",
            "rt/str/impl.py": "class ReactThing:\n    pass\n",
            # —— 第 115 轮两类假阳性的合成样本（都**不该**被判成死码）——
            "single/__init__.py": "from .mgr import Manager, mgr\n\n__all__ = ['Manager', 'mgr']\n",
            "single/mgr.py": "class Manager:\n    pass\n\n\nmgr = Manager()  # 小写模块级单例\n",
            "single_user.py": "from .single import mgr  # 活模块经**包名**取小写单例\nUSE = mgr\n",
            "lazy/__init__.py": (
                "def run():\n"
                "    from .worker import work  # 函数体内懒 import\n"
                "    return work()  # 并且真的调用 = 在用\n\n\n"
                "from .shim import shim_sym\n\nalias = shim_sym  # 纯转手改名 = 再导出，不算用\n"
            ),
            "lazy/worker.py": "def work():\n    return 5\n",
            "lazy/shim.py": "def shim_sym():\n    return 6\n",
        }.items():
            (app / rel).write_text(body, encoding="utf-8")
        mod_files, edges = graph.build_graph(app)
        reach = graph.reachable(mod_files, edges, "app.main")
        if "app.wired" not in reach:
            problems.append("自检失败：合成树里已接线的 app.wired 没被判成可达（特异性）")
        dead, _unread = unwired(mod_files, edges, app)
        if "app.dead" not in dead:
            problems.append("自检失败：合成树里无人引用的 app.dead 没被列进未接线（敏感性）")
        if "app.wired" in dead:
            problems.append("自检失败：已接线的 app.wired 被误报成未接线（特异性）")
        # 第二类入口（独立进程 worker）：不经过 app.main，但它会被执行，不算死码
        if "app.worker" in dead:
            problems.append("自检失败：独立进程入口 app.worker 被误判成未接线"
                            "（可达必须从所有生产入口算 —— 第 149 轮 W103）")
        # 清单腐烂：登记一个「其实可达」的模块，必须被判成过期
        stale = sorted(n for n in {"app.wired"} if n in set(mod_files) and n not in set(dead))
        if not stale:
            problems.append("自检失败：已接线的登记项没有被判成清单腐烂（敏感性）")
        # 再导出型死码必须被抓到（含「只被父包 + 死码簇引用」的形态）
        reexp = reexport_only(mod_files, edges, app)
        got_reexp = {n for n, _s in reexp}
        if "app.sub.reexported" not in got_reexp:
            problems.append(f"自检失败：只被包 __init__ 再导出、无人使用符号的模块没被报出来（实得 {reexp}）")
        if "app.helper_x" not in got_reexp:
            problems.append("自检失败：引用者只有父包与死码簇的 app.helper_x 没被报出来（敏感性）")
        if "app.wired" in got_reexp:
            problems.append("自检失败：入口真正用到的 app.wired 被误报（特异性）")
        if "app.models.document" in got_reexp:
            problems.append("自检失败：把「边记在包上」的正常情形误判成死码（特异性）")
        if "app.twins.alpha" not in got_reexp:
            problems.append(f"自检失败：同名枚举里无人 import 的那个 app.twins.alpha 没被报出来"
                            f"（敏感性，第 114 轮 task.py 的形态）：{reexp}")
        if "app.twins.beta" in got_reexp:
            problems.append("自检失败：app.twins.live 按名 import 了 .beta，它不该判成死码（特异性）")
        if "app.rt.str.impl" in got_reexp:
            problems.append("自检失败：上层包 __init__ 再导出、下层包 __init__ 再导出的 "
                            "app.rt.str.impl 被误判成死码（包锚点算错 —— 真树里 app/runtime/strategies "
                            "四个在用的模块就是被这条误报出来的）")
        # 第 115 轮取证的两类**假阳性**（判据把活模块报成死码 → 照删会删掉在用的代码）：
        # ① 小写模块级单例经包名被 import（enterprise/{circuit_breaker,database,cache} 的形态）；
        # ② 父包 __init__ 在**函数体内**懒 import 再调用（skills/loader、skills/safe_math 的形态）。
        if "app.single.mgr" in got_reexp:
            problems.append("自检失败：小写单例 `mgr = Manager()` 经包名被活模块 import，"
                            "它的实现文件却被判成无人使用（特异性 —— W17 那三条就是这条误报出来的）")
        if "app.lazy.worker" in got_reexp:
            problems.append("自检失败：父包在函数体内 import 并**调用**了 worker，"
                            "它仍被判成再导出型死码（特异性 —— W19 那两条就是这条误报出来的）")
        # 但「转手改名」不是「拿来跑」：真正的再导出闸子必须照旧报出来
        if "app.lazy.shim" not in got_reexp:
            problems.append(f"自检失败：模块级 `alias = sym` 这种纯再导出被当成使用了（判据过宽）：{reexp}")
        # 包 __init__ 的相对 import 锚点必须落在**包自己**身上：早先一律取「去掉最后一段」，
        # 把 app/runtime/__init__.py 的 `from .strategies import ReactStrategy` 解析成
        # app.strategies，运行时在用的四个 strategies 模块全被误报成死码。
        pkg_node = ast.parse("from .strategies import ReactStrategy").body[0]
        if _resolve_import(pkg_node, "app.runtime", True) != "app.runtime.strategies":
            problems.append(f"自检失败：包 __init__ 的相对 import 锚点算错（特异性）："
                            f"{_resolve_import(pkg_node, 'app.runtime', True)}")
        mod_node = ast.parse("from .models import Document").body[0]
        if _resolve_import(mod_node, "app.api.chat_api", False) != "app.api.models":
            problems.append(f"自检失败：普通模块的相对 import 锚点算错（特异性）："
                            f"{_resolve_import(mod_node, 'app.api.chat_api', False)}")
        # 两个口径必须给出**不同**结论，否则说明判据又退回词匹配（同名洗白会复发）
        legacy_hit = _uses_symbol(mod_files["app.twins.live"], {"TaskStatus"})
        edge_hit = _symbol_users(mod_files, "app.twins.alpha", {"TaskStatus"},
                                 {"app.twins"}, set(dead), {})
        if not legacy_hit or edge_hit:
            problems.append(f"自检失败：词匹配/import 边两口径没分出差异（旧 {legacy_hit} / 新 {edge_hit}）"
                            f"—— 同名洗白那条缺陷抓不到了")
        # 文案承诺核对：absent / wired / 判不了 三档都要能触发
        global CLAIMS, WIRINESS_PREFIXES
        saved_claims, saved_prefixes = CLAIMS, WIRINESS_PREFIXES
        try:
            (app / "wired.py").write_text(
                'MODEL_KINDS = {"sparse": ("稀疏索引", "混合检索的关键词召回分支")}\n', encoding="utf-8"
            )
            got = _constant_entry_text((app / "wired.py").read_text(encoding="utf-8"), "MODEL_KINDS", "sparse")
            if got is None or "混合检索" not in got:
                problems.append("自检失败：取不到常量文案（描述常量那条判据等于没跑）")
            CLAIMS = [
                ("app/wired.py", "MODEL_KINDS", "sparse", "混合检索", "absent", "承诺了链路做不到的事"),
                ("app/wired.py", "MODEL_KINDS", "sparse", "混合检索", "wired", "承诺了但链路里没有消费点"),
                ("app/wired.py", "MODEL_KINDS", "sparse", "没写过的词", "absent", "文案没承诺 → 不该报"),
                ("app/no_such.py", "X", "k", "词", "absent", "文件不存在 → 判不了"),
                ("app/wired.py", "MODEL_KINDS", "sparse", "混合检索", "乱写", "期望值不认识 → 判不了"),
            ]
            WIRINESS_PREFIXES = ("app/sub",)
            bad, unclear = claim_violations(mod_files, set(reach), app)
            if len(bad) != 2:
                problems.append(f"自检失败：描述常量违规应报 2 条（absent + wired），实得 {len(bad)}：{bad}")
            if len(unclear) != 2:
                problems.append(f"自检失败：「判不了」应报 2 条（文件不存在 + 期望值不认识），实得 {len(unclear)}：{unclear}")
            # wired 档：消费点出现后必须**不再**报 wired 那条（特异性）
            (app / "sub").joinpath("consumer.py").write_text(
                "def f(kind):\n    return kind == 'sparse'\n", encoding="utf-8"
            )
            mod_files2, edges2 = graph.build_graph(app)
            reach2 = graph.reachable(mod_files2, edges2, "app.main")
            bad2, _u2 = claim_violations(mod_files2, set(reach2), app)
            if any("wired" not in b and "没有一处" in b for b in bad2):
                problems.append(f"自检失败：链路里已有消费点却仍报 wired 违规（特异性）：{bad2}")
            # 文案改成不含承诺词后，absent 档必须不再报
            (app / "wired.py").write_text(
                'MODEL_KINDS = {"sparse": ("稀疏索引", "仅界面可配与探测，检索链路不消费")}\n', encoding="utf-8"
            )
            bad3, _u3 = claim_violations(mod_files2, set(reach2), app)
            if any("文案写着" in b for b in bad3):
                problems.append(f"自检失败：文案已改口却仍报 absent 违规（特异性）：{bad3}")
        finally:
            CLAIMS, WIRINESS_PREFIXES = saved_claims, saved_prefixes
        # 登记表腐烂：登记一个其实可达的模块，必须被判成过期（reexport 侧同理）
        if sorted(set({"app.wired"}) - set(dead)) != ["app.wired"]:
            problems.append("自检失败：已接线的登记项没有被判成清单腐烂（敏感性）")
        if sorted({"app.wired"} - {n for n, _s in reexp}) != ["app.wired"]:
            problems.append("自检失败：已有人使用的再导出登记项没有被判成过期（敏感性）")
    return problems


def main() -> int:
    ruler = Ruler("unwired_modules", MIN_CHECKS)
    problems = self_check()
    if problems:
        print("  尺子自检 失败")
        for p in problems:
            print(f"  **失败** {p}")
        print("  尺子自检失败 —— 下面的结论不可采信")
        return 2
    print("  尺子自检 通过（敏感性 + 特异性 + 清单腐烂 + 描述常量口径）")

    graph.UNREAD.clear()
    mod_files, edges = graph.build_graph(APP)
    if "app.main" not in mod_files:
        ruler.mark_no_env("找不到生产入口 app/main.py —— import 图无从建起")
        return ruler.finish()

    reach = graph.reachable_from_entrypoints(mod_files, edges, "app")
    dead, unread = unwired(mod_files, edges, APP)
    dead_set = set(dead)
    new_unwired = sorted(dead_set - set(UNWIRED))
    stale = sorted(set(UNWIRED) - dead_set)
    reexp = dict(reexport_only(mod_files, edges, APP))
    new_reexp = sorted(set(reexp) - set(REEXPORT_UNWIRED))
    stale_reexp = sorted(set(REEXPORT_UNWIRED) - set(reexp))
    bad_claims, unclear_claims = claim_violations(mod_files, set(reach))
    referrers = _referencers(mod_files, edges, APP)

    print(f"扫描范围：app/ 模块 {len(mod_files)} 个 · 从生产入口（app.main + "
          f"{', '.join(graph.EXTRA_ENTRIES)}）可达 {len(reach)} 个 · "
          f"未接线 {len(dead)} 个（登记 {len(UNWIRED)}）· 再导出型死码 {len(reexp)} 个"
          f"（登记 {len(REEXPORT_UNWIRED)}）· 文案口径 {len(CLAIMS)} 条")

    ruler.check(
        len(mod_files) == MEASURED_MODULES,
        "app/ 模块总数（登记值）",
        f"{len(mod_files)} 个（登记 {MEASURED_MODULES}）",
    )
    ruler.check(
        len(reach) == MEASURED_REACHABLE,
        "从生产入口可达的模块数（登记值，图没瞎的证据）",
        f"{len(reach)} 个（登记 {MEASURED_REACHABLE}）",
    )
    ruler.check(
        not unread,
        "读不出来的文件数（必须为 0）",
        f"{len(unread)} 个" + ("：" + "、".join(f"{p}({e})" for p, e in unread[:5]) if unread else ""),
    )
    ruler.check(
        not new_unwired,
        "新出现的未接线模块（不在登记表，必须为 0）",
        f"{len(new_unwired)} 个" + ("：" + "、".join(
            f"{m}（app 内引用者 {referrers[m] or '无'}）" for m in new_unwired[:8]
        ) if new_unwired else ""),
    )
    ruler.check(
        not stale,
        "登记表里已失效的条目（清单腐烂，必须为 0）",
        f"{len(stale)} 个" + ("：" + "、".join(stale[:8]) if stale else ""),
    )
    ruler.check(
        not new_reexp,
        "新出现的「再导出但无人使用」模块（不在登记表，必须为 0）",
        f"{len(new_reexp)} 个" + ("：" + "、".join(f"{m}（{', '.join(reexp[m])}）" for m in new_reexp[:6]) if new_reexp else ""),
    )
    ruler.check(
        not stale_reexp,
        "再导出登记表里已失效的条目（清单腐烂，必须为 0）",
        f"{len(stale_reexp)} 个" + ("：" + "、".join(stale_reexp[:6]) if stale_reexp else ""),
    )
    ruler.check(
        not bad_claims and not unclear_claims,
        "描述常量口径违规 / 判不了（都必须为 0）",
        f"违规 {len(bad_claims)} 条 · 判不了 {len(unclear_claims)} 条"
        + ("；" + "｜".join(bad_claims + unclear_claims)[:300] if (bad_claims or unclear_claims) else ""),
    )

    if "--list" in sys.argv:
        print("\n[未接线清单（登记值）]")
        for m in dead:
            print(f"  · {m:44s} 引用者 {referrers[m] or '无（纯死码）'}")
            print(f"      {UNWIRED.get(m, '**未登记**')}")

    if len(sys.argv) > 1 and "--list" not in sys.argv and "--self-check" not in sys.argv:
        print("用法：check_unwired_modules.py [--self-check] [--list]")

    return ruler.finish()


if __name__ == "__main__":
    # 拼错的开关必须当场报错：只打一行用法再照常跑完，会让调用方读到 0（绿）。
    _unknown = [a for a in sys.argv[1:] if a not in ("--self-check", "--list")]
    if _unknown:
        print(f"参数错误：未知参数 {_unknown[0]}（用法：{Path(__file__).name} [--self-check] [--list]）")
        sys.exit(2)
    if "--self-check" in sys.argv and len(sys.argv) == 2:
        _p = self_check()
        for _x in _p:
            print(f"**失败** {_x}")
        print("尺子自检 " + ("通过" if not _p else "失败"))
        sys.exit(0 if not _p else 2)
    sys.exit(main())
