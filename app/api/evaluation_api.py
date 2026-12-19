"""评估API路由。"""

import json
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from ..core import BaseException, ExceptionFactory, get_logger
from ..core.database import DatabaseFactory
from ..evaluation import EvalSample, RAGEvaluator, compare_runs, evaluate_rag, synthesize_dataset
from ..models import Experiment, ExperimentRun

logger = get_logger(__name__)

router = APIRouter(prefix="/api/evaluation", tags=["RAG评估"])


class EvaluateRequest(BaseModel):
    """评估请求。"""

    query: str = Field(..., description="用户问题")
    answer: str = Field(..., description="生成的答案")
    contexts: List[str] = Field(..., description="检索到的上下文")
    ground_truth: Optional[str] = Field(None, description="标准答案")


class EvaluateBatchRequest(BaseModel):
    """批量评估请求。"""

    samples: List[EvaluateRequest]


class ExperimentSample(BaseModel):
    """测试集中的一条样本。"""

    question: str = Field(..., min_length=1, description="问题")
    reference: Optional[str] = Field(None, description="参考答案")
    contexts: Optional[List[str]] = Field(None, description="参考上下文")


class ExperimentCreate(BaseModel):
    """创建数据集实验。"""

    name: str = Field(..., min_length=1, max_length=200)
    description: Optional[str] = None
    samples: List[ExperimentSample] = Field(..., min_length=1, description="固定测试集")


class RunCreate(BaseModel):
    """追加一次变体运行。"""

    variant: str = Field(..., min_length=1, max_length=100, description="v1 / v2 / 模型名")
    metrics: Dict[str, float] = Field(default_factory=dict, description="汇总指标")
    per_sample: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="逐样本得分，用于配对比较；每条需带 sample_index 或 index",
    )


class SynthesizeRequest(BaseModel):
    """合成测试集请求（不落库）。"""

    samples: List[ExperimentSample] = Field(..., min_length=1, description="种子样本")
    variants: int = Field(2, ge=1, le=10, description="每条种子派生的变体数")


def _get_experiment(session, experiment_id: int) -> Experiment:
    """取实验，不存在时抛领域异常。"""
    experiment = session.query(Experiment).filter(Experiment.id == experiment_id).first()
    if not experiment:
        raise ExceptionFactory.not_found(f"实验不存在: {experiment_id}")
    return experiment


@router.post("/evaluate", summary="评估RAG结果")
def evaluate_single(request: EvaluateRequest):
    """评估单个RAG结果。"""
    try:
        result = evaluate_rag(
            query=request.query,
            answer=request.answer,
            contexts=request.contexts,
            ground_truth=request.ground_truth,
        )
        return {"status": "success", "data": result}
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"评估失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/evaluate/batch", summary="批量评估")
def evaluate_batch(request: EvaluateBatchRequest):
    """批量评估RAG结果。"""
    try:
        evaluator = RAGEvaluator()

        samples = [
            EvalSample(
                query=s.query,
                answer=s.answer,
                contexts=s.contexts,
                ground_truth=s.ground_truth,
            )
            for s in request.samples
        ]

        result = evaluator.evaluate_batch(samples)
        return {"status": "success", "data": result}
    except BaseException:
        raise
    except Exception as e:
        logger.error(f"批量评估失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/metrics", summary="获取评估指标说明")
def get_metrics():
    """获取评估指标说明。

    返回的是 ``METRIC_INFO`` / ``METRIC_WEIGHTS`` 的**唯一一份**自描述，
    界面按它渲染。这里曾经另写了一份说明文案（中文），而结果卡片用的是
    ``context_relevancy`` 这种内部字段名——**同一个概念两个说法**：
    说明卡片说「上下文精确度」，结果卡片说「context_precision」，
    用户对不上号。现在两处都从这份自描述来。
    """
    from ..evaluation.rag_evaluator import METRIC_INFO, METRIC_WEIGHTS

    return {
        "status": "success",
        "data": {
            "metrics": [
                {
                    "key": key,
                    "name": info["name"],
                    "desc": info["desc"],
                    "weight": METRIC_WEIGHTS.get(key, 0.0),
                    "rule_basis": info.get("rule", ""),
                    "llm_basis": info.get("llm"),
                    "needs": info.get("needs"),
                }
                for key, info in METRIC_INFO.items()
            ],
            "overall_note": "综合分按上表权重加权平均；未计算的指标（如缺标准答案时的正确性）不参与，"
            "而不是按 0 分计入。",
        },
    }


@router.post("/experiments", summary="创建数据集实验")
def create_experiment(payload: ExperimentCreate):
    """创建实验：固定一份测试集，供后续多个变体在同一口径下复跑。"""
    try:
        with DatabaseFactory.session_scope() as session:
            experiment = Experiment(
                name=payload.name.strip(),
                description=(payload.description or "").strip() or None,
                dataset_json=json.dumps(
                    [s.model_dump(exclude_none=True) for s in payload.samples],
                    ensure_ascii=False,
                ),
            )
            session.add(experiment)
            session.flush()
            return {"status": "success", "data": experiment.to_dict(with_dataset=True)}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"创建实验失败: {exc}")
        raise ExceptionFactory.database_error(f"创建实验失败: {exc}")


