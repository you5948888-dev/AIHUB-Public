#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""check_unwired_symbols.py —— 「模块接通了，模块里的名字没人调」也必须是一份有理由的清单（W30 / D）。

第 116 轮新增。第 115 轮把 ``UNWIRED`` 删空之后，C 尺子的读数是
「``app/`` 156 个模块，从 ``app.main`` 可达 156 个，未接线 **0**」——
**这个 0 是真的，但它只回答到模块级**（踩坑记录 P-115-4：「尺子报 0 有两种含义」）。
本轮取证撞上的正是第二种：``app/exceptions/`` 整包可达，可它 20 个异常类里
**只有 ``SkillNotFoundError`` 被 raise 过**，其余 19 个从 ``app/``、``templates/``、
``config/`` 里一次都没出现过；而 ``tests/test_exception_contract.py`` 正拿这 19 个死类
测「异常码 / message / details 键集合」的契约 —— **门 A 的绿又一次替不存在的行为背书**。

更难看的是第 115 轮我自己写在那份测试开头的话：「``app/exceptions.py`` 里的每个类都仍被
生产代码引用（``app/core/exception_factory.py`` 的映射表）」。**那两个路径都不存在**
（实际是 ``app/exceptions/__init__.py`` 与 ``app/core/exceptions.py``），
而「仍被引用」是假的。写的时候没核对，本轮由这把尺子当场量出来（见踩坑记录 P-116-1）。

## 判据（每条都可伪证）

1. **可达模块数下限**：沿用 ``_module_graph`` 的唯一口径，且**可达数必须等于
   ``check_unwired_modules.MEASURED_REACHABLE``** —— 图塌了的时候「没有死符号」与
   「什么都没读到」同形，这一条先挡住（第 34 轮的老坑）。
2. **读不出来的文件必须为 0**（第 45 轮的第三种状态）。
3. **消费者集合按 AST 的「使用节点」算，不按文本出现算**：
   ``import``/``from ... import`` 里的那个名字**不算消费者**。
   理由是第 115 轮 M666 立下的那条 —— 「父包 ``__init__`` 再导出」是**转手**，不是**使用**；
   若文本出现就算用，任何死类都能被一行 ``from x import Y`` 洗白。
4. **新出现的「生产面零消费者符号」必须为 0** —— 想留就得进 ``DEAD_SYMBOLS`` 并写清
   「编号 + 处置 + 出处」（口径同 ``check_unwired_modules.UNWIRED``，D21 三档：删／存档／接线）。
5. **登记表不许腐烂**：登记项若已经有人调（或随代码删除而消失），当场判负、必须撤条。
6. **非空性**：参与判定的符号数必须达到实测下限 —— 扫描范围塌了会让「0 个死符号」假绿
   （第 115 轮 #005 那次 33→32 的假红是反向的同一种病）。

## 「生产面」是谁

