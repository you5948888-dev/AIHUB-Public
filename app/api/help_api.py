"""帮助中心接口（第 60 轮）。

给「帮助」页提供**可量的事实**：应用身份、运行时、接口与页面规模、
依赖可用性。全部取自现场，不写死 —— 写死的数字在改完之后会继续撒谎，
而帮助页恰恰是用户最相信的地方。

路径：

    GET /api/help/about    关于系统（身份 + 运行时 + 规模 + 依赖）
"""

from fastapi import APIRouter, HTTPException

from ..core import BaseException, get_logger
from ..core.app_info import APP_NAME, APP_TAGLINE, APP_VERSION, code_stats, runtime_info

logger = get_logger(__name__)

router = APIRouter(prefix="/api/help", tags=["帮助"])


@router.get("/about", summary="关于系统")
def about():
    """应用身份 / 运行时 / 规模 / 依赖。

    规模数字**现场数**（`app.openapi()` 数接口、数文件、数前端行数）——
    写死的「支持 XX 个接口」在加完接口之后就是假话。
    """
    try:
        from ..main import app as _app

        try:
            spec = _app.openapi()
            api_paths = len(spec.get("paths", {}))
            api_ops = sum(len(v) for v in spec.get("paths", {}).values())
        except Exception as exc:  # noqa: BLE001
            # 数不出来时给 None（= 读不出来），不给 0 —— 0 会被读成「一个接口都没有」
            logger.warning(f"读取 OpenAPI 失败，接口规模留空: {exc}")
            api_paths = None
            api_ops = None

        from ..core.database import DatabaseFactory

        url = ""
        try:
            url = str(getattr(DatabaseFactory, "_engine", None).url) if DatabaseFactory._engine is not None else ""
        except Exception:  # noqa: BLE001
            url = ""
        # 只暴露**种类**，不暴露连接串（可能含口令）
        db_kind = url.split(":", 1)[0] if url else "unknown"

        from ..core.config import ConfigFactory

        cfg = ConfigFactory()
        auth_enabled = bool(cfg.get("auth.enabled", False))

        stats = code_stats()
        return {
            "status": "success",
            "data": {
                "name": APP_NAME,
                "version": APP_VERSION,
                "tagline": APP_TAGLINE,
                "runtime": runtime_info(),
                "scale": {
                    "api_paths": api_paths,
                    "api_operations": api_ops,
                    "app_py": stats["app_py"],
                    "tests_py": stats["tests_py"],
                    "scripts_py": stats["scripts_py"],
                    "index_html_lines": stats["index_html_lines"],
                },
                "environment": {
                    "database_kind": db_kind,
                    "auth_enabled": auth_enabled,
                    "vector_backend": _vector_backend(),
                },
            },
        }
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"读取关于信息失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


def _vector_backend() -> str:
    """向量后端种类 —— 问活的对象，不另写一份解析（第 30 轮的规矩）。"""
    try:
        import importlib.util

        return "sentence-transformers" if importlib.util.find_spec("sentence_transformers") else "未安装"
    except Exception:  # noqa: BLE001
        return "unknown"
