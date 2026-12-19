"""AIHUB 主应用。

启动时：
1. 接好日志（必须在最前，否则启动期 INFO 一个字都看不见）
2. 初始化数据库（建表 + 默认管理员）
3. 跑一次启动自检（只告警、不阻断）
4. 挂载全部 API 路由（认证 / 对话 / 问答 / 反馈推荐 / 知识库 / 智能体 / 高级功能 / 评估 / 监控 / 模型切换）
"""

import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path

# 以 `python app/main.py` 直接运行时，sys.path[0] 是 app/ 目录而不是项目根目录，
# 导致 `import app.*` 找不到 app 包。这里把项目根目录补进 sys.path，保证两种运行方式都可用。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

# 加载环境变量
load_dotenv()

from app.core import DatabaseFactory, get_config, get_logger
from app.core.app_info import APP_NAME
from app.core.auth import ensure_secret_usable_across_replicas
from app.core.database import resolve_database_url
from app.core.logger import LoggerFactory
from app.core.migrations import upgrade_database
from app.core.supported_formats import accept_attribute, describe, supported_formats
from app.core.validator import check_startup
from app.core.vectorstore_settings import (
    describe_vectorstore,
    ensure_vectorstore_shared_across_replicas,
)
from app.middleware.rate_limit import replica_count
from app.services.bootstrap import ensure_default_admin, ensure_default_tag_categories

logger = get_logger("main")

# ============ 启动生命周期 ============