``app/`` 全部已接线模块 + ``templates/``（界面）+ ``config/*.yaml`` 与根 ``config.yaml``。
**``tests/`` 与 ``scripts/`` 不算消费者**：测试替死码背书是本轮要抓的病本身，
脚本是验收工具不是链路。确实只被测试用的（如 ``reset_cache`` 这类夹具钩子）
**必须走登记表**，并在理由里写死「测试夹具」，不许混进「有消费者」里静默放行。

## 已知会漏的（诚实边界）

* 带框架装饰器的定义整体豁免（路由 / ``property`` / ``validator`` / ``register_tool`` …）——
  它们的消费者是框架，名字不出现在链路里；豁免表本身有下限判据（判据 7），
  免得「往表里加一个词」变成一条静默的放行通道。
* 动态派发（``getattr(obj, "name")``、把方法名写进字符串再调用）：已把 ``.py`` 里的
  **字符串字面量**也纳入使用节点，覆盖面比纯 AST 更宽，但「拼出来的名字」
  （``"do_" + kind"``）仍然看不见 —— 那种要靠人，不靠这把尺子。

用法：
    python scripts/check_unwired_symbols.py [--self-check] [--list]

退出码同共享尺子：0 通过 / 1 有失败 / 2 自检失败 / 3 没量 / 4 无环境 / 5 下限陈旧。
"""

from __future__ import annotations

import ast
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import _module_graph as graph  # noqa: E402
#: 「可达」只有一个出处（第 114 轮立的规矩）。这里**复用** C 尺子的登记值，
#: 不再抄第二份数字 —— 抄了就会有两套「可达」，改一边、另一边静默腐烂。
from scripts.check_unwired_modules import MEASURED_MODULES, MEASURED_REACHABLE  # noqa: E402
from scripts._ui_ruler import Ruler  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"

#: 框架消费者豁免表 —— **定义级**判据：带这些装饰器的名字由框架在运行时派发，
#: 链路里不会有显式调用点。表里每一个词都要能说出「哪个框架用它」，
#: 加词等于开一条放行通道，所以由判据 7 钉住条数。
#:
#: **只放「有外部派发者」的词**（第 116 轮收紧）。原本表里还有
#: ``classmethod`` / ``staticmethod`` / ``dataclass`` 三个词，那是**绑定形式**不是**派发者**：
#: 类方法与静态方法照样得有人调，``@dataclass`` 也不会让一个没人用的类变成活的
#: （``Message.from_json`` 就是躲在 ``classmethod`` 后面混过判定的 —— 量到这条之后同轮删词）。
FRAMEWORK_DECOS = {
    # FastAPI / Starlette 路由与生命周期
    "get", "post", "put", "delete", "patch", "head", "options", "trace", "websocket",
    "on_event", "middleware", "exception_handler", "api_error_handler",
    # Pydantic 校验钩子（由模型在赋值/序列化时回调）
    "validator", "field_validator", "model_validator", "root_validator",
    "computed_field",
    # 描述器协议：由属性访问派发，链路里不出现方法名
    "property", "setter", "deleter", "overload",
    # 本项目自己的注册装饰器与上下文管理器
    "register_tool", "tool", "contextmanager", "override",
}

#: 豁免表条数（第 116 轮收紧后实测 **26**）—— 判据 7 用它挡住「静默加词」。
MEASURED_DECO_EXEMPT = 26

#: 框架**协议方法**豁免（第 116 轮）。``BaseHTTPMiddleware.dispatch`` 由 Starlette 在
#: 每个请求上调用，链路里永远不会出现 ``auth_middleware.dispatch(...)`` 这样的显式调用点
#: —— 按名字找消费者就把四个中间件全判成死码（立尺当场实测过这条假阳性）。
#: 豁免**成对生效**：既要在协议名表里，又要所在类继承自这些基类之一。
MIDDLEWARE_BASES = {"BaseHTTPMiddleware", "Middleware"}
PROTOCOL_METHODS = {"dispatch", "__call__"}

#: 现场量到的协议方法豁免数（第 116 轮实测 **4**：auth / rate_limit / request_logging /
#: billing.UsageMiddleware 各一个 ``dispatch``）。判据 8 用它钉住「豁免通道本身有多少条」——
#: 数字变了说明有人新增或删掉了中间件，必须过目，不许静默漂移。
MEASURED_PROTOCOL = 4

#: 参与判定的符号数下限（第 131 轮实测 **1158**）。
#: 第 122 轮曾是 1198；第 129 轮删第二套限流、第 130 轮删
#: ``enterprise/{database,cache,message_queue}.py``、第 131 轮删
#: ``cached`` / ``judge_answer`` / ``load_cases`` 及其私有 helper 后，
#: 随模块一起消失的符号从总量里扣掉（登记值必须等于实测，不留余量）。
#: 这一条挡的是「扫描范围塌了 → 零死符号假绿」（判据 6，非空性）。
#: 第 133 轮（W71）**1158 → 1164**：新增 ``vectorstore_settings`` 的公开定义
#: （``VectorstoreTarget`` / ``is_remote`` / ``vectorstore_target`` /
#: ``describe_vectorstore`` / ``ensure_vectorstore_shared_across_replicas``
#: 与端口/布尔解析 helper），均有消费方。
MEASURED_SYMBOLS = 1164

#: 现场检出的零消费者符号数（第 119 轮实测 **29**：W33–W37 的 16 条随删除/接线撤登记）。
#: 第 116 轮立尺当场 55 条（删 13 条 helper 后 62 条含收紧豁免表的新检出），
#: 第 116 轮收尾 62 条；第 117 轮接线 7 个 + 删 3 个装饰器 = -10；
#: 第 118 轮撤 7 条（AgentCoordinator.get_coordinator、QueryRewriter 两处、
#: ContextCompressor.compress、rewrite_query、compress_context、create_hybrid_retriever）；
#: 第 119 轮撤 16 条（RBAC 四方法 + 删 require_permission 后暴露的两个 check_permission、
#: 记忆两处、多模态五处、运行时三处、get_definition、get_model_info、to_markdown ——
#: 后两条是「同名撞车」的假消费者被删掉后暴露出来的真死码）。
#: 单出处的理由与 ``MEASURED_UNWIRED`` 相同：文档与测试引用的数字不许各说各话。
#: 第 121 轮 W25 **27 → 26**：撤 ``DatabaseFactory.get_engine`` 一条 —— 审计读路
#: 用 ``get_engine`` 判库是否可用，它不再是零消费者。
#: 第 127 轮 W70 **26 → 27**：新增 ``app.core.shared_revision.reset_memo``
#: （跨副本版本号的测试/排障钩子，同 ``reset_cache`` 口径登记在册）。
#: 第 129 轮 W47 **27 → 25**：随 ``app/enterprise/rate_limiter.py`` 删除撤掉
#: ``create_rate_limiter`` / ``is_rate_limited`` 两条（第二套限流整模块消失）。
#: 第 130 轮 W46/W48 **25 → 19**：删除 ``enterprise/{database,cache,message_queue}.py``
#: 撤掉队列发布三兄弟与读写会话两函数，另删 ``core.database.get_db_session``。
#: 第 131 轮 W49–W52 **19 → 13**：删 ``cached`` / ``judge_answer`` / ``load_cases``，
#: 并把 ``ToolSchema`` / ``ToolExecutionError`` / ``validate_otlp`` 接进真实调用链。
#: 第 132 轮 W43 **13 → 9**：``forbidden`` / ``unauthorized`` / ``rate_limited`` /
#: ``retrieval_error`` 四条接进中间件与检索接口。
MEASURED_DEAD = 9

#: 本尺子的判定条数（``main()`` 里 check 的次数，第 116 轮实测 **8**）。
MIN_CHECKS = 10

#: **零消费者符号登记表**（``模块·符号`` → 处置与出处）。
#: 三条硬规矩同 ``check_unwired_modules.UNWIRED``：① 每条必须写「编号 + 处置 + 出处」；
#: ② 新增不许，除非登记；③ 登记项一旦有人调（或删除）必须同轮撤条，尺子会催。
#:
#: 处置口径（D21）：「删」= 同轮删除符号与其专属测试；「接线」= 补消费点后撤条；
#: 「存档」= 保留但在定义处写明「生产未接线，勿当入口」。
DEAD_SYMBOLS: dict[str, str] = {
    # ---- W30 ``app/exceptions/``：另一套并行异常体系，19/20 个类没人 raise ----
    # 取证：``grep -rn "\bAgentNotFoundError\b" app/ templates/ config/`` 只命中定义行本身；
    # 生产侧真正在用的是**另一个**体系 ``app/core/exceptions.py``（``ErrorCode`` +
    # ``ExceptionFactory``，被 ``app/middleware/exception_handler.py`` 消费）。
    # 处置：**删**（第 116 轮同轮删除，连同 ``tests/test_exception_contract.py`` 里那张
    # 给死类背书的表；``SkillNotFoundError`` 保留 —— 它在 ``app/skills/__init__.py``
    # 函数体内被真实 raise，是唯一活着的那个）。
    # 这 19 条随删除同轮撤走，留在这里是因为**痕迹比空白值钱**：
    #   Agent/Task/Skill/Workflow/Model/Config/Auth/APIKey 六族，逐条见 ``--list`` 的历史。
    # ---- W31 ``app/utils/helpers.py`` 的 13 个通用工具：处置 **删**（第 116 轮已删）----
    # 取证：``generate_id / truncate_text / extract_numbers / normalize_query / hash_text /
    # safe_json_loads / format_datetime / parse_datetime / merge_dicts / is_valid_email /
    # is_valid_phone / calculate_similarity / batch_process`` 逐条 ``grep`` 生产面
    # （``app/`` + ``templates/`` + ``config/`` + ``*.yaml``）零消费点，
    # 只被 ``tests/test_helpers.py`` 自己钉着 —— 「工具库」是最典型的假共用层：
    # 每条都有一条**真的在跑**的替代路径（缓存 key 走 ``core/cache``、
    # 校验走 Pydantic、相似度走 ``evaluation``），留着只会让人往错的路上接。
    # 同轮动作：删这 13 个函数、``tests/test_helpers.py`` 收窄到剩下 4 个活函数、
    # ``helpers`` 模块 docstring 改成「还剩谁在用」。
    # ---- 其余：本轮**只登记不处理**，逐条给「为什么这一轮不动」 ----
    # ---- W32 TokenResponse（第 120 轮接线，登记同轮撤条） ----
    # 登录 / 刷新 / 改密三个出口现在都挂 ``response_model=TokenEnvelope``，
    # ``TokenResponse`` 是它们的唯一形状（``user`` 可选：刷新只换 Token）。
    # 守卫：``tests/test_auth.py::TestTokenResponseIsTheSingleShape``。
    "app.api.runtime_api.set_runtime": "W36 · 存档：**测试注入钩子**（``tests/test_runtime.py`` 用它"
                                       "换入脚本化运行时跑恢复路径）。生产走 ``get_runtime()`` 懒建，"
                                       "不算消费者是判据 6 的口径，故写明「夹具用」",
    "app.core.migrations.head_revision": "W32 · 存档：消费者是 ``scripts/db_migrate.py``"
                                         "（``--head`` 子命令）；脚本不算生产消费者是判据 6 的口径",
    "app.core.migrations.downgrade_database": "W32 · 存档：消费者是 ``scripts/db_migrate.py``"
                                              "（``--downgrade`` 子命令）；回滚是运维入口，不在 HTTP 侧",
    "app.core.supported_formats.reset_cache": "W32 · 存档：**测试夹具钩子**（``tests/test_supported_formats.py`` "
                                              "用它清缓存）。不算消费者是判据 6 的口径，"
                                              "所以在此写明「夹具用」而不是让它冒充链路",
    # ---- W32 validate_config（第 120 轮删除） ----
    # 启动自检的唯一出口是 ``check_startup()``（lifespan 调它，内部走
    # ``validate_all()`` 并记日志）；``validate_config()`` 返回的 dict 没人读，
    # 第二条取数路径已删。守卫：``tests/test_config.py``。
    # ---- W33 RBAC 四方法（第 119 轮同轮删除，登记同轮撤条） ----
    # 取证：四个方法在生产面零消费，且 ``require_permission`` 用了 ``wraps``/``HTTPException``
    # 却没 import —— **一调就 NameError**，名字像「鉴权开关」却连崩都崩不成。
    # 接口鉴权真正生效的是 ``core/auth.py`` 的依赖；角色管理页不存在，
    # 留着只会让人以为 RBAC 有入口。守卫：``tests/test_permissions.py``。
    # ---- W34 记忆导出（第 119 轮删除） ----
    # ``ShortTermMemory.to_list`` / ``MemoryManager.clear_short_term`` 零消费；
    # 记忆页读的是 ``get_history()``。守卫：``tests/test_memory.py``。
    # ---- W35 多模态表格/工厂整簇（第 119 轮删除） ----
    # ``TableProcessor`` / ``ModalityFactory`` / ``process_image`` / ``process_table``
    # 只被 ``tests/test_multimodal.py`` 用；真实链路是 ``services/`` 的表格解析，
    # 图片走 ``ImageProcessor``。模态枚举随之只剩 ``IMAGE``。
    # ---- W36 运行时三处（第 119 轮删除 / 接线 / 存档） ----
    # ``RunContext.remember`` / ``.snapshot``、``EventRecorder.of_type`` 删除（零消费）；
    # ``AgentRuntime.aresume`` 接线成 ``POST /api/runtime/runs/{run_id}/resume``；
    # ``BudgetGuard.remaining_steps`` 接进 ``to_dict()``（恢复页要看剩多少步）；
    # ``Span.add_event`` 存档：唯一消费者是 OTLP 测试夹具，生产导出自己拼事件。
    "app.runtime.tracing.Span.add_event": "W36 · 存档：**测试夹具钩子**（``tests/test_otlp_export.py`` "
                                          "拿它造一条 span 事件）；生产导出链路自己拼事件，"
                                          "不算消费者是判据 6 的口径",
    # ---- W37 工作流定义读取（第 119 轮删除） ----
    # ``LangGraphEngine.get_definition`` 零消费；``list_workflows`` 用的是内部
    # ``self.definitions``，工作流页读的是别处。守卫：``tests/test_workflow_versions.py``。
    # ==== 以下 39 条由收紧后的判据（去掉 ``classmethod``/``staticmethod``/``dataclass``
    # 三个假豁免词 + ``__all__`` 字符串不再算使用）在本轮收尾时新增检出，逐条登记 ====
    # ---- W43 异常工厂四条出口（第 132 轮已接线，登记同轮撤条） ----
    # ``auth`` 中间件的 401 / 403 与 ``rate_limit`` 的 429 现在都由工厂构造
    # （``to_response(headers=..., extra=...)``），检索调试接口的失败改抛
    # ``retrieval_error``。守卫：``tests/test_auth.py`` / ``tests/test_rate_limit.py`` /
    # ``tests/test_api.py::TestRetrievalDebugAPI`` / ``tests/test_exception_contract.py``。
    # ---- W45 观测埋点整族（第 117 轮已接线，登记同轮撤条） ----
    # 七个 track_* 分别接进请求日志中间件（路由模板标签）、检索入口、两套模型
    # ``acomplete``、两条工具执行路径、``AgentRunner.run``（未知模式记 unknown）、
    # 内存/Redis 两个 ``get``；三个 ``monitor_*`` 装饰器是第二套埋点写法，删除。
    # 守卫：``tests/test_prometheus_collaboration.py`` 的五个真实入口用例 +
    # ``tests/test_api.py::test_requests_are_counted_by_route_template``。
    # ---- W46 消息队列整族（第 130 轮已删） ----
    # 取证：``publish_event / publish_task / MessageQueue.publish`` 在生产面零调用，
    # ``MessageQueue.start()`` 从未被调，订阅表为空 —— 企业页显示的队列永远是 0 条。
    # 处置：**删**整模块。没有异步事件链路要承载，内存队列只是给界面提供三个假零；
    # 企业接口改在 ``message_queue.enabled = false`` 里如实说明「未启用」。
    # ---- W47 限流便捷层（第 129 轮已删：全站只留 middleware 那一套） ----
    # 取证：真正生效的是 ``app/middleware/rate_limit.py`` 的 ``store.is_allowed(...)``；
    # ``app/enterprise/rate_limiter.py`` 那份全仓零调用方，只有 ``get_stats()`` 被企业页读，
    # 于是页面永远是 0。第 129 轮删除该模块，企业页改读中间件自记的 ``RateLimitMetrics``。
    # 守卫：``tests/test_enterprise_surfaces.py``。
    # ---- W48 数据库会话便捷层（第 130 轮处置完毕） ----
    # 取证：``app/main.py`` 的启动装配自己调 ``DatabaseFactory.initialize()`` + ``upgrade_database()``；
    # ``get_db_session()`` 零消费、``get_read_session()`` / ``get_write_session()`` 背后那只
    # ``DatabaseManager`` 的 ``initialize()`` 从未被调用（读写引擎都是 ``None``）。
    # 处置：三个便捷函数与第二套 ``enterprise/database.py`` 同轮删除；
    # ``init_database()`` 保留 —— 唯一消费者是 ``scripts/init_db.py``，脚本用不算生产消费者。
    "app.core.database.init_database": "W48 · 存档：唯一消费者是 ``scripts/init_db.py``（生产链路走 "
                                       "``app/main.py`` 自己的装配）。脚本不算生产消费者是判据 6 的口径，"
                                       "故在此写明「脚本用」",
    # ---- W49 配置便捷层（第 131 轮处置完毕） ----
    # 取证：``get_coordinator`` 已在第 118 轮随第二套智能体栈删除；``cached`` 装饰器
    # 只有 ``tests/test_core_cache.py`` 在用，生产缓存点各自手写 ``cache.get/set``。
    # 处置：删 ``cached``（连同 `_StubCache` 与 3 条用例）；``get_config_section`` 保留 ——
    # 它是测试夹具钩子，生产侧用 ``get_config()`` 拿整份。
    "app.core.config.get_config_section": "W49 · 存档：**测试夹具钩子**（``tests/test_config.py``、"
                                          "``test_config_is_consumed.py`` 用它读段）。生产侧用 "
                                          "``get_config()`` 拿整份",
    # ---- W50 评测取数入口（第 131 轮处置完毕） ----
    # 取证：``judge_answer`` 只有测试在用，实验端点走 ``compare_runs`` 比较既有分数，
    # 答案质量评分另有 ``rag_evaluator``（有模型时精判、无模型时标 heuristic）；
    # ``load_cases`` 只有测试与文档示例在用，``/api/runtime/evaluate`` 收的是请求体里的用例。
    # 处置：两个入口同轮删除；``EvalCase.from_dict`` 仍是 API 的取数路径。
    # ---- W51 定义了但没人构造的类型（第 131 轮处置完毕） ----
    # 处置：``BaseTool.to_schema()`` 现在实例化 ``ToolSchema``（name 必须非空）；
    # ``ToolRegistry.execute_tool()`` 把工具内部异常包成 ``ToolExecutionError``。
    # 守卫：``tests/test_tools.py``、``tests/test_symbol_ruler.py``。
    # ---- W52 OTLP 校验器（第 131 轮处置完毕） ----
    # 处置：``export_trace()`` 在推送前调 ``validate_otlp()``，不合规直接返回
    # ``exported=False`` + ``validation_errors``，坏载荷不再发出去。
    # 守卫：``tests/test_otlp_export.py``。
    # ---- W32 追加：迁移侧 ----
    "app.core.migrations.MigrationError": "W32 · 存档：消费者是 ``scripts/db_migrate.py`` 与 "
                                          "``tests/test_migrations.py``；``app/`` 里只有定义模块"
                                          "自己 raise，外部捕获在 CLI。同上一条口径：脚本不算生产消费者",
    # ---- W70 跨副本缓存失效（第 127 轮） ----
    # ``shared_revision`` 的 ``current``/``bump``/``revision_path`` 都是活的
    # （``core/auth.py`` 查/推版本号、``monitor_api`` 贴出文件路径给运维核对），
    # 只有 ``reset_memo`` 是**纯测试/排障钩子**：让「进程内记忆的那 1 秒」
    # 在用例里当场过期，好把跨副本失效压进一次断言。同 ``reset_cache`` 口径 ——
    # 在此写明「夹具用」，不拿它冒充链路。
    "app.core.shared_revision.reset_memo": "W70 · 存档：**测试夹具钩子**"
                                           "（``tests/test_multi_replica_state.py`` 与取证脚本 "
                                           "``.iteration-refinement/cache_replica_probe.py`` 用它"
                                           "跳过进程内记忆窗口）。不算消费者是判据 6 的口径",
}

_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

#: 模块体伪节点用的「符号名」：装配语句（``app = FastAPI(lifespan=lifespan)``）不在任何
#: 函数里，必须有一个**恒活**的调用者替它们说话，否则被装配引用的定义会全被判死。
#: 尖括号保证它撞不上任何合法标识符，也就永远不会被当成「参与判定的定义」。
_MODULE_BODY = "<module-body>"


def _collect(node: ast.AST) -> dict[str, set[str]]:
    """一棵子树里的「使用」，按**能不能归到别人头上**分成三摞。

    ``import`` 本身不算使用（口径同第 115 轮 M666：再导出是**转手**）；
    只收使用节点（``Name``/``Attribute``/装饰器/注解/关键字参数）
    外加**字符串字面量里的词**（动态派发、权限码、配置键都靠名字写在字符串里）。

    三个集合的分工（第 116 轮为了压掉两类假阳性才拆开的）：

    * ``bare``：**裸名字**使用（``clean_text(...)``）。Python 的作用域规则是
      「本地绑定优先」，所以它只能算「本文件自己那个 ``clean_text``」的消费者，
      除非本文件并没有定义这个名字；
    * ``foreign``：**接收者不是 ``self``/``cls``** 的属性使用（``circuit_manager.get_all_stats()``、
      ``runtime.registry.list()``）。接收者是别的对象 → 这份使用**可以**归到别的模块头上，
      于是「两个文件各有一个 ``health_check``」不再互相吞掉（同名撞车那一类）；
    * ``own``：``self.x`` / ``cls.x`` —— 只在**同文件调用链**里算，跨文件一律不算
      （``self.`` 指的是本类，拿它去证明别处的同名符号有人调，是假绿）。

    **别名要折回原名**（第 116 轮取证当场撞到的假阳性之一）：
    ``app/api/auth_api.py`` 写的是 ``from ..middleware.auth import auth_status as _status``，
    调用点是 ``_status()`` —— 只按名字匹配就会把「其实有人在调」的
    ``middleware.auth.auth_status`` 判成死码。做法：先收使用点，
    再用本文件的 ``import … as 别名`` 映射折回原名。
    转手仍然不算：``from x import y as z`` 之后没有任何地方用 ``z``，映射就不会被触发。
    """
    res: dict[str, set[str]] = {"bare": set(), "foreign": set(), "own": set()}
    aliases: dict[str, str] = {}
    # ``__all__ = ['Ghost']`` 里的那个字符串是**转手清单**，不是使用点 ——
    # 不剥掉它，「父包再导出 + ``__all__`` 点名」就能把死符号洗白（M666 那条口径的续集）。
    skip: set[int] = set()
    for n in ast.walk(node):
        if isinstance(n, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "__all__" for t in n.targets):
            skip |= {id(c) for c in ast.walk(n.value)
                     if isinstance(c, ast.Constant) and isinstance(c.value, str)}
    for child in ast.walk(node):
        if isinstance(child, ast.ImportFrom):
            for a in child.names:
                if a.asname:
                    aliases[a.asname] = a.name
            continue
        if isinstance(child, ast.Import):
            for a in child.names:
                if a.asname:
                    aliases[a.asname] = a.name.split(".")[0]
            continue
        if isinstance(child, ast.Name):
            res["bare"].add(child.id)
        elif isinstance(child, ast.Attribute):
            recv = child.value
            is_own = isinstance(recv, ast.Name) and recv.id in {"self", "cls"}
            res["own" if is_own else "foreign"].add(child.attr)
        elif (isinstance(child, ast.Constant) and isinstance(child.value, str)
                and id(child) not in skip):
            # 字符串里的词是**弱证据**，两类上下文都给算（宁可放行，不许误杀）
            words = set(_IDENT.findall(child.value))
            res["bare"] |= words
            res["foreign"] |= words
    fold = lambda s: {aliases.get(n, n) for n in s} | s  # noqa: E731
    return {k: fold(v) for k, v in res.items()}


def _merge_uses(*uses: dict[str, set[str]]) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {"bare": set(), "foreign": set(), "own": set()}
    for u in uses:
        for k, v in u.items():
            out[k] |= v
    return out


def _chain_names(uses: dict[str, set[str]]) -> set[str]:
    """同文件调用链上「这个名字出现过」—— 三种上下文全部计入（链内不需要区分归属）。"""
    return uses["bare"] | uses["foreign"] | uses["own"]


def _defines(tree: ast.Module) -> set[str]:
    """本文件**自己绑定**的名字：函数/类/方法名、模块级赋值与注解目标。

    用来判「同名撞车」（第 116 轮取证的第三条假阳性）：
    ``app/rag/indexing.py`` 自己定义了 ``clean_text`` 并调用它，那份使用**不是**
    ``app/utils/helpers.py`` 里同名函数的消费者 —— 按裸名字匹配会把两个不同符号洗成一个。
    """
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.add(node.name)
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name):
                    out.add(t.id)
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)) and isinstance(node.target, ast.Name):
            out.add(node.target.id)
    return out


def _import_pairs(tree: ast.Module) -> set[tuple[str, str]]:
    """``(来源模块串, 被导入名)`` 对 —— 同名撞车时仍认得出真实消费。

    只有当文件 G 确实**从 F 那一侧**导入了名字 ``n``，G 里对 ``n`` 的使用才算
    ``F.n`` 的消费者；否则按 ``_defines`` 判为「G 自己的 ``n``」。
    """
    out: set[tuple[str, str]] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for a in node.names:
                out.add((node.module or "", a.name))
        elif isinstance(node, ast.Import):
            for a in node.names:
                out.add((a.name, ""))
    return out


def production_pool(app_dir: Path | None = None) -> tuple[dict[str, dict], list[tuple[str, str]]]:
    """生产面「谁被用到」的索引：``路径 -> 索引``；读不出来的进第二个返回值。"""
    app_dir = app_dir or APP
    root = app_dir.parent
    pool: dict[str, dict] = {}
    unread: list[tuple[str, str]] = []
    patterns = ("app/**/*.py", "templates/**/*.html", "config/**/*.yaml", "*.yaml")
    seen: set[Path] = set()
    for pat in patterns:
        for p in sorted(root.glob(pat)):
            if p in seen or "__pycache__" in p.parts:
                continue
            seen.add(p)
            rel = p.relative_to(root).as_posix()
            try:
                text = p.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                unread.append((rel, type(exc).__name__))
                continue
            if p.suffix == ".py":
                try:
                    tree = ast.parse(text)
                except SyntaxError as exc:
                    unread.append((rel, f"SyntaxError:{exc.lineno}"))
                    continue
                uses = _collect(tree)
                pool[rel] = {
                    "used": uses["bare"] | uses["foreign"],
                    "bare": uses["bare"],
                    "foreign": uses["foreign"],
                    "own": uses["own"],
                    "defines": _defines(tree),
                    "imports": _import_pairs(tree),
                }
            else:
                # 非 Python（界面与 yaml）：没有 AST 可用，按词法取标识符，无本地绑定可言
                words = set(_IDENT.findall(text))
                pool[rel] = {"used": words, "bare": words, "foreign": words, "own": set(),
                             "defines": set(), "imports": set()}
    return pool, unread


