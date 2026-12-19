"""模型评测API。

与「RAG 评估」的区别：RAG 评估看检索与生成链路的质量，
这里看**模型本身的能力**——同一评测集上横向对比多个模型的得分。

执行方式为后台任务 + 前端轮询进度：一次评测要跑
「模型数 × 样本数」次推理，同步等待会让请求长时间挂起。
"""

import json
import re
import time
from typing import Any, Dict, List, Optional

import httpx
from fastapi import APIRouter, BackgroundTasks, Query
from pydantic import BaseModel, Field

from ..core import BaseException, ExceptionFactory, get_logger
from ..core import model_timeout
from ..core.database import DatabaseFactory
from ..core.http_client import borrow_async_client
from ..core.provider_settings import text_settings
from ..core.provider_settings import chat_headers, chat_url
from ..models import EVAL_METRICS, DatasetSample, EvalTask
from ..utils.helpers import utc_now

logger = get_logger(__name__)

router = APIRouter(prefix="/api/model-eval", tags=["模型评测"])

# 单条样本的推理超时
SAMPLE_TIMEOUT = model_timeout(60.0)
# 样本数上限：过多会让一次评测耗时不可控
MAX_SAMPLE_LIMIT = 20


class EvalTaskCreate(BaseModel):
    """创建评测任务。"""

    name: str = Field(..., min_length=1, max_length=200)
    dataset_id: int = Field(..., description="评测数据集 ID")
    models: List[str] = Field(..., min_length=1, description="参与评测的模型名列表")
    metrics: List[str] = Field(default_factory=lambda: ["keyword_hit", "latency"])
    sample_limit: int = Field(5, ge=1, le=MAX_SAMPLE_LIMIT, description="抽样条数")


def _keyword_coverage(reference: str, answer: str) -> float:
    """参考答案的要点在模型答案中的覆盖率。

    按标点与空白切分为短语，取长度 ≥ 2 的作为要点。
    这是无向量服务时的近似做法——真正的语义相似度需要 embedding 支持，
    此处刻意选择可解释、不依赖外部服务的算法。
    """
    if not reference or not answer:
        return 0.0
    parts = [p.strip() for p in re.split(r"[，。；、,.;:：\s]+", reference) if len(p.strip()) >= 2]
    if not parts:
        return 0.0
    hit = sum(1 for p in parts if p in answer)
    return round(hit / len(parts), 4)


async def _ask_model(client: httpx.AsyncClient, base: str, headers: dict, model: str, question: str) -> Dict[str, Any]:
    """向指定模型提问一次，返回答案与耗时。"""
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": "请直接回答问题，不要复述问题，不要添加额外说明。"},
            {"role": "user", "content": question},
        ],
        "temperature": 0.2,
        "max_tokens": 512,
        "stream": False,
    }
    started = time.time()
    try:
        resp = await client.post(chat_url({**settings, 'base': base}), json=payload, headers=headers, timeout=SAMPLE_TIMEOUT)
        elapsed = int((time.time() - started) * 1000)
        if resp.status_code != 200:
            return {"ok": False, "error": f"HTTP {resp.status_code}", "elapsed_ms": elapsed, "answer": ""}
        body = resp.json()
        answer = ((body.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        return {"ok": True, "answer": answer.strip(), "elapsed_ms": elapsed}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc), "elapsed_ms": int((time.time() - started) * 1000), "answer": ""}


async def _run_eval(task_id: int) -> None:
    """后台执行评测：逐模型逐样本推理并汇总指标。"""
    settings = text_settings()
    headers = {"Content-Type": "application/json"}
    if settings.get("key"):
        headers["Authorization"] = f"Bearer {settings['key']}"

    # 1) 取任务与样本
    try:
        with DatabaseFactory.session_scope() as session:
            task = session.query(EvalTask).filter(EvalTask.id == task_id).first()
            if not task:
                return
            task.status = "running"
            task.progress = 0
            models = json.loads(task.models_json or "[]")
            metrics = json.loads(task.metrics_json or "[]")
            limit = task.sample_limit or 5
            samples = (
                session.query(DatasetSample)
                .filter(DatasetSample.dataset_id == task.dataset_id)
                .order_by(DatasetSample.id.asc())
                .limit(limit)
                .all()
            )
            pairs = [(s.input_text or "", s.output_text or "") for s in samples]
    except Exception as exc:  # noqa: BLE001
        logger.error(f"评测任务准备失败: {exc}")
        return

    if not pairs:
        with DatabaseFactory.session_scope() as session:
            task = session.query(EvalTask).filter(EvalTask.id == task_id).first()
            if task:
                task.status = "failed"
                task.error = "评测集没有可用样本，请先导入样本"
                task.finished_at = utc_now()
        return

    total_steps = max(1, len(models) * len(pairs))
    done_steps = 0
    results: Dict[str, Any] = {}

    try:
        async with borrow_async_client() as client:
            for model in models:
                coverages: List[float] = []
                latencies: List[int] = []
                length_ratios: List[float] = []
                failures = 0

                for question, reference in pairs:
                    out = await _ask_model(client, settings["base"], headers, model, question)
                    done_steps += 1
                    if out["ok"]:
                        coverages.append(_keyword_coverage(reference, out["answer"]))
                        latencies.append(out["elapsed_ms"])
                        if reference:
                            length_ratios.append(round(len(out["answer"]) / max(1, len(reference)), 3))
                    else:
                        failures += 1

                    with DatabaseFactory.session_scope() as session:
                        task = session.query(EvalTask).filter(EvalTask.id == task_id).first()
                        if task:
                            task.progress = int(done_steps / total_steps * 100)

                ok_count = len(coverages)
                metrics_result: Dict[str, Any] = {}
                if "keyword_hit" in metrics or "accuracy" in metrics:
                    avg_cov = round(sum(coverages) / ok_count, 4) if ok_count else 0.0
                    metrics_result["keyword_hit"] = avg_cov
                    metrics_result["accuracy"] = avg_cov  # 无 embedding 时以要点覆盖率近似
                if "latency" in metrics:
                    metrics_result["latency"] = round(sum(latencies) / len(latencies) / 1000, 2) if latencies else None
                if "char_ratio" in metrics:
                    metrics_result["char_ratio"] = (
                        round(sum(length_ratios) / len(length_ratios), 3) if length_ratios else None
                    )
                metrics_result["samples"] = len(pairs)
                metrics_result["failed"] = failures

                results[model] = metrics_result

        with DatabaseFactory.session_scope() as session:
            task = session.query(EvalTask).filter(EvalTask.id == task_id).first()
            if task:
                task.status = "completed"
                task.progress = 100
                task.result_json = json.dumps(results, ensure_ascii=False)
                task.finished_at = utc_now()
    except Exception as exc:  # noqa: BLE001
        logger.error(f"评测执行失败: {exc}")
        with DatabaseFactory.session_scope() as session:
            task = session.query(EvalTask).filter(EvalTask.id == task_id).first()
            if task:
                task.status = "failed"
                task.error = str(exc)
                task.finished_at = utc_now()


