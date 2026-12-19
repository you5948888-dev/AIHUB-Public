"""变异检验：把每一处修复**退回旧写法**，确认对应守卫真的会失败。

守卫若对旧代码也全绿，就等于没守住任何东西。
本脚本逐条应用变异 → 跑指定用例 → 还原，最后打印表格。
"""

import io
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts._ui_ruler import EXIT_NO_ENV, child_pythonpath  # noqa: E402

#: 解释器**可被环境变量覆盖**（第 77 轮：让这把尺子能接进 CI）。
#:   本机 = 托管 Python（不设变量即保持原样）；
#:   CI   = `AF_PY=python` + 已装的 site-packages，只需仓库根可 import。
#: 原先把 Windows 路径写死，等于给这把尺子判了「只在本机跑」——
#: 而「501 条变异只在本机跑」正是那一轮要修的病。
_WIN_PY = r"C:\Users\admin\.workbuddy-ai\binaries\python\versions\3.13.12\python.exe"
try:
    _MANAGED = Path(_WIN_PY).exists()
except OSError:
    # 第 218 轮：挂载点不可信时 ``exists()`` 抛 WinError 44（而不是返回 False），
    # 于是一把「只验锚点」的尺子在**导入期**就崩，锚点一条都没验成。
    # 探测失败一律当「没有托管解释器」，退回 ``sys.executable``。
    _MANAGED = False
PY = os.environ.get("AF_PY") or (_WIN_PY if _MANAGED else sys.executable)
#: 依赖口径**照抄调用方那一份**（第 81 轮）。
#:
#: 这里原先自己拼一份「仓库根 + `.pylibs`（仅当托管解释器在）」。问题不在
#: 那个条件写错了，而在**这份判断被抄了 5 遍、只有这一遍是对的**：另外 4 处
#: 无条件掺入 cp313 的 `.pylibs`，于是换了解释器后子进程在**导入期**崩，
#: 而崩溃被记成 rc=1「真有毛病」（第 81 轮取证：门 A 的最后一个红点）。
#: 现在统一走 `child_pythonpath()` —— 不猜口径，也不自己造口径。
#: 子进程环境：**在调用方环境之上只覆盖依赖口径**（第 85 轮修正）。
#:
#: 这里原先是一个**只有 `PYTHONPATH` 与 `PATH` 两个键**的字典 —— 丢掉
#: `SYSTEMROOT` 后，解释器连 `asyncio.windows_events` 都导不进来（实测
#: `OSError: [WinError 10106] 无法加载或初始化请求的服务提供程序`），于是
#: `PY -m pytest` 在**导入期**就崩、退码非 0 —— 而「抓住」的旧判据只看退码，
#: 结果**全量每一条变异都被记成「已抓住」，而一条测试都没跑**。
#: 现在与 `final_sweep.env()` 同法：**只覆盖依赖口径（第 81 轮），其余原样继承**。
ENV = dict(os.environ)
ENV["PYTHONPATH"] = child_pythonpath()

INDEX = ROOT / "templates/index.html"
PPT_API = ROOT / "app/api/ppt_api.py"
TEXT_EXTRACT = ROOT / "app/core/text_extract.py"
UPSTREAM = ROOT / "app/core/upstream.py"
CHAT_API = ROOT / "app/api/chat_api.py"
AGENT = ROOT / "app/runtime/agent.py"
AGENT_API = ROOT / "app/api/agent_api.py"
RUNNER = ROOT / "app/agents/runner.py"
TOOLS_BASE = ROOT / "app/tools/base.py"
EXCEPTIONS = ROOT / "app/core/exceptions.py"
# 第 142 轮：异常正文下发面的单一出口（W93）。
EXCEPTION_HANDLER = ROOT / "app/middleware/exception_handler.py"
WALK = ROOT / "scripts/verify_ui_walk.py"
CONTENT_API = ROOT / "app/api/content_api.py"
MODEL_API = ROOT / "app/api/model_api.py"
HELPERS = ROOT / "app/utils/helpers.py"
PROVIDER_SETTINGS = ROOT / "app/core/provider_settings.py"
WORKFLOW_API = ROOT / "app/api/workflow_api.py"
WORKFLOW_ENGINE = ROOT / "app/workflows/langgraph_engine.py"
RAG_CHAT_API = ROOT / "app/api/rag_chat_api.py"
MONITOR_API = ROOT / "app/api/monitor_api.py"
RAG_EVALUATOR = ROOT / "app/evaluation/rag_evaluator.py"
MODELS_VERIFY = ROOT / "scripts/verify_ui_models.py"
EVAL_API = ROOT / "app/api/evaluation_api.py"
REFLECTION = ROOT / "app/reflection/__init__.py"
CORE_AUTH = ROOT / "app/core/auth.py"
AUTH_MW = ROOT / "app/middleware/auth.py"
CORE_CONFIG = ROOT / "app/core/config.py"
RATE_LIMIT_MW = ROOT / "app/middleware/rate_limit.py"
MAIN_PY = ROOT / "app/main.py"
RUNTIME_HTML = ROOT / "templates/runtime.html"
USER_API = ROOT / "app/api/user_api.py"
SKILLS_API = ROOT / "app/api/skills_api.py"
AUTH_API = ROOT / "app/api/auth_api.py"
CAPTCHA_PY = ROOT / "app/core/captcha.py"
MIDDLEWARE_LOG = ROOT / "app/middleware/request_logging.py"
CORE_CACHE = ROOT / "app/core/cache.py"
RUNTIME_TOOLS = ROOT / "app/runtime/tools.py"
RUNTIME_LLM = ROOT / "app/runtime/llm.py"

# 第 134 轮（W72 运行态跨副本）：取消标记 / 检查点 / 批量任务进度 / 短期记忆。
RUN_SIGNALS = ROOT / "app/runtime/run_signals.py"
RUNTIME_CONTEXT = ROOT / "app/runtime/context.py"
CHECKPOINT_PY = ROOT / "app/runtime/checkpoint.py"
MEMORY_PY = ROOT / "app/memory/__init__.py"

# 第 30 轮新增的锚点
CORE_LOGGER = ROOT / "app/core/logger.py"
SUPPORTED_FORMATS = ROOT / "app/core/supported_formats.py"
INDEXING = ROOT / "app/rag/indexing.py"
VECTORSTORE_SETTINGS = ROOT / "app/core/vectorstore_settings.py"
QUESTION_STORE = ROOT / "app/rag/index_question_store.py"
KB_API = ROOT / "app/api/knowledge_base_api.py"
INDEX_HTML = ROOT / "templates/index.html"
ANALYSIS_SVC = ROOT / "app/services/analysis_service.py"
CONFIG_YAML = ROOT / "config.yaml"
CONFIG_PY = ROOT / "app/core/config.py"

# 第 31 轮新增的锚点（「同一个语义只应有一个来源」）
DATABASE_PY = ROOT / "app/core/database.py"
MIGRATIONS_PY = ROOT / "app/core/migrations.py"
BOOTSTRAP_PY = ROOT / "app/services/bootstrap.py"
MAIN_PY = ROOT / "app/main.py"
INIT_DB_PY = ROOT / "scripts/init_db.py"
BACKUP_DRILL = ROOT / "scripts/backup_restore_drill.py"
CONCURRENCY_DRILL = ROOT / "scripts/concurrency_drill.py"
BILLING_PY = ROOT / "app/enterprise/billing.py"
HTTP_CLIENT_PY = ROOT / "app/core/http_client.py"
LOGS_API = ROOT / "app/api/logs_api.py"
# 第 138 轮：角色可见面守卫自己也是被守的对象（登记表少一行 = 判据少一块）。
TEST_ROLE_VISIBILITY = ROOT / "tests" / "test_role_visibility.py"
# 第 140 轮：后端那份接口清单也是被守的对象（清单少一条 = 收口面积少一块）。
TEST_PERMISSIONS = ROOT / "tests" / "test_permissions.py"
# 第 141 轮：「历史读不出 ≠ 没有运行」这条口径的后端/前端守卫也钉住（守卫少一条 = 说谎回到旧写法）。
TEST_TRACING = ROOT / "tests" / "test_tracing_page.py"
# 第 142 轮：异常正文下发面（W93）的守卫自己也是被守的对象——池子少一行 = 门 B 不跑它。
TEST_SANITIZER = ROOT / "tests" / "test_error_message_sanitizer.py"
LEGACY_CONFIG = ROOT / "config" / "config.yaml"
README_MD = ROOT / "README.md"
VALIDATOR_PY = ROOT / "app/core/validator.py"

# 第 39 轮新增的锚点（「纯静态守卫的普查」）
SGT = ROOT / "scripts/check_static_guard_teeth.py"
CONFIG_SOURCES_TEST = ROOT / "tests" / "test_config_sources_are_singular.py"

# 第 32 轮新增的锚点（守「裁剪体检」这把尺子本身）
CLIP_RULER = ROOT / "scripts/check_clipped_content.py"

# 第 33 轮新增的锚点（给另两把体检尺子补自检）
LIST_RULER = ROOT / "scripts/check_list_contract.py"
FIELD_RULER = ROOT / "scripts/check_field_contract.py"
VERIFY_ALL = ROOT / "scripts/verify_ui_all.sh"
# 第 88 轮新增的锚点：把「起服务」收口到唯一来源，并把 41 页走查接进 CI。
SERVER_LIB = ROOT / "scripts" / "_ui_server.sh"
WALK_SH = ROOT / "scripts" / "verify_ui_walk.sh"
CI_YML = ROOT / ".github" / "workflows" / "ci.yml"

# 第 93 轮（E3 供应链安全）新增的锚点：披露文件 + 依赖更新 + 密钥扫描尺子。
SECURITY_MD = ROOT / "SECURITY.md"
DEPENDABOT_YML = ROOT / ".github" / "dependabot.yml"
SECRET_SCANNER = ROOT / "scripts" / "check_secret_scan.py"
# 第 94 轮（E2 LLM/RAG 评测门禁）：RAG 指标阈值尺子 + CI 接线。
EVAL_GATE = ROOT / "scripts" / "check_eval_gate.py"
# 第 95 轮（E4 可观测性上探）：OTLP 编码器 + 只读/推送路由 + 结构合规尺子。
OTLP_MODULE = ROOT / "app" / "monitoring" / "otlp.py"
RUNTIME_API = ROOT / "app" / "api" / "runtime_api.py"
# 第 138 轮（W77 角色可见面）：人工审核队列所在的 advanced 路由。
ADVANCED_API = ROOT / "app" / "api" / "advanced_api.py"
# 第 138 轮（W78 幽灵探针地址）：扫描器自己也在被扫的文件里，锚点要能把它改瞎。
TEST_READY_PROBE = ROOT / "tests" / "test_ready_probe.py"
# 第 139 轮（W88 运行归属）：owner_id 从模型列 → 序列化 → 运行时 → 控制接口，
# 每一环都只有一行代码在传，断一环围栏就静默失效（行为用例却可能全绿）。
AGENT_RUN_MODEL = ROOT / "app" / "models" / "agent_run.py"
# 第 138 轮：文档尺子的「放行表过期」判据从「本机磁盘」改成「git 索引」，判据本身要有牙。
TEST_DOC_RULER = ROOT / "tests" / "test_doc_reference_ruler.py"
# 第 136 轮（跨副本运行租约）：运行时门面 + 租约模块。
RUNTIME_AGENT = ROOT / "app" / "runtime" / "agent.py"
RUNTIME_RUN_LEASE = ROOT / "app" / "runtime" / "run_lease.py"
# 第 137 轮（W72 残项：限流/熔断读数的跨副本合计）：共享统计文件模块。
CORE_CLUSTER_STATS = ROOT / "app" / "core" / "cluster_stats.py"
OTLP_RULER = ROOT / "scripts" / "check_otlp_export.py"
# 第 96 轮（F7 数据集实验 / F8 工作流版本）：配对比较与实验端点、版本快照与回滚端点。
EXPERIMENTS_MODULE = ROOT / "app" / "evaluation" / "experiments.py"
EVALUATION_API = ROOT / "app" / "api" / "evaluation_api.py"
WORKFLOW_API = ROOT / "app" / "api" / "workflow_api.py"
# 第 94 轮：变异框架自己（M558 守的是它的 `--only` 子集过滤不静默失效）。
MUTATION_HARNESS = ROOT / "scripts" / "check_guards_mutation.py"
# 第 40 轮新增的锚点（把两把"最后自造判定"的尺子接上共享 Ruler）
CLIPPED = ROOT / "scripts/check_clipped_content.py"
# 第 41 轮新增的锚点（verify_db_sources 接共享 Ruler + 实测下限）
DB_SOURCES = ROOT / "scripts" / "verify_db_sources.py"

# 第 44 轮新增的锚点（守卫断言的「目标文件」真的存在吗）
GUARD_TARGETS = ROOT / "scripts" / "check_guard_targets_exist.py"

# 第 46 轮新增的锚点（扫描器「读不到的文件」不再静默跳过）
SCANNER_COVERAGE = ROOT / "scripts" / "check_scanner_file_coverage.py"

# 第 48 轮新增的锚点（全站走查：未播种/空清单不再报绿 + 契约尺子只看代码）
WALK = ROOT / "scripts" / "verify_ui_walk.py"

# 第 34 轮新增的锚点（18 个体检脚本统一接到共享尺子）
UI_RULER = ROOT / "scripts/_ui_ruler.py"
FINAL_SWEEP = ROOT / "scripts/final_sweep.py"
DOC_ENV_RULER = ROOT / "scripts/check_doc_env_contract.py"
UI_RULER_CONTRACT = ROOT / "scripts/check_ui_ruler_contract.py"
ADMIN_VERIFY = ROOT / "scripts/verify_ui_admin.py"

# 第 138 轮新增的锚点（尺子自己抱着旧首屏：登录墙之后的写法才有靶子）
PERM_RULER = ROOT / "scripts" / "verify_ui_permissions.py"

# 第 90 轮新增的锚点（尺子的 DOM id 探针必须能在页面里找到来源）
EVAL_RULER = ROOT / "scripts" / "verify_ui_evaluation.py"

# 第 50 轮新增的锚点（「文件分析」家族：删除父对象要说后果 / 真落关联）
ANALYSIS_SERVICE = ROOT / "app/services/analysis_service.py"
ANALYSIS_API = ROOT / "app/api/analysis_api.py"

# 第 51 轮新增的锚点（表格三态尺子：meView 的病不再漏网）
TABLE_UI = ROOT / "scripts/check_table_ui.py"
TABLE_UI_TEST = ROOT / "tests/test_table_ui_ruler.py"

# 第 56 轮新增的锚点（回收站：软删除 / 恢复 / 彻底删除）
TRASH_SERVICE = ROOT / "app/services/trash_service.py"
KB_SERVICE = ROOT / "app/services/knowledge_base_service.py"

# 第 59 轮新增的锚点（重复定义尺子：两份定义静默覆盖）
DUP_DEFS = ROOT / "scripts" / "check_duplicate_defs.py"

# 第 63 轮新增的锚点（会话列表静默截断）
CONVERSATION_API = ROOT / "app/api/conversation_api.py"

# 第 66 轮新增的锚点（无环境是第三种状态）
UI_RULER = ROOT / "scripts/_ui_ruler.py"
FINAL_SWEEP = ROOT / "scripts/final_sweep.py"
DOC_ENV_RULER = ROOT / "scripts/check_doc_env_contract.py"
LIST_CONTRACT = ROOT / "scripts/check_list_contract.py"

DEPENDENCY_AUDIT = ROOT / "scripts" / "check_dependency_audit.py"
BUILD_HANDOVER = ROOT / "scripts" / "build_handover.py"
HISTORY_SECRETS = ROOT / "scripts" / "check_history_secrets.py"
MUTATION_LAB = ROOT / "scripts" / "mutation_lab.py"
FRONTEND_VALUE_CHAIN = ROOT / "tests" / "test_frontend_value_chain.py"

# 第 114 轮新增的锚点（W11 三把尺子本身 + 按尺子裁定后写下的派发分支）。
# 尺子的判据也是代码：把「按 import 边判」退回「按词判」、把「展示不算消费」
# 改回去，都只有这几条锚点会响 —— 它们是本轮结论能被复证的唯一凭据。
RATE_LIMIT_MIDDLEWARE = ROOT / "app" / "middleware" / "rate_limit.py"
# 第 129 轮：企业页两张死表面（W47 第二套限流 / W73 熔断器零调用方）的锚点目标。
ENTERPRISE_API = ROOT / "app" / "api" / "enterprise_api.py"
ENTERPRISE_CIRCUIT = ROOT / "app" / "enterprise" / "circuit_breaker.py"
RULER_FIELD_CONSUMPTION = ROOT / "scripts" / "check_request_field_consumption.py"
RULER_ENUM_BRANCH = ROOT / "scripts" / "check_enum_branch_coverage.py"
RULER_UNWIRED_MODULES = ROOT / "scripts" / "check_unwired_modules.py"
# 第 115 轮（门 C 第 20 把）：文档路径/行号尺子。它的判据同样是代码 ——
# 把豁免窗口放大到全文、把行号核对摘掉，本轮「56 处失效引用清零」这个结论就没人守了。
RULER_DOC_REFERENCES = ROOT / "scripts" / "check_doc_file_references.py"
# 第 116 轮（门 C 第 21 把）：符号级「接通了却没人调」尺子。它的全部价值在于**不误伤**，
# 所以每一条放行判据都要有反向锚点：把「转手不算使用」「同名撞车否定」「调用者必须活着」
# 「模块体恒活」「豁免表只认派发者」「不可达 handler」任何一条改宽，
# 下一轮就会有一整簇死码被洗白而读数依然全绿。
RULER_UNWIRED_SYMBOLS = ROOT / "scripts" / "check_unwired_symbols.py"

# 第 114 轮 W1 / W24：工具市场装卸语义 + 测试库单例串味。
# 这两族都是「接口照旧返回 success，变的只是下游看不看得见」，
# 只有把被写的标志位与被关的引擎本身钉住，退化才会响。
TOOLS_API = ROOT / "app" / "api" / "tools_api.py"
MARKETPLACE_PY = ROOT / "app" / "tools" / "marketplace.py"
CUSTOM_TOOL_PY = ROOT / "app" / "tools" / "custom_tool.py"

# 第 127 轮 W70：跨副本账号状态缓存失效（内存后端每进程一份 → 共享版本号兜底）。
CORE_SHARED_REVISION = ROOT / "app/core/shared_revision.py"

#: 第 128 轮（W66）：脚本的命令行参数面统一走 ``scripts/_cli_guard.py``。
#: 两个代表性目标：一个**会真删数据**（cleanup_data），一个**位置参数让错就拒 BASE**。
SCRIPT_CLI_GUARD = ROOT / "scripts/_cli_guard.py"
SCRIPT_CLEANUP_DATA = ROOT / "scripts/cleanup_data.py"
SCRIPT_VERIFY_UI_ASYNC = ROOT / "scripts/verify_ui_async.py"
SCRIPT_VERIFY_UI_FORMATS = ROOT / "scripts/verify_ui_formats.py"

# 第 36 轮新增的锚点（把 54 处调用点的参数顺序翻正）
EDITOR_VERIFY = ROOT / "scripts/verify_ui_editor.py"
PPT_VERIFY = ROOT / "scripts/verify_ui_ppt.py"

# 第 78 轮新增的锚点（浏览器栈不可用 → 「无环境」(4)，不是「失败」(1)）
REFLECTION_VERIFY = ROOT / "scripts/verify_ui_reflection.py"

# 第 82 轮新增的锚点（「先开浏览器」的那 10 把也要先做服务预检）
ASYNC_VERIFY = ROOT / "scripts/verify_ui_async.py"

CONFTEST = ROOT / "tests/conftest.py"

# 第 149 轮新增的锚点（持久化入库队列 + 独立 worker + 任务卡）。
# 这一族全是「状态机没把住」的错法：任务丢了、被两个人领了、卡住不动、
# 取消不生效、概览与列表各说一套 —— 每一种在界面上都只表现为「怎么还没好」。
INGEST_QUEUE = ROOT / "app/services/ingest_queue.py"
INGEST_WORKER = ROOT / "app/worker.py"

TEST_FILES = [
    "tests/test_auth.py",
    "tests/test_rate_limit.py",
    # 第 129 轮：限流统计接真源 + 熔断接入模型调用（W47 / W73 的守卫）。
    "tests/test_enterprise_surfaces.py",
    "tests/test_upstream_errors.py",
    "tests/test_frontend_pages.py",
    "tests/test_frontend_list_limits.py",
    # 第 249 轮：PPT 素材的轻量解析（AST 守卫：不许 import torch/langchain）。
    "tests/test_ppt_materials.py",
    "tests/test_ruler_no_env.py",
    "tests/test_final_sweep.py",
    "tests/test_async_architecture.py",
    "tests/test_doc_env_contract.py",
    "tests/test_tracing_page.py",
    "tests/test_agent_tools.py",
    # ^ 第 114 轮 W1：工具市场装卸语义的守卫也放在这里（M652–M656 守的就是它）——
    # 同一个 module 级临时库 + `_seed_custom_tools()` 已经备好了启用/停用两个种子。
    "tests/test_api.py",
    "tests/test_retrieval.py",
    "tests/test_provider_settings.py",
    "tests/test_evaluation.py",
    "tests/test_reflection.py",
    "tests/test_field_contract.py",
    "tests/test_permissions.py",
    # 第 138 轮：角色可见面的同源性守卫（M907–M915 的靶子就在这两份文件里）。
    "tests/test_role_visibility.py",
    # 第 139 轮（W88）：运行归属围栏（M921–M935 的靶子）。漏登记 → -k 选不中 →
    # 变异被误记成「已抓住」。
    "tests/test_run_ownership.py",
    "tests/test_auth_account_state.py",
    "tests/test_logging_wired.py",
    "tests/test_supported_formats.py",
    "tests/test_config_is_consumed.py",
    "tests/test_config_sources_are_singular.py",
    # 第 133 轮（W71）：向量库 HTTP 模式的配置解析 / 连接参数 / 缓存键 /
    # 索引问题存储（M841–M847 守的就是它）。漏登记 → -k 选不中 → 退 5 →
    # 变异被误记成「已抓住」（第 85/86/99/101 轮同一条规矩）。
    "tests/test_vectorstore_mode.py",
    "tests/test_clipping_ruler.py",
    "tests/test_contract_rulers.py",
    "tests/test_ui_ruler_contract.py",
    "tests/test_guard_targets_exist.py",
    "tests/test_scanner_file_coverage.py",
    # 第 85 轮补入：M530（iq 尺子探已删符号）的守卫测试也一直在这份清单**之外**，
    # 与下面 test_duplicate_defs.py 同病。补进来，M530 才是真的被守。
    "tests/test_ruler_nav_counts.py",
    "tests/test_browser_rulers_no_env.py",
    # 第 85 轮补入：M441–M443（重复定义尺子）的守卫测试一直在这份清单**之外**，
    # 于是 `-k` 选不中任何用例 → pytest 退 5（没收集到）→ 被当成「已抓住」。
    # 那是「没量成」被记成「有毛病被抓住」，同第 66/78/79/80 轮的病。补进来才真的在守。
    "tests/test_duplicate_defs.py",
    # 第 86 轮补入：又有三份守卫测试**一直在清单之外**，于是 `-k` 选不中任何用例
    # → pytest **退 5**（没收集到）→ 被当成「已抓住」。同 M441 的病（第 85 轮那条）：
    #   · tests/test_static_guard_teeth.py —— M358–M361 / M382–M385（静态守卫尺子）
    #   · tests/test_walk_ruler.py         —— M388–M394（41 页走查）
    #   · tests/test_table_ui_ruler.py     —— M407–M410（表格三态尺子）
    "tests/test_static_guard_teeth.py",
    "tests/test_walk_ruler.py",
    "tests/test_table_ui_ruler.py",
    # 第 88 轮：CI 的走查接线 + 「起服务」唯一来源的守卫测试（M537–M541 守的就是它）。
    "tests/test_ci_walk_job.py",
    # 第 92 轮（E1）：覆盖率地板（fail_under）的守卫测试（M549 守的就是它）。
    "tests/test_coverage_gate.py",
    # 第 93 轮（E3）：供应链安全文件 + 密钥扫描尺子的守卫测试（M550–M553 守的就是它）。
    "tests/test_supply_chain_security.py",
    # 第 94 轮（E2）：LLM/RAG 评测门禁（阈值 + 接线）的守卫测试（M554–M557 守的就是它）。
    "tests/test_eval_gate.py",
    # 第 95 轮（E4）：OTLP 导出（编码合规 + 路由 + 接线）的守卫测试（M560–M567 守的就是它）。
    "tests/test_otlp_export.py",
    # 第 96 轮（F7）：数据集实验的合成 / 配对比较 / 评审来源标注（M570–M572 守的就是它）。
    "tests/test_experiments.py",
    # 第 96 轮（F8）：工作流版本快照与回滚（M573–M575 守的就是它）。
    "tests/test_workflow_versions.py",
    # 第 99 轮（存活/就绪分离）：就绪探针 503 语义 + 探针免鉴权（M579–M581 守的就是它）。
    # 这一条不是「顺手加」—— 第 85/86 轮各有三份守卫测试因为漏登记在这里，
    # `-k` 选不中任何用例 → pytest 退 5 → 变异被**误记成已抓住**。
    "tests/test_ready_probe.py",
    # 第 101 轮（并发/性能）：DatabaseFactory 跨线程并发写入的守卫测试（M586 守的就是它）。
    # 与第 85/86/99 轮同一条规矩：漏登记 → `-k` 选不中 → pytest 退 5 → 变异被误记成已抓住。
    "tests/test_concurrency.py",
    # 第 102 轮（H1）：Alembic 建表 / 旧库接管 / 降级 / 启动接线（M587–M588 守的就是它）。
    "tests/test_migrations.py",
    # H4：备份/恢复演练（M589–M590 守的就是它）。漏登记会让 -k 选不中 → 退 5 →
    # 变异被误记成「已抓住」（第 85/86/99/101 轮同一条规矩）。
    "tests/test_backup_restore.py",
    # H2：真实上游联调脚本的「默认跳过 / 脱敏 / 假传输层」守卫。
    # 它**不在四道门里**，但默认跳过这条守卫仍在门 A 里。
    "tests/test_upstream_live.py",
    # H3：并发取证的纯函数 / 本地化环境 / 假上游 SSE 帧（M593–M596 守的就是它）。
    "tests/test_concurrency_drill.py",
    # H5（第 108 轮）：覆盖率补测涉及的守卫测试。登记在这里不是形式 ——
    # 漏登记会让 `-k` 选不中 → pytest 退 5 → 变异被误记成「已抓住」。
    # 第 115 轮从这里摘掉 8 份**随死码一起删除**的测试：test_security_and_cache、
    # test_context_compression、test_workflow_notification_scheduler、test_exporter、
    # test_ai_models_clients、test_monitoring_and_retrieval、test_workflow_canvas_cache、
    # test_workflow_engine；同时 test_platform_catalogs 改名 test_exception_contract
    # （前半截「平台目录」用例测的是已经不存在的功能，见该文件头）。
    # test_prometheus_collaboration 留着，但它对 app.agents.collaboration 的引用
    # 随那一簇删除一起去掉了。
    "tests/test_prometheus_collaboration.py",
    "tests/test_exception_contract.py",
    # H7（第 111 轮）：变异存活裁决后的定点补测（core cache / 骨架 engine）。
    # test_core_cache 留着（app/core/cache.py 是在用的）；test_workflow_engine
    # 钉的是 app/workflows/engine.py 那份第二套引擎，随 W5/W6 一起删了。
    "tests/test_core_cache.py",
    # H8：前端取值链（$('id').value / .innerHTML 的 id 必须有来源）。
    "tests/test_frontend_value_chain.py",
    # H9：CI 超时/缓存/分片/产物上传的接线守卫。
    "tests/test_ci_shards.py",
    # H10：交付包的排除项、清单校验与「真正解压」验证。
    "tests/test_handover.py",
    # H12：历史密钥审计（全历史 blob 扫描 + 报告不泄露原文）。
    "tests/test_history_secrets.py",
    # H7：生成式变异工具的「单点 / 可还原 / 不混淆」自检。
    "tests/test_mutation_lab.py",
    # H6：依赖审计（排除安装器 / 基线判负 / 锁文件一致性）的守卫测试。
    # 漏登记 → `-k` 选不中 → pytest 退 5 → 变异被误记成「已抓住」（第 85/86/99 轮同一条规矩）。
    "tests/test_dependency_audit.py",
    # 第 114 轮（W11）：三把尺子的自检与登记表现场读数（M648–M651 守的就是它），
    # 以及「声明面 = 分支面」的派发对账（M642–M647 守的就是它）。
    "tests/test_wiring_rulers.py",
    "tests/test_dispatch_parity.py",
    # 第 114 轮 W24：数据库单例跨模块串味的判定与端到端复现（M657–M659 守的就是它）。
    "tests/test_db_isolation.py",
    # 第 114 轮 W4：默认运行时的记忆旋钮（删掉的死旋钮 + 跨用户串号）守在这里
    # （M661 守的就是它）。漏登记 → `-k` 选不中 → pytest 退 5 → 变异被误记成「已抓住」。
    "tests/test_runtime.py",
    # 第 131 轮 W51：工具 Schema 校验 + 结构化工具错误（M832–M833 / M835）的守卫在这里。
    "tests/test_tools.py",
    # 第 115 轮 W22：审计埋点与「每条枚举取值都要有生产者」（M667–M673 守的就是它）。
    "tests/test_audit_wired.py",
    # 第 121 轮 W25：审计日志落库 / 保留上限 / 写失败降级（M722–M724 守的就是它）。
    # 漏登记 → `-k` 选不中 → pytest 退 5 → 变异被误记成「已抓住」（第 85/86/99 轮同一条规矩）。
    "tests/test_audit_persistence.py",
    # 第 122 轮（企业级高并发）：台账零磁盘 I/O / 路由模板计数 / async 必须 await /
    # SQLite WAL（M725–M729 守的就是它）。同一套「漏登记 = 没量成被记成已抓住」规矩。
    "tests/test_concurrency_hot_paths.py",
    # 第 115 轮：文档路径/行号尺子（门 C 第 20 把）的判据本身（M679–M685 守的就是它）。
    # 漏登记 → `-k` 选不中 → pytest 退 5 → 变异被误记成「已抓住」（第 85/86/99 轮同一条规矩）。
    "tests/test_doc_reference_ruler.py",
    # 第 116 轮：符号级死码尺子（门 C 第 21 把）的判据本身（M692–M699 守的就是它）。
    # 漏登记 → `-k` 选不中 → pytest 退 5 → 变异被误记成「已抓住」（第 85/86/99 轮同一条规矩）。
    "tests/test_symbol_ruler.py",
    # 第 116 轮 M710 第一次报「没量成」，就是因为它守的 `tests/test_helpers.py` **不在这个池里**：
    # 池外的文件不是「跑得慢」，是**永远选不中**——钉在它那上面的锚点只会得到「不算抓住」。
    "tests/test_helpers.py",
    # 第 124 轮（多副本/跨进程）：文件锁、台账跨进程合并、限流按副本分摊、
    # 日志轮转争用、迁移串行（M746–M761 守的就是它）。同一条「漏登记 = 没量成」规矩。
    "tests/test_multi_replica_state.py",
    # 第 128 轮（W66）：脚本命令行参数面（未知参数退出 2、位置参数口径、
    # 28 把脚本的登记表、破坏性脚本的 --dry-run 两处一致）M812–M815 守的就是它。
    "tests/test_cli_args_contract.py",
    # 第 142 轮（W93）：异常正文下发面的单一出口。M963–M976 守的就是它，
    # 池子少一行 = 门 B 根本不跑它（判据同第 124/128 轮）。
    "tests/test_error_message_sanitizer.py",
    # 第 144 轮（登录验证码）：M981–M988 守的就是它。漏登记 → `-k` 选不中 →
    # pytest 退 5 → 变异被误记成「已抓住」（第 85/86/99/101 轮同一条规矩）。
    "tests/test_login_captcha.py",
    # 第 149 轮（入库队列 + 独立 worker）：M1042–M1065 守的就是它。
    "tests/test_ingest_queue.py",
]

MUTATIONS = [
    (
        "M1 describe 把响应体原样拼进消息",
        UPSTREAM,
        "    return f\"上游返回：{' '.join(body.split())[:_MAX_DISPLAY]}\"",
        '    return f"上游返回：{body[:200]}"',
        "test_html_body_is_never_echoed or reports_human_message",
    ),
    (
        "M2 ppPreview 保存失败仍打开预览",
        INDEX,
        "  if(!await ppSave())return;\n  const w=window.open(",
        "  await ppSave();\n  const w=window.open(",
        "preview_aborts_when_save_fails or preview_does_not_open",
    ),
    (
        "M3 ppLoad 失败不改 ppMeta",
        INDEX,
        "    $('ppMeta').textContent='列表加载失败';",
        "    /* 变异：不动 ppMeta */",
        "list_failure_sets_meta_too or list_failure_not_stuck",
    ),
    (
        "M4 导出退回 window.open",
        INDEX,
        "window.ppExportById=id=>ppDownload(id);",
        "window.ppExportById=id=>window.open(`/api/ppt/${id}/export`,'_blank');",
        "export_uses_download_not_popup",
    ),
    (
        "M5 ppDelSlide 去掉撤销提示",
        INDEX,
        "  toast(`已删除第 ${i+1} 页「${(removed&&removed.title)||'未命名'}」 · Ctrl+Z 可撤销`,'ok');",
        "  void removed;",
        "delete_slide_tells_user_how_to_undo or delete_slide_gives_feedback",
    ),
    (
        "M6 列表请求退回默认 limit",
        INDEX,
        "const d=unwrap(await get(`/api/ppt/list?limit=${PP_LIST_LIMIT}`))||{};",
        "const d=unwrap(await get('/api/ppt/list'))||{};",
        "frontend_requests_upper_limit",
    ),
    (
        "M7 后端列表去掉 has_more",
        PPT_API,
        '"has_more": offset + len(rows) < total,',
        '"has_more_removed": True,',
        "backend_reports_truncation",
    ),
    (
        "M8 chat_api 退回标量超时",
        CHAT_API,
        "TIMEOUT = httpx.Timeout(connect=8.0, read=300.0, write=30.0, pool=8.0)",
        "TIMEOUT = 300.0",
        "no_scalar_timeout_on_model_calls",
    ),
    (
        "M9 离线闸门失效（不装拦截器）",
        CONFTEST,
        '    monkeypatch.setattr(httpx.AsyncClient, "send", guarded_send)\n    yield',
        "    yield",
        "guard_is_installed_by_default or guard_blocks_external_hosts",
    ),
    (
        "M10 用例自己跳过（非 200 就 return）",
        ROOT / "tests/test_api.py",
        "        with DatabaseFactory.session_scope() as session:\n"
        '            record = Presentation(\n                title="往返测试",',
        '        if client.get("/api/ppt/999999").status_code != 200:\n            return\n'
        "        with DatabaseFactory.session_scope() as session:\n"
        '            record = Presentation(\n                title="往返测试",',
        "test_no_test_returns_early_to_skip_assertions",
    ),
    # ---- 第 10 轮：运行追踪 ----
    (
        "M11 从库还原时按「现在」重算耗时",
        AGENT,
        "        # 用落库那一刻的耗时，不要按「现在」重算（见 RunRecord.duration_ms）\n"
        '        record.duration_ms = data.get("duration_ms")\n',
        "",
        "test_restored_duration_uses_stored_value",
    ),
    (
        "M12 读不出来时返回 None（退化成「运行不存在」）",
        AGENT,
        '            logger.warning(f"读取历史运行记录失败 run_id={run_id}: {exc}")\n'
        '            raise RunRecordUnreadable(f"{type(exc).__name__}: {exc}") from exc',
        '            logger.warning(f"读取历史运行记录失败 run_id={run_id}: {exc}")\n' "            return None",
        "test_db_failure_raises_unreadable or test_api_reports_500_not_404",
    ),
    (
        "M13 统计只算首屏 50 条",
        AGENT,
        "                    AgentRun.tool_calls_json,\n                ).all()",
        "                    AgentRun.tool_calls_json,\n                ).limit(50).all()",
        "test_stats_cover_all_runs_not_just_first_page",
    ),
    (
        "M14 列表失败时不动统计卡",
        INDEX,
        "    $('trList').innerHTML=errBox(e,'重试','trLoad()');\n    trHistErr='';\n    trStatsFail(e);",
        "    $('trList').innerHTML=errBox(e,'重试','trLoad()');\n    trHistErr='';",
        "test_failure_covers_the_stats_area",
    ),
    (
        "M15 任务标题截断不留提示",
        INDEX,
        '  return `<div class="t1" title="${esc(full)}">${esc(short)}</div>`;',
        '  return `<div class="t1">${esc(short)}</div>`;',
        "test_task_title_has_ellipsis_and_tooltip",
    ),
    (
        "M16 成本退回「缺失即 0 元」",
        INDEX,
        "  if(!trace||trace.cost_known!==true)",
        "  if(false)",
        "test_cost_uses_cost_known",
    ),
    (
        "M17 事件解析退回 RunEvent(**e) 硬塞",
        AGENT,
        '                        run_id=str(item.get("run_id") or run_id),',
        '                        run_id=item["run_id"],',
        "test_events_without_run_id_are_repaired",
    ),
    # ---- 第 11 轮：智能体编排的工具清单 ----
    (
        "M18 工具清单退回写死的那 6 个名字",
        AGENT_API,
        """    items = [
        {"name": name, "desc": (getattr(tool, "description", "") or "").strip(), "source": "builtin"}
        for name, tool in sorted(tools.items())
    ]""",
        """    items = [
        {"name": "knowledge_search", "desc": "检索知识库", "source": "builtin"},
        {"name": "calculator", "desc": "数学计算", "source": "builtin"},
        {"name": "summarize", "desc": "文本摘要", "source": "builtin"},
        {"name": "translate", "desc": "翻译", "source": "builtin"},
        {"name": "generate_questions", "desc": "生成问题", "source": "builtin"},
        {"name": "current_time", "desc": "获取当前时间", "source": "builtin"},
    ]""",
        "test_every_offered_name_actually_exists or test_the_old_fake_names_are_gone",
    ),
    (
        "M19 导入路径退回不存在的 ..runtime.tools",
        AGENT_API,
        "        from ..tools.base import ToolRegistry\n        from ..tools.registry import ToolManager",
        "        from ..runtime.tools import ToolRegistry\n        from ..tools.registry import ToolManager",
        "test_wrong_import_path_is_not_back",
    ),
    (
        # 第 236 轮重指：这一行的原因文本改成走 `sanitize_public_message` 了
        # （它会原样进响应的 `tools_error`，能被智能体表单显示出来）。
        # 锚点跟着改到新的返回行，守的东西没变：**读不出来就回空清单**，不许编。
        "M20 读不出来时编一份清单（不回空）",
        AGENT_API,
        '        return [], sanitize_public_message(f"{type(exc).__name__}: {exc}", with_note=False)',
        '        return [{"name": "calculator", "desc": "数学计算"}], None',
        "test_fails_closed_when_registry_unreadable",
    ),
    (
        "M21 运行时取不到工具静默丢弃",
        RUNNER,
        "                else:\n                    missing.append(name)",
        "                else:\n                    pass",
        "test_missing_tool_names_are_logged",
    ),
    (
        "M22 chip 收集退回按显示文本",
        INDEX,
        "    .map(el=>el.dataset.name||el.textContent.trim());",
        "    .map(el=>el.textContent.trim());",
        "test_collect_uses_dataset_name",
    ),
    (
        "M23 失效工具名不再提示",
        INDEX,
        "  const staleTools=(a.tools||[]).filter(n=>!toolList.some(t=>t.name===n));",
        "  const staleTools=[];",
        "test_stale_tool_names_are_surfaced",
    ),
    (
        "M24 走查退回量不存在的 #view",
        WALK,
        "                    const el = document.getElementById('content');",
        "                    const el = document.querySelector('#view');",
        "test_walk_measures_the_real_container or test_walk_does_not_fall_back_to_body",
    ),
    (
        "M25 多智能体不再解释缺失的区块",
        INDEX,
        """    <div class="sub" style="margin:var(--sp-5) 0 0">多智能体自己不出模型请求，也不直接调工具与知识库——
      这些都由下面的成员各自配置。所以本页不提供工具 / 技能 / 知识库勾选，
      是设计如此，不是功能缺失。</div>
""",
        "",
        "test_multi_agent_has_an_explanation",
    ),
    (
        "M26 自定义工具不再列入可挂载清单",
        AGENT_API,
        "            rows = session.query(CustomTool).filter(CustomTool.enabled == 1).all()",
        "            rows = session.query(CustomTool).filter(CustomTool.enabled == -1).all()",
        "test_custom_tools_are_offered",
    ),
    (
        "M27 运行时不再加载自定义工具",
        RUNNER,
        """            # 自定义工具不在全局注册表里，得单独从库中取。
            # 少了这一步，用户在「工具市场」建的工具永远挂不上智能体。
            if missing:
                from ..tools.custom_tool import load_custom_tools

                found = {t.name: t for t in load_custom_tools(list(missing))}
                for name in list(missing):
                    if name in found:
                        tools.append(found[name])
                        missing.remove(name)
""",
        "",
        "test_custom_tool_can_be_loaded_at_runtime or test_load_custom_tools_has_a_caller",
    ),
    # ---------- 第 12 轮：内容生成 ----------
    (
        "M28 软参数去重失效（占位符声明不算数）",
        CONTENT_API,
        '        return name in declared or f"{{{{{name}}}}}" in raw_prompt',
        "        return name in declared",
        "test_placeholder_also_counts_as_declared",
    ),
    (
        "M29 停止按钮用完不收回",
        INDEX,
        "    const sb=$('ctStopBtn');if(sb)sb.style.display='none';\n    window.__ctAbort=null;",
        "    /* 变异：不收回停止按钮 */",
        "test_stop_button_is_hidden_after_generation",
    ),
    (
        "M30 前端不按模板声明决定发不发软参数",
        INDEX,
        "  const declTone=ctSoftDeclared('语气'), declLen=ctSoftDeclared('篇幅');",
        "  const declTone=true, declLen=true;",
        "test_soft_param_dropdown_switches_by_template",
    ),
    (
        "M31 选模板时不同步下拉语义",
        INDEX,
        "  ctRestoreVars(t);\n  ctSyncSoftParams();",
        "  ctRestoreVars(t);",
        "test_soft_param_dropdown_switches_by_template",
    ),
    (
        "M32 记录列表失败时不动统计与分页",
        INDEX,
        "    $('crMeta').textContent='';\n    $('crMore').innerHTML='';\n"
        "    $('crTb').innerHTML=`<tr><td colspan=\"3\">${errBox(e)}</td></tr>`;",
        "    $('crTb').innerHTML=`<tr><td colspan=\"3\">${errBox(e)}</td></tr>`;",
        "test_record_list_failure_clears_stats_and_pager",
    ),
    (
        "M35 crCopy 退回读不存在的 content 字段",
        INDEX,
        "    const text=d.output||'';",
        "    const text=d.content||d.output||'';",
        "test_record_copy_uses_the_real_field_name",
    ),
    (
        "M36 记录号退回不可点的纯文本",
        INDEX,
        """          const rec=obj.record_id?` · <a href="javascript:void(0)" onclick="ctOpenRecord(${obj.record_id})" style="color:var(--primary)">记录 #${obj.record_id}</a>`:'';""",
        """          const rec=obj.record_id?` · 记录 #${obj.record_id}`:'';""",
        "test_generation_result_links_to_the_record",
    ),
    (
        "M37 模板库失败不给重试入口",
        INDEX,
        "    $('ctCount').textContent='';\n    $('ctVars').innerHTML=errBox(e,'重试','ctLoad()');",
        "    $('ctCount').textContent='';\n    $('ctVars').innerHTML=errBox(e);",
        "test_template_library_failure_offers_retry",
    ),
    (
        "M38 空态退回一句「暂无记录」",
        INDEX,
        "还没有生成记录",
        "暂无生成记录",
        "test_empty_record_list_has_an_exit",
    ),
    # ---- 第 13 轮：模型管理 ----
    (
        "M39 密钥明文回传给浏览器",
        MODEL_API,
        '        "has_key": bool(settings["key"]),\n    }',
        '        "has_key": bool(settings["key"]),\n        "text_key": settings["key"],\n    }',
        "test_model_list_never_returns_plaintext_key",
    ),
    (
        "M40 指定提供商时仍取「当前默认项」",
        PROVIDER_SETTINGS,
        '    db = _db_for_provider("text", explicit) if explicit else _db_default("text")',
        '    db = _db_default("text")',
        "test_provider_availability_is_provider_scoped",
    ),
    (
        "M41 切换只改环境变量、不回写默认项",
        MODEL_API,
        "            for kind in MODEL_KINDS:\n"
        "                row = by_kind.get(kind)\n"
        "                if row is None:\n"
        '                    env_only.append({"kind": kind, "name": MODEL_KINDS[kind][0]})\n'
        "                    continue",
        "            for kind in MODEL_KINDS:\n"
        '                env_only.append({"kind": kind, "name": MODEL_KINDS[kind][0]})\n'
        "                continue",
        "test_switch_reports_what_actually_took_effect",
    ),
    (
        "M42 统计数拿筛选后的列表去数",
        MODEL_API,
        "            all_counts = dict(\n"
        "                session.query(ModelProvider.kind, func.count(ModelProvider.id))\n"
        "                .group_by(ModelProvider.kind)\n"
        "                .all()\n"
        "            )\n"
        "            counts = {k: int(all_counts.get(k, 0)) for k in MODEL_KINDS}",
        '            counts = {k: sum(1 for i in items if i["kind"] == k) for k in MODEL_KINDS}',
        "test_kind_counts_survive_filtering",
    ),
    (
        "M43 切换结果退回一句「已切换」",
        INDEX,
        "          mdShowSwitchResult(r);\n          await loadProviders(); await mdLoad();",
        "          toast(`已切换到「${r.provider_name}」`,'ok');\n" "          await loadProviders(); await mdLoad();",
        "test_switch_result_is_shown_honestly or test_provider_card_click_goes_through",
    ),
    (
        "M44 探测失败只报一句「不可用」",
        INDEX,
        "    else toast(`${mdKindName(kind)} 不可用：${d.error||d.level||'未知原因'}`, 'err');",
        "    else toast(`${mdKindName(kind)} 不可用`, 'err');",
        "test_probe_failure_distinguishes_the_levels",
    ),
    (
        "M45 服务化清单接口无调用方",
        INDEX,
        "    const d=unwrap(await get('/api/models/endpoints'))||[];",
        "    const d=unwrap(await get('/api/models/endpoint-list'))||[];",
        "test_endpoints_and_probe_have_real_callers",
    ),
    (
        "M46 轮询不登记离开清理",
        INDEX,
        "window.registerLeaveCleanup('modelEval',meLeave);",
        "/* 变异：不登记离开清理 */",
        "test_polling_stops_when_leaving_the_page",
    ),
    (
        "M47 新增配置不校验类型清单",
        INDEX,
        "window.mpNew=()=>{\n  if(!mpKindsReady())return;",
        "window.mpNew=()=>{",
        "test_new_config_requires_kinds",
    ),
    (
        "M48 指标未加载报成「请选择指标」",
        INDEX,
        "  if(!meMetricsList.length){toast('评测指标未能加载，请稍后重试','err');return;}\n",
        "",
        "test_metrics_failure_is_not_reported_as_no_selection",
    ),
    (
        "M49 空态退回一句「暂无模型」（没有出口）",
        INDEX,
        "emptyBox('暂无模型','点上方「添加模型」添加一条配置。')",
        "emptyBox('暂无模型')",
        "test_switching_offers_a_picker",
    ),
    (
        "M50 定时器停不掉",
        INDEX,
        "function meStopPoll(){\n  if(mePollTimer){clearInterval(mePollTimer);mePollTimer=null;}\n}",
        "function meStopPoll(){\n  mePollTimer=null;\n}",
        "test_every_timer_has_a_matching_stopper",
    ),
    (
        "M51 类型清单失败只改 DOM、不清缓存",
        INDEX,
        "    mpKinds=[]; mpProviders=[];\n",
        "",
        "test_kind_list_failure_clears_cached_kinds",
    ),
    (
        "M52 指标清单失败只改 DOM、不清缓存",
        INDEX,
        "    // 清单状态必须一起清空，否则界面说「加载失败」而 meCreate 认为指标齐全\n    meMetricsList=[];",
        "    // 变异：只记日志、不清缓存",
        "test_metric_list_failure_clears_cached_metrics",
    ),
    (
        "M53 前置条件排在输入校验之后",
        INDEX,
        "  if(!meMetricsList.length){toast('评测指标未能加载，请稍后重试','err');return;}\n"
        "  const modelSel=$('meModel'),dsSel=$('meDataset');",
        "  const modelSel=$('meModel'),dsSel=$('meDataset');\n"
        "  if(!meMetricsList.length){toast('评测指标未能加载，请稍后重试','err');return;}",
        "test_prerequisite_checks_come_before_input_validation",
    ),
    # ===== 第 14 轮：工作流画布与条件分支 =====
    (
        "M54 list_workflows 退回只给 id/name",
        WORKFLOW_ENGINE,
        '            for key in ("description", "entry", "nodes", "edges"):\n'
        "                if key in definition:\n"
        "                    item[key] = definition[key]",
        "            pass  # 变异：定义不带出去",
        "test_builtin_demo_detail_is_not_empty",
    ),
    (
        "M55 needs_review 退回看 current_step",
        WORKFLOW_ENGINE,
        '                return bool(state.get("needs_review"))',
        '                return state.get("current_step") == "review"',
        "test_review_node_decides_the_branch",
    ),
    (
        "M56 人工审核节点不写 needs_review",
        WORKFLOW_API,
        '            "needs_review": not auto,',
        '            "needs_review": False,',
        "test_review_node_decides_the_branch",
    ),
    (
        "M57 节点异常不兜底（has_error 无从成立）",
        WORKFLOW_ENGINE,
        '                logger.error("工作流节点执行失败 id=%s: %s", node_id, exc)\n'
        "                return {\n"
        '                    "current_step": node_id,\n'
        '                    "error": f"节点「{node_id}」执行失败：{exc}",\n'
        "                }",
        "                raise",
        "test_node_failure_is_routable_not_fatal",
    ),
    (
        "M58 条件分支节点出线条数不校验",
        WORKFLOW_API,
        "        if len(outs) > 2:\n            raise ExceptionFactory.validation(",
        "        if False:\n            raise ExceptionFactory.validation(",
        "test_condition_node_rejects_more_than_two_out_edges",
    ),
    (
        "M59 未知条件名不校验",
        WORKFLOW_API,
        "        if expr and expr not in known_conds:",
        "        if False and expr not in known_conds:",
        "test_unknown_condition_is_rejected_with_the_usable_list",
    ),
    (
        "M60 条件边与普通边混用不校验",
        WORKFLOW_API,
        "        if any(e.from_ == nid and not e.condition for e in defn.edges):",
        "        if False and any(e.from_ == nid and not e.condition for e in defn.edges):",
        "test_mixing_conditional_and_plain_edges_is_rejected",
    ),
    (
        "M61 条件分支节点的出线当成普通边",
        WORKFLOW_ENGINE,
        "            if source in routers:\n                router_outs[source].append(target)\n                continue",
        "            if False:\n                router_outs[source].append(target)\n                continue",
        "test_review_node_decides_the_branch",
    ),
    (
        "M62 引擎定义丢掉 description",
        WORKFLOW_API,
        '        "description": defn.description or "",\n        "entry": defn.entry or',
        '        "entry": defn.entry or',
        "test_builtin_demo_detail_is_not_empty",
    ),
    (
        "M63 人工审核节点从调色板消失",
        WORKFLOW_API,
        '        "type": "review",\n        "name": "人工审核",',
        '        "type": "review_hidden",\n        "name": "人工审核",',
        "test_review_node_has_a_palette_entry or test_node_types_cover_canvas_palette",
    ),
    (
        "M64 判断条件退回自由填写",
        WORKFLOW_API,
        '                "type": "select",\n                # 选项直接取自引擎自己认的那份清单',
        '                "type": "text",\n                # 变异',
        "test_condition_field_options_come_from_the_engine",
    ),
    (
        "M65 保存失败仍继续执行",
        INDEX,
        "  if(!await wfSave()){toast('保存失败，已取消执行','err');return;}",
        "  await wfSave();",
        "test_run_aborts_when_save_fails",
    ),
    (
        "M66 wfSave 不返回成败",
        INDEX,
        "  }catch(e){toast(e.message,'err');return false;}\n};\n\n/* 执行结果的可读呈现",
        "  }catch(e){toast(e.message,'err');}\n};\n\n/* 执行结果的可读呈现",
        "test_save_reports_whether_it_succeeded",
    ),
    (
        "M67 工作流列表失败静默留空",
        INDEX,
        "    $('wfPick').innerHTML='<option value=\"\">加载失败</option>';",
        "    $('wfPick').innerHTML='<option value=\"\">选择工作流…</option>';",
        "test_workflow_list_failure_is_not_rendered_as_empty",
    ),
    (
        "M68 切换失败不回滚下拉",
        INDEX,
        "  if(!await wfOpen(target))sel.value=prev;",
        "  await wfOpen(target);",
        "test_switch_failure_rolls_back_the_select",
    ),
    (
        "M69 新节点按固定步长摆放",
        INDEX,
        "  const bottom=wfNodes.reduce((m,n)=>Math.max(m,Number(n.y)||0),0);\n"
        "  wfNodes.push({id,type,name:info.name,config:{},x:80,y:Math.min(bottom+80,620)});",
        "  wfNodes.push({id,type,name:info.name,config:{},x:100+(wfNodes.length%5)*40,y:80+(wfNodes.length%6)*46});",
        "test_new_node_does_not_land_on_top_of_the_last_one",
    ),
    (
        "M70 删节点不做二次确认",
        INDEX,
        "  if(!await confirmAsync('删除节点',",
        "  if(false&&!await confirmAsync('删除节点',",
        "test_delete_node_asks_first_and_says_what_else_goes",
    ),
    (
        "M71 删节点不同步顶栏文案",
        INDEX,
        "  wfRender();wfRenderProps();wfSyncHistoryBtns();wfSyncMsg();\n};\n\nwindow.wfSelect=id=>",
        "  wfRender();wfRenderProps();wfSyncHistoryBtns();\n};\n\nwindow.wfSelect=id=>",
        "test_message_line_has_a_single_writer",
    ),
    (
        "M72 连线点不中（退回「点了就删」）",
        INDEX,
        "    p.onclick=ev=>{ev.stopPropagation();window.wfSelectEdge(i);};",
        "    p.onclick=ev=>{ev.stopPropagation();};",
        "test_edges_are_selectable_and_conditions_editable",
    ),
    (
        "M73 分支出线不标「成立 / 不成立」",
        INDEX,
        "    if(f.type==='condition'){label=seq===1?'成立':'不成立';}",
        "    if(false){label=seq===1?'成立':'不成立';}",
        "test_router_branch_order_is_shown_on_the_canvas",
    ),
    (
        "M74 执行结果退回原始 JSON",
        INDEX,
        "    $('wfRunOut').innerHTML=wfRunReport(r);",
        "    $('wfRunOut').innerHTML=jsonPre(r);",
        "test_run_result_is_readable",
    ),
    (
        "M75 条件清单前端硬编码",
        INDEX,
        "get('/api/prompts'),modelOptions('text'),get('/api/workflows/edge-conditions'),",
        "get('/api/prompts'),modelOptions('text'),Promise.resolve({status:'success',data:[{key:'has_error'}]}),",
        "test_condition_options_come_from_the_backend",
    ),
    (
        "M76 提示词里的 {{变量}} 不渲染（原样发给模型）",
        WORKFLOW_API,
        "        text, missing = _resolve_prompt(config, state)",
        '        text, missing = str(config.get("prompt") or ""), []',
        "test_agent_node_renders_inputs_and_calls_the_model",
    ),
    (
        "M77 节点选的模型不传下去（下拉成摆设）",
        WORKFLOW_API,
        '                model=str(config.get("model") or "").strip() or None,\n',
        "                model=None,\n",
        "test_agent_node_renders_inputs_and_calls_the_model",
    ),
    (
        "M79 未解析的变量换成空串且不报出来",
        WORKFLOW_API,
        "        if value is None:\n            missing.append(match.group(1))\n            return match.group(0)\n",
        '        if value is None:\n            return ""\n',
        "test_missing_variable_is_reported_not_blanked",
    ),
    (
        "M80 知识库节点不检索（退回空结果）",
        WORKFLOW_API,
        "        hits, mode, _applied, note = await retrieve_with_strategy(query, top_k)\n",
        '        hits, mode, _applied, note = [], "none", "none", ""\n',
        "test_knowledge_node_really_retrieves",
    ),
    (
        "M81 没召回时把说明吞掉",
        WORKFLOW_API,
        '        if not hits:\n            # 「没召回」和「检索坏了」必须分得开：前者是数据问题，后者要报错\n            out["note"] = note or "未召回任何片段（知识库里可能没有相关内容，或文档尚未入库完成）"\n',
        "",
        "test_knowledge_no_hits_is_not_a_failure",
    ),
    (
        "M82 工具节点不执行（只写一句已调用）",
        WORKFLOW_API,
        "        result = get_tool_registry().execute_tool(name, **parsed)\n",
        '        result = f"已调用 {name}"\n',
        "test_tool_node_really_calls_the_registry",
    ),
    (
        "M83 工具名写错时兜底成 calculator",
        WORKFLOW_API,
        '        name = str(config.get("tool") or "").strip()\n',
        '        name = str(config.get("tool") or "calculator").strip()\n',
        "test_tool_node_unknown_tool_says_so",
    ),
    (
        "M84 参数不是 JSON 就悄悄当空对象",
        WORKFLOW_API,
        '        except Exception:\n            raise ExceptionFactory.validation(f"节点「{node_id}」的参数不是合法 JSON：{rendered[:120]}")\n',
        "        except Exception:\n            parsed = {}\n",
        "test_tool_node_bad_json_args_says_so",
    ),
    (
        "M85 代码执行节点假装成功",
        WORKFLOW_API,
        '            f"节点「{node_id}」是「代码执行」，当前版本不执行任意 Python 代码"\n',
        '            f"节点「{node_id}」执行完成"\n',
        "test_code_node_refuses_with_a_reason",
    ),
    (
        "M86 调色板又提供「代码执行」节点",
        WORKFLOW_API,
        "    # 这里**故意没有**「代码执行」节点。\n",
        '    {\n        "type": "code",\n        "name": "代码执行",\n        "desc": "运行 Python 片段",\n        "color": "#e6483b",\n        "fields": [],\n    },\n    # 这里**故意没有**「代码执行」节点。\n',
        "test_node_types_cover_canvas_palette",
    ),
    (
        "M87 入口不报「声明了但没传」的入参",
        WORKFLOW_API,
        '            if absent:\n                # 声明了但调用方没传：不算失败，但要说出来，否则后续 {{name}} 会悬空\n                out["missing_inputs"] = absent\n',
        '            if False:\n                # 声明了但调用方没传：不算失败，但要说出来，否则后续 {{name}} 会悬空\n                out["missing_inputs"] = absent\n',
        "test_start_node_carries_declared_inputs_and_reports_absent",
    ),
    (
        "M88 出口不报取不到的输出",
        WORKFLOW_API,
        '            out["missing_outputs"] = absent\n',
        "            pass\n",
        "test_end_node_reports_missing_outputs",
    ),
    (
        "M89 执行入参又写死（用户填不了）",
        INDEX,
        "  const inputs={};\n  $('wfRunForm').querySelectorAll('[data-runin]').forEach(el=>{inputs[el.dataset.runin]=el.value;});\n",
        "  const inputs={query:'测试执行'};\n",
        "test_run_panel_lets_the_user_supply_inputs",
    ),
    (
        "M90 执行结果不显示节点产出",
        INDEX,
        "    const text=typeof v.text==='string'?v.text.trim():'';\n",
        "    const text='';\n",
        "test_run_report_shows_what_the_nodes_produced",
    ),
    (
        "M91 保存失败仍继续执行（前端）",
        INDEX,
        "  if(!await wfSave()){toast('保存失败，已取消执行','err');return;}\n",
        "  await wfSave();\n",
        "test_run_does_not_execute_when_save_fails",
    ),
    (
        # 「节点自己接一条模型路径」= 模型配置解析出现第二套。第 115 轮把旧的
        # ``app/ai_models/`` 整包删了，变异体改用**现在真存在**的那套适配器
        # （``app/core/llm_factory``），方向不变：节点绕过 ``call_text_once`` 自己建客户端。
        "M93 工作流节点又自己接一条模型路径",
        WORKFLOW_API,
        "        from .chat_api import call_text_once\n",
        "        from ..core.llm_factory import get_llm\n        from .chat_api import call_text_once\n",
        "test_workflow_agent_does_not_resolve_model_config_itself",
    ),
    (
        "M94 共享实现不走统一的 _call_target",
        CHAT_API,
        "    target = _call_target(model)\n    payload = {\n",
        '    target = {"model": model, "settings": {}, "headers": {}, "url": ""}\n    payload = {\n',
        "test_only_one_place_builds_the_text_model_request",
    ),
    (
        "M92 hint 又缩回 select 分支里",
        INDEX,
        '      + (f.hint?`<div class="sub" style="margin:var(--sp-2) 0 0">${esc(f.hint)}</div>`:\'\')\n',
        "      +''\n",
        "test_hint_is_rendered_for_every_field_type",
    ),
    (
        "M95 向量检索门禁又自己读环境变量",
        RAG_CHAT_API,
        '    if not embed_settings().get("available"):\n',
        '    if not os.getenv("COMPANY_EMBED_URL", ""):\n',
        "test_global_embedding_url_alone_opens_the_vector_branch or test_dedup_collapses_identical_content",
    ),
    (
        "M96 监控页又报幽灵键 llm.provider",
        MONITOR_API,
        '            "llm_provider": current_provider(),\n',
        '            "llm_provider": get_config("llm.provider", "tongyi"),\n',
        "test_monitor_reports_the_live_provider or test_info_endpoint_reports_real_values",
    ),
    (
        "M97 模型配置页的向量地址又自己读环境变量",
        MODEL_API,
        "    emb = embed_settings(provider)\n",
        '    emb = {"base": os.getenv("COMPANY_EMBED_URL"), "model": os.getenv("COMPANY_EMBED_MODEL"), "key": os.getenv("COMPANY_EMBED_KEY")}\n',
        "test_model_api_embed_url_follows_database_default or test_model_api_embed_config_goes_through_embed_settings",
    ),
    (
        "M98 缓存后端又报幽灵键 cache.enabled",
        MONITOR_API,
        '            "cache_backend": type(CacheFactory.get_cache()).__name__.removesuffix("Cache").lower(),\n',
        '            "cache_enabled": get_config("cache.enabled", True),\n',
        "test_info_endpoint_reports_real_values or test_monitor_reports_the_live_provider",
    ),
    (
        "M99 评估器又静默吞掉 LLM 不可用",
        RAG_EVALUATOR,
        '            except Exception as e:  # noqa: BLE001\n                if not self._llm_warned:\n                    self.logger.warning(f"LLM 不可用，本次评估退回规则法（原因：{e}）")\n                    self._llm_warned = True\n                self._llm = None\n',
        "            except Exception:\n                self._llm = None\n",
        "test_llm_evaluation_failure_is_logged_not_swallowed",
    ),
    (
        "M100 验收脚本又只等中间信号（与在途请求赛跑）",
        MODELS_VERIFY,
        '        run_and_wait("mdProbeAll()", timeout=180000)\n',
        '        page.evaluate("() => { mdProbeAll(); }")\n'
        "        page.wait_for_function(\"() => $('mdMsg').textContent === ''\", timeout=60000)\n",
        "test_async_triggers_are_awaited_not_raced or test_no_fire_and_forget_trigger_remains",
    ),
    (
        "M101 综合分又把真实的 0 分剔除（虚高）",
        RAG_EVALUATOR,
        "            if not applicable.get(metric, True):\n"
        "                continue\n"
        "            score += float(getattr(result, metric, 0.0)) * weight\n"
        "            total_weight += weight\n",
        "            value = float(getattr(result, metric, 0.0))\n"
        "            if value > 0:\n"
        "                score += value * weight\n"
        "                total_weight += weight\n",
        "test_real_zero_scores_are_not_dropped or test_missing_metric_leaves_the_denominator",
    ),
    (
        "M102 没算的指标被当成适用（按 0 分拉低综合分）",
        RAG_EVALUATOR,
        '            applicable["correctness"] = False\n',
        '            applicable["correctness"] = True\n',
        "test_missing_metric_leaves_the_denominator",
    ),
    (
        "M103 details 又留空（分数来源不可见）",
        RAG_EVALUATOR,
        "        result.details = self._build_details(result, applicable)\n",
        "        result.details = {}\n",
        "test_details_says_who_computed_each_metric or test_missing_metric_leaves_the_denominator",
    ),
    (
        "M104 说明接口又自己写一份指标名",
        EVAL_API,
        '                    "name": info["name"],\n' '                    "desc": info["desc"],\n',
        '                    "name": key,\n' '                    "desc": key,\n',
        "test_metric_names_have_one_source",
    ),
    (
        "M105 批量汇总又把真实 0 分剔除",
        RAG_EVALUATOR,
        "            values = [\n"
        "                getattr(r, metric)\n"
        "                for r in results\n"
        '                if (r.details.get("metrics", {}).get(metric, {}) or {}).get("applicable", True)\n'
        "            ]\n",
        "            values = [getattr(r, metric) for r in results if getattr(r, metric) > 0]\n",
        "test_batch_average_keeps_zero_scores",
    ),
    (
        "M106 结果卡片又不标分数来源",
        INDEX,
        "      <div class=\"k\">${esc(m.name)} <span class=\"pill ${m.method==='llm'?'good':'dim'}\">${esc(m.method_label)}</span></div>\n",
        '      <div class="k">${esc(m.name)}</div>\n',
        "test_result_card_shows_method_and_basis",
    ),
    (
        "M107 未计算的指标又直接不画",
        INDEX,
        "  const off=keys.filter(k=>ms[k].applicable===false);\n",
        "  const off=[];\n",
        "test_uncomputed_metrics_are_shown_with_a_reason",
    ),
    (
        "M108 大模型给的 0 分又被当成「没参与」（最差答案拿最高分）",
        REFLECTION,
        "        llm_result = self._llm_based_evaluate(query, answer, ctx_text)\n"
        "        if llm_result is not None:\n",
        "        llm_result = self._llm_based_evaluate(query, answer, ctx_text)\n"
        "        if llm_result is not None and llm_result[0] > 0:\n",
        "test_real_zero_from_llm_is_counted_not_dropped or test_a_zero_is_not_the_same_as_no_llm",
    ),
    (
        "M109 分数来源不标了（分不清模型说它差 / 模型没参与）",
        REFLECTION,
        '            score_source = "rule+llm"\n',
        '            score_source = "rule"\n',
        "test_score_source_says_who_computed_it",
    ),
    (
        "M110 JSON 里没有 score 时凭空补一个 70 分",
        REFLECTION,
        '                raw = result.get("score")\n',
        '                raw = result.get("score", 70)\n',
        "test_missing_score_field_is_not_replaced_by_a_made_up_number",
    ),
    (
        "M111 改进后的正文又不回传给调用方",
        REFLECTION,
        '            "improved_answer": self.improved_answer,\n',
        '            "improved_answer": None,\n',
        "test_improved_answer_is_returned_to_the_caller or test_reflection_page_shows_the_improved_answer",
    ),
    (
        "M112 反思评估页又去读不存在的 r.score",
        INDEX,
        "  const score=Number(r.quality_score);\n",
        "  const score=Number(r.score);\n",
        "test_reflection_page_reads_the_field_the_api_returns",
    ),
    (
        "M113 智能体运行结果又去读不存在的 d.tokens",
        INDEX,
        "        ${(d.usage&&d.usage.total_tokens)?`<span class=\"pill dim\">${d.usage.total_tokens} tokens</span>`:''}\n",
        "        ${d.tokens?`<span class=\"pill dim\">${d.tokens} tokens</span>`:''}\n",
        "test_agent_run_reads_tokens_from_usage",
    ),
    (
        "M114 待办聚合又把纯数组当 {items:[...]} 用",
        INDEX,
        "    const n=(Array.isArray(d)?d:(d.items||[])).length;\n",
        "    const n=(d.items||d.requests||[]).length;\n",
        "test_todo_badge_handles_a_bare_array or test_pending_reviews_are_actually_counted",
    ),
    (
        "M115 导航引用的图标名从 ICONS 表里消失（窄屏下变成空方块）",
        INDEX,
        "  link:'",
        "  _link:'",
        "test_every_nav_icon_name_exists or test_every_icon_call_name_exists",
    ),
    (
        "M116 图标查表退回「查不到就给空字符串」的静默回退",
        INDEX,
        'const icon=n=>`<svg viewBox="0 0 24 24">${icoPath(n)}</svg>`;',
        "const icon=n=>`<svg viewBox=\"0 0 24 24\">${ICONS[n]||''}</svg>`;",
        "test_icon_lookup_never_falls_back_to_a_blank",
    ),
    (
        "M117 收窄规则不按 .open 分流（展开后标签仍被压住）",
        INDEX,
        "  .side:not(.open) .nav-item>span:not(.ico){display:none}\n",
        "  .side .nav-item>span:not(.ico){display:none}\n",
        "test_narrow_nav_drawer_works_in_browser",
    ),
    (
        "M118 抽屉展开宽度退回 62px",
        INDEX,
        "  .side.open{width:228px;box-shadow:var(--shadow-md)}\n",
        "  .side.open{width:62px;box-shadow:var(--shadow-md)}\n",
        "test_narrow_nav_drawer_works_in_browser or test_narrow_sidebar_can_expand_into_a_labelled_drawer",
    ),
    (
        "M119 两个导航入口又共用一个图标（窄屏下分不开）",
        INDEX,
        # 第 179 轮：用户与权限撤出导航 → 换成仍在导航里的「问题反馈」，
        # 把它的图标改成与「问答对」相同的 message（窄屏只剩图标时就分不开）。
        "    {id:'recommend',ico:'tag',name:'问题反馈',crumb:'用户反馈与推荐配置'},",
        "    {id:'recommend',ico:'message',name:'问题反馈',crumb:'用户反馈与推荐配置'},",
        "test_no_two_nav_entries_share_an_icon",
    ),
    (
        "M120 JS 与 CSS 的窄屏断点对不上（点按钮静默无反应）",
        INDEX,
        "@media (max-width:980px){",
        "@media (max-width:960px){",
        "test_the_js_breakpoint_agrees_with_the_css_one",
    ),
    (
        "M121 导航项退回裸 div（键盘 Tab 不到、按不动）",
        INDEX,
        "      b.setAttribute('role','button');\n      b.tabIndex=0;\n",
        "      /* 变异：退回裸 div */\n",
        "test_nav_items_are_keyboard_reachable or test_nav_is_operable_by_keyboard_in_browser",
    ),
    (
        "M122 标记当前页又写回第二份就地循环",
        INDEX,
        # 第 169 轮：切页多了一行「复位全屏」，锚点跟着带上下文重指（只替第一处，必须唯一）
        "  afMarkNav(id);\n  // 切页先复位全屏：编辑器页退出后若不复位，新页会是一屏没有导航的画面。\n  afFullScreen(false);",
        "  document.querySelectorAll('.nav-item').forEach(n=>n.classList.toggle('active',n.dataset.id===id));\n  afFullScreen(false);",
        "test_active_page_is_marked_in_exactly_one_place",
    ),
    (
        "M123 抽屉展开后不把焦点移进侧栏",
        INDEX,
        "  if(on&&!was){\n    const first=side.querySelector('.nav-item.active')||side.querySelector('.nav-item');\n    if(first)first.focus();\n  }else if(",
        "  if(false){\n    const first=side.querySelector('.nav-item.active')||side.querySelector('.nav-item');\n    if(first)first.focus();\n  }else if(",
        "test_nav_is_operable_by_keyboard_in_browser",
    ),
    (
        # 第 83 轮：签名收窄成 (id, html, init, refresh)（身份改由 NAV 提供），
        # 锚点**重指**到新代码（锚点不删，只是跟着代码走）。
        "M124 registerPage 丢掉 refresh 参数（refresh 又成死分支）",
        INDEX,
        # 第 156 轮：pages 对象多存一个 group（顶栏面包屑），锚点同轮重指。
        # 第 179 轮：身份回落到 OFFNAV_META，锚点带上下文重指（只替第一处，必须唯一）
        "function registerPage(id,html,init,refresh){\n  const sec=document.createElement('section');sec.className='page';sec.id='page-'+id;sec.innerHTML=html;\n  content.appendChild(sec);\n  // 不在导航里的页面（第 179 轮撤出导航的那批）身份来自 OFFNAV_META，不显示裸 id\n  const meta=NAV_INDEX[id]||{name:(OFFNAV_META[id]||{}).name||id,crumb:''};",
        "function registerPage(id,html,init){\n  const sec=document.createElement('section');sec.className='page';sec.id='page-'+id;sec.innerHTML=html;\n  content.appendChild(sec);\n  // 不在导航里的页面（第 179 轮撤出导航的那批）身份来自 OFFNAV_META，不显示裸 id\n  const meta=NAV_INDEX[id]||{name:(OFFNAV_META[id]||{}).name||id,crumb:''};",
        "test_register_page_accepts_a_refresh_hook or test_admin_pages_register_a_refresh_hook",
    ),
    (
        "M125 读失败又被吞成 null（运行追踪的链路请求）",
        INDEX,
        "      get('/api/runtime/runs/'+runId+'/trace').catch(e=>{traceErr=e;return null;}),",
        "      get('/api/runtime/runs/'+runId+'/trace').catch(()=>null),",
        "test_no_read_failure_is_swallowed_into_null or test_trace_failure_is_not_rendered_as_no_events",
    ),
    # 第 195 轮：原 M126「系统设置页把读不出来写成未配置」删掉了 ——
    # 那一页照参考站换成「主题配置」（外观配置，不读接口），对应用例
    # test_settings_never_claims_unconfigured_on_read_failure 已随页面一并删除，
    # 这条变异从此没有能抓住它的判据（留着就是一条永远「没抓住」的假账）。
    (
        "M127 用量分析失败分支只改一个容器（统计卡留旧数字）",
        INDEX,
        "    $('anMsg').textContent='统计失败';\n    $('anStats').innerHTML=errBox(e,'重试','anLoad()');\n    $('anTrend').innerHTML=errBox(e,'重试','anLoad()');\n    $('anStrategy').innerHTML=errBox(e,'重试','anLoad()');\n    $('anModel').innerHTML=errBox(e,'重试','anLoad()');\n    $('anNote').textContent=FAIL_TEXT;",
        "    $('anMsg').textContent='';\n    $('anTrend').innerHTML=errBox(e);",
        "test_analytics_does_not_keep_stale_numbers_on_failure or test_analytics_failure_touches_every_container",
    ),
    (
        "M128 用户列表失败时元信息行留着「共 N 个用户」",
        INDEX,
        "    $('usMeta').textContent='用户列表加载失败';",
        "    /* 变异：不动 usMeta */",
        "test_list_meta_lines_change_on_failure",
    ),
    (
        "M129 密钥列表失败时元信息行留着「共 N 条」",
        INDEX,
        "    $('akMeta').textContent='密钥列表加载失败';",
        "    /* 变异：不动 akMeta */",
        "test_list_meta_lines_change_on_failure",
    ),
    (
        "M130 系统监控页去掉刷新入口",
        INDEX,
        '  <button class="btn ghost sm" onclick="monLoad()">刷新</button>\n',
        "",
        "test_monitor_has_a_refresh_entry_and_a_timestamp",
    ),
    (
        "M131 知识库轮询又用 location.hash 判断当前页",
        INDEX,
        "    if(afOnPage('kb'))kbLoadDocs({silent:true});",
        "    if(location.hash.includes('kb'))kbLoadDocs({silent:true});",
        "test_page_identity_is_not_read_from_the_url_hash or test_kb_auto_refresh_is_gated_on_the_current_page",
    ),
    (
        "M132 上传后的延迟刷新又用 location.hash 判断当前页",
        INDEX,
        "    for(const ms of [2000,6000,15000])setTimeout(()=>{pages.kb.inited=false;if(afOnPage('kb'))showPage('kb');},ms);",
        "    for(const ms of [2000,6000,15000])setTimeout(()=>{pages.kb.inited=false;if(location.hash.includes('kb'))showPage('kb');},ms);",
        "test_page_identity_is_not_read_from_the_url_hash or test_kb_auto_refresh_is_gated_on_the_current_page",
    ),
    (
        "M133 文档列表去掉手动刷新入口",
        INDEX,
        '      <button class="btn ghost sm" type="button" onclick="kbLoadDocs()" title="立刻取一次最新状态，不必等自动刷新">刷新</button>\n',
        "",
        "test_document_list_has_a_manual_refresh_entry or test_manual_refresh_actually_refetches",
    ),
    (
        "M134 afOnPage 不再看当前页（恒真）",
        INDEX,
        "window.afOnPage=id=>curPageId===id;",
        "window.afOnPage=id=>!!id;",
        "test_page_identity_has_a_single_helper or test_auto_refresh_fires_only_on_its_own_page",
    ),
    (
        "M135 iqSelected 又回去读 DOM 的 checked（勾选又只存在界面里）",
        INDEX,
        "  const alive=new Set(iqCache.map(x=>x.id));\n  return [...iqSel].filter(id=>alive.has(id));",
        "  return Array.from(document.querySelectorAll('[data-iqsel]')).filter(el=>el.checked)\n    .map(el=>parseInt(el.dataset.iqsel,10));",
        "test_selection_is_stored_in_data_not_dom or test_selection_survives_a_real_rerender",
    ),
    (
        "M136 渲染时不再回填勾选状态",
        INDEX,
        "<td><input type=\"checkbox\" data-iqsel=\"${x.id}\" ${iqSel.has(x.id)?'checked':''}",
        '<td><input type="checkbox" data-iqsel="${x.id}"',
        "test_checkbox_restores_selection_on_render or test_selection_survives_a_real_rerender",
    ),
    (
        "M137 搜索框退回「每敲一个字发一次请求」",
        INDEX,
        'oninput="iqSearch()"',
        'oninput="iqLoad()"',
        "test_search_is_debounced_and_resets_paging or test_search_debounce_and_offset_reset_in_browser",
    ),
    (
        "M138 搜索时不重置分页偏移",
        INDEX,
        "    iqLoad();\n  },300);",
        "    iqLoad('page');\n  },300);",
        "test_search_is_debounced_and_resets_paging or test_search_debounce_and_offset_reset_in_browser",
    ),
    (
        "M139 iqEdit 又拉一页列表再 find（超过 100 条就报「未找到」）",
        INDEX,
        "    const it=unwrap(await get('/api/knowledge-base/index-questions/'+id))||{};",
        "    const _d=unwrap(await get('/api/knowledge-base/index-questions'))||{};\n    const it=(_d.items||[]).find(x=>x.id===id);",
        "test_edit_uses_the_detail_endpoint",
    ),
    (
        "M140 密钥又退回公开的默认值",
        CORE_AUTH,
        "    def get_secret_key() -> str:\n"
        '        """获取 JWT 签名密钥（解析规则见 :func:`resolve_secret_key`）。"""\n'
        "        return resolve_secret_key()[0]",
        "    def get_secret_key() -> str:\n" '        return "your-secret-key-change-in-production"',
        "test_the_public_default_appears_only_in_the_blacklist or test_token_forged_with_the_public_default_is_rejected",
    ),
    (
        "M141 环境变量里的公开默认密钥不再被拒",
        CORE_AUTH,
        "    if env_secret:\n        if _is_leaked(env_secret):",
        "    if env_secret:\n        if False:",
        "test_leaked_secret_is_refused_from_env",
    ),
    (
        "M142 临时密钥不缓存（每调用一次换一把）",
        CORE_AUTH,
        # 第 124 轮：临时密钥那一段前面多了「共享密钥文件」一层，锚点跟着下移一行。
        "    if _ephemeral_secret is None:\n        shared = _shared_secret_file()",
        "    if True:\n        shared = _shared_secret_file()",
        "test_ephemeral_secret_is_stable_within_one_process",
    ),
    (
        "M143 白名单恒真（什么都放行）",
        AUTH_MW,
        "        if path in self.blocked_paths:\n            return False\n"
        "        return path in self.public_paths or path.startswith(self.public_prefixes)",
        "        return True",
        "test_business_endpoints_require_credentials or test_no_business_api_route_is_whitelisted",
    ),
    (
        "M144 白名单恒假（连首页与登录都挡住）",
        AUTH_MW,
        "        if path in self.blocked_paths:\n            return False\n"
        "        return path in self.public_paths or path.startswith(self.public_prefixes)",
        "        return False",
        "test_whitelist_stays_reachable_without_identity or test_pages_and_probes_still_load",
    ),
    (
        "M145 中间件不再拒绝未认证请求",
        AUTH_MW,
        "        user, reason = check_identity(extract_bearer_token(request))\n" "\n" '        if reason == "invalid":',
        "        user, reason = check_identity(extract_bearer_token(request))\n" "\n" "        if False:",
        "test_business_endpoints_require_credentials",
    ),
    (
        "M146 public_paths 变成覆盖语义（写一个路径就关掉首页与登录）",
        AUTH_MW,
        '        self.public_paths = frozenset(_DEFAULT_PUBLIC_PATHS) | frozenset(cfg.get("public_paths") or [])',
        '        self.public_paths = frozenset(cfg.get("public_paths") or [])',
        "test_public_paths_appends_rather_than_replaces",
    ),
    (
        "M147 blocked_paths 失效（运维收不紧白名单）",
        AUTH_MW,
        "        if path in self.blocked_paths:\n            return False\n",
        "",
        "test_blocked_paths_can_tighten",
    ),
    (
        "M148 前端 api() 不再带凭据",
        INDEX,
        "  const res=await fetch(url,{...opt,headers:afAuthHeaders(base)});",
        "  const res=await fetch(url,{...opt,headers:base});",
        "test_api_attaches_the_token or test_every_raw_fetch_carries_credentials",
    ),
    (
        "M149 对话流式请求丢掉凭据（那一处会 401，别处正常）",
        INDEX,
        "    const res=await fetch(url,{method:'POST',headers:afAuthHeaders({'Content-Type':'application/json'}),body:JSON.stringify(payload),signal:ctrl.signal});",
        "    const res=await fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload),signal:ctrl.signal});",
        "test_every_raw_fetch_carries_credentials",
    ),
    (
        "M150 401 不再转成「去登录」",
        INDEX,
        "    if(res.status===401&&!opt.__noAuthRetry)afOn401();\n",
        "",
        "test_401_goes_to_login_instead_of_a_generic_error",
    ),
    (
        "M151 状态接口拿不到时断言「鉴权已启用」（登录墙会顶掉正在渲染的页面）",
        INDEX,
        "    afAuthEnabled=false;\n    afCaptchaEnabled=false;\n    afAuthKnown=false;\n    console.warn('[afAuthInit]",
        "    afAuthEnabled=true;\n    afCaptchaEnabled=false;\n    afAuthKnown=false;\n    console.warn('[afAuthInit]",
        "test_unknown_status_does_not_claim_auth_is_on",
    ),
    (
        "M152 退出登录后不标记当前页未初始化（再进这一页毫无反应）",
        INDEX,
        "  const p=curPageId?pages[curPageId]:null;\n  if(p)p.inited=false;\n  afShowLoginGate('已退出登录','info');",
        "  afShowLoginGate('已退出登录','info');",
        "test_the_login_page_keeps_the_app_rebuildable",
    ),
    (
        "M153 runtime.html 的请求丢掉凭据",
        RUNTIME_HTML,
        '        headers: authHeaders({ "Content-Type": "application/json" }),',
        '        headers: { "Content-Type": "application/json" },',
        "test_runtime_page_carries_credentials",
    ),
    (
        "M154 配置不再惰性加载（config.yaml 又变回死配置）",
        CORE_CONFIG,
        '        ConfigFactory._ensure_loaded()\n\n        keys = key.split(".")',
        '        keys = key.split(".")',
        "test_a_fresh_process_reads_the_file_without_an_explicit_load",
    ),
    (
        "M155 主应用不再注册鉴权中间件",
        MAIN_PY,
        "register_rate_limit(app)\nregister_auth(app)",
        "register_rate_limit(app)",
        "test_the_leaks_found_before_the_fix_are_now_401 or test_pages_and_probes_still_load",
    ),
    (
        "M156 防爆破层又收进「每次开页面都会调」的探针（开页面就把额度耗光）",
        RATE_LIMIT_MW,
        '_CREDENTIAL_PATHS = frozenset({"/api/auth/login", "/api/auth/register"})',
        '_CREDENTIAL_PATHS = frozenset({"/api/auth/login", "/api/auth/register",'
        ' "/api/auth/status", "/api/auth/me", "/api/auth/refresh"})',
        "test_page_load_probes_do_not_consume_the_login_budget or test_only_credential_verifying_paths_use_the_auth_tier",
    ),
    # ---- 第 24 轮：URL 即页面状态（深链接 / F5 / 前进后退）----
    (
        "M157 切页不再写回 URL（地址栏与界面脱节）",
        INDEX,
        "  afSyncHash(id,opts&&opts.replaceHash);",
        "  void 0;",
        "test_show_page_is_the_only_writer_of_the_url or test_url_follows_navigation",
    ),
    (
        "M158 首屏不再从 URL 读页面（F5 回到默认页）",
        INDEX,
        "  const wantHash=afHashId();",
        "  const wantHash='';",
        "test_boot_reads_the_page_from_the_url",
    ),
    (
        "M159 首屏改用直接赋值写 hash（多一条「没有 hash」的幻影历史）",
        INDEX,
        "showPage(firstId,{replaceHash:true})",
        "showPage(firstId)",
        "test_boot_reads_the_page_from_the_url",
    ),
    (
        "M160 URL 里的页面 id 不存在时静默落到默认页",
        INDEX,
        "  if(known&&!pages[wantHash]){",
        "  if(false){",
        "test_unknown_page_id_is_reported_not_swallowed or test_boot_with_an_unknown_hash_reports_it",
    ),
    (
        # 第 85 轮：锚点重指——`emptyBox` 的第一个实参由 `denied?…:…` 决定，
        # 文案不再写死在调用处（原先写死 `'找不到这个页面'`）。
        "M161 「页面不存在」又写 #content.innerHTML（把 41 个页面的 DOM 一起清掉）",
        INDEX,
        "  afShowNotice(AF_PAGE_ERROR_ID,\n    emptyBox(denied?'需要管理员权限':'找不到这个页面',",
        "  $('content').innerHTML=(emptyBox(denied?'需要管理员权限':'找不到这个页面',",
        "test_the_page_not_found_branch_does_not_wipe_the_app or test_content_is_never_written_directly",
    ),
    (
        # 第 126 轮：登录页是 .app 的兄弟节点，显示它不许碰内容区。
        "M162 登录页又写 #content.innerHTML（退出登录后再也回不来）",
        INDEX,
        "window.afShowLoginGate=(msg,kind)=>{\n  const g=$('afLoginGate');if(!g)return;",
        "window.afShowLoginGate=(msg,kind)=>{\n  $('content').innerHTML='';\n  const g=$('afLoginGate');if(!g)return;",
        "test_the_login_page_does_not_wipe_the_app or test_content_is_never_written_directly",
    ),
    (
        "M163 后退被守卫拦下后不还原 URL（地址栏与界面互相矛盾）",
        INDEX,
        "  if(ok===false&&curPageId)afSyncHash(curPageId);",
        "  void 0;",
        "test_the_back_button_goes_through_the_leave_guard",
    ),
    (
        "M164 不再监听 hashchange（手改 URL / 前进后退界面不动）",
        INDEX,
        "window.addEventListener('hashchange',()=>{",
        "window.addEventListener('hashchange-disabled',()=>{",
        "test_hashchange_is_wired_to_one_handler",
    ),
    (
        "M165 读 hash 的地方散开了（同一件事两个来源）",
        INDEX,
        "function afHashId(){\n  const h=location.hash||'';",
        "function afHashId(){\n  if(location.hash==='#/x')return 'x';\n  const h=location.hash||'';",
        "test_page_identity_is_still_not_read_from_the_url",
    ),
    (
        "M167 hash 退回裸 #<id>（与元素 id content 撞车）",
        INDEX,
        "const AF_HASH_PREFIX='#/';",
        "const AF_HASH_PREFIX='#';",
        "test_the_hash_format_cannot_collide_with_an_element_id",
    ),
    (
        "M168 离开页面时不再停掉后台任务（看不见的轮询继续发请求）",
        INDEX,
        "  const stop=LEAVE_CLEANUP[from];",
        "  const stop=null;",
        "test_polling_stops_when_leaving_the_page",
    ),
    (
        "M169 只有一条换页路径接了离开守卫（切到不存在的页会绕过清理）",
        INDEX,
        "    if(curPageId!==id&&!await afLeaveOk())return false;\n    afPageError(id,(opts&&opts.fromHash)",
        "    afPageError(id,(opts&&opts.fromHash)",
        "test_polling_stops_when_leaving_the_page",
    ),
    # —— 第 25 轮：权限从来没有被强制过 ——
    (
        "M170 require_admin 不再看 is_admin（任何登录用户都是管理员）",
        CORE_AUTH,
        '    if not authenticated.get("is_admin", False):',
        '    if not authenticated.get("is_admin", True):',
        "test_every_admin_route_answers_403_to_a_normal_user or test_a_normal_user_cannot_promote_itself",
    ),
    (
        "M171 用户模块整块丢掉管理员依赖（自己把自己变成管理员）",
        USER_API,
        'router = APIRouter(prefix="/api/users", tags=["用户与权限"], dependencies=[Depends(require_admin)])',
        'router = APIRouter(prefix="/api/users", tags=["用户与权限"])',
        "test_the_protected_routes_are_exactly_the_declared_ones or test_a_normal_user_cannot_take_over_the_admin_password",
    ),
    (
        "M172 新加一个写接口却不分类（「没想过」不允许存在）",
        SKILLS_API,
        '@router.post("/reload", summary="重新扫描自定义技能", dependencies=[Depends(require_admin)])',
        '@router.post("/reload", summary="重新扫描自定义技能", dependencies=[Depends(require_admin)])\n@router.post("/zz-probe", summary="探针")',
        "test_every_write_route_is_in_exactly_one_list",
    ),
    (
        "M173 afIsForbidden 恒假（403 又变成「加载失败」）",
        INDEX,
        "const afIsForbidden=e=>!!e&&e.status===403;",
        "const afIsForbidden=e=>false;",
        "test_a_forbidden_page_renders_the_reason_not_a_failure or test_err_box_branches_on_the_status_code_not_the_text",
    ),
    (
        "M174 管理页的 403 分支不再触发（整块内容照常渲染）",
        INDEX,
        "    if(afIsForbidden(e)){usShowDenied();return;}",
        "    if(false){usShowDenied();return;}",
        "test_a_forbidden_page_renders_the_reason_not_a_failure",
    ),
    (
        "M175 新库又不用用户指定的 admin123 出厂口令",
        # 第 102 轮：管理员创建从 app/main.py 抽到 app/services/bootstrap.py
        # （init_db 原先复制了一份且必然失败）。锚点随实现走，语义没变。
        # 第 124 轮：那段实现移进锁内的 `_seed_default_admin()`，少一层缩进。
        # 第 148 轮：用户指定出厂口令 admin/admin123，随机生成已不存在；
        # 这条变异改为「新库不给 admin123」——判断翻转，守卫仍在守同一件事。
        BOOTSTRAP_PY,
        "            chosen = env_password or DEFAULT_ADMIN_PASSWORD",
        '            chosen = env_password or "not-the-default-148"',
        "test_a_fresh_database_uses_the_admin123_default_requested_by_the_user",
    ),
    (
        "M176 中间件不再拦「必须先改口令」的账号",
        AUTH_MW,
        '        if user.get("must_change_password") and path not in _MUST_CHANGE_ALLOWED:',
        "        if False:",
        "test_an_ordinary_request_is_refused",
    ),
    (
        "M177 登录时不再把 mcp 声明写进 Token（强制改密只是提示）",
        AUTH_API,
        '                "mcp": bool(user.must_change_password),',
        '                "mcp": False,',
        "test_login_reports_and_encodes_the_flag",
    ),
    (
        "M178 require_admin 在鉴权关闭时也硬拦（显式关闭的配置直接坏掉）",
        CORE_AUTH,
        "    if not auth_enabled():\n        # 匿名占位而不是 None",
        "    if False:\n        # 匿名占位而不是 None",
        "test_explicitly_disabled_auth_leaves_admin_routes_open",
    ),
    (
        "M179 改密白名单里混进一个业务路径",
        AUTH_MW,
        '        "/api/auth/password",\n        "/api/auth/me",',
        '        "/api/auth/password",\n        "/api/conversations",\n        "/api/auth/me",',
        "test_the_allowlist_does_not_open_anything_business",
    ),
    (
        "M180 改完口令不清 must_change_password（标记再也摘不掉）",
        CORE_AUTH,
        "                row.must_change_password = False",
        "                row.must_change_password = True",
        "test_changing_the_password_clears_the_flag",
    ),
    (
        "M181 自助改密不校验旧口令（知道用户名就能改别人的）",
        CORE_AUTH,
        '                if not PasswordHasher.verify(old_password, row.hashed_password or ""):\n                    return False, "旧口令不正确"',
        '                if False:\n                    return False, "旧口令不正确"',
        "test_wrong_old_password_is_refused",
    ),
    (
        "M182 formModal 不支持 password（重置口令时明文显示）",
        INDEX,
        "    const t=f.type==='number'?'number':(f.type==='password'?'password':'text');",
        "    const t=f.type==='number'?'number':'text';",
        "test_form_modal_can_render_a_password_field",
    ),
    (
        "M183 强制改密弹窗可以关掉（关掉后界面点不动又说不清）",
        INDEX,
        "  if($('modalMask').dataset.locked==='1')return;",
        "  if(false)return;",
        "test_the_forced_change_modal_cannot_be_dismissed",
    ),
    (
        "M184 api() 不把状态码挂到 Error 上（只能靠文案判断）",
        INDEX,
        "    err.status=res.status;",
        "    err.status=0;",
        "test_the_status_code_is_attached_to_the_error",
    ),
    (
        "M185 管理员重置别人口令后不要求本人改",
        USER_API,
        "                user.must_change_password = True\n\n            session.flush()",
        "                user.must_change_password = False\n\n            session.flush()",
        "test_an_admin_reset_forces_the_owner_to_change_it",
    ),
    (
        "M186 防爆破层又按「请求数」计数（成功登录也消耗配额）",
        RATE_LIMIT_MW,
        "        failures_only = path in _COUNT_FAILURES_ONLY",
        "        failures_only = False",
        "test_successful_logins_never_consume_the_budget or test_a_successful_login_does_not_drop_the_remaining_header",
    ),
    (
        "M187 失败尝试不记账（防爆破层形同虚设）",
        RATE_LIMIT_MW,
        "        if failures_only and response.status_code >= 400:",
        "        if False:",
        "test_failed_logins_are_limited_after_five or test_failures_are_still_counted_after_successes",
    ),
    (
        "M188 注册也被算成「只数失败」（建号不再有上限）",
        RATE_LIMIT_MW,
        '_COUNT_FAILURES_ONLY = frozenset({"/api/auth/login"})',
        '_COUNT_FAILURES_ONLY = frozenset({"/api/auth/login", "/api/auth/register"})',
        "test_register_still_counts_every_request or test_register_is_request_counted",
    ),
    (
        "M189 登录与注册共用一个限流桶（注册 5 次就把登录额度耗光）",
        RATE_LIMIT_MW,
        '            return f"auth:{path}", self.tiers["auth"]',
        '            return "auth", self.tiers["auth"]',
        "test_login_and_register_do_not_share_one_bucket or test_only_credential_verifying_paths_use_the_auth_tier",
    ),
    (
        "M190 离开页面后轮询还能被迟到的响应拉起来（清理不「粘」）",
        INDEX,
        "  if(mePollTimer||meAway)return;",
        "  if(mePollTimer)return;",
        "test_the_rearm_is_gated_on_having_left_the_page or test_a_late_response_cannot_restart_the_polling",
    ),
    (
        "M191 离开页面时只停表、不记「已经走了」",
        INDEX,
        "window.registerLeaveCleanup('modelEval',meLeave);",
        "window.registerLeaveCleanup('modelEval',meStopPoll);",
        "test_leaving_registers_both_stop_and_the_away_flag or test_a_late_response_cannot_restart_the_polling",
    ),
    # M192–M196（第 26/27 轮那批「顶栏预算」变异）随第 227 轮的顶栏重设计**整组撤除**：
    # 它们锚的 `#afUserName/…{display:none!important}`、`.af-user-menu{display:inline-flex}`、
    # `.topbar .af-help-btn`、`.topbar .spacer`、`.gsearch input{width:80px}` 都不再存在
    # （用户入口搬进侧栏账号菜单，搜索搬进弹层），对应守卫也已改判据。
    # 同一意图由本轮新增的 M1121/M1122/M1123 继续守着。
    (
        "M1128 状态列退回直接印英文值（pill 忽略后端给的中文展示名）",
        INDEX,
        "const cls=m[String(status).toLowerCase()]||'dim';return `<span class=\"pill ${cls}\">${esc(text||status)}</span>`;",
        "const cls=m[String(status).toLowerCase()]||'dim';return `<span class=\"pill ${cls}\">${esc(status)}</span>`;",
        "test_status_column_uses_the_backend_display_name",
    ),
    (
        "M1139 素材的条数上限被绕过（可以无限堆积）",
        PPT_API,
        "            if existing >= MAX_MATERIALS:",
        "            if False:",
        "test_rejects_when_quota_is_reached",
    ),
    (
        "M1137 xlsx 分支不遍历工作表（表名与内容都丢了，却仍返回成功）",
        TEXT_EXTRACT,
        "        for sheet in book.worksheets:",
        "        for sheet in []:",
        "test_xlsx_text",
    ),
    (
        "M1136 轻量解析模块又把 torch 搬回顶层（拆分白做，上传接口重新背上冷启动）",
        TEXT_EXTRACT,
        "from typing import Optional",
        "import torch  # noqa: F401\nfrom typing import Optional",
        "test_module_never_imports_models_or_vectorstores",
    ),
    (
        "M1135 PPT 生成请求漏掉已上传素材（上传区变装饰）",
        INDEX,
        "material_ids:ppMats.map(m=>m.id)",
        "",
        "test_upload_material_is_a_real_entry",
    ),
    (
        "M1134 素材名前的类型图标被摘掉（退回纯文字）",
        INDEX,
        '<div class="fm-name">${fmIcon(it.file_name)}',
        '<div class="fm-name">',
        "test_file_name_cell_carries_a_type_icon",
    ),
    (
        "M1132 PPT 生成请求漏掉所选知识库（选择器变成装饰）",
        INDEX,
        "knowledge_base_ids:[...ppKbSel]",
        "",
        "test_kb_picker_is_a_real_entry",
    ),
    (
        "M1133 后端收下 knowledge_base_ids 却把兜底文案拼进提示词（检索白做了）",
        PPT_API,
        "context=context",
        "context=NO_KB_CONTEXT",
        "test_prompt_has_a_context_slot_and_gets_the_retrieved_text",
    ),
    (
        "M1131 文件列表模板的注释里又出现反引号（模板提前闭合，整页渲染成 NaN）",
        INDEX,
        "中文标题仍要翻译流水线，没跑过就显示半角连字符（参考站实测）",
        "中文标题仍要翻译流水线，没跑过就显示半角 `-`（参考站实测）",
        "test_page_templates_are_not_cut_short",
    ),
    (
        "M1130 节点面板条目退回「只有名称」，描述只能悬停看 title",
        INDEX,
        '<span class="ds">${esc(t.desc||\'\')}</span>',
        '<span class="ds"></span>',
        "test_item_renders_name_and_a_visible_description",
    ),
    (
        "M1129 PPT 空态退回纯文字（丢掉参考站那张插图与实测尺寸）",
        INDEX,
        'class="empty-ppt" style="grid-column:1/-1"',
        'class="empty" style="grid-column:1/-1"',
        "test_empty_state_uses_the_reference_illustration_and_metrics",
    ),
    (
        "M1126 素材页「全选」退回对整个 mtItems 下手（看不见的行也被勾上）",
        INDEX,
        "window.mtSelAll=on=>{ mtRows.forEach(",
        "window.mtSelAll=on=>{ mtItems.forEach(",
        "test_select_all_only_touches_rendered_rows",
    ),
    (
        "M1127 素材页行内勾选框没接 mtToggle（勾了不算数，批量删除永远弹不出来）",
        INDEX,
        'onchange="mtToggle(${it.id},this.checked)"',
        'onchange=""',
        "test_row_has_a_real_selection_column",
    ),
    (
        "M1124 标签 PUT 把「没传 enabled」当成启用（编辑名字就把停用标签悄悄改回启用）",
        ANALYSIS_SVC,
        "                # 是否启用：不传=不动，否则停用过的标签会被 PUT 静默改回启用（R234 同类坑）\n"
        "                if enabled is not None:\n"
        "                    row.enabled = 1 if enabled else 0",
        "                # 是否启用：不传=不动，否则停用过的标签会被 PUT 静默改回启用（R234 同类坑）\n"
        "                if True:\n"
        "                    row.enabled = 1 if enabled is None else (1 if enabled else 0)",
        "test_tag_enabled_and_description_are_real_fields",
    ),
    (
        "M1125 标签分类表的「是否启用」退回写死的「—」",
        INDEX,
        "<td>${c.enabled?'是':'否'}</td>",
        '<td class="sub" style="margin:0">—</td>',
        "test_tag_tables_and_dialogs_carry_enabled_and_remark",
    ),
    (
        "M197 窄屏搜索提示语仍写着「Ctrl + K」",
        INDEX,
        "  i.placeholder=narrow?'搜索…':'搜索功能…  Ctrl + K';",
        "  i.placeholder='搜索功能…  Ctrl + K';",
        "test_the_search_entry_lives_in_the_account_menu",
    ),
    (
        "M198 健康状态只探一次，之后永不更新（服务挂了还说「运行正常」）",
        INDEX,
        "  afHealthTimer=setInterval(()=>{afCheckHealth();},30000);",
        "  afHealthTimer=null;",
        "test_health_is_re_probed_instead_of_probed_once or test_the_health_timer_is_really_armed_and_the_pill_opens",
    ),
    (
        # 第 227 轮：健康指示搬进账号菜单，正常态也写清文字（菜单有一整行余量）；
        # 但「异常时必须看得见」这条不变 —— 把 hlabel 永久藏掉就等于看不见故障。
        "M199 账号菜单里的健康指示没有文字（异常时也只剩一个圆点）",
        INDEX,
        "  #healthPill .hlabel{display:inline}",
        "  #healthPill .hlabel{display:none}",
        "test_at_390px_every_topbar_entry_is_hit_testable",
    ),
    (
        "M200 未登录时账号菜单不直接给登录框（多套一层，退出就登不回去）",
        INDEX,
        "  if(!afUser)return afLoginForm();",
        "  if(!afUser)return toast('请先登录','err');",
        "test_the_account_menu_still_leads_to_login or test_the_account_menu_is_the_same_entry_in_both_states",
    ),
    (
        "M201 get 又丢掉第二个参数（__noAuthRetry 变成一句注释）",
        INDEX,
        "const get=(u,o)=>api(u,o);",
        "const get=u=>api(u);",
        "test_get_forwards_its_options",
    ),
    (
        "M202 健康指示器不再声明 aria-label（窄屏只剩圆点时读屏读不到）",
        INDEX,
        "  el.setAttribute('aria-label','服务状态：'+text);",
        "  el.setAttribute('data-x','服务状态：'+text);",
        "test_the_health_indicator_explains_itself",
    ),
    (
        "M203 健康轮询的停表变成只清变量（定时器还在跑，停不掉）",
        INDEX,
        "  if(afHealthTimer){clearInterval(afHealthTimer);afHealthTimer=null;}",
        "  if(afHealthTimer){afHealthTimer=null;}",
        "test_every_timer_has_a_matching_stopper",
    ),
    (
        "M204 标签页切到后台后健康轮询不停表（每 30 秒白敲一次 /health）",
        INDEX,
        "    if(document.hidden){afStopHealth();}",
        "    if(document.hidden){/* 不停表 */}",
        "test_the_health_poll_pauses_in_a_hidden_tab",
    ),
    (
        "M205 切回前台后不补一次探测（用户看到的还是切走前的旧状态）",
        INDEX,
        "    else{afCheckHealth();afStartHealth();}",
        "    else{afStartHealth();}",
        "test_the_health_poll_pauses_in_a_hidden_tab",
    ),
    # M206（「窄屏搜索框又变宽」）随搜索框离开顶栏一并撤除：搜索现在住在固定定位的
    # 弹层里，宽度不再参与顶栏预算 —— 那条预算本身已经不存在，留着只会是空锚点。
    (
        "M207 页面标题不许收缩（长标题把顶栏撑爆，退出口被挤出去）",
        INDEX,
        "  .af-title-wrap{flex:1 1 auto;min-width:0;overflow:hidden}",
        "  .af-title-wrap{flex:1 1 auto}",
        "test_every_page_title_fits_the_narrow_topbar",
    ),
    # ---- 第 236 轮：这一族整体重指 ----
    # 第 227 轮把顶栏收成「☰ + 面包屑」，健康绿点搬进左下角账号菜单、搜索框改弹层。
    # 于是 M208（超窄屏让绿点）与 M211（搜索框当减震器）**再也咬不到东西** ——
    # 实测两条都是「未被抓住 ✗」：它们改的规则已经不在被测元素上。
    # 留着比删掉更坏：全量跑会一直报两条假红，真退化就被淹在里面。逐条退役：
    #   · M208 → 撤。绿点不在 `.topbar` 里后那条 `@media(max-width:380px)` 规则永远匹配不到；
    #   · M211 → 撤。减震器从「搜索框 80px 下限」换成「菜单固定 180px」（见 M213）。
    # 昵称 pill 的两条**重指**到菜单头那条真规则上 —— 判据没变，靶子换成现在的。
    (
        "M209 昵称 pill 不设上限（长昵称把账号菜单撑开）",
        INDEX,
        ".um-head .pill{font-size:10px;padding:1px 6px;font-weight:400;max-width:80px;overflow:hidden;",
        ".um-head .pill{font-size:10px;padding:1px 6px;font-weight:400;overflow:hidden;",
        "test_the_shock_absorber_is_named_explicitly or test_the_nickname_pill_is_bounded_and_ellipsised",
    ),
    (
        "M210 昵称 pill 跟着一起缩（3 个字的「管理员」也被截成「管理…」）",
        INDEX,
        "  text-overflow:ellipsis;white-space:nowrap;flex:0 0 auto;margin:0}",
        "  text-overflow:ellipsis;white-space:nowrap;margin:0}",
        "test_the_nickname_pill_is_bounded_and_ellipsised or test_a_short_nickname_is_never_truncated",
    ),
    (
        # 第 236 轮：原来这条变异改的是 `#sideProvider` 的省略号规则，靶子（药丸）
        # 第 200 轮就删了，于是它守了一段死 CSS。改成把**真正咬过人**的那一行放回去：
        # `loadProviders` 的 catch 分支里对不存在元素赋值 —— 没有守卫，一进异常分支就抛。
        "M212 又给已删除的侧栏提供商药丸赋值（异常分支里那处没有守卫）",
        INDEX,
        "    $('providerList').innerHTML=errBox(e,'重试','loadProviders()');",
        "    $('providerList').innerHTML=errBox(e,'重试','loadProviders()');\n"
        "    $('sideProvider').textContent='—';",
        "test_the_deleted_sidebar_provider_pill_is_not_revived",
    ),
    (
        # 第 227 轮：减震器从「搜索框 80px 下限」换成「账号菜单固定 180px」。
        # 改成 auto 之后，菜单宽度随昵称长度变化 —— 50 字昵称会把它撑开。
        "M213 账号菜单没有固定宽度（宽度会随昵称长短变化）",
        INDEX,
        ".af-usermenu{position:fixed;left:12px;bottom:45px;width:180px;background:#fff;",
        ".af-usermenu{position:fixed;left:12px;bottom:45px;width:auto;background:#fff;",
        "test_the_shock_absorber_is_named_explicitly",
    ),
    (
        # 第 85 轮：锚点重指——上限由 92px 收到 60px（681px 档又溢了 23px）。
        "M214 紧凑模式没把昵称收得更短（681px 下顶栏又溢了）",
        INDEX,
        "  #afUserName{max-width:60px}",
        "  #afUserName{max-width:132px}",
        "test_a_long_nickname_cannot_push_the_topbar_over",
    ),
    (
        "M221 身份判定退回「只看 Token 声明」（停用 / 降级 / 重置口令全部失效）",
        CORE_AUTH,
        '    user = get_user_from_token(token)\n    if user is None:\n        return None, "invalid"\n',
        '    user = get_user_from_token(token)\n    if user is None:\n        return None, "invalid"\n    return user, ""\n',
        "test_a_deactivated_account_is_rejected"
        " or test_a_demoted_admin_loses_admin_routes"
        " or test_an_admin_reset_blocks_the_existing_session"
        " or test_the_token_claim_cannot_override_the_database",
    ),
    (
        "M222 停用不再拦截（is_active 判定被去掉）",
        CORE_AUTH,
        '    if state is None or not state.get("is_active"):\n        return None, "inactive"',
        '    if state is None:\n        return None, "inactive"',
        "test_a_deactivated_account_is_rejected",
    ),
    (
        "M223 is_admin 退回 Token 声明（被撤权的管理员仍能打管理接口）",
        CORE_AUTH,
        '    user["is_admin"] = bool(state.get("is_admin", False))',
        '    user["is_admin"] = bool(user.get("is_admin", False))',
        "test_a_demoted_admin_loses_admin_routes" " or test_the_token_claim_cannot_override_the_database",
    ),
    (
        "M224 must_change_password 退回只看 Token 声明（管理员重置口令对已登录的人无效）",
        CORE_AUTH,
        '    user["must_change_password"] = bool(user.get("must_change_password")) or bool(state.get("must_change_password"))',
        '    user["must_change_password"] = bool(user.get("must_change_password"))',
        "test_an_admin_reset_blocks_the_existing_session",
    ),
    (
        "M225 查库失败退回静默放行（数据库抖动期间「停用」静默失效）",
        CORE_AUTH,
        '        logger.warning("账号状态查库失败，保守拒绝该请求: user_id=%s（%s）", user.get("user_id"), e)\n'
        '        return None, "unavailable"',
        '        return user, ""',
        "test_a_database_failure_fails_closed_and_leaves_a_trace",
    ),
    (
        "M226 ttl=0 直接透传给缓存（MemoryCache 把 ttl<=0 当「永不过期」，配了等于没配）",
        CORE_AUTH,
        '    ttl = account_state_ttl()\n    if ttl > 0:\n        cache.set(key, {"_rev": expected_rev, "state": state}, ttl=ttl)',
        '    ttl = account_state_ttl()\n    cache.set(key, {"_rev": expected_rev, "state": state}, ttl=ttl)',
        "test_ttl_zero_means_no_caching or test_a_negative_ttl_is_also_no_caching",
    ),
    (
        "M227 update_user 不再清缓存（停用 / 降级 / 重置口令都要等一个 TTL 才生效）",
        USER_API,
        "            invalidate_account_state(user_id)\n"
        '            return {"status": "success", "data": user.to_dict()}',
        '            return {"status": "success", "data": user.to_dict()}',
        "test_deactivating_through_the_api_takes_effect_immediately"
        " or test_demoting_through_the_api_takes_effect_immediately"
        " or test_user_api_mutations_invalidate",
    ),
    (
        "M228 delete_user 不再清缓存（被删账号的 Token 要等过期才作废）",
        USER_API,
        "            session.delete(user)\n"
        "            # 删掉的账号，手上那个 Token 必须立刻作废（否则要等 Token 过期）。\n"
        "            invalidate_account_state(user_id)\n",
        "            session.delete(user)\n",
        "test_user_api_mutations_invalidate",
    ),
    (
        "M229 AuthService.change_password 不再清缓存（用户改完口令立刻被自己拦在 403）",
        CORE_AUTH,
        "                invalidate_account_state(user_id)\n"
        '                logger.info("用户已自助修改口令: %s", row.username)',
        '                logger.info("用户已自助修改口令: %s", row.username)',
        "test_self_service_password_change_clears_the_forced_flag" " or test_self_service_password_change_invalidates",
    ),
    (
        "M230 配置键改名（写成 account_state_ttl，代码读不到——死配置）",
        CORE_AUTH,
        '    raw = get_config("auth.account_state_ttl_seconds", _ACCOUNT_STATE_TTL_DEFAULT)',
        '    raw = get_config("auth.account_state_ttl", _ACCOUNT_STATE_TTL_DEFAULT)',
        "test_the_code_reads_exactly_that_key",
    ),
    # ---------------------------------------------------------------
    # 第 30 轮：日志接线 / 配置消费 / 格式单一来源
    # ---------------------------------------------------------------
    (
        "M231 lifespan 不再接线日志（全站 108 条 INFO 重新变成空转）",
        MAIN_PY,
        # 第 124 轮：接线与数据库初始化之间插进了「多副本密钥守卫」，两行不再相邻；
        # 锚点改成只盯接线那一行（少一层巧合耦合，判据不变）。
        "    LoggerFactory.initialize_from_config()",
        "    pass",
        "test_lifespan_initializes_the_logger_factory",
    ),
    (
        "M232 把级别设在 root 上（httpx / sqlalchemy 的 INFO 一起涌出来）",
        CORE_LOGGER,
        "        formatter, format_warnings = cls._build_formatter(enable_json, fmt, datefmt)",
        "        root_logger.setLevel(level)\n"
        "        formatter, format_warnings = cls._build_formatter(enable_json, fmt, datefmt)",
        "test_root_level_is_untouched",
    ),
    (
        "M233 又用 handlers.clear()（把 pytest 的 caplog 一起清掉）",
        CORE_LOGGER,
        "        for h in list(root_logger.handlers):\n"
        "            if getattr(h, _AF_MANAGED, False):\n"
        "                root_logger.removeHandler(h)",
        "        root_logger.handlers.clear()",
        "test_a_foreign_handler_survives_initialize",
    ),
    (
        "M234 get_logger 不再给新建 logger 设级别（有的模块看得见、有的看不见）",
        CORE_LOGGER,
        "            if cls._app_level is not None:\n" "                logger.setLevel(cls._app_level)",
        "            pass",
        "test_loggers_created_after_initialize_also_work",
    ),
    (
        "M235 initialize 不回头补设已存在的 logger（模块顶层那些全是先建的）",
        CORE_LOGGER,
        "        cls._app_level = level\n"
        "        for lg in cls._loggers.values():\n"
        "            lg.setLevel(level)",
        "        cls._app_level = level",
        "test_loggers_created_before_initialize_are_retro_fitted",
    ),
    (
        "M236 格式串非法时静默退回默认值（不留痕）",
        CORE_LOGGER,
        "            warnings.append(\n"
        '                f"logging.format / logging.date_format 非法（{type(e).__name__}: {e}），"\n'
        '                f"已退回默认格式 {_DEFAULT_FMT!r}"\n'
        "            )",
        "            pass",
        "test_an_invalid_format_falls_back_and_says_so",
    ),
    (
        "M237 级别非法时静默退回（不留痕）",
        CORE_LOGGER,
        '            cls._pending_warnings = [f"logging.level 不是合法级别（{bad_level!r}），按 INFO 处理"]',
        "            pass",
        "test_an_invalid_level_falls_back_and_says_so",
    ),
    (
        "M238 日志目录不再锚定项目根（从别的目录启动会写到别处）",
        CORE_LOGGER,
        "        cls._log_dir = Path(log_dir)\n" "        if not cls._log_dir.is_absolute():",
        "        cls._log_dir = Path(log_dir)\n" "        if False:",
        "test_a_relative_log_dir_is_anchored_to_the_project_root",
    ),
    (
        "M239 SUPPORTED_EXTENSIONS 退回字面量（第二份格式清单回来了）",
        INDEXING,
        "SUPPORTED_EXTENSIONS = set(supported_formats())",
        "SUPPORTED_EXTENSIONS = {\n"
        '    ".pdf",\n    ".txt",\n    ".md",\n    ".markdown",\n'
        '    ".doc",\n    ".docx",\n    ".xls",\n    ".xlsx",\n}',
        "test_indexing_derives_its_set_instead_of_hardcoding_one",
    ),
    (
        "M240 宣称解析器做不到的格式（界面允许、后端拒绝）",
        SUPPORTED_FORMATS,
        "    unusable = [ext for ext in parsed if ext not in PARSER_EXTENSIONS]",
        "    unusable = []",
        "test_an_unparseable_format_is_dropped",
    ),
    (
        "M241 剔除不可解析格式时不打 warning（运维以为配的那个生效了）",
        SUPPORTED_FORMATS,
        "    if unusable:\n"
        "        logger.warning(\n"
        '            "supported_extensions 里有解析器不认识的格式 %s，已从「支持的格式」中剔除。"',
        "    if False:\n"
        "        logger.warning(\n"
        '            "supported_extensions 里有解析器不认识的格式 %s，已从「支持的格式」中剔除。"',
        "test_an_unparseable_format_leaves_a_trace",
    ),
    (
        "M242 配置缺失时静默用兜底清单（不留痕）",
        SUPPORTED_FORMATS,
        '        logger.warning(\n            "config.yaml 缺少 supported_extensions，已退回内置默认清单 %s",\n'
        "            DEFAULT_SUPPORTED_FORMATS,\n        )",
        "        pass",
        "test_missing_key_falls_back_and_warns",
    ),
    (
        "M243 /api/kb/status 不再返回清单与两种渲染（前端又得自己拼）",
        MAIN_PY,
        '        "supported_formats": supported_formats(),\n'
        '        "supported_formats_accept": accept_attribute(),\n'
        '        "supported_formats_text": describe(),\n',
        "",
        "test_kb_status_exposes_all_three",
    ),
    (
        "M244 前端又硬编码 accept 清单（界面与后端会分叉）",
        INDEX_HTML,
        '    <input type="file" id="kbFiles" multiple style="flex:1;min-width:260px">',
        '    <input type="file" id="kbFiles" multiple accept=".pdf,.txt,.md" style="flex:1;min-width:260px">',
        "test_no_hardcoded_accept_attribute",
    ),
    (
        "M245 说明文字占位写成一份具体清单（接口失败时显示一个看着很确定的假事实）",
        INDEX_HTML,
        '<span id="kbFmtText">…</span>',
        '<span id="kbFmtText">pdf/txt/md</span>',
        "test_the_loading_state_is_not_a_lie",
    ),
    (
        "M246 ConfigFactory.set 不再 _ensure_loaded（第一次读之前写的值被静默丢弃）",
        CORE_CONFIG,
        '        ConfigFactory._ensure_loaded()\n\n        keys = key.split(".")\n        config = self._config',
        '        keys = key.split(".")\n        config = self._config',
        "test_set_before_the_first_read_is_not_discarded",
    ),
    (
        "M247 又有模块绕过 get_logger（它的日志级别不会被设置）",
        WORKFLOW_ENGINE,
        "logger = get_logger(__name__)",
        'logger = __import__("logging").getLogger(__name__)',
        "test_no_module_bypasses_get_logger",
    ),
    (
        "M248 配置里加回一个没人读的段落（死配置）",
        CONFIG_YAML,
        "# ---- 缓存配置 ----",
        "chunking:\n  text:\n    chunk_size: 600\n\n# ---- 缓存配置 ----",
        "test_every_key_is_registered or test_they_are_gone",
    ),
    (
        "M249 消费方不再读某个已登记的键（注册表腐烂）",
        CORE_LOGGER,
        '        datefmt = section.get("date_format")',
        "        datefmt = None",
        "test_the_declared_consumer_really_reads_it",
    ),
    # ------------------------------------------------------------------
    # 第 31 轮：同一个语义只应有一个来源（database.url / config/config.yaml /
    #           README 引导 / validator 检查的文件）
    # ------------------------------------------------------------------
    (
        "M250 数据库解析器不再读 DATABASE_URL（部署侧覆盖失效）",
        DATABASE_PY,
        '    env_url = (os.getenv("DATABASE_URL") or "").strip()',
        '    env_url = ""',
        "test_env_wins",
    ),
    (
        "M251 数据库解析器不再读 config.yaml 的 database.url",
        DATABASE_PY,
        '    cfg_url = str(get_config("database.url", "") or "").strip()',
        '    cfg_url = ""',
        "test_config_wins_over_the_default",
    ),
    (
        "M252 数据库默认路径退回「cwd 相对」（从 app/ 启动得到第二个空库）",
        DATABASE_PY,
        '    return "{}:///{}".format("sqlite", (_ROOT / "data" / _DEFAULT_DB_FILENAME).as_posix())',
        '    from pathlib import Path as _P\n    return "{}:///{}".format("sqlite", (_P("data") / _DEFAULT_DB_FILENAME).as_posix())',
        "test_the_default_is_anchored_to_the_repo_root_not_the_cwd",
    ),
    (
        "M253 默认库文件名改回那个从来不存在的 app.db",
        DATABASE_PY,
        '_DEFAULT_DB_FILENAME = "aihub.db"',
        '_DEFAULT_DB_FILENAME = "app.db"',
        "test_the_default_filename_is_the_one_that_actually_gets_used",
    ),
    (
        "M254 initialize() 不走解析器，退回自己拼的 app.db（幽灵键复活）",
        DATABASE_PY,
        "            database_url = resolve_database_url()",
        '            database_url = get_config("database.url", "sqlite:///data/app.db")',
        "test_initialize_without_an_argument_uses_the_resolver",
    ),
    (
        "M255 main.py 不走解析器，自己拼一份 cwd 相对的默认值",
        MAIN_PY,
        "        database_url = resolve_database_url()",
        '        database_url = "sqlite:///data/aihub.db"',
        "test_the_three_call_sites_go_through_the_resolver",
    ),
    (
        "M256 init_db.py 不走解析器，退回 cwd 相对的 load(config/config.yaml)",
        INIT_DB_PY,
        "    database_url = resolve_database_url()",
        '    database_url = ConfigFactory.load("config/config.yaml").get(\n        "database.url", "sqlite:///data/app.db"\n    )',
        "test_the_three_call_sites_go_through_the_resolver",
    ),
    (
        "M257 config/config.yaml 又加回一个没人读的段落",
        LEGACY_CONFIG,
        "ai_models:",
        "database:\n  url: ${DATABASE_URL:-sqlite:///data/aihub.db}\n\nai_models:",
        "test_it_declares_no_consumer_less_sections or test_the_removed_sections_do_not_come_back",
    ),
    (
        "M258 README 又让用户拷贝一个不存在的 .example",
        README_MD,
        # 第 110 轮：README 的安装步骤已换成 requirements.lock / .env.example，
        # 原锚点（requirements.txt 那行）随之消失。语义不变：往 README 里注入一条
        # 「拷贝不存在的示例配置」的指令，守卫必须报出来。
        "cp .env.example .env",
        "cp config/config.yaml.example config/config.yaml\ncp .env.example .env",
        "test_it_does_not_tell_users_to_copy_a_missing_example",
    ),
    (
        "M259 validator 又去检查那个「应用不读的文件」",
        VALIDATOR_PY,
        "        config_path = Path(_DEFAULT_CONFIG_PATH)",
        '        config_path = Path("config/config.yaml")',
        "test_it_checks_the_path_config_factory_loads",
    ),
    (
        "M260 validator 对「配置读出来是空的」不再报错",
        VALIDATOR_PY,
        "            if not ConfigFactory().to_dict():",
        "            if False:",
        "test_an_empty_config_is_an_error_not_a_pass",
    ),
    (
        "M261 config.yaml 丢掉 database.url（幽灵键复活）",
        CONFIG_YAML,
        '  url: ""                     # 留空 = 用默认值（sqlite:///<项目根>/data/aihub.db）',
        '  url_disabled: ""            # 变异：改名，等于没人写 database.url',
        "test_database_url_is_declared_where_the_code_reads_it or test_every_key_is_registered",
    ),
    (
        "M262 相对 sqlite 路径不再锚定（.env 那条会让 cwd 决定用哪个库）",
        DATABASE_PY,
        "        return anchor_relative_sqlite(env_url)",
        "        return env_url",
        "test_a_relative_sqlite_url_is_anchored_and_leaves_a_trace",
    ),
    (
        "M263 锚定函数连绝对路径与内存库也改写",
        DATABASE_PY,
        '    if not rest or rest.startswith("/") or _WINDOWS_DRIVE_RE.match(rest):',
        "    if False:",
        "test_absolute_sqlite_urls_are_left_alone",
    ),
    (
        "M264 锚定了却不留痕（用户以为配置被原样使用）",
        DATABASE_PY,
        '    logger.warning(\n        "数据库 URL 是相对路径（%s）—— 已锚定到项目根目录：%s。"',
        '    _skip = (\n        "数据库 URL 是相对路径（%s）—— 已锚定到项目根目录：%s。"',
        "test_a_relative_sqlite_url_is_anchored_and_leaves_a_trace",
    ),
    (
        "M265 ConfigFactory.load() 又把状态写到实例上（类/实例两个 _config）",
        CONFIG_PY,
        "        cls._config_path = Path(config_path)",
        "        instance._config_path = Path(config_path)",
        "test_the_class_attribute_and_the_instance_attribute_are_the_same_object "
        "or test_loading_populates_the_class_attribute",
    ),
    (
        "M266 配置文件不存在时不再报错（读不到配置伪装成「就是这些默认值」）",
        CONFIG_PY,
        "            get_logger(__name__).error(",
        "            _ = (",
        "test_a_missing_config_file_says_so",
    ),
    # ------------------------------------------------------------------
    # 第 32 轮：守「裁剪体检」这把尺子本身（纵向补量）
    # ------------------------------------------------------------------
    (
        "M267 尺子自检只验横向那一半（纵向「0 处」变成没有意义的数字）",
        CLIP_RULER,
        "        for name, kind in INJECTED_EXPECT.items()\n" "        if name not in seen[kind]",
        "        for name, kind in INJECTED_EXPECT.items()\n"
        '        if kind in ("self", "ancestor") and name not in seen[kind]',
        "test_every_injected_defect_is_required_by_name_in_both_axes",
    ),
    (
        "M268 纵向 A 类判据被摘掉（探针不再量 scrollHeight）",
        CLIP_RULER,
        "    const d = el.scrollHeight - el.clientHeight;",
        "    const d = 0;",
        "test_it_reads_both_scroll_and_client_sizes",
    ),
    (
        # 第 40 轮：改成共享 Ruler 后，判据从「return 1 if 四计数」变成
        # 「record() 的 detail 里报出四个计数」。语义没变（四个都要进报告），
        # 变的是落点 —— 把纵向那两个从记录里删掉，纵向缺陷就会被藏起来。
        "M269 报告不再报纵向两个计数（纵向有缺陷也显示成干净）",
        CLIP_RULER,
        '        f"横向 A {total_self} / B {total_anc} · 纵向 A {total_self_y} / B {total_anc_y}",',
        '        f"横向 A {total_self} / B {total_anc}",',
        "test_the_verdict_reports_all_four_counts",
    ),
    (
        # 第 40 轮：非空性那一层若写成恒真（`record(True, ...)`），
        # 「只量到 66/99 页」就再也不会判失败 —— 而它正是「0 处」是否
        # 可采信的唯一判据（第 35 轮那笔账）。
        "M269b 裁剪体检的非空性记录被写成恒真（量到几页都不判）",
        CLIP_RULER,
        '    ruler.record(measured == expected, "非空性：每一页都真的量到了", detail)',
        '    ruler.record(True, "非空性：每一页都真的量到了", detail)',
        "test_it_requires_every_page_to_be_measured",
    ),
    (
        "M270 纵向不排除 -webkit-line-clamp（刻意截断被误报成缺陷）",
        CLIP_RULER,
        "    if (clamp && clamp !== 'none') continue;   // 刻意按行数截断，有省略号",
        "    if (false) continue;",
        "test_it_excludes_deliberate_truncation_on_both_axes",
    ),
    (
        "M271 只打印合计、不打印两个轴各自的数字（分不清「0 处」与「没量」）",
        CLIP_RULER,
        '    print(f"纵向：A 类 {total_self_y} 处 · B 类 {total_anc_y} 处")',
        "    pass",
        "test_the_four_numbers_are_printed",
    ),
    # ------------------------------------------------------------------
    # 第 33 轮：给另两把体检尺子（列表契约 / 字段名契约）补自检
    # ------------------------------------------------------------------
    (
        "M272 列表契约：缺 total 从 FAIL 降级成 WARN（静默截断风险被放过）",
        LIST_RULER,
        '        return "fail", f"有分页参数却缺 total · {detail}"',
        '        return "warn", f"有分页参数却缺 total · {detail}"',
        "test_the_rules_hold or test_the_self_check_passes",
    ),
    (
        "M273 列表契约：到上限却缺 has_more 从 FAIL 降级成 WARN",
        LIST_RULER,
        '        return "fail", f"缺 has_more 且已到上限 · {detail}"',
        '        return "warn", f"缺 has_more 且已到上限 · {detail}"',
        "test_the_rules_hold or test_the_self_check_passes",
    ),
    (
        "M274 列表契约：合规响应被报成 FAIL（见谁都报，特异性失效）",
        LIST_RULER,
        '    return "ok", f"合规 · {detail}"',
        '    return "fail", f"合规 · {detail}"',
        "test_the_rules_hold or test_the_self_check_passes",
    ),
    (
        "M275 列表契约：自检恒返回通过（自检变成死的）",
        LIST_RULER,
        "    problems: list[str] = []\n    for label, body, has_paging, expect in SELF_CHECK_CASES:",
        "    return True, []\n    problems: list[str] = []\n    for label, body, has_paging, expect in SELF_CHECK_CASES:",
        "test_the_self_check_fails_when_the_ruler_is_blind",
    ),
    (
        "M276 列表契约：自检不再检查「每个级别都覆盖」",
        LIST_RULER,
        "    covered = {c[3] for c in SELF_CHECK_CASES}\n"
        "    for lv in LEVELS:\n"
        "        if lv not in covered:\n"
        '            problems.append(f"自检没有覆盖级别 {lv}（该方向没验）")',
        "    covered = {c[3] for c in SELF_CHECK_CASES}",
        "test_the_self_check_fails_when_a_level_is_uncovered",
    ),
    (
        "M277 列表契约：自检失败仍以 0 退出（结论照常出数）",
        LIST_RULER,
        '        print("  尺子自检失败 —— 下面的数字不可采信（可能测不出真缺陷，或见谁都报）")\n'
        "        return EXIT_SELF_CHECK_FAILED",
        '        print("  尺子自检失败 —— 下面的数字不可采信（可能测不出真缺陷，或见谁都报）")\n'
        "        return EXIT_OK",
        "test_it_refuses_to_conclude_when_the_self_check_fails",
    ),
    (
        "M278 字段契约：退回 offsets[bound]（末尾语句读到 EOF 时越界）",
        FIELD_RULER,
        "            stop = offsets[bound] if bound < len(offsets) else len(raw)",
        "            stop = offsets[bound]",
        "test_it_does_not_crash_when_the_last_statement_runs_to_eof",
    ),
    (
        "M279 字段契约：scan 忽略传入的 index_path（自检量不到合成前端）",
        FIELD_RULER,
        '    raw = index_path.read_text(encoding="utf-8")',
        '    raw = INDEX.read_text(encoding="utf-8")',
        "test_it_scans_the_index_it_is_given",
    ),
    (
        "M280 字段契约：load_endpoints 忽略传入的 api_dir（自检量不到合成接口）",
        FIELD_RULER,
        '    for py in sorted(api_dir.glob("*.py")):',
        '    for py in sorted(API_DIR.glob("*.py")):',
        "test_it_reads_endpoints_from_the_directory_it_is_given",
    ),
    (
        "M281 字段契约：自检丢掉特异性断言（见谁都报也算通过）",
        FIELD_RULER,
        '    if "items" in bad:\n' '        problems.append("特异性失败：后端确实返回的 items 被误报成缺失")',
        "    pass",
        "test_the_self_check_fails_when_the_ruler_flags_everything",
    ),
    (
        "M282 字段契约：自检丢掉敏感性断言（漏报也算通过）",
        FIELD_RULER,
        '    if "zzz_missing_field" not in bad:\n'
        '        problems.append("敏感性失败：已知缺失的 zzz_missing_field 没有被报出来")',
        "    pass",
        "test_the_self_check_catches_a_ruler_that_never_flags",
    ),
    (
        "M283 字段契约：自检丢掉非空性断言（特异性假通过）",
        FIELD_RULER,
        "    if matched == 0:\n"
        '        problems.append("合成读取没有对上任何接口 —— 特异性会因为「没匹配上」而假通过")',
        "    pass",
        "test_the_self_check_fails_when_nothing_matches",
    ),
    (
        "M284 字段契约：自检失败仍以 0 退出（结论照常出数）",
        FIELD_RULER,
        '        print("  尺子自检失败 —— 下面的结论不可采信")\n        return 2',
        '        print("  尺子自检失败 —— 下面的结论不可采信")\n        return 0',
        "test_it_refuses_to_conclude_when_the_self_check_fails",
    ),
    (
        "M285 字段契约：scan 默认值退回 `= INDEX`（定义时求值，切断模块全局注入口）",
        FIELD_RULER,
        "def scan(index_path: Path | None = None, window: int = 20) -> list[tuple[str, str, str, int, str]]:",
        "def scan(index_path: Path = INDEX, window: int = 20) -> list[tuple[str, str, str, int, str]]:",
        "test_index_can_still_be_injected_via_the_module_global",
    ),
    (
        "M286 字段契约：load_endpoints 默认值退回 `= API_DIR`（同上）",
        FIELD_RULER,
        "def load_endpoints(api_dir: Path | None = None) -> list[tuple[str, str, set[str]]]:",
        "def load_endpoints(api_dir: Path = API_DIR) -> list[tuple[str, str, set[str]]]:",
        "test_api_dir_can_still_be_injected_via_the_module_global",
    ),
    (
        # 第 40 轮：这把尺子接了共享尺子后，退出码语义变了 ——
        # 0/1 都是「尺子本身可信」（可疑数是提示级），2/3/4 才是失败。
        # 若把判定写成 `-le 1`（第 40 轮之前的写法），「自检失败(2)」与
        # 「没量(3)」会被当成常态放过 —— 那正是「把一种失败说成另一种失败」。
        # 第 42 轮重锚：共享尺子的成功态只有 0 一种，
        # 自检失败(2)/没量(3)/环境不可用(4)/下限陈旧(5) 全都是「不许放过」。
        # 曾经的锚点写的是 `-ge 2`，那会放过真失败 1，是把常态当失败、把失败当常态。
        "M287 横向脚本把字段契约的退出码判成 <=1（自检失败与没量都被放过）",
        VERIFY_ALL,
        'if [ "$FC_RC" -ne 0 ]; then\n  FAILED+=("field_contract(exit=$FC_RC：${FC_VERDICT:-判定未打印})")\nfi',
        '[ "$FC_RC" -le 1 ] || FAILED+=("field_contract(exit=$FC_RC)")',
        "test_the_field_contract_block_accepts_the_normal_exit_code",
    ),
    (
        # 第 40 轮：把「扫到的字段读取处数」判据去掉 —— 扫描器坏掉时
        # 可疑数必然是 0，于是「尺子瞎了」会被显示成「页面干净」。
        "M288b 横向脚本不再判字段契约的扫描量（尺子瞎了被显示成干净）",
        VERIFY_ALL,
        '[ "${FC_READS:-0}" -ge 240 ] 2>/dev/null || FAILED+=("field_contract(扫到读取 ${FC_READS:-?}<240：扫描可能坏了)")',
        ": # 放宽：不判扫描量",
        "test_the_field_contract_block_judges_the_scan_volume",
    ),
    (
        # 第 40 轮横向运行**实测**到的缺陷：`static_guard_teeth` 主路径
        # 只在自检失败时打印，runner grep 取到空值 → 报告写「尺子自检 未打印」，
        # 而判定只判候选数、**照样通过**。把成功那一行去掉，复现这个形状。
        "M288d 尺子主路径不再打印自检结论行（runner 只能写「未打印」）",
        SGT,
        '    print("  尺子自检 通过（敏感性 + 特异性 + 非空性 + 目标正确 + 读不出来留痕）")',
        "    pass  # MUTANT: 成功时不打印自检行",
        "test_every_engine_reports_its_self_check_on_the_main_path",
    ),
    (
        # 同一形状的另一半：runner 对「未打印」不做判定 —— 于是自检失败
        # 会被显示成通过（退出码正常时连 `-ge 2` 都不触发）。
        "M288e 横向脚本不再判自检行「必须为通过」（未打印被显示成通过）",
        VERIFY_ALL,
        '[ "$SGT_SELF" = "尺子自检 通过" ] || FAILED+=("static_guard_teeth(自检未通过：${SGT_SELF:-未打印})")',
        ": # 放宽：不判自检行",
        "test_the_runner_fails_when_the_self_check_is_not_printed",
    ),
    (
        # 第 40 轮：把下限从尺子里删掉（只留 runner 那层）—— 单跑时就失去保护，
        # 而单跑正是人排查时的第一动作。
        "M288c 字段契约尺子把扫描量下限归零（单跑时扫到 0 处也报干净）",
        FIELD_RULER,
        "MIN_READS = 240",
        "MIN_READS = 0",
        "test_the_script_itself_has_a_scan_volume_floor",
    ),
    (
        "M288 字段契约不再打印可 grep 的自检结论行（只剩退出码）",
        FIELD_RULER,
        '        print("  尺子自检 通过（敏感性 + 特异性 + 非空性都成立）")',
        '        print("  通过")',
        "test_the_passing_line_is_printed",
    ),
    (
        "M289 锚点自检变瞎（永远不报任何坏锚点，且探针自检也跟着失效）",
        ROOT / "scripts/check_guards_mutation.py",
        '        if patch(text, old, "") is None:\n            try:',
        "        if False:\n            try:",
        "test_every_mutation_anchor_still_exists " "or test_the_anchor_check_proves_it_can_detect_a_bad_anchor",
    ),
    (
        "M290 锚点自检不再评估探针（「全都在」这句话失去意义）",
        ROOT / "scripts/check_guards_mutation.py",
        "    for name, path, old, _new, _expr in [*active_mutations(), _ANCHOR_PROBE]:\n        try:",
        "    for name, path, old, _new, _expr in active_mutations():\n        try:",
        "test_every_mutation_anchor_still_exists " "or test_the_anchor_check_proves_it_can_detect_a_bad_anchor",
    ),
    (
        "M291 锚点自检忘了把探针从结果里滤掉（探针被当成真问题报出来）",
        ROOT / "scripts" / "check_guards_mutation.py",
        '        return bad + ["锚点自检失效：探针（一个必然找不到的锚点）没有被报出来"]\n    return [b for b in bad if _ANCHOR_PROBE_NAME not in b]',
        '        return bad + ["锚点自检失效：探针（一个必然找不到的锚点）没有被报出来"]\n    return bad',
        "test_every_mutation_anchor_still_exists " "or test_the_anchor_check_proves_it_can_detect_a_bad_anchor",
    ),
    # ---- 第 34 轮：共享尺子（_ui_ruler.py）与它的契约守卫 ----
    (
        "M292 共享尺子的非空性门失效（一条断言都没量也判通过）",
        UI_RULER,
        "        if self.total < self.min_checks:",
        "        if False:",
        "test_nothing_measured_is_not_green or test_below_floor_is_not_green",
    ),
    (
        "M293 「尺子没量」被并进「有失败」档（两种失败不再分得开）",
        UI_RULER,
        "        if self.total < self.min_checks:\n            return VERDICT_NOT_MEASURED",
        "        if self.total < self.min_checks:\n            return VERDICT_FAIL",
        "test_nothing_measured_is_not_green or test_not_measured_is_distinct_from_failed",
    ),
    (
        "M294 尺子自检不再验非空性（用一把坏尺子去量另一把坏尺子）",
        UI_RULER,
        "    if empty.finish() == EXIT_OK:",
        "    if False:",
        "test_the_self_check_notices_a_broken_non_emptiness_gate " "or test_the_self_check_passes",
    ),
    (
        "M295 汇总行不再报出断言数（横向 runner 抓不到数字，看报告的人无从核对）",
        UI_RULER,
        '            f"尺子 {self.name}：量了 {self.total} 条断言 · {self.passed} 通过 · "',
        '            f"尺子 {self.name}：跑完了 · {self.passed} 通过 · "',
        "test_the_summary_line_is_greppable",
    ),
    (
        "M296 契约尺子不再查「空即绿」收尾写法",
        UI_RULER_CONTRACT,
        "    for needle, why in VACUOUS_PATTERNS:",
        "    for needle, why in []:",
        "test_it_flags_every_vacuous_tail_form",
    ),
    (
        "M297 契约尺子不再查「空列表 falsy」那种收尾",
        UI_RULER_CONTRACT,
        "    hit = VACUOUS_FALSY_RE.search(code)",
        "    hit = None",
        "test_it_flags_the_falsy_list_form",
    ),
    (
        "M298 契约尺子不再要求声明 min_checks 下限",
        UI_RULER_CONTRACT,
        "    if not MIN_CHECKS_RE.search(code):",
        "    if False:",
        "test_it_flags_a_missing_floor or test_the_self_check_passes",
    ),
    (
        "M299 契约尺子扫到 0 个脚本时不再报问题（空扫描被说成「干净」）",
        UI_RULER_CONTRACT,
        '    if n_files == 0:\n        out.append(f"按 {GLOB} 一个脚本都没扫到 —— 「干净」不可采信")',
        "    if n_files == 0:\n        pass",
        "test_an_empty_scan_is_not_reported_as_clean or test_the_self_check_passes",
    ),
    (
        "M300 契约尺子不再从本文件解析 len(常量) 形式的下限",
        UI_RULER_CONTRACT,
        '    m = re.fullmatch(r"len\\((\\w+)\\)", raw)',
        "    m = None",
        "test_len_of_a_local_list_constant_is_resolved " "or test_it_does_not_flag_a_compliant_script",
    ),
    (
        "M301 横向验收不再把「未达契约数 ≠ 0」判成失败",
        VERIFY_ALL,
        '[ "${UC_BAD:-x}" = "0" ] || FAILED+=("ui_ruler_contract(未达契约 ${UC_BAD:-?}≠0)")',
        '[ "${UC_BAD:-x}" = "0" ] || true',
        "test_the_runner_requires_the_count_to_be_zero",
    ),
    (
        "M302 某个体检脚本回退成「空即绿」收尾",
        ADMIN_VERIFY,
        "sys.exit(_RULER.finish())",
        "sys.exit(0 if all(RESULTS) else 1)",
        "test_no_script_keeps_a_vacuous_tail",
    ),
    (
        "M303 某个体检脚本把下限抹成 0（等于没有非空性门）",
        ADMIN_VERIFY,
        '_RULER = Ruler("admin", min_checks=34)',
        '_RULER = Ruler("admin", min_checks=0)',
        "test_every_script_declares_a_resolvable_floor",
    ),
    # ---- 第 35 轮：把「非空性」回补到裁剪体检 ----
    # 这一轮的 bug 几乎全是「断言读的东西和产出的东西不是一个形状」。
    # 所以下面这批变异都冲着「形状」和「闸门」去，而不是冲着文案。
    (
        "M304 裁剪体检的 _ids 退回「只认字符串」（探针给的是字典，id 全取不到）",
        CLIP_RULER,
        '        name = it.get("el") if isinstance(it, dict) else it',
        "        name = it",
        "test_the_id_matcher_reads_the_dicts_the_probe_emits",
    ),
    (
        "M305 裁剪体检的 _ids 直接返回整串（子串匹配，两个轴串起来）",
        CLIP_RULER,
        '        out.add(name.split("#", 1)[1].split(".", 1)[0])',
        "        out.add(name)",
        "test_the_id_matcher_does_not_confuse_the_two_axes",
    ),
    (
        "M306 裁剪体检不再检查探针产出的形状（尺子读错东西却说成探针坏了）",
        CLIP_RULER,
        "    for kind in PROBE_KINDS:\n        for it in res.get(kind) or []:",
        "    for kind in ():\n        for it in res.get(kind) or []:",
        "test_the_shape_check_notices_a_changed_probe_output",
    ),
    (
        "M307 裁剪体检不再检查探针有没有报 scanned（非空性失去依据）",
        CLIP_RULER,
        '    if not isinstance(res.get("scanned"), int):',
        "    if False:",
        "test_the_shape_check_notices_a_missing_scanned_counter",
    ),
    (
        "M308 裁剪体检的自检不再调用 _shape_problems（形状问题并进敏感性里）",
        CLIP_RULER,
        '            problems = _shape_problems(base, "注入前") + _shape_problems(res, "注入后")',
        "            problems = []",
        "test_the_shape_problem_is_reported_before_the_symptom",
    ),
    (
        "M309 注入物登记表漏掉一项（自检悄悄少验一类）",
        CLIP_RULER,
        '    "zzz-injected-anc-y-inner": "ancestorY",\n',
        "",
        "test_the_self_check_requires_each_defect_by_name",
    ),
    (
        "M310 互斥轴表里纵向那一条被清空（串轴发现不了）",
        CLIP_RULER,
        '    "ancestorY": ("zzz-injected-self", "zzz-injected-anc-inner"),',
        '    "ancestorY": (),',
        "test_the_self_check_checks_specificity_between_the_axes",
    ),
    (
        "M311 「量到了没有」的判定恒真（白屏也算已量）",
        CLIP_RULER,
        "    return text_len >= MIN_TEXT and scanned > 0",
        "    return True",
        "test_a_blank_page_is_not_counted_as_measured",
    ),
    (
        "M312 「量到了没有」不再要求探针看过东西",
        CLIP_RULER,
        "    return text_len >= MIN_TEXT and scanned > 0",
        "    return text_len >= MIN_TEXT",
        "test_a_page_the_probe_saw_nothing_on_is_not_measured",
    ),
    (
        "M313 切页表达式丢掉 await（!!Promise 恒真，确认成了空话）",
        CLIP_RULER,
        "const ok = await showPage(id);",
        "const ok = showPage(id);",
        "test_it_awaits_showpage",
    ),
    (
        "M314 切页表达式不再比对 curPageId（停在原页也算切过去）",
        CLIP_RULER,
        " return !!ok && curPageId === id; }",
        " return !!ok; }",
        "test_it_confirms_the_current_page_id",
    ),
    (
        "M315 main 把切页确认短路成恒真（等于不确认）",
        CLIP_RULER,
        "                switched = page.evaluate(SWITCH_JS, pid)",
        "                switched = True",
        "test_main_uses_that_expression",
    ),
    (
        "M316 宿主容器 id 与常量脱节（守卫以为注入物没塞进宿主）",
        CLIP_RULER,
        "  host.id = 'zzz-injected-host';",
        "  host.id = 'af-host';",
        "test_the_self_check_requires_each_defect_by_name",
    ),
    # ---- 第 36 轮：把「参数顺序」从约定升级成被检查的不变式 ----
    # 上一轮给三个互换签名的脚本套了带 isinstance 的适配器，本轮把 54 处
    # 调用点逐个对调、删掉适配器，并加一条静态判据：check() 的首参不得是
    # 字符串字面量。下面这批变异冲着「判据有没有牙」和「扫描有没有量到」去。
    (
        "M317 契约尺子不再查调用点的参数顺序",
        UI_RULER_CONTRACT,
        "        if is_swapped_call(node):",
        "        if False:",
        "test_it_flags_the_swapped_signature_adapter",
    ),
    (
        "M318 契约尺子的「顺序反了」判据恒假（判据瞎了但报告说 0 处）",
        UI_RULER_CONTRACT,
        "        and isinstance(node.args[0], ast.Constant)\n" "        and isinstance(node.args[0].value, str)",
        "        and False",
        "test_it_flags_the_swapped_signature_adapter",
    ),
    (
        "M319 契约尺子不再区分「有脚本但没调用点」与「干净」",
        UI_RULER_CONTRACT,
        "    elif n_calls == 0:",
        "    elif False:",
        "test_the_self_check_passes",
    ),
    (
        "M320 契约尺子的调用点计数恒为 0（规模数字失去意义）",
        UI_RULER_CONTRACT,
        "            total += 1",
        "            total += 0",
        "test_no_script_uses_the_old_argument_order",
    ),
    (
        "M321 契约尺子不再把「扫了多少处 / 多少处反了」打进报告",
        UI_RULER_CONTRACT,
        '    print(f"check() 调用点：共扫到 {calls} 处，其中 {swapped} 处参数顺序反了（必须为 0）")',
        "    pass",
        "test_the_two_numbers_are_printed",
    ),
    (
        "M322 契约尺子把「源码解析失败」显示成「没有调用点」",
        UI_RULER_CONTRACT,
        "    except SyntaxError as exc:\n"
        "        return [\n"
        '            f"源码无法解析（{exc.msg} @ 第 {exc.lineno} 行）—— "\n'
        '            "调用点的参数顺序无从检查"\n'
        "        ]",
        "    except SyntaxError as exc:\n        return []",
        "test_the_self_check_passes",
    ),
    (
        "M323 翻正过的脚本又回退成老顺序（首参是字符串字面量）",
        EDITOR_VERIFY,
        '    check(pg.evaluate("() => !!document.body"), "断网时 document.body 存在（解析未被外部资源阻塞）")',
        '    check("断网时 document.body 存在（解析未被外部资源阻塞）", pg.evaluate("() => !!document.body"))',
        "test_no_script_uses_the_old_argument_order",
    ),
    (
        "M324 翻正过的脚本又装回本地 check() 适配器",
        PPT_VERIFY,
        "check = _RULER.check",
        'def check(ok, name, detail=""):\n    return _RULER.check(ok, name, detail)',
        "test_the_three_former_reversed_scripts_use_the_shared_signature",
    ),
    # ---- 第 37 轮：下限是「记录下来的实测值」，所以正漂移也要报出来 ----
    # 第 34 轮只挡住了「实测 < 下限」。这一轮补上「实测 > 下限」——
    # 它的含义是**闸门比记录时松了**。下面这批变异冲着这条判据的
    # 四个边界（恰等不误报 / 高一条报陈旧 / 低一条仍报没量 / 陈旧不吞失败）去。
    (
        "M325 严格档整个失效（实测高于下限时什么都不发生）",
        UI_RULER,
        "        if self.strict and self.total > self.min_checks:\n" "            return VERDICT_FLOOR_STALE",
        "        if False:\n            return VERDICT_FLOOR_STALE",
        "test_positive_drift_fails_in_strict_mode " "or test_a_ruler_that_never_reports_stale_fails_its_self_check",
    ),
    (
        "M326 陈旧判据写成 >=（实测恰等于下限时误报）",
        UI_RULER,
        "        if self.strict and self.total > self.min_checks:",
        "        if self.strict and self.total >= self.min_checks:",
        "test_exactly_equal_is_not_stale",
    ),
    (
        "M327 严格档无条件生效（非严格档下正漂移也判失败）",
        UI_RULER,
        "        if self.strict and self.total > self.min_checks:",
        "        if self.total > self.min_checks:",
        "test_positive_drift_is_still_green_by_default",
    ),
    (
        "M328 「下限陈旧」映射成退出码 0（闸门松了却报绿）",
        UI_RULER,
        "    VERDICT_FLOOR_STALE: EXIT_FLOOR_STALE,",
        "    VERDICT_FLOOR_STALE: EXIT_OK,",
        "test_the_exit_code_table_is_the_single_source " "or test_positive_drift_fails_in_strict_mode",
    ),
    (
        "M329 严格档环境变量丢掉大小写归一（AF_UI_STRICT_FLOOR=TRUE 打不开）",
        UI_RULER,
        '    return os.environ.get(STRICT_FLOOR_ENV, "").strip().lower() in _TRUTHY',
        '    return os.environ.get(STRICT_FLOOR_ENV, "") in _TRUTHY',
        "test_the_env_var_decides_strict_mode",
    ),
    (
        "M330 严格档环境变量恒假（谁也打不开严格档）",
        UI_RULER,
        '    return os.environ.get(STRICT_FLOOR_ENV, "").strip().lower() in _TRUTHY',
        "    return False",
        "test_the_env_var_reaches_the_ruler_by_default",
    ),
    (
        "M331 严格档环境变量恒真（非严格档再也跑不了）",
        UI_RULER,
        '    return os.environ.get(STRICT_FLOOR_ENV, "").strip().lower() in _TRUTHY',
        "    return True",
        "test_the_env_var_decides_strict_mode",
    ),
    (
        "M332 汇总行不再打出「与下限相差」（差值这条事实被吞掉）",
        UI_RULER,
        '            f"{len(self.failed)} 失败 · 下限 {self.min_checks} · 与下限相差 {delta:+d}"',
        '            f"{len(self.failed)} 失败 · 下限 {self.min_checks}"',
        "test_the_delta_is_printed_even_when_green or test_a_negative_delta_is_printed_too",
    ),
    (
        "M333 判「下限陈旧」时不再列出失败条目（换档就把事实吞了）",
        UI_RULER,
        "        for _ok, name, detail in self.failed:",
        "        for _ok, name, detail in []:",
        "test_failures_are_still_printed_when_the_floor_is_stale",
    ),
    (
        "M334 尺子自检不再验「差值行有没有打出来」",
        UI_RULER,
        '        if "与下限相差" not in text:',
        "        if False:",
        "test_the_self_check_notices_a_missing_delta",
    ),
    (
        "M335 尺子自检不再要求严格档的两个取值都被覆盖",
        UI_RULER,
        '    for flag, name in ((False, "非严格档"), (True, "严格档")):',
        '    for flag, name in ((True, "严格档"), (True, "严格档")):',
        "test_the_self_check_requires_both_strict_values",
    ),
    (
        "M336 横向验收不再打开严格档（正漂移永远没人管）",
        VERIFY_ALL,
        "export AF_UI_STRICT_FLOOR=1",
        "unset AF_UI_STRICT_FLOOR",
        "test_the_runner_exports_the_flag",
    ),
    (
        "M337 横向验收只赋值不 export（子进程拿不到严格档）",
        VERIFY_ALL,
        "export AF_UI_STRICT_FLOOR=1",
        "AF_UI_STRICT_FLOOR=1",
        "test_the_flag_is_exported_not_merely_set or test_the_runner_exports_the_flag",
    ),
    (
        "M338 显式实参被环境变量盖掉（自检再也验不了非严格档）",
        UI_RULER,
        "        self.strict = strict_floor_from_env() if strict is None else bool(strict)",
        "        self.strict = strict_floor_from_env()",
        "test_an_explicit_flag_wins_over_the_env_var",
    ),
    (
        "M339 「下限陈旧」与「有失败」共用退出码（两种失败不再分得开）",
        UI_RULER,
        "EXIT_FLOOR_STALE = 5",
        "EXIT_FLOOR_STALE = 1",
        "test_the_stale_verdict_is_not_the_failure_verdict " "or test_the_exit_code_table_is_the_single_source",
    ),
    (
        "M340 陈旧提示语的数字取反（「多 -1 条」：一个词与一个数自相矛盾）",
        UI_RULER,
        '                f"{delta} 条 —— 闸门比记录时松了，请把下限回填成实测值"',
        '                f"{-delta} 条 —— 闸门比记录时松了，请把下限回填成实测值"',
        "test_the_stale_message_agrees_with_the_summary",
    ),
    # ---- 第 38 轮：列表契约尺子接共享尺子 + 「不适用」不再冒充「合规」 ----
    # 收尾原先是 `return 1 if fails else 0` —— 分类到 0 个接口时也报「全绿」。
    # 这批变异冲着「非空性有没有牙」「skip 与 ok 分不分得开」去。
    (
        "M341 列表契约：下限写成 len(ENDPOINTS)（与实测量同源，判据空转）",
        LIST_RULER,
        "MIN_CHECKS = 27",
        "MIN_CHECKS = len(ENDPOINTS)",
        "test_the_floor_is_a_recorded_literal",
    ),
    (
        "M342 列表契约：下限抹成 0（清单被清空也不判「没量」）",
        LIST_RULER,
        "MIN_CHECKS = 27",
        "MIN_CHECKS = 0",
        "test_clearing_the_endpoint_list_is_caught_by_the_literal_floor",
    ),
    (
        "M343 列表契约：非空性判据恒返回空（清单项数不对也不报）",
        LIST_RULER,
        "    if measured == declared:\n        return []",
        "    if True:\n        return []",
        "test_the_non_emptiness_predicate_has_teeth " "or test_the_self_check_notices_a_broken_emptiness_predicate",
    ),
    (
        "M344 列表契约：非空性判据判据写反（全对上反而报问题）",
        LIST_RULER,
        "    if measured == declared:",
        "    if measured != declared:",
        "test_the_non_emptiness_predicate_has_teeth",
    ),
    (
        "M345 列表契约：「非列表接口」退回 ok（不适用冒充合规）",
        LIST_RULER,
        '        return "skip", "非列表接口（不适用本契约）"',
        '        return "ok", "非列表接口（不适用本契约）"',
        "test_a_non_collection_response_is_skipped_not_ok",
    ),
    (
        "M346 列表契约：LEVELS 里删掉 skip（那一级没人管）",
        LIST_RULER,
        'LEVELS = ("ok", "warn", "skip", "fail")',
        'LEVELS = ("ok", "warn", "fail")',
        "test_the_skip_level_exists_and_is_covered " "or test_the_self_check_still_covers_every_level",
    ),
    (
        "M347 列表契约：自检不再真调用非空性判据",
        LIST_RULER,
        "    if not non_emptiness_problems(3, 5):",
        "    if False:",
        "test_the_self_check_notices_a_broken_emptiness_predicate",
    ),
    (
        "M348 列表契约：报告只打记录数不打清单长度（0/0 看不出区别）",
        LIST_RULER,
        "    print(f\"\\n量到 {interface_records}/{declared} 个接口 · 合规 {len(buckets['ok'])} · \"",
        "    print(f\"\\n量到 {interface_records} 个接口 · 合规 {len(buckets['ok'])} · \"",
        "test_the_scan_line_reports_both_numbers",
    ),
    (
        "M349 列表契约：warn / skip 也被算成失败（22 处常态全变红）",
        LIST_RULER,
        '    return level == "fail"',
        '    return level != "ok"',
        "test_only_fail_is_a_failure",
    ),
    (
        "M350 列表契约：扫描不再用 is_failure() 判成败（判据躺在那里没人用）",
        LIST_RULER,
        '        ruler.record(not is_failure(level), f"{path} {label}", msg)',
        '        ruler.record(level == "ok", f"{path} {label}", msg)',
        "test_the_scan_uses_that_predicate",
    ),
    (
        "M351 列表契约：把不是集合接口的 /api/models/list 加回清单",
        LIST_RULER,
        '    ("/api/models/providers", "模型供应商"),',
        '    ("/api/models/providers", "模型供应商"),\n' '    ("/api/models/list", "模型清单"),',
        "test_the_list_contains_no_non_collection_endpoint",
    ),
    (
        "M352 列表契约：清单里出现重复路径（同一个接口被问两遍）",
        LIST_RULER,
        '    ("/api/tools", "工具"),',
        '    ("/api/tools", "工具"),\n    ("/api/tools", "工具（重复）"),',
        "test_the_list_contains_no_non_collection_endpoint",
    ),
    # ---- 第 49 轮：has_paging 的输入来源读不到时判据静默漂移 ----
    (
        "M397 列表契约：读不到 OpenAPI 时退回「一律按有分页」（判据静默漂移）",
        LIST_RULER,
        "                    hp = paged.get(path)\n"
        "                    level, msg = classify(body, hp if hp is not None else False)",
        "                    level, msg = classify(body, paged.get(path, True))",
        "test_the_paging_default_is_no_longer_used_for_the_verdict",
    ),
    (
        "M398 列表契约：OpenAPI 可读性退回成提示行（只记不打印 / 干脆 print）",
        LIST_RULER,
        "        ruler.check(\n" '            False, "OpenAPI 可读（分页参数按接口自己的声明取）",',
        "        print(\n" '            "OpenAPI 可读（分页参数按接口自己的声明取）",',
        "test_the_input_source_is_a_judged_record_not_a_print",
    ),
    (
        "M399 列表契约：paged_from_spec 读不出时返回「全部有分页」（伪造声明）",
        LIST_RULER,
        "    out: dict[str, bool] = {}\n" "    if not isinstance(spec, dict):\n        return out",
        "    out: dict[str, bool] = {}\n" "    if not isinstance(spec, dict):\n        return {'*': True}",
        "test_unreadable_spec_yields_empty_not_all_true",
    ),
    (
        "M400 列表契约：下限对账恒不出错（清单增删时下限漏改无人知）",
        LIST_RULER,
        "    if MIN_CHECKS != len(ENDPOINTS) + EXTRA_RECORDS:",
        "    if False:",
        "test_an_out_of_sync_floor_is_caught",
    ),
    (
        "M401 列表契约：报告退回「含附加记录的总数」（量到 26/25 的假红）",
        LIST_RULER,
        "    interface_records = measured - EXTRA_RECORDS",
        "    interface_records = measured",
        "test_the_extra_record_count_is_reconciled_with_the_floor " "or test_the_scan_line_reports_both_numbers",
    ),
    (
        "M353 横向验收不再断言「跳过 0」",
        VERIFY_ALL,
        '[ "${LC_SKIP:-x}" = "跳过 0" ] || FAILED+=("list_contract(${LC_SKIP:-跳过 ?}≠跳过 0)")',
        '[ "${LC_SKIP:-x}" = "跳过 0" ] || true',
        "test_the_horizontal_runner_asserts_the_skip_count",
    ),
    (
        "M402 横向验收不再断言「OpenAPI 可读」（判据漂移混过去）",
        VERIFY_ALL,
        '  || FAILED+=("list_contract(OpenAPI 不可读：分页判据已退化成「一律有分页」)")',
        "  || true",
        "test_the_horizontal_runner_asserts_the_openapi_readability",
    ),
    (
        "M354 横向验收不再判列表契约的退出码（非空性退 3 被放过）",
        VERIFY_ALL,
        'record_rc "list_contract(exit=$LC_RC)" "$LC_RC"',
        '[ "$LC_RC" -ge 0 ] || FAILED+=("list_contract(exit=$LC_RC)")',
        "test_the_horizontal_runner_judges_the_exit_code",
    ),
    (
        "M355 共享尺子的 record() 也开始回显（自带报告的尺子被打两遍）",
        UI_RULER,
        "        ok = bool(ok)\n        self.records.append((ok, name, detail))\n        return ok",
        "        ok = bool(ok)\n        self.records.append((ok, name, detail))\n"
        '        self._emit(f"  [{ok}] {name}")\n        return ok',
        "test_record_does_not_print",
    ),
    (
        "M356 共享尺子的 check() 不再走 record()（断言记不进记录）",
        UI_RULER,
        "        ok = self.record(ok, name, detail)",
        "        ok = bool(ok)",
        "test_check_echoes_and_records or test_the_two_entry_points_share_one_record",
    ),
    (
        # 第 39 轮：README 守卫原先比对的是**含注释的原文**，而 README 里
        # `config.yaml` / `DATABASE_URL` **只活在代码块注释里** —— 把真说明删掉、
        # 只留一行提过这两个词的注释，守卫照样全绿（实测 32/32）。修法是
        # 新增 `_readme_prose()` 剥注释行。这条变异把「剥注释」这一步去掉。
        "M357 README 守卫不再剥注释行（注释里的字样冒充真说明）",
        CONFIG_SOURCES_TEST,
        "        text = _readme_prose(README)",
        "        text = README.read_text(encoding='utf-8')",
        "test_it_points_at_the_config_the_app_actually_loads",
    ),
    (
        # 第 39 轮：`_comment_blob` 若把**字符串字面量**也算成注释，
        # 每条断言都会命中自己（`assert "overflowY" in src` 里的 `"overflowY"`
        # 本身就是字符串常量），特异性当场失效。
        "M358 注释块把字符串字面量也算进来（每条断言命中自己）",
        SGT,
        '    comments = re.findall(r"#[^\\n]*", source)',
        '    comments = re.findall(r"#[^\\n]*", source)\n' '    comments += re.findall(r"\\"[^\\"]*\\"", source)',
        "test_string_literals_are_not_treated_as_comments",
    ),
    (
        # 第 39 轮：尺子最初拿**测试文件自己**的注释去判断「token 在不在注释里」，
        # 而断言查的是别的文件 —— 11 处候选里 8 处纯误报（「量错了对象」）。
        "M359 尺子拿测试文件自己的注释当目标文件注释（量错对象）",
        SGT,
        "        return _comments_of(_resolve_rel(rel))",
        "        return _comments_of(_REPO_ROOT / 'tests' / rel)",
        "test_it_does_not_use_the_test_files_own_comments",
    ),
    (
        # 第 39 轮：`yaml.safe_load` 之后注释已经不存在了，拿原文注释去判就是误报。
        # 实测 `assert "database" in yaml.safe_load(config.yaml)` 被误报，
        # 而 `database` 在 config.yaml 里是个真键。
        "M360 尺子对解析过的数据也拿原文注释去判（误报真键）",
        SGT,
        "        if _call_names(fn) & _PARSING_CALLS:\n            return results",
        "        if False:\n            return results",
        "test_parsed_data_is_not_judged",
    ),
    (
        # 第 39 轮：两个下限语义不同（一个挡「没扫到文件」，一个挡「清单被删光」），
        # 混用会让尺子对自己的判定条数视而不见。
        "M361 尺子的判定条数下限归零（清单被删光也不会发现）",
        SGT,
        "MIN_CHECKS = 3",
        "MIN_CHECKS = 0",
        "test_the_record_count_matches_the_floor",
    ),
    (
        # 第 39 轮：横向验收新增的 static_guard_teeth 那一项，
        # 判的是「候选数 == 0」。若把判定放宽成「候选数 >= 0」，
        # 新写一条没剥注释的守卫（实证过会漏报的真缺陷形状）就无人发现。
        "M362 横向验收不再判静态守卫的候选数（新写的没牙守卫被放过）",
        VERIFY_ALL,
        '[ "${SGT_CAND:-999}" -le "$SGT_CAND_BASELINE" ] 2>/dev/null || FAILED+=("static_guard_teeth(候选 ${SGT_CAND:-?} 涨过基线 ${SGT_CAND_BASELINE})")',
        ": # 放宽：不判候选数",
        "test_the_horizontal_runner_judges_the_static_guard_candidates",
    ),
    (
        # 第 41 轮：verify_db_sources 的收尾退回自造判定 ——
        # `ok == len(RESULTS)` 在 RESULTS 为空时为真，**一条都没跑也报绿**。
        # 这是「尺子瞎了」与「全都通过了」同形那一族的最新一处。
        "M363 db_sources 退回自造判定（RESULTS 为空时报绿）",
        DB_SOURCES,
        '    ruler = Ruler("db_sources", MIN_CHECKS + 1)',
        '    return 0 if sum(RESULTS) == len(RESULTS) else 1\n    ruler = Ruler("db_sources", MIN_CHECKS + 1)',
        "test_its_verdict_goes_through_ruler_finish",
    ),
    (
        # 第 41 轮：下限归零 → 一条断言都没量到也判「通过」。
        "M364 db_sources 的断言下限归零（0 == 0 又回来了）",
        DB_SOURCES,
        "MIN_CHECKS = 23",
        "MIN_CHECKS = 0",
        "test_it_has_a_measured_floor",
    ),
    (
        # 第 41 轮：横向验收不再判 db_sources 的退出码 ——
        # 它退 3（尺子没量）时会被放过。
        "M365 横向验收不再判 db_sources 的退出码（没量被放过）",
        VERIFY_ALL,
        '[ "$DB_RC" -eq 0 ] || FAILED+=("db_sources(exit=$DB_RC)")',
        ": # 放宽：不判 db_sources 退出码",
        "test_the_runner_judges_db_sources_exit_code",
    ),
    (
        # 第 42 轮：横向验收又退回「按手写档位枚举」判 static_guard_teeth ——
        # `-ge 2` 会放过真失败 1（判定为「失败」却把它算成合格）。
        # 共享尺子只有 0 是成功，其余档位（1/2/3/4/5）一律「不许放过」。
        "M366 横向验收把静态守卫的退出码判成 >=2（真失败 1 被放过）",
        VERIFY_ALL,
        'if [ "$SGT_RC" -ne 0 ]; then\n  FAILED+=("static_guard_teeth(exit=$SGT_RC：${SGT_VERDICT:-判定未打印})")\nfi',
        'if [ "$SGT_RC" -ge 2 ]; then\n  FAILED+=("static_guard_teeth(exit=$SGT_RC)")\nfi',
        "test_every_ruler_block_treats_only_zero_as_success",
    ),
    (
        # 第 42 轮：ui_ruler_contract 退回 `-le 1`（接受真失败 1），
        # 且不再检查全局可疑数（一个脚本都没扫到时 `[可疑]` 会 ≥1）。
        "M367 横向验收把 ui_ruler_contract 的退出码判成 <=1（真失败 1 被放过）",
        VERIFY_ALL,
        '[ "$UC_RC" -ne 0 ] && FAILED+=("ui_ruler_contract(exit=$UC_RC：自检失败 / 有失败 / 没量)")',
        '[ "$UC_RC" -le 1 ] || FAILED+=("ui_ruler_contract(exit=$UC_RC)")',
        "test_the_runner_checks_the_ui_ruler_contract_global_problems",
    ),
    (
        # 第 42 轮：横向验收不再核 ui_ruler_contract 的「全局可疑数」——
        # 契约尺子自己报 `未达契约 0` 却有一条 `[可疑]`（一个脚本都没扫到）时被放过。
        "M368 横向验收不再核 ui_ruler_contract 的全局可疑数（尺子瞎了被放过）",
        VERIFY_ALL,
        '[ "${UC_SUSPECT:-0}" = "0" ] || FAILED+=("ui_ruler_contract(全局可疑 ${UC_SUSPECT:-?}≠0)")',
        ": # 放宽：不看全局可疑数",
        "test_the_runner_checks_the_ui_ruler_contract_global_problems",
    ),
    (
        # 第 43 轮：横向验收里重新出现「区间比较判退出码」——
        # 新加的守卫 TestTheHorizontalRunnerNeverEnumeratesExitCodeTiers 必须抓住。
        # 这里挑 `static_guard_teeth` 那一处（已改成 `-ne 0`）退回成 `-ge 2`。
        "M369 横向验收用区间比较判退出码（success 只有 0 一种）",
        VERIFY_ALL,
        'if [ "$SGT_RC" -ne 0 ]; then',
        'if [ "$SGT_RC" -ge 2 ]; then',
        "TestTheHorizontalRunnerNeverEnumeratesExitCodeTiers",
    ),
    (
        # 第 44 轮：新尺子 find 目标时「不管文件在不在」——
        # 于是「读一个不存在的文件」永远不会被报出来（尺子瞎了）。
        # 第 45 轮重锚：目标从单值改成了列表（`for t in targets`），行也跟着变。
        "M370 guard_targets_exist 不再判目标存在（幽灵目标被放过）",
        GUARD_TARGETS,
        "                    for t in targets:\n                        if not t.exists():",
        "                    for t in targets:\n                        if False:",
        "test_sensitivity_a_ghost_target_is_reported",
    ),
    (
        # 第 44 轮：解析率下限归零 —— 解析器瞎掉时「0 处缺失」会被当成「全都没问题」。
        "M371 guard_targets_exist 的解析率下限归零（尺子瞎了报全绿）",
        GUARD_TARGETS,
        "MIN_RESOLVE_RATE = 75",
        "MIN_RESOLVE_RATE = 0",
        "test_becoming_blind_is_caught",
    ),
    (
        # 第 44 轮：横向验收不判新尺子的退出码 —— 它退 2（自检失败）时被放过。
        "M372 横向验收不再判 guard_targets_exist 的退出码（自检失败被放过）",
        VERIFY_ALL,
        'if [ "$GTE_RC" -ne 0 ]; then',
        'if [ "$GTE_RC" -ge 2 ]; then',
        "test_the_horizontal_runner_calls_it_and_judges_the_exit_code",
    ),
    (
        # 第 45 轮：把「判不了」的处数**静默跳过**（回到第 44 轮的写法）——
        # 于是解析器退化时输出仍是「缺失 0 处」，与「全都没问题」同形。
        "M373 guard_targets_exist 又静默跳过判不了的目标（退化被当成没问题）",
        GUARD_TARGETS,
        "                    if target is None:\n"
        "                        unresolved.append((_rel(path), lineno, expr))\n"
        "                        continue",
        "                    if target is None:\n" "                        continue",
        "test_collect_reports_unresolvable_targets",
    ),
    (
        # 第 45 轮：`self.SRC` 的类属性解析退化（回到第 44 轮）——
        # 判不了的处数会涨，且「不许涨」的上限必须抓住。
        "M374 guard_targets_exist 不再解析类属性 self.SRC（判不了变多）",
        GUARD_TARGETS,
        '        inner = _module_path_constants(ast.Module(body=cls.body, type_ignores=[]), "",\n'
        "                                       seed=module_consts)",
        "        inner = {}",
        "test_a_regression_in_the_parser_is_caught",
    ),
    (
        # 第 45 轮：判不了的上限归零／失效 —— 退化不再有上限挡着。
        # （第 78 轮**重钉**：上限按「先量后设」从 26 提到 28，锚点随之更新 ——
        #   打破的锚点要重新钉住，不是删条目。
        #   第 80 轮**再钉一次**：28 → 29，锚点跟着走。
        #   第 113 轮**第三次重钉**：35 → 36。本轮新增的「文档旧名字扫描」用 glob 扫
        #   43 份现行文档，读文档的那一处在静态分析里判不了目标文件，
        #   理由与上限变更都写在 `check_guard_targets_exist.py` 的注释里。
        #   —— 锚点必须跟着上限走，否则 `--check-anchors` 会因「找不到片段」
        #   直接让 `main()` 返回 2，把「没量成」(4) 的判定路径整个遮住。）
        #   第 122 轮**第四次重钉**：36 → 42，新增 6 处判不了来自并发热路径守卫
        #   （`tests/test_concurrency_hot_paths.py`），逐处理由写在源文件注释里。
        "M375 guard_targets_exist 的「判不了」上限失效（退化无上限）",
        GUARD_TARGETS,
        # 第 124 轮：解析器加了临时目录桶后实测重钉 42 → 33，锚点跟着改。
        # 第 142 轮：实测重钉 33 → 35（第 34 处是第 138 轮进来的、隔了四轮才被跑到；
        # 第 35 处是本轮面积扫描守卫）。第 144 轮 35 → 38（验证码用例读临时目录 +
        # 随机 id 拼出的路径，静态判不了）。锚点跟着上限走，否则 `--check-anchors`
        # 找不到片段。
        "MAX_UNRESOLVED = 38",
        "MAX_UNRESOLVED = 999999",
        "test_a_regression_in_the_parser_is_caught",
    ),
    (
        # 第 46 轮：`check_field_contract.py` 又回到「读不出来就 continue」。
        # 于是移走一个 API 文件，尺子照旧「通过 rc=0」、扫到的处数几乎不变。
        "M376 field_contract 又静默跳过读不出来的文件（少读不可见）",
        FIELD_RULER,
        "            UNREAD_FILES.append((str(py), type(exc).__name__))\n" "            continue",
        "            continue",
        "test_it_no_longer_has_a_bare_continue_on_unreadable_files",
    ),
    (
        # 第 46 轮：收集了但**不判**（只收集不判负 = 仍然不可见）。
        "M377 field_contract 收集了读不出的文件却不用它判负",
        FIELD_RULER,
        "    ok_read = ruler.check(not UNREAD_FILES,",
        "    ok_read = ruler.check(True,",
        "test_it_records_an_assertion_and_judges_it",
    ),
    (
        # 第 46 轮：MIN_CHECKS 不跟着涨 → 严格档把新增的第 4 条判成「下限陈旧」。
        "M378 field_contract 的判定条数下限没跟上新增断言",
        FIELD_RULER,
        "MIN_CHECKS = 4",
        "MIN_CHECKS = 3",
        "test_the_floor_counts_the_new_assertion",
    ),
    (
        # 第 46 轮：覆盖尺子改用下限比较（少读藏在余量里看不见）。
        "M379 覆盖尺子用下限比较代替精确相等（少读被放过）",
        SCANNER_COVERAGE,
        "            elif exp is not None and n != exp:",
        "            elif exp is not None and n < MIN_FILES:",
        "test_dropping_a_file_is_reported",
    ),
    (
        # 第 46 轮：覆盖尺子的判定条数下限归零（一条都没解析出来也报绿）。
        "M380 覆盖尺子的判定条数下限归零（尺子瞎了报全绿）",
        SCANNER_COVERAGE,
        "MIN_CHECKS = 2",
        "MIN_CHECKS = 0",
        "test_the_script_defines_the_two_records",
    ),
    (
        # 第 46 轮：横向验收改用区间比较判覆盖尺子的退出码。
        "M381 横向验收用区间比较判覆盖尺子的退出码",
        VERIFY_ALL,
        'if [ "$SFC_RC" -ne 0 ]; then',
        'if [ "$SFC_RC" -ge 2 ]; then',
        "test_runner_runs_it_and_judges_only_zero",
    ),
    (
        # 第 47 轮：静态守卫尺子又回到「目标读不出来 → 静默返回 None」。
        # 于是「目标文件读不出来」与「目标里确实没有该 token」同形：
        # 都输出「候选 0 处」，而后者是健康态。
        "M382 静态守卫尺子读不出目标却静默返回 None（瞎了说成干净）",
        SGT,
        "            UNREAD_REFS.append((str(path), type(exc).__name__))",
        "            pass  # MUTANT: 读不出来不留痕",
        "test_reading_the_target_failure_is_recorded",
    ),
    (
        # 第 47 轮：新增的那条 record 恒真（收集了却不判负）。
        "M383 静态守卫尺子收集了读不出的目标却判成通过",
        SGT,
        "    ruler.check(not UNREAD_REFS,\n" '                "读不出来的目标文件数（必须为 0）",',
        "    ruler.check(True,\n" '                "读不出来的目标文件数（必须为 0）",',
        "test_the_new_record_actually_judges",
    ),
    (
        # 第 47 轮：把目录丢掉（`templates/index.html` → 仓库根 `index.html`）
        # —— 这正是我第一版的真 bug，会让真目标被误判成「不存在」。
        "M384 解析目标路径时丢掉 templates 目录（真目标被当成不存在）",
        SGT,
        '        alt = _REPO_ROOT / "templates" / Path(rel).name',
        "        alt = Path(rel)",
        "test_templates_relative_paths_resolve",
    ),
    (
        # 第 47 轮：自检不再验「读不出来要留痕」——这条断言会退化成恒真。
        "M385 静态守卫尺子的自检不再验「读不出来要留痕」",
        SGT,
        "        if not UNREAD_REFS:\n"
        "            problems.append(\n"
        '                "第⑤侧失效：目标文件读不出来，却没被记进 UNREAD_REFS —— "\n'
        '                "「读不出来」会退化成「本来就没有」"\n'
        "            )",
        "        pass  # MUTANT: 自检不再验这一侧",
        "test_the_self_check_covers_the_unread_case",
    ),
    (
        # 第 47 轮：候选数基线判据失效 —— 回退成「>= 0」这种恒真写法，
        # 于是新冒出来的候选一个都不会被报。
        "M386 横向验收把候选数判据放宽成恒真（新候选被放过）",
        VERIFY_ALL,
        '[ "${SGT_CAND:-999}" -le "$SGT_CAND_BASELINE" ] 2>/dev/null || FAILED+=("static_guard_teeth(候选 ${SGT_CAND:-?} 涨过基线 ${SGT_CAND_BASELINE})")',
        '[ "${SGT_CAND:-999}" -ge 0 ] 2>/dev/null || FAILED+=("static_guard_teeth(候选 ${SGT_CAND:-?} 涨过基线 ${SGT_CAND_BASELINE})")',
        "test_the_horizontal_runner_judges_the_static_guard_candidates",
    ),
    (
        # 第 47 轮：把候选数判据退回「必须为 0」——
        # 会把「修好路径后新增的正确候选」判成回归，逼人把路径改坏。
        "M387 候选数判据退回「必须为 0」（正确发现被判成回归）",
        VERIFY_ALL,
        "SGT_CAND_BASELINE=3",
        "SGT_CAND_BASELINE=0",
        "test_the_horizontal_runner_judges_the_static_guard_candidates",
    ),
    # ---- 第 48 轮：全站走查的两个「没量到却报绿」 + 契约尺子只看代码 ----
    (
        "M388 走查把「没播种」退回提示行（空库走查又报绿）",
        WALK,
        '        "播种已执行（空库走查看不出数据量相关的缺陷）",',
        '        "（已停用）",',
        "test_main_treats_seed_result_as_a_recorded_assertion",
    ),
    (
        # 关键变异：把「未播种」的判据改成恒真 —— 空库走查会重新报「通过」。
        "M389 走查把播种判据改成恒真（未播种也报通过）",
        WALK,
        '    ruler.check(\n        seeded,\n        "播种已执行（空库走查看不出数据量相关的缺陷）",',
        '    ruler.check(\n        True,\n        "播种已执行（空库走查看不出数据量相关的缺陷）",',
        "test_main_treats_seed_result_as_a_recorded_assertion or test_unseeded_run_is_not_green",
    ),
    (
        # 退回同源下限：`PAGES` 清空时 `实测 == 下限 == 0`，判据空转。
        "M390 走查下限退回 len(PAGES)（与实测量同源）",
        WALK,
        'ruler = Ruler("walk", min_checks=MIN_CHECKS)',
        'ruler = Ruler("walk", min_checks=len(PAGES))',
        "test_min_checks_is_a_literal_not_len_pages",
    ),
    (
        # 三常量对账失效：清单增删 / 附加条数变动都不再被抓。
        "M391 走查的清单-下限对账恒不出错（改漏了也放行）",
        WALK,
        "    if n != MIN_PAGES:",
        "    if False:",
        "test_the_reconciliation_catches_an_emptied_list",
    ),
    (
        # 「附加条数」对账失效：删了附加断言却不改下限，也放行。
        "M392 走查的附加条数对账恒不出错",
        WALK,
        "    if MIN_CHECKS != MIN_PAGES + EXTRA_RECORDS:",
        "    if False:",
        "test_the_reconciliation_catches_a_missing_extra_record",
    ),
    (
        # 自检失效：main 不再跑自检 —— 「尺子有没有牙」回到靠人相信。
        "M393 走查不再跑尺子自检（回到没有自检的状态）",
        WALK,
        "    ok, problems = self_check()",
        "    ok, problems = True, []",
        "test_self_check_exists_and_is_wired_into_main or test_the_ruler_has_a_self_check",
    ),
    (
        # 「量到了没有」判据恒真：白屏 / 过短 / 没容器全被判成「量到了」。
        "M394 走查的「量到了没有」判据恒真（白屏也算量到）",
        WALK,
        "    return has_content and chars >= MIN_CHARS",
        "    return True",
        "test_the_measured_predicate_is_a_real_function",
    ),
    (
        # 契约尺子退回「在原始源码上匹配」—— 注释里的片段会被当成声明。
        "M395 契约尺子退回在原始源码上匹配（注释会被当成声明）",
        UI_RULER_CONTRACT,
        "    code = code_only(source)",
        "    code = source",
        "test_a_bad_form_in_a_comment_is_not_flagged or test_the_self_check_passes",
    ),
    (
        # 契约尺子不再解析「本文件整数常量」形式的下限。
        "M396 契约尺子不再解析整数常量形式的下限",
        UI_RULER_CONTRACT,
        "    if raw.isidentifier():",
        "    if False:",
        "test_it_flags_a_missing_floor or test_the_self_check_passes",
    ),
    (
        # 第 50 轮：「文件分析」删业务时不再检查下面有没有文件 ——
        # 静默删掉会留下 business_id 指向不存在业务的孤儿文件（列表里显示空白）。
        "M403 文件分析：删业务不再拦截「下面还有文件」（留下孤儿文件）",
        ANALYSIS_SERVICE,
        "                if n:\n"
        "                    # **拒绝**而不是静默删：删掉会让 n 份文件的归属变成空白\n"
        "                    raise ExceptionFactory.validation(\n"
        '                        f"该业务下还有 {n} 份文件，请先移动或删除这些文件再删业务"\n'
        "                    )",
        "                pass",
        "test_delete_business_with_files_is_refused",
    ),
    (
        # 第 50 轮：删标签时不再从文件上摘掉它 —— 文件挂着一个已不存在的
        # tag id，前端按 id 查不到名字，渲染成空白 chip。
        "M404 文件分析：删标签不再从文件上摘掉（留下空白 chip）",
        ANALYSIS_SERVICE,
        "                    if tag_id in ids:\n" "                        ids = [i for i in ids if i != tag_id]",
        "                    if False:\n" "                        ids = [i for i in ids if i != tag_id]",
        "test_delete_tag_unlinks_from_files",
    ),
    (
        # 第 50 轮：入知识库只弹「已提交」而不写回关联 —— 界面永远显示
        # 「未入库」，用户以为失败、反复点（假象）。
        "M405 文件分析：入知识库不写回关联（界面永远显示未入库）",
        ANALYSIS_SERVICE,
        "                row.knowledge_base_id = knowledge_base_id\n" "                row.document_id = document_id",
        "                pass",
        "test_link_kb_persists_and_shows_in_list",
    ),
    (
        # 第 50 轮：按标签筛时先切片再过滤 —— 「总数说 10、这页 3 条」，
        # 分页器会算出一堆空页。
        "M406 文件分析：按标签筛时先切片后过滤（total 与当页不符）",
        ANALYSIS_SERVICE,
        "                    total = len(rows)\n" "                    page = rows[offset : offset + limit]",
        "                    page = rows[offset : offset + limit]\n" "                    total = len(page)",
        "test_filter_by_tag_counts_after_filtering",
    ),
    (
        # 第 51 轮：尺子的「缺失败态」判据被删 —— meView 的病重新漏网
        # （失败只弹 toast、表格停在「加载中…」，控制台干干净净）。
        "M407 表格三态尺子：缺失败态判据被删（meView 的病漏网）",
        TABLE_UI,
        "        if not any(any(k in r for k in FAIL_TOKENS) for r in rights):\n" '            entry["no_fail"] = True',
        "        pass",
        "test_missing_fail_state_is_caught",
    ),
    (
        # 第 51 轮：尺子自检不再验「缺失败态要报出来」——
        # 判据被删后自检照样通过，变异 M407 也就没人抓了（守卫的守卫哑掉）。
        "M408 表格三态尺子：自检不再验缺失败态敏感性",
        TABLE_UI,
        "    rows, _ = collect(no_fail_src)\n"
        '    if not rows or not rows[0]["no_fail"]:\n'
        '        problems.append("敏感性失败：缺失败态（只弹 toast）没被报出来")',
        "    pass",
        "test_self_check_passes or test_missing_fail_state_is_caught",
    ),
    (
        # 第 51 轮：runner 不再判 table_ui 的退出码 —— 尺子退 3（没量）
        # 会被当成功（§5.14 判据 16/17 的复发形态）。
        "M409 横向验收不再判表格三态尺子的退出码",
        VERIFY_ALL,
        'if [ "$TUI_RC" -ne 0 ]; then\n' '  FAILED+=("table_ui(exit=$TUI_RC：${TUI_VERDICT:-判定未打印})")\n' "fi",
        'if [ "$TUI_RC" -ne 0 ]; then :; fi',
        "test_runner_judges_exit_code",
    ),
    (
        # 第 51 轮：runner 不再断言尺子自检行 —— 自检失败时数字不可采信却照常通过。
        "M410 横向验收不再断言表格三态尺子的自检行",
        VERIFY_ALL,
        '[ "$TUI_SELF" = "尺子自检 通过" ] || FAILED+=("table_ui(自检未通过：${TUI_SELF:-未打印})")',
        '[ "$TUI_SELF" = "尺子自检 通过" ] || true',
        "test_runner_asserts_the_self_check_line",
    ),
    (
        # 第 52 轮：CSV 去掉 BOM —— Excel 打开是乱码（中文全废）。
        "M411 CSV 导出去掉 BOM（Excel 中文乱码）",
        INDEX_HTML,
        "  const blob=new Blob(['\\uFEFF'+lines.join('\\r\\n')],{type:'text/csv;charset=utf-8'});",
        "  const blob=new Blob([lines.join('\\r\\n')],{type:'text/csv;charset=utf-8'});",
        "test_csv_helper_has_bom_and_escaping",
    ),
    (
        # 第 52 轮：CSV 转义被抹平 —— 字段含逗号/引号就把列切错。
        "M412 CSV 导出不再转义（含逗号的字段切错列）",
        INDEX_HTML,
        "    return /[\",\\n\\r]/.test(v)?'\"'+v.replace(/\"/g,'\"\"')+'\"':v;",
        "    return v;",
        "test_csv_helper_has_bom_and_escaping",
    ),
    (
        # 第 52 轮：pagerReset 不再读偏好 —— 用户改的每页条数刷新后又被写死值覆盖。
        "M413 每页条数偏好不再被读取（用户设置被覆盖）",
        INDEX_HTML,
        "    const pref=parseInt(localStorage.getItem('af.page.'+key),10);\n" "    if(pref>=10&&pref<=200)limit=pref;",
        "    limit=limit;",
        "test_page_size_preference_is_read_and_written",
    ),
    (
        # 第 53 轮：通知不再落盘 —— 刷新后通知全丢（长任务提醒等于没有）。
        "M414 任务通知不再落盘（刷新后全丢）",
        INDEX_HTML,
        "  afNotifSave(); afNotifBadge();\n  toast(title",
        "  afNotifBadge();\n  toast(title",
        "test_notification_is_persisted_and_capped",
    ),
    (
        # 第 53 轮：打开通知面板不再标记已读 —— 角标永远挂着，用户学会无视它。
        "M415 打开通知面板不再标记已读（角标永不消）",
        INDEX_HTML,
        # 锚点必须**连紧随其后的 `setTimeout` 一起**才唯一：同样两行
        # （`forEach(read=true)` + `afNotifSave()`）在 `afNotifMarkAll` 里也出现一次，
        # 而那里后面跟的是 `afNotifBadge(); closeModal();`。只锚这两行会换到
        # `afNotifMarkAll`（它本来就该标已读），`afNotifOpen` 那处则毫发无损。
        "  window.__notifs.forEach(x=>{x.read=true;});\n" "  afNotifSave();\n" "  setTimeout(afNotifBadge,0);",
        "  afNotifSave();\n  setTimeout(afNotifBadge,0);",
        "test_opening_marks_as_read",
    ),
    (
        # 第 53 轮：模型评测去掉「上一次在跑」前提 —— 一进页面就被历史任务刷屏。
        "M416 模型评测通知丢掉「上一次在跑」前提（进页面就刷屏）",
        INDEX_HTML,
        "    const wasRunning=prev&&(prev.status==='running'||prev.status==='pending');",
        "    const wasRunning=true;",
        "test_only_transitions_notify",
    ),
    (
        # 第 53 轮：索引问题批量生成跑完不再通知 —— 用户切走后不知道跑完了。
        "M417 批量生成跑完不再通知",
        INDEX_HTML,
        "      afNotif((d.errors||[]).length?'warn':'ok','索引问题批量生成完成',",
        "      void((d.errors||[]).length?'warn':'ok','索引问题批量生成完成',",
        "test_four_long_tasks_notify",
    ),
    (
        # 第 53 轮的形态是「窄屏收起入口却没在账号菜单里留后路」；
        # 第 227 轮起待办/通知**只在**账号菜单里有一处入口 —— 摘掉它同样是「有功能无入口」。
        "M418 账号菜单里没有待办入口（有功能无入口）",
        INDEX_HTML,
        '        <button class="um-row" id="afTodoBtn" type="button" role="menuitem"\n'
        '                onclick="afUserDropClose();afTodoOpen()" title="待处理事项">待办<span\n'
        '                class="af-badge" id="afTodoBadge" style="display:none"></span></button>',
        "        <!-- 变异：入口被摘掉 -->",
        "test_narrow_screen_keeps_the_entry_reachable",
    ),
    (
        # 第 54 轮：筛选回填不再判空 —— 把控件清成 undefined（值丢失）。
        "M419 筛选回填不再判空（控件被清成 undefined）",
        INDEX_HTML,
        "  pairs.forEach(([id,prop])=>{const el=$(id);if(el&&s[id]!=null)el[prop]=s[id];});",
        "  pairs.forEach(([id,prop])=>{const el=$(id);if(el)el[prop]=s[id];});",
        "test_filter_helpers_are_defensive",
    ),
    (
        # 第 54 轮：回填放到取数之后 —— 第一次拉的是无筛选的全量。
        "M420 筛选回填放到取数之后（首屏「筛了但没筛」）",
        INDEX_HTML,
        "  afFilterRestore('fl',FL_FILTERS);\n  await flLoad();",
        "  await flLoad();\n  afFilterRestore('fl',FL_FILTERS);",
        "test_restore_happens_before_the_fetch",
    ),
    (
        # 第 54 轮：分类筛选退回从 <select> 读 —— 选项还没生成时读到空。
        "M421 分类筛选退回从 DOM 读（选项未生成时读空）",
        INDEX_HTML,
        "    const cat=window.__crCat||'';",
        "    const cat=$('crCat')?$('crCat').value:'';",
        "test_dynamic_options_filter_lives_in_data_not_dom",
    ),
    (
        # 第 54 轮：只导当前页却不说 —— 用户以为导了全库。
        "M422 索引问题导出不写明「当前页」（用户以为导了全库）",
        INDEX_HTML,
        "  afExportCsv('索引问题（当前页）',",
        "  afExportCsv('索引问题',",
        "test_partial_export_says_so",
    ),
    (
        # 第 55 轮：工作台把「读不出来」显示成 0 —— 看起来正常的数字最骗人（§5.1）。
        "M423 工作台把「读不出来」显示成 0（假数字）",
        INDEX_HTML,
        "    else v=(stats[key]==null)?'读不出来':String(stats[key]);",
        "    else v=String(stats[key]||0);",
        "test_unreadable_is_not_zero",
    ),
    (
        # 第 55 轮：取数失败返回 0 而不是 null —— 卡片上会显示「0 篇文档」。
        "M424 工作台取数失败返回 0 而非 null（卡片显示假 0）",
        INDEX_HTML,
        "      if(!r.ok)return null;                       // null = 读不出来，与 0 区分",
        "      if(!r.ok)return 0;",
        "test_unreadable_is_not_zero",
    ),
    (
        # 第 55 轮：首屏不再优先落到工作台（首页白做了）。
        "M425 首屏不再优先落到工作台（首页白做）",
        INDEX_HTML,
        "      :(pages['home']?'home':(pages['chat']?'chat':Object.keys(pages)[0]));",
        "      :(pages['chat']?'chat':Object.keys(pages)[0]);",
        "test_home_is_the_landing_page_with_a_fallback",
    ),
    (
        # 第 55 轮：概览卡片不再能点进去 —— 只显示数字是死路（§8 D1/D2）。
        "M426 工作台概览卡片不再能点进去（有数字无入口）",
        INDEX_HTML,
        '    return `<div class="stat hm-metric" onclick="showPage(\'${page}\')" title="点进「${label}」">',
        '    return `<div class="stat hm-metric">',
        "test_each_stat_card_links_into_its_page",
    ),
    (
        # 第 56 轮：生成记录退回硬删除 —— 回收站永远是空的。
        "M427 生成记录退回硬删除（回收站永远为空）",
        CONTENT_API,
        "            record.deleted_at = utc_now()",
        "            session.delete(record)",
        "test_soft_delete_hides_from_list_and_shows_in_trash",
    ),
    (
        # 第 56 轮：列表不再过滤软删除 —— 「删了还在列表里」。
        "M428 生成记录列表不过滤软删除（删了还在列表里）",
        CONTENT_API,
        "            query = session.query(ContentRecord).filter(ContentRecord.deleted_at.is_(None))",
        "            query = session.query(ContentRecord)",
        "test_soft_delete_hides_from_list_and_shows_in_trash",
    ),
    (
        # 第 56 轮：不在回收站里的记录也能被彻底删除 —— 等于留了绕过回收站的后门。
        "M429 回收站允许彻底删除未进回收站的记录（绕过回收站）",
        TRASH_SERVICE,
        "            if obj.deleted_at is None:\n"
        "                # 不在回收站里的记录不允许直接彻底删除：\n"
        "                # 那等于给了一条「绕过回收站直接抹掉」的路，回收站就白做了。\n"
        "                raise ExceptionFactory.validation(\n"
        '                    f"{cn} #{item_id} 不在回收站里，请先删除再彻底删除"\n'
        "                )",
        "            pass",
        "test_purge_refuses_items_not_in_trash",
    ),
    (
        # 第 56 轮：未知类别静默返回空 —— 被读成「回收站是空的」。
        "M430 回收站未知类别不报错（空列表被读成「回收站是空的」）",
        TRASH_SERVICE,
        "        if kind is not None:\n            TrashService._check_kind(kind)",
        "        pass",
        "test_unknown_kind_is_rejected",
    ),
    (
        # 第 56 轮：文档软删除顺手删磁盘文件 —— 恢复出来是死链。
        "M431 文档软删除顺手删磁盘文件（恢复出来是死链）",
        KB_SERVICE,
        "                soft_delete(document)",
        "                session.delete(document)",
        "test_document_soft_delete_keeps_the_file_on_disk",
    ),
    (
        # 第 56 轮：恢复时不再处理「原业务已删」—— business_id 指向不存在的行。
        "M432 恢复不再处理「原业务已删」（留下悬空 business_id）",
        TRASH_SERVICE,
        "                if exists is None:\n"
        "                    obj.business_id = None\n"
        '                    note = "原归属业务已不存在，已归入「未分组」"',
        "                if False:\n" "                    obj.business_id = None",
        "test_restore_reports_when_parent_is_gone",
    ),
    (
        # 第 56 轮：回收站页的彻底删除不再二次确认（不可逆操作一键完成）。
        "M433 回收站彻底删除不再二次确认（不可逆操作一键完成）",
        INDEX_HTML,
        "  if(!await confirmAsync('彻底删除','彻底删除后无法找回，确定继续？','彻底删除'))return;",
        "  if(false)return;",
        "test_destructive_actions_ask_first",
    ),
    (
        # 第 57 轮：保留天数 <=0 时也照清 —— 「永久保留」被当成摆设，归档会被误删。
        "M434 过期清理不理会「永久保留」（归档被误删）",
        TRASH_SERVICE,
        "        if days <= 0:\n"
        '            return {"purged": {k: 0 for k in TRASH_TYPES}, "total": 0,\n'
        '                    "retention_days": days, "skipped": True,\n'
        '                    "reason": "保留天数为 0（永久保留），未执行自动清理"}',
        "        pass",
        "test_cleanup_expired_respects_retention_days",
    ),
    (
        # 第 57 轮：配置读不出来时猜 0 —— 回收站无限膨胀还无人知晓。
        "M435 保留天数配置读不出来时猜成 0（无限膨胀）",
        TRASH_SERVICE,
        '            logger.warning(f"读取回收站保留天数失败，退回默认 {TrashService.DEFAULT_RETENTION_DAYS}: {exc}")\n'
        "            return TrashService.DEFAULT_RETENTION_DAYS",
        "            return 0",
        "test_retention_days_falls_back_on_bad_config",
    ),
    (
        # 第 57 轮：前端写死保留天数 —— 配置改了界面还在撒谎。
        "M436 前端写死保留天数（与配置分叉）",
        INDEX_HTML,
        "    const rd=d.retention_days;",
        "    const rd=30;",
        "test_retention_policy_is_shown_from_the_api_not_hardcoded",
    ),
    (
        # 第 58 轮：「全部」页签下放行批量 —— 跨类别的成功/失败混在一个计数里说不清。
        "M437 「全部」页签放行批量操作（错向操作）",
        INDEX_HTML,
        "    if(!trKind){toast('请先切到具体类别（文档 / 生成记录 / 分析文件）再批量操作','err');return;}",
        "    if(false){}",
        "test_batch_operations_are_safe_and_honest",
    ),
    (
        # 第 58 轮：失败不再逐条列出 —— 失败的条目「消失」了。
        "M438 批量失败不再逐条列出（失败条目消失）",
        INDEX_HTML,
        "      const names=d.failed.map(f=>`#${f.id} ${esc(f.error||'')}`).join('；');",
        "      const names=String(d.failed.length);",
        "test_batch_operations_are_safe_and_honest",
    ),
    (
        # 第 58 轮：已消失的条目不从勾选集剔除 —— 死勾选带来假操作。
        "M439 勾选集不再剔除已消失条目（死勾选）",
        INDEX_HTML,
        "    const alive=new Set(items.map(x=>x.id));\n    [...trSel].forEach(id=>{ if(!alive.has(id))trSel.delete(id); });\n    trBatchBar();",
        "    void(items);",
        "test_batch_operations_are_safe_and_honest",
    ),
    (
        # 第 58 轮：批量彻底删除不再二次确认。
        "M440 批量彻底删除不再二次确认（不可逆操作一键完成）",
        INDEX_HTML,
        "  if(action==='purge'&&!await confirmAsync('批量彻底删除',\n    `将彻底删除选中的 ${trSel.size} 条，无法找回。确定继续？`,'彻底删除'))return;",
        "  if(false)return;",
        "test_batch_operations_are_safe_and_honest",
    ),
    (
        # 第 59 轮：重复定义尺子不再剥注释 —— 被自己的说明文字喂出假报。
        "M441 重复定义尺子不剥注释（被说明文字喂出假报）",
        DUP_DEFS,
        '    s = re.sub(r"//[^\\n]*", "", s)',
        "    pass",
        "test_mentions_in_comments_and_strings_do_not_count",
    ),
    (
        # 第 59 轮：JS 判据允许缩进 —— 函数体里的同名量被误报成重复定义。
        # 第 85 轮重指：这条守卫的样本里，被缩进的那个名字是 `const inner`，
        # 归 `decl` 判据管 —— 原先却把锚点挂在 `function` 判据上，
        # 于是「把判据改成允许缩进」根本影响不到该用例（变异没被真抓住）。
        # 锚点改到实际起作用的那一条上（判据同第 83/84 轮：锚点要指向真代码）。
        "M442 重复定义尺子允许缩进（函数体同名量误报）",
        DUP_DEFS,
        '    ("decl", re.compile(r"^(?:const|let|var)\\s+([A-Za-z_$][\\w$]*)\\s*=", re.M)),',
        '    ("decl", re.compile(r"^\\s*(?:const|let|var)\\s+([A-Za-z_$][\\w$]*)\\s*=", re.M)),',
        "test_indented_same_name_is_not_a_duplicate",
    ),
    (
        # 第 59 轮：目标读不出来却静默跳过（「读不到」被当成「没问题」）。
        "M443 重复定义尺子读不到目标却静默跳过",
        DUP_DEFS,
        '        return {}, 0, f"目标文件不存在：{path}"',
        '        return {}, 0, ""',
        "test_unreadable_target_is_reported_not_skipped",
    ),
    (
        # 第 85 轮：尺子看不见 `async function` —— 一对真实的
        # `async function trLoad`（运行追踪页 / 回收站页）就在它眼皮底下共存，
        # 后者静默覆盖前者，追踪页从此永远停在「加载中…」。
        # 判据一旦退回只认裸 `function`，这条守卫就该立刻变红。
        "M531 重复定义尺子看不见 async function（追踪页被静默覆盖）",
        DUP_DEFS,
        '    ("function", re.compile(r"^(?:async\\s+)?function\\s+([A-Za-z_$][\\w$]*)\\s*\\(", re.M)),',
        '    ("function", re.compile(r"^function\\s+([A-Za-z_$][\\w$]*)\\s*\\(", re.M)),',
        "test_async_function_duplicates_are_caught",
    ),
    (
        # 第 60 轮：快捷键弹窗又自己抄一份清单 —— 两份迟早分叉。
        "M444 快捷键弹窗又抄一份清单（两份分叉）",
        INDEX_HTML,
        '    AF_SHORTCUTS.map(([k,v])=>`<div class="item" style="justify-content:space-between"><span>${k}</span><code>${v}</code></div>`).join(\'\'),',
        '    `<div class="item"><span>全局搜索</span><code>Ctrl / Cmd + K</code></div>`,',
        "test_shortcuts_have_exactly_one_source",
    ),
    (
        # 第 60 轮：帮助页不再复用同一份清单。
        "M445 帮助页不再复用快捷键清单",
        INDEX_HTML,
        "  $('hpKeys').innerHTML=AF_SHORTCUTS.map(([k,v])=>",
        "  $('hpKeys').innerHTML=[].map(([k,v])=>",
        "test_help_page_renders_the_same_list",
    ),
    (
        # 第 60 轮：/info 又写死旧身份（第 39 轮改名漏掉的那处）。
        "M446 /info 又写死旧应用名（改名漏掉的那处复发）",
        MONITOR_API,
        '        "name": APP_NAME,',
        '        "name": "旧品牌名",',
        "test_info_endpoint_no_longer_carries_the_old_name",
    ),
    (
        # 第 60 轮：帮助页把「读不出来」显示成 0（会被读成「一个都没有」）。
        "M447 帮助页把「读不出来」显示成 0",
        INDEX_HTML,
        "    const num=v=>(v==null||v<0)?'—':String(v);",
        "    const num=v=>String(v||0);",
        "test_unreadable_numbers_are_not_shown_as_zero",
    ),
    (
        # 第 61 轮：工作台 crumb 声明「最近活动」却没有那张卡片（自己的声明对不上）。
        "M448 工作台 crumb 声明「最近活动」却没有卡片",
        INDEX_HTML,
        '<div class="card"><h3><svg class="hm-ico" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg>最近活动</h3><div class="sub">最近动过的文档 / 会话 / 生成记录（按时间倒序，最多 8 条）</div>\n  <div id="hmRecent"><div class="empty">加载中…</div></div>',
        '<div class="card" style="display:none"><h3>最近活动</h3><div class="empty">加载中…</div>',
        "test_recent_activity_card_exists",
    ),
    (
        # 第 61 轮：三类活动不再逐类兜底（一类挂掉整块空）。
        "M449 最近活动不再逐类兜底（一类挂掉整块空）",
        INDEX_HTML,
        "    get('/api/conversations?limit=8').then(v=>({ok:true,v}),e=>({ok:false,e})),",
        "    get('/api/conversations?limit=8'),",
        "test_recent_activity_is_tolerant_and_honest",
    ),
    (
        # 第 61 轮：读不出来的类别不再明说 —— 用户以为「最近就没动过会话」。
        "M450 最近活动不再明说「有类别没读出来」",
        INDEX_HTML,
        '    +(failedCount?`<div class="sub" style="margin:var(--sp-5) 0 0">有 ${failedCount} 类活动没读出来，以上只是部分。</div>`:\'\')',
        "    +''",
        "test_recent_activity_is_tolerant_and_honest",
    ),
    (
        # 第 63 轮：会话列表不再附加 meta —— 前端无法如实报数（静默截断复发）。
        "M451 会话列表不再附加 meta（静默截断复发）",
        CONVERSATION_API,
        '            "meta": {',
        '            "_disabled_meta": {',
        "test_meta_matches_the_requested_page",
    ),
    (
        # 第 63 轮：总数读不出来时退回 0 —— 被读成「一条会话都没有」。
        "M452 会话总数读不出来时退回 0（假 0）",
        CONVERSATION_API,
        "            total = None",
        "            total = 0",
        "test_meta_total_is_none_not_zero_when_unreadable",
    ),
    (
        # 第 63 轮：前端不再说明截断 —— 用户以为「就这么多」。
        "M453 会话页不再说明截断（用户以为就这么多）",
        INDEX_HTML,
        "        ? `共 ${total} 条 · 只列出前 ${list.length} 条（接口单次上限 100，请用「对话日志」按条件检索）`",
        "        ? `共 ${total} 条`",
        "test_frontend_reports_truncation",
    ),
    (
        # 第 63 轮：失败时不清旧计数 —— 留下上一次的数字（比「加载中」更能骗人）。
        "M454 会话页失败时不清旧计数（留下假数字）",
        INDEX_HTML,
        "    $('convMeta').textContent='会话列表加载失败';",
        "    void(0);",
        "test_frontend_has_three_states",
    ),
    (
        # 第 64 轮：审核页不再披露条数上限（静默截断复发）。
        "M455 审核页不再披露条数上限（静默截断复发）",
        INDEX_HTML,
        "      ? `显示 ${list.length} 条${list.length>=REVIEW_LIMIT?`（已达单次上限 ${REVIEW_LIMIT} 条，可能还有更多）`:''}`",
        "      ? `共 ${list.length} 条`",
        "test_review_page_states_its_cap",
    ),
    (
        # 第 64 轮：文件管理页只报总数 —— 用户以为表格里就是全部。
        "M456 文件管理页只报总数（表格与计数不是一回事）",
        INDEX_HTML,
        "        ? `共 ${total} 条 · 只列出前 ${fmItems.length} 条（用上方筛选缩小范围）`",
        "        ? `共 ${total} 条`",
        "test_file_manage_page_separates_total_from_listed",
    ),
    (
        # 第 64 轮：工作台裸列表按长度计数 —— limit=1 时恒为 1（假数字复发）。
        "M457 工作台裸列表按长度计数（会话数恒为 1）",
        INDEX_HTML,
        "      if(Array.isArray(v))return null;",
        "      if(Array.isArray(v))return v.length;",
        "test_bare_list_is_not_counted_by_length",
    ),
    (
        # 第 64 轮：新出现一处未登记的硬编码 limit —— 普查必须报出来。
        "M458 新出现未登记的硬编码 limit（普查漏网）",
        INDEX_HTML,
        "get('/api/feedbacks/issues?limit=100')",
        "get('/api/feedbacks/issues?limit=99')",
        "test_every_site_is_registered",
    ),
    (
        # 第 65 轮：对话页侧栏不再披露截断 —— 用户以为会话就这么多。
        "M459 对话页侧栏不再披露截断（用户以为就这么多）",
        INDEX_HTML,
        '      ? `<div class="sub" style="margin:var(--sp-5) var(--sp-2) 0;font-size:var(--fs-small)">只列出最近 ${list.length} 个会话（共 ${total} 个）',
        '      ? `<div class="sub" style="margin:var(--sp-5) var(--sp-2) 0;font-size:12px">',
        "test_sidebar_discloses_its_cap_and_gives_an_entry",
    ),
    (
        # 第 65 轮：侧栏截断时不给入口 —— 只显示不给路是死路（§8 D1/D2）。
        "M460 侧栏截断时不给入口（只显示不给路）",
        INDEX_HTML,
        # 第 163 轮：入口从 `<a href="javascript:…">` 改成 `.tlink` 按钮（跨页交互统一），
        # 变异意图不变（把入口整段删掉）——锚点同轮重指。
        "         <button class=\"tlink\" type=\"button\" onclick=\"showPage('conversations')\" style=\"margin-left:var(--sp-2)\">查看全部</button></div>`",
        "         </div>`",
        "test_sidebar_discloses_its_cap_and_gives_an_entry",
    ),
    (
        # 第 65 轮：命名常量被删、数字写回 URL —— 披露文案随即失去依据。
        "M461 侧栏条数上限被写回字面量（命名常量被删）",
        INDEX_HTML,
        "const SIDEBAR_CONV_LIMIT=50;",
        "const SIDEBAR_CONV_LIMIT=999;",
        "test_all_named_limits_exist",
    ),
    (
        # 第 66 轮：mark_no_env 不再影响判定 —— 「无环境」又变回「失败」。
        "M462 mark_no_env 不再影响判定（无环境又变回失败）",
        UI_RULER,
        "        if self.no_env_reason:\n            return VERDICT_NO_ENV",
        "        if False:\n            return VERDICT_NO_ENV",
        "test_mark_no_env_changes_verdict_and_exit",
    ),
    (
        # 第 66 轮：无环境被失败压过 —— 假失败潮训练人忽略退出码 1。
        "M463 无环境被「有失败」压过（假失败潮）",
        UI_RULER,
        "        if self.no_env_reason:\n            return VERDICT_NO_ENV\n        if self.total < self.min_checks:",
        "        if self.total < self.min_checks:",
        "test_no_env_beats_failures",
    ),
    (
        # 第 66 轮：映射表丢了「无环境」档 —— finish() 会 KeyError。
        "M464 判定档→退出码映射表丢了「无环境」档",
        UI_RULER,
        "    VERDICT_NO_ENV: EXIT_NO_ENV,",
        "",
        "test_every_verdict_has_an_exit_code",
    ),
    (
        # 第 66 轮：什么都认成「连不上」—— 真缺陷被藏进「无环境」。
        "M465 什么都认成「连不上」（真缺陷被藏起来）",
        LIST_CONTRACT,
        '    return ("connection refused" in text) or ("actively refused" in text) or ("10061" in text)',
        "    return True",
        "test_does_not_swallow_other_errors",
    ),
    (
        # 第 67 轮：未选的阶段不再记「未执行」—— 跳过即通过。
        "M466 未选阶段不再记「未执行」（跳过即通过）",
        FINAL_SWEEP,
        '    if not want("a"):\n        ruler.check(False, "A 回归全绿（pytest）", "--stages 未选：**不算通过**")',
        '    if not want("a"):\n        pass',
        "test_skipped_stage_never_claims_done",
    ),
    (
        # 第 67 轮：有真失败时也判「证据不全」—— 真缺陷被伪装成环境问题。
        "M467 真失败被伪装成「证据不全」（rc=4）",
        FINAL_SWEEP,
        '    if stage_failures:\n        print(f"结论：**还不能收尾**',
        '    if False:\n        print(f"结论：**还不能收尾**',
        "test_real_failure_beats_not_run",
    ),
    (
        # 第 67 轮：需要服务的尺子没起服务时不再标未执行 —— 「没跑」被当成「通过」。
        "M468 需要服务的尺子没起服务时不再标未执行",
        FINAL_SWEEP,
        "        if needs_server and not up:\n            skipped.append(script)",
        "        if False:\n            skipped.append(script)",
        "test_needs_server_rulers_are_skipped_without_server",
    ),
    (
        # 第 67 轮：下限又按假设写（先量后设的规矩复发）。
        "M469 收尾判据下限又按假设写（先量后设复发）",
        FINAL_SWEEP,
        "MIN_CHECKS = 5",
        "MIN_CHECKS = 6",
        "test_floor_matches_the_measured_record_count",
    ),
    (
        # 第 68 轮：回到裸的同步 try/catch —— async init 的拒绝抓不到。
        "M470 回到裸的同步 try/catch（async init 拒绝抓不到）",
        INDEX_HTML,
        "    await afRunPageInit(id,p,token);",
        "    try{p.init&&p.init();}catch(e){console.error(e);}",
        "test_the_old_sync_try_catch_is_gone",
    ),
    (
        # 第 68 轮：初始化失败不再渲染失败态（页面永远停在「加载中…」）。
        "M471 初始化失败不再渲染失败态（永远停在加载中）",
        INDEX_HTML,
        "  box.innerHTML=errBox(",
        "  box.innerHTML='';void(",
        "test_failed_init_renders_an_error_box",
    ),
    (
        # 第 68 轮：重试不复位 inited —— 重试退化成只刷新。
        "M472 重试不复位 inited（重试退化成只刷新）",
        INDEX_HTML,
        "  p.inited=false;\n  await showPage(id);",
        "  await showPage(id);",
        "test_retry_resets_inited_so_init_reruns",
    ),
    (
        # 第 68 轮：curPageId 又挪到 await 之后 —— 期间 afOnPage 认错页面。
        "M473 curPageId 挪到 await 之后（期间 afOnPage 认错页面）",
        INDEX_HTML,
        "  curPageId=id;\n  // 状态改完再同步 URL",
        "  // 状态改完再同步 URL",
        "test_cur_page_id_is_set_before_the_await",
    ),
    (
        # 第 68 轮：共享缓存不再防陈旧写入 —— 旧请求回来覆盖新数据。
        "M474 共享缓存不再防陈旧写入（旧数据覆盖新数据）",
        INDEX_HTML,
        "    if(!stillMine()){\n      console.info('[kbLoadDocs] 结果已过期（切页），丢弃本次刷新');",
        "    if(false){\n      console.info('[kbLoadDocs] 结果已过期（切页），丢弃本次刷新');",
        "test_shared_cache_uses_the_guard",
    ),
    (
        # 第 68 轮：并行化退回串行。
        "M475 帮助页并行化退回串行（耗时变两轮之和）",
        INDEX_HTML,
        "  const [abR,kbR]=await Promise.allSettled([get('/api/help/about'),get('/api/kb/status')]);",
        "  const abR={status:'fulfilled',value:await get('/api/help/about')};\n  const kbR={status:'fulfilled',value:await get('/api/kb/status')};",
        "test_uses_all_settled",
    ),
    (
        # 第 72 轮：示例配置里塞一个代码从不读取的名字。
        "M488 示例配置塞入代码不读的名字",
        ROOT / ".env.example",
        "DEEPSEEK_MODEL=deepseek-chat",
        "DEEPSEEK_MODEL=deepseek-chat\nDEEPSEEK_CODER_MODEL=deepseek-coder",
        "test_ruler_is_green",
    ),
    (
        # 第 72 轮：动态拼接识别被拆掉 —— 尺子变成误报机器。
        "M490 动态拼接识别失效（尺子变误报机器）",
        DOC_ENV_RULER,
        "        suffixes |= set(\n            re.findall(r'f\"\\s*\\{\\s*[a-z_]+\\s*\\}\\s*(_[A-Z0-9_]+)\\s*\"', text)\n        )",
        "        pass",
        "test_does_not_flag_dynamically_read_names",
    ),
    (
        # 第 75 轮：会话归属又可被请求体伪造（身份不再是唯一来源）。
        "M493 会话归属又可被请求体伪造（身份不再是唯一来源）",
        CONVERSATION_API,
        "            user_id=owner if owner is not None else request.user_id,",
        "            user_id=request.user_id,",
        "test_creating_a_conversation_ignores_a_spoofed_user_id",
    ),
    (
        # 第 75 轮：别人的会话又可被读到（归属过滤被拆掉）。
        "M494 别人的会话又可被读到（归属过滤被拆掉）",
        CONVERSATION_API,
        "        conversation = ConversationService.get_conversation(conversation_id, owner_id=_owner_id(user))",
        "        conversation = ConversationService.get_conversation(conversation_id)",
        "test_another_users_conversation_is_not_readable",
    ),
    # ---- 第 78 轮：浏览器尺子的第三态（无环境 ≠ 失败）----
    (
        # 第 78 轮：把「无环境」并回「失败」的退出码 —— 第三态又被抹掉，
        # 而两者的修法完全相反（去装浏览器 vs 去修布局）。
        "M500 「无环境」与「失败」又共用退出码（第三态被抹掉）",
        UI_RULER,
        "    VERDICT_NO_ENV: EXIT_NO_ENV,",
        "    VERDICT_NO_ENV: EXIT_FAIL,",
        "test_every_verdict_has_an_exit_code",
    ),
    (
        # 第 78 轮：裁剪尺子在浏览器栈缺失时不再声明「无环境」，直接给 1 ——
        # 「没量成」与「量到了缺陷」再次同形。
        "M501 裁剪尺子不再声明「无环境」（退回与真失败同码）",
        CLIPPED,
        "    if _PW_NO_ENV:\n        ruler.mark_no_env(_PW_NO_ENV)\n        return ruler.finish()",
        "    if _PW_NO_ENV:\n        return 1",
        "test_it_returns_no_env_without_a_browser_stack",
    ),
    (
        # 第 78 轮：把守卫写成恒假 —— 尺子照旧在导入期（或首次用浏览器时）
        # 崩成退出码 1。
        "M502 浏览器尺子的「无环境」守卫被写成恒假",
        REFLECTION_VERIFY,
        "if _PW_NO_ENV:\n    _RULER.mark_no_env(_PW_NO_ENV)\n    sys.exit(_RULER.finish())",
        "if False:\n    _RULER.mark_no_env(_PW_NO_ENV)\n    sys.exit(_RULER.finish())",
        "test_it_returns_no_env_without_a_browser_stack",
    ),
    (
        # 第 78 轮：加载器把「不可用」悄悄说成「可用」—— 理由变 None，
        # 调用方的 `if _PW_NO_ENV:` **静默失效**。
        # 「空理由」比「没有理由」更危险：它让守卫看起来在，实际不起作用。
        "M503 加载器把「没有理由」当成「有环境」（守卫静默失效）",
        UI_RULER,
        '        return None, f"浏览器栈不可用（{exc}）—— {BROWSER_STACK_HINT}"',
        "        return None, None",
        "test_it_returns_a_reason_instead_of_raising or test_it_returns_no_env_without_a_browser_stack",
    ),
    # ---- 第 79 轮：浏览器**起不来**也是无环境 ----
    (
        # 第 79 轮：`browser_stack` 的 launch 兜底不再声明「无环境」，改为把异常
        # 原样抛回去 —— 「装了 playwright 却没装 Chromium」又崩成退出码 1，
        # 与「尺子量到了缺陷」同形。
        "M504 浏览器起不来不再是「无环境」（异常原样抛回，退回退出码 1）",
        UI_RULER,
        "            self._ruler.mark_no_env(reason)",
        "            raise  # 变异：起不来不再声明「无环境」",
        "test_a_broken_browser_is_also_no_env",
    ),
    (
        # 第 79 轮：把某一把尺子的 `with browser_stack(...)` 退回裸的
        # `with sync_playwright()` —— 该尺子重新回到「起不来 → 崩成 1」。
        # 这条钉的是**接线**：漏接一把尺子，行为测试不一定恰好覆盖到它。
        "M505 某把尺子退回裸的 with sync_playwright()（漏接线）",
        REFLECTION_VERIFY,
        "with browser_stack(_RULER) as p:",
        "with sync_playwright() as p:",
        "test_it_opens_the_browser_through_the_shared_manager",
    ),
    # ---- 第 80 轮：服务**没起**也是无环境 ----
    (
        # 第 80 轮：`require_service` 探不通时不再声明「无环境」，只把异常/空判定
        # 交回去 —— 退出码退回「尺子没量」(3)，于是「没量成」与「被测对象有毛病」
        # 的那条分界线又被抹掉。
        "M506 服务没起不再是「无环境」（退回与真失败同族）",
        UI_RULER,
        '    ruler.mark_no_env(f"服务未就绪：连不上 {base}/health（{last!r}）—— {hint or SERVICE_HINT}")',
        "    pass  # 变异：服务没起不再声明「无环境」",
        "test_it_says_no_env_instead_of_one",
    ),
    (
        # 第 80 轮：把某一把尺子的 `require_service(...)` 摘掉（漏接线）——
        # 它回到「第一个请求抛 ConnectError → 退出码 1」，与真缺陷同形。
        "M507 某把尺子摘掉服务预检（漏接线）",
        MODELS_VERIFY,
        "    require_service(_RULER, BASE)",
        "    pass  # 变异：漏接服务预检",
        "test_it_says_no_env_instead_of_one",
    ),
    (
        # 第 80 轮：横向验收把这个新码又并回「有失败」那一类 ——
        # 于是「浏览器没装 / 服务没起」会被汇总成「以下脚本未通过」，
        # 使用者去查页面，而该做的是装浏览器。
        "M508 横向验收把「没量成」(4) 与「有毛病」(1) 又混成一类",
        VERIFY_ALL,
        '  if [ "$rc" -eq 4 ]; then',
        "  if false; then",
        "test_the_dispatch_separates_four_from_the_rest",
    ),
    # ---- 第 81 轮：子进程的依赖口径只有一个来源 ----
    (
        "M509 探针环境又自己拼一份本地依赖目录（换解释器即导入期崩）",
        DB_SOURCES,
        '    env["PYTHONPATH"] = child_pythonpath()',
        '    env["PYTHONPATH"] = os.pathsep.join([str(ROOT), str(ROOT / ".pylibs")])',
        "test_only_the_shared_module_owns_the_path",
    ),
    (
        "M510 final_sweep 的每个阶段子进程又自己拼一份（丢掉仓库根）",
        FINAL_SWEEP,
        '    e["PYTHONPATH"] = child_pythonpath()',
        '    e["PYTHONPATH"] = str(ROOT / ".pylibs")',
        "test_only_the_shared_module_owns_the_path",
    ),
    # 两个 shell 入口（M511/M512）：用 `AF_PY` 换了别的解释器时还 export cp313 的
    # 本地依赖目录 —— 子进程导入期崩，被记成 `db_sources(exit=1)` 的**假失败**。
    (
        "M511 横向入口用 AF_PY 换了解释器还照样 export .pylibs",
        VERIFY_ALL,
        '[ -n "${AF_PY:-}" ] || export PYTHONPATH="$AF_ROOT/.pylibs"',
        'export PYTHONPATH="$AF_ROOT/.pylibs"',
        "test_the_shell_entries_pair_it_with_the_managed_interpreter",
    ),
    (
        "M512 权限端到端入口同样漏了这一层配对",
        ROOT / "scripts/verify_permissions_e2e.sh",
        '[ -n "${AF_PY:-}" ] || export PYTHONPATH="$AF_ROOT/.pylibs"',
        'export PYTHONPATH="$AF_ROOT/.pylibs"',
        "test_the_shell_entries_pair_it_with_the_managed_interpreter",
    ),
    # ---- 第 82 轮：「先开浏览器」的那 10 把也要先做服务预检 ----
    (
        # 第 82 轮：某把「先开浏览器」的尺子漏接服务预检 —— 服务没起时 httpx 的
        # ConnectError 又崩成退出码 1（与「真的量到缺陷」同形），而修法其实相反
        # （去起服务 vs 去改页面）。这条钉的是**接线**：漏接一把，行为测试不一定
        # 恰好覆盖到它。
        "M513 先开浏览器的尺子漏接服务预检（某把）",
        ADMIN_VERIFY,
        "require_service(_RULER, BASE)",
        "pass  # 变异：漏接服务预检",
        "test_it_goes_through_the_shared_entry",
    ),
    (
        # 第 82 轮：`async` 那把漏接服务预检 —— 它原先靠 `goto` 的
        # `ERR_CONNECTION` 兜底，收口后若漏接，服务没起时会退回「崩成 1」。
        "M514 async 那把漏接服务预检（退回 goto 崩成 1）",
        ASYNC_VERIFY,
        "    require_service(ruler, BASE)",
        "    pass  # 变异：漏接服务预检",
        "test_it_says_no_env_instead_of_one",
    ),
    (
        # 第 82 轮：裁剪尺子（main() 形态）漏接服务预检。
        "M515 裁剪尺子漏接服务预检（main 形态）",
        CLIPPED,
        "    require_service(ruler, BASE)",
        "    pass  # 变异：漏接服务预检",
        "test_it_goes_through_the_shared_entry",
    ),
    (
        # 第 82 轮：登记表漏掉一把「先开浏览器」的尺子 —— 那张行为测试的参数化
        # 就**不再覆盖它**，「并集 == 磁盘」的覆盖判据反过来把它抓出来。
        "M516 登记表漏掉一把先开浏览器的尺子（覆盖判据反过来抓）",
        ROOT / "tests/test_ruler_no_env.py",
        '    "check_clipped_content.py",',
        "    # 变异：漏登记 check_clipped_content",
        "test_the_two_tables_partition_the_browser_rulers",
    ),
    (
        # 第 82 轮：`list_contract` 段又退回「退出码非 0 一律算失败」—— 它是有
        # 「无环境(4)」通路（第 66 轮）的，于是「没量成」被记成「有失败」。
        # 这是第 80 轮 `record_rc` 覆盖不到的**第二类入口**（非 `run_one`）。
        "M517 list_contract 段又把「没量成」(4) 记成「有失败」(1)",
        VERIFY_ALL,
        'record_rc "list_contract(exit=$LC_RC)" "$LC_RC"',
        '[ "$LC_RC" -eq 0 ] || FAILED+=("list_contract(exit=$LC_RC)")',
        "test_the_service_dependent_list_contract_is_not_a_plain_failure",
    ),
    # ---- 第 83 轮：页面身份（名字/副标题）只许有一个来源 ----
    # ---- 第 84 轮：顶栏身份的写入出口只许有一个（showPage / afPageError）----
    (
        # 第 85 轮：窄屏尺子的「页数地板」写回旧事实 —— 拿 33 量 41 页的站，
        # 判据会报假失败（真浏览器实测过 7 条）。
        "M524 窄屏尺子的页数地板写回旧事实（33 而非 NAV 的 38）",
        ROOT / "scripts/verify_ui_narrow.py",
        "NAV_PAGES_FLOOR = 21",
        "NAV_PAGES_FLOOR = 18",
        "test_page_count_floors_match_the_nav",
    ),
    (
        # 第 85 轮：模型尺子又把「页数」写死成整数 —— 应改问页面的 `NAV`。
        "M525 模型尺子把页数写死成整数（第二处来源）",
        MODELS_VERIFY,
        '        check(len(nav) == navc["visiblePages"],\n'
        "              f\"导航项数量与 NAV 相符（{len(nav)}/{navc['visiblePages']}）\")",
        '        check(len(nav) >= 33, f"导航项数量正常（{len(nav)}）")',
        "test_no_page_count_ruler_hardcodes_the_count",
    ),
    (
        # 第 85 轮：深链接尺子的页面清单静默缩小 —— 少掉的那几页
        # 从此**从来没被「URL 直达」量过**（「清单缩了」=「没量成」）。
        "M526 深链接尺子的页面清单静默缩小（漏量若干页）",
        ROOT / "scripts/verify_ui_deeplink.py",
        # 第 166 轮：清单按新 NAV 重排，锚点同轮重指（变异意图不变：悄悄少一页）
        '    "ppt", "pptTpl",\n',
        '    "ppt",\n',
        "test_deeplink_page_list_matches_the_nav",
    ),
    (
        # 第 85 轮：`showPage` 又把被拒页交给 afPageError 时漏掉 'denied' ——
        # 「页面在、角色看不到」被当成「页面不存在」。
        "M527 被拒页又被当成「页面不存在」（漏传 'denied'）",
        INDEX_HTML,
        "afPageError(id,'这个功能仅管理员可见。当前账号不是管理员，如需使用请联系管理员。','denied');",
        "afPageError(id,'这个功能仅管理员可见。当前账号不是管理员，如需使用请联系管理员。');",
        "test_showpage_tells_the_error_path_this_is_a_permission_denial",
    ),
    (
        # 第 85 轮：两种原因又共用同一句标题 —— 「找不到这个页面」。
        "M528 被拒页复用「找不到这个页面」的标题（原因说错）",
        INDEX_HTML,
        "    emptyBox(denied?'需要管理员权限':'找不到这个页面',",
        "    emptyBox('找不到这个页面',",
        "test_denied_does_not_reuse_the_missing_page_headline",
    ),
    (
        # 第 85 轮：被拒（**预期行为**）也打「页面未注册」错误 —— 刷屏，
        # 且让「无脚本级错误」这条判据永远红。
        "M529 被拒页也打「页面未注册」错误（把预期行为当异常）",
        INDEX_HTML,
        "  if(!denied)console.error('[showPage] 页面未注册:',id);",
        "  console.error('[showPage] 页面未注册:',id);",
        "test_denied_is_not_logged_as_an_unregistered_page",
    ),
    (
        # 第 85 轮：iq 尺子的探针又去引用**第 76 轮已删掉**的 `window.__iqPage`
        # —— 脚本红在「尺子坏了」上，读起来却像「被测对象有毛病」。
        "M530 iq 尺子探针又引用已删除的 window.__iqPage",
        ROOT / "scripts/verify_ui_iq.py",
        "() => { PAGER[IQ_PAGER_KEY].offset = 50; }",
        "() => { window.__iqPage.offset = 50; }",
        "test_window_probes_have_a_source",
    ),
    (
        # 第 85 轮：`final_sweep` 是 `verify_ui_all.sh` 之外**另一个** 4 的消费端 ——
        # 横尺段原先只判 `rc != 0`，于是「浏览器栈不可用 → 无环境(4)」被混进「真失败」，
        # 汇总报「还不能收尾」。改判：`rc == EXIT_NO_ENV` 记「未执行」。
        "M533 横尺段的「无环境(4)」又和「真失败(1)」混成一类",
        FINAL_SWEEP,
        "        if rc == EXIT_NO_ENV:\n            no_env.append(script)",
        "        if False:\n            no_env.append(script)",
        "test_a_ruler_reporting_no_env_is_not_a_failure",
    ),
    (
        # 第 85 轮：D 走查同理 —— 走查返回 4（浏览器栈不可用 / 没播种）也是「没量成」。
        "M534 走查段的「无环境(4)」又被记成「真失败(1)」",
        FINAL_SWEEP,
        "        if rc == EXIT_NO_ENV:\n            walk_no_env = True",
        "        if False:\n            walk_no_env = True",
        "test_walk_reporting_no_env_is_not_a_failure",
    ),
    (
        # 第 85 轮：变异框架原先只认「退码非 0 = 已抓住」—— 于是「一条用例都没真失败」
        # 也会被记成「已抓住」。这条把「必须有失败证据」这一判据本身的牙去掉。
        "M535 变异框架把「没看见用例失败」也当成「已抓住」",
        ROOT / "scripts" / "check_guards_mutation.py",
        '        if re.search(r"\\d+ (failed|error)", out):\n            return "caught", summary',
        '        if False:\n            return "caught", summary',
        "test_a_real_failure_counts_as_caught",
    ),
    (
        # 第 85 轮：解释器起不了 pytest 时的「没量成」(4) 必须保住 ——
        # 去掉它，全量变异会被误判成「已抓住」（正是本轮实测的假绿）。
        "M536 变异框架不再自证「解释器能起 pytest」",
        ROOT / "scripts" / "check_guards_mutation.py",
        "    ok, why = pytest_is_available()\n    if not ok:",
        "    ok, why = pytest_is_available()\n    if False:",
        "test_main_reports_no_env_when_pytest_is_unavailable",
    ),
    # ---- 第 88 轮：41 页走查接进 CI + 「起服务」收口到唯一来源 ----
    (
        # 走查的入口步骤被从 CI 里拿掉 —— 「接进 CI」就成了空话。
        "M537 CI 的 walk job 不再跑 41 页走查",
        CI_YML,
        '        AF_CHROME="$(find "$HOME/.cache/ms-playwright" -type f -name chrome -path \'*chrome-linux*\' | head -1)" \\\n'
        "        bash scripts/verify_ui_walk.sh",
        '        echo "跳过走查"',
        "test_exactly_one_job_runs_the_walk_entry",
    ),
    (
        # 不装浏览器栈 —— 走查只会报「无环境」(4)：那不是通过，是「没量成」。
        "M538 走查 job 不再装 Chromium",
        CI_YML,
        "      run: python -m playwright install --with-deps chromium",
        '      run: echo "跳过浏览器栈"',
        "test_that_job_installs_a_browser_stack",
    ),
    (
        # 走查入口不再复用唯一来源 —— CI 跑的那份与本地那份就分了家。
        "M539 走查入口不再复用 _ui_server.sh",
        WALK_SH,
        '. "$(pwd)/scripts/_ui_server.sh"',
        "SOURCE_LINE_REMOVED=1",
        "test_the_walk_entry_sources_that_library",
    ),
    (
        # verify_ui_all.sh 又手抄一份「起服务 + 等 /health」（回归样本）。
        "M540 verify_ui_all.sh 又抄一份起服务",
        VERIFY_ALL,
        '. "$(pwd)/scripts/_ui_server.sh"',
        '. "$(pwd)/scripts/_ui_server.sh"\n'
        '"$PY" -m app.main > logs/hand-copied.log 2>&1 &\n'
        'curl -s "http://127.0.0.1:8098/health"',
        "test_no_other_shell_entry_copies_it",
    ),
    (
        # CI 自己又抄一份「起服务」（回归样本）。
        "M541 CI 自己又抄一份起服务",
        CI_YML,
        "        bash scripts/verify_ui_walk.sh",
        "        bash scripts/verify_ui_walk.sh\n"
        "        python -m app.main > logs/ci.log 2>&1 &\n"
        "        curl -s http://127.0.0.1:8098/health",
        "test_ci_does_not_re_implement_starting_the_server",
    ),
    (
        # 第 88 轮：把「文件名模式」的识别收窄回**只认 `.py`** ——
        # 新守卫那句 `SCRIPTS.glob("*.sh")` 立刻变成「判不了」，
        # 上限 29 被顶爆（`test_a_regression_in_the_parser_is_caught` 会抓住）。
        # 这条守的是**解析器扩宽本身**：扩宽若被悄悄改回去，必须有人喊。
        "M542 guard_targets_exist 的 glob 识别收窄回只认 .py（*.sh 变判不了）",
        GUARD_TARGETS,
        '    if "." not in pat:\n'
        "        return False\n"
        '    ext = pat.rsplit(".", 1)[1]\n'
        "    return bool(ext) and ext.isalnum()",
        '    return pat.endswith(".py")',
        "test_the_scripts_sh_glob_is_resolved",
    ),
    (
        # 第 89 轮：门 C 不再打开严格档 —— 「地板陈旧(5)」立刻与「通过」同形，
        # 收尾判据又看不见尺子抱着旧数字（R88 实测它藏了整整一轮）。
        "M543 门 C 不再打开严格档（地板陈旧又隐身）",
        FINAL_SWEEP,
        'rc, out = run([PY, f"scripts/{script}", base] if needs_server else [PY, f"scripts/{script}"], strict_floor=True)',
        'rc, out = run([PY, f"scripts/{script}", base] if needs_server else [PY, f"scripts/{script}"], strict_floor=False)',
        "test_gate_c_runs_rulers_with_the_strict_floor_on",
    ),
    (
        # 第 89 轮：门 C 不走共享开关名、自己写一个字符串 —— 同一语义又成第二处来源。
        "M544 门 C 自己写死严格档开关名（不走 _ui_ruler.STRICT_FLOOR_ENV）",
        FINAL_SWEEP,
        'child_env[STRICT_FLOOR_ENV] = "1"',
        'child_env["AF_UI_STRICT_FLOOR"] = "1"',
        "test_the_strict_switch_name_has_one_source",
    ),
    (
        # 第 89 轮：尺子报 rc=5 时不再单列「下限陈旧」 —— 根因被混成「被测对象有毛病」。
        "M545 rc=5 不再单列「下限陈旧」（根因与有毛病同形）",
        FINAL_SWEEP,
        "        if rc == EXIT_FLOOR_STALE:",
        "        if False:",
        "test_stale_floor_is_reported_as_such",
    ),
    (
        # 第 89 轮：把尺子的字面量地板改回旧数字（7），与实测 9 脱钩。
        "M546 doc_env 尺子的字面量地板改回旧数字（7，与实测 9 脱钩）",
        DOC_ENV_RULER,
        "MIN_CHECKS = 9",
        "MIN_CHECKS = 7",
        "test_floor_equals_the_measured_record_count",
    ),
    (
        # 第 90 轮：把尺子的探针指向一个页面上不存在的 DOM id —— 「踩空」会红在
        # 「尺子坏了」上，读起来却像「被测对象有毛病」（同一缺口的第三种写法）。
        "M547 尺子的 DOM id 探针指向页面里不存在的 id（踩空=尺子坏了）",
        EVAL_RULER,
        "page.evaluate(\"() => $('evMetrics').innerText\")",
        "page.evaluate(\"() => $('evMetricsGone').innerText\")",
        "test_dom_id_probes_have_a_source",
    ),
    (
        # 第 91 轮：页面源码**自己**复述的站点规模改回旧数字（33）——它与 `NAV`
        # 实测的 41 脱钩，是第 85 轮「尺子抱旧数字」在**页面注释**上的同族缺陷。
        "M548 页面源码的站点规模注释改回旧数字（33，与 NAV 的 21 脱钩）",
        INDEX,
        "否则手机上 21 个入口只剩 21 个没有名字的图形。",
        "否则手机上 33 个入口只剩 33 个没有名字的图形。",
        "test_page_source_scale_claims_match_the_nav",
    ),
    (
        # 第 92 轮（E1）：覆盖率地板被清零 —— 门槛形同虚设（「只上传不拦截」的翻版）。
        # 第 118 轮地板随实测从 71 抬到 72、第 124 轮抬到 73，片段同轮重指（动被锚定的值 = 重指锚点）。
        "M549 覆盖率地板被清零（fail_under 73 → 0）",
        ROOT / "pyproject.toml",
        "fail_under = 73",
        "fail_under = 0",
        "test_pyproject_defines_the_floor_at_the_measured_value",
    ),
    # ---- 第 93 轮（E3 供应链安全）：密钥扫描的牙 + 披露/接线 ----
    (
        # 密钥扫描的阈值被放宽到抓不住真令牌 —— 尺子有牙变没牙。
        "M550 密钥扫描的 sk- 阈值放宽到 200 位（连 24 位样本都抓不到）",
        SECRET_SCANNER,
        '    ("OpenAI/DeepSeek 风格 sk- 令牌", r"sk-[A-Za-z0-9]{20,}", "形如 sk-… 的 API key"),',
        '    ("OpenAI/DeepSeek 风格 sk- 令牌", r"sk-[A-Za-z0-9]{200,}", "形如 sk-… 的 API key"),',
        "test_it_detects_a_planted_key",
    ),
    (
        # 披露文件里的**私密**渠道被换成无关链接 —— 「不要开公开 Issue」就成了空话。
        "M551 SECURITY.md 的私密报告渠道被换掉（只剩一句口号）",
        SECURITY_MD,
        "<https://github.com/you5948888-dev/AIHub/security/advisories/new>",
        "<https://example.com/security>",
        "test_it_names_supported_versions_and_a_private_channel",
    ),
    (
        # 依赖更新清单少了一个 ecosystem（github-actions 被换成 npm）。
        "M552 dependabot 不再覆盖 github-actions（换成 npm）",
        DEPENDABOT_YML,
        '  - package-ecosystem: "github-actions"',
        '  - package-ecosystem: "npm"',
        "test_it_covers_pip_and_github_actions",
    ),
    (
        # CI 的 security job 不再跑扫描器 —— 「接线」成了空话。
        "M553 CI 的 security job 不再跑密钥扫描",
        CI_YML,
        "    - name: 密钥扫描（被跟踪文件里没有真密钥）\n" "      run: python scripts/check_secret_scan.py",
        "    - name: 密钥扫描（被跟踪文件里没有真密钥）\n" '      run: echo "跳过密钥扫描"',
        "test_exactly_one_job_runs_the_scanner",
    ),
    # ---- 第 94 轮（E2 LLM/RAG 评测门禁）：阈值别清零 + 接线别断 ----
    (
        # 综合分地板被清零 —— 「分数掉下去要报红」就成了空话（与 M549 同病）。
        "M554 评测门禁的 golden 综合分地板被清零（0.79 → 0.0）",
        EVAL_GATE,
        "GOLDEN_OVERALL_FLOOR = 0.79",
        "GOLDEN_OVERALL_FLOOR = 0.0",
        "test_the_thresholds_are_pinned_to_the_measured_values",
    ),
    (
        # 判别力边距被清零 —— 放过「金坏同分」的坏评测器（只断言 golden 高会漏掉它）。
        "M555 评测门禁的判别力边距被清零（0.40 → 0.0）",
        EVAL_GATE,
        "DISCRIMINATION_MARGIN = 0.40",
        "DISCRIMINATION_MARGIN = 0.0",
        "test_the_thresholds_are_pinned_to_the_measured_values",
    ),
    (
        # CI 的 eval job 不再跑门禁 —— 「接线」成了空话。
        "M556 CI 的 eval job 不再跑评测门禁",
        CI_YML,
        "    - name: 评测门禁（RAG 指标阈值）\n" "      run: python scripts/check_eval_gate.py",
        "    - name: 评测门禁（RAG 指标阈值）\n" '      run: echo "跳过评测门禁"',
        "test_exactly_one_job_runs_the_gate",
    ),
    (
        # 门禁不再进 final_sweep 的横向尺子 —— 本地收尾不会跑它。
        "M557 评测门禁被移出 final_sweep.HORIZONTAL（本地收尾不跑它）",
        FINAL_SWEEP,
        "    # 第 94 轮（E2 LLM/RAG 评测门禁）：用本仓评测器跑内嵌黄金集，对分数设阈值。\n"
        '    ("check_eval_gate.py", False),\n',
        "    # 第 94 轮（E2 LLM/RAG 评测门禁）：用本仓评测器跑内嵌黄金集，对分数设阈值。\n",
        "test_the_gate_is_registered_as_a_horizontal_ruler",
    ),
    (
        # 子集过滤失效 —— `--only` 静默变成「跑全量」（依旧全绿，没有东西会说话）。
        # 注意 `old` 必须是**多行**：单行写法会与「本变异目录里那份字面量」撞车，
        # 于是锚点在文件里出现两次、唯一性不成立（R81 记过的坑）。
        "M558 `--only` 子集过滤失效（静默退化成全量）",
        MUTATION_HARNESS,
        "    if not only:\n"
        "        return list(mutations)\n"
        "    return [m for m in mutations if any(m[0].startswith(p) for p in only)]",
        "    if not only:\n" "        return list(mutations)\n" "    return list(mutations)",
        "test_only_prefix_selects_exactly_those_mutations",
    ),
    (
        # `final_sweep` 不再把 `--mutations` 透传给变异框架 —— 开关成了空话。
        # **第 95 轮**：门 B 改成按批跑后，这条锚点改指 `mutation_batches()` 的
        # 返回值 —— 把它换成「全量 6 批」，子集模式就不再带 `--only M554…`。
        "M559 final_sweep 不再把 --mutations 透传成 --only",
        FINAL_SWEEP,
        "        batches, full = mutation_batches(mut_only)",
        "        batches, full = list(MUTATION_BATCHES), True",
        "test_it_passes_the_subset_to_the_harness",
    ),
    # ----------------------------------------------------------------------
    # 第 95 轮（E4 可观测性上探）：trace → OTLP 导出（M560–M567 守的判据见
    # tests/test_otlp_export.py；每个 `old` 都写成能唯一定位的形式）。
    # ----------------------------------------------------------------------
    (
        # traceId 截断到 12 位 —— 不再是 OTLP 规定的 32-hex，Jaeger/Collector 读不了。
        "M560 OTLP traceId 不再截成 32 位 hex（退化成 12 位）",
        OTLP_MODULE,
        '    return hashlib.sha256((text or "trace").encode("utf-8")).hexdigest()[:32]',
        '    return hashlib.sha256((text or "trace").encode("utf-8")).hexdigest()[:12]',
        "test_trace_ids_are_32_lowercase_hex",
    ),
    (
        # 12-hex 的 span_id 不再左补零到 16-hex —— spanId 长度不合规，且父子链的 id 对不上。
        "M561 OTLP spanId 不再补齐到 16 位 hex",
        OTLP_MODULE,
        '    if _otlp_is_hex(text, 12):\n        return "0" * 4 + text.lower()',
        "    if _otlp_is_hex(text, 12):\n        return text.lower()",
        "test_span_ids_are_16_lowercase_hex_and_unique",
    ),
    (
        # 丢掉 parentSpanId —— 分层 trace 塌成平铺，父子链断掉。
        "M562 OTLP 不再写 parentSpanId（父子链断掉）",
        OTLP_MODULE,
        '        parent = span.get("parent_id")\n'
        "        if parent:\n"
        '            record["parentSpanId"] = span_ids.get(parent) or _otlp_span_id(parent)',
        '        parent = span.get("parent_id")\n' "        if parent:\n" "            pass",
        "test_child_parent_span_links_to_the_parent",
    ),
    (
        # 未配置 collector 时改为抛错 —— 把「没配」这个 no-op 说成「失败」。
        "M563 未配置 OTLP endpoint 时改为抛错（no-op 变报错）",
        OTLP_MODULE,
        "    if not target:\n"
        '        return {"exported": False, "reason": NO_ENDPOINT_REASON, "span_count": span_count}',
        "    if not target:\n" '        raise RuntimeError("未配置 OTLP endpoint")',
        "test_export_without_endpoint_is_a_noop_not_an_error",
    ),
    (
        # 只读导出路由被改坏 —— 导出能力没了入口。
        "M564 OTLP 只读导出路由的路径被改坏",
        RUNTIME_API,
        # 第 122 轮重指：这个处理器没有 await，已改成同步 def（走线程池）。
        # 第 138 轮重指：路由挂了管理员门，锚点跟着带上 dependencies 片段。
        # 第 140 轮重指：这条改成「按归属过滤」（W90），门不再是它的形状；
        # 锚点跟着回到**路径本身**——它守的是「导出能力有没有入口」，与权限无关。
        '@router.get("/runs/{run_id}/trace/otlp")\ndef get_run_trace_otlp(\n',
        '@router.get("/runs/{run_id}/trace/otlp_disabled")\ndef get_run_trace_otlp(\n',
        "test_the_otlp_route_is_registered_in_runtime_api",
    ),
    (
        # 尺子被移出 final_sweep 的横向常驻 —— 本地收尾不会跑它。
        "M565 OTLP 尺子被移出 final_sweep.HORIZONTAL（本地收尾不跑它）",
        FINAL_SWEEP,
        "    # 第 95 轮（E4 可观测性上探）：trace → OTLP/JSON 结构合规（含未配置 collector 时的 no-op）。\n"
        '    ("check_otlp_export.py", False),\n',
        "    # 第 95 轮（E4 可观测性上探）：trace → OTLP/JSON 结构合规（含未配置 collector 时的 no-op）。\n",
        "test_the_ruler_is_registered_as_a_horizontal_ruler",
    ),
    (
        # CI 的 otlp job 不再跑尺子 —— 「接线」成了空话。
        "M566 CI 的 otlp job 不再跑 OTLP 尺子",
        CI_YML,
        "    - name: OTLP 导出（结构合规 + 未配置 collector 时不报错）\n"
        "      run: python scripts/check_otlp_export.py",
        "    - name: OTLP 导出（结构合规 + 未配置 collector 时不报错）\n" '      run: echo "跳过 OTLP 导出"',
        "test_exactly_one_job_runs_the_otlp_ruler",
    ),
    (
        # 校验器恒返回 [] —— 「合规」判据形同虚设，坏载荷也能过。
        "M567 OTLP 校验器 validate_otlp 恒返回空（坏载荷也判合规）",
        OTLP_MODULE,
        "                problems.extend(_otlp_span_problems(span))\n    return problems",
        "                problems.extend(_otlp_span_problems(span))\n    return []",
        "test_it_flags_a_short_trace_id",
    ),
    # ----------------------------------------------------------------------
    # 第 95 轮：门 B 分片编排（单进程长跑在本机三次失败后的修法）。
    # ----------------------------------------------------------------------
    (
        # 全量退化成只跑第一批 —— 后 5 批的绿凭空出现，覆盖校验也会因为
        # 条数对不上而失败（但这一条先被「必须按 N 批跑」的断言抓住）。
        "M568 门 B 全量退化成只跑第一批",
        FINAL_SWEEP,
        "    if mut_only:\n        return [mut_only], False\n    return list(MUTATION_BATCHES), True",
        "    if mut_only:\n        return [mut_only], False\n    return [MUTATION_BATCHES[0]], True",
        "test_full_run_is_split_into_batches",
    ),
    (
        # 覆盖校验被掏空 —— 某批少跑也照样报绿，「分片的绿 ≠ 全量的绿」失效。
        "M569 门 B 不再校验各批实跑条数之和（覆盖不全也报绿）",
        FINAL_SWEEP,
        #: **第 100 轮**：覆盖校验不再是 `if full and rc == 0 and …` ——
        #: 失败提前 break 时也要算覆盖（否则「只跑了 1/6 批」无人说话），
        #: 故它并进了 `if / elif` 两分支。锚点跟着新代码重新指向，不是删掉。
        "        elif full and (anchor_total <= 0 or ran_total != anchor_total):",
        "        elif False:",
        "test_partial_coverage_is_a_failure",
    ),
    # ----------------------------------------------------------------------
    # 第 96 轮（F7 数据集实验）：配对比较与合成测试集。
    # ----------------------------------------------------------------------
    (
        # 没有共同指标时静默返回空结果 —— 「没测出来」被当成「打平」，
        # 用户会以为两个版本一样好。
        "M570 配对比较：无共同指标时不报错，返回空结果",
        EXPERIMENTS_MODULE,
        '    if not metric_pairs:\n        raise ValueError("两份 run 没有共同的逐样本指标，无法比较")',
        '    if not metric_pairs:\n        return {"metrics": {}, "winner": "tie"}',
        "test_no_common_metric_raises",
    ),
    (
        # 胜负判定反转 —— 回归对比会把「变差」报成「变好」，这是最危险的假绿。
        "M571 配对比较：A 胜判成 B 胜",
        EXPERIMENTS_MODULE,
        '        if wins_a > wins_b:\n            winner = "a"\n        elif wins_b > wins_a:\n            winner = "b"',
        '        if wins_a > wins_b:\n            winner = "b"\n        elif wins_b > wins_a:\n            winner = "a"',
        "test_a_wins_all_samples",
    ),
    (
        # 合成少派生一条 —— 测试集缩水，回归对比的覆盖面被悄悄削掉。
        "M572 合成测试集：每条种子少派生一个变体",
        EXPERIMENTS_MODULE,
        "        for variant_index in range(variants):",
        "        for variant_index in range(max(1, variants - 1)):",
        "test_deterministic_and_longer_than_seed",
    ),
    # ----------------------------------------------------------------------
    # 第 96 轮（F8 工作流版本）：快照去噪、版本自增、列表轻量。
    # ----------------------------------------------------------------------
    (
        # 定义没变也新增版本 —— 画布多点几次保存，历史就被同内容快照堆满，
        # 真正的改动反而找不到了。
        "M573 工作流保存：定义没变也新增版本",
        WORKFLOW_API,
        "            if force_new_version or not _same_definition(row.definition_json, payload):",
        "            if True:",
        "test_unchanged_update_adds_no_version",
    ),
    (
        # 版本号不自增 —— 新旧快照撞同一个版本号，历史被后写的覆盖。
        "M574 工作流保存：版本号不自增",
        WORKFLOW_API,
        "                row.version = (row.version or 1) + 1  # 每次保存递增，便于追溯改动",
        "                row.version = (row.version or 1)",
        "test_update_adds_version_and_keeps_old",
    ),
    (
        # 列表把整份 definition 一起返回 —— 几十版历史变一次大下载，
        # 「看一眼改过什么」变成拖慢页面的操作。
        "M575 版本列表把 definition 一起返回",
        WORKFLOW_API,
        '                        "version": r.version,\n                        "name": r.name,',
        '                        "version": r.version,\n                        "definition": parse_json(r.definition_json),\n                        "name": r.name,',
        "test_list_does_not_return_definition",
    ),
    # ----------------------------------------------------------------------
    # 第 97 轮（收尾判据的默认地址）：端口只有一个来源 = config.yaml 的 server.port。
    # ----------------------------------------------------------------------
    (
        # 默认 base 又写死一个数字 —— 与 config.yaml 漂移，默认跑法连不上自己起的
        # 那台服务，整轮被记成「未执行」（这正是第 97 轮修掉的病）。
        "M576 默认 base 端口写死 8098（与配置漂移）",
        FINAL_SWEEP,
        '    port = int(get_config("server.port", 8090))',
        "    port = 8098",
        "test_default_base_reads_the_config_port",
    ),
    (
        # 显式 `--base` 被吞掉 —— 用户指定的地址不生效，收尾量的是另一台服务。
        # **第 100 轮**：参数读取收口到 `option_value()`，旧锚点的目标片段已不存在，
        # 重新指向新代码（`--base` 的解析结果直接决定 base）。
        "M577 门 C 忽略显式 --base（仍用默认地址）",
        FINAL_SWEEP,
        '        base = option_value(argv, "--base") or default_base()',
        "        base = default_base()",
        "test_explicit_base_overrides_the_default",
    ),
    # ----------------------------------------------------------------------
    # 第 98 轮（收尾判据的证据留存）：门 B 某批非 0 时，子进程的诊断必须打出来。
    # ----------------------------------------------------------------------
    (
        # 诊断又丢掉 —— 汇总只剩一行 rc=N，「没量成」的原因（第 95 轮：解释器
        # 是存在但已损坏的托管 Python）只能靠人肉重跑一遍才看得见。
        "M578 门 B 失败时丢掉子进程的诊断输出",
        FINAL_SWEEP,
        '                print("  失败原因（子进程输出）：")\n'
        '                print("\\n".join("    " + ln.strip() for ln in reason))',
        "                pass  # 变异：子进程的诊断不再打出",
        "test_no_env_reason_is_reported",
    ),
    # ----------------------------------------------------------------------
    # 第 99 轮（存活 / 就绪分离）：依赖不通时 /ready 必须回 503，且探针免鉴权。
    # ----------------------------------------------------------------------
    (
        # 就绪探针退化成「永远 200」—— 与改动前的 /health 同形：数据库挂了
        # 编排系统照样派流量，用户看到 500 而不是 503。
        "M579 就绪探针依赖不通也回 200",
        MONITOR_API,
        "        status_code=200 if ready else 503,",
        "        status_code=200,",
        "test_ready_is_503_when_the_database_is_down",
    ),
    (
        # 就绪判定不看依赖（恒 True）—— 检查跑完却不用结果，等于没检查。
        "M580 就绪判定恒为 True（不看依赖结果）",
        MONITOR_API,
        "    checks = _dependency_checks()\n"
        '    ready = all(v == "healthy" for v in checks.values())\n'
        "    return JSONResponse(",
        "    checks = _dependency_checks()\n" "    ready = True\n" "    return JSONResponse(",
        "test_ready_is_503_when_the_cache_is_down",
    ),
    (
        # 探针掉出免鉴权白名单 —— 编排系统拿到 401，健康实例被判成不健康。
        "M581 就绪探针掉出免鉴权白名单",
        AUTH_MW,
        '    "/health",\n    "/ready",\n    "/metrics",',
        '    "/health",\n    "/metrics",',
        "test_ready_is_in_the_public_paths",
    ),
    # ----------------------------------------------------------------------
    # 第 100 轮（收尾判据的参数口径与汇总如实）：
    # 「给了却给坏的参数」不许静默换成另一种跑法；门 B 失败时不许谎报「全抓住」。
    # ----------------------------------------------------------------------
    (
        # `--stages` 放末尾时又静默回落成全量 —— 想缩范围却跑了整整一轮，
        # 而且汇总里不会有任何提示（第 100 轮实测的原始缺口）。
        "M582 --stages 缺值时静默回落成全量",
        FINAL_SWEEP,
        '        if i + 1 >= len(argv) or argv[i + 1].startswith("--"):\n'
        '            raise OptionError(f"{name} 后面没有值 —— 不许把它当成默认全量")',
        '        if i + 1 >= len(argv) or argv[i + 1].startswith("--"):\n' "            return None",
        "test_stages_without_a_value_is_an_error",
    ),
    (
        # 未知阶段被静默忽略 —— 用户以为选了某阶段，实际没选，汇总照常给结论。
        "M583 未知阶段被静默忽略（--stages=ae 里的 e 消失）",
        FINAL_SWEEP,
        '    bad = sorted(set(value) - set("abcd"))\n    if bad:',
        '    bad = sorted(set(value) - set("abcd"))\n    if False:',
        "test_unknown_stage_is_an_error",
    ),
    (
        # 失败断言仍写「全抓住（分 N 批）」—— 汇总对一条失败说谎，
        # 读的人会以为变异那一关只是「没跑完」而不是「有问题」。
        "M584 门 B 失败时汇总仍写「全抓住（分 N 批）」",
        FINAL_SWEEP,
        '                b_label = f"B 变异检验未通过（已跑 {batches_run}/{len(batches)} 批，" f"共 {ran_total} 条）"',
        '                b_label = f"B 变异检验全抓住（分 {len(batches)} 批，共 {ran_total} 条）"',
        "test_failure_label_says_how_many_batches_ran",
    ),
    (
        # 失败提前 break 时不再报「未跑完」—— 「只跑了 1/6 批」在汇总里看不见。
        "M585 门 B 失败提前 break 时不报「未跑完几批」",
        FINAL_SWEEP,
        "        if full and batches_run < len(batches):",
        "        if False and full and batches_run < len(batches):",
        "test_failure_label_says_how_many_batches_ran",
    ),
    (
        # 第 101 轮：SQLite 连接池跨线程复用（本项目按线程各建 Session，写请求由
        # 线程池执行）。改成 True 后 ThreadPoolExecutor 里写入会抛 ProgrammingError：
        # 实测 32 次并发写入只落 22 行。HTTP 层的 TestClient 并发抓不到它（全 200），
        # 判据必须直接走 DatabaseFactory。
        "M586 SQLite check_same_thread 改回默认（跨线程并发写入丢失）",
        DATABASE_PY,
        'connect_args={"check_same_thread": False},',
        'connect_args={"check_same_thread": True},',
        "test_concurrent_writes_are_not_lost",
    ),
    (
        # 第 102 轮：启动不再执行迁移。旧的 create_tables 也能建表，所以
        # 「表存在」抓不到它；判据必须是「启动后有没有 alembic_version」。
        "M587 应用启动不再执行数据库迁移",
        MAIN_PY,
        "        upgrade_database(database_url)",
        "        pass",
        "test_app_startup_runs_migrations",
    ),
    (
        # 第 102 轮：旧库（有表、无版本表）不被接管。直接 upgrade 会撞
        # 「table users already exists」——旧数据一行都升不上去。
        "M588 旧库不再自动接管（直接 upgrade 撞已存在的表）",
        MIGRATIONS_PY,
        "        tables = set(inspect(engine).get_table_names())\n"
        "        if _VERSION_TABLE in tables:\n"
        "            return False",
        "        tables = set(inspect(engine).get_table_names())\n" "        if True:\n" "            return False",
        "test_legacy_database_is_adopted_without_data_loss",
    ),
    (
        # H4：恢复后不比对关键表内容哈希。行数相同但某行被改（或恢复成空值）
        # 会被判成「恢复成功」——正是备份演练最该抓的那类假绿。
        "M589 恢复后不比对关键表内容哈希",
        BACKUP_DRILL,
        '            problems.append(f"关键表 {table} 内容哈希不同（行数相同也可能被改过）")',
        "            pass",
        "test_same_row_count_but_changed_content_is_detected",
    ),
    (
        # H4：仓库内的备份路径不再检查是否被忽略。备份含用户数据，
        # 未被忽略就可能被 git add 提交——这条守卫必须真的会拒绝。
        "M590 不再拦截「仓库内且未被忽略」的备份路径",
        BACKUP_DRILL,
        "    if proc.returncode != 0:\n"
        '        raise DrillError(f"备份落在仓库内且未被忽略：{rel.as_posix()}（备份可能被提交）")',
        "    if False:\n" '        raise DrillError(f"备份落在仓库内且未被忽略：{rel.as_posix()}（备份可能被提交）")',
        "test_backup_guard_accepts_outside_repo_and_rejects_tracked_location",
    ),
    (
        # H3：限流键退回「所有用户同一个键」。原先取 JWT 前 13 字符，
        # 头部完全相同 → 全站共用一个桶，压测里 SSE 被同桶额度打成 429。
        "M591 限流键不再区分用户（全站共用一个桶）",
        RATE_LIMIT_MW,
        '            identity = user.get("user_id") or user.get("username")\n'
        "            if identity is not None:\n"
        '                return f"user:{identity}"',
        '            identity = "shared"\n'
        "            if identity is not None:\n"
        '                return f"user:{identity}"',
        "test_different_users_do_not_share_a_bucket",
    ),
    (
        # H3：登录端点改回 async def —— bcrypt 回到事件循环，所有请求排队。
        # 第 193 轮：登录签名多了 `http_request: Request`（记地址与 UA），锚点跟着重指。
        "M592 登录端点改回 async def（bcrypt 阻塞事件循环）",
        AUTH_API,
        "def login(request: LoginRequest, http_request: Request):",
        "async def login(request: LoginRequest, http_request: Request):",
        "test_password_endpoints_are_sync_functions",
    ),
    (
        # H3：P95 退化成「取最大值」——档位表的 P95 全是 P100，判据失真。
        "M593 百分位退化成恒取最大值",
        CONCURRENCY_DRILL,
        "    return ordered[rank]",
        "    return ordered[-1]",
        "test_percentile_uses_nearest_rank",
    ),
    (
        # H3：场景权重失效（全部落到最后一个场景），压测不再覆盖登录/列表/RAG/SSE。
        "M594 场景权重失效（请求全落到最后一个场景）",
        CONCURRENCY_DRILL,
        "        for name, weight, _write in SCENARIOS:\n" "            running += weight",
        "        for name, weight, _write in SCENARIOS:\n" "            running += 0.0",
        "test_scenario_jobs_are_deterministic_and_weighted",
    ),
    (
        # H3：向量地址不再钉在本地假上游 → `.env` 的真实服务混进容量数据。
        "M595 向量地址不再钉在本地假上游",
        CONCURRENCY_DRILL,
        '        "EMBEDDING_URL": f"http://127.0.0.1:{upstream_port}",',
        '        "EMBEDDING_URL": "",',
        "test_build_app_env_pins_every_upstream_to_the_local_fake",
    ),
    (
        # H3：SSE 不显式关连接 → HTTP/1.1 客户端读不到流结束，压测挂死。
        "M596 假上游 SSE 不再显式关连接",
        CONCURRENCY_DRILL,
        '            self.send_header("Connection", "close")\n' "            self.close_connection = True",
        "            pass",
        "test_fake_upstream_stream_frames_and_closes",
    ),
    (
        # H3：错误率把「成功」当失败统计，容量判据方向反转。
        "M597 错误率统计反了（成功当失败）",
        CONCURRENCY_DRILL,
        "        return sum(1 for s in self.samples if not s.ok)",
        "        return sum(1 for s in self.samples if s.ok)",
        "test_summarize_level_reports_percentiles_and_failures_by_scenario",
    ),
    # ----------------------------------------------------------------------
    # 第 108–110 轮（H5/H7/H8/H9/H10/H12）：覆盖率补测与各工具的守卫。
    # ----------------------------------------------------------------------
    # —— 第 115 轮删掉的三条 H5 锚点（目标模块是「界面有、链路没有」的死码）——
    # M610 日志统计把同一批日志加载两遍（app/monitoring/log_analyzer.py）
    # M611 上下文截断不再按 token 口径保留短文本（app/retrieval/context_compression.py）
    # M612 对话导出忽略 user_id 过滤（app/utils/exporter.py）
    # M612 那条要留个话：**它守的是越权导出**，而这份导出器从来没有入口。
    # 「导出对话」这件事在生产里是**前端做的**：``templates/index.html:2738``
    # 的 ``exportConv()`` 把已加载的消息拼成 Markdown 落盘、``:3127`` 的
    # ``convExportCsv()`` 导出「屏幕上这一份」列表；服务端没有 /api/conversations/*/export。
    # 所以这条锚点守的 user_id 过滤**没有对应的服务端链路**，删掉它不丢任何真实防护
    # （前端的 CSV 由 M411 BOM / M412 转义 / M422「当前页」三条钉着，一条没动）。
    (
        # H10：交付包不再拒绝命中密钥的文件 —— 密钥随 zip 一起交付。
        "M613 交付包不再拒绝命中密钥的文件（密钥进入交付物）",
        BUILD_HANDOVER,
        "        if _scan(path, data):\n"
        '            rejected.append(str(path.relative_to(root)).replace("\\\\", "/"))\n'
        "            continue",
        "        if False:\n"
        '            rejected.append(str(path.relative_to(root)).replace("\\\\", "/"))\n'
        "            continue",
        "test_document_with_a_token_is_refused",
    ),
    (
        # H12：所有历史命中都被当成「已登记」—— 新泄露永远报不出来。
        "M614 历史密钥扫描把所有命中都当成已知（新泄露静默放行）",
        HISTORY_SECRETS,
        '                "known": (norm, fingerprint, rule) in known_keys,',
        '                "known": True,',
        "test_audit_separates_new_from_registered_exposure",
    ),
    (
        # H7：生成式变异不再按 (行, 列) 定位 —— 同值节点被一起改，存活无法归因。
        "M615 生成式变异不再单点定位（同值节点被批量改写）",
        MUTATION_LAB,
        '                if isinstance(n, kind) and getattr(n, "lineno", None) == line and getattr(n, "col_offset", None) == col:',
        "                if isinstance(n, kind):",
        "test_each_mutant_compiles_and_changes_only_its_own_operator",
    ),
    (
        # H9：门 B 的分片清单少一批 —— CI 分片之和不再覆盖全部锚点。
        "M616 门 B 分片清单漏掉最后一批（覆盖校验失去意义）",
        FINAL_SWEEP,
        'MUTATION_BATCHES = ("M1", "M2", "M3", "M4", "M5", "M6,M7,M8,M9")',
        'MUTATION_BATCHES = ("M1", "M2", "M3", "M4", "M5")',
        "test_ci_shard_list_matches_the_single_source",
    ),
    (
        # H8：前端取值链守卫退化成「全放行」—— 删掉页面 id 也不会报。
        "M617 前端取值链守卫不再检查 id 来源（全放行）",
        FRONTEND_VALUE_CHAIN,
        "        if dom_id not in ids and not any(dom_id.startswith(p) for p in prefixes)",
        "        if False",
        "test_unknown_id_is_reported_with_line",
    ),
    # —— 第 115 轮删掉的两条 H5 锚点（同上，目标模块是死码）——
    # M618 语义缓存阈值从 >= 改成 >（app/core/semantic_cache.py）
    # M619 输入长度校验边界改成严格小于（app/core/security.py）
    # 这两条守的边界值曾经是真的缺陷（第 108 轮实测），但模块本身没有任何入口：
    # 生产缓存是 app/core/cache.py（MemoryCache/RedisCache，M621–M624 还钉着），
    # 输入长度校验在 app/services 与 app/api 各自有一份带分支的实现。
    (
        # H6：依赖审计不再排除安装器 pip —— 宿主工具链版本噪音被当成应用漏洞。
        "M620 依赖审计不再排除安装器 pip（工具链噪音混入应用基线）",
        DEPENDENCY_AUDIT,
        'AUDIT_EXCLUDED = {"pip"}',
        "AUDIT_EXCLUDED = set()",
        "test_self_check_passes_and_excludes_installer_pip",
    ),
    # ---- 第 111 轮（H7 存活裁决）：补测把「没守到」变成「守到」 ----
    (
        # H7：MemoryCache 不再检查过期 —— 过期条目会被当成有效值返回。
        "M621 内存缓存不再检查过期时间",
        ROOT / "app" / "core" / "cache.py",
        '        if item["expires_at"] and time.time() > item["expires_at"]:',
        "        if False:",
        "test_ttl_one_sets_a_real_expiry",
    ),
    (
        # H7：容量上限失效 —— 缓存无限增长，最旧条目永不驱逐。
        "M622 内存缓存容量上限不再驱逐",
        ROOT / "app" / "core" / "cache.py",
        "        if len(self._cache) >= self._max_size:",
        "        if False:",
        "test_max_size_evicts_oldest",
    ),
    (
        # H7：RedisCache 不再初始化 logger —— 初始化成功也抛 AttributeError，
        # 工厂静默降级回内存（修复前就是这个缺陷）。
        "M623 Redis 缓存不再初始化 logger",
        ROOT / "app" / "core" / "cache.py",
        '        self.logger = get_logger("cache.redis")',
        "        self.logger = None",
        "test_init_pings_and_decodes",
    ),
    (
        # H7：配了 Redis 也不用 —— 工厂永远返回内存缓存。
        "M624 缓存工厂忽略 Redis 配置",
        ROOT / "app" / "core" / "cache.py",
        "                return RedisCache(redis_url)",
        "                return MemoryCache(config.get(\"max_size\", 1000))",
        "test_redis_configured_is_used",
    ),
    # —— 第 115 轮删掉的六条 H7 锚点（M625–M630，目标模块是死码，无对应实现可重指）——
    # M625 工作流引擎缺失 ID 不再返回错误 → app/workflows/engine.py（第二套引擎）。
    #      在用的那套是 app/workflows/langgraph_engine.py，它的锚点（M12x 一族，
    #      目标 WORKFLOW_ENGINE）一条没动，删这条不丢覆盖。
    # M626/M627/M628 调度循环跳过取消 / 检查到期 / 复用单例 → app/scheduler。
    #      这个定时调度器**从来没有入口**（W15）：生产的工作流执行由 app/api/workflow_api.py
    #      触发，没有「按 cron 自己跑」这条链路。所以不是「把守卫挪走」，
    #      而是「守卫的是一条不存在的路」。要做定时任务得先立需求再重新接线，
    #      届时锚点跟着新实现一起写。
    # M629/M630 去重边界 <=1 / 相关性长度权重 → app/retrieval/context_compression.py。
    #      那份简版在 W21 删除；``advanced_retriever`` 的同名压缩器也在第 118 轮
    #      W28 删除（生产只走 HybridRetriever.search）。两条锚点随实现一并撤走。
    # ---- 第 112 轮：文件分析细节走查（显式 null / 假空状态 / 软删除措辞） ----
    (
        # 「（不归业务）」被当成「没改」—— 选了、提示保存成功，实际没生效。
        "M631 更新文件时显式 null 不再清空业务",
        ROOT / "app" / "services" / "analysis_service.py",
        "                provided = business_id is not None if business_id_provided is None else business_id_provided\n"
        "                if provided:",
        "                provided = False\n"
        "                if provided:",
        "test_update_file_can_clear_business_with_explicit_null",
    ),
    (
        # 接口不把「字段是否出现过」传下去 —— 服务端永远无法区分 null 与缺省。
        "M632 更新文件接口不再传递字段是否显式给出",
        ROOT / "app" / "api" / "analysis_api.py",
        '            business_id_provided="business_id" in payload.model_fields_set,',
        "            business_id_provided=False,",
        "test_update_file_can_clear_business_with_explicit_null",
    ),
    (
        # 取知识库列表失败被吞掉 —— 界面谎称「当前没有可用知识库」。
        "M633 知识库列表加载失败伪装成空列表",
        INDEX,
        "  catch(e){\n"
        "    // 取列表失败不等于「一个库都没有」——按空列表渲染会让用户去建重复的库。\n"
        "    toast('知识库列表加载失败：'+(e.message||'未知错误'),'err');\n"
        "    return;\n"
        "  }",
        "  catch(e){}",
        "test_kb_list_failure_is_not_rendered_as_empty",
    ),
    (
        # 软删除被说成「不可恢复」—— 用户以为删掉就找不回来了。
        "M634 文件删除措辞回到「不可恢复」",
        INDEX,
        "  if(!await confirmAsync('移入回收站','将该文件记录移入回收站？可在回收站恢复；"
        "已入知识库的文档不会被删除。','移入回收站'))return;",
        "  if(!await confirmAsync('删除文件','删除该文件记录？不可恢复。','删除'))return;",
        "test_file_delete_copy_matches_soft_delete",
    ),
    (
        # 已选文件的原名不再整行匹配 ——「a,b.pdf」被逗号拆成两份登记。
        "M635 登记文件时按逗号拆开已选文件名",
        INDEX,
        "    if(pickedNames.includes(s)){ names.push(s); return; }",
        "    if(false){ names.push(s); return; }",
        "test_register_keeps_picked_names_with_commas",
    ),
    (
        # 上传成功、关联失败被报成「入库失败」—— 文档其实已经在知识库里。
        "M636 上传成功后关联失败不再单独报出",
        INDEX,
        "  }catch(e){\n    if(docId){",
        "  }catch(e){\n    if(false){",
        "test_partial_upload_is_not_reported_as_total_failure",
    ),
    (
        # 没有原文件路径时不再说明入库内容只是占位 —— 用户以为送进去的是全文。
        "M637 无原文件路径时不再提示占位内容",
        INDEX,
        "  const noPath=f.file_path?'':'<div class=\"sub\" style=\"margin-top:var(--sp-5)\">"
        "这份文件只登记了名称与大小（没有原文件路径），入库内容是占位说明；"
        "需要全文请到「知识库」页上传原文件。</div>';",
        "  const noPath='';",
        "test_placeholder_notice_when_file_has_no_path",
    ),
    (
        # 批量移动无法清空业务 —— 下拉里的「（不归业务）」被当成非法数字。
        "M638 批量移动无法把文件移出业务",
        INDEX,
        "  const target=biz==='__none__'?null:parseInt(biz,10);",
        "  const target=parseInt(biz,10);",
        "test_batch_move_can_unassign_business",
    ),
    # ---- 第 113 轮：历史密钥审计的「夹具放行」必须窄到单个指纹 ----
    (
        # 放行退化成「这个指纹一律放过」= 事实上按路径/规则放行，
        # 同一路径日后混进真密钥就再也报不出来。
        "M639 夹具放行不再比对指纹",
        HISTORY_SECRETS,
        '                    "fixture": (norm, fingerprint, rule) in fixture_keys,',
        '                    "fixture": True,',
        "test_a_different_hit_at_the_same_path_is_still_new",
    ),
    (
        # 放行范围不查路径 —— 生产代码路径也能被登记成「测试夹具」。
        "M640 夹具放行不再限制在 tests/ 与 scripts/",
        HISTORY_SECRETS,
        "        if not path.startswith(_FIXTURE_PATH_PREFIXES):",
        "        if False:",
        "test_self_check_rejects_a_fixture_on_a_production_path",
    ),
    # ---- 第 113 轮：文档旧名字扫描改成「扫出来的清单」 ----
    (
        # 不再排除历史材料 —— 归档/迭代记录里的 44 处旧写法会被当成现行缺陷，
        # 反过来也说明「排除项」真的在起作用（不是写了个恒真的过滤器）。
        "M641 旧名字扫描不再排除历史归档与迭代记录",
        ROOT / "tests" / "test_doc_env_contract.py",
        'if "archive" not in p.parts and not p.name.startswith("迭代记录")',
        "if True",
        "test_no_stale_names_in_operational_docs",
    ),
    # ---- 第 114 轮（W11）：三把尺子的判据本身 + 按尺子裁定后写下的派发分支 ----
    # 这一族的特别之处：**被守的东西包括尺子脚本自己**。
    # 尺子的口径一旦退化（词匹配顶掉 import 边、展示顶掉消费），
    # 本轮所有「未读 0 / 无分支 25 / 再导出 27」的读数就全部失去凭据，
    # 而四道门照样能绿 —— 所以每条都必须有锚点。
    (
        # concat 分支没了 → 声明面与分支面再次脱节（W2 的原形态），
        # 而「拼接不调模型」这条行为只能靠测试兜住。
        "M642 汇总派发里 concat 分支被摘掉",
        RUNNER,
        '    if aggregate == "concat":',
        "    if False:",
        "test_concat_does_not_call_model",
    ),
    (
        # 运行器不再校验协作模式 → 库里存了个没有分支的值，运行时静默走到别的路径。
        "M643 运行器不再拒绝无分支的协作模式",
        RUNNER,
        "        if mode not in COLLAB_MODES:",
        "        if False:",
        "test_runner_rejects_unimplemented_value",
    ),
    (
        # 写库前的白名单校验失效 → 界面能存下任意字符串，读的一侧才崩（第 114 轮的 W2 病灶）。
        "M644 创建/更新智能体不再校验派发取值",
        AGENT_API,
        "    if payload.collaboration_mode not in COLLAB_MODES:",
        "    if False:",
        "test_multi_agent_new_options",
    ),
    (
        # options.strategy 不再传进检索链路 = 接口收下不读（第 114 轮 A 尺子的判据本体）。
        "M646 RAG 的策略旋钮没传进检索链路",
        RAG_CHAT_API,
        "        query, options.top_k, kb_id, fusion=fusion, strategy=strategy, model=model,",
        '        query, options.top_k, kb_id, fusion=fusion, strategy="none", model=model,',
        "test_rag_request_accepts_model_and_kb",
    ),
    (
        # 取值校验器放行未知策略 → 下拉里多一个选项、链路里少一段实现，正是被裁掉的那族。
        "M647 RAGOptions 不再校验策略取值",
        RAG_CHAT_API,
        "        if value not in RETRIEVAL_STRATEGIES:",
        "        if False:",
        "test_options_accept_declared_strategies_only",
    ),
    (
        # B 尺子：把 `.items()` 这种「读出来展示」重新算成消费 → W2 的形态再次隐身。
        "M648 枚举尺子把展示型迭代算成消费",
        RULER_ENUM_BRANCH,
        '                if isinstance(f, ast.Attribute) and f.attr in ("get", "pop", "setdefault"):',
        '                if isinstance(f, ast.Attribute) and f.attr in ("items",):',
        "test_self_check_clean",
    ),
    (
        # C 尺子：包 __init__ 的相对 import 锚点退回「去掉最后一段」→
        # app/runtime/strategies 四个在用的模块又被误报成死码（第 114 轮实测踩过）。
        "M649 未接线尺子的包锚点退回模块锚点",
        RULER_UNWIRED_MODULES,
        "    anchor = parts if is_pkg else parts[:-1]",
        "    anchor = parts[:-1]",
        "test_self_check_clean",
    ),
    (
        # C 尺子：判据从 import 边退回全文词匹配 → 同名洗白复发，app.agents.task 又看不见。
        "M650 未接线尺子退回全文词匹配口径",
        RULER_UNWIRED_MODULES,
        "            if _symbol_users(mod_files, name, symbols, refs, dead, flagged):\n"
        "                continue",
        "            if _uses_symbol(py, symbols):\n"
        "                continue",
        "test_self_check_clean or test_C_reexport_registry_matches_detection",
    ),
    (
        # A 尺子：不追嵌套模型 → `options.top_k` 这类「藏在子模型里的旋钮」再次隐身（W10）。
        "M651 字段尺子不再追嵌套模型",
        RULER_FIELD_CONSUMPTION,
        '        return _model_ref(self.field_ann.get((model, field), ""), self.fields)',
        "        return None",
        "test_self_check_clean",
    ),
    # ---- 第 114 轮 W1：工具市场的装卸语义 ----
    # 这一族的原形态是「接口一律返回 success，变的只是没人读的内存位」。
    # 所以锚点必须钉在**被写的那个真源**与**下游读取它的那行**上，
    # 而不是钉在接口返回值上——返回值一直是对的。
    (
        # 「已安装」退回写死 True → 已停用的自定义工具又在市场里显示已安装。
        "M652 市场的 installed 不再读库里的 enabled",
        TOOLS_API,
        '                "installed": bool(row.get("enabled")),',
        '                "installed": True,',
        "test_installed_flag_is_the_db_enabled_flag",
    ),
    (
        # 不再区分「目录里有、库里没有」→ 卸载内置工具静默 404，
        # 用户看到的是一条查无此工具，而不是「内置工具没有卸载这回事，去哪儿停用」。
        "M653 卸载内置工具不再给出「内置」这条明确拒绝",
        TOOLS_API,
        "                if get_marketplace().has_tool(stripped):",
        "                if False:",
        "test_uninstalling_a_builtin_tool_is_refused_with_directions",
    ),
    (
        # 目录判定恒真 → 一个根本不存在的 tool_id 也被说成「内置工具」（400 顶掉 404）。
        "M654 has_tool 恒真，查无此工具被误报成内置",
        MARKETPLACE_PY,
        "        return tool_id in self.marketplace_tools",
        "        return True",
        "test_unknown_tool_id_is_not_reported_as_builtin",
    ),
    (
        # 运行器不再按 enabled 过滤 → 「卸载」彻底失去下游效果（W1 的原病灶）。
        "M655 运行器不再按 enabled 过滤自定义工具",
        CUSTOM_TOOL_PY,
        "            query = session.query(CustomTool).filter(CustomTool.enabled == 1)",
        "            query = session.query(CustomTool)",
        "test_uninstall_actually_removes_the_tool_from_runtime",
    ),
    (
        # 前端门控消失 → 内置工具又出现「卸载」按钮，点了必然失败却不知道为何。
        # 断言必须绑在**按钮那一支**上：徽标那一支的同名条件还在，
        # 只查「有没有 t.uninstallable?」会放过这个变异（第 114 轮实测到）。
        # 第 138 轮：按钮那一支同时要求管理员（装卸接口是管理接口），锚点跟着改。
        "M656 市场卡片不再按 uninstallable 分流按钮与徽标",
        INDEX,
        "${t.uninstallable&&afIsAdmin()?(t.installed?",
        "${t.uninstallable?(t.installed?",
        "test_ui_gates_the_uninstall_button_on_uninstallable",
    ),
    # ---- 第 114 轮 W24：测试之间的数据库单例串味 ----
    (
        # 判据从「不一致才关」退化成恒关 → 同模块共享的库被关掉，
        # 后续用例在自己完全无辜的位置上报错（关得太狠也是一种串味）。
        "M657 陈旧库判定不再比较 URL，一致时也关",
        CONFTEST,
        "    if current == wanted:",
        "    if False:",
        "test_a_matching_factory_is_left_alone",
    ),
    (
        # 反方向：恒不关 → 上一个模块的临时库照样挂着，跨模块串味复发，
        # 症状还是那条「账号查不到 → 401」。
        "M658 陈旧库判定变成恒不关，串味复发",
        CONFTEST,
        "    if current == wanted:",
        "    if True:",
        "test_a_factory_pointing_elsewhere_is_closed",
    ),
    (
        # 未初始化的工厂也会被取到 `_engine.url` → 崩溃被吞掉，
        # 于是这道兜底在真正需要它的时候本身先坏了。
        "M659 陈旧库判定不再跳过未初始化的工厂",
        CONFTEST,
        "    if not DatabaseFactory._initialized or engine is None:",
        "    if False:",
        "test_an_uninitialized_factory_is_not_touched",
    ),
    (
        # 普查目录白名单被改窄（或整条判定写死）→ `(ROOT / "app").rglob("*.py")`
        # 这类守卫里的磁盘普查再次被判成「判不了」，症状是 MAX_UNRESOLVED 被顶爆。
        # 「判不了」变多 = 本仓最老的那个病，所以解析器自己也要有锚点。
        "M660 普查白名单不再认识 app/ 目录",
        ROOT / "scripts" / "check_guard_targets_exist.py",
        "            if base in _SCANNED_DIRS:",
        "            if False:",
        "test_the_app_rglob_sweep_is_resolved or test_the_floor_matches_the_number_of_records",
    ),
    # ---- 第 114 轮 W4 / W7：删掉的死旋钮、接上的自检 ----
    (
        # 把旋钮加回签名（原缺陷的**准确形状**：参数收下、没人传、也没人读）。
        # 加回来还顺手带来一个更坏的后果：`get_memory_manager()` 不带参数
        # 落在 "None_None"，等于给进程级运行时挂一个跨用户记忆桶。
        "M661 默认运行时又挂回 use_memory 死旋钮",
        ROOT / "app" / "runtime" / "agent.py",
        '    strategy: str = "react",\n'
        "    config: Optional[RuntimeConfig] = None,\n"
        "    checkpoint_store: Optional[CheckpointStore] = None,\n"
        ") -> AgentRuntime:",
        '    strategy: str = "react",\n'
        "    config: Optional[RuntimeConfig] = None,\n"
        "    checkpoint_store: Optional[CheckpointStore] = None,\n"
        "    use_memory: bool = False,\n"
        ") -> AgentRuntime:",
        "test_use_memory_parameter_is_gone",
    ),
    (
        # 自检接线被摘掉（`if not True:` = 永远不会调用）→ 「有检查、没人跑」复发。
        # 这条必须由**行为**测试守住：静态查字符串会因为注释里提到函数名而误判。
        "M662 启动不再跑自检",
        ROOT / "app" / "main.py",
        "        if not check_startup():",
        "        if not True:",
        "test_the_check_actually_runs_on_startup",
    ),
    (
        # 收尾脚本的用法文档写着「--stages 逗号分隔」，实现却按单字符校验：
        # 分隔符一被吃掉，`--stages=b,c` 直接报「未知阶段 ,」并退 2 ——
        # 这是本轮缺陷家族（声明了但链路不消费）在**自己工具**上的形状。
        "M663 --stages 的分隔符不再被剥掉（文档承诺的写法失效）",
        ROOT / "scripts" / "final_sweep.py",
        "    for sep in _STAGE_SEPARATORS:",
        "    for sep in ():",
        "test_comma_separated_stages_is_honored",
    ),
    # ---- 第 115 轮：C 尺子两类假阳性（判据把**在用**模块报成死码 → 照删就删坏界面）----
    (
        # 导出面退回「只认 def/class 与 __all__」→ 小写单例 circuit_manager/redis_manager/db_manager
        # 再次隐身，enterprise 那三条活模块漂回登记项。
        "M664 导出面不再认小写模块级单例",
        ROOT / "scripts" / "check_unwired_modules.py",
        "            elif not target.startswith(\"_\"):",
        "            elif False:",
        "test_C_exported_surface_includes_lowercase_singletons",
    ),
    (
        # 父包「函数体内调用」这条判据被摘掉 → skills/loader、skills/safe_math 漂回死码登记。
        "M665 父包函数体内的调用不再算使用",
        ROOT / "scripts" / "check_unwired_modules.py",
        "        if isinstance(top, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):",
        "        if False:",
        "test_C_does_not_flag_modules_the_app_actually_uses",
    ),
    (
        # 反方向：判据过宽（模块级转手改名也算使用）→ 真正的再导出闸子被洗白，
        # 登记表与实际集合对不上。两条方向各钉一条，理由同 M657/M658。
        # **第 115 轮门 B 实测**：这条原先指向 `test_C_reexport_registry_matches_detection`
        # 时**存活**（1 passed）—— 那条查的是「登记表 == 现场检出集合」，而现场登记表
        # 本轮被删空了（`REEXPORT_UNWIRED` 21→0），改成「什么都在用」之后现场照样是空集，
        # 两边相等 → 变异**等价**、观察不到。改指真正逐字判这段行为的
        # `test_C_package_internal_use_separates_call_from_handover`（它直接喂
        # `app/agents/__init__.py` 的再导出形态，不依赖登记表里有没有条目）。
        # 教训同 R87 ②：**守卫查错了对象** —— 锚点必须钉在判据本身，不是钉在现场数据上。
        "M666 再导出转手改名被当成使用（判据过宽，死码洗白）",
        ROOT / "scripts" / "check_unwired_modules.py",
        "    return used & symbols",
        "    return set(symbols)",
        "test_C_package_internal_use_separates_call_from_handover",
    ),
    # ---- 第 115 轮 W22：审计埋点（枚举收缩后，每条取值都必须真的有人写）----
    # 每条的变异都是**整段摘掉这次埋点**：删一行参数（比如只去掉 username）
    # 不会被任何用例察觉，那是造一条「注定抓住」的假变异。
    (
        # 密码错误这条安全事件又回到「只 raise、不留痕」。
        # 第 193 轮：留痕多了 ip_address / user_agent 两行，锚点跟着重指。
        "M667 登录失败不再写审计",
        AUTH_API,
        "            log_audit(\n"
        "                AuditAction.USER_LOGIN,\n"
        "                user_id=request.username,\n"
        "                level=AuditLevel.WARNING,\n"
        '                status="error",\n'
        '                details={"reason": "用户名或密码错误"},\n'
        "                ip_address=client_ip,\n"
        "                user_agent=user_agent,\n"
        "            )\n",
        "",
        "test_a_failed_login_is_audited_as_a_failure",
    ),
    (
        # 登录成功不留痕 → 审计面板里「谁在什么时候进来过」又变成空表。
        # 第 193 轮：留痕多了 ip_address / user_agent 两行，锚点跟着重指。
        "M668 登录成功不再写审计",
        AUTH_API,
        "        log_audit(\n"
        "            AuditAction.USER_LOGIN,\n"
        "            user_id=str(user.id),\n"
        '            details={"username": request.username, "is_admin": bool(user.is_admin)},\n'
        "            ip_address=client_ip,\n"
        "            user_agent=user_agent,\n"
        "        )\n",
        "",
        "test_a_successful_login_leaves_one_entry",
    ),
    (
        # 注册重名不留痕（探测用户名的行为查不出来）。
        "M669 注册重名不再写审计",
        AUTH_API,
        "            log_audit(\n"
        "                AuditAction.USER_REGISTER,\n"
        "                user_id=request.username,\n"
        "                level=AuditLevel.WARNING,\n"
        '                status="error",\n'
        '                details={"reason": "用户名已存在"},\n'
        "            )\n",
        "",
        "test_a_duplicate_registration_is_audited",
    ),
    (
        # 删对话不留痕：用户的东西少了一份却查无此事。
        # ``return`` 那一行留在锚点里，是为了让这段文本在本文件唯一
        # （except 分支里还有一条同形的 CONVERSATION_DELETE 埋点）。
        "M670 删除对话不再写审计",
        CONVERSATION_API,
        "        log_audit(\n"
        "            AuditAction.CONVERSATION_DELETE,\n"
        '            user_id=str(_owner_id(user) or "anonymous"),\n'
        '            resource_type="conversation",\n'
        "            resource_id=str(conversation_id),\n"
        "        )\n"
        '        return {"status": "success", "message": "对话已删除"}',
        '        return {"status": "success", "message": "对话已删除"}',
        "test_deleting_a_conversation_leaves_the_resource_id",
    ),
    (
        # 「谁删了谁」是这类审计的全部意义：整段摘掉后目标账号也不再留痕。
        "M671 删除用户不再写审计",
        USER_API,
        "            log_audit(\n"
        "                AuditAction.USER_DELETE,\n"
        '                user_id=str(actor.get("user_id") or "anonymous"),\n'
        "                level=AuditLevel.WARNING,\n"
        '                resource_type="user",\n'
        "                resource_id=str(user_id),\n"
        "                details={\n"
        '                    "target_username": username,\n'
        '                    "actor_username": actor.get("username"),\n'
        "                },\n"
        "            )\n",
        "",
        "test_the_actor_is_recorded_when_a_user_is_deleted",
    ),
    (
        # 枚举又长回一条没有生产者的取值 → 界面重新多出一个永远为空的筛选值。
        "M672 审计枚举又加回一条没有生产者的取值",
        ROOT / "app" / "enterprise" / "audit.py",
        "    USER_UPDATE = \"user.update\"\n",
        "    USER_LOGOUT = \"user.logout\"\n    USER_UPDATE = \"user.update\"\n",
        "test_the_enumeration_is_exactly_the_produced_set",
    ),
    (
        # 第 121 轮 W25：审计页改说「落库、重启仍在、保留上限、写失败降级」后，
        # 这条锚点跟着重指 —— 去掉「重启」就又把持久化说没了。
        "M673 审计页不再交代记录在重启后仍在",
        INDEX,
        "<b>重启之后记录仍在</b>",
        "<b>记录仍在</b>",
        "test_it_says_the_log_is_persisted_with_a_retention_cap",
    ),
    (
        # 第 115 轮 W26：注册表里的检索工具把命中的正文与来源交给大模型，
        # 整段摘掉后它就只能拿到空串 —— 空串会被模型当成「没有这段」而自己编。
        "M674 检索命中不再回传给模型",
        ROOT / "app" / "tools" / "builtin" / "legacy.py",
        "        parts = []\n"
        "        for i, hit in enumerate(hits or [], 1):\n"
        '            text = (hit.get("content") or hit.get("text") or "").strip()\n'
        "            if not text:\n"
        "                continue\n"
        '            source = hit.get("source") or "未知来源"\n'
        '            parts.append(f"[{i}] 来源：{source}\\n{text}")\n'
        "        if not parts:\n"
        "            # 空手而回必须说空手：返回空串会让大模型以为「没有这段」而不是「没检索到」，\n"
        "            # 前者它会自己编，后者它会告诉用户没资料。\n"
        '            return f"知识库中没有检索到与「{query}」相关的内容（检索方式：{mode}）"\n'
        '        return f"（检索方式：{mode}，{len(parts)} 条）\\n\\n" + "\\n\\n".join(parts)\n',
        '        return ""\n',
        "test_recalled_chunks_come_back_with_their_source",
    ),
    (
        # 空召回不再如实说明 → 又回到「拿空串糊弄模型」的老问题。
        "M675 空召回不再如实说明",
        ROOT / "app" / "tools" / "builtin" / "legacy.py",
        "        if not parts:\n"
        "            # 空手而回必须说空手：返回空串会让大模型以为「没有这段」而不是「没检索到」，\n"
        "            # 前者它会自己编，后者它会告诉用户没资料。\n"
        '            return f"知识库中没有检索到与「{query}」相关的内容（检索方式：{mode}）"\n',
        "",
        "test_an_empty_recall_is_reported_as_empty",
    ),
    (
        # 请求参数收下不读（W10 同一形态，只是这次在工具侧）：写死 6 条。
        "M676 检索不再按请求的 top_k 执行",
        ROOT / "app" / "tools" / "builtin" / "legacy.py",
        '            top_k = max(1, min(int(kwargs.get("top_k") or 6), 30))\n',
        "            top_k = 6\n",
        "test_the_requested_top_k_and_kb_reach_the_retriever",
    ),
    (
        # 同上：kb_id 不再传给检索，指定知识库的请求被静默改成默认库。
        "M677 检索不再按请求的知识库执行",
        ROOT / "app" / "tools" / "builtin" / "legacy.py",
        "            hits, mode = retrieve_with_mode(query, top_k, kb_id)\n",
        "            hits, mode = retrieve_with_mode(query, top_k)\n",
        "test_the_requested_top_k_and_kb_reach_the_retriever",
    ),
    (
        # 空 query 不再拒绝 → 拿空串去跑一次检索，还返回「没有检索到」，
        # 看起来像「资料里没有」，实际是根本没给词。
        "M678 空 query 不再拒绝",
        ROOT / "app" / "tools" / "builtin" / "legacy.py",
        "        if not query:\n"
        '            return "检索失败: query 不能为空"\n',
        "",
        "test_a_blank_query_is_refused_before_any_search",
    ),
    # ---- 第 115 轮：文档引用尺子（门 C 第 20 把）自身的判据 ----
    # 这把尺子量的是「文档说的路径存不存在」，它自己不参与导入图/请求/枚举，
    # 前 19 把尺子一把都看不见它。所以它退化的唯一凭据就是下面这几条锚点：
    # 每一条都是**整段行为移除**，改完只有对应的守卫测试会响。
    (
        # 豁免窗口放大到全文 → 整份文档只要出现一个「删」字，所有失配统统放过（判据名存实亡）。
        "M679 文档尺子的删除说明豁免扩到全文",
        RULER_DOC_REFERENCES,
        "    for j in range(max(0, idx - 1), min(len(lines), idx + 2)):",
        "    for j in range(0, len(lines)):",
        "test_the_exemption_window_cannot_be_abuse_wide",
    ),
    (
        # 豁免标记清空 → 反过来「该放的没放」：正常交代「已删除」的文档被误判成失配，
        # 逼作者把说明写进路径那一行，最终把尺子当噪音关掉。
        "M680 文档尺子不再承认删除说明",
        RULER_DOC_REFERENCES,
        'EXEMPT_MARKS = ("删", "~~", "不再", "历史", "原名", "曾", "已随", "改名为", "改名", "废弃")',
        "EXEMPT_MARKS = ()",
        "test_a_deletion_note_exempts_the_reference",
    ),
    (
        # 行号判据恒真 → 越界/倒序行号全部隐身（文档指着第 999999 行也报绿）。
        "M681 文档尺子的行号越界判据恒真",
        RULER_DOC_REFERENCES,
        "                fits = any(t >= n1 and (n2 is None or (n1 <= n2 <= t)) for t in totals)",
        "                fits = True",
        "test_an_out_of_range_line_number_is_caught or test_a_reversed_line_range_is_caught",
    ),
    (
        # 摘掉短名索引 → `main.py` 这类省略目录的写法又全被判成失配（第 115 轮实测一次误报 400+）。
        "M682 文档尺子不再按文件名解析省略目录的简写",
        RULER_DOC_REFERENCES,
        "                    cands = [root / r for r in name_index.get(seg, [])]",
        "                    cands = []",
        "test_bare_filename_resolves_against_the_repo",
    ),
    (
        # 历史快照白名单失效 → 证据留痕（CHANGELOG、审计、迭代记录）被当成当前态文档猛改。
        # 这条只能靠自检发现：现场读数里那些文件本来就不在了。
        "M683 文档尺子不再豁免历史快照",
        RULER_DOC_REFERENCES,
        "                if seg in PLACE_ALLOW or rel_doc in HISTORY_ALLOW:",
        "                if seg in PLACE_ALLOW:",
        "test_the_shipped_self_check_passes",
    ),
    (
        # 三条尾部否定之一（方法调用）摘掉 → `resp.json()` 被读成文件引用。
        "M684 文档尺子把方法调用读成文件引用",
        RULER_DOC_REFERENCES,
        '    r"(?![\\w])(?!\\.\\w)(?![\\w.]*\\()"',
        '    r"(?![\\w])(?!\\.\\w)"',
        "test_method_call_is_not_a_file or test_the_shipped_self_check_passes",
    ),
    (
        # 回顾里的 `*` 摘掉 → `*_api.py` 这类通配写法被切成文件名。
        "M685 文档尺子把通配写法读成文件引用",
        RULER_DOC_REFERENCES,
        '    r"(?<![\\w./*-])"',
        '    r"(?<![\\w.-])"',
        "test_glob_pattern_is_not_a_file or test_the_shipped_self_check_passes",
    ),
    (
        # 目录引用那一整支摘掉 → 回到第 115 轮的盲区：删完整包后架构文档的模块表还挂着它，
        # 而只判文件的尺子一条也报不出来。
        "M686 文档尺子不再判目录引用",
        RULER_DOC_REFERENCES,
        '                if m.group(1).endswith("/") and seg.split("/", 1)[0] in ROOT_DIRS:',
        "                if False:",
        "test_a_missing_directory_is_caught",
    ),
    (
        # 目录存在判据恒真 → 任何不存在的目录都算「还在」（放行所有）。
        "M687 文档尺子对目录引用一律放行",
        RULER_DOC_REFERENCES,
        "                    if (root / seg).is_dir() or seg in RUNTIME_CREATED_DIRS or _exempt(lines, i):",
        "                    if True:",
        "test_a_missing_directory_is_caught",
    ),
    (
        # 「运行时按需 mkdir」这张放行表失效 → `data/checkpoints/` 这类正常写法被误判成失配。
        # 表本身还要被 `test_every_runtime_dir_allowance_is_backed_by_code` 逐条核代码事实。
        "M688 文档尺子不再承认运行时按需创建的目录",
        RULER_DOC_REFERENCES,
        "                    if (root / seg).is_dir() or seg in RUNTIME_CREATED_DIRS or _exempt(lines, i):",
        "                    if (root / seg).is_dir() or _exempt(lines, i):",
        "test_a_runtime_created_directory_is_allowed",
    ),
    (
        # 第 115 轮门 A 实测：新尺子在代码里**抄了一份本地依赖目录名**（`".pylibs"`），
        # 被 `test_only_the_shared_module_owns_the_path` 当场判负 —— 依赖口径只能有
        # `_ui_ruler.PYLIBS` 一个来源。改成 `PYLIBS.name` 之后，这条锚点钉住
        # 「依赖目录仍然不进 basename 索引」：删掉它，撞名的第三方文件会把
        # 「项目里没有」洗白成「文件存在」（`test_the_local_dependency_tree_is_never_indexed`）。
        "M689 文档尺子的 basename 索引吃进本地依赖目录",
        RULER_DOC_REFERENCES,
        'INDEX_SKIP = {".git", "__pycache__", PYLIBS.name, "node_modules", ".venv", "venv",',
        'INDEX_SKIP = {".git", "__pycache__", "node_modules", ".venv", "venv",',
        "test_the_local_dependency_tree_is_never_indexed",
    ),
    # ---- 第 115 轮门 B 收尾：失败原因点名（判「哪条锚点没牙」却不给编号 = 只能人肉复跑）----
    (
        "M690 门 B 不再点名存活的锚点，只给子进程输出尾部",
        FINAL_SWEEP,
        '                    reason = [ln for ln in lines if "✗" in ln or "SETUP-FAIL" in ln]',
        "                    reason = []",
        "test_a_surviving_mutation_is_named_by_id"
        " or test_a_not_measured_row_is_named_by_id",
    ),
    (
        # 反方向：尾部兜底被摘掉 —— 遇到没有点名词的真失败时，收尾**一条证据都不留**。
        # （原先这条锚点写成「点名判据挤掉兜底」，`-k` 选中兜底那条测试却 1 passed：
        # 那个变异的可观察后果在**点名**那条测试上，不在这里。两条方向各钉一条才对。）
        "M691 门 B 把尾部兜底摘掉（无点名词的真失败不留证据）",
        FINAL_SWEEP,
        "                if not reason:\n                    reason = lines[-6:]",
        "                pass",
        "test_the_tail_fallback_survives_when_nothing_is_named",
    ),
    # ---- 第 116 轮：符号级死码尺子（门 C 第 21 把）的判据本身 + 它抓出的那处链路缺陷 ----
    # 这把尺子的每条判据都是「改宽一点就少报一片」的形态：本轮 62 条读数能不能被复证，
    # 全靠下面这些锚点——把判据退回「按词判」「按 import 判」，只有它们会响。
    (
        # 判据 3 的反面：``from x import Ghost`` 这一行是**转手**，不是消费。
        # 退回「文件里有 import 就算有人用」，任何死类都能被父包一行再导出洗白
        # （第 115 轮 M666 那条口径的符号级续集，也是本轮立尺的起因）。
        "M692 符号尺子把「有 import」当成消费",
        RULER_UNWIRED_SYMBOLS,
        '    if last not in idx["bare"]:\n        return False',
        '    if last not in idx["bare"]:\n        return bool(idx["imports"])',
        "test_an_import_alone_is_not_a_use",
    ),
    (
        # 判据 3 的另一面：``__all__ = ['Ghost']`` 里那个字符串也是名单，不是调用点。
        # 摘掉 skip，再导出清单会把死符号洗白。
        "M693 符号尺子把 __all__ 清单算成使用",
        RULER_UNWIRED_SYMBOLS,
        "            skip |= {id(c) for c in ast.walk(n.value)\n"
        "                     if isinstance(c, ast.Constant) and isinstance(c.value, str)}",
        "            skip |= set()",
        "test_all_listing_is_not_a_use",
    ),
    (
        # 判据 4：``import x as _y`` 后调 ``_y()`` 要能折回原名。
        # 不折回 = 「带别名的真消费者」被误判成零消费（本轮取证当场撞到的假阳性：
        # ``app/api/auth_api.py`` 的 ``auth_status as _status``）。
        "M694 符号尺子不把带别名的导入折回原名",
        RULER_UNWIRED_SYMBOLS,
        "            for a in child.names:\n                if a.asname:\n"
        "                    aliases[a.asname] = a.name\n",
        "            for a in child.names:\n                if a.asname:\n"
        "                    aliases[a.asname] = a.asname\n",
        "test_an_aliased_import_folds_back_to_the_original_name",
    ),
    (
        # 判据 6：协议方法豁免**成对生效**（名字在协议表里 且 所在类继承自中间件基类）。
        # 只按名字豁免 = 任何自造的 ``dispatch`` 都免检。
        "M695 符号尺子只按方法名豁免协议方法",
        RULER_UNWIRED_SYMBOLS,
        "    return bool(cls is not None\n"
        "                and last in PROTOCOL_METHODS\n"
        "                and _base_names(cls) & MIDDLEWARE_BASES)",
        "    return bool(cls is not None and last in PROTOCOL_METHODS)",
        "test_protocol_method_needs_both_the_name_and_the_base",
    ),
    (
        # 判据 5：``self.x()`` 指的是**本类**那份 x，不能替别的模块的同名符号背书
        # （除非这个文件确实从那个模块导入了它）。
        "M696 符号尺子让 self./cls. 跨文件洗白同名符号",
        RULER_UNWIRED_SYMBOLS,
        '    if last in idx["own"] and from_f:',
        '    if last in idx["own"]:',
        "test_self_attribute_does_not_launder_across_files",
    ),
    (
        # 判据 5 的另一半：本文件自己绑定了同名符号时，那次裸调用要能被否掉。
        # （``app/rag/indexing.py`` 里自己有一份 ``clean_text``，它不该替
        #  ``app/utils/helpers.py`` 那份死函数当消费者。）
        "M697 符号尺子不再用本文件的同名定义否决裸调用",
        RULER_UNWIRED_SYMBOLS,
        '    if last not in idx["defines"]:',
        "    if True:",
        "test_a_local_definition_vetoes_a_bare_use",
    ),
    (
        # 反方向判据：**别人**的接收者（``db_manager.health_check()``）即使与本文件
        # 的同名路由撞车也照样算消费者。摘掉它，中间件/单例的调用点会全被否掉，
        # 尺子就会「报出一大片死码」——一把误报成山的尺子等于没有尺子。
        "M698 符号尺子不再承认外部接收者",
        RULER_UNWIRED_SYMBOLS,
        '    if last in idx["foreign"]:\n        return True',
        '    if last in idx["foreign"]:\n        return False',
        "test_foreign_receiver_counts_even_when_this_file_defines_the_same_name",
    ),
    (
        # 判据 2 的 fixpoint 之一：只调用自己的函数不是消费者（否则递归函数全免检）。
        # 这一条**只放开自循环**：`caller != key` 让「调用者得先活着」对自已失效，
        # 别的死调用者仍然挡得住 —— 于是它与下一条方向分开、各钉一条。
        "M699 符号尺子把「自己调自己」当成消费者",
        RULER_UNWIRED_SYMBOLS,
        "                if caller not in live:",
        "                if caller != key:",
        "test_a_self_recursive_definition_is_not_its_own_consumer",
    ),
    (
        # fixpoint 的另一半：**调用者自己也得活着**，死码调死码不产生消费。
        # 整条摘掉后 ``dead_root``/``dead_leaf`` 互相救活（本轮实测：原先那半项
        # ``caller == key`` 是恒不成立的多余项，删掉它读数一点不动 —— 等价变异，
        # 已把它换成能真正观察到的这两个方向）。
        "M700 符号尺子让死调用者救活被调用者",
        RULER_UNWIRED_SYMBOLS,
        "                if caller not in live:",
        "                if False:",
        "test_a_dead_caller_does_not_rescue_its_callee",
    ),
    (
        # 判据 7：模块体（``APP = make(lifespan=lifespan)`` 这类装配语句）是**恒活**调用者。
        # 摘掉这条，``lifespan``、路由注册语句引用的定义会全被误杀（立尺当场就撞过）。
        "M701 符号尺子不再把模块体当恒活调用者",
        RULER_UNWIRED_SYMBOLS,
        "        live.add(module_key)",
        "        pass",
        "test_the_module_body_is_an_always_live_caller",
    ),
    (
        # 判据 6：豁免表只放「有外部派发者」的词。``classmethod``/``staticmethod``/
        # ``dataclass`` 是**绑定形式**不是派发者——放回表里，
        # ``Message.from_json`` 就是这么混过判定的（本轮收紧的一刀）。
        "M702 符号尺子把绑定形式放回框架豁免表",
        RULER_UNWIRED_SYMBOLS,
        '    "property", "setter", "deleter", "overload",',
        '    "classmethod", "property", "setter", "deleter", "overload",',
        "test_binding_forms_are_not_dispatchers",
    ),
    (
        # 判据 8 的反面：本文件 import 过同名**业务**基类时，那行 ``except`` 是合法的，
        # 不许报。摘掉 bound 核对，7 处假阳性会把真问题淹掉（本轮实测）。
        "M703 不可达 except 判据不看本文件的同名绑定",
        RULER_UNWIRED_SYMBOLS,
        "                    and h.type.id not in bound:",
        "                    and True:",
        "test_business_base_exception_imported_is_not_reported",
    ),
    (
        # 判据 8 正面：builtin ``BaseException``/``Exception`` 抢在后面 handler 之前
        # = 后面的分支永远走不到。摘掉这条判据，W41/W44 那一族 7 处缺陷重新隐身。
        "M704 不可达 except 判据整体摘掉",
        RULER_UNWIRED_SYMBOLS,
        '            if isinstance(h.type, ast.Name) and h.type.id in {"BaseException", "Exception"} \\',
        "            if isinstance(h.type, ast.Name) and False \\",
        "test_builtin_base_exception_shadows_the_next_handler",
    ),
    (
        # 「可达」只有一个出处（第 114 轮立的规矩）：本尺子复用 C 尺子的常量对象。
        # 抄第二份数字，改一边、另一边静默腐烂 —— 两条 ``is`` 判据当场挡住。
        "M705 符号尺子把可达模块数抄成第二份",
        RULER_UNWIRED_SYMBOLS,
        "from scripts.check_unwired_modules import MEASURED_MODULES, MEASURED_REACHABLE  # noqa: E402",
        "from scripts.check_unwired_modules import MEASURED_REACHABLE  # noqa: E402\n"
        "MEASURED_MODULES = MEASURED_REACHABLE + 45",
        "test_the_single_source_of_reachability_is_reused",
    ),
    (
        # 登记表不许指向一个不存在的符号：键写错 = 那条「编号+处置+出处」替不存在的东西背书
        # （本轮 W30 那 19 条死类就是这种背书的例子）。
        "M706 零消费者登记表把符号名写错（登记项对不上检出）",
        RULER_UNWIRED_SYMBOLS,
        '    "app.core.config.get_config_section": "W49 · 存档：**测试夹具钩子**（``tests/test_config.py``、',
        '    "app.core.config.get_config_sections": "W49 · 存档：**测试夹具钩子**（``tests/test_config.py``、',
        "test_it_reports_the_registered_readings",
    ),
    (
        # W41：技能执行的两条 handler 顺序。把「业务异常原样放行」写成宽 handler，
        # 内部崩溃会被这条抢走、直接重抛 → 界面看到 500 而不是可读的 400 与日志留痕。
        "M707 技能接口把业务放行写成宽 handler（内部崩溃不再降级）",
        SKILLS_API,
        "    except AppBaseException:\n        # 已经带 HTTP 状态码的业务异常原样放行",
        "    except BaseException:\n        # 已经带 HTTP 状态码的业务异常原样放行",
        "test_internal_crash_becomes_400_and_is_logged",
    ),
    (
        # 反方向：整条业务放行分支被删 —— 技能里 raise 的 404（技能不存在）会被
        # ``except Exception`` 兜成 400「执行失败」，把「没这个东西」说成「参数不对」。
        "M708 技能接口删掉业务放行分支（404 被兜成 400）",
        SKILLS_API,
        "    except AppBaseException:\n"
        "        # 已经带 HTTP 状态码的业务异常原样放行，交给全局处理器；\n"
        "        # 这条必须写在 ``except Exception`` **之前**，否则下面的分支永远走不到\n"
        "        raise\n"
        "    except Exception as exc:  # noqa: BLE001",
        "    except Exception as exc:  # noqa: BLE001",
        "test_business_exception_from_skill_body_keeps_its_status",
    ),
    (
        # W44：模型配置那 6 处同样的顺序缺陷（本轮逐处改回业务基类）。
        # 任一处退回 builtin 宽 handler，后面那段「未知类型/找不到/数据库错误」分支就不可达，
        # 由 AST 全仓扫描那条守卫负责（它不依赖具体接口，只依赖「宽在前」这个形状）。
        "M709 模型接口把业务放行写成宽 handler（后续分支不可达）",
        MODEL_API,
        "    except AppBaseException:\n        raise",
        "    except BaseException:\n        raise",
        "test_no_unreachable_except_handler_in_production",
    ),
    (
        # 本轮**自己写错**的守卫也算变异目标：原先那条拿 `datetime.now()`（本机 naive）
        # 当参照，在 UTC+8 机器上恒红；而改成「返回本地时间」的实现又能在 UTC 机器上侥幸通过。
        # 判据必须同时钉住「naive」和「值是 UTC」，参照只认 UTC 侧那一份。
        "M710 utc_now 改成返回本地 naive（UTC 参照那条断言必须红）",
        HELPERS,
        "    return datetime.now(timezone.utc).replace(tzinfo=None)",
        "    return datetime.now()",
        "test_returns_naive_utc_not_local",
    ),
    (
        # 第 116 轮：M710 之所以只得到「没量成」，是池缺口 —— 判据本身也得有牙。
        "M711 锚点选中性判据失效（池外的锚点不再被报出来）",
        MUTATION_HARNESS,
        "        if not any(t in n for t in ids for n in defined):\n            bad.append(",
        "        if False:\n            bad.append(",
        "test_the_selectability_check_can_report_a_missing_pool_entry"
        " or test_every_anchor_can_be_selected_from_the_pool",
    ),
    # 第 116 轮收尾（干净全量门 B/D 跑出来的四条）：
    # 「诊断不许在子进程边界上被吞掉」在收尾脚本这一侧还剩三个口子。
    (
        "M712 收尾脚本不再接子进程超时（挂死时 traceback 把逐页输出丢光）",
        FINAL_SWEEP,
        "    except subprocess.TimeoutExpired as exc:",
        "    except OSError as exc:",
        "test_a_timed_out_child_keeps_what_it_printed",
    ),
    (
        "M713 门 B 失败点名只认「未被抓住」，「没量成 ✗」又落回尾部兜底",
        FINAL_SWEEP,
        '                    reason = [ln for ln in lines if "✗" in ln or "SETUP-FAIL" in ln]',
        '                    reason = [ln for ln in lines if "未被抓住" in ln or "SETUP-FAIL" in ln]',
        "test_a_not_measured_row_is_named_by_id",
    ),
    (
        "M714 门 D 走查退回 1800s 默认上限（挂死白等半小时）",
        FINAL_SWEEP,
        '        rc, out = run([PY, "scripts/verify_ui_walk.py", base], timeout=WALK_TIMEOUT)',
        '        rc, out = run([PY, "scripts/verify_ui_walk.py", base])',
        "test_the_walk_gets_a_bounded_timeout_and_reports_where_it_stuck",
    ),
    (
        "M715 变异框架的「没量成」不再带 pytest 最后一行（结论不给证据）",
        MUTATION_HARNESS,
        '        return "notmeasured", (\n'
        '            f"退码 {proc.returncode} 但没看见用例失败 —— 可能没量成"\n'
        "            f\"（最后输出：{lines[-1][:160] if lines else '空'}）\"\n"
        "        )",
        '        return "notmeasured", f"退码 {proc.returncode} 但没看见用例失败 —— 可能没量成"',
        "test_a_not_measured_verdict_keeps_the_child_output",
    ),
    # 第 117 轮：W45 观测埋点接线。每条守一个真实入口，
    # 摘掉埋点后不是「指标不涨」而是**用例点名的那条计数器不涨**。
    (
        "M716 请求中间件不再记请求指标（面板只剩空计数器）",
        MIDDLEWARE_LOG,
        "        track_request(request.method, endpoint_label(request), status, duration)",
        "        pass",
        "test_requests_are_counted_by_route_template",
    ),
    (
        "M717 运行时工具执行不再记指标",
        RUNTIME_TOOLS,
        "            track_tool_call(name, status, time.perf_counter() - started)",
        "            pass",
        "test_runtime_and_legacy_tool_paths_are_counted",
    ),
    (
        "M718 缓存命中不再记指标（命中/未命中从看板上消失）",
        CORE_CACHE,
        '        track_cache_hit("memory")',
        "        pass",
        "test_cache_get_feeds_hit_and_miss",
    ),
    (
        "M719 检索入口不再记 RAG 指标",
        RAG_CHAT_API,
        "    hits, applied, note = await apply_strategy(query, hits, top_k, strategy, _recall, model, score_kind)\n"
        "    track_rag_query(mode, time.perf_counter() - started, len(hits))",
        "    hits, applied, note = await apply_strategy(query, hits, top_k, strategy, _recall, model, score_kind)",
        "test_rag_query_is_counted_from_the_retrieval_entry",
    ),
    (
        "M720 模型调用不再记 LLM 指标",
        RUNTIME_LLM,
        "            track_llm_call(\n"
        "                self.model_name,\n"
        '                "chat_stream" if on_delta is not None else "chat",\n'
        "                time.perf_counter() - started,\n"
        "            )",
        "            pass",
        "test_scripted_llm_call_is_counted_from_the_model_path",
    ),
    (
        "M721 智能体调用把未知协作模式原样当标签（标签基数随错配置增长）",
        RUNNER,
        '    return agent_type, mode if mode in COLLAB_MODES else "unknown"',
        "    return agent_type, mode",
        "test_agent_run_is_counted_and_unknown_mode_is_normalized",
    ),
    (
        # 第 121 轮 W25：审计是旁路。写库失败必须吞掉并计数，抛出去会让登录/删除
        # 跟着 500 —— 那是「加审计把业务搞挂了」。
        "M722 审计写库失败不再降级（异常抛给调用方）",
        ROOT / "app" / "enterprise" / "audit.py",
        '        except Exception as exc:  # noqa: BLE001 - 审计不许阻断业务\n'
        '            self.stats["persist_failures"] += 1',
        "        except ZeroDivisionError as exc:  # noqa: BLE001 - 审计不许阻断业务\n"
        '            self.stats["persist_failures"] += 1',
        "test_a_write_failure_degrades_and_does_not_raise",
    ),
    (
        # 查询退回只读内存窗口 → 重启后审计页又变成空的，持久化等于没做。
        # 第 193 轮：筛选条件收进 `_apply_db_filters`（登录日志页要按地址/用户名筛），
        # 锚点跟着重指 —— 变异点仍是「`_read_from_database` 直接返回 None」。
        "M723 审计查询只读内存窗口（重启后记录消失）",
        ROOT / "app" / "enterprise" / "audit.py",
        "        if not self._database_ready():\n"
        "            return None\n"
        "        try:\n"
        "            from ..core.database import DatabaseFactory\n"
        "            from ..models.audit_log import AuditLogRecord\n"
        "\n"
        "            with DatabaseFactory.session_scope() as session:\n"
        "                query = self._apply_db_filters(\n"
        "                    session.query(AuditLogRecord),",
        "        if True:\n"
        "            return None\n"
        "        try:\n"
        "            from ..core.database import DatabaseFactory\n"
        "            from ..models.audit_log import AuditLogRecord\n"
        "\n"
        "            with DatabaseFactory.session_scope() as session:\n"
        "                query = self._apply_db_filters(\n"
        "                    session.query(AuditLogRecord),",
        "test_a_record_survives_a_process_restart",
    ),
    (
        # 保留上限失效 → 库与磁盘随运行时间无限增长（第 115 轮登记 W25 时的顾虑之一）。
        "M724 审计保留上限不再裁剪（库无限增长）",
        ROOT / "app" / "enterprise" / "audit.py",
        "        if self._writes_since_prune < self._prune_every:\n"
        "            return",
        "        return",
        "test_retention_keeps_only_the_newest_records",
    ),
    # 第 122 轮（企业级高并发）：请求路径零磁盘 I/O、计数键用路由模板、
    # async 路由必须真的 await、SQLite 的 WAL/busy_timeout。
    (
        # 回到「每请求同步重写整份台账」→ 事件循环又被 67ms/次的写盘占住。
        "M725 用量台账回到请求路径上同步写盘",
        BILLING_PY,
        "        self._ensure_flusher()",
        '        self._persist({"records": self._records, "counters": self._counters})',
        "test_recording_a_request_writes_nothing_to_disk",
    ),
    (
        # 计数键退回原始路径 → counters 随数据量膨胀（实测曾长到 4519 条）。
        "M726 用量计数键退回原始路径（含 ID）",
        BILLING_PY,
        "                usage_ledger.record(endpoint_label(request), status, cost_ms)",
        "                usage_ledger.record(request.url.path, status, cost_ms)",
        "test_a_path_with_an_id_is_counted_under_the_template",
    ),
    (
        # 落盘失败不放回脏标记 → 这笔账永远不落盘，且没有任何重试。
        "M727 台账落盘失败不再重试（脏标记被吞掉）",
        BILLING_PY,
        # 第 124 轮重指：落盘改成「增量合并」后，失败分支从「放回脏标记」
        # 变成「把增量交给 `_requeue()`」（M747 守的就是这一行）。
        # 这里改守 `_requeue` 内部**放回脏标记**那一步 —— 同一个语义的另一半，
        # 少了它，后台线程下一轮根本不会再来写。
        '                target["err_count"] += cnt.get("err_count", 0)\n'
        "            self._dirty.set()",
        '                target["err_count"] += cnt.get("err_count", 0)',
        "test_a_failed_write_is_retried_instead_of_dropped",
    ),
    (
        # 一个零 await 的 async 处理器回到代码里 → 同步工作又跑在事件循环上。
        "M728 零 await 的 async 路由处理器回潮",
        LOGS_API,
        "def log_stats():",
        "async def log_stats():",
        "test_every_async_route_handler_awaits_something",
    ),
    (
        # 不注册 PRAGMA → 没有 WAL，一个写事务把所有读也锁住。
        "M729 SQLite 连接不再设 WAL/busy_timeout",
        DATABASE_PY,
        '                event.listen(cls._engine, "connect", set_sqlite_pragmas)',
        "                pass",
        "test_the_factory_engine_really_applies_them",
    ),
    (
        # 召回回到事件循环上直接调 → c16 时 RAG P95 1222ms，连纯异步探针一起被拖住。
        "M730 RAG 召回回到事件循环线程上同步执行",
        RAG_CHAT_API,
        "    hits, mode = await run_in_threadpool(retrieve_with_mode, query, recall_k, kb_id, fusion, kb_ids)",
        "    hits, mode = retrieve_with_mode(query, recall_k, kb_id, fusion, kb_ids)",
        "test_the_sync_recall_is_pushed_to_a_worker_thread",
    ),
    (
        # 客户端不再入缓存 → 每次检索重新开库（实测 22ms/次，8 路并发 160ms）。
        "M731 Chroma 客户端不再复用（每次检索重新构造）",
        INDEXING,
        "            _VECTORSTORE_CACHE[key] = cached",
        "            pass",
        "test_one_client_is_built_per_collection",
    ),
    (
        # 删集合却不失效缓存 → 缓存客户端握着一个已删除的 collection。
        "M732 删向量集合后不失效缓存客户端",
        INDEXING,
        "        get_vectorstore(kb_id).delete_collection()\n    finally:\n        reset_vectorstore_cache(kb_id)",
        "        get_vectorstore(kb_id).delete_collection()\n    finally:\n        pass",
        "test_deleting_the_collection_drops_the_cached_client",
    ),
    (
        # 不复用 → 每个请求重新付 30ms 构造（SSL 上下文），c1 从 43 掉回 13 rps。
        "M733 异步 HTTP 客户端回到每请求新建",
        HTTP_CLIENT_PY,
        "        _client, _client_loop = client, loop\n        return client",
        "        return client",
        "test_the_same_loop_reuses_one_client",
    ),
    (
        # 不校验事件循环 → 测试里第二个 TestClient 拿到已关闭循环上的客户端。
        "M734 共享客户端不再绑定事件循环（跨循环复用）",
        HTTP_CLIENT_PY,
        "        if client is not None and not client.is_closed and _client_loop is loop:",
        "        if client is not None and not client.is_closed:",
        "test_a_new_event_loop_gets_a_new_client",
    ),
    (
        # 借出共享客户端后不给超时 → 继承 300s 兜底，短超时端点会挂住。
        "M735 借出的共享客户端上有请求不给超时",
        RAG_CHAT_API,
        '                chat_url(settings), json=payload, headers=headers, timeout=TIMEOUT',
        '                chat_url(settings), json=payload, headers=headers',
        "test_timeouts_are_given_per_request_not_shared",
    ),
    (
        # 查用法改退出码 → 「只读意图」被读成一次失败，且掩盖「没有跑阶段」。
        "M736 --help 不再以 0 退出（查用法被读成失败）",
        FINAL_SWEEP,
        "        print(USAGE)\n        return 0",
        "        print(USAGE)\n        return 2",
        "test_help_prints_usage_and_runs_no_stage",
    ),
    (
        # 把选项的值当未知参数 → `--stages c` 这种正确写法被拒，所有子进程用例立刻失败。
        "M737 参数校验把选项的值当成多余位置参数",
        FINAL_SWEEP,
        "        if skip_next:\n            skip_next = False\n            continue",
        "        if skip_next:\n            skip_next = False",
        "test_no_server_gives_evidence_incomplete",
    ),
    (
        # 参数错误当成成功 → 拼错参数会「静默地没量」，调用方读到 0 以为过了。
        "M738 变异框架把参数错误也报成功（拼错等于没量）",
        ROOT / "scripts/check_guards_mutation.py",
        '            print(f"参数错误：{exc}")\n            return 2',
        '            print(f"参数错误：{exc}")\n            return 0',
        "test_a_foreign_flag_is_rejected_not_rewritten_to_full_run",
    ),
    (
        # 不区分「脚本直跑」与「pytest 进程内调用」→ 进程内调用被 pytest 的 argv 判死。
        # `old` 必须写成**真实多行**：单行的 `if Path(...)` 同时出现在本变异目录里，
        # 替换会先命中那份字面量、代码没被改（R81/M558 记过的坑，M739 首跑就是这么活下来的）。
        "M739 变异框架对进程内调用也校验 argv（把 pytest 参数当未知参数）",
        ROOT / "scripts/check_guards_mutation.py",
        'def main() -> int:\n'
        '    # 只在**作为脚本直接运行**时校验命令行：pytest 进程内调用 `main()` 时\n'
        '    # 的 sys.argv 是 pytest 自己的（含 tests/…），不能按本脚本的参数面判。\n'
        '    if Path(sys.argv[0]).name.lower() in ("check_guards_mutation.py", "check_guards_mutation"):',
        'def main() -> int:\n'
        '    # 只在**作为脚本直接运行**时校验命令行：pytest 进程内调用 `main()` 时\n'
        '    # 的 sys.argv 是 pytest 自己的（含 tests/…），不能按本脚本的参数面判。\n'
        '    if True:',
        "test_main_reports_no_env_when_pytest_is_unavailable",
    ),
    (
        # 拼错开关却仍以 0 退出 → 用户读到「绿」，实际上量的是别的（或没量）。
        # 六把尺子的守卫是同一条用例的六个参数化实例，故六个锚点都指同一个测试名。
        "M740 字段消费尺子把未知参数当成功",
        ROOT / "scripts" / "check_request_field_consumption.py",
        '        print(f"参数错误：未知参数 {_unknown[0]}（用法：{Path(__file__).name} [--self-check] [--list]）")\n'
        "        sys.exit(2)",
        '        print(f"参数错误：未知参数 {_unknown[0]}（用法：{Path(__file__).name} [--self-check] [--list]）")\n'
        "        sys.exit(0)",
        "test_a_mistyped_flag_is_an_error_not_a_green_run",
    ),
    (
        "M741 枚举分支尺子把未知参数当成功",
        ROOT / "scripts" / "check_enum_branch_coverage.py",
        '        print(f"参数错误：未知参数 {_unknown[0]}（用法：{Path(__file__).name} [--self-check] [--list]）")\n'
        "        sys.exit(2)",
        '        print(f"参数错误：未知参数 {_unknown[0]}（用法：{Path(__file__).name} [--self-check] [--list]）")\n'
        "        sys.exit(0)",
        "test_a_mistyped_flag_is_an_error_not_a_green_run",
    ),
    (
        "M742 未接线模块尺子把未知参数当成功",
        ROOT / "scripts" / "check_unwired_modules.py",
        '        print(f"参数错误：未知参数 {_unknown[0]}（用法：{Path(__file__).name} [--self-check] [--list]）")\n'
        "        sys.exit(2)",
        '        print(f"参数错误：未知参数 {_unknown[0]}（用法：{Path(__file__).name} [--self-check] [--list]）")\n'
        "        sys.exit(0)",
        "test_a_mistyped_flag_is_an_error_not_a_green_run",
    ),
    (
        "M743 文档引用尺子把未知参数当成功",
        ROOT / "scripts" / "check_doc_file_references.py",
        '        print(f"参数错误：未知参数 {_unknown[0]}（用法：{Path(__file__).name} [--self-check] [--list] [--strict]）")\n'
        "        sys.exit(2)",
        '        print(f"参数错误：未知参数 {_unknown[0]}（用法：{Path(__file__).name} [--self-check] [--list] [--strict]）")\n'
        "        sys.exit(0)",
        "test_a_mistyped_flag_is_an_error_not_a_green_run",
    ),
    (
        "M744 零消费者符号尺子把未知参数当成功",
        ROOT / "scripts" / "check_unwired_symbols.py",
        '        print(f"参数错误：未知参数 {_unknown[0]}（用法：{Path(__file__).name} [--self-check] [--list]）")\n'
        "        sys.exit(2)",
        '        print(f"参数错误：未知参数 {_unknown[0]}（用法：{Path(__file__).name} [--self-check] [--list]）")\n'
        "        sys.exit(0)",
        "test_a_mistyped_flag_is_an_error_not_a_green_run",
    ),
    (
        "M745 尺子契约体检把未知参数当成功",
        ROOT / "scripts" / "check_ui_ruler_contract.py",
        '        print(f"参数错误：未知参数 {_unknown[0]}（用法：{Path(__file__).name} [--self-check]）")\n'
        "        sys.exit(2)",
        '        print(f"参数错误：未知参数 {_unknown[0]}（用法：{Path(__file__).name} [--self-check]）")\n'
        "        sys.exit(0)",
        "test_a_mistyped_flag_is_an_error_not_a_green_run",
    ),
    # ---- 第 124 轮：多副本 / 跨进程状态一致性 ----
    # 取证是**两个真 uvicorn 进程同机**跑出来的（`.iteration-refinement/replica_probe.py`）：
    # 台账 610 次只剩 305、双副本 0 个 429、合并吞吐 174→117 rps。
    # 下面每一条都是把修复退回到取证时的写法，逐条对应一份守卫用例。
    (
        "M746 台账落盘不先读文件（整份覆盖另一个副本）",
        ROOT / "app" / "enterprise" / "billing.py",
        "        with exclusive_lock(self._lock_file, timeout=self.LOCK_TIMEOUT_SECONDS):\n"
        '            current = self._read_file()',
        "        with exclusive_lock(self._lock_file, timeout=self.LOCK_TIMEOUT_SECONDS):\n"
        '            current = {"records": [], "counters": {}}',
        "test_two_replicas_do_not_overwrite_each_other",
    ),
    (
        "M747 落盘失败把增量丢掉（不回待写队列）",
        ROOT / "app" / "enterprise" / "billing.py",
        '            self._requeue(records, counters)\n'
        '            logger.warning("账单持久化失败（增量已放回，下一轮重试）: %s", exc)',
        '            logger.warning("账单持久化失败（增量已丢弃）: %s", exc)',
        "test_a_held_lock_times_out_without_losing_the_increment",
    ),
    (
        "M748 用量统计不刷新全站视图（只报本进程）",
        ROOT / "app" / "enterprise" / "billing.py",
        '    def get_stats(self) -> Dict[str, Any]:\n'
        '        """统计调用次数（分路径，**全站口径**）。"""\n'
        "        self._refresh_from_file()",
        '    def get_stats(self) -> Dict[str, Any]:\n'
        '        """统计调用次数（分路径，**全站口径**）。"""',
        "test_stats_after_a_merge_are_site_wide_not_per_process",
    ),
    (
        "M749 记账只更新进程视图、增量不进待写队列",
        ROOT / "app" / "enterprise" / "billing.py",
        '            pending_counter = self._pending_counters.setdefault(path, {"count": 0, "err_count": 0})\n'
        '            pending_counter["count"] += 1',
        '            pending_counter = self._pending_counters.setdefault(path, {"count": 0, "err_count": 0})',
        "test_two_replicas_do_not_overwrite_each_other",
    ),
    (
        "M750 跨进程锁变成空操作（第二进程照样进）",
        ROOT / "app" / "core" / "file_lock.py",
        '    if os.name == "nt":\n'
        "        import msvcrt\n"
        "\n"
        "        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)",
        '    if os.name == "nt":\n'
        "        return",
        "test_a_second_process_cannot_enter_while_the_first_holds_it",
    ),
    (
        "M751 配额分摊改成下取整（正常用户被挡在门外）",
        ROOT / "app" / "middleware" / "rate_limit.py",
        "    return -(-int(limit) // int(replicas))",
        "    return int(limit) // int(replicas)",
        "test_two_replicas_split_the_site_quota",
    ),
    # **M752 已撤（第 124 轮门 B 实测）**：当时写的是「把 `max(1, 上取整)` 改成
    # 「上取整」」，而 `limit >= 1` 时上取整**必然 ≥ 1** —— 那行 `max` 是走不到的死兜底，
    # 删掉它行为一个字都不变，于是这条变异**永远抓不住**（等价变异）。
    # 处置：删掉死兜底，把「摊完至少留 1 次」改成按**输入域**断言
    # （`test_the_floor_of_one_is_a_property_not_a_clamp`），并补两条能杀活的
    # M783/M784 钉住「0/负数 = 封死」。留一条量不到的锚点 = 给尺子的总数掺水。
    (
        "M753 副本数只认配置、环境变量不再覆盖（文档说的覆盖是假的）",
        ROOT / "app" / "middleware" / "rate_limit.py",
        '    raw = os.environ.get("AF_RATE_LIMIT_REPLICAS")\n'
        "    if raw is None or not str(raw).strip():\n"
        '        raw = config.get("replicas")',
        '    raw = config.get("replicas")',
        "test_the_environment_overrides_an_explicitly_configured_count",
    ),
    (
        "M754 非整数副本数当成 0（等于整层封死）",
        ROOT / "app" / "middleware" / "rate_limit.py",
        '        logger.warning("副本数不是整数（%r），按单副本处理", raw)\n'
        "        return 1",
        '        logger.warning("副本数不是整数（%r），按单副本处理", raw)\n'
        "        return 0",
        "test_a_non_numeric_replica_count_does_not_silently_disable_the_splitter",
    ),
    (
        "M755 精确路径覆盖不参与分摊",
        ROOT / "app" / "middleware" / "rate_limit.py",
        '            return f"path:{path}", {"limit": _share(int(limit), self.replicas), "window": int(window)}',
        '            return f"path:{path}", {"limit": int(limit), "window": int(window)}',
        "test_exact_path_overrides_are_split_too",
    ),
    (
        "M756 日志轮转失败仍抛给调用方（每条日志重复刷栈）",
        ROOT / "app" / "core" / "logger.py",
        "        try:\n"
        "            super().doRollover()\n"
        "        except OSError as exc:\n"
        "            if not self._switch_to_private_file(exc):\n"
        "                # 换私有文件名也失败（目录只读之类）—— 不能抛出：\n"
        "                # 日志处理器报错会让调用方的业务代码看到无关的栈。\n"
        "                return",
        "        super().doRollover()",
        "test_a_blocked_rollover_switches_to_a_per_process_file",
    ),
    (
        "M757 日志目录的环境变量与配置都不生效（副本抢同一份文件）",
        ROOT / "app" / "core" / "logger.py",
        '        log_dir = os.environ.get("AF_LOG_DIR") or section.get("dir")',
        "        log_dir = None",
        "test_the_environment_overrides_the_configured_directory",
    ),
    (
        "M758 迁移不再跨进程串行（两副本同时改库）",
        ROOT / "app" / "core" / "migrations.py",
        "    with exclusive_lock(_migration_lock_path(), timeout=MIGRATION_LOCK_TIMEOUT_SECONDS):\n"
        "        cfg = _config(url)\n"
        "        _adopt_legacy_schema(cfg, url)\n"
        "        command.upgrade(cfg, revision)",
        "    cfg = _config(url)\n"
        "    _adopt_legacy_schema(cfg, url)\n"
        "    command.upgrade(cfg, revision)",
        "test_upgrade_waits_for_the_migration_lock",
    ),
    (
        "M759 AF_RUN_MIGRATIONS 开关被忽略（每个副本都抢着迁移）",
        ROOT / "app" / "core" / "migrations.py",
        "    if not migrations_enabled_on_startup():",
        "    if False:",
        "test_startup_migrations_can_be_handed_to_one_process",
    ),
    (
        "M760 迁移引擎不套 SQLite PRAGMA（回到 rollback journal）",
        ROOT / "app" / "core" / "migrations.py",
        "    return apply_sqlite_pragmas(create_engine(database_url), database_url)",
        "    return create_engine(database_url)",
        "test_the_migration_engine_is_on_wal_too",
    ),
    (
        "M761 PRAGMA 监听挂错条件（文件库反而没挂上）",
        ROOT / "app" / "core" / "database.py",
        "    if is_file_sqlite(database_url):\n"
        "        from sqlalchemy import event",
        "    if not is_file_sqlite(database_url):\n"
        "        from sqlalchemy import event",
        "test_the_migration_engine_is_on_wal_too",
    ),
    # 第 124 轮补：门 C 那把「守卫读的文件在不在」的尺子自己新加了临时目录桶，
    # 桶与守恒判据都必须有牙 —— 否则「判不了」上限会被新桶悄悄掏空。
    (
        "M762 临时目录读取不再单列（全部回落成「判不了」，上限立刻被顶爆）",
        ROOT / "scripts" / "check_guard_targets_exist.py",
        "        if refs & _TEMP_DIR_FIXTURES or refs & temp_names:",
        "        if False:",
        "test_a_tmp_path_derived_read_lands_in_the_temp_bucket",
    ),
    (
        "M763 三桶守恒判据被摘掉（新桶吞掉多少读取都没人管）",
        ROOT / "scripts" / "check_guard_targets_exist.py",
        "    if resolvable + len(unresolved) + len(_temp) != total_reads:",
        "    if False:",
        "test_the_conservation_judgement_itself_has_teeth",
    ),
    # 第 124 轮补：跨副本 JWT 密钥与管理员引导锁。
    (
        "M764 多副本密钥守卫被摘掉（每副本一把随机密钥，跨副本随机 401）",
        ROOT / "app" / "core" / "auth.py",
        "    if replicas <= 1 or not auth_enabled():",
        "    if True:",
        "test_the_guard_refuses_an_unconfigured_secret_when_two_replicas_are_declared",
    ),
    (
        "M765 共享密钥文件不再被读（副本各写各的，共用成为空话）",
        ROOT / "app" / "core" / "auth.py",
        '    raw = (os.getenv(_SHARED_SECRET_FILE_ENV) or "").strip()',
        '    raw = ""',
        "test_the_shared_file_is_written_once_and_read_back_identically",
    ),
    (
        "M766 共享密钥文件里的公开示例密钥被照用（任何人可伪造 Token）",
        ROOT / "app" / "core" / "auth.py",
        "        if existing and not _is_leaked(existing):",
        "        if existing:",
        "test_a_leaked_secret_in_the_shared_file_is_refused",
    ),
    (
        "M767 管理员引导不再跨进程串行（两副本各插一个管理员、各一份随机口令）",
        ROOT / "app" / "services" / "bootstrap.py",
        "        with exclusive_lock(ADMIN_BOOTSTRAP_LOCK, timeout=ADMIN_BOOTSTRAP_LOCK_TIMEOUT_SECONDS):\n"
        "            _seed_default_admin()",
        "        _seed_default_admin()",
        "test_the_seed_waits_for_another_process_instead_of_double_creating",
    ),
    (
        "M768 启动路径不再检查多副本密钥（配置错误要等用户撞上 401 才发现）",
        ROOT / "app" / "main.py",
        "    ensure_secret_usable_across_replicas(replicas)\n",
        "    pass\n",
        "test_the_guard_is_called_on_the_startup_path",
    ),
    (
        # 第 124 轮：`test_key_secret_has_exactly_one_name` 原先只认一个名字，
        # 新增的 `_FILE` 分支若被写坏（第三种密钥名混进来），照样要有牙。
        "M769 密钥文件项起了第三种名字（第三种写法混进配置面，判据却放行）",
        ROOT / ".env.example",
        "AF_JWT_SECRET_FILE=",
        "AF_JWT_SECRET_PATH=",
        "test_key_secret_has_exactly_one_name",
    ),
    (
        # 第 124 轮门 D 现场：`env "$@"` 起的服务被 PATH 上的 env 垫片吞掉，
        # 日志 0 字节、端口空着，却被报成「多半是端口冲突」。判据改走
        # `run_with_env` 之后，这条写法若被改回去，必须还有人拦。
        "M770 起服务又改回经外部 env（垫片一吞参数就空跑退 0）",
        ROOT / "scripts" / "_ui_server.sh",
        '  run_with_env "$@" DATABASE_URL="sqlite:///$AF_ROOT/$db" PORT="$port" \\',
        '  env "$@" DATABASE_URL="sqlite:///$AF_ROOT/$db" PORT="$port" \\',
        "test_no_shell_entry_launches_via_the_env_utility",
    ),
    (
        "M771 唯一出口 run_with_env 改了名（调用方 source 后拿不到函数）",
        ROOT / "scripts" / "_ui_server.sh",
        "run_with_env() {",
        "launch_with_prefix_assignments() {",
        "test_the_library_provides_the_launch_helper",
    ),
    (
        # 行为侧的牙：前缀赋值若不再 export，子进程读不到变量 ——
        # 「命令被吞掉还退 0」这一类必须量得出来，不能只靠静态字符串匹配。
        "M772 run_with_env 不再导出前缀赋值（环境变量到不了子进程）",
        ROOT / "scripts" / "_ui_server.sh",
        '    [ ${#assign[@]} -gt 0 ] && export "${assign[@]}"',
        '    [ ${#assign[@]} -gt 0 ] && true "${assign[@]}"',
        "test_helper_executes_the_command_even_with_a_fake_env_on_path",
    ),
    (
        # 第 124 轮 W75：取证是「不带 `PYTHONUTF8=1` 直接跑门 B」——
        # `sys.stdout.encoding` 是 gbk，第一行进度 print 上的 `✓` 抛
        # `UnicodeEncodeError` 把进程带走：变异文件已在 `finally` 还原，
        # 但整份报告没了，退码 1 又按约定读成「量够了，但有失败」。
        "M773 尺子库不再在 import 期把输出钉到 UTF-8（gbk 环境下崩在打印判定文案）",
        UI_RULER,
        "_utf8_streams()\n",
        "# _utf8_streams()\n",
        "test_verdict_marks_survive_a_non_utf8_stdout",
    ),
    (
        # 同一条修复的第二半：`errors="replace"` 的含义是「宁可打出一个替换字符，
        # 也不让一把**已经量完**的尺子崩在收尾」。退成 strict 只修了一半 ——
        # 但这条差别**只对不可编码的字符可见**（第一版挂在 `✓` 那条判据上实测
        # 「未被抓住」：UTF-8 下 ✓ 照样打得出来），所以锚点指的是代理对残留那条。
        "M774 输出编码退回 strict（个别不可编码字符仍能崩掉收尾打印）",
        UI_RULER,
        '_reconfigure(encoding="utf-8", errors="replace")',
        '_reconfigure(encoding="utf-8", errors="strict")',
        "test_unencodable_text_degrades_instead_of_killing_the_ruler",
    ),
    (
        # 第三半：只钉 stderr 等于没修 —— 进度行与结果表都走 stdout。
        # 判据看的是子进程自己报的 `enc=`，不是母进程的状态。
        "M775 只把 stderr 钉到 UTF-8（stdout 上的判定文案照样崩）",
        UI_RULER,
        '    for _name in ("stdout", "stderr"):',
        '    for _name in ("stderr",):',
        "test_verdict_marks_survive_a_non_utf8_stdout",
    ),
    (
        # 第 124 轮 W76：`start_server` 的调用方口径校验整块失效 ——
        # 空 `AF_ROOT` 会拼出 `sqlite:////data/x.db`，服务照样起、/health 照样 200，
        # 列表接口全 500，门 C 把「启动少一步」读成「被测对象有毛病」。
        "M776 start_server 不再校验调用方口径（带着坏 DB 报「服务就绪」）",
        ROOT / "scripts" / "_ui_server.sh",
        "  if [ ${#missing[@]} -gt 0 ]; then",
        "  if [ 0 -gt 0 ]; then",
        "test_missing_af_root_is_refused_before_anything_starts",
    ),
    (
        # 校验还在，但认错了对象：AF_ROOT 不进名单 = 那条现场踩空的口径没人管。
        "M777 口径校验漏掉 AF_ROOT（正是现场缺失的那一项）",
        ROOT / "scripts" / "_ui_server.sh",
        '  [ -n "${AF_ROOT:-}" ] || missing+=("AF_ROOT")',
        "  :",
        "test_missing_af_root_is_refused_before_anything_starts",
    ),
    (
        # 第 124 轮 W77：门 B 自己的 `os.replace` 撞上 Windows 瞬时占用
        # （实测 `[WinError 5]` 发生在 `templates/index.html` 上，整批 111 条没量、
        # 退 1 被读成「代码有毛病」）。退回「一次都不重试」= 事故照旧。
        # `old` 写成**真实多行**：单行片段会先命中本目录里的字面量（R81/M558 的坑）。
        "M778 原子替换不再重试瞬时占用（回到一撞就死）",
        ROOT / "scripts/check_guards_mutation.py",
        '        _replace_with_retry(tmp, path)\n    finally:',
        '        os.replace(tmp, path)\n    finally:',
        "test_a_locked_replace_is_retried_and_still_lands",
    ),
    (
        # 重试还在，但只许试一次 —— 现场那种「扫两下就放行」的占用照样把整批带走。
        "M779 重试次数收成一次（有界重试名存实亡）",
        ROOT / "scripts/check_guards_mutation.py",
        'def _replace_with_retry(src, dst, tries: int = 3, wait: float = 0.2) -> None:\n    """',
        'def _replace_with_retry(src, dst, tries: int = 1, wait: float = 0.2) -> None:\n    """',
        "test_a_locked_replace_is_retried_and_still_lands",
    ),
    (
        # 差一错误：`attempt >= tries` 时循环**既不替换也不抛**，
        # 于是 `finally` 把临时文件删掉、写入静默丢失 —— 比崩掉更坏。
        "M780 重试上限判错档（耗尽后既不抛也不写）",
        ROOT / "scripts/check_guards_mutation.py",
        '            if attempt + 1 >= tries:\n                raise',
        '            if attempt >= tries:\n                raise',
        "test_a_permanently_locked_replace_still_raises_without_residue",
    ),
    (
        # 「写不进去」≠「被测对象有毛病」。退 1 会让 final_sweep 汇总成
        # 「这些阶段真的失败了：B 变异检验」，把环境读成缺陷（判据同 W75）。
        "M781 写入被占用挡下时报「有毛病」(1) 而不是「没量成」(4)",
        ROOT / "scripts/check_guards_mutation.py",
        '                print("  原文件未被改动；这是环境（文件占用），不是被测对象的缺陷。")\n'
        '                return EXIT_NO_ENV',
        '                print("  原文件未被改动；这是环境（文件占用），不是被测对象的缺陷。")\n'
        '                return 1',
        "test_main_reports_no_env_when_the_mutant_cannot_be_written",
    ),
    (
        # except 认错异常类型 = 上面那条判据永远不会触发。
        "M782 只认 ValueError，占用异常照样穿透成 rc=1",
        ROOT / "scripts/check_guards_mutation.py",
        '            except PermissionError as exc:\n'
        '                # 第 124 轮 W77',
        '            except ValueError as exc:\n'
        '                # 第 124 轮 W77',
        "test_main_reports_no_env_when_the_mutant_cannot_be_written",
    ),
    (
        # 第 124 轮 W78：接替「等价的 M752」。显式写 0 = 这一层封死，
        # 摊薄不能把它变成 1 —— 变成 1 就是「配置说封死、实际放行」。
        "M783 封死配额（0）被摊成放行一次",
        ROOT / "app" / "middleware" / "rate_limit.py",
        "    if limit <= 0:\n        return 0",
        "    if limit <= 0:\n        return 1",
        "test_the_quota_never_rounds_down_to_zero",
    ),
    (
        # 负数是「写坏的配置」，按封死处理；只判 == 0 会让负配额流进
        # `count >= limit` 的比较里（每次都判真，且读数成了负数）。
        "M784 负数配额不再按封死处理（写坏配置时放出负数额度）",
        ROOT / "app" / "middleware" / "rate_limit.py",
        "    if limit <= 0:\n        return 0",
        "    if limit == 0:\n        return 0",
        "test_a_broken_negative_limit_fails_closed",
    ),
    # === 第 125 轮：报告生成工作台（固定项 / 引用素材 / 保存回写 / 范围检索） ===
    (
        # 模板自己声明过的变量也再追加一遍 = 模型收到两条互相矛盾的指令。
        "M785 固定项无条件追加（模板已渲染过的标题又发一遍）",
        ROOT / "app" / "api" / "content_api.py",
        "        if value and not _already_handled(name):",
        "        if value:",
        "test_fields_declared_by_the_template_are_not_repeated",
    ),
    (
        # 选了素材却不附材料：用户以为参考过，成稿里一个字都没有。
        "M786 参考资料不进提示词（引用入口又成了装饰）",
        ROOT / "app" / "api" / "content_api.py",
        "    if references:\n"
        '        lines = ["参考资料（请优先依据以下材料写作；材料里没有的事实不要编造）："]',
        "    if references and False:\n"
        '        lines = ["参考资料（请优先依据以下材料写作；材料里没有的事实不要编造）："]',
        "test_references_are_attached_as_material",
    ),
    (
        # 多选知识库只查第一个 —— 其余选择被静默丢弃。
        "M787 引用素材只检索第一个知识库（多选被悄悄合并）",
        ROOT / "app" / "api" / "content_api.py",
        "    for kb_id in kb_ids:",
        "    for kb_id in kb_ids[:1]:",
        "test_reference_context_queries_every_selected_kb_and_dedupes",
    ),
    (
        # 不去重 = 同一段材料在多库命中会重复占满上下文。
        "M788 跨库命中不去重（同一段材料重复进提示词）",
        ROOT / "app" / "api" / "content_api.py",
        "            if key in seen:",
        "            if key in seen and False:",
        "test_reference_context_queries_every_selected_kb_and_dedupes",
    ),
    (
        # 选了素材、一段没检索到却静默生成 = 引用入口是假的。
        "M789 零命中静默生成（不报错也不带材料）",
        ROOT / "app" / "api" / "content_api.py",
        "    if not refs:\n"
        "        raise ExceptionFactory.validation(\n"
        '            "所选知识库里没有检索到与本次写作相关的段落：请确认文档已入库，或换一个知识库"\n'
        "        )",
        "    if not refs:\n"
        "        return refs",
        "test_reference_context_rejects_when_nothing_is_found",
    ),
    (
        # 回收站里的材料还能被引用 = 「删了还会出现在成稿里」。
        "M790 软删除文档回流检索语料",
        ROOT / "app" / "api" / "rag_chat_api.py",
        '                Document.status.in_(["completed", "processing"]),\n'
        "                Document.deleted_at.is_(None),",
        '                Document.status.in_(["completed", "processing"]),',
        "test_deleted_documents_leave_the_corpus",
    ),
    (
        # 选了某个库，语料却仍是全站 —— 引用可能来自别的库。
        "M791 语料不按知识库隔离",
        ROOT / "app" / "api" / "rag_chat_api.py",
        "            _ids = _norm_kbs(kb_id, kb_ids)\n"
        "            if _ids:\n"
        "                query = query.filter(Document.knowledge_base_id.in_(_ids))",
        "            _ids = _norm_kbs(kb_id, kb_ids)\n"
        "            if _ids:\n"
        "                pass",
        "test_corpus_is_scoped_to_the_selected_kb",
    ),
    (
        # BM25 是最常见的无向量环境；不转发 kb_id 等于范围检索名存实亡。
        "M792 BM25 兜底不转发 kb_id（范围检索名存实亡）",
        ROOT / "app" / "api" / "rag_chat_api.py",
        "    corpus = _kb_corpus(kb_id)",
        "    corpus = _kb_corpus()",
        "test_bm25_fallback_honours_kb_scope",
    ),
    (
        # 保存只改正文不改字数：列表与详情显示的字数永远是旧的。
        "M793 保存正文不更新字数",
        ROOT / "app" / "api" / "content_api.py",
        "            record.output = payload.content\n"
        "            record.char_count = len(payload.content)",
        "            record.output = payload.content",
        "test_edited_draft_is_written_back",
    ),
    (
        # 未选 C 时 failed/skipped 都是空，判真就会打印「21 把全部通过」（W67）。
        "M794 未选 C 仍报「全部通过」（跳过的绿）",
        ROOT / "scripts" / "final_sweep.py",
        '    if want("c"):\n'
        "        ruler.check(\n"
        "            not failed,\n"
        '            "C 横向尺子全部通过",',
        '    if True:\n'
        "        ruler.check(\n"
        "            not failed,\n"
        '            "C 横向尺子全部通过",',
        "test_unselected_gate_c_does_not_report_all_passed",
    ),
    (
        # 第 125 轮 W79：Git Bash 的 `$!` 是壳进程 pid，原生 python 是另一个
        # Windows pid。只按 pid 停服务 = 孤儿继续监听，下一次 start_server 退 2，
        # 或者验收悄悄打到上一版代码上。判据必须是「端口真的不回了」。
        "M795 停服务只 kill 壳进程（原生服务留成孤儿，端口一直占着）",
        ROOT / "scripts" / "_ui_server.sh",
        '      _kill_port_listener "$port"\n      sleep 0.5',
        "      sleep 0.5",
        "test_the_port_is_actually_released_after_stop",
    ),
    # ---- 第 126 轮：独立登录页（#afLoginGate）----
    (
        # 用户报「前端没有做登录界面」。这条变异退回到「先渲染应用、401 再弹窗」，
        # 正是用户看到的那一屏：先有应用骨架，再被一个框盖住。
        "M796 未登录时 boot 直接启动应用（登录页降级成事后弹窗）",
        INDEX,
        "  if(st.enabled&&!st.user){afShowLoginGate();return;}",
        "  if(st.enabled&&!st.user){afStartApp();return;}",
        "test_boot_shows_the_login_page_before_rendering_the_app",
    ),
    (
        "M797 登录成功后不收起登录页（用户停在登录页看着已登录的顶栏）",
        INDEX,
        "    afHideLoginGate();\n    afRenderUser();\n    toast(",
        "    afRenderUser();\n    toast(",
        "test_a_successful_login_stores_the_token_and_hides_the_page",
    ),
    (
        "M798 登录成功后不记住用户名（每次退出都要重敲）",
        INDEX,
        "    afRememberUser(u,remember);",
        "",
        "test_a_successful_login_stores_the_token_and_hides_the_page",
    ),
    (
        "M799 登录页盖着时丢掉地址里的目标页（登录后落回默认页）",
        INDEX,
        "  if(afGateOpen){afGateWant=id;return;}",
        "  if(afGateOpen){return;}",
        "test_changing_the_url_while_the_login_page_is_up_is_remembered",
    ),
    (
        "M800 空表单也发登录请求（拿一次 401 换一句「用户名或密码错误」）",
        INDEX,
        "  if(!u||!p){\n    if(msg){msg.textContent='请填写用户名和密码';msg.classList.remove('info');}",
        "  if(false){\n    if(msg){msg.textContent='请填写用户名和密码';msg.classList.remove('info');}",
        "test_the_login_page_rejects_empty_input_without_a_request",
    ),
    # ---- 第 126 轮：向量诊断接口不再堵事件循环 ----
    (
        # 取证：登录后打开知识库页，embedding-status 把整个服务按停 34 秒，
        # 同时刻的 GET / 与三次 GET /health 全部排队。这条变异退回同步调用。
        "M801 维度检查回到事件循环上同步执行（一次诊断按停整个服务）",
        KB_API,
        "        inspected = await asyncio.wait_for(asyncio.to_thread(_inspect), timeout=EMBEDDING_INSPECT_TIMEOUT)",
        "        inspected = _inspect()",
        "test_the_dimension_check_does_not_block_the_event_loop",
    ),
    (
        # 超时说成「一致」→ 界面把「没查成」当成「没问题」，正是本轮要收口的错误事实。
        "M802 维度检测超时也报 checked=true（没查成被说成没问题）",
        KB_API,
        '            "checked": False,\n            "hint": f"维度检测超时（',
        '            "checked": True,\n            "hint": f"维度检测超时（',
        "test_a_slow_check_returns_an_honest_not_checked_result",
    ),
    (
        # exists=null 表示「未知」；改成 false 后界面会断言「本地模型缺失」。
        "M803 未知的本地模型状态被说成缺失（exists=false）",
        KB_API,
        '        data["local"] = {"model_dir": None, "exists": None}\n        data["dimension_check"] = {\n            "stored": None,\n            "current": None,\n            "consistent": True,\n            "count": 0,\n            "checked": False,\n            "hint": f"维度检测超时',
        '        data["local"] = {"model_dir": None, "exists": False}\n        data["dimension_check"] = {\n            "stored": None,\n            "current": None,\n            "consistent": True,\n            "count": 0,\n            "checked": False,\n            "hint": f"维度检测超时',
        "test_a_slow_check_returns_an_honest_not_checked_result",
    ),
    (
        # 重依赖回到模块顶层 → 任何一次 `from app.rag import indexing` 都要付
        # torch/chromadb 的导入钱（冷盘实测 34s）。
        "M804 重依赖回到 indexing 模块顶层（导入即拉起 torch）",
        INDEXING,
        "from langchain_core.documents import Document\n\nfrom ..core import get_logger",
        "import torch  # noqa: F401\nfrom langchain_core.documents import Document\n\nfrom ..core import get_logger",
        "test_importing_the_indexing_module_does_not_pull_heavy_runtimes",
    ),
    (
        # 重依赖搬进函数时漏了重建路径：顶层不再有 Chroma，
        # `python -m app.rag.indexing`（全量重建兜底口）会在 NameError 上直接退出。
        "M805 重建向量库依赖模块级 Chroma 导入（重依赖进函数后变成 NameError）",
        INDEXING,
        "    from langchain_chroma import Chroma\n\n    Chroma.from_documents(",
        "    Chroma.from_documents(",
        "test_rebuilding_the_vectorstore_resolves_chroma_within_the_function",
    ),
    # ---- 第 127 轮：跨副本账号状态缓存失效（W70）----
    (
        # 失效方不再推进共享版本号 → 副本 B 的「停用」在 A 上永远不生效，
        # 只能靠 TTL（默认 5 秒，配大了就是一小时）。
        "M806 失效账号状态时不推进跨副本版本号（其余副本只能等 TTL）",
        CORE_AUTH,
        "        shared_revision.bump()",
        "        pass",
        "test_a_disable_on_one_replica_reaches_the_other",
    ),
    (
        # 内存缓存自称共享 → 版本号核对整条被跳过，且**没有任何症状**。
        "M807 每进程一份的内存缓存自称共享（跨副本失效整条不生效）",
        CORE_CACHE,
        "    shared: bool = False",
        "    shared: bool = True",
        "test_a_per_process_backend_is_not_treated_as_shared",
    ),
    (
        # 版本号对不上也照用缓存 = 有版本号却不看，等于没修。
        "M808 版本号对不上时仍用本地缓存（有版本号却不看）",
        CORE_AUTH,
        "        if expected_rev is None or (wrapped and entry[\"_rev\"] == expected_rev):",
        "        if expected_rev is None or True:",
        "test_another_replicas_bump_drops_the_local_copy",
    ),
    (
        # 进程内记忆永不刷新 → 本副本第一次读到的版本号管一辈子，
        # 别的副本再怎么失效都看不见。
        "M809 版本号记忆永不刷新（别的副本的失效被吞掉）",
        CORE_SHARED_REVISION,
        '    if not force and _memo["value"] is not None and now - _memo["at"] < REFRESH_SECONDS:',
        '    if not force and _memo["value"] is not None:',
        "test_the_memo_expires_so_another_replicas_write_is_seen",
    ),
    (
        # `+1` 挪出跨进程锁 → 两个副本同时失效时互相盖掉一次。
        "M810 版本号 +1 不加跨进程锁（并发失效互相盖掉）",
        CORE_SHARED_REVISION,
        "    with exclusive_lock(Path(str(path) + _lock_suffix), timeout=10.0):\n"
        "        value = _read() + 1",
        "    if True:\n"
        "        value = _read() + 1",
        "test_the_bump_waits_for_a_held_lock",
    ),
    (
        # 坏文件直接抛出去 → 一个被截断的 JSON 把所有人的鉴权打挂。
        "M811 坏版本号文件直接抛出（坏文件把鉴权路径打挂）",
        CORE_SHARED_REVISION,
        "    except Exception as exc:  # noqa: BLE001\n"
        "        # 坏文件不能让鉴权路径失败：当 0 处理，最多多查一次库。\n"
        '        logger.warning("缓存版本号文件读不出来，按 0 处理: %s", exc)\n'
        "        return 0",
        "    except Exception as exc:  # noqa: BLE001\n"
        "        raise",
        "test_a_corrupt_revision_file_does_not_break_authentication",
    ),
    (
        # 未知参数被当成「没写参数」→ 拼错的开关照常跑全量并报绿（第 128 轮取证原状）。
        "M812 未知参数静默忽略（拼错的开关换回一个绿读数）",
        SCRIPT_CLI_GUARD,
        '        if arg.startswith("-"):\n            return f"未知参数 {arg}"',
        '        if arg.startswith("-"):\n            continue',
        "test_an_unknown_flag_is_rejected",
    ),
    (
        # 多余的位置参数静默忽略 → `verify_ui_walk.py http://a http://b` 只跑一个，
        # 调用方以为两个都量了。
        "M813 多余的位置参数静默忽略（只量了第一个却说全量）",
        SCRIPT_CLI_GUARD,
        "        if seen > positional:",
        "        if False:",
        "test_a_second_positional_argument_is_rejected",
    ),
    (
        # 会真删数据的脚本把参数门整个摘掉 → `--dryrun` 拼错 = 真删除。
        "M814 清理脚本摘掉参数门（想预览却真删了）",
        SCRIPT_CLEANUP_DATA,
        "    _rc = guard(sys.argv[1:], **_ARGS)",
        "    _rc = None",
        "test_a_typo_cannot_reach_main",
    ),
    (
        # 登记表与脚本漂移：BASE 位置参数被登记成 0 → 门 C/D 传进来的地址被当「多余参数」拒掉。
        "M815 浏览器尺子的位置参数登记漂移（BASE 被当成多余参数）",
        SCRIPT_VERIFY_UI_ASYNC,
        '"positional": 1}',
        '"positional": 0}',
        "test_each_script_declares_and_calls_the_guard",
    ),
    (
        # 门接上了、但接在模块级 `if _PW_NO_ENV: sys.exit(4)` 之后 → `--help` 和拼错的
        # 开关先撞退出码 4，把「参数错了」伪装成「没量成」（第 128 轮复查 --help 时抓到）。
        "M816 参数门被无环境退出抢先（拼错的开关拿到 4 而不是 2）",
        SCRIPT_VERIFY_UI_FORMATS,
        'if __name__ == "__main__":\n    from _cli_guard import guard',
        'if False:\n    from _cli_guard import guard',
        "test_each_script_declares_and_calls_the_guard or test_no_early_exit_runs_before_the_guard",
    ),
    (
        # 去重名单写控件标签「语言风格」而不是变量名「语气」→ 声明了 {{语气}} 的模板
        # 多渲染一套被 ctGenerate 覆盖掉、敲了不算的输入（第 128 轮实测 51/51 前抓到）。
        "M817 软参数去重名单写成控件标签（多出一套被丢弃的输入）",
        INDEX,
        "const fixed={'标题':1,'写作要点':1,'语气':1,'篇幅':1};",
        "const fixed={'标题':1,'写作要点':1,'语言风格':1,'篇幅':1};",
        "test_every_soft_control_variable_is_deduped",
    ),
    (
        # 被拒绝的请求不再计数 → 企业页看不到被挡了多少，也就看不出限流是否在工作。
        "M818 限流拒绝不计数（企业页只剩放行数）",
        RATE_LIMIT_MIDDLEWARE,
        "            rate_limit_metrics.record_rejected(scope)\n",
        "            pass\n",
        "test_metrics_follow_real_middleware_traffic",
    ),
    (
        # 放行不计数 → total_requests 只跟着拒绝走，正常流量读成 0（第 129 轮前的症状）。
        "M819 限流放行不计数（正常流量读成 0）",
        RATE_LIMIT_MIDDLEWARE,
        "        # 处理请求\n        rate_limit_metrics.record_allowed(scope)\n        response = await call_next(request)",
        "        # 处理请求\n        response = await call_next(request)",
        "test_metrics_follow_real_middleware_traffic",
    ),
    (
        # 企业接口退回「读一个空快照」→ 页面数字与真实流量脱钩（W47 的原状）。
        # 第 137 轮换成了 ``snapshot_cluster()``，锚点跟着改到新行；同文件同行的
        # 「退回本进程口径」由 M905 守。
        "M820 企业限流统计与真实流量脱钩",
        ENTERPRISE_API,
        '    config = get_config("rate_limit", {}) or {}\n'
        "    snapshot = rate_limit_metrics.snapshot_cluster()",
        '    config = get_config("rate_limit", {}) or {}\n'
        '    snapshot = {"total_requests": 0, "allowed_requests": 0, "rejected_requests": 0}',
        "test_enterprise_endpoints_read_the_middleware_source",
    ),
    (
        # 不做准入检查 → 熔断器永远不会拦请求，页面上的「打开」只是装饰（W73 的原状）。
        "M821 模型调用绕过熔断准入（打开也不拦）",
        RUNTIME_LLM,
        "            try:\n                breaker.before_call()\n            except CircuitBreakerOpenError as exc:",
        "            try:\n                pass\n            except CircuitBreakerOpenError as exc:",
        "test_breaker_trips_and_fast_fails_without_more_upstream_calls",
    ),
    (
        # 失败不记账 → 连续失败到不了阈值，熔断永远不打开。
        "M822 模型失败不记入熔断器（永远不打开）",
        RUNTIME_LLM,
        "                elif counts_as_failure:\n                    breaker.record_failure()",
        "                elif False:\n                    breaker.record_failure()",
        "test_breaker_trips_and_fast_fails_without_more_upstream_calls",
    ),
    (
        # 4xx 也记失败 → 用户输错一次参数就把整条模型上游熔断（把「请求错」当「上游坏」）。
        "M823 4xx 也计入熔断失败（请求错误熔断整条上游）",
        RUNTIME_LLM,
        "            counts_as_failure = status is None or status >= 500 or status == 429",
        "            counts_as_failure = True",
        "test_client_errors_do_not_trip_the_breaker",
    ),
    (
        # 配置里的 enabled 被忽略 → 想关熔断却关不掉，只能改代码。
        "M824 熔断开关被忽略（配置关不掉）",
        RUNTIME_LLM,
        '        if not block.get("enabled", True):',
        "        if False:",
        "test_disabled_config_keeps_calling_upstream",
    ),
    (
        # 成功不清零 → 断续的失败会被累加成连续失败，正常调用几次就误熔断。
        "M825 成功不清零失败计数（断续失败累加成熔断）",
        ENTERPRISE_CIRCUIT,
        "        # 重置失败计数\n        if self.state == CircuitState.CLOSED:\n            self.failure_count = 0",
        "        # 重置失败计数\n        if False:\n            self.failure_count = 0",
        "test_success_resets_failure_count",
    ),
    (
        # 界面读后端从不返回的键 → 熔断器的「失败 / 成功」两列永远是「—」（第 129 轮修掉）。
        "M826 熔断器页读不存在的字段（两列永远是破折号）",
        INDEX,
        "      const fails=b.failed_calls??b.failures??b.failure_count??0;",
        "      const fails=b.failures??b.failure_count??0;",
        "test_ui_reads_the_keys_the_apis_actually_return",
    ),
    (
        # 顶层恒报 healthy → 熔断已打开也显示「健康」（第 130 轮前的企业页原状）。
        "M827 企业健康顶层兜底成 healthy（熔断打开也报健康）",
        ENTERPRISE_API,
        '        "status": "degraded" if degraded else "healthy",',
        '        "status": "healthy",',
        "test_health_degrades_when_a_breaker_is_open",
    ),
    (
        # 队列能力已删却仍报 enabled → 健康表重新出现「未启用」的假组件。
        "M828 已删的消息队列重新冒充企业组件",
        ENTERPRISE_API,
        '        "message_queue": {\n            "enabled": False,',
        '        "message_queue": {\n            "enabled": True,',
        "test_health_only_lists_live_components",
    ),
    (
        # 审计落盘失败不算降级 → 日志写不进库了，健康页仍是绿的。
        "M829 审计落盘失败不算降级",
        ENTERPRISE_API,
        '            "status": "degraded" if audit_stats.get("persist_failures") else "healthy",',
        '            "status": "healthy",',
        "test_health_degrades_when_audit_persistence_fails",
    ),
    (
        # 指标读回已删的第二套实现 → 页面重新出现恒为 0 的数据库查询。
        "M830 企业指标读回已删的数据库实现",
        ENTERPRISE_API,
        '        "billing": usage_ledger.get_stats(),\n    }',
        '        "billing": usage_ledger.get_stats(),\n        "database": {},\n    }',
        "test_metrics_lists_only_live_sources",
    ),
    (
        # 总览恢复「数据库查询」假卡片 → 界面又显示一个永远为 0 的能力。
        "M831 总览恢复已删的数据库查询卡片",
        INDEX,
        '<div class="stat"><div class="k">审计日志</div><div class="v">${esc(audit.total??0)}</div>',
        '<div class="stat"><div class="k">数据库查询</div><div class="v">${esc(audit.total??0)}</div>',
        "test_overview_cards_read_only_live_keys",
    ),
    (
        # 工具 Schema 不再校验空名字 → 工具注册表会把「没有名字的工具」发给模型。
        "M832 工具 Schema 放弃非空校验",
        TOOLS_BASE,
        "    name: str = Field(..., min_length=1)",
        "    name: str = Field(...)",
        "test_schema_is_validated_against_an_empty_name",
    ),
    (
        # 工具执行异常重新按原类型冒泡 → 运行时失去结构化错误码。
        "M833 工具执行失败不再包成 ToolExecutionError",
        TOOLS_BASE,
        """            from ..runtime.errors import ToolExecutionError

            raise ToolExecutionError(
                f"工具 {name} 执行失败: {exc}",
                details={"tool": name, "error_type": type(exc).__name__},
            ) from exc""",
        "            raise exc",
        "test_tool_failure_is_wrapped_with_code_and_tool_name",
    ),
    (
        # 推送前跳过校验 → 不合规的 OTLP 载荷照样发给 collector。
        "M834 OTLP 导出不再校验载荷",
        OTLP_MODULE,
        """    problems = validate_otlp(payload)
    if problems:""",
        """    problems = []
    if problems:""",
        "test_invalid_payload_is_not_sent_and_reports_errors",
    ),
    (
        # 运行时不认识结构化的工具错误 → 回给模型的只剩一句字符串。
        "M835 运行时丢掉 ToolExecutionError 的结构化回执",
        RUNNER,
        '        if isinstance(exc, ToolExecutionError):',
        '        if False and isinstance(exc, ToolExecutionError):',
        "test_runner_turns_the_error_into_a_structured_result",
    ),
    (
        # 未认证返回业务错误码 → 401 的 body 说「参数错误」，按 code 分类的调用方读错层级。
        "M836 未认证响应改用参数错误码",
        AUTH_MW,
        '            return ExceptionFactory.unauthorized("未认证：请先登录").to_response(',
        '            return ExceptionFactory.business("未认证：请先登录").to_response(',
        "test_401_body_can_be_shown_to_the_user",
    ),
    (
        # 忘记带回「必须先改口令」标记 → 前端 403 后不知道该去哪一页。
        "M837 403 丢掉 must_change_password 标记",
        AUTH_MW,
        '            ).to_response(extra={"must_change_password": True})',
        "            ).to_response()",
        "test_an_admin_reset_blocks_the_existing_session",
    ),
    (
        # 限流改抛业务异常 → 429 变成 400，客户端不再退避。
        "M838 限流响应改用业务错误码",
        RATE_LIMIT_MW,
        "            return ExceptionFactory.rate_limited().to_response(",
        "            return ExceptionFactory.business().to_response(",
        "test_429_body_matches_the_shared_error_shape",
    ),
    (
        # 检索故障退回业务错误码 → 线路故障被当成请求参数错。
        "M839 检索失败退回业务错误码",
        KB_API,
        '        raise ExceptionFactory.retrieval_error(f"检索失败：{exc}")',
        '        raise ExceptionFactory.business(f"检索失败：{exc}")',
        "test_retrieval_failure_is_a_retrieval_error",
    ),
    (
        # extra 允许覆盖规范字段 → 中间件一个笔误就能造出「401 状态 + 400 语义」。
        "M840 extra 覆盖规范响应字段",
        EXCEPTIONS,
        "                body.setdefault(key, value)",
        "                body[key] = value",
        "test_extra_cannot_override_the_canonical_shape",
    ),
    (
        # 环境变量不再覆盖 host → 同一份镜像无法按部署指向不同 Chroma 服务。
        "M841 向量库忽略环境变量里的 host",
        VECTORSTORE_SETTINGS,
        '    env_host = _env("AF_CHROMA_HOST")',
        "    env_host = None",
        "test_env_wins_over_config",
    ),
    (
        # 模式拼错不再校验 → 静默按 local 跑，多副本各写一份目录。
        "M842 向量库模式拼错不再报错",
        VECTORSTORE_SETTINGS,
        "    if mode not in _MODES:",
        "    if False:",
        "test_unknown_mode_is_rejected_with_where_to_change_it",
    ),
    (
        # 端口范围放成 999999 → 70000 这类笔误要通过 bind 才报错，指向不明。
        "M843 向量库端口不再校验上限",
        VECTORSTORE_SETTINGS,
        "    if not 1 <= port <= 65535:",
        "    if not 1 <= port <= 999999:",
        "test_out_of_range_port_is_rejected",
    ),
    (
        # HTTP 模式仍给本地目录 → 远程配置被静默忽略，索引写回本进程。
        "M844 HTTP 模式仍用本地目录",
        INDEXING,
        '    if target.is_remote:\n        return {"client": _remote_client(target)}',
        '    if False:\n        return {"client": _remote_client(target)}',
        "test_http_mode_uses_the_shared_client_and_no_directory",
    ),
    (
        # 缓存键不再带连接目标 → 换 host 后继续用旧客户端查旧库。
        "M845 向量库缓存键丢掉连接目标",
        INDEXING,
        "    key = (name, id(embedding), target)",
        "    key = (name, id(embedding))",
        "test_switching_the_remote_host_rebuilds_the_client",
    ),
    (
        # 索引问题存储退回本地目录 → 多副本下只剩半套检索数据。
        "M846 索引问题存储退回本地目录",
        QUESTION_STORE,
        "            **chroma_connection(vectorstore_target()),",
        '            persist_directory="vectorstore",',
        "test_question_store_uses_the_same_connection",
    ),
    (
        # 配置写错时状态接口改为抛错 → 唯一能说明错在哪的入口自己 500。
        "M847 状态接口对向量库配置错误抛错",
        VECTORSTORE_SETTINGS,
        '    except ValueError as exc:\n        return {"mode": "invalid", "error": str(exc)}',
        "    except ValueError:\n        raise",
        "test_invalid_config_does_not_break_the_status_view",
    ),
    (
        # 启动链路不再检查多副本 → 本地向量库照常起，各副本静默分叉。
        "M848 启动不再拦截多副本本地向量库",
        MAIN_PY,
        "    ensure_vectorstore_shared_across_replicas(replicas)\n",
        "    pass\n",
        "test_startup_calls_the_replica_guard",
    ),
    (
        # 多副本检查不再看模式 → local 也当作已共享放行。
        "M849 多副本检查忽略向量库模式",
        VECTORSTORE_SETTINGS,
        "    if vectorstore_target().is_remote:",
        "    if True:",
        "test_two_replicas_with_a_local_store_fail_fast",
    ),
    # ---- 第 134 轮（W72）：运行态跨副本 ----
    (
        # 构造时丢掉外部传入的活跃登记 → 派生运行时各查各的，取消恒回「不存在」。
        "M850 运行时忽略外部传入的活跃登记",
        AGENT,
        "        self.active: Dict[str, RunContext] = active if active is not None else {}",
        "        self.active: Dict[str, RunContext] = {}",
        "test_cancel_reaches_a_locally_running_run",
    ),
    (
        # 不再挂共享取消探针 → 只认本进程的取消位，另一个副本的标记没人读。
        "M851 运行上下文不挂共享取消探针",
        AGENT,
        "        ctx.cancel_probe = lambda rid=ctx.run_id: cancel_requested_reason(rid)",
        "        ctx.cancel_probe = None",
        "test_a_shared_marker_reaches_a_running_local_run",
    ),
    (
        # 启动时不清理旧标记 → 上一次留下的取消会把新运行一上来就停掉。
        "M852 启动时不清理陈旧的取消标记",
        AGENT,
        "        clear_cancel(ctx.run_id)\n        self.active[ctx.run_id] = ctx",
        "        self.active[ctx.run_id] = ctx",
        "test_a_run_clears_its_marker_when_it_finishes",
    ),
    (
        # 收尾时不清理标记 → 同名 run_id 下次一启动就被判取消。
        "M853 运行收尾后不清理取消标记",
        AGENT,
        "            self.active.pop(ctx.run_id, None)\n            clear_cancel(ctx.run_id)",
        "            self.active.pop(ctx.run_id, None)",
        "test_a_shared_marker_reaches_a_running_local_run",
    ),
    (
        # 派生运行时不再共用单例的活跃登记 → 生产路径的取消永远找不到上下文。
        "M854 派生运行时另起一份活跃登记",
        RUNTIME_API,
        "        active=base.active,",
        "        active=None,",
        "test_derived_runtime_shares_the_active_registry",
    ),
    (
        # 取消只查本副本 → 本副本执行的运行收不到取消（第 134 轮取证的原缺陷）。
        "M855 取消接口只查本副本的活跃登记",
        RUNTIME_API,
        "    context = get_runtime().active.get(run_id)",
        "    context = None",
        "test_cancel_reaches_a_locally_running_run",
    ),
    (
        # 已结束的运行也写标记 → 同名 run_id 下次一启动就被判取消。
        "M856 给已结束的运行写取消标记",
        RUNTIME_API,
        '    if record is not None and record.status == "running":',
        "    if record is not None:",
        "test_cancel_does_not_write_a_marker_for_a_finished_run",
    ),
    (
        # 同一副本并发恢复不再挡住 → 两个上下文共用一个 run_id 互相覆盖。
        "M857 恢复时不拦本副本正在执行的运行",
        RUNTIME_API,
        "    if run_id in get_runtime().active:",
        "    if False:",
        "test_resume_rejects_a_locally_running_run",
    ),
    (
        # 标记文件名直接用 run_id → 任意字符（含路径分隔符）会写出目录。
        "M858 取消标记文件名直接用 run_id",
        RUN_SIGNALS,
        '    digest = hashlib.sha256(run_id.encode("utf-8")).hexdigest()[:32]',
        "    digest = run_id",
        "test_the_marker_file_name_does_not_leak_the_run_id",
    ),
    (
        # 坏标记按「没取消」处理 → 收到取消请求的运行继续烧 token。
        "M859 坏掉的取消标记按未取消处理",
        RUN_SIGNALS,
        '        return "取消标记不可读"',
        "        return None",
        "test_an_unreadable_marker_stops_the_run_anyway",
    ),
    (
        # 清理标记变成空操作 → 同名 run 下次一启动就被取消。
        "M860 清理取消标记变成空操作",
        RUN_SIGNALS,
        "        _marker_path(run_id).unlink()",
        "        pass",
        "test_a_cleared_marker_is_gone_for_the_other_process",
    ),
    (
        # 检查点忽略探针返回值 → 跨进程取消在位但运行照跑。
        "M861 检查点忽略共享取消探针的返回值",
        RUNTIME_CONTEXT,
        "            reason = self.cancel_probe()",
        "            reason = None",
        "test_shared_marker_stops_the_run_at_the_next_checkpoint",
    ),
    (
        # 检查点目录忽略环境变量 → 多副本各写各的目录，恢复必然 404。
        "M862 检查点目录忽略环境变量",
        CHECKPOINT_PY,
        '    return os.environ.get("AF_CHECKPOINT_DIR") or str(Path("data") / "checkpoints")',
        '    return str(Path("data") / "checkpoints")',
        "test_the_default_store_is_disk_backed_and_env_overridable",
    ),
    (
        # 显式目录被环境变量盖掉 → 测试/脚本指定的隔离目录失效。
        "M863 检查点忽略显式传入的目录",
        CHECKPOINT_PY,
        "        self.directory = Path(directory or default_checkpoint_dir())",
        "        self.directory = Path(default_checkpoint_dir())",
        "test_the_default_store_is_disk_backed_and_env_overridable",
    ),
    (
        # 提交不再判活任务 → 双副本各跑一份批量生成（模型费用翻倍）。
        "M864 批量生成不拦已在执行的任务",
        KB_API,
        '        if state.get("running") and not _batch_state_is_stale(state):',
        "        if False:",
        "test_a_running_task_blocks_a_submit_from_another_process",
    ),
    (
        # 进度更新不校验 token → 被接管的旧进程收尾时盖掉新任务进度。
        "M865 批量进度更新不校验运行令牌",
        KB_API,
        '        if state.get("run_token") != run_token:',
        "        if False:",
        "test_a_stale_heartbeat_is_taken_over_and_the_old_runner_is_fenced",
    ),
    (
        # 心跳过期不再判僵尸 → 进程被杀后永远「已有任务在执行」。
        "M866 批量任务心跳过期不再判僵尸",
        KB_API,
        "    return time.time() - last > _BATCH_STATE_STALE_SECONDS",
        "    return False",
        "test_a_stale_heartbeat_is_taken_over_and_the_old_runner_is_fenced",
    ),
    (
        # 状态接口暴露内部运行令牌 → 外部可伪造进度更新。
        "M867 批量状态接口暴露内部运行令牌",
        KB_API,
        '    state.pop("run_token", None)',
        "    pass",
        "test_progress_written_here_is_visible_to_another_process",
    ),
    (
        # 短期记忆忽略传入路径 → 生产入口退回进程内，换副本上下文就断。
        "M868 短期记忆忽略传入的共享路径",
        MEMORY_PY,
        "        self.path = Path(path) if path else None",
        "        self.path = None",
        "test_the_production_manager_persists_short_term_memory",
    ),
    (
        # 追加不拿跨进程锁 → 两个副本同时追加，后写的覆盖先写的。
        "M869 短期记忆追加不拿跨进程锁",
        MEMORY_PY,
        "            with exclusive_lock(lock_path, timeout=10.0):",
        "            if True:",
        "test_appends_take_the_cross_process_lock",
    ),
    (
        # 追加后不按窗口裁剪 → 共享文件越写越大，窗口上限形同虚设。
        "M870 短期记忆追加后不按窗口裁剪",
        MEMORY_PY,
        "                items = items[-self.memory.maxlen :]",
        "                items = items",
        "test_the_shared_window_keeps_only_the_latest_messages",
    ),
    (
        # 坏文件直接抛错 → 一条截断的 JSON 把对话上下文路径带崩。
        "M871 坏的短期记忆文件不再降级",
        MEMORY_PY,
        "        except (OSError, json.JSONDecodeError) as exc:\n"
        '            self.logger.warning(f"短期记忆文件不可读 {self.path}: {exc}")\n'
        "            return []",
        "        except (OSError, json.JSONDecodeError):\n"
        '            self.logger.warning(f"短期记忆文件不可读 {self.path}")\n'
        "            raise",
        "test_a_corrupt_file_degrades_to_empty_and_recovers",
    ),
    # ---- 第 135 轮：文档尺子盲区（W53） ----
    # 下面每条都把第 135 轮新开的判据退回旧行为，逐条对应一份守卫用例
    # （`tests/test_doc_reference_ruler.py` 的 R7/R8）。
    (
        # 无后缀引用不报 → 「`app/exceptions` 整包已删」这类引用又量不出来。
        "M872 文档尺子不报无后缀的失效包/模块",
        RULER_DOC_REFERENCES,
        '                    missing.append(f"{rel_doc}:{i + 1} {seg}（包/模块已不在）")',
        "                    pass",
        "test_a_missing_package_is_caught",
    ),
    (
        # 模块限定名不再剥最后的类名 → `app/core/config.Settings` 被当成不存在的文件。
        "M873 文档尺子不识别模块限定名",
        RULER_DOC_REFERENCES,
        "    m = _SYMBOL_TAIL.match(seg)",
        "    m = None",
        "test_a_module_qualified_name_resolves",
    ),
    (
        # 文档简写不兜底 .md → `docs/README` 这种正常写法被判失配。
        "M874 文档尺子不认省略后缀的文档简写",
        RULER_DOC_REFERENCES,
        '    if (root / f"{seg}.py").is_file() or (root / f"{seg}.md").is_file():',
        '    if (root / f"{seg}.py").is_file():',
        "test_doc_shorthand_resolves_to_the_md_file",
    ),
    (
        # 中文全角括号截断不按唯一前缀认回 → `docs/项目亮点（面试专用）.md` 判失配。
        "M875 文档尺子不认全角括号截断的唯一前缀",
        RULER_DOC_REFERENCES,
        "                            or _truncated_name_exists(seg, line[m.end():m.end() + 1], root)",
        "                            or False",
        "test_a_name_truncated_by_fullwidth_paren_is_resolved_by_unique_prefix",
    ),
    (
        # 通配前缀不跳过 → `tests/test_*.py` 被当成一个叫 `tests/test_` 的路径。
        "M876 文档尺子把通配前缀当具体路径",
        RULER_DOC_REFERENCES,
        '                if m.end() < len(line) and line[m.end()] == "*":\n'
        "                    continue",
        "                if False:\n"
        "                    continue",
        "test_a_glob_prefix_is_not_a_concrete_path",
    ),
    (
        # 表格行退回看邻行 → 上一行写「第 129 轮删除」，下一行的失效路径自动变白。
        "M877 文档尺子让表格行借邻行的删除说明",
        RULER_DOC_REFERENCES,
        "    if _is_table_row(lines[idx]):\n"
        "        return any(m in lines[idx] for m in EXEMPT_MARKS)",
        "    if False:\n"
        "        return any(m in lines[idx] for m in EXEMPT_MARKS)",
        "test_a_table_row_marker_does_not_exempt_the_next_row",
    ),
    (
        # 运行时按需创建的**文件**放行被撤 → `data/aihub.db` 这种正确写法被判失配。
        "M878 文档尺子不认运行时按需创建的文件",
        RULER_DOC_REFERENCES,
        "                    if seg in RUNTIME_CREATED_FILES or _exempt(lines, i):",
        "                    if _exempt(lines, i):",
        "test_a_runtime_created_file_is_allowed",
    ),
    (
        # 前缀多义时挑一份蒙混 → 判据变成猜测，歧义再也报不出来。
        "M879 文档尺子在前缀多义时不再报错",
        RULER_DOC_REFERENCES,
        "    return len(hits) == 1",
        "    return bool(hits)",
        "test_an_ambiguous_prefix_is_reported_instead_of_guessed",
    ),
    (
        # 正文豁免窗口放宽回后 2 行 → 隔一行的删除说明替无关条目说话。
        "M880 文档尺子的正文豁免窗口放宽到隔行",
        RULER_DOC_REFERENCES,
        "    for j in range(max(0, idx - 1), min(len(lines), idx + 2)):",
        "    for j in range(max(0, idx - 1), min(len(lines), idx + 3)):",
        "test_a_prose_marker_two_lines_away_does_not_exempt",
    ),
    (
        # 执行前不拿租约 → 两个副本同时跑同一个 run，各烧一份 token。
        "M881 运行时跳过跨副本租约直接执行",
        RUNTIME_AGENT,
        "        lease_token = acquire_lease(ctx.run_id, LEASE_TTL_SECONDS)",
        '        lease_token = "no-lease"',
        "test_a_held_lease_makes_the_runtime_refuse_to_start",
    ),
    (
        # 抢不到租约也继续跑 → 互斥只在日志里成立。
        "M882 抢不到租约时运行仍继续（不抛异常）",
        RUNTIME_AGENT,
        '            raise RuntimeLeaseHeld(f"运行 {ctx.run_id} 正在 {owner} 执行，租约未过期")',
        '            logger.debug(f"运行 {ctx.run_id} 正在 {owner} 执行，租约未过期")',
        "test_a_held_lease_makes_the_runtime_refuse_to_start",
    ),
    (
        # 结束后不放租约 → 同名 run 在 TTL 内无法再被恢复。
        "M883 运行结束不释放租约",
        RUNTIME_AGENT,
        "            release_lease(ctx.run_id, lease_token)",
        "            pass",
        "test_a_normal_run_releases_its_lease",
    ),
    (
        # 拿租约时无视未过期的他人租约 → 第二个执行者照样放行。
        "M884 拿租约时不看他人未过期的租约",
        RUNTIME_RUN_LEASE,
        "        if current is not None and _expires(current) > stamp:",
        "        if False:",
        "test_a_second_holder_is_refused",
    ),
    (
        # 只看有没有文件、不看有效期 → 一次崩溃就永久锁死。
        "M885 过期租约永不被接管",
        RUNTIME_RUN_LEASE,
        "        if current is not None and _expires(current) > stamp:",
        "        if current is not None:",
        "test_an_expired_lease_can_be_taken_over",
    ),
    (
        # 释放不校验令牌 → 晚到的旧持有者能删掉新持有者的租约。
        "M886 释放租约不校验令牌",
        RUNTIME_RUN_LEASE,
        '        if current.get("token") != token:',
        "        if False:",
        "test_release_only_works_for_the_owner",
    ),
    (
        # 续租不校验令牌 → 被接管的旧持有者把租约续成自己的。
        "M887 续租不校验令牌",
        RUNTIME_RUN_LEASE,
        '        if not current or current.get("token") != token:',
        "        if not current:",
        "test_refresh_extends_only_for_the_owner",
    ),
    (
        # 坏租约文件不再降级为已过期 → 解析异常把恢复路径整个打断。
        "M888 坏租约文件不再按已过期降级",
        RUNTIME_RUN_LEASE,
        "    except (OSError, json.JSONDecodeError) as exc:",
        "    except OSError as exc:",
        "test_a_corrupt_lease_does_not_block_forever",
    ),
    (
        # 被拒的副本顺手清取消标记 → 把正在跑的那份运行的止损标记删掉。
        "M889 抢不到租约的副本清掉运行者的取消标记",
        RUNTIME_AGENT,
        "            holder = lease_holder(ctx.run_id) or {}",
        "            clear_cancel(ctx.run_id)\n            holder = lease_holder(ctx.run_id) or {}",
        "test_a_refused_start_does_not_clear_the_owners_cancel_marker",
    ),
    (
        # 同步执行口把租约冲突报成 500 → 调用方分不清「可重试」和「服务坏了」。
        "M890 运行接口把租约冲突报成 500",
        # 第 139 轮重指：`arun(...)` 为带上归属参数拆成多行，旧文本整段不在了。
        # 锚到「运行接口的 409 出口」本身——那才是这条变异要守的东西。
        RUNTIME_API,
        "            owner_id=_actor_id(user),\n"
        "        )\n"
        "    except RuntimeLeaseHeld as exc:\n"
        "        raise HTTPException(status_code=409, detail=str(exc)) from exc",
        "            owner_id=_actor_id(user),\n"
        "        )\n"
        "    except RuntimeLeaseHeld as exc:\n"
        "        raise HTTPException(status_code=500, detail=str(exc)) from exc",
        "test_the_run_endpoint_returns_409_when_the_lease_is_held",
    ),
    (
        # 恢复口同样把租约冲突报成 500。
        "M891 恢复接口把租约冲突报成 500",
        RUNTIME_API,
        "        result = await runtime.aresume(run_id, task=request.task, budget=budget)\n"
        "    except RuntimeLeaseHeld as exc:\n"
        "        raise HTTPException(status_code=409, detail=str(exc)) from exc",
        "        result = await runtime.aresume(run_id, task=request.task, budget=budget)\n"
        "    except RuntimeLeaseHeld as exc:\n"
        "        raise HTTPException(status_code=500, detail=str(exc)) from exc",
        "test_the_resume_endpoint_returns_409_when_the_lease_is_held",
    ),
    (
        # SSE 把租约冲突混成普通流错误 → 前端无法提示「别的副本在跑」。
        "M892 流式接口把租约冲突混成普通流错误",
        RUNTIME_API,
        '            payload = {"code": "lease_held", "message": str(exc)}',
        '            payload = {"code": "stream_error", "message": str(exc)}',
        "test_the_stream_endpoint_reports_a_held_lease_as_an_event",
    ),
    (
        # 发出任何事件前就失败的运行不再上报 → 消费者永远等队列，SSE 挂死。
        "M893 流式运行启动前失败时不上报（消费者永久阻塞）",
        RUNTIME_AGENT,
        "                queue.put_nowait(exc)  # type: ignore[arg-type]",
        "                pass",
        "test_the_stream_does_not_hang_when_the_lease_is_held",
    ),
    (
        # 增量不并进共享合计 → 面板读到的「全站」其实只有最后落盘的那个副本。
        "M894 限流增量不并进共享合计",
        RATE_LIMIT_MW,
        '        merge_counts(totals, delta["totals"])',
        "        pass",
        "test_rate_limit_counts_merge_across_instances",
    ),
    (
        # 只并总数、不并分维度 → 页面按 scope 看仍是本进程那一份。
        "M895 限流的分维度增量不合并",
        RATE_LIMIT_MW,
        '        for scope, row in delta["by_scope"].items():  # type: ignore[union-attr]\n'
        "            merge_counts(\n"
        "                by_scope.setdefault(",
        '        for scope, row in delta["by_scope"].items():  # type: ignore[union-attr]\n'
        "            pass\n"
        "            _unused = (\n"
        "                by_scope.setdefault(",
        "test_rate_limit_counts_merge_across_instances",
    ),
    (
        # 写失败的增量不回灌待写队列 → 一次等锁超时就把这批请求从账上抹掉。
        "M896 落盘失败的增量不回灌待写队列",
        RATE_LIMIT_MW,
        '                merge_counts(self._pending["totals"], delta["totals"])  # type: ignore[arg-type]',
        "                pass",
        "test_unflushed_counts_survive_a_failed_write_without_double_counting",
    ),
    (
        # 合并时不登记心跳 → replicas_seen 永远是 0，面板说不出有几个副本在报数。
        "M897 合并增量时不登记副本心跳",
        RATE_LIMIT_MW,
        "        touch_instance(data, instance)\n        prune_instances(data)",
        "        pass",
        "test_rate_limit_counts_merge_across_instances",
    ),
    (
        # 读面板时不补心跳 → 空闲副本从「在报数的副本」里消失，副本数被少报。
        "M898 回答面板时不补自己的心跳",
        RATE_LIMIT_MW,
        "        if not self.flush():\n"
        "            # 没有增量可写（或写失败）时也登记一次心跳：正在回答面板的副本",
        "        if False and not self.flush():\n"
        "            # 没有增量可写（或写失败）时也登记一次心跳：正在回答面板的副本",
        "test_stale_instance_drops_out_of_replica_count_but_keeps_its_counts",
    ),
    (
        # 心跳过期判定摘掉 → 早已退出的副本仍算「在报数」，副本数虚高。
        "M899 过期心跳仍算在报数的副本",
        CORE_CLUSTER_STATS,
        "        if age <= stale_seconds:",
        "        if True:",
        "test_stale_instance_drops_out_of_replica_count_but_keeps_its_counts",
    ),
    (
        # 心跳行永不清理 → 共享文件里的死副本行无限累积。
        "M900 超期的心跳行不再清理",
        CORE_CLUSTER_STATS,
        "        if now - updated_at > PRUNE_AFTER_SECONDS:",
        "        if False:",
        "test_old_heartbeat_rows_are_pruned_on_publish",
    ),
    (
        # 读坏统计文件改为抛错 → 观测数据的一个残缺字节打断整个请求路径。
        "M901 读坏的共享统计文件不再按空文件降级",
        CORE_CLUSTER_STATS,
        '        except Exception as exc:  # noqa: BLE001\n'
        '            logger.warning("共享统计文件读取失败（%s），按空文件继续: %s", self.path, exc)\n'
        "            return {}",
        '        except Exception as exc:  # noqa: BLE001\n'
        '            logger.warning("共享统计文件读取失败（%s），按空文件继续: %s", self.path, exc)\n'
        "            raise",
        "test_corrupt_shared_file_is_repaired_not_fatal",
    ),
    (
        # 熔断计数不求和 → 「全站失败数」只剩一个副本的。
        "M902 熔断器计数不求和",
        ENTERPRISE_CIRCUIT,
        "                    target[key] += int(stats.get(key, 0))",
        "                    pass",
        "test_breaker_snapshots_sum_counts_and_report_the_worst_state",
    ),
    (
        # 合并状态不取最坏 → 任一副本已打开上游时面板仍写 closed。
        "M903 熔断合并状态不取最坏",
        ENTERPRISE_CIRCUIT,
        '                target["state"] = "open"',
        "                pass",
        "test_breaker_snapshots_sum_counts_and_report_the_worst_state",
    ),
    (
        # 读全站视图前不发布本进程快照 → 刚重置/刚注册的熔断器要等一个 5 秒周期才出现。
        "M904 读熔断全站视图前不发布本进程快照",
        ENTERPRISE_CIRCUIT,
        "        self.publish()\n        payload = self._shared.read()",
        "        payload = self._shared.read()",
        "test_cluster_endpoints_report_the_shared_view",
    ),
    (
        # 限流端点退回本进程快照 → 又变成「读哪台副本猜哪台」，与 shared/scope 字段自相矛盾。
        "M905 限流端点读回本进程视图",
        ENTERPRISE_API,
        "    snapshot = rate_limit_metrics.snapshot_cluster()",
        "    snapshot = rate_limit_metrics.snapshot()",
        "test_enterprise_endpoints_read_the_middleware_source",
    ),
    (
        # 熔断端点不再返回 cluster 口径 → 界面无法交代「几个副本在报数、重置只管本机」。
        "M906 熔断端点丢掉全站口径",
        ENTERPRISE_API,
        '        "cluster": {\n'
        '            "shared": cluster["shared"],\n'
        '            "scope": cluster["scope"],\n'
        '            "replicas_seen": cluster["replicas_seen"],\n'
        '            "stale_after_seconds": cluster["stale_after_seconds"],\n'
        "        },",
        '        "cluster": {},',
        "test_cluster_endpoints_report_the_shared_view",
    ),
    (
        # 第 138 轮 W77：企业治理整组的路由级门撤掉 → 普通用户能读 RBAC 角色、
        # 审计日志、计费与熔断视图。接线与声明两份清单立刻分叉。
        # 第 628 轮：企业治理的门从「router 整组」改成「逐条接口」（审计日志按参考站
        # 对所有登录用户开放），变异靶子跟着换到那条写接口上。
        "M907 企业治理的写接口不再要求管理员",
        ENTERPRISE_API,
        '@router.post("/rbac/assign", summary="分配角色", dependencies=[Depends(require_admin)])',
        '@router.post("/rbac/assign", summary="分配角色")',
        "test_the_protected_routes_are_exactly_the_declared_ones",
    ),
    (
        # 对话日志读的是**所有人**的问答正文与标注，路由级门一撤就是全站内容泄露。
        "M908 对话日志路由不再整组要求管理员",
        LOGS_API,
        'prefix="/api/logs", tags=["对话日志"], dependencies=[Depends(require_admin)]',
        'prefix="/api/logs", tags=["对话日志"]',
        "test_the_protected_routes_are_exactly_the_declared_ones",
    ),
    (
        # 第 138 轮这条钉的是「列表接口退回对所有登录用户开放（读全站内容）」。
        # 第 140 轮 W90 把形状从「锁」换成「过滤」，于是同一条判据跟着换靶子：
        # 现在最坏的回归不是忘了挂门，而是**忘了带归属条件** ——
        # 接口照样 200，响应形状一字不变，只是 every 用户看到 every 运行。
        "M909 运行列表接口不再带归属条件（普通用户读到全站）",
        RUNTIME_API,
        "    owner_id, scope = _reader_scope(user)\n    runtime = get_runtime()",
        '    owner_id, scope = (None, "all")\n    runtime = get_runtime()',
        "test_a_normal_users_list_contains_only_their_own_runs",
    ),
    (
        # 人工审核队列是跨用户的治理面：入口虽然还藏在 admin 页里，
        # 接口门一撤就等于「只要会拼 URL 就能读别人的待审内容」。
        "M910 待审核列表接口不再要求管理员",
        ADVANCED_API,
        '@router.get("/review/pending", summary="获取待审核列表", dependencies=[Depends(require_admin)])',
        '@router.get("/review/pending", summary="获取待审核列表")',
        "test_every_admin_route_answers_403_to_a_normal_user",
    ),
    (
        # 收口助手被写死成「永远是管理员」：登记表的名单、按钮 id 一条没变，
        # 静态按钮却全部对普通用户摆着 —— 这条补上「只看名单不看语义」的盲区。
        "M912 静态按钮收口助手不再读角色",
        INDEX_HTML,
        "  const ok=afIsAdmin();",
        "  const ok=true;",
        "test_the_hide_helper_itself_is_role_driven",
    ),
    (
        # 知识库「重新入库失败文档」的 id 改了名：afHideNonAdmin 名单里还是老名字，
        # $(id) 取不到元素 → 按钮藏不住，而模板与 init 各自看起来都没问题。
        "M913 重新入库按钮改名后收口名单没跟上",
        INDEX_HTML,
        '<button class="btn ghost sm" id="kbBtnReindex" onclick="kbReindex()">',
        '<button class="btn ghost sm" id="kbBtnReindexAll" onclick="kbReindex()">',
        "test_hide_guard_is_applied_in_init",
    ),
    (
        # 工具页 init 里丢掉一次 afHideNonAdmin 调用 → 「新建自定义工具」回到普通用户面前。
        "M914 工具页 init 不再收新建按钮",
        INDEX_HTML,
        "function(){afHideNonAdmin('toolBtnNew');segInit('toolSeg')",
        "function(){segInit('toolSeg')",
        "test_hide_guard_is_applied_in_init",
    ),
    (
        # 登记表被删一行（代码里的收口还在，声明没了）：扫描器立刻报
        # 「有调用点没登记」，逼着改代码的人回来写清收口方式，而不是悄悄放行。
        "M915 技能重载调用点的收口登记被删",
        TEST_ROLE_VISIBILITY,
        '    ("POST /api/skills/reload", "skReload"): [("hide", "skBtnReload")],\n',
        "",
        "test_every_admin_call_site_is_registered",
    ),
    (
        # 第 138 轮 W78：健康检查把数据库/缓存探针指向「/api 下的 monitor 目录」——
        # 那个前缀从来没在路由表上存在过（monitor 裸挂在应用根上），
        # 用户/运维照抄就是一次 404。锚点把假地址放回去，对表核对立刻红。
        # 新文本用 `+` 拼出来：写成连起来的字面量，本脚本自己会被
        # `test_the_phantom_prefix_is_gone_everywhere` 扫成命中。
        "M916 企业健康检查的探针地址又变回不存在的四段路径",
        ENTERPRISE_API,
        '        "database_cache_probes": ["/health", "/ready"],',
        '        "database_cache_probes": ["/api/" + "monitor/health", "/api/" + "monitor/ready"],',
        "test_the_cited_probe_paths_are_real_routes",
    ),
    (
        # 尺子自己失明：待扫前缀改成大小写不一致的串，全仓扫描从此永不命中，
        # 「没有失效地址」这句话又变成只会说没问题的那把尺子（第 135 轮的判据）。
        "M917 幽灵地址扫描器的待扫前缀改成永不命中的串",
        TEST_READY_PROBE,
        '    _CITED = "/api/" + "monitor/"',
        '    _CITED = "/API/" + "monitor/"',
        "test_the_scanner_actually_recognises_a_phantom_citation",
    ),
    (
        # 第 138 轮：把尺子的首屏登录改回「会话中途 401 的模态框」。
        # 这正是本轮单跑时踩到的坑——登录墙之前应用根本不启动，
        # 等待必然 30 秒超时、整把尺子退 1，而**静态读代码看不出毛病**。
        "M918 权限尺子的首屏登录改回中途模态框",
        PERM_RULER,
        '        page.fill("#afGateUser", u)',
        '        page.fill("#afLU", u)',
        "test_no_ruler_logs_in_through_the_mid_session_modal",
    ),
    (
        # 同族的第二种烂法：登录墙还留着，但「应用已启动」的等待被挪回登录之前
        # （reset_session 里）。存在性检查全绿，顺序才是病根 —— 故判据看先后。
        "M919 权限尺子在登录墙之前就等「应用已启动」",
        PERM_RULER,
        "        page.wait_for_timeout(500)\n\n    def login_ui(u, pw):",
        "        page.wait_for_function(\"() => typeof curPageId !== 'undefined' && !!curPageId\", timeout=30000)\n"
        "        page.wait_for_timeout(500)\n\n    def login_ui(u, pw):",
        "test_the_boot_wait_comes_after_the_gate_submit",
    ),
    (
        # 第 138 轮：放行表「过期」的判据挪回本机磁盘。
        # `data/` 整棵是 gitignore 的产物目录，跑过应用的本机都有它，
        # 按本机判 = 任何运行时放行都会被判过期，守卫在正常机器上长红、
        # 在全新克隆上又永远不触发 —— 两头都不对，所以钉住判据方向。
        "M920 放行表过期判据退回「git 索引」之外（列出全仓当成每个目录都入库）",
        TEST_DOC_RULER,
        '        ["git", "ls-files", "--", f"{rel_dir}/"],',
        '        ["git", "ls-files", "--"],',
        "test_the_staleness_predicate_joins_the_repo_not_the_local_disk",
    ),
    # ------------------- 第 139 轮（W88 运行归属）----------------------------- #
    # 取证（真服务 + 两个真实普通账号）：用户 B 拿用户 A 的 run_id
    #   POST /runs/{id}/cancel → **200 cancelled=true**（真把别人的运行停了）
    #   POST /runs/{id}/resume → 404（当时只因「没有检查点」侥幸挡住）
    # 这一族变异守的就是「围栏的每一环」：写库、读回、判定顺序、无主口径。
    (
        # 无主（老数据 / 评测自跑）被当成公有：一次加字段把所有历史运行敞开。
        "M921 无主运行对任何登录用户敞开",
        RUNTIME_API,
        "    owner = record.owner_id\n"
        "    if owner is None:\n"
        "        raise ExceptionFactory.forbidden(",
        "    owner = record.owner_id\n"
        "    if owner is None:\n"
        "        return\n"
        "        raise ExceptionFactory.forbidden(",
        "test_an_unowned_run_refuses_a_normal_user",
    ),
    (
        # 主人比对被摘掉 —— 整轮修复退化回「知道 run_id 就能操作」。
        "M922 主人不符也放行",
        RUNTIME_API,
        '    if owner != _actor_id(user):\n        raise ExceptionFactory.forbidden(f"运行 {run_id} 不属于你',
        '    if owner != _actor_id(user) and False:\n        raise ExceptionFactory.forbidden(f"运行 {run_id} 不属于你',
        "test_a_stranger_cannot_cancel_someone_elses_run",
    ),
    (
        # 围栏挪到动作之后：被拒的取消请求仍然把别人的运行停掉了。
        "M923 取消口不再先验归属",
        RUNTIME_API,
        "    _require_run_control(run_id, user)\n    context = get_runtime().active.get(run_id)",
        "    context = get_runtime().active.get(run_id)",
        "test_a_refused_cancel_does_not_touch_the_active_context",
    ),
    (
        # 围栏挪到 409 之后：陌生人能从状态码探出「这条运行还活着」。
        "M924 恢复口把归属判定挪到本机冲突之后",
        RUNTIME_API,
        '    _require_run_control(run_id, user)\n    if run_id in get_runtime().active:',
        '    if run_id in get_runtime().active:\n'
        '        raise HTTPException(status_code=409, detail=f"运行 {run_id} 正在本副本执行，不能同时恢复")\n'
        "    _require_run_control(run_id, user)\n    if run_id in get_runtime().active:",
        "test_a_refused_resume_does_not_report_the_local_conflict",
    ),
    (
        # 收尾无条件写 owner：别的副本不带身份收尾时把主人清成空。
        "M925 无身份的收尾把主人清成空",
        RUNTIME_AGENT,
        '                if record.owner_id is not None:\n                    payload["owner_id"] = record.owner_id',
        '                payload["owner_id"] = record.owner_id',
        "test_finishing_without_identity_does_not_erase_the_owner",
    ),
    (
        # 从库还原时丢归属：跨副本取消会把真主人判成「无主，仅管理员」。
        "M926 从数据库还原运行丢掉归属",
        RUNTIME_AGENT,
        '            strategy=data["strategy"],\n            owner_id=data.get("owner_id"),',
        '            strategy=data["strategy"],',
        "test_a_record_loaded_from_the_database_keeps_its_owner",
    ),
    (
        # 接手恢复的副本不回填主人（内存记录变无主）。
        "M927 接手执行的副本不回填原主人",
        RUNTIME_AGENT,
        "            owner_id=ctx.owner_id if ctx.owner_id is not None else self._owner_from_db(ctx.run_id),",
        "            owner_id=ctx.owner_id,",
        "test_a_replica_that_takes_over_without_identity_still_knows_the_owner",
    ),
    (
        "M928 运行列表还原时丢掉归属",
        RUNTIME_AGENT,
        '                        strategy=data["strategy"],\n                        owner_id=data.get("owner_id"),',
        '                        strategy=data["strategy"],',
        "test_the_run_list_carries_the_owner",
    ),
    (
        "M929 AgentRun 序列化漏掉归属字段",
        AGENT_RUN_MODEL,
        '            "run_id": self.run_id,\n            "owner_id": self.owner_id,',
        '            "run_id": self.run_id,',
        "test_a_record_loaded_from_the_database_keeps_its_owner",
    ),
    (
        # 归属列一旦声明成 NOT NULL，无主运行（老数据 / 评测自跑）就写不进库。
        # **实测（本轮）**：把这条锚到行为用例上会「存活」——库里这张表是**迁移**建的
        # （0003 加的是可空列），模型里的 nullable 不落到已存在的表上，
        # 所以这个缺陷只有「声明本身」的守卫量得到，锚点因此指那条用例。
        "M930 归属列声明成非空（无主运行写不进库）",
        AGENT_RUN_MODEL,
        "    owner_id = Column(Integer, nullable=True, index=True)",
        "    owner_id = Column(Integer, nullable=False, index=True)",
        "test_the_model_declares_an_indexed_nullable_owner",
    ),
    (
        # 鉴权关闭也按身份拦：把安全修复变成默认配置下的故障。
        "M931 鉴权关闭时仍按归属拦人",
        RUNTIME_API,
        "    if not auth_enabled() or not user:\n        return",
        "    if not user:\n        return",
        "test_the_gate_is_open_when_auth_is_disabled",
    ),
    (
        "M932 删掉管理员旁路（运维救不了火）",
        RUNTIME_API,
        '    if user.get("is_admin"):\n        return',
        "    if False:\n        return",
        "test_an_admin_may_control_any_run",
    ),
    (
        # 「读不出」降级成放行：一次解析故障就变成一次越权。
        "M933 运行记录读不出时直接放行控制请求",
        RUNTIME_API,
        '    except RunRecordUnreadable as exc:\n'
        '        raise ExceptionFactory.database_error(f"运行记录 {run_id} 读取失败：{exc}") from exc\n'
        "    if record is None:\n        return\n    owner = record.owner_id",
        "    except RunRecordUnreadable:\n        return\n    if record is None:\n        return\n    owner = record.owner_id",
        "test_an_unreadable_record_reports_a_database_error_not_forbidden",
    ),
    (
        "M934 运行接口不再从 Token 取身份",
        RUNTIME_API,
        "            owner_id=_actor_id(user),\n        )",
        "        )",
        "test_a_run_started_by_a_user_records_that_user_as_the_owner",
    ),
    (
        # SSE 是前端跑智能体的主路径，漏了身份 → 页面上跑出来的运行全是无主。
        "M935 流式接口不再从 Token 取身份",
        RUNTIME_API,
        "    owner_id = _actor_id(user)\n\n    async def event_source():",
        "\n    async def event_source():",
        "test_a_streamed_run_records_its_owner_too",
    ),
    # ------------------- 第 140 轮（W90 归属决定读取视野）-------------------- #
    # 取证（真服务 + 两个真实普通账号，.iteration-refinement/r140_w90_*.log）：
    #   修前  普通用户 GET /api/runtime/runs → 403；任何「我的运行」路径 → 404
    #         （他连自己跑过什么都读不到 —— 第 138 轮收口的代价）
    #   修后  bob 列表 total=1 / scope=mine、alice total=1、admin scope=all total=3；
    #         bob 打别人的详情/链路/事件一律 404；admin 打 bob 的详情 200；
    #         bob POST …/trace/export → 403（外送仍要管理员）。
    # 这一族变异钉的是「过滤是否还在、两侧是否成对、口径是否只有一处说了算」。
    (
        # 只筛列表不筛统计：普通用户下面一屏是自己的运行，顶上还写着全站成功率。
        "M936 统计不再跟着列表一起按归属筛",
        RUNTIME_API,
        "    agg = get_runtime().registry.stats(status=status, q=q, owner_id=owner_id, report=report)",
        "    agg = get_runtime().registry.stats(status=status, q=q, report=report)",
        "test_the_list_and_the_statistics_describe_the_same_set",
    ),
    (
        # 读取面回 403：等于替陌生人确认「这个 run_id 真的存在」（run_id 是可枚举短串）。
        "M937 别人的运行在读取面回 403（变成判存器）",
        RUNTIME_API,
        "    if owner_id is not None and record.owner_id != owner_id:\n"
        '        raise HTTPException(status_code=404, detail=f"运行不存在: {run_id}")',
        "    if owner_id is not None and record.owner_id != owner_id:\n"
        '        raise HTTPException(status_code=403, detail="这不是你的运行")',
        "test_a_stranger_reads_someones_run_as_not_found",
    ),
    (
        # 无主行（升级前的历史运行）被当成公有：一次「补 NULL 判断」把它敞开。
        "M938 无主运行在读取面被当成公有",
        RUNTIME_API,
        "    if owner_id is not None and record.owner_id != owner_id:\n"
        '        raise HTTPException(status_code=404, detail=f"运行不存在: {run_id}")',
        "    if owner_id is not None and record.owner_id is not None and record.owner_id != owner_id:\n"
        '        raise HTTPException(status_code=404, detail=f"运行不存在: {run_id}")',
        "test_an_unowned_run_is_invisible_to_a_normal_user_but_not_to_an_admin",
    ),
    (
        # 「没身份」退化成「给全部」：默认口径一翻，任何漏传 user 的调用点都是全站读取口。
        "M939 鉴权开启却取不到身份时默认读到全站",
        RUNTIME_API,
        '    if not user:\n        raise ExceptionFactory.unauthorized("读取运行记录需要先登录")',
        "    if not user:\n        return None",
        "test_a_logged_in_reader_never_gets_the_admin_scope",
    ),
    (
        # 管理员不再看全站，而 scope 仍由服务端说 —— 运维面的口径会立刻说谎。
        "M940 管理员的读取视野也被收窄",
        RUNTIME_API,
        '    if _is_admin_reader(user):\n        return None, "all"',
        '    if _is_admin_reader(user):\n        return _owner_scope(user), "mine"',
        "test_an_admin_reading_the_same_route_sees_every_run",
    ),
    (
        # 鉴权关闭时「能不能读全站」的判定被摘掉：条件仍不给（None）但标签变成 mine，
        # 单机模式的运行追踪页会写着「我的运行」而实际空着 —— 口径与数据分家。
        "M941 鉴权关闭时的全站视野判定被摘掉（口径说谎）",
        RUNTIME_API,
        "    return (not auth_enabled()) or bool(user and user.get(\"is_admin\"))",
        "    return bool(user and user.get(\"is_admin\"))",
        "test_the_list_returns_everything_when_auth_is_disabled",
    ),
    (
        # 内存侧筛选被摘：刚跑完还没翻页的运行（在内存里）对所有人可见。
        "M942 内存筛选不再排除别人的运行",
        RUNTIME_AGENT,
        "        if owner_id is not None and record.owner_id != owner_id:\n            return False",
        "        if owner_id is not None and False:\n            return False",
        "test_a_normal_users_list_contains_only_their_own_runs",
    ),
    (
        # SQL 侧筛选被整段摘掉：库里的历史行——包括无主的——整片敞开。
        # （先前这里改成 `AgentRun.id.isnot(None)` 想表达「永真条件」，但模型的主键叫
        # `run_id`、根本没有 `id`，属性访问在 `_apply_db_filters` 里抛错，被 `list()`
        # 的宽 except 吞掉后退化成「只读内存」，测试反而全绿 —— 变异自己没生效。
        # 教训：条件型变异必须用**文件里真实存在**的符号，否则改成纯删除。）
        "M943 数据库筛选不再排除别人的运行",
        RUNTIME_AGENT,
        "        if owner_id is not None:\n            query = query.filter(AgentRun.owner_id == owner_id)\n",
        "",
        "test_an_unowned_run_is_invisible_to_a_normal_user_but_not_to_an_admin",
    ),
    (
        # 统计的内存合并漏掉归属条件：API 侧传了、聚合层自己少传一个参数，
        # 于是「列表 1 条 / 统计 2 条」这种半修状态照样能全绿。
        "M944 统计合并内存记录时漏掉归属条件",
        RUNTIME_AGENT,
        "            if rid in seen or not self._matches(rec, status, q, owner_id):",
        "            if rid in seen or not self._matches(rec, status, q):",
        "test_the_list_and_the_statistics_describe_the_same_set",
    ),
    (
        # 范围文案写死成「全部运行」：登记表、扫描器、后端一条没变，
        # 普通用户读的仍是自己的数据，但屏幕上说的是全站口径。
        "M945 运行追踪页的范围文案写死",
        INDEX_HTML,
        "function trScopeText(){return trScopeKind==='mine'?'我的运行':'全部运行';}",
        "function trScopeText(){return '全部运行';}",
        "test_both_scopes_have_wording",
    ),
    (
        # 前端不再读响应里的 scope（改回自己判角色 / 干脆不判）：
        # 收口登记表看不出问题，取值链却断了（第 140 轮的「口径只有一处说了算」）。
        "M946 列表不再把服务端 scope 落到页面状态",
        INDEX_HTML,
        "    trScopeKind=d.scope||'all';",
        "    trScopeKind='all';",
        "test_scope_wording_comes_from_the_server",
    ),
    (
        # 空态不再区分「没跑过」与「历史运行无归属」：把本轮的诚实成本说成功能坏了。
        "M947 空态不再说明历史运行没有归属",
        INDEX_HTML,
        "  const noneMsg=trScopeKind==='mine'\n"
        "    ?'你还没有运行记录。升级前的历史运行没有归属标记，不在这里显示，需要时请找管理员。'\n"
        "    :'暂无运行记录';",
        "  const noneMsg='暂无运行记录';",
        "test_empty_state_names_the_two_causes",
    ),
    (
        # 归属表的判据自己也钉住：删掉一条登记 = 那个调用点从此没有守卫。
        "M949 归属读取面的调用点登记被删",
        TEST_ROLE_VISIBILITY,
        '    ("GET /api/runtime/runs", "trLoad"): [("page", "tracing"), ("scope", "tracing", "d.scope")],\n',
        "",
        "test_every_scoped_call_site_is_registered",
    ),
    (
        # 收口方向被写反（管理员页也算收住）：这条判据一失效，M948 那种回归就没人拦。
        "M950 归属表的 page 收口不再要求页面可见",
        TEST_ROLE_VISIBILITY,
        "            if pid in admin_pages:\n"
        "                bad.append(\n"
        '                    f"{key} ← {owner}()：页面 {pid} 在 NAV 上是管理员页，"',
        "            if False:\n"
        "                bad.append(\n"
        '                    f"{key} ← {owner}()：页面 {pid} 在 NAV 上是管理员页，"',
        "test_the_page_predicate_rejects_an_admin_page",
    ),
    (
        # 后端清单少登一条归属读接口：收口面积从「锁 + 过滤」缩回一半，
        # 而两条清单各自看都还自洽 —— 只有并集下限量得出来。
        "M951 权限清单漏登一条按归属过滤的读接口",
        TEST_PERMISSIONS,
        '            "GET /api/runtime/runs/{run_id}/events",\n',
        "",
        "test_every_governance_read_is_classified",
    ),
    # ---------------- 第 141 轮：历史读不出必须说「读不出」（W91） ----------------
    (
        # 列表的降级只留日志、不上报：接口仍回 200 + 不完整清单，界面显示「你还没有运行记录」。
        "M952 列表读不出历史时不再上报",
        RUNTIME_AGENT,
        '            logger.warning(f"读取历史运行列表失败: {exc}")\n            self._mark_history_unreadable(report, exc)',
        '            logger.warning(f"读取历史运行列表失败: {exc}")',
        "test_list_reports_the_failure_alongside_partial_rows",
    ),
    (
        # 总数同样要上报：分页器上的「一共 N 条」只数得到内存那几条时，必须有人知道。
        "M953 统计总数读不出时不再上报",
        RUNTIME_AGENT,
        '            logger.warning(f"统计运行总数失败: {exc}")\n            self._mark_history_unreadable(report, exc)',
        '            logger.warning(f"统计运行总数失败: {exc}")',
        "test_count_reports_the_failure_too",
    ),
    (
        # 统计口的 available=False 已经有了，但原因不再随结果出去 → 界面只能说「暂不可用」。
        "M954 聚合统计读不出时不再带上原因",
        RUNTIME_AGENT,
        '            logger.warning(f"聚合运行统计失败: {exc}")\n            self._mark_history_unreadable(report, exc)\n            return agg',
        '            logger.warning(f"聚合运行统计失败: {exc}")\n            return agg',
        "test_stats_failure_reason_reaches_the_report",
    ),
    (
        # 上报助手被掏空成「写 None」：调用点一条没改，字段永远说「没故障」。
        "M955 上报助手把原因写成空值（判据永不成立）",
        RUNTIME_AGENT,
        '        from app.core.exceptions import sanitize_public_message\n\n'
        '        report["history_error"] = sanitize_public_message(\n'
        '            f"{type(exc).__name__}: {exc}", with_note=False\n'
        "        )",
        '        report["history_error"] = None',
        "test_api_exposes_history_available_and_the_reason",
    ),
    (
        # 接口把可用性写成常量 True：注册表照常上报，谎话改在最后一米。
        "M956 接口把 history_available 写死成 True",
        RUNTIME_API,
        '        "history_available": history_error is None,',
        '        "history_available": True,',
        "test_api_exposes_history_available_and_the_reason",
    ),
    (
        # 接口不下发原因：界面只剩「读不出来」四个字，运维与用户都无从判断是哪一处坏了。
        "M957 列表接口丢掉原因字段",
        RUNTIME_API,
        '        "history_error": history_error,\n        "runs": [r.to_dict() for r in records],',
        '        "runs": [r.to_dict() for r in records],',
        "test_api_exposes_history_available_and_the_reason",
    ),
    (
        # 统计接口丢掉原因（列表改了、统计没改 = 半修）。
        "M958 统计接口丢掉不可用原因",
        RUNTIME_API,
        '    return {"scope": scope, "owner_id": owner_id, **agg, "history_error": report.get("history_error")}',
        '    return {"scope": scope, "owner_id": owner_id, **agg}',
        "test_api_stats_carries_the_reason",
    ),
    (
        # 前端不读服务端的标记：接口全对，屏幕上仍是空态。
        "M959 前端不再读服务端的「历史是否读得出」",
        INDEX_HTML,
        "    trHistErr=d.history_available===false?(d.history_error||'未知原因'):'';",
        "    trHistErr='';",
        "test_unreadable_history_is_not_shown_as_empty",
    ),
    (
        # 读不出时空态没有被排除：同一屏同时出现「历史读不出来」和「你还没有运行记录」。
        "M960 读不出历史时空态没有被排除",
        INDEX_HTML,
        "  const body=rows||`${histBox?'' : `<div class=\"empty\">${trFilterQuery()?'没有符合条件的'+trScopeText():noneMsg}</div>`}`;",
        "  const body=rows||`<div class=\"empty\">${trFilterQuery()?'没有符合条件的'+trScopeText():noneMsg}</div>`;",
        "test_unreadable_history_is_not_shown_as_empty",
    ),
    (
        # 不完整清单仍带分页器：把「内存里这几条」显示成「一共这几条」。
        "M961 不完整的运行清单仍然挂上分页器",
        INDEX_HTML,
        "  $('trList').innerHTML=histBox+body+(trHistErr?'':pagerBar('tr.runs','trLoad(true)',()=>trLoad(false)));",
        "  $('trList').innerHTML=histBox+body+pagerBar('tr.runs','trLoad(true)',()=>trLoad(false));",
        "test_pager_is_withheld_when_history_is_partial",
    ),
    (
        # 统计卡退回「暂不可用」四个字：本轮补的那半句话被抹掉。
        "M962 统计不可用时不再说明为什么",
        INDEX_HTML,
        '统计暂不可用${s.history_error?\'：\'+esc(s.history_error):\'\'}',
        "统计暂不可用",
        "test_stats_unavailable_shows_the_reason",
    ),
    (
        # 原因退回整段异常：驱动报错正文里有完整 SQL 与列名，这个字段会渲染到普通用户页面上。
        # 第 142 轮把这条口径交给 sanitize_public_message 单点实现，锚点随之重指（旧片段已不在文件里）。
        "M963 下发的读不出原因退回整段异常",
        RUNTIME_AGENT,
        '        report["history_error"] = sanitize_public_message(\n'
        '            f"{type(exc).__name__}: {exc}", with_note=False\n'
        "        )",
        '        report["history_error"] = f"{type(exc).__name__}: {exc}"',
        "test_reported_reason_is_a_single_bounded_line",
    ),
    # ---------------- 第 142 轮：异常正文下发面的单一出口（W93 / D53） ----------------
    (
        # 少一条标记：没有驱动括号时 [SQL: 这条底线独立生效，删了就漏表名。
        "M964 净化标记表里不再列 SQL 正文",
        EXCEPTIONS,
        'LEAK_MARKERS: tuple[str, ...] = (\n    "[sql:",\n    "[parameters:",',
        'LEAK_MARKERS: tuple[str, ...] = (\n    "[parameters:",',
        "test_cuts_sql_marker_even_without_driver_token",
    ),
    (
        # 数据库异常退回「不外泄」标记为 False：110 个调用点全靠这一处判据。
        "M965 数据库异常不再标记为易泄",
        EXCEPTIONS,
        "    leak_prone = True",
        "    leak_prone = False",
        "test_database_exception_is_leak_prone",
    ),
    (
        "M966 响应出口不再净化易泄异常",
        EXCEPTIONS,
        "        if self.leak_prone:\n            message = sanitize_public_message(self.message)",
        "        if False:\n            message = sanitize_public_message(self.message)",
        "test_to_dict_sanitizes_database_but_keeps_attribute",
    ),
    (
        # 注脚无条件追加会污染「先改口令」这类本来就该展示的文案。
        "M967 注脚不再只在真删过东西时追加",
        EXCEPTIONS,
        '    return f"{one_line}{PUBLIC_MESSAGE_NOTE}" if changed and with_note else one_line',
        '    return f"{one_line}{PUBLIC_MESSAGE_NOTE}" if with_note else one_line',
        "test_clean_message_passes_through_without_note",
    ),
    (
        "M968 长正文不再限长",
        EXCEPTIONS,
        '    if len(one_line) > limit:\n        one_line = one_line[:limit].rstrip(_TRAILING) + "…"\n        changed = True',
        '    if False:\n        one_line = one_line[:limit].rstrip(_TRAILING) + "…"\n        changed = True',
        "test_caps_long_body",
    ),
    (
        # wrap_exception 的 message/detail 就是异常正文本身，不标记就等于漏。
        "M969 包装未知异常不再标记为易泄",
        EXCEPTIONS,
        "        wrapped.leak_prone = True\n        return wrapped",
        "        return wrapped",
        "test_wrap_exception_marks_leak_prone",
    ),
    (
        # detail 带注脚 = 同一句注脚在响应体里出现两遍。
        "M970 净化 detail 时也追加注脚",
        EXCEPTIONS,
        "                sanitize_public_message(self.detail, with_note=False)",
        "                sanitize_public_message(self.detail)",
        "test_detail_note_does_not_duplicate_the_message_note",
    ),
    (
        # 驱动括号之后整段是驱动的话（含「no such table: 表名」），不切就等于把库结构摊给用户。
        "M971 不再从技术括号处切掉驱动正文",
        EXCEPTIONS,
        "    token = _TECH_TOKEN.search(text)",
        "    token = None",
        "test_cuts_at_the_driver_token",
    ),
    (
        "M972 切完不留句尾悬空分隔符",
        EXCEPTIONS,
        '    one_line = " ".join(text[:cut].split()).rstrip(_TRAILING)',
        '    one_line = " ".join(text[:cut].split())',
        "test_no_dangling_separator_after_the_cut",
    ),
    (
        # 截断的代价要用「日志里捞得回来」补：请求号是唯一把页面那句话和全文连起来的钥匙。
        "M973 响应不再带请求号",
        EXCEPTION_HANDLER,
        "        return exc.to_response(request_id=request_id)",
        "        return exc.to_response()",
        "test_response_carries_request_id_for_log_correlation",
    ),
    (
        # 退回第 141 轮收尾量到的那处裸 500：detail=str(exc) 绕过出口净化。
        "M974 合成测试集的未知失败退回裸 500",
        EVAL_API,
        "        raise ExceptionFactory.wrap_exception(exc) from exc",
        '        raise HTTPException(status_code=500, detail=str(exc))',
        "test_no_bare_http_500_carries_exception_text",
    ),
    (
        "M975 限长口径从 200 放宽到无限",
        EXCEPTIONS,
        "PUBLIC_MESSAGE_LIMIT = 200",
        "PUBLIC_MESSAGE_LIMIT = 100000",
        "test_caps_long_body",
    ),
    (
        # 基类默认「易泄」会连带净化业务文案——净化只该发生在确实带异常正文的那一类上。
        "M976 基类默认被判成易泄异常",
        EXCEPTIONS,
        "    leak_prone = False",
        "    leak_prone = True",
        "test_business_exception_is_not",
    ),
    (
        # 请求号既进字段也进那句话；只进字段等于用户看不见，兑现不了「日志里捞得回来」。
        "M977 请求号不再写进可见的那一行",
        EXCEPTIONS,
        "    if not request_id or not message.endswith(PUBLIC_MESSAGE_NOTE):\n        return message",
        "    if True:\n        return message",
        "test_request_id_is_written_into_the_visible_line",
    ),
    (
        # 出厂默认是「启动即有登录墙」；悄悄改回关闭，任何人都能直接拿走全部权限。
        "M978 出厂配置把登录开关暗改回关闭",
        CONFIG_YAML,
        "auth:\n  enabled: true",
        "auth:\n  enabled: false",
        "test_default_is_on",
    ),
    (
        # 测试侧显式声明「这里不验证身份」；改成 true 会让 27 份 TestClient 套件整体 401。
        "M979 测试侧不再显式退出鉴权",
        CONFTEST,
        'os.environ.setdefault("AF_AUTH_ENABLED", "false")',
        'os.environ.setdefault("AF_AUTH_ENABLED", "true")',
        "test_tests_declare_their_own_premise",
    ),
    (
        # 样例环境变量与 config.yaml 是同一份出厂口径，必须一起走。
        "M980 样例环境变量把登录开关写成关闭",
        ROOT / ".env.example",
        "AF_AUTH_ENABLED=true",
        "AF_AUTH_ENABLED=false",
        "test_env_example_ships_the_same_default",
    ),
    # ---- 第 144 轮：登录页验证码（真的校验，不是摆样子）----
    (
        # 验证码若放在口令之后，一张图可以配任意多次口令尝试 ——
        # 页面看着有防护，实际只挡住「拿不到图」的人。
        "M981 验证码放到口令校验之后（一张图可以配无数次口令）",
        AUTH_API,
        "        if captcha_enabled():\n            passed, reason = verify_captcha(",
        "        if False:\n            passed, reason = verify_captcha(",
        "test_missing_captcha_is_rejected_before_the_password",
    ),
    (
        # 不删记录 = 同一组 (id, code) 可以反复兑换；一次性是它唯一的防线。
        "M982 校验后不销毁验证码（同一张图可以重放）",
        CAPTCHA_PY,
        "    finally:\n        # 一次性：先删再比。比对失败也删——留着等于允许无限次重试同一张图。\n        path.unlink(missing_ok=True)",
        "    finally:\n        pass",
        "test_a_code_can_only_be_used_once",
    ),
    (
        # 不校验形状就成了一条可用的相对路径：../ 能把存储目录外的 JSON 读进来。
        "M983 不校验 captcha_id 的形状（拼路径时能被 ../ 带出存储目录）",
        CAPTCHA_PY,
        '    if not _ID_PATTERN.fullmatch(captcha_id):\n        return False, "expired"',
        '    if False:\n        return False, "expired"',
        "test_captcha_id_cannot_escape_the_store",
    ),
    (
        # 总开关关着仍要求验证码：免登录部署（测试 / 内网演示）被卡在登录页。
        "M984 总开关关着时仍要求验证码",
        CAPTCHA_PY,
        "    if not auth_enabled():\n        return False",
        "    if False:\n        return False",
        "test_captcha_needs_the_auth_switch",
    ),
    (
        # 取码的人正处在「还没有身份」的状态：放进鉴权墙后面等于永远拿不到图。
        "M985 取码接口回到鉴权墙后面（还没登录的人永远拿不到图）",
        AUTH_MW,
        '    "/api/auth/status",\n    "/api/auth/captcha",\n)',
        '    "/api/auth/status",\n)',
        "test_endpoint_is_public_and_returns_a_png",
    ),
    (
        # 测试前提也是出厂口径的一部分：写成 true 会让 20 多份登录调用整体 400。
        "M986 测试侧不声明验证码关闭（20 多份套件集体 400）",
        CONFTEST,
        'os.environ.setdefault("AF_CAPTCHA_ENABLED", "false")',
        'os.environ.setdefault("AF_CAPTCHA_ENABLED", "true")',
        "test_tests_declare_captcha_off_and_isolate_the_store",
    ),
    (
        # 页面自己猜开关：服务端开着而页面不显示（或有栏位却没人校验），
        # 两种都让「有防护」变成一句看不见的谎。
        "M987 页面不从状态接口学验证码开关（自己硬编码）",
        INDEX,
        "    afCaptchaEnabled=!!d.captcha_enabled;",
        "    afCaptchaEnabled=false;",
        "test_the_page_learns_the_captcha_switch_from_the_status_endpoint",
    ),
    (
        # 页面显示了、用户也填了，提交体却没有 → 服务端永远回「请输入验证码」。
        "M988 提交体不再带验证码（用户填了也等于没填）",
        INDEX,
        "  if(afCaptchaEnabled){body.captcha_id=afCaptchaId;body.captcha_code=c;}",
        "  if(false){body.captcha_id=afCaptchaId;body.captcha_code=c;}",
        "test_login_submit_carries_the_captcha_pair",
    ),
    (
        # 第 144 轮同轮取证（W75 残项）：这两把尺子只打印中文判定、不带 ✓/✗，
        # 于是从第 124 轮那条「必须 import 共享尺子」的静态判据底下漏了过去，
        # 输出编码一直跟着本机 locale 走。实测：把父进程按 UTF-8 读、
        # 「参数错误：未知参数」就成了乱码，断言读不到关键字（测试红得没有道理）。
        # 下面两条把「不 import 共享尺子」退回去 —— 语义不变，只去掉 UTF-8 钉死。
        "M989 尺子契约体检不经过共享尺子（输出编码随 locale）",
        UI_RULER_CONTRACT,
        "from scripts._ui_ruler import EXIT_FAIL, EXIT_OK, EXIT_SELF_CHECK_FAILED  # noqa: E402",
        "EXIT_FAIL, EXIT_OK, EXIT_SELF_CHECK_FAILED = 1, 0, 2  # 变异：不经过共享尺子",
        "test_that_umbrella_holds_for_the_rulers_that_print_only_chinese",
    ),
    (
        "M990 依赖审计不经过共享尺子（非 CJK locale 上崩在收尾打印）",
        DEPENDENCY_AUDIT,
        "from scripts._ui_ruler import EXIT_NOT_MEASURED  # noqa: E402",
        "EXIT_NOT_MEASURED = 4  # 变异：不经过共享尺子",
        "test_that_umbrella_holds_for_the_rulers_that_print_only_chinese or test_self_check_passes_and_excludes_installer_pip",
    ),
    (
        # 同一个病在 `_cli_guard` 上：它自己不是尺子，但 `guard()` 打的中文用法说明
        # 是**被 import 之后由另一个进程按 UTF-8 读**的 —— 编码不钉住就是乱码。
        "M991 参数前置校验不经过共享尺子（用法说明随 locale 变乱码）",
        SCRIPT_CLI_GUARD,
        "from scripts._ui_ruler import _utf8_streams  # noqa: E402\n\n_utf8_streams()",
        "def _utf8_streams() -> None:\n    pass\n\n_utf8_streams()",
        "test_the_usage_text_survives_a_non_utf8_locale",
    ),
    (
        # 取码口对未登录的人开放：异常正文里带着存储目录绝对路径
        # （"验证码存储目录不可写：<dir>"），原样下发就是把部署位置告诉门口的人。
        # 第 142 轮 W93 的判据同样适用于这条非数据库出口 —— 固定文案 + 日志全文。
        "M992 取码 503 把存储路径原样下发（异常正文直出）",
        AUTH_API,
        '            detail="验证码生成失败（缺少 Pillow 或存放目录不可写），完整原因见服务端日志",',
        "            detail=str(exc),",
        "test_503_does_not_echo_the_storage_path",
    ),
    (
        # 第 145 轮：手风琴原先只在 ≤980px 的抽屉里生效，宽屏侧栏可以十块全开。
        # 用户要的是「最多同时打开两个功能列表」——把上限退回「只看窄屏」。
        "M993 侧栏上限只在窄屏生效（宽屏又能全开）",
        INDEX,
        "  while(afNavOrder.length>2){\n    const drop=afNavOrder.shift();",
        "  while(false){\n    const drop=afNavOrder.shift();",
        "test_opening_a_third_group_closes_the_earliest",
    ),
    (
        # 老用户或手改 localStorage 可以带着「十块全开」进来：构建时的收敛是
        # 最后一道闸，去掉它，上限只在点击时生效。
        "M994 构建时不再收敛保存态（手改 localStorage 就能全开）",
        INDEX,
        "  while(afNavOrder.length>2){\n    const drop=afNavOrder.pop();",
        "  while(false){\n    const drop=afNavOrder.pop();",
        "test_saved_state_cannot_open_every_group",
    ),
    (
        # 首次进入只展开「概览」：去掉这一步，首屏就是一堵板块墙——
        # 虽有构建时的两块上限兜底，但用户看到的第一眼仍然不对（展开的是前两块，
        # 不是「概览」）。
        "M995 首次进入不再只展开概览（首屏是一堵板块墙）",
        INDEX,
        "      if(!keep.has(x.dataset.g))x.classList.add('collapsed');",
        "      if(false)x.classList.add('collapsed');",
        "test_a_first_visit_opens_only_the_overview_group",
    ),
    (
        # 角色徽标：普通用户也写成「管理员」——比没有徽标更坏，它说反了话。
        "M996 角色徽标把普通用户也写成管理员",
        INDEX,
        "      rl.textContent=roleLabel;",
        "      rl.textContent='管理员';",
        "test_the_badge_names_the_role_in_both_states",
    ),
    # M997（「角色徽标不在窄屏让位」）随角色徽标搬进账号菜单撤除：
    # 它锚的 `@media (max-width:1200px){#afUserRole{display:none}}` 已按新结构删掉
    # （留着会把**菜单里**的角色一起藏掉）。角色位置的三条判据由
    # `test_the_badge_names_the_role_in_both_states` 直接覆盖。
    (
        # 第 227 轮：菜单若改回 absolute，会被侧栏的 overflow:hidden 裁掉 ——
        # 窄屏侧栏只有 62px，180px 宽的菜单大半落在裁切区外，一个像素都点不到。
        "M1121 账号菜单挂回 overflow:hidden 的侧栏里（窄屏点不到）",
        INDEX,
        ".af-usermenu{position:fixed;left:12px;bottom:45px;width:180px;background:#fff;",
        ".af-usermenu{position:absolute;left:12px;bottom:45px;width:180px;background:#fff;",
        "test_at_390px_every_topbar_entry_is_hit_testable",
    ),
    (
        # 第 227 轮：搜索入口只在账号菜单里 —— 摘掉它，搜索就变成「有代码没入口」，
        # Ctrl+K 也一起哑掉（initSearch 里 `if(!input||!box)return`）。
        "M1122 账号菜单里没有搜索入口（有代码没入口）",
        INDEX,
        '        <button class="um-row" id="afSearchBtn" type="button" role="menuitem"\n'
        '                onclick="afSearchOpen()" title="搜索功能页（Ctrl + K）">搜索</button>',
        "        <!-- 变异：搜索入口被摘掉 -->",
        "test_the_search_entry_lives_in_the_account_menu",
    ),
    (
        # 第 227 轮：紧凑模式（≤980px，侧栏 62px）必须把名字收起来，
        # 否则 50 字昵称被压成 23px 的「半个字 + 省略号」。
        "M1123 紧凑模式下侧栏名字没有收起（被压成半个字）",
        INDEX,
        "  .side:not(.open) .sf-name{display:none}",
        "  .side:not(.open) .sf-name{display:block}",
        "test_a_long_nickname_cannot_push_the_topbar_over",
    ),
    (
        # 帮助页对普通用户展开管理员段落：口令变量与服务端日志路径不该出现在
        # 「普通用户能看到的那一版」里（与第 138 轮同一判据：看到的不该更多）。
        "M998 帮助页对普通用户展开管理员段落（路径与口令变量外泄）",
        INDEX,
        "  if(admin){\n    h+='<div class=\"item\"><div><div class=\"nm\">管理员账号</div>'",
        "  if(true){\n    h+='<div class=\"item\"><div><div class=\"nm\">管理员账号</div>'",
        "test_the_help_page_answers_both_questions",
    ),
    (
        # 日志文件名是最容易「看起来对」的那种事实：写错一个字，运维照着找不到。
        "M999 帮助页把日志文件名写错（照着找会扑空）",
        INDEX,
        "'<div class=\"ds\"><code>logs/app.log</code>（全部）· <code>logs/error.log</code>（错误）</div></div>'",
        "'<div class=\"ds\"><code>log/app.log</code>（全部）· <code>logs/error.log</code>（错误）</div></div>'",
        "test_the_help_page_answers_both_questions",
    ),
    (
        # 去掉撞名回退：内置管理员昵称就叫「管理员」，顶栏于是出现
        # 两枚一模一样的胶囊 —— 用户分不清哪枚是名字、哪枚是权限（截图取证）。
        "M1000 徽标与昵称撞名时不退回账号名（两枚一模一样的胶囊）",
        INDEX,
        "    if(shown===roleLabel&&afUser.username)shown=afUser.username;",
        "    if(false)shown=afUser.username;",
        "test_the_badge_names_the_role_in_both_states",
    ),
    (
        # 第 145 轮 W101：缺口令时照常往下跑，登录 422 → 空 token → `Bearer ` →
        # httpx 崩在退出码 1（与「量到了缺陷」同形）。早退分支被摘掉 = 退回崩溃。
        "M1001 权限尺子缺口令时不走「没量成」早退（崩成退出码 1）",
        PERM_RULER,
        "if not ADMIN_PASSWORD:",
        "if False:",
        "test_the_branch_exists",
    ),
    (
        # 第 146 轮：用户两次要求「更大、更紧凑」，尺寸必须量出来。
        # 第 218 轮改为参考站真界面实测值 500 宽；把卡片退回 450 = 更小的一版。
        "M1002 登录卡退回 450px（比参考站的 500 更小）",
        INDEX,
        "width:min(500px,100%)",
        "width:min(450px,100%)",
        "test_the_login_page_geometry_is_measured_not_guessed",
    ),
    (
        # 第 218 轮：输入框高度对齐参考站（40），退回 44 必须能被量出来。
        "M1003 输入框高度退回 44px（参考站的 40 被改回去）",
        INDEX,
        ".af-gate-card input[type=text],.af-gate-card input[type=password]{width:100%;height:40px;",
        ".af-gate-card input[type=text],.af-gate-card input[type=password]{width:100%;height:44px;",
        "test_the_login_page_geometry_is_measured_not_guessed",
    ),
    (
        # 「占空间更大」量的是插画：1366×768 下实测 743px，缩回 600 档就退回小图。
        "M1004 插画缩回 600 档（占空间不再更大）",
        INDEX,
        'max-width:clamp(520px,46vw,660px);aspect-ratio:640/520;',
        'max-width:clamp(520px,46vw,560px);aspect-ratio:640/520;',
        "test_the_login_page_geometry_is_measured_not_guessed",
    ),
    (
        # 立体感不是形容词：投影滤镜被摘掉，卡片就重新贴回背景上。
        # 第 218 轮按参考站的柔影重调过参数（dy 20 / blur 18 / opacity .15），
        # 锚点跟着新参数走——摘掉滤镜的语义不变。
        "M1005 插画投影滤镜被摘掉（卡片重新贴回背景）",
        INDEX,
        '<feDropShadow dx="0" dy="20" stdDeviation="24" flood-color="#ffffff" flood-opacity=".55"/>',
        "",
        "test_the_art_keeps_its_depth_layers",
    ),
    (
        # 立方体的两层挤出缺一层，蓝色方块就变成一张平面色卡。
        "M1006 立方体少一层挤出（立体方块退成平面色卡）",
        INDEX,
        'fill="#8dc0f7" opacity=".9"',
        'fill="#8dc0f8" opacity=".9"',
        "test_the_art_keeps_its_depth_layers",
    ),
    (
        # 用户点名要去掉的那句话原样塞回登录态：这正是要防的复发。
        "M1007 登录页重新出现「首次部署…口令打印一次」提示",
        INDEX,
        "tip.innerHTML=on?''",
        "tip.innerHTML=on?'首次部署：管理员口令在服务端首次启动日志中打印一次；也可用 AF_ADMIN_PASSWORD 指定。'",
        "test_the_login_page_does_not_leak_password_setup_hints",
    ),
    (
        "M1008 帮助页把「初始化时创建」改回「首次启动」（部署期口径回流）",
        INDEX,
        "系统初始化时自动创建 <code>admin</code>",
        "首次启动自动创建 <code>admin</code>",
        "test_the_help_page_answers_both_questions",
    ),
    (
        # 参照图的主按钮蓝：#1b88ff 被换掉，整页气质立刻跑偏。
        # 第 218 轮按钮规格对齐参考站（40 高 / 500 字重）。
        "M1009 登录按钮不再是参考站的蓝（#1b88ff）",
        INDEX,
        "background:#1b88ff;color:#fff;font-weight:500;cursor:pointer;margin-top:24px}",
        "background:#0f7af0;color:#fff;font-weight:500;cursor:pointer;margin-top:24px}",
        "test_the_login_page_uses_the_reference_palette",
    ),
    (
        # 第 218 轮标题规格对齐参考站（20px / 600 / 左对齐）。
        "M1010 登录标题不再是参考站的近黑（#1d1d1d）",
        INDEX,
        "color:#1d1d1d;text-align:left}",
        "color:#000000;text-align:left}",
        "test_the_login_page_uses_the_reference_palette",
    ),
    (
        # 第 218 轮：卡片改为「无描边 + 参考站阴影」托起；阴影被抹掉就退回
        # 一张贴平的白纸（palette 用例量的就是这层阴影）。
        "M1011 登录卡不再有参考站的托起阴影",
        INDEX,
        "box-shadow:0 2px 15px rgba(93,105,144,.16)}",
        "box-shadow:none}",
        "test_the_login_page_uses_the_reference_palette",
    ),
    (
        "M1013 地面网格脱开同一角度（网格歪了，压不平卡片）",
        INDEX,
        'transform="rotate(-3 320 492)"',
        'transform="rotate(-6 320 492)"',
        "test_the_art_is_drawn_in_one_axonometric_frame",
    ),
    (
        # 厚度必须沿同一纵深向量 (12,16)/(24,32)；改一层 x 就露出别的光源。
        "M1014 内容卡厚度向量错位（第一层多缩 4px）",
        INDEX,
        'x="60" y="102" width="188" height="264" rx="20" fill="#c6d9ef"',
        'x="64" y="102" width="188" height="264" rx="20" fill="#c6d9ef"',
        "test_the_art_is_drawn_in_one_axonometric_frame",
    ),
    (
        "M1016 地面网格少一半线（只剩三条横线）",
        INDEX,
        '<path d="M188 460v64M268 460v64M348 460v64M428 460v64"/>',
        '',
        "test_the_art_is_drawn_in_one_axonometric_frame",
    ),
    (
        "M1017 纵深微尘整组消失（远近层次少了参照物）",
        INDEX,
        '<g class="af-art-dust" fill="#7fb2ee">',
        '<g class="af-art-dust-old" fill="#7fb2ee">',
        "test_the_art_is_drawn_in_one_axonometric_frame",
    ),
    (
        "M1018 立方体脱开同一角度（方块歪了，与其他块错位）",
        INDEX,
        'transform="rotate(-3 330 300)"',
        'transform="rotate(-5 330 300)"',
        "test_the_art_is_drawn_in_one_axonometric_frame",
    ),
    (
        # 第 147 轮：用户要求背景「抄的一样」。以下七条各拆掉背景的一层，
        # 只要像素对比守卫还能量出参照图的读数，就必须当场变红。
        "M1020 竖向渐变中段色阶漂移（左缘 .30 处不再是 #edf7ff）",
        INDEX,
        '<stop offset=".30" stop-color="#edf7ff"/>',
        '<stop offset=".30" stop-color="#dceeff"/>',
        "test_the_login_background_reproduces_the_reference_wash",
    ),
    (
        "M1021 左下白色晨光层消失（渐变的白色覆盖被拿掉）",
        INDEX,
        'fill="url(#afGateDawn)"',
        'fill="none"',
        "test_the_login_background_reproduces_the_reference_wash",
    ),
    (
        "M1022 右下角日光晕消失（角落不再提亮）",
        INDEX,
        'fill="#ffffff" opacity=".7" filter="url(#afGateHaze)"',
        'fill="#ffffff" opacity="0" filter="url(#afGateHaze)"',
        "test_the_login_background_reproduces_the_reference_wash",
    ),
    (
        "M1023 中部白色光晕消失（空隙处直接露出深蓝）",
        INDEX,
        'fill="url(#afGateCenter)"',
        'fill="none"',
        "test_the_login_background_reproduces_the_reference_wash",
    ),
    (
        "M1024 -13° 绸带颜色变深（右缘起伏不再是参照图的浅蓝）",
        INDEX,
        '<stop offset=".5" stop-color="#c2daff" stop-opacity=".9"/>',
        '<stop offset=".5" stop-color="#9cc0ff" stop-opacity=".9"/>',
        "test_the_login_background_reproduces_the_reference_wash",
    ),
    (
        # 取样点落在地平带上缘，量得到的是渐变起点那一档；把 .28 拉到 .9
        # 等于整条带子过曝，右下角会洗成近白。
        "M1025 底部地平带过曝（上缘白色覆盖从 .28 抬到 .9）",
        INDEX,
        '<stop offset="0" stop-color="#ffffff" stop-opacity=".28"/>',
        '<stop offset="0" stop-color="#ffffff" stop-opacity=".9"/>',
        "test_the_login_background_reproduces_the_reference_wash",
    ),
    (
        "M1026 地平带脱开参照图的倾角（-12.34° 回正）",
        INDEX,
        'rotate(-12.34 0 855)',
        'rotate(0 0 855)',
        "test_the_login_background_reproduces_the_reference_wash",
    ),
    (
        # 第 147 轮补充：用户点名「头像、图片、线条」也要有立体感。
        # 片段厚度沿 (6,8)，与主体的 (12,16) 同向、只有一半。
        "M1027 缩略图失去厚度层（后缘与正面重合）",
        INDEX,
        '<rect class="af-art-photo-back" x="179" y="109" width="64" height="80" rx="12" fill="#74b4f0" opacity=".75" data-depth="back"/>',
        '<rect class="af-art-photo-back" x="179" y="109" width="64" height="80" rx="12" fill="#74b4f0" opacity=".75"/>',
        "test_the_picture_avatar_and_lines_are_lifted_too",
    ),
    (
        "M1028 头像失去硬币状厚度（后缘与正面重合）",
        INDEX,
        '<circle class="af-art-avatar-back" cx="218" cy="332" r="20" fill="#8fb0e4" opacity=".8" data-depth="back"/>',
        '<circle class="af-art-avatar-back" cx="218" cy="332" r="20" fill="#8fb0e4" opacity=".8"/>',
        "test_the_picture_avatar_and_lines_are_lifted_too",
    ),
    (
        "M1029 头像退回单色平涂（球面渐变不再生效）",
        INDEX,
        'fill="url(#afArtAvatar)"',
        'fill="#8fb6f8"',
        "test_the_picture_avatar_and_lines_are_lifted_too",
    ),
    (
        "M1030 紫面板失去厚度层（后缘与正面重合）",
        INDEX,
        '<rect class="af-art-panel-back" x="91" y="109" width="74" height="164" rx="12" fill="#6c84ea" opacity=".75" data-depth="back"/>',
        '<rect class="af-art-panel-back" x="91" y="109" width="74" height="164" rx="12" fill="#6c84ea" opacity=".75"/>',
        "test_the_picture_avatar_and_lines_are_lifted_too",
    ),
    (
        "M1032 折线失去下方落影（只剩一根平贴的蓝线）",
        INDEX,
        'class="af-art-line-shadow"',
        'class="af-art-line-shadow-old"',
        "test_the_picture_avatar_and_lines_are_lifted_too",
    ),
    (
        "M1033 折线失去内侧光晕（蓝色直接压在卡面上）",
        INDEX,
        'class="af-art-line-glow"',
        'class="af-art-line-glow-old"',
        "test_the_picture_avatar_and_lines_are_lifted_too",
    ),
    (
        "M1034 表格线失去刻痕（又变回平贴的一条浅线）",
        INDEX,
        "af-art-grid-shadow",
        "af-art-grid-shadow-old",
        "test_the_picture_avatar_and_lines_are_lifted_too",
    ),
    # ---- 第 148 轮：图案分凹陷/凸起 + 记住密码（密文保管） ----
    (
        "M1035 凸起的文字不挂落影（又贴回立方体正面）",
        INDEX,
        'data-depth="raised" filter="url(#afArtRaise)">AI</text>',
        'data-depth="raised">AI</text>',
        "test_every_pattern_on_the_picture_is_raised_or_recessed",
    ),
    (
        "M1036 凹陷刻痕只剩暗线（没有下沿提亮，读不出是槽）",
        INDEX,
        'class="af-art-groove-light af-art-grid-light"',
        'class="af-art-groove-dark af-art-grid-light-old"',
        "test_every_pattern_on_the_picture_is_raised_or_recessed",
    ),
    (
        "M1037 记住密码的密文其实是明文 JSON（口令直接落盘）",
        INDEX,
        "localStorage.setItem(AF_VAULT_KEY,afVaultB64(all));",
        "localStorage.setItem(AF_VAULT_KEY,JSON.stringify({u,p}));",
        "test_remember_password_stores_only_ciphertext_and_refills_the_form",
    ),
    (
        "M1038 密钥改成可导出（钥匙和锁一起放在磁盘上）",
        INDEX,
        "},false,['encrypt','decrypt']);",
        "},true,['encrypt','decrypt']);",
        "test_remember_password_is_kept_as_ciphertext_with_a_non_extractable_key",
    ),
    (
        "M1039 取消勾选后仍留着口令密文",
        INDEX,
        "  if(!on){afClearLogin();return;}",
        "  if(!on){return;}",
        "test_remember_password_stores_only_ciphertext_and_refills_the_form",
    ),
    (
        "M1040 回到登录页不再回填口令（记住密码只记了个勾）",
        INDEX,
        "  if(p&&!p.value){p.value=saved.p;filled=true;}",
        "  if(p&&!p.value){p.value='';filled=true;}",
        "test_remember_password_stores_only_ciphertext_and_refills_the_form",
    ),
    (
        "M1041 取消勾选不立即清掉密文（要等下一次登录才生效）",
        INDEX,
        'onchange="if(!this.checked)afClearLogin()"',
        'onchange="if(false)afClearLogin()"',
        "test_remember_password_stores_only_ciphertext_and_refills_the_form",
    ),
    # ---- 第 149 轮：持久化入库队列 + 独立 worker（状态机每一格都要有人守） ----
    (
        "M1042 领取丢掉「只在排队时可领」的条件（两个 worker 领同一条）",
        INGEST_QUEUE,
        "            .filter(IngestTask.id == task_id, IngestTask.status == QUEUED)",
        "            .filter(IngestTask.id == task_id)",
        "test_only_one_worker_wins_the_claim",
    ),
    (
        "M1043 同一文档重复入队（双击「重新入库」排两条）",
        INGEST_QUEUE,
        "                .filter(IngestTask.document_id == doc_id, IngestTask.status.in_(ACTIVE))",
        '                .filter(IngestTask.document_id == doc_id, IngestTask.status.in_(("none",)))',
        "test_the_same_document_is_not_queued_twice",
    ),
    (
        "M1044 分块参数不再冻结（排队后改库设置，队列里的切法跟着变）",
        INGEST_QUEUE,
        "                chunk_size=size,\n                chunk_overlap=overlap,",
        "                chunk_size=None,\n                chunk_overlap=None,",
        "test_chunk_params_are_frozen_at_enqueue_time",
    ),
    (
        "M1045 领取不计尝试次数（重试次数永远用不完）",
        INGEST_QUEUE,
        "                IngestTask.attempts: IngestTask.attempts + 1,",
        "                IngestTask.attempts: IngestTask.attempts,",
        "test_only_one_worker_wins_the_claim",
    ),
    (
        "M1046 还有次数也直接判失败（第一次抖动就报废任务）",
        INGEST_QUEUE,
        '                IngestTask.status: QUEUED,\n                IngestTask.progress: 0,\n                IngestTask.step_message: f"第 {attempts}/{max_attempts} 次失败，等待重试",',
        '                IngestTask.status: "failed",\n                IngestTask.progress: 0,\n                IngestTask.step_message: f"第 {attempts}/{max_attempts} 次失败，等待重试",',
        "test_failure_requeues_until_attempts_run_out",
    ),
    (
        "M1047 失败后永不重试（不看重试次数）",
        INGEST_QUEUE,
        "    if attempts < max_attempts:",
        "    if attempts < 1:",
        "test_failure_requeues_until_attempts_run_out",
    ),
    (
        "M1048 人工重试不重置尝试次数（一领就又判失败）",
        INGEST_QUEUE,
        "        row.attempts = 0",
        "        row.attempts = row.attempts",
        "test_manual_retry_resets_attempts_and_clears_the_error",
    ),
    (
        "M1049 文档已删还能重试（重试会去处理一条不存在的文档）",
        INGEST_QUEUE,
        "        if doc is None or doc.deleted_at is not None:",
        "        if doc is None:",
        "test_manual_retry_refuses_a_deleted_document",
    ),
    (
        "M1050 取消动到了终态任务（已完成的历史被改写）",
        INGEST_QUEUE,
        '            .filter(IngestTask.id == task_id, IngestTask.status.in_(ACTIVE))\n            .update(\n                {\n                    IngestTask.status: "cancelled",',
        '            .filter(IngestTask.id == task_id, IngestTask.status.in_(TERMINAL))\n            .update(\n                {\n                    IngestTask.status: "cancelled",',
        "test_cancel_leaves_terminal_tasks_alone",
    ),
    (
        "M1051 取消另开写事务（删文档时撞 database is locked）",
        INGEST_QUEUE,
        "    if session is not None:\n        changed = _apply(session)\n    else:\n        with DatabaseFactory.session_scope() as own:\n            changed = _apply(own)",
        "    if False:\n        changed = _apply(session)\n    else:\n        with DatabaseFactory.session_scope() as own:\n            changed = _apply(own)",
        "test_cancel_for_document_works_inside_the_callers_transaction",
    ),
    (
        "M1052 心跳超时且次数用尽仍退回队列（无限重试）",
        INGEST_QUEUE,
        "            if exhausted:",
        "            if False:",
        "test_stale_task_without_attempts_left_fails",
    ),
    (
        "M1053 概览不按知识库过滤（卡片说 3 条、列表一条都没有）",
        INGEST_QUEUE,
        "    def _scoped(query):\n        if kb_id is not None:\n            return query.filter(IngestTask.knowledge_base_id == kb_id)\n        return query",
        "    def _scoped(query):\n        if False:\n            return query.filter(IngestTask.knowledge_base_id == kb_id)\n        return query",
        "test_summary_is_scoped_to_the_requested_kb",
    ),
    (
        "M1054 列表永远说「没有更多」（截断不可见）",
        INGEST_QUEUE,
        '        "has_more": offset + len(items) < total,',
        '        "has_more": False,',
        "test_list_reports_total_and_has_more",
    ),
    (
        "M1055 worker 模式仍在请求进程里跑（任务队列没有意义）",
        INGEST_QUEUE,
        '    if mode == "worker" or background_tasks is None:',
        "    if background_tasks is None:",
        "test_worker_mode_leaves_the_task_for_the_worker",
    ),
    (
        "M1056 拼错的模式被当成合法值（任务永远没人领）",
        INGEST_QUEUE,
        '    if mode not in ("inline", "worker"):',
        '    if mode not in ("inline", "worker", "celery"):',
        "test_unknown_mode_falls_back_to_inline",
    ),
    (
        "M1057 重试任务丢了管理员守卫",
        KB_API,
        '@router.post("/tasks/{task_id}/retry", summary="重试入库任务", dependencies=[Depends(require_admin)])',
        '@router.post("/tasks/{task_id}/retry", summary="重试入库任务")',
        "test_retry_and_cancel_are_wired_to_require_admin",
    ),
    (
        "M1058 取消任务丢了管理员守卫",
        KB_API,
        '@router.post("/tasks/{task_id}/cancel", summary="取消入库任务", dependencies=[Depends(require_admin)])',
        '@router.post("/tasks/{task_id}/cancel", summary="取消入库任务")',
        "test_retry_and_cancel_are_wired_to_require_admin",
    ),
    (
        "M1059 概览与列表各查各的库（同一屏两个口径）",
        INDEX,
        "      get('/api/knowledge-base/tasks/summary'+q),",
        "      get('/api/knowledge-base/tasks/summary'),",
        "test_the_card_reads_both_summary_and_list_with_the_same_kb",
    ),
    (
        "M1060 重试/取消按钮对所有人渲染（普通用户点了必然 403）",
        INDEX,
        "  const admin=afIsAdmin();",
        "  const admin=true;",
        "test_retry_and_cancel_render_only_for_admins",
    ),
    (
        "M1061 轮询定时器不清（每轮多一个，越刷越快）",
        INDEX,
        "  clearTimeout(kbTaskTimer);",
        "  void kbTaskTimer;",
        "test_polling_is_cleared_and_only_runs_while_active",
    ),
    (
        "M1062 截断披露不再由 has_more 触发（永远写一句「只显示最近」）",
        INDEX,
        "  if(msg)msg.textContent=kbTaskHasMore?",
        "  if(msg)msg.textContent=false?",
        "test_truncation_is_disclosed_with_the_real_total",
    ),
    (
        "M1063 切页后旧请求的结果仍覆盖新页（串屏）",
        INDEX,
        "    if(token!==afPageSeq||!afOnPage('kb'))return;",
        "    if(false)return;",
        "test_results_from_a_stale_page_are_dropped",
    ),
    (
        "M1064 worker 不再回收僵尸任务（被 kill -9 的任务永远卡住）",
        INGEST_WORKER,
        "                ingest_queue.reap_stale()",
        "                None",
        "test_worker_reaps_stale_tasks_periodically",
    ),
    (
        "M1065 worker 启动不升级库结构（先于 API 启动时表不存在）",
        INGEST_WORKER,
        "    LoggerFactory.initialize_from_config()\n    upgrade_database()",
        "    LoggerFactory.initialize_from_config()",
        "test_bootstrap_upgrades_the_schema_first",
    ),
    # 第 150 轮（智能问答补检索入口）：M1066–M1074 守「有旋钮没入口」不再复发。
    (
        "M1066 请求体不再带 kb_id（选了库也用不上）",
        INDEX,
        "{query:input,model:mdl,kb_id:rp.kb_id,options:rp.options,...tuning}",
        "{query:input,model:mdl,options:rp.options,...tuning}",
        "test_the_payload_is_built_from_the_controls",
    ),
    (
        "M1067 检索参数又写死成 6 条 / none（页面上的选择被忽略）",
        INDEX,
        "const rp=useRag?chatRetrievalPayload():{};",
        "const rp=useRag?{options:{top_k:6,strategy:'none'}}:{};",
        "test_rag_on_sends_the_selected_kb_strategy_and_topk",
    ),
    (
        "M1068 关掉 RAG 仍把检索参数塞进请求",
        INDEX,
        "      :{messages:hist,model:mdl,...tuning};",
        "      :{messages:hist,model:mdl,kb_id:rp.kb_id,options:{top_k:6,strategy:'none'},...tuning};",
        "test_rag_off_disables_controls_and_sends_plain_messages",
    ),
    (
        "M1069 检索控件不再跟 RAG 开关联动（关了还能改）",
        INDEX,
        "  document.querySelectorAll('.rag-opt').forEach(el=>{el.disabled=!on;});",
        "  document.querySelectorAll('.rag-opt').forEach(el=>{el.disabled=false;});",
        "test_rag_off_disables_controls_and_sends_plain_messages",
    ),
    (
        "M1070 检索来源不挂在回答里（看不见引了哪几段）",
        INDEX,
        "    +renderSources(sources);",
        "    +'';",
        "test_sources_and_meta_stay_inside_the_answer",
    ),
    (
        "M1071 分数语义被抹平（向量距离也说成「相关度越大越好」）",
        INDEX,
        "const explain=(s.breakdown&&s.breakdown.explain)||('相关度 '+esc(s.score));",
        "const explain=('相关度 '+esc(s.score));",
        "test_score_semantics_are_not_flattened",
    ),
    (
        "M1072 降级说明被吞（策略退回默认召回却不说）",
        INDEX,
        "  if(retr.note)bits.push(retr.note);",
        "  void retr.note;",
        "test_sources_and_meta_stay_inside_the_answer",
    ),
    (
        "M1073 「不传 kb_id」被说成全部知识库（用户以为在搜全库）",
        INDEX,
        "const defLabel='默认知识库'",
        "const defLabel='全部知识库'",
        "test_saved_settings_come_back_after_reload",
    ),
    (
        "M1074 改了检索设置不落盘（下次进来又回默认）",
        INDEX,
        "  try{localStorage.setItem(CHAT_RETRIEVAL_KEY,JSON.stringify({\n"
        "    kb:p.kb_id?String(p.kb_id):'',\n"
        "    kbs:keepMulti?old.kbs:[],\n"
        "    kbNames:keepMulti?old.kbNames:[],\n"
        "    strategy:p.options.strategy,top:String(p.options.top_k)}));}catch(e){}",
        "  void p;",
        "test_changing_a_control_is_remembered",
    ),
    # 第 151 轮（问答欢迎态 / 知识库列表两态）：M1075–M1087 守「画得像参照图，
    # 用起来不切换」——两态开关只有一处、列表分页/筛选/失败态、字符数口径。
    (
        "M1079 进详情后列表不隐藏（两块叠在一起）",
        INDEX,
        "  if(list)list.style.display='none';\n  if(det)det.style.display='';",
        "  if(list)list.style.display='';\n  if(det)det.style.display='';",
        "test_row_opens_detail_and_back_returns",
    ),
    (
        "M1080 返回列表不还原（停在详情里出不来）",
        INDEX,
        "  if(det)det.style.display='none';\n  if(list)list.style.display='';",
        "  void det;void list;",
        "test_row_opens_detail_and_back_returns",
    ),
    (
        "M1081 分类筛选不生效（默认库/自建库点了没反应）",
        INDEX,
        "    if(kbListView.filter==='default'&&!k.is_default)return false;\n"
        "    if(kbListView.filter==='custom'&&k.is_default)return false;",
        "    void kbListView.filter;",
        "test_tree_and_keyword_filter_the_same_list",
    ),
    (
        "M1082 翻页永远取第一段（第二页重复第一页）",
        INDEX,
        "  const rows=all.slice(p.offset,p.offset+size);",
        "  const rows=all.slice(0,size);",
        "test_list_is_the_default_view_with_pagination",
    ),
    (
        "M1083 清单加载失败说成「还没有知识库」（把没取到讲成没有）",
        INDEX,
        '  if(tb)tb.innerHTML=`<tr><td colspan="7">${errBox(e)}</td></tr>`;',
        '  if(tb)tb.innerHTML=`<tr><td colspan="7"><div class="empty">还没有知识库</div></td></tr>`;',
        "test_list_failure_is_not_empty_state",
    ),
    (
        "M1084 关键词不过滤（搜索框形同虚设）",
        INDEX,
        "    if(kw&&!String(k.name||'').toLowerCase().includes(kw))return false;",
        "    void kw;",
        "test_tree_and_keyword_filter_the_same_list",
    ),
    (
        # 第 157 轮：详情头里的库选择下拉删掉了，kbSwitch 改成显式接 id —— 锚点同轮重指。
        # 变异意图不变：点行必须把「这一个库」传进去，否则详情里操作的是上一个库。
        "M1085 点行不对准库（详情里操作的是上一个库）",
        INDEX,
        "  kbPane='detail';\n  kbSwitch(id);",
        "  kbPane='detail';\n  kbSwitch();",
        "test_row_opens_detail_and_back_returns",
    ),
    (
        "M1086 字符数把软删除文档也算进来（库显示得比检索面大）",
        KB_API,
        '                        Document.knowledge_base_id == item["id"],\n'
        "                        Document.deleted_at.is_(None),\n"
        "                    )",
        '                        Document.knowledge_base_id == item["id"],\n'
        "                    )",
        "test_bases_report_char_count_from_document_content",
    ),
    (
        "M1087 无归属文档的字符数不并进默认库（默认库显示得比实际小）",
        KB_API,
        '                default["char_count"] += int(',
        '                default["char_count"] += 0 * int(',
        "test_orphan_documents_count_toward_the_default_base",
    ),
    (
        "M1088 知识库列表不接共用表尾（又长出一套自制分页）",
        INDEX,
        "  if(foot)foot.innerHTML=all.length?pagerBar('kb',null,kbRenderList,'jump'):'';",
        "  void foot;",
        "test_static_two_pane_markup",
    ),
    (
        # 首版锚在「换条数不重置 offset」上，但 kbRenderList 会把越界 offset
        # 夹到最后一页：12 条 / 20 条一页时夹完正好是首页，变异与正版行为等价、
        # 任何夹具都测不出来。改锚「直接点页码时按页码算偏移」—— 这一条没有兜底，
        # 偏移算错就停在第一段（第 151 轮）。
        "M1089 点页码不按页码算偏移（点第 2 页还停在第一段）",
        INDEX,
        "p.offset=(n-1)*(p.limit||30);",
        "p.offset=0;",
        "test_list_is_the_default_view_with_pagination",
    ),
    # 第 152 轮（PPT 页两板块）：M1090–M1096 守左栏分类 / 两块顺序 / 共用表尾。
    # 第 153 轮（PPT 页对齐参照图）：M1097–M1100 守选用同步 / 操作条 / 生成面板。
    # 第 154 轮（三页区块结构对齐 RAG实战）：M1101–M1108 守 Tab 栏 / 共享检索面板 /
    # 头动作组 / 问答顶栏身份。
    (
        "M1104 召回测试栏注入时用了别人的前缀（两处面板 id 撞车）",
        INDEX,
        "    host.innerHTML=ksPanelHtml('kbr','kbRecallRun()');",
        "    host.innerHTML=ksPanelHtml('ks','kbRecallRun()');",
        "test_recall_tab_injects_the_shared_panel_without_id_collision",
    ),
    (
        "M1105 问答顶栏标题写死（切到任何会话都不变）",
        INDEX,
        "    t.textContent=(curConvId&&c&&c.title)?c.title:'智能对话';",
        "    t.textContent='智能对话';",
        "test_head_shows_conversation_title_and_hides_clear_on_empty",
    ),
    (
        "M1106 「清空」常显（空对话上也摆一个危险按钮）",
        INDEX,
        "  if(b)b.style.display=hist.length?'':'none';",
        "  if(b)b.style.display='';",
        "test_head_shows_conversation_title_and_hides_clear_on_empty",
    ),
    # 第 155 轮（普通用户问答界面 + 主页提问）：M1109–M1113 守「新开页面」「读一次就删」
    # 「五个入口」「问题优化真接线」「RAG 开关不回到独立 chip」。
    (
        "M1109 主页发送不再新开问答页（就地切页，历史与上下文都留在当前标签）",
        INDEX,
        "  if(!afOpenPageInNewTab('chat')){",
        "  if(!(showPage('chat'),true)){",
        "test_home_has_an_ask_box_wired_to_a_new_tab",
    ),
    (
        "M1110 带过来的问题读完不删键（刷新那个标签会再问一遍）",
        INDEX,
        # 第 171 轮：待发问题载荷从字符串改成 JSON（{q, model}），变量名随之改为 raw
        "  try{raw=localStorage.getItem(AF_PENDING_ASK_KEY);localStorage.removeItem(AF_PENDING_ASK_KEY);}catch(e){return;}",
        "  try{raw=localStorage.getItem(AF_PENDING_ASK_KEY);}catch(e){return;}",
        "test_chat_consumes_the_pending_ask_exactly_once",
    ),
    (
        "M1112 「问题优化」点了不切策略（按钮变成装饰）",
        INDEX,
        "  sel.value=on?'none':'multi_query';",
        "  sel.value=on?'none':'none';",
        "test_optimize_toggles_multi_query_and_turns_on_retrieval",
    ),
    # 第 156 轮（页面外壳照普通用户界面）：M1114–M1116 守面包屑 / 表尾计数 / 页码无障碍。
    # 第 157 轮（列表页模板）：M1117–M1118 守「一张卡 + 工具条 + 页签」。
    (
        # 第 189 轮：取值链守卫扩到 `.textContent` 之后才有牙。
        # 计数行的 id 被改名 = 跑到 tcLoad 时抛 null，而旧正则（只看
        # `.value` / `.innerHTML`）完全看不见这种写法 —— 这条变异就是它的探针。
        "M1113 计数行 id 改名（textContent 取值点失去来源）",
        INDEX,
        'id="tcCount"',
        'id="tcCountX"',
        "test_every_value_use_has_a_source",
    ),
    # 第 221 轮（照参考站重排插画 + 白底板）：编号跳过 M1114–M1118（第 156/157 轮
    # 的注释已把它们记在别的守卫名下）。
    (
        "M1119 白色厚底板不再是 slab（退回贴平的一块色卡）",
        INDEX,
        '<g class="af-art-slab af-art-far" data-role="panel"',
        '<g class="af-art-far" data-role="panel"',
        "test_the_art_rests_on_a_soft_back_panel",
    ),
    (
        # 板比卡还小 = 露不出板边，「卡压在板上」的构图就没了。
        "M1120 底板缩到比图表卡还小（板边露不出来）",
        INDEX,
        'x="252" y="148" width="292" height="270" rx="24" fill="url(#afArtCardFace)"',
        'x="252" y="148" width="180" height="150" rx="24" fill="url(#afArtCardFace)"',
        "test_the_art_rests_on_a_soft_back_panel",
    ),
]

#: **本机专属**变异：目标文件不在版本控制里（`.gitignore`：`docs/*` 本地保留、不上传）。
#: 本机 docs 在 → 与全量一起检查；CI 上 docs 不在 → 这两条**不在场**，
#: 不是「通过」也不是「失败」，故单列，避免把 CI 的绿当成它们的绿
#: （判据同 check_anchors：子集的「全绿」不是全量的「全绿」）。
MUTATIONS_LOCAL_ONLY = [
    (
        # 第 72 轮：部署文档把密钥变量名写错 —— 配了不生效，静默回落到随机密钥。
        # 第 113 轮重指锚点：指南改用「生成随机密钥」示例，`your-secret-key`
        # 这个占位值已经不在正文里，锚点跟着改到 7.1 节那行真实示例。
        "M487 部署文档把密钥变量名写错（配了不生效）",
        ROOT / "docs/生产环境部署指南.md",
        "AF_JWT_SECRET=<openssl rand -base64 48 的输出>",
        "JWT_SECRET_KEY=<openssl rand -base64 48 的输出>",
        "test_key_secret_has_exactly_one_name",
    ),
    (
        # 第 72 轮：部署指南把鉴权开关写成代码不认的名字（默认关闭 = 不设防）。
        # 第 113 轮重指：老锚点改的是正文里第一处 `AF_AUTH_ENABLED=true`
        # （在 1.1 节的表格里，不是行首），`claimed_names()` 按行首取名字，
        # 于是变异根本没改变声称集合 → 守卫照样绿。改锚 `.env` 样例里那一行，
        # 并把靶子换成**逐份文档**的 `test_deploy_guide_claims_only_real_names`
        # （老靶子只看所有材料合起来的总账，改一处永远不会红）。
        "M489 部署指南把鉴权开关写成代码不认的名字",
        ROOT / "docs/生产环境部署指南.md",
        "AF_AUTH_ENABLED=true\nAF_JWT_SECRET=\n",
        "AF_AUTH_ON=true\nAF_JWT_SECRET=\n",
        "test_deploy_guide_claims_only_real_names",
    ),
]


def pytest_is_available() -> tuple[bool, str]:
    """本脚本的解释器能不能起 pytest。**不假设，现场问一次**（第 85 轮）。

    理由：解释器 import 不了 pytest 时，`PY -m pytest` 在**导入期**就崩、退码非 0，
    而「抓住」的旧判据只看退码 —— 于是**全量每一条变异都被记成「已抓住」**，
    实际一条测试都没跑（实测：托管解释器没配 `.pylibs` 时
    `No module named 'pytest'`）。**先证明能量，再采信读数。**
    """
    proc = subprocess.run(
        [PY, "-m", "pytest", "--version"],
        cwd=str(ROOT),
        env=ENV,
        capture_output=True,
        text=True,
        timeout=120,
        encoding="utf-8",
        errors="replace",
    )
    text = ((proc.stdout or "") + (proc.stderr or "")).strip()
    last = text.splitlines()[-1] if text else f"rc={proc.returncode}"
    return proc.returncode == 0, last


def run_tests(expr: str) -> tuple[str, str]:
    """返回 ``(判定, 摘要)``，判定 ∈ ``{"caught", "missed", "notmeasured"}``。

    **第 85 轮**：本函数原先只把 ``returncode != 0`` 读成「抓住」—— 那会把两种
    **没量成**也算成「已抓住 ✓」：
      ① `-k` 选不中任何用例 → pytest 退 **5**（不是断言失败）；
      ② 解释器**压根起不了 pytest** → 每条变异的 pytest 都在导入期崩，
         **全量报 N/N 全抓而其实一条测试都没跑**。
    判据：**「抓住」必须证明至少有一条用例真的跑了并失败** —— 从 pytest 输出里
    找「失败/错误条数」；找不到就记「没量成」，绝不记「抓住了」。
    """
    proc = subprocess.run(
        [PY, "-m", "pytest", "-q", "--no-cov", "-p", "no:cacheprovider", *TEST_FILES, "-k", expr],
        cwd=str(ROOT),
        env=ENV,
        capture_output=True,
        text=True,
        timeout=600,
        encoding="utf-8",
        errors="replace",
    )
    out = (proc.stdout or "") + "\n" + (proc.stderr or "")
    lines = [ln for ln in out.strip().splitlines() if ln.strip()]
    summary = lines[-1] if lines else f"rc={proc.returncode}"
    if proc.returncode == 5 or "no tests ran" in out:
        return "notmeasured", "没选到用例（pytest 退 5）—— 不算抓住"
    # 只看 **stderr**：解释器 import 不了 pytest 时，`ModuleNotFoundError` 落在 stderr；
    # 而 stdout 里出现同一个字符串，多半是 pytest 把**测试源码**（某条守卫的桩里
    # 就写着 `"No module named 'pytest'"`）连同失败一起打印出来 —— 那是假线索
    # （第 85 轮实测踩过：这条判据差点把「真抓住」误报成「没量成」）。
    if "No module named 'pytest'" in (proc.stderr or ""):
        return "notmeasured", "解释器起不了 pytest —— 这次没量成"
    if proc.returncode != 0:
        if re.search(r"\d+ (failed|error)", out):
            return "caught", summary
        #: **第 116 轮**：这一档原先只说「可能没量成」，把 pytest 自己打的最后一行
        #: 扔了 —— 于是 M446 偶发失败两次，两次都只有这句话，只能靠单跑复现。
        #: 判「没量成」就必须给出「没量成」的证据（同第 95/98/115 轮）。
        return "notmeasured", (
            f"退码 {proc.returncode} 但没看见用例失败 —— 可能没量成"
            f"（最后输出：{lines[-1][:160] if lines else '空'}）"
        )
    return "missed", summary


#: 判定的中文标签（表格与汇总共用一处，免得两处文案漂移）。
_VERDICT_LABEL = {"caught": "已抓住 ✓", "missed": "未被抓住 ✗", "notmeasured": "没量成 ✗"}


def patch(text: str, old: str, new: str):
    """按实际行尾匹配（仓库里是 CRLF，脚本里写的是 LF）。"""
    for a, b in ((old, new), (old.replace("\n", "\r\n"), new.replace("\n", "\r\n"))):
        if a in text:
            return text.replace(a, b, 1)
    return None


_ANCHOR_CACHE: dict = {}

# 锚点自检的**探针**：一条锚点在仓库里必然找不到的假变异。
# 它必须被 check_anchors() 报出来 —— 否则「N 条锚点都在」这句话没有意义
# （判据同第 32/33 轮：一把只会说「没问题」的尺子等于没有尺子）。
#
# 注意锚点文字是**运行时拼出来的**：写成字面量的话，它就出现在本文件里，
# 于是 patch() 会匹配上它自己 —— 探针就永远「找得到」，等于没探针。
# （实测踩过：探针的**后半段**被另一条变异的 `old` 字符串带进了文件，
#  于是拼接结果又出现了。所以这里连片段都拆开拼。）
_ANCHOR_PROBE_NAME = "__AF-ANCHOR-PROBE__（探针：一个必然找不到的锚点）"
_ANCHOR_PROBE_TEXT = "__AF-" + "ANCHOR-" + "PROBE-" + "9f3c2a1b 这段文字在仓库里必然不存在"
_ANCHOR_PROBE = (
    _ANCHOR_PROBE_NAME,
    ROOT / "scripts" / "check_guards_mutation.py",
    _ANCHOR_PROBE_TEXT,
    "x",
    "no_such_test",
)


def _read(path):
    if path not in _ANCHOR_CACHE:
        _ANCHOR_CACHE[path] = io.open(path, encoding="utf-8", newline="").read()
    return _ANCHOR_CACHE[path]


def _atomic_write(path, data):
    """先写同目录临时文件，再 `os.replace` 原子替换。

    旧写法是**先截断再写**（``open(path, "w").write(...)``），门 B 跑到一半
    被终止时文件就留在 0 字节（第 121 轮实测：``templates/index.html`` 被清空，
    随后门 C 六处「失败」全是这个假象）。变异是就地改写业务源码，
    任何一次中止都不允许把文件弄丢。

    第 124 轮 W77：替换这一步会撞上 Windows 的**瞬时占用**（实测
    ``PermissionError: [WinError 5]``，把整批变异带走、退码 1 读成「代码有毛病」）。
    杀毒/索引器扫到新写入的文件时就会这样，重试两次即过 —— 所以这里**有界重试**，
    重试完仍失败才抛（抛出去也不能被读成「有毛病」，见 `main()` 的「没量成」分支）。
    """
    tmp = path.with_name(f".{path.name}.af-mutation-tmp")
    try:
        with io.open(tmp, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        _replace_with_retry(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def _replace_with_retry(src, dst, tries: int = 3, wait: float = 0.2) -> None:
    """`os.replace` 的有界重试（只认 Windows 的共享冲突，别的不重试）。"""
    for attempt in range(tries):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt + 1 >= tries:
                raise
            _sleep(wait * (attempt + 1))


def _sleep(seconds: float) -> None:
    """单独一个钩子：守卫要能把它换成「什么都不等」，否则重试测试拖慢整轮。"""
    import time

    time.sleep(seconds)


def active_mutations() -> list:
    """活跃变异清单：是否纳入「本机专属」两条，取决于 `docs/` 在不在仓库。

    - 本机：`docs/` 在工作区里 → 含 M487/M489。
    - CI：`docs/*` 按 `.gitignore` 不上传 → 这两条**不在场**，不纳入，
      以免被误报成「通过」（它们不在 CI 的职责内，本机跑才算数）。
    """
    local_only = list(MUTATIONS_LOCAL_ONLY) if (ROOT / "docs").is_dir() else []
    return [*MUTATIONS, *local_only]


def check_anchors() -> list[str]:
    """检查**每一条**变异的锚点还在不在（不跑测试，几秒完成）。

    第 33 轮新增。**锚点烂掉 = 这条守卫已经不在守任何东西了。**
    它会以 ``SETUP-FAIL`` 的形式出现在结果里，但只在**全量跑**时才碰得到 ——
    子集跑（``M28``）根本不会走到它，于是它可以烂很多轮没人发现。

    实测代价：M145 的锚点从**第 29 轮**起就烂了（中间件改走 `check_identity`，
    `get_user_from_token(extract_bearer_token(...))` 那两行被删）。
    而中间几轮报的「N/N 全绿」都是**子集跑**的数字 ——
    **子集的「全绿」不是全量的「全绿」**，两者不能混着写。

    本函数自带探针（见 ``_ANCHOR_PROBE``）：先证明它**能**报出一个坏锚点，
    再采信它的「全都在」。
    """
    bad: list[str] = []
    for name, path, old, _new, _expr in [*active_mutations(), _ANCHOR_PROBE]:
        try:
            text = _read(path)
        except OSError as exc:  # noqa: BLE001
            bad.append(f"{name}：目标文件读不到（{path}）：{exc}")
            continue
        if patch(text, old, "") is None:
            try:
                rel = path.relative_to(ROOT)
            except ValueError:
                rel = path
            bad.append(f"{name}（{rel}）找不到要替换的片段 —— 锚点已烂，守卫不再有效")

    # 探针必须被报出来；没报出来说明这个检查根本没在工作。
    if not any(_ANCHOR_PROBE_NAME in b for b in bad):
        return bad + ["锚点自检失效：探针（一个必然找不到的锚点）没有被报出来"]
    return [b for b in bad if _ANCHOR_PROBE_NAME not in b]


def unselectable_anchors() -> list[str]:
    """每条锚点的 `-k` 选择式必须真能在 `TEST_FILES` 里选到用例（不跑 pytest，几秒完成）。

    第 116 轮 M710 第一次报「没量成」，守的 `tests/test_helpers.py` 根本不在池里。
    `check_anchors()` 只验「要替换的片段还在不在」，验不到「选不选得中」——
    而**池外的文件不是「跑得慢」，是「永远选不中」**：钉在它上面的锚点
    每次都退 5、每次被判「没量成」，跟「判据没牙」在结果里长得一模一样。
    """
    defined: set[str] = set()
    for rel in TEST_FILES:
        try:
            src = (ROOT / rel).read_text(encoding="utf-8")
        except OSError:
            continue
        defined |= set(re.findall(r"^[ \t]*(?:async )?def (\w+)", src, re.M))
        defined |= set(re.findall(r"^class (\w+)", src, re.M))
    bad: list[str] = []
    for name, _path, _old, _new, expr in active_mutations():
        # `-k` 是**子串**匹配，不是等值：老锚点里大量写成不带 `test_` 前缀的短名
        # （`-k frontend_requests_upper_limit` 命中 `test_frontend_requests_upper_limit`），
        # 按等值判会把它们全报成「选不中」。
        ids = [t for t in re.split(r"\s+(?:and|or|not)\s+|\s+", expr) if t]
        if not any(t in n for t in ids for n in defined):
            bad.append(f"{name}：`-k {expr}` 在 TEST_FILES 里选不到任何用例")
    return bad


def parse_only(argv: list[str]) -> list[str]:
    """解析「只跑哪些变异」的过滤前缀。

    两种入口都支持（**第 94 轮**加的多前缀，供「本轮只跑新增锚点」用）：

    * `--only M554,M555` —— 逗号/空格分隔的**多个**前缀（可精确到本轮新增的那几条）；
    * 裸位置参数 `M55` —— 旧的单前缀写法，保持兼容。

    返回空列表 = 全量。裸参数只认 `M<数字>` 形状 —— 免得把 pytest 自己的
    参数（`tests/…`）当成前缀（那是「第二种来源」，会悄悄改变选中的集合）。
    """
    if "--only" in argv:
        i = argv.index("--only")
        spec = argv[i + 1] if i + 1 < len(argv) else ""
        return [p for p in re.split(r"[,\s]+", spec.strip()) if p]
    if len(argv) > 1 and re.match(r"^M\d", argv[1]):
        return [argv[1]]
    return []


def select_mutations(mutations, only: list[str]):
    """按前缀筛出要跑的变异；`only` 为空 = **全量**。

    抽成纯函数是为了让守卫测试能直接断言「`--only M554` 只选到 M554」——
    否则「只跑子集」这个开关一旦失效（比如退化成忽略过滤、跑全量），
    没有任何东西会说话。
    """
    if not only:
        return list(mutations)
    return [m for m in mutations if any(m[0].startswith(p) for p in only)]


class OptionError(ValueError):
    """命令行参数给坏了（第 123 轮 W64）。"""


def validate_argv(argv: list[str]) -> None:
    """拒绝未知参数与坏掉的 ``--only``（第 123 轮 W64）。

    起因：把 ``--mutations M577``（那是 ``final_sweep`` 的参数）传给本脚本时，
    旧实现静默忽略未知参数 → **直接跑全量**；``--only`` 不带值时同理。
    「给了但给坏了」必须报错，而不是换一种跑法（判据同 ``final_sweep.option_value``）。
    """
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--check-anchors":
            i += 1
            continue
        if arg == "--only":
            if i + 1 >= len(argv) or argv[i + 1].startswith("-"):
                raise OptionError("--only 后面没有值 —— 不许把它当成默认全量")
            bad = [
                p for p in re.split(r"[,\s]+", argv[i + 1].strip())
                if p and not re.match(r"^M\d", p)
            ]
            if bad:
                raise OptionError(f"--only 含未知前缀 {'/'.join(bad)}（应形如 M731,M732）")
            i += 2
            continue
        if re.match(r"^M\d", arg):
            i += 1
            continue
        raise OptionError(
            f"未知参数 {arg}（本脚本只认 `--only M731,M732` 与 `--check-anchors`）"
        )


def main() -> int:
    # 只在**作为脚本直接运行**时校验命令行：pytest 进程内调用 `main()` 时
    # 的 sys.argv 是 pytest 自己的（含 tests/…），不能按本脚本的参数面判。
    if Path(sys.argv[0]).name.lower() in ("check_guards_mutation.py", "check_guards_mutation"):
        try:
            validate_argv(sys.argv[1:])
        except OptionError as exc:
            print(f"参数错误：{exc}")
            return 2
    # 可选前缀过滤：``--only M554,M555`` 只跑指定几条；裸 ``M55`` 只跑 M55x。
    # **第 94 轮**：全量 561 条约 40 分钟，纯增量轮次没必要每回都等 ——
    # 只跑本轮新增/改动的锚点即可（改动了现有锚点目标文件的轮次才跑全量）。
    only = parse_only(sys.argv)

    # 锚点自检：**永远覆盖全量清单**，不受前缀过滤影响。
    # 理由见 check_anchors()：烂掉的锚点只在全量跑时才露头。
    anchor_problems = check_anchors()
    if anchor_problems:
        print("=== 锚点自检失败（这些守卫已经不在守东西了）===")
        for p in anchor_problems:
            print(f"  **失败** {p}")
        print("请把锚点改到当前代码上，或删掉这条变异。")
        return 2
    print(f"锚点自检 通过（{len(active_mutations())} 条变异的锚点都在）")

    # 第 85 轮：先证明**这把尺子这次能量到东西** —— 解释器起不了 pytest 时，
    # 每条变异的退码都非 0，会**全量误报「已抓住」**（实测：托管解释器没配
    # `.pylibs` 时 `No module named 'pytest'`，全量 N/N 而一条测试都没跑）。
    ok, why = pytest_is_available()
    if not ok:
        print("**没量成**：本脚本的解释器起不了 pytest，所有变异都会被误判成「已抓住」。")
        print(f"  解释器：{PY}")
        print(f"  现象：{why}")
        print("  本机请用**托管解释器 + PYTHONPATH=.pylibs**（配套的一对）运行本脚本。")
        return EXIT_NO_ENV

    picked = select_mutations(active_mutations(), only)
    if not picked:
        print(f"没有匹配 {only!r} 的变异")
        return 2

    scope = "全量" if not only else f"子集 {','.join(only)}"
    print(f"本轮范围：{scope}（{len(picked)} 条）")

    rows = []
    for name, path, old, new, expr in picked:
        raw = path.read_bytes()
        try:
            text = io.open(path, encoding="utf-8", newline="").read()
            mutated = patch(text, old, new)
            if mutated is None:
                rows.append((name, "SETUP-FAIL", "找不到要替换的片段"))
                continue
            try:
                _atomic_write(path, mutated.encode("utf-8"))
            except PermissionError as exc:
                # 第 124 轮 W77：这一步失败时**原文件一个字都没变**（替换没发生），
                # 但这条变异量不了了。按退出码约定 1 读作「量够了，但有失败」=
                # 「被测对象有毛病」，而真相是「尺子这一条没量成」——报 **4**。
                print(f"**没量成**：{name} 写入 {path} 被系统挡下（{exc}）")
                print("  原文件未被改动；这是环境（文件占用），不是被测对象的缺陷。")
                return EXIT_NO_ENV
            verdict, summary = run_tests(expr)
            rows.append((name, _VERDICT_LABEL.get(verdict, verdict), summary))
        finally:
            _atomic_write(path, raw)
        print(f"  {rows[-1][0]} -> {rows[-1][1]}  [{rows[-1][2]}]", flush=True)

    print("\n=== 变异检验结果 ===")
    bad = 0
    for name, verdict, summary in rows:
        print(f"{verdict:>10}  {name}   {summary}")
        if "✗" in verdict or "FAIL" in verdict:
            bad += 1
    print(f"\n{len(rows) - bad}/{len(rows)} 条变异被守卫抓住（「没量成」不计入抓住；范围：{scope}）")
    return 1 if bad else 0


if __name__ == "__main__":
    # `--check-anchors`：只验锚点、不跑测试（几秒）。守卫测试用这个入口，
    # 免得每跑一次守卫都要等十几分钟的变异检验。
    if "--check-anchors" in sys.argv:
        _problems = check_anchors()
        _blind = unselectable_anchors()
        for _p in _problems:
            print(f"**失败** {_p}")
        for _p in _blind:
            print(f"**选不中** {_p}")
        print(f"锚点自检 {'通过' if not _problems and not _blind else '失败'}（{len(active_mutations())} 条）")
        sys.exit(0 if not _problems and not _blind else 2)
    sys.exit(main())