def public_symbols(tree: ast.Module) -> list[tuple[str, ast.AST, ast.ClassDef | None]]:
    """模块里**参与判定**的定义：顶层公开类/函数，加上公开类下的公开方法。

    ``__init__`` 与下划线开头的都跳过：前者由 ``type(...)`` 间接调用、后者是内部细节，
    按名字找消费者必然假阳性（第 115 轮 #005 那 5 条病之一就是小写单例）。
    第三个返回值是**所属类**（方法是才有），供调用方判「框架协议方法」。
    """
    items: list[tuple[str, ast.AST, ast.ClassDef | None]] = []
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if node.name.startswith("_"):
            continue
        items.append((node.name, node, None))
        if isinstance(node, ast.ClassDef):
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                        and not sub.name.startswith("_"):
                    items.append((f"{node.name}.{sub.name}", sub, node))
    return items


def chain_nodes(tree: ast.Module) -> list[tuple[str, ast.AST, bool]]:
    """同文件调用链上的**全部**定义：公开的要判，私有/魔术的只当调用者。

    为什么私有函数也要进链：``_内部辅助()`` 调了某个公开函数，而 ``_内部辅助`` 自己
    被一个活着的方法调用 —— 只把「公开定义」当调用者，这条链就断了，
    被调用的那个公开函数会被误报成死码。

    调用者用的是**整个定义节点**（含函数签名的类型注解、默认值与装饰器）：
    ``async def chat(body: ChatRequest)`` 里 ``ChatRequest`` 就写在签名上，
    只看语句体会把几十个请求模型全判成死码（第 116 轮立尺当场量到 80 条这种假阳性）。
    """
    out: list[tuple[str, ast.AST, bool]] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.append((node.name, node, not node.name.startswith("_")))
        elif isinstance(node, ast.ClassDef):
            out.append((node.name, node, not node.name.startswith("_")))
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    out.append((f"{node.name}.{sub.name}", sub, not sub.name.startswith("_")))
    return out