@router.get("/metrics", summary="评测指标清单")
def list_metrics():
    """返回可用评测指标及其说明。"""
    return {
        "status": "success",
        "data": [{"key": k, "name": v[0], "desc": v[1]} for k, v in EVAL_METRICS.items()],
    }


@router.get("/tasks", summary="评测任务列表")
def list_tasks(limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0)):
    """返回评测任务列表（不含详细结果）。"""
    try:
        with DatabaseFactory.session_scope() as session:
            query = session.query(EvalTask)
            total = query.count()
            rows = query.order_by(EvalTask.created_at.desc(), EvalTask.id.desc()).offset(offset).limit(limit).all()
            return {"status": "success", "data": {"items": [t.to_dict(with_result=False) for t in rows], "total": total}}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"查询评测任务失败: {exc}")
        raise ExceptionFactory.database_error(f"查询评测任务失败: {exc}")


@router.post("/tasks", summary="创建并启动评测任务")
def create_task(payload: EvalTaskCreate, background_tasks: BackgroundTasks):
    """创建评测任务并立即在后台启动。

    参数校验刻意安排在会话之外：在 ``session_scope`` 内抛领域异常会被
    记为「数据库操作失败」，把排查方向引偏。
    """
    unknown = [m for m in payload.metrics if m not in EVAL_METRICS]
    if unknown:
        raise ExceptionFactory.validation(f"未知的评测指标: {unknown}")

    from ..models import Dataset

    # 只读查询，不在会话内做任何校验
    try:
        with DatabaseFactory.session_scope() as session:
            dataset = session.query(Dataset).filter(Dataset.id == payload.dataset_id).first()
            dataset_name, dataset_kind = (dataset.name, dataset.kind) if dataset else (None, None)
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"查询数据集失败: {exc}")
        raise ExceptionFactory.database_error(f"查询数据集失败: {exc}")

    if dataset_name is None:
        raise ExceptionFactory.not_found(f"数据集不存在: {payload.dataset_id}")
    if dataset_kind != "eval":
        raise ExceptionFactory.validation(
            f"数据集「{dataset_name}」的用途是 {dataset_kind}，模型评测需要 eval 类型的数据集"
        )

    try:
        with DatabaseFactory.session_scope() as session:
            task = EvalTask(
                name=payload.name.strip(),
                dataset_id=payload.dataset_id,
                dataset_name=dataset_name,
                models_json=json.dumps(payload.models, ensure_ascii=False),
                metrics_json=json.dumps(payload.metrics, ensure_ascii=False),
                sample_limit=payload.sample_limit,
                status="pending",
            )
            session.add(task)
            session.flush()
            task_id = task.id
            data = task.to_dict(with_result=False)

        background_tasks.add_task(_run_eval, task_id)
        return {"status": "success", "data": data, "message": "评测任务已启动，可在列表中查看进度"}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"创建评测任务失败: {exc}")
        raise ExceptionFactory.database_error(f"创建评测任务失败: {exc}")


@router.get("/tasks/{task_id}", summary="评测任务详情")
def get_task(task_id: int):
    """返回任务详情与评测结果，前端据此轮询进度。"""
    try:
        with DatabaseFactory.session_scope() as session:
            task = session.query(EvalTask).filter(EvalTask.id == task_id).first()
            if not task:
                raise ExceptionFactory.not_found(f"评测任务不存在: {task_id}")
            return {"status": "success", "data": task.to_dict()}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"查询评测任务失败: {exc}")
        raise ExceptionFactory.database_error(f"查询评测任务失败: {exc}")


@router.delete("/tasks/{task_id}", summary="删除评测任务")
def delete_task(task_id: int):
    """删除评测任务。"""
    try:
        with DatabaseFactory.session_scope() as session:
            task = session.query(EvalTask).filter(EvalTask.id == task_id).first()
            if not task:
                raise ExceptionFactory.not_found(f"评测任务不存在: {task_id}")
            session.delete(task)
            return {"status": "success", "data": {"id": task_id}}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"删除评测任务失败: {exc}")
        raise ExceptionFactory.database_error(f"删除评测任务失败: {exc}")
