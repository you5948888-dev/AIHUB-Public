"""用量与成本分析API。

数据来自落库的 ``agent_runs``：按天、按策略、按模型聚合，
支撑 MaaS 平台的运营视图（谁在用、用了多少、花了多少）。

**权限口径（第 138 轮）**：整组要求管理员。这两条返回的是**全站**的用量与
成本（按模型/按天的 Token 与金额），属于运营与计费视图，不是某个用户自己的
用量——普通用户的不该看到别人的花费，也不该看到平台总账。
"""

from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, Query

from ..core import BaseException, ExceptionFactory, get_logger
from ..core.auth import require_admin
from ..core.database import DatabaseFactory
from ..models import AgentRun
from ..models.base import parse_json
from ..runtime.tracing import PRICING, TokenUsage, estimate_cost

logger = get_logger(__name__)

router = APIRouter(
    prefix="/api/analytics", tags=["用量分析"], dependencies=[Depends(require_admin)]
)

# 成功状态集合（不同策略的终态命名不完全一致）
SUCCESS_STATES = {"succeeded", "completed"}


def _usage_of(row: AgentRun) -> Dict[str, int]:
    """安全取出该次运行的 token 用量。"""
    usage = parse_json(row.usage_json)
    return {
        "prompt_tokens": int(usage.get("prompt_tokens") or 0),
        "completion_tokens": int(usage.get("completion_tokens") or 0),
        "total_tokens": int(usage.get("total_tokens") or 0),
    }


def _cost_of(model: str, usage: Dict[str, int]) -> float:
    """按价目表估算成本。"""
    if not model:
        return 0.0
    return estimate_cost(
        model,
        TokenUsage(
            prompt_tokens=usage["prompt_tokens"],
            completion_tokens=usage["completion_tokens"],
            total_tokens=usage["total_tokens"],
        ),
    )


@router.get("/overview", summary="用量与成本总览")
def analytics_overview(
    days: int = Query(14, ge=1, le=90, description="统计最近多少天"),
):
    """一次返回总览、按天趋势、按策略分布与按模型分布。

    合并为一个接口而非拆四个：前端只需一次请求，
    且四组数据本就来自同一批记录，拆开反而要重复查询。
    """
    since = datetime.now() - timedelta(days=days)
    try:
        with DatabaseFactory.session_scope() as session:
            rows = (
                session.query(AgentRun)
                .filter(AgentRun.created_at >= since)
                .order_by(AgentRun.created_at.asc())
                .all()
            )
            # 在会话内取出所需字段，避免会话关闭后触发懒加载
            records = [
                {
                    "strategy": r.strategy or "unknown",
                    "model": r.model or "",
                    "status": r.status or "",
                    "duration_ms": r.duration_ms or 0,
                    "created_at": r.created_at,
                    "usage": _usage_of(r),
                }
                for r in rows
            ]
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"统计用量失败: {exc}")
        raise ExceptionFactory.database_error(f"统计用量失败: {exc}")

    total_runs = len(records)
    total_tokens = sum(r["usage"]["total_tokens"] for r in records)
    total_cost = 0.0
    ok_runs = 0

    trend: Dict[str, Dict[str, Any]] = defaultdict(lambda: {"runs": 0, "tokens": 0, "cost_usd": 0.0})
    by_strategy: Dict[str, Dict[str, Any]] = defaultdict(lambda: {"runs": 0, "tokens": 0})
    by_model: Dict[str, Dict[str, Any]] = defaultdict(lambda: {"runs": 0, "tokens": 0, "cost_usd": 0.0})

    for rec in records:
        usage = rec["usage"]
        model = rec["model"]
        cost = _cost_of(model, usage)
        total_cost += cost
        if rec["status"] in SUCCESS_STATES:
            ok_runs += 1

        day = (rec["created_at"] or datetime.now()).strftime("%Y-%m-%d")
        trend[day]["runs"] += 1
        trend[day]["tokens"] += usage["total_tokens"]
        trend[day]["cost_usd"] = round(trend[day]["cost_usd"] + cost, 6)

        by_strategy[rec["strategy"]]["runs"] += 1
        by_strategy[rec["strategy"]]["tokens"] += usage["total_tokens"]

        key = model or "未记录"
        by_model[key]["runs"] += 1
        by_model[key]["tokens"] += usage["total_tokens"]
        by_model[key]["cost_usd"] = round(by_model[key]["cost_usd"] + cost, 6)

    # 补齐没有运行的日期，让趋势图不出现断点
    today = datetime.now().date()
    filled: List[dict] = []
    for offset in range(days - 1, -1, -1):
        day = (today - timedelta(days=offset)).strftime("%Y-%m-%d")
        item = trend.get(day, {"runs": 0, "tokens": 0, "cost_usd": 0.0})
        filled.append({"date": day, **item})

    durations = [r["duration_ms"] for r in records if r["duration_ms"]]
    priced_models = [m for m in by_model if m in PRICING]
    unpriced = [m for m in by_model if m not in PRICING]

    return {
        "status": "success",
        "data": {
            "days": days,
            "summary": {
                "runs": total_runs,
                "tokens": total_tokens,
                "cost_usd": round(total_cost, 6),
                "success_rate": round(ok_runs / total_runs, 4) if total_runs else 0.0,
                "avg_duration_ms": round(sum(durations) / len(durations), 1) if durations else 0.0,
            },
            "trend": filled,
            "by_strategy": [
                {"name": k, **v} for k, v in sorted(by_strategy.items(), key=lambda x: -x[1]["runs"])
            ],
            "by_model": [
                {"name": k, **v, "priced": k in PRICING}
                for k, v in sorted(by_model.items(), key=lambda x: -x[1]["tokens"])
            ],
            # 明确说明为何成本可能为 0，避免被误读为「统计坏了」
            "pricing_note": (
                "成本按公开价目表估算，当前已收录：" + "、".join(sorted(PRICING))
                + ("。以下模型未收录价目，按 0 计（如内网自建模型）：" + "、".join(unpriced) if unpriced else "。")
            ),
            "priced_models": sorted(priced_models),
        },
    }


@router.get("/pricing", summary="模型价目表")
def list_pricing():
    """返回内置价目表，供界面展示计价依据。"""
    return {
        "status": "success",
        "data": [
            {"model": k, "input_per_1k": v["input"], "output_per_1k": v["output"]}
            for k, v in sorted(PRICING.items())
        ],
    }