@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用启动/关闭钩子。"""
    # **日志必须在其它一切之前接好**（第 30 轮）。
    # 在这之前 ``LoggerFactory.initialize()`` 从来没被调用过：
    # root 上一个 handler 都没有，于是 ``logger.info`` 全部被
    # ``logging.lastResort``（WARNING 级）挡掉 —— 全站 108 条 INFO
    # 一个字都不会出现，而 warning/error 照常出现。
    # 放在 lifespan 的第一行，是为了让「数据库初始化完成」这类
    # 启动期 INFO 也看得见；放在 init_database 之后就会漏掉它们。
    LoggerFactory.initialize_from_config()
    # 多副本 + 没配 JWT 密钥 = 每个副本一把随机密钥，跨副本的请求随机 401。
    # 这类配置错误在单副本开发机上永远复现不出来，所以**启动就报错**，
    # 而不是等用户带着「登录一会儿就好一会儿就 401」来找人排查（第 124 轮取证）。
    replicas = replica_count(get_config("rate_limit", {}) or {})
    ensure_secret_usable_across_replicas(replicas)
    # 多副本 + 本地向量库 = 每个副本各写一份目录：文档能上传、对面检索不到，
    # 而两边都显示「已入库」。同 JWT 临时密钥一样属于「单副本永远复现不出来」
    # 的配置错误，所以启动就拦下（第 133 轮）。
    ensure_vectorstore_shared_across_replicas(replicas)
    init_database_on_startup()
    # 第 114 轮 W7：启动自检**必须真的被跑一次**。
    # 在此之前 `check_startup()` 全仓零调用方 ——「有检查、没人跑」正是
    # A/C 两把尺子点名的形态：它检查依赖、目录、配置文件是否真的读出了东西，
    # 而这些结论过去只存在于一段永远不会执行的代码里。
    # 口径：**只报不改、只警告不阻断**。自检失败说明的是「某个可选能力缺失」，
    # 把应用拦在启动之外会让一个提示升级成全站不可用（第 30 轮日志同一条教训）。
    try:
        if not check_startup():
            logger.warning("启动自检未通过：可选能力可能不可用，但不阻断启动（详见自检输出的告警行）")
    except Exception as exc:  # noqa: BLE001 - 自检本身出问题同样不该阻断启动
        logger.warning(f"启动自检未能运行: {exc}")
    yield
    # 用量台账是后台批量落盘的（第 122 轮）：正常关闭必须补最后一笔，
    # 否则「优雅停机」也会丢掉最后一个落盘间隔的用量。
    usage_ledger.stop()
    # 共享 HTTP 客户端按事件循环缓存（第 122 轮）：关闭时一并收掉
    await aclose_shared_async_client()
    DatabaseFactory.close()
    logger.info("应用已关闭")


def init_database_on_startup() -> None:
    """初始化数据库并保证默认管理员存在。"""
    try:
        # 确保 data 目录存在
        data_dir = Path("data")
        data_dir.mkdir(parents=True, exist_ok=True)

        # 加载数据库 URL。**走唯一的解析实现**（第 31 轮）：
        # 环境变量 DATABASE_URL > config.yaml 的 database.url > 默认值
        # （sqlite:///<项目根>/data/aihub.db，锚定项目根而非当前工作目录）。
        # 修之前这里自己拼了一个 cwd 相对的 data/aihub.db，而
        # app/core/database.py 里另有一份默认值 data/app.db（该文件不存在）
        # —— 同一个语义两处实现、两个默认值。
        database_url = resolve_database_url()
        DatabaseFactory.initialize(database_url)
        # 建表/升级走 Alembic（第 102 轮）。不再是 create_all：
        # 那条路径只能加表加列，删列/改类型/降级都做不到，也追不到版本。
        # 旧库（有表、无 alembic_version）由 upgrade_database 自动接管。
        upgrade_database(database_url)
        # 旧字段 → links 的数据迁移放在 schema 迁移之后：旧库接管时
        # 不会重放历史 revision，这一步必须显式执行（幂等）。
        DatabaseFactory.migrate_index_question_links()

        # 保证默认管理员存在（口令来源见 app/services/bootstrap.py）
        ensure_default_admin()
        # 标签分类表为空时播种参考站的 4 个默认分类（幂等，失败不阻断启动）
        ensure_default_tag_categories()
        # 回收站过期清理（第 57 轮）：启动时顺手清一次。
        # **失败不阻断启动**——最坏情况是过期条目晚点才被清（手动触发兜底）；
        # 但绝不能静默：留一条 warning，否则「过期条目越堆越多」无迹可循。
        try:
            from app.services.trash_service import TrashService

            r = TrashService.cleanup_expired()
            if r.get("total"):
                logger.info(f"启动清理回收站：{r['total']} 条（保留 {r['retention_days']} 天）")
            elif r.get("skipped"):
                logger.info(f"回收站自动清理跳过：{r.get('reason')}")
        except Exception as exc:  # pragma: no cover
            logger.warning(f"启动清理回收站失败（不影响启动）: {exc}")
        logger.info("数据库初始化完成")
    except Exception as e:  # pragma: no cover
        logger.error(f"数据库初始化失败（应用仍可启动）: {e}")


# ============ 应用实例 ============

app = FastAPI(
    title=APP_NAME,
    description="AI Agent工作流编排平台",
    version="1.0.0",
    lifespan=lifespan,
)

templates = Jinja2Templates(directory=str(Path(__file__).resolve().parents[1] / "templates"))

# ============ 路由挂载 ============

from app.api.advanced_api import router as advanced_router
from app.api.agent_api import router as agent_router
from app.api.analytics_api import router as analytics_router
from app.api.analysis_api import router as analysis_router
from app.api.training_model_api import router as training_model_router
from app.api.apikey_api import router as apikey_router
from app.api.auth_api import router as auth_router
from app.api.chat_api import router as chat_router
from app.api.content_api import router as content_router
from app.api.conversation_api import router as conversation_router
from app.api.dataset_api import router as dataset_router
from app.api.enterprise_api import router as enterprise_router
from app.api.evaluation_api import router as evaluation_router
from app.api.feedback_api import router as feedback_router
from app.api.knowledge_base_api import router as knowledge_base_router
from app.api.logs_api import router as logs_router
from app.api.model_api import router as model_router
from app.api.help_api import router as help_router
from app.api.trash_api import router as trash_router
from app.api.model_eval_api import router as model_eval_router
from app.api.monitor_api import router as monitor_router
from app.api.multimodal_api import router as multimodal_router
from app.api.ppt_api import router as ppt_router
from app.api.prompt_api import router as prompt_router
from app.api.rag_chat_api import router as rag_chat_router
from app.api.runtime_api import router as runtime_router
from app.api.skills_api import router as skills_router
from app.api.tools_api import marketplace_router
from app.api.tools_api import router as tools_router
from app.api.user_api import router as user_router
from app.api.workflow_api import router as workflow_router

app.include_router(model_router)
app.include_router(agent_router)
app.include_router(monitor_router)
app.include_router(evaluation_router)
app.include_router(chat_router)
app.include_router(auth_router)
app.include_router(conversation_router)
app.include_router(feedback_router)
app.include_router(knowledge_base_router)
app.include_router(advanced_router)
app.include_router(tools_router)
app.include_router(skills_router)
app.include_router(marketplace_router)
app.include_router(workflow_router)
app.include_router(rag_chat_router)
app.include_router(runtime_router)
app.include_router(multimodal_router)
app.include_router(enterprise_router)
app.include_router(content_router)
app.include_router(analysis_router)
app.include_router(training_model_router)
app.include_router(dataset_router)
app.include_router(model_eval_router)
app.include_router(ppt_router)
app.include_router(user_router)
app.include_router(apikey_router)
app.include_router(analytics_router)
app.include_router(prompt_router)
app.include_router(logs_router)
app.include_router(trash_router)
app.include_router(help_router)

# ============ 中间件（鉴权 + 限流 + API 计费用量记录）与全局异常处理 ============

from app.enterprise.billing import register_usage_middleware, usage_ledger
from app.core.http_client import aclose_shared_async_client
from app.middleware import register_auth, register_exception_handlers, register_request_logging
from app.middleware.rate_limit import register_rate_limit

# 说明：中间件按注册逆序生效。鉴权最后注册 → 最先执行，
# 未认证的请求在进入限流与用量记录之前就被挡掉。
# 限流与用量记录互不影响。
register_usage_middleware(app)
register_rate_limit(app)
register_auth(app)
# 请求日志挂在鉴权**之外**（最外层）：401 也要有 request_id，
# 否则 `exception_handler.py` 读的 `request.state.request_id` 恒为 "unknown"，
# 用户拿着 500 报错来找人排查时，日志里对不上号。
register_request_logging(app)

# 统一异常出口：BaseException → 各自状态码（404/400/...），
# ValueError → 400，其余未捕获异常 → 500 + request_id。
# API 层用 `except BaseException: raise` 把领域异常透传到这里。
register_exception_handlers(app)

# ============ 页面 & 基础接口 ============


@app.get("/", response_class=HTMLResponse)
def root(request: Request):
    """功能全面的主界面。

    直接读取并返回静态 HTML（不经过 Jinja2 渲染），
    避免页面中大量 JS 模板字符串 `${}`、`{}` 被 Jinja2 误解析。
    """
    index_path = Path(__file__).resolve().parents[1] / "templates" / "index.html"
    return HTMLResponse(
        content=index_path.read_text(encoding="utf-8"),
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
    )


# 前端静态资源（第 180 轮）：首页背景图这类大图不放 data URI，走静态挂载。
# 目录不存在时**不挂**：缺资源时页面只是没有背景图，而不是整个应用起不来。
_ui_assets = Path(__file__).resolve().parents[1] / "templates" / "assets"
if _ui_assets.is_dir():
    app.mount("/ui-assets", StaticFiles(directory=str(_ui_assets)), name="ui-assets")


@app.get("/qa", response_class=HTMLResponse)
def qa_console():
    """独立问答页（第 803 轮）：**一个独立网址** /qa。

    用户要的是「新开一个网址，界面还是智能问答界面」——所以这里不另写一套界面，
    而是返回主站的 index.html，只在 `<head>` 里注入 `window.__AF_EMBED__=1`，
    前端据此把左侧导航与顶栏藏掉。``?kbs=1,2`` 可带多个知识库。
    """
    page = Path(__file__).resolve().parents[1] / "templates" / "index.html"
    html = page.read_text(encoding="utf-8")
    flag = "<script>window.__AF_EMBED__=1;</script>"
    if "</head>" in html:
        html = html.replace("</head>", flag + "\n</head>", 1)
    else:
        html = flag + html
    return HTMLResponse(
        content=html,
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
    )


@app.get("/runtime", response_class=HTMLResponse)
def runtime_console():
    """智能体运行时控制台（静态页面，实时事件流可视化）。"""
    page = Path(__file__).resolve().parents[1] / "templates" / "runtime.html"
    return HTMLResponse(
        content=page.read_text(encoding="utf-8"),
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
    )


@app.get("/api/info")
def api_info():
    """系统信息（API 前缀版本）。"""
    return {
        "name": APP_NAME,
        "version": "1.0.0",
        "description": "AI Agent工作流编排平台",
        "current_provider": os.getenv("AI_PROVIDER", "company_internal"),
    }


@app.get("/api/kb/status")
def kb_status():
    """知识库状态（只读）：列出文档源目录与向量库信息，不引重依赖。

    **第 30 轮新增 ``supported_formats*`` 三个字段。** 上传卡片上那句
    「支持 pdf/txt/md/...」与 ``<input accept>`` 原先各自硬编码了一份清单，
    而它们与后端真正校验用的那份**一共四处**声明同一个事实 ——
    其中界面上那句已经漏了 ``.markdown``（界面在说一个错误的事实）。

    这里把**清单与两种渲染**都返回：前端一个字都不拼。
    让前端拼一次就等于多一个来源，而本轮修的正是「同一个清单被拼了四遍」。
    """
    import importlib.util

    root = Path(__file__).resolve().parents[1]
    kb_dir = root / "knowledge_base"
    vs_dir = root / "vectorstore"

    documents = []
    if kb_dir.exists():
        documents = sorted(p.name for p in kb_dir.rglob("*") if p.is_file())

    has_st = importlib.util.find_spec("sentence_transformers") is not None

    return {
        "knowledge_base_dir": str(kb_dir),
        "document_count": len(documents),
        "documents": documents[:50],
        "vectorstore_dir": str(vs_dir),
        "vectorstore_exists": vs_dir.exists(),
        # 第 133 轮：只报**配置**（local / http / invalid），不做连通性探测。
        # 多副本必须看这一项：local 模式下每个副本各写一份目录，
        # 「vectorstore_exists=true」只说明本副本建过目录，不代表别人查得到。
        "vectorstore": describe_vectorstore(),
        "rag_ready": has_st and bool(documents),
        "supported_formats": supported_formats(),
        "supported_formats_accept": accept_attribute(),
        "supported_formats_text": describe(),
        "deps": {
            "torch": importlib.util.find_spec("torch") is not None,
            "sentence_transformers": has_st,
        },
    }


@app.get("/metrics/prometheus", tags=["系统监控"])
def prometheus_metrics():
    """Prometheus 文本格式指标。"""
    try:
        from app.monitoring import get_metrics, get_metrics_content_type

        return Response(content=get_metrics(), media_type=get_metrics_content_type())
    except Exception:
        # 组件缺失时返回 CPU/内存等基础指标
        import psutil

        mem = psutil.virtual_memory()
        body = (
            "# HELP process_cpu_percent CPU usage percent\n"
            "# TYPE process_cpu_percent gauge\n"
            f"process_cpu_percent {psutil.cpu_percent(interval=0.1)}\n"
            "# HELP process_memory_available_bytes Memory available\n"
            "# TYPE process_memory_available_bytes gauge\n"
            f"process_memory_available_bytes {mem.available}\n"
            "# HELP process_memory_total_bytes Memory total\n"
            "# TYPE process_memory_total_bytes gauge\n"
            f"process_memory_total_bytes {mem.total}\n"
        )
        return Response(content=body, media_type="text/plain; version=0.0.4")


if __name__ == "__main__":
    import uvicorn

    from app.core import get_config

    # 地址与端口以 config.yaml 的 server 段为准；环境变量 HOST / PORT
    # 由 ConfigFactory._override_from_env 覆盖它（优先级更高）。
    #
    # 修之前这里写死 `host="0.0.0.0"`、端口只认 `os.getenv("PORT")` ——
    # config.yaml 的 server 段是一份**没人读的死配置**，改了不生效。
    # 接线时把配置里的 host 一并改成 0.0.0.0（原来是 127.0.0.1）：
    # 容器部署依赖监听所有网卡，接线不该顺手把远程访问掐掉。
    host = str(get_config("server.host", "0.0.0.0"))
    port = int(get_config("server.port", 8090))
    uvicorn.run(app, host=host, port=port)