def _base_names(cls: ast.ClassDef) -> set[str]:
    res: set[str] = set()
    for b in cls.bases:
        if isinstance(b, ast.Name):
            res.add(b.id)
        elif isinstance(b, ast.Attribute):
            res.add(b.attr)
    return res


def is_protocol_method(cls: ast.ClassDef | None, last: str) -> bool:
    """框架协议方法：由框架在运行时调用的固定签名方法，链路里不会有显式调用点。

    只认「**继承自已知基类** 且 **方法名在协议表里**」这一对组合 ——
    单独按名字豁免（例如「所有 ``dispatch`` 都放行」）等于给任何自造的同名方法开后门。
    """
    return bool(cls is not None
                and last in PROTOCOL_METHODS
                and _base_names(cls) & MIDDLEWARE_BASES)


def decorated_names(node: ast.AST) -> set[str]:
    """取装饰器名字（``@x.y(...)`` 取 ``y``，``@y(...)`` 取 ``y``）。"""
    out: set[str] = set()
    for d in getattr(node, "decorator_list", []):
        f = d.func if isinstance(d, ast.Call) else d
        if isinstance(f, ast.Attribute):
            out.add(f.attr)
        elif isinstance(f, ast.Name):
            out.add(f.id)
    return out


def _used_by_other_file(idx: dict, dotted: str, last: str) -> bool:
    """跨文件消费者判定。三类证据，两种否决：

    * ``foreign``（``obj.name()``，接收者不是 self/cls）→ 直接放行，**即使**该文件自己
      也有同名定义：``app/api/enterprise_api.py`` 的 ``audit_logger.get_stats()`` 与
      ``usage_ledger.get_stats()`` 分别是两个模块的真消费者，不能因同名互相吞掉；
    * ``own``（``self.name`` / ``cls.name``）→ 只有当该文件**确实从 F 导入过东西**
      才放行（继承/混入的常见形态：子类在别的文件里读基类声明的字段或方法）；
    * ``bare`` 且本文件没绑定过这个名字 → 放行；
    * ``bare`` 且本文件自己绑定了同名符号 → 只有确实从 F 导入了**这个名字**才放行
      （``app/rag/indexing.py`` 的 ``clean_text`` 是它自己那份，不能替
      ``app/utils/helpers.py`` 的同名函数背书）。
    """
    from_f = any(src and (dotted == src or dotted.endswith("." + src))
                 for src, _nm in idx["imports"])
    if last in idx["foreign"]:
        return True
    if last in idx["own"] and from_f:
        return True
    if last not in idx["bare"]:
        return False
    if last not in idx["defines"]:
        return True
    return any(nm == last and src and (dotted == src or dotted.endswith("." + src))
               for src, nm in idx["imports"])


