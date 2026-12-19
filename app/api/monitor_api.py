"""健康检查和监控API。"""

import time
from typing import Any, Dict

import psutil
from fastapi import APIRouter
from fastapi.responses import JSONResponse

from ..core.app_info import APP_NAME, APP_VERSION, runtime_info
from ..core import get_logger
from ..core.config import get_config
from ..core.provider_settings import current_provider
from ..core.cache import CacheFactory
from ..core.database import DatabaseFactory
from ..core.shared_revision import revision_path
from ..middleware.rate_limit import replica_count
from ..utils.helpers import utc_now

logger = get_logger(__name__)

router = APIRouter(tags=["系统监控"])

# 服务启动时间
START_TIME = time.time()


@router.get("/health", summary="健康检查")
def health_check():
    """**存活**探针：进程还能响应就 200。

    依赖通不通**不改变**这里的状态码 —— 数据库挂了重启进程也修不好，
    让编排系统对着 200/500 去重启只会放大故障。要问「能不能接流量」，
    问 `/ready`（第 99 轮把这两个问题拆开：原先只有这一个出口，
    「活着」被读成「能用」）。
    """
    try:
        checks = _dependency_checks()
        is_healthy = all(v == "healthy" for v in checks.values())

        return {
            "status": "healthy" if is_healthy else "unhealthy",
            "timestamp": utc_now().isoformat(),
            "uptime": int(time.time() - START_TIME),
            "checks": checks,
        }
    except Exception as e:
        logger.error(f"健康检查失败: {e}")
        return {
            "status": "unhealthy",
            "error": str(e),
        }


@router.get("/ready", summary="就绪检查")
def readiness_check():
    """**就绪**探针：依赖不通就回 **503**，编排系统据此摘流量（而不是重启）。

    与 `/health` 的分工是这一轮的全部理由：两个问题两个出口。
    合成一个时，负载均衡器会把「进程活着」当成「依赖可用」，
    于是一个连不上数据库的实例继续收流量，用户看到的是 500 而不是 503。
    """
    checks = _dependency_checks()
    ready = all(v == "healthy" for v in checks.values())
    return JSONResponse(
        status_code=200 if ready else 503,
        content={
            "status": "ready" if ready else "not_ready",
            "timestamp": utc_now().isoformat(),
            "checks": checks,
        },
    )


def _dependency_checks() -> Dict[str, str]:
    """依赖就绪检查（数据库 / 缓存）。

    抽成函数是因为**两个探针问的是同一个问题**：依赖到底通不通。
    原先它只长在 `/health` 里，而 `/health` 无论结果都回 200 ——
    「活着」与「能用」于是同形（第 99 轮的账）。
    """
    # 检查数据库
    db_status = "healthy"
    try:
        from sqlalchemy import text

        with DatabaseFactory.session_scope() as session:
            session.execute(text("SELECT 1"))
    except Exception as e:
        db_status = f"unhealthy: {e}"

    # 检查缓存
    cache_status = "healthy"
    try:
        cache = CacheFactory.get_cache()
        cache.set("health_check", "ok", ttl=10)
        if cache.get("health_check") != "ok":
            cache_status = "unhealthy: read/write failed"
    except Exception as e:
        cache_status = f"unhealthy: {e}"

    return {"database": db_status, "cache": cache_status}


@router.get("/metrics", summary="系统指标")
def metrics():
    """系统指标接口。

    返回系统运行指标，可用于监控。
    """
    try:
        # 系统指标
        cpu_percent = psutil.cpu_percent(interval=0.1)
        memory = psutil.virtual_memory()
        disk = psutil.disk_usage("/")

        # 缓存统计。取不到时不能只回一个空对象——前端无法区分
        # 「缓存未启用」与「缓存挂了」，只能显示成 0，反而误导。
        # 这里显式带上 available 标记，并留一条 warning 便于排查。
        cache_stats = {"available": False}
        try:
            cache = CacheFactory.get_cache()
            cache_stats = {"available": True, **(cache.get_stats() or {})}
        except Exception as exc:  # noqa: BLE001
            logger.warning("缓存统计获取失败: %s", exc)
            cache_stats = {"available": False, "reason": str(exc)}

        return {
            "timestamp": utc_now().isoformat(),
            "uptime": int(time.time() - START_TIME),
            "system": {
                "cpu_percent": cpu_percent,
                "memory": {
                    "total": memory.total,
                    "available": memory.available,
                    "percent": memory.percent,
                    "used": memory.used,
                },
                "disk": {
                    "total": disk.total,
                    "used": disk.used,
                    "free": disk.free,
                    "percent": disk.percent,
                },
            },
            "cache": cache_stats,
        }
    except Exception as e:
        logger.error(f"获取指标失败: {e}")
        return {"error": str(e)}


@router.get("/info", summary="系统信息")
def system_info():
    """系统信息接口。"""
    return {
        # 身份与运行时**取自唯一来源**（第 60 轮）：
        # 这里原先写死旧品牌名 + "python": "3.10+" ——
        # 第 39 轮改名 AIHUB 时漏了这处，监控页与系统设置页把这段 JSON
        # 原样丢在页面上，于是「旧名字」一直挂着没人发现。
        "name": APP_NAME,
        "version": APP_VERSION,
        "python": runtime_info()["python_short"],
        "framework": "FastAPI",
        # 「能力清单」原先在这里写死了 5 项（RAG问答/混合检索/多智能体/…），
        # 而平台实际有 8 大模块、40 个页面 —— 又一处**声明与事实对不上**，
        # 而且它藏在 JSON 里，没人会去核对（第 60 轮）。
        # 改成指向**唯一来源**：能力与规模由 /api/help/about 现场数。
        "capabilities": {
            "about_url": "/api/help/about",
            "note": "能力清单与规模数字在 /api/help/about（现场数，不写死）",
        },
        # 这一段里曾经有两个**幽灵键**：config.yaml 里既没有 llm 段也没有 cache 段，
        # 全仓也没有任何 config.set("llm...") / config.set("cache...")，于是
        # get_config 恒返回硬编码兜底值——而监控页「系统信息」与系统设置页
        # 「服务信息」把这个 JSON 原样 <pre> 展示，用户看到的是「配置」，其实是常量。
        # 实测（修复前）：页面显示 llm_provider = "tongyi"，实际生效 company_internal。
        "config": {
            # 「当前提供商」只认 provider_settings 的解析结果，与 /api/models/current 同口径
            "llm_provider": current_provider(),
            # 缓存后端要**问活的对象**，不要另写一份解析：
            # config.yaml 里没有 cache 段，真实后端由 CacheFactory._create_cache 决定。
            "cache_backend": type(CacheFactory.get_cache()).__name__.removesuffix("Cache").lower(),
        },
        # 多副本部署的自检面（第 127 轮 W70）。这两项是**运维可核对的事实**，
        # 不是推断：副本数与限流同一口径；缓存是不是共享后端决定「跨副本失效」
        # 靠谁生效。内存后端下各副本必须共用同一个版本号文件，否则「停用账号」
        # 在别的副本上要等一个 TTL —— 文件路径贴出来，运维一眼能看出分目录了。
        "cluster": {
            "replicas": replica_count(get_config("rate_limit", {}) or {}),
            "cache_shared": bool(getattr(CacheFactory.get_cache(), "shared", False)),
            "cache_invalidation": (
                "shared-backend"
                if getattr(CacheFactory.get_cache(), "shared", False)
                else "shared-revision-file"
            ),
            "cache_revision_file": str(revision_path()),
        },
    }