@router.get("/experiments", summary="数据集实验列表")
def list_experiments(
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    """返回实验列表；不携带测试集明细，避免列表响应过大。"""
    try:
        with DatabaseFactory.session_scope() as session:
            query = session.query(Experiment)
            total = query.count()
            rows = query.order_by(Experiment.created_at.desc(), Experiment.id.desc()).offset(offset).limit(limit).all()
            return {
                "status": "success",
                "data": {"items": [e.to_dict() for e in rows], "total": total},
            }
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"查询实验列表失败: {exc}")
        raise ExceptionFactory.database_error(f"查询实验列表失败: {exc}")


@router.get("/experiments/{experiment_id}", summary="数据集实验详情")
def get_experiment(experiment_id: int):
    """返回实验、完整测试集，以及它的运行记录。

    运行记录一并返回是**为前端选择两次 run 做对比**：只给实验和测试集，
    用户还得猜 run id 才能调 compare —— 能力在库里，页面上却用不了。
    """
    try:
        with DatabaseFactory.session_scope() as session:
            experiment = _get_experiment(session, experiment_id)
            data = experiment.to_dict(with_dataset=True)
            data["runs"] = [
                run.to_dict()
                for run in session.query(ExperimentRun)
                .filter(ExperimentRun.experiment_id == experiment_id)
                .order_by(ExperimentRun.id.asc())
                .all()
            ]
            return {"status": "success", "data": data}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"查询实验失败: {exc}")
        raise ExceptionFactory.database_error(f"查询实验失败: {exc}")


@router.post("/experiments/{experiment_id}/runs", summary="追加实验运行")
def add_run(experiment_id: int, payload: RunCreate):
    """为实验追加一次变体运行。

    逐样本得分原样保存：配对比较需要「同一样本在两份 run 里各自的分数」，
    只用汇总指标无法还原这个对应关系。
    """
    try:
        with DatabaseFactory.session_scope() as session:
            _get_experiment(session, experiment_id)
            run = ExperimentRun(
                experiment_id=experiment_id,
                variant=payload.variant.strip(),
                metrics_json=json.dumps(payload.metrics, ensure_ascii=False),
                per_sample_json=(
                    json.dumps(payload.per_sample, ensure_ascii=False) if payload.per_sample else None
                ),
            )
            session.add(run)
            session.flush()
            return {"status": "success", "data": run.to_dict()}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"追加实验运行失败: {exc}")
        raise ExceptionFactory.database_error(f"追加实验运行失败: {exc}")


@router.get("/experiments/{experiment_id}/compare", summary="配对比较两次运行")
def compare_experiment_runs(
    experiment_id: int,
    a: int = Query(..., description="A 组 run id"),
    b: int = Query(..., description="B 组 run id"),
):
    """比较同一实验下的两次 run。

    run 必须属于该实验：跨实验的样本集不同，配对没有意义，
    所以这里按 404 拒绝，而不是拿两份不相干的数据硬比。
    """
    try:
        with DatabaseFactory.session_scope() as session:
            _get_experiment(session, experiment_id)
            run_a = (
                session.query(ExperimentRun)
                .filter(ExperimentRun.id == a, ExperimentRun.experiment_id == experiment_id)
                .first()
            )
            run_b = (
                session.query(ExperimentRun)
                .filter(ExperimentRun.id == b, ExperimentRun.experiment_id == experiment_id)
                .first()
            )
            missing = [f"{label}={run_id}" for label, run, run_id in (("a", run_a, a), ("b", run_b, b)) if not run]
            if missing:
                raise ExceptionFactory.not_found(f"运行记录不存在或不属于该实验: {', '.join(missing)}")

            try:
                result = compare_runs(run_a.to_dict()["per_sample"], run_b.to_dict()["per_sample"])
            except ValueError as exc:
                # 缺逐样本数据 / 没有共同指标时明确报不可比，不能静默返回平局
                raise ExceptionFactory.validation(f"无法比较: {exc}")

            result["a"] = {"id": run_a.id, "variant": run_a.variant}
            result["b"] = {"id": run_b.id, "variant": run_b.variant}
            return {"status": "success", "data": result}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"比较实验运行失败: {exc}")
        raise ExceptionFactory.database_error(f"比较实验运行失败: {exc}")


@router.post("/datasets/synthesize", summary="合成测试集（不落库）")
def synthesize_experiment_dataset(payload: SynthesizeRequest):
    """从种子样本派生改写测试集；纯函数、确定性，不调用外部模型。"""
    try:
        synthetic = synthesize_dataset(
            [s.model_dump(exclude_none=True) for s in payload.samples],
            variants=payload.variants,
        )
        return {"status": "success", "data": {"samples": synthetic, "count": len(synthetic)}}
    except BaseException:
        raise
    except ValueError as exc:
        raise ExceptionFactory.validation(str(exc))
    except Exception as exc:
        logger.error(f"合成测试集失败: {exc}")
        raise ExceptionFactory.wrap_exception(exc) from exc