def _unreachable_handlers(tree: ast.Module) -> list[tuple[int, str]]:
    """同层级被前一条 handler **全覆盖**的后继分支 —— 永远走不到的代码（W41/W44 那一族）。

    ``except BaseException: raise`` 写在 ``except Exception as e: 转成业务异常`` **之前**，
    Python 按顺序匹配，后面那条就再也不执行：**日志不写、错误码降级、500 顶掉 400**，
    而门 A 依旧全绿（第 116 轮在 ``app/api/skills_api.py`` 与 ``app/api/model_api.py``
    共 7 处量到）。

    「全覆盖」只认两种裸名字，并且要求这个名字**不是**本文件导入的业务异常基类：
    ``app/core/exceptions.py`` 的 ``BaseException`` 与内置同名，全项目 195 处
    ``except BaseException`` 是**对的**（它们所在文件 import 过那份业务基类），
    7 处是错的（没 import，指的是内置那个）。判据只看这一份 import 的差别。
    """
    bound = {a.asname or a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)
             for a in n.names}
    bound |= {(a.asname or a.name).split(".")[0]
              for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    out: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Try) or len(node.handlers) < 2:
            continue
        for i, h in enumerate(node.handlers[:-1]):
            if isinstance(h.type, ast.Name) and h.type.id in {"BaseException", "Exception"} \
                    and h.type.id not in bound:
                out.append((h.lineno, h.type.id))
    return out


def scan(app_dir: Path | None = None) -> dict:
    """量一遍：返回检出集合与全部读数（供 ``main()`` 与守卫测试共用）。

    「有没有消费者」分两步判：

    1. **跨文件**：生产面里除定义文件之外，有没有**用**到这个名字
       （``_used_by_other_file``：含别名折回与同名撞车否定）；
    2. **同文件链（fixpoint）**：没有跨文件消费者时，看同文件里**谁调它** ——
       调用者自己活着（跨文件有人调、或由框架派发）才算把它救活。
       这条 fixpoint 挡的是两种相反的病：
       * 「同文件出现过就放行」→ ``flatten_dict`` 那种**只调用自己**（递归）的会漏；
       * 「同文件调用一概不算」→ ``BaseSkill.validate_parameters`` 那种
         「由同类里活着的方法调用」的会被误报。
    """
    app_dir = app_dir or APP
    root = app_dir.parent
    mod_files, edges = graph.build_graph(app_dir)
    reach = graph.with_ancestors(
        graph.reachable_from_entrypoints(mod_files, edges, app_dir.name), mod_files
    )
    pool, unread = production_pool(app_dir)

    info: dict[str, tuple[str, str, dict[str, set[str]], bool]] = {}
    live: set[str] = set()
    unreachable: list[str] = []
    n_symbols = 0
    n_protocol = 0
    for name, path in sorted(mod_files.items()):
        if name not in reach:
            continue
        rel = path.relative_to(root).as_posix()
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, SyntaxError) as exc:
            unread.append((rel, type(exc).__name__))
            continue
        unreachable.extend(f"{rel}:{lineno}({hname})"
                           for lineno, hname in _unreachable_handlers(tree))
        owners = {n.name: n for n in tree.body if isinstance(n, ast.ClassDef)}
        judged = {f"{name}.{dname}" for dname, _n, _p in public_symbols(tree)}
        # 模块体本身是**永远活着**的调用者：``app = FastAPI(lifespan=lifespan)``
        # 这类装配语句不在任何函数里，按「只有活调用者才算数」的链规则会把
        # 它引用的 ``lifespan`` 判成死码（立尺当场撞到的假阳性）。
        module_key = f"{name}.{_MODULE_BODY}"
        body_nodes = {n for n in tree.body
                      if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}
        body_uses = _merge_uses(*[_collect(n) for n in body_nodes]) if body_nodes else \
            {"bare": set(), "foreign": set(), "own": set()}
        info[module_key] = (rel, _MODULE_BODY, body_uses, False)
        live.add(module_key)
        for dname, dnode, _public in chain_nodes(tree):
            key = f"{name}.{dname}"
            last = dname.split(".")[-1]
            owner = owners.get(dname.split(".")[0]) if "." in dname else None
            info[key] = (rel, last, _collect(dnode), key in judged)
            if key not in judged:
                continue
            n_symbols += 1
            if is_protocol_method(owner, last) and not decorated_names(dnode) & FRAMEWORK_DECOS:
                n_protocol += 1
            if decorated_names(dnode) & FRAMEWORK_DECOS or is_protocol_method(owner, last):
                live.add(key)  # 框架派发的定义本身就是活根，也能当同文件链的调用者
                continue
            if any(_used_by_other_file(idx, name, last)
                   for other, idx in pool.items() if other != rel):
                live.add(key)

    per_file: dict[str, list[str]] = {}
    for key, (rel, _last, _b, _j) in info.items():
        per_file.setdefault(rel, []).append(key)
    changed = True
    while changed:
        changed = False
        for key, (rel, last, _body, _judged) in list(info.items()):
            if key in live:
                continue
            for caller in per_file.get(rel, []):
                # 「调用者得先活着」顺带挡递归：没活的名字救不了任何人，包括它自己。
                if caller not in live:
                    continue
                if last in _chain_names(info[caller][2]):
                    live.add(key)
                    changed = True
                    break
    dead = {k: info[k][0] for k in sorted(info) if info[k][3] and k not in live}
    return {
        "dead": dead,
        "unread": unread,
        "unreachable": unreachable,
        "n_symbols": n_symbols,
        "n_protocol": n_protocol,
        "n_pool_files": len(pool),
        "n_reachable": len(reach),
        "n_modules": len(mod_files),
    }


def self_check(app_dir: Path | None = None) -> list[str]:
    """合成一棵小树，把本轮定下的每一条判据**正反各量一次**。

    自检的规矩：每条判据都要有一个「该报的」和一个「不该报的」，
    否则规则改坏了也照样绿（第 116 轮这条尺子自己被推翻重写过四次，
    每一次都是靠这里少写的一侧才发现的）。八条：

    1. **转手不算使用**（M666 口径）：只被 ``__init__`` ``import`` 走的名字仍是死码；
    2. **真消费者**：模块体里真的调用/引用了它 → 不许报；
    3. **同文件链 fixpoint**：活着的方法调它 → 不许报；**死码调它** → 必须报；
    4. **递归不算消费者**：只调用自己的函数必须报（否则任何自调用都能自救）；
    5. **同名撞车否定**：别处有一份同名函数和同名调用，不能替这一份背书；
    6. **框架豁免只认派发者**：路由装饰器与 ``@property`` 放行，
       ``@classmethod`` 这种**绑定形式**照旧要判（本轮收紧的那一刀）；
    7. **模块体装配语句是恒活调用者**：``APP = make_app(lifespan=lifespan)`` 救活 ``lifespan``；
    8. **不可达 ``except``**：宽 handler 写在后面的 handler 之前要报，
       但当本文件 ``import`` 过同名业务基类时**不许报**（全项目 195:7 的那份差别）。
    """
    problems: list[str] = []
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        app = root / "app"
        app.mkdir(parents=True)
        files = {
            # 入口：模块体装配 + 真消费者 + 被再导出的转手清单
            "__init__.py": "",
            "core.py": "class BaseException(Exception):\n    pass\n",
            "main.py": (
                "from .pkg import impl\n"
                "from .hooks import views\n"
                "from . import bad, good\n\n\n"
                "def make_app(**kw):\n    return kw\n\n\n"
                "def dupe():\n    return '入口自己那份'\n\n\n"
                "APP = make_app(lifespan=impl.lifespan, box=views.Box)\n"
                "RESULT = (impl.wired(), dupe(), bad.swallow, good.swallow)\n"
            ),
            "pkg/__init__.py": "from . import impl\n\n__all__ = ['impl']\n",
            "pkg/impl.py": (
                # wired：main 真调用 → 活；lifespan：只被模块体装配引用 → 活（判据 7）
                "def wired():\n    return internal_only()\n\n\n"
                "def internal_only():\n    return 1\n\n\n"
                "def lifespan():\n    return None\n\n\n"
                # self_recursive：只调自己 → 必须报（判据 4）
                "def self_recursive():\n    return self_recursive()\n\n\n"
                # orphan_root/orphan_leaf：死码调死码 → 两个都要报（判据 3 的反面）
                "def orphan_root():\n    return orphan_leaf()\n\n\n"
                "def orphan_leaf():\n    return 1\n\n\n"
                # 转手：只出现在 pkg/__init__ 与 __all__ 里 → 必须报（判据 1）
                "class Ghost:\n    pass\n\n\n"
                # 只被**本文件模块体**引用：装配语句不在任何函数里，
                # 没有「恒活的模块体调用者」就会把它误报（判据 7）
                "def assembled_by_body():\n    return 1\n\n\n"
                "BODY = [assembled_by_body]\n\n\n"
                # 同名撞车：views 里有一份同名 dupe 并被调用，不能替这份背书（判据 5）
                "def dupe():\n    return 'impl 那份没人调'\n\n\n"
                # @classmethod 不是派发者 → 必须报（判据 6 的反面）
                "class Carrier:\n"
                "    @classmethod\n"
                "    def from_json(cls, raw):\n"
                "        return cls()\n\n\n"
                "def unused_attr_host():\n    return Ghost\n"
            ),
            "hooks/__init__.py": "from . import views\n",
            "hooks/views.py": (
                "from functools import wraps\n\n\n"
                "class Router:\n"
                "    def get(self, path):\n"
                "        return wraps(lambda f: f)\n\n\n"
                "router = Router()\n\n\n"
                # 路由装饰器 + @property：框架派发 → 不许报（判据 6）
                "@router.get('/x')\ndef read_item():\n    return 1\n\n\n"
                "class Box:\n"
                "    @property\n"
                "    def label(self):\n"
                "        return 'ok'\n\n\n"
                "def uses_router_name():\n    return read_item\n"
            ),
            # 不可达 handler：没 import 业务基类，宽 handler 抢在后面那条之前 → 要报
            "bad/__init__.py": "from .swallow import swallow\n",
            "bad/swallow.py": (
                "def swallow():\n"
                "    try:\n"
                "        return 1\n"
                "    except BaseException:\n"
                "        raise\n"
                "    except Exception as exc:\n"
                "        return exc\n"
            ),
            # 同一形状，但 BaseException 是本文件导入的业务基类 → 不许报
            "good/__init__.py": "from .swallow import swallow\n",
            "good/swallow.py": (
                "from ..core import BaseException\n\n\n"
                "def swallow():\n"
                "    try:\n"
                "        return 1\n"
                "    except BaseException:\n"
                "        raise\n"
                "    except Exception as exc:\n"
                "        return exc\n"
            ),
        }
        for rel, body in files.items():
            (app / rel).parent.mkdir(parents=True, exist_ok=True)
            (app / rel).write_text(body, encoding="utf-8")
        got = scan(app)
        dead = set(got["dead"])

        must_dead = {
            "app.pkg.impl.Ghost": "只被 __init__ 与 __all__ 转手（判据 1）",
            "app.pkg.impl.dupe": "别处的同名调用不能替它背书（判据 5）",
            "app.pkg.impl.self_recursive": "只调用自己不算消费者（判据 4）",
            "app.pkg.impl.orphan_root": "调用者自己也死了（判据 3 反面）",
            "app.pkg.impl.orphan_leaf": "被死码调用不算活着（判据 3 反面）",
            "app.pkg.impl.Carrier.from_json": "@classmethod 是绑定形式，不是派发者（判据 6 反面）",
        }
        for key, why in must_dead.items():
            if key not in dead:
                problems.append(f"自检失败：{key} 没被检出 —— {why}")
        must_alive = {
            "app.pkg.impl.wired": "被入口真调用（判据 2）",
            "app.pkg.impl.internal_only": "被活着的方法同文件调用（判据 3）",
            "app.pkg.impl.lifespan": "只被入口模块体装配语句引用（判据 7）",
            "app.pkg.impl.assembled_by_body": "只被**本文件**模块体引用（判据 7 的同文件侧）",
            "app.hooks.views.read_item": "路由装饰器由框架派发（判据 6）",
            "app.hooks.views.Box.label": "@property 由属性访问派发（判据 6）",
            "app.main.dupe": "入口自己那份同名函数被模块体调用（判据 5 的另一侧）",
        }
        for key, why in must_alive.items():
            if key in dead:
                problems.append(f"自检失败：{key} 被误报成死码 —— {why}")

        hits = [h for h in got["unreachable"] if h.startswith("app/bad/")]
        if len(hits) != 1:
            problems.append(f"自检失败：不可达 except 应报 1 处，实报 {hits}（判据 8 敏感性）")
        missed = [h for h in got["unreachable"] if h.startswith("app/good/")]
        if missed:
            problems.append(f"自检失败：导入过业务基类的文件被误报 {missed}（判据 8 特异性）")
        if got["unread"]:
            problems.append(f"自检失败：合成树里有读不出来的文件 {got['unread']}")
        if not dead:
            problems.append("自检失败：合成树里一个死符号都没检出（敏感性 —— 尺子可能整段失灵）")
    return problems


def main() -> int:
    ruler = Ruler("unwired_symbols", MIN_CHECKS)
    if "--self-check" in sys.argv:
        problems = self_check()
        if problems:
            for p in problems:
                print(f"  **失败** {p}")
            print("  尺子自检失败 —— 下面的结论不可采信")
            return 2
        print("  尺子自检 通过（敏感性 + 特异性 + 转手不算使用 + 框架豁免）")
        return 0

    problems = self_check()
    if problems:
        for p in problems:
            print(f"  **失败** {p}")
        print("  尺子自检失败 —— 下面的结论不可采信")
        return 2
    print("  尺子自检 通过（敏感性 + 特异性 + 转手不算使用 + 框架豁免）")

    got = scan()
    dead = set(got["dead"])
    names = set(DEAD_SYMBOLS)
    new_bad = sorted(dead - names)
    stale = sorted(names - dead)

    print(f"扫描范围：已接线模块里的公开定义 {got['n_symbols']} 个 · "
          f"生产面文件 {got['n_pool_files']} 个 · 检出零消费者 {len(dead)} 个（登记表 {len(names)} 条）")

    ruler.check(not got["unread"], "读不出来的文件数（必须为 0）",
                f"{len(got['unread'])} 个" + ("：" + "、".join(f"{p}({e})" for p, e in got["unread"][:5]) if got["unread"] else ""))
    ruler.check(got["n_modules"] == MEASURED_MODULES,
                "app/ 模块数 == C 尺子登记值（同一口径，不许各抄一份）",
                f"{got['n_modules']} 个（登记 {MEASURED_MODULES}）")
    ruler.check(got["n_reachable"] == MEASURED_REACHABLE,
                "可达模块数 == C 尺子登记值（图塌了时「没有死符号」与「什么都没读到」同形）",
                f"{got['n_reachable']} 个（登记 {MEASURED_REACHABLE}）")
    ruler.check(got["n_symbols"] >= MEASURED_SYMBOLS, "参与判定的符号数（非空性下限）",
                f"{got['n_symbols']} 个（下限 {MEASURED_SYMBOLS}）")
    ruler.check(len(FRAMEWORK_DECOS) == MEASURED_DECO_EXEMPT, "框架豁免表条数（静默加词要过目）",
                f"{len(FRAMEWORK_DECOS)} 个（登记 {MEASURED_DECO_EXEMPT}）")
    ruler.check(got["n_protocol"] == MEASURED_PROTOCOL, "框架协议方法豁免数（中间件个数变了要过目）",
                f"{got['n_protocol']} 个（登记 {MEASURED_PROTOCOL}）")
    ruler.check(len(dead) == MEASURED_DEAD, "零消费者符号条数（登记值）",
                f"{len(dead)} 个（登记 {MEASURED_DEAD}）")
    ruler.check(not new_bad, "新的「接通了却没人调」的符号（不在登记表，必须为 0）",
                f"{len(new_bad)} 个" + ("：" + "、".join(new_bad[:12]) if new_bad else ""))
    ruler.check(not stale, "登记表里已失效的条目（清单腐烂，必须为 0）",
                f"{len(stale)} 条" + ("：" + "、".join(stale[:12]) if stale else ""))
    ruler.check(not got["unreachable"], "不可达 except 分支（宽 handler 抢在后面 handler 之前，必须为 0）",
                f"{len(got['unreachable'])} 处"
                + ("：" + "、".join(got["unreachable"][:12]) if got["unreachable"] else ""))

    if "--list" in sys.argv:
        print("\n[逐条零消费者符号]")
        for d in sorted(dead):
            print(f"  · {d}  {DEAD_SYMBOLS.get(d, '**未登记**')}")

    return ruler.finish()


if __name__ == "__main__":
    # 拼错的开关必须当场报错：只打一行用法再照常跑完，会让调用方读到 0（绿）。
    _unknown = [a for a in sys.argv[1:] if a not in ("--self-check", "--list")]
    if _unknown:
        print(f"参数错误：未知参数 {_unknown[0]}（用法：{Path(__file__).name} [--self-check] [--list]）")
        sys.exit(2)
    sys.exit(main())
