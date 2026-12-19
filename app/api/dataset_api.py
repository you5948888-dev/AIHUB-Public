"""数据集API（训练集 / 评测集 / 问答对）。

三类数据集共享同一套结构，用 ``kind`` 区分用途，避免重复实现。
"""

import json
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from ..core import BaseException, ExceptionFactory, get_logger
from ..core.database import DatabaseFactory
from ..utils.helpers import utc_now
from ..models import DATASET_KINDS, Dataset, DatasetSample

logger = get_logger(__name__)

router = APIRouter(prefix="/api/datasets", tags=["数据集管理"])

# 单次导入样本上限，防止一次请求灌入过多数据
MAX_SAMPLES_PER_IMPORT = 500


class DatasetCreate(BaseModel):
    """创建数据集。"""

    name: str = Field(..., min_length=1, max_length=200)
    kind: str = Field(..., description="train / eval / qa")
    description: Optional[str] = None


class DatasetUpdate(BaseModel):
    """更新数据集元信息。"""

    name: Optional[str] = Field(None, min_length=1, max_length=200)
    description: Optional[str] = None
    status: Optional[str] = None
    version: Optional[str] = None


class SampleIn(BaseModel):
    """单条样本。"""

    input: str = ""
    output: str = ""
    tags: List[str] = Field(default_factory=list)
    # 第 208 轮：参考站问答对表的来源与状态列（导入时可选带）
    source_type: Optional[str] = Field(None, pattern="^(manual|conversation|knowledge)$")
    source_ref: Optional[str] = Field(None, max_length=200)
    # 第 213 轮：回答生成状态（参考站实测五个值），不是启停
    status: Optional[str] = Field(None, pattern="^(question|queued|generating|success|failed)$")


class SampleImport(BaseModel):
    """批量导入样本。"""

    samples: List[SampleIn] = Field(default_factory=list)


class SampleUpdate(BaseModel):
    """更新单条样本（问答对表的「编辑」）。

    字段全部可选：**只改传了的格子**。老的 PUT 语义若要求整份提交，
    前端「只改答案」就得把问题一起回传，改错一次就是静默丢内容。
    """

    input: Optional[str] = None
    output: Optional[str] = None
    tags: Optional[List[str]] = None
    source_type: Optional[str] = Field(None, pattern="^(manual|conversation|knowledge)$")
    source_ref: Optional[str] = Field(None, max_length=200)
    status: Optional[str] = Field(None, pattern="^(question|queued|generating|success|failed)$")


def _validate_kind(kind: str) -> str:
    """校验数据集用途，非法时抛出领域异常。"""
    if kind not in DATASET_KINDS:
        raise ExceptionFactory.validation(f"未知的数据集类型: {kind}，可选 {list(DATASET_KINDS)}")
    return kind


def _get_dataset(session, dataset_id: int) -> Dataset:
    """取数据集，不存在时抛出领域异常。"""
    dataset = session.query(Dataset).filter(Dataset.id == dataset_id).first()
    if not dataset:
        raise ExceptionFactory.not_found(f"数据集不存在: {dataset_id}")
    return dataset


def _sync_sample_count(session, dataset: Dataset) -> int:
    """重算并回写样本数，避免增量更新导致的漂移。"""
    count = session.query(DatasetSample).filter(DatasetSample.dataset_id == dataset.id).count()
    dataset.sample_count = count
    return count


@router.get("/kinds", summary="数据集类型清单")
def list_kinds():
    """返回数据集类型枚举，供前端下拉使用。"""
    return {
        "status": "success",
        "data": [{"kind": k, "name": v} for k, v in DATASET_KINDS.items()],
    }


class GenerateAnswersRequest(BaseModel):
    """给选中的问答对批量生成答案（参考站「生成答案」弹窗）。"""

    sample_ids: List[int] = Field(..., min_length=1, description="dataset_samples.id 列表")
    model: Optional[str] = Field(None, description="留空用当前生效的文本模型")
    prompt: Optional[str] = Field(None, description="系统提示词；留空用默认的严谨问答提示")


#: 「生成答案」的默认系统提示词。参考站弹窗里这一格可以改，所以留成参数。
DEFAULT_ANSWER_PROMPT = (
    "你是一个严谨的问答助手。请直接回答用户的问题，"
    "答案要准确、简洁、可独立阅读，不要复述问题、不要加序号前缀。"
)


@router.post("/answers/generate", summary="为选中的问答对批量生成答案")
async def generate_answers(payload: GenerateAnswersRequest):
    """逐条调用文本模型补全答案，写回 ``output_text``。

    单条失败**不影响其它条**：最后如实报「成功 N 条 / 失败 M 条 + 前几条原因」，
    而不是一条失败就整批 500 —— 那样用户不知道该重试哪几条。

    路径放在 ``/{dataset_id}/samples`` 之前声明：两者都是两段路径，
    先声明的先匹配（``answers`` 会被当成 dataset_id 就进错分支了）。
    """
    from .chat_api import call_text_once  # 局部导入：避免模块级循环依赖

    ids = [int(x) for x in dict.fromkeys(payload.sample_ids)]
    with DatabaseFactory.session_scope() as session:
        rows = (
            session.query(DatasetSample)
            .filter(DatasetSample.id.in_(ids))
            .all()
        )
        items = [(r.id, (r.input_text or "").strip()) for r in rows]
    if not items:
        raise ExceptionFactory.not_found("选中的问答对不存在（可能已被删除）")

    # 第 213 轮：先把这批标成「生成答案中」——参考站的状态列就是这件事的状态。
    # 失败/成功在下面按条落，单条失败不影响其它条。
    with DatabaseFactory.session_scope() as session:
        session.query(DatasetSample).filter(DatasetSample.id.in_(ids)).update(
            {DatasetSample.status: "generating"}, synchronize_session=False
        )

    # 参考站弹窗写的是「提示词中的 {data} 为问题内容的占位符」：带 {data} 时把它当
    # **用户消息模板**（逐条替换成问题），系统提示词退回默认；不带 {data} 就是系统提示词。
    raw_prompt = (payload.prompt or "").strip()
    uses_placeholder = "{data}" in raw_prompt
    system_prompt = DEFAULT_ANSWER_PROMPT if uses_placeholder else (raw_prompt or DEFAULT_ANSWER_PROMPT)
    answers: Dict[int, str] = {}
    errors: List[str] = []
    for sid, question in items:
        if not question:
            errors.append(f"样本 {sid}：没有问题的内容")
            continue
        try:
            user_content = raw_prompt.replace("{data}", question) if uses_placeholder else question
            res = await call_text_once(
                [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_content},
                ],
                model=payload.model or None,
                temperature=0.3,
                max_tokens=1024,
            )
            text = (res.get("content") or "").strip()
            if text:
                answers[sid] = text
            else:
                errors.append(f"样本 {sid}：模型返回了空答案")
        except Exception as exc:  # noqa: BLE001 单条失败要留痕并继续
            errors.append(f"样本 {sid}：{getattr(exc, 'detail', None) or exc}")

    ok = 0
    if answers:
        with DatabaseFactory.session_scope() as session:
            for sid, text in answers.items():
                row = session.query(DatasetSample).filter(DatasetSample.id == sid).first()
                if row:
                    row.output_text = text
                    row.answer_updated_at = utc_now()   # 第 208 轮：答案更新时间列
                    row.status = "success"              # 第 213 轮：生成成功
                    ok += 1
    # 没拿到答案的（含「没有问题的内容」）落 failed —— 不能停在 generating
    failed_ids = [sid for sid, _ in items if sid not in answers]
    if failed_ids:
        with DatabaseFactory.session_scope() as session:
            session.query(DatasetSample).filter(DatasetSample.id.in_(failed_ids)).update(
                {DatasetSample.status: "failed"}, synchronize_session=False
            )
    failed = len(items) - ok
    return {
        "status": "success",
        "data": {"ok": ok, "failed": failed, "errors": errors[:5], "total": len(items)},
    }


@router.get("", summary="数据集列表")
def list_datasets(
    kind: Optional[str] = Query(None, description="按用途筛选：train / eval / qa"),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    """返回数据集列表，可按用途筛选。"""
    try:
        with DatabaseFactory.session_scope() as session:
            query = session.query(Dataset)
            if kind:
                query = query.filter(Dataset.kind == _validate_kind(kind))
            total = query.count()
            rows = query.order_by(Dataset.created_at.desc(), Dataset.id.desc()).offset(offset).limit(limit).all()
            return {"status": "success", "data": {"items": [d.to_dict() for d in rows], "total": total}}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"查询数据集失败: {exc}")
        raise ExceptionFactory.database_error(f"查询数据集失败: {exc}")


@router.post("", summary="创建数据集")
def create_dataset(payload: DatasetCreate):
    """创建一个空数据集。"""
    # 参数校验放在会话之外：在 session_scope 内抛领域异常会被记为「数据库操作失败」，
    # 日志会误导排查方向
    kind = _validate_kind(payload.kind)
    try:
        with DatabaseFactory.session_scope() as session:
            dataset = Dataset(
                name=payload.name.strip(),
                kind=kind,
                description=(payload.description or "").strip() or None,
            )
            session.add(dataset)
            session.flush()
            return {"status": "success", "data": dataset.to_dict()}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"创建数据集失败: {exc}")
        raise ExceptionFactory.database_error(f"创建数据集失败: {exc}")


@router.get("/{dataset_id}", summary="数据集详情")
def get_dataset(dataset_id: int):
    """返回数据集元信息。"""
    try:
        with DatabaseFactory.session_scope() as session:
            return {"status": "success", "data": _get_dataset(session, dataset_id).to_dict()}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"查询数据集失败: {exc}")
        raise ExceptionFactory.database_error(f"查询数据集失败: {exc}")


@router.put("/{dataset_id}", summary="更新数据集")
def update_dataset(dataset_id: int, payload: DatasetUpdate):
    """更新数据集的名称、描述、状态或版本。"""
    try:
        with DatabaseFactory.session_scope() as session:
            dataset = _get_dataset(session, dataset_id)
            if payload.name is not None:
                dataset.name = payload.name.strip()
            if payload.description is not None:
                dataset.description = payload.description.strip() or None
            if payload.status is not None:
                dataset.status = payload.status
            if payload.version is not None:
                dataset.version = payload.version
            session.flush()
            return {"status": "success", "data": dataset.to_dict()}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"更新数据集失败: {exc}")
        raise ExceptionFactory.database_error(f"更新数据集失败: {exc}")


@router.delete("/{dataset_id}", summary="删除数据集")
def delete_dataset(dataset_id: int):
    """删除数据集及其全部样本。"""
    try:
        with DatabaseFactory.session_scope() as session:
            dataset = _get_dataset(session, dataset_id)
            # 显式删除样本：SQLite 默认不启用外键级联，不能依赖 ondelete
            session.query(DatasetSample).filter(DatasetSample.dataset_id == dataset_id).delete()
            session.delete(dataset)
            return {"status": "success", "data": {"id": dataset_id}}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"删除数据集失败: {exc}")
        raise ExceptionFactory.database_error(f"删除数据集失败: {exc}")


@router.get("/{dataset_id}/samples", summary="样本列表")
def list_samples(
    dataset_id: int,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    """分页返回数据集样本。"""
    try:
        with DatabaseFactory.session_scope() as session:
            _get_dataset(session, dataset_id)
            query = session.query(DatasetSample).filter(DatasetSample.dataset_id == dataset_id)
            total = query.count()
            rows = query.order_by(DatasetSample.id.asc()).offset(offset).limit(limit).all()
            return {"status": "success", "data": {"items": [s.to_dict() for s in rows], "total": total}}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"查询样本失败: {exc}")
        raise ExceptionFactory.database_error(f"查询样本失败: {exc}")


@router.post("/{dataset_id}/samples", summary="导入样本")
def import_samples(dataset_id: int, payload: SampleImport):
    """批量导入样本。

    空白样本（输入与输出均为空）会被跳过而不是报错——
    批量导入的数据常有空行，直接失败会让用户难以定位。
    """
    if len(payload.samples) > MAX_SAMPLES_PER_IMPORT:
        raise ExceptionFactory.validation(f"单次最多导入 {MAX_SAMPLES_PER_IMPORT} 条样本")

    try:
        with DatabaseFactory.session_scope() as session:
            dataset = _get_dataset(session, dataset_id)
            added = 0
            for item in payload.samples:
                text_in = (item.input or "").strip()
                text_out = (item.output or "").strip()
                if not text_in and not text_out:
                    continue
                session.add(
                    DatasetSample(
                        dataset_id=dataset_id,
                        input_text=text_in,
                        output_text=text_out,
                        tags_json=json.dumps(item.tags, ensure_ascii=False) if item.tags else None,
                        source_type=item.source_type or "manual",
                        source_ref=(item.source_ref or "").strip() or None,
                        # 有答案就是「成功」，没答案就是「问题」——按事实给，不默认一个状态
                        status=item.status or ("success" if text_out else "question"),
                        # 导入时就带着答案的，答案时间按创建时间算
                        answer_updated_at=(utc_now() if text_out else None),
                    )
                )
                added += 1
            session.flush()
            total = _sync_sample_count(session, dataset)
            return {"status": "success", "data": {"added": added, "total": total}}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"导入样本失败: {exc}")
        raise ExceptionFactory.database_error(f"导入样本失败: {exc}")


@router.put("/{dataset_id}/samples/{sample_id}", summary="更新单条样本")
def update_sample(dataset_id: int, sample_id: int, payload: SampleUpdate):
    """改一条问答对的问题 / 答案 / 标签 / 来源。

    参考站问答对表有「编辑」，而库里原来只有导入和删除 —— 改一个错别字得先删再导，
    样本 id 会变、来源与生成时间也跟着丢，所以补这个 PUT。

    三条口径：
    * 只写**显式传了**的字段（``None`` 视为没传），「只改答案」不会把问题清空；
    * 答案一变就刷新 ``answer_updated_at``，清空答案则该时间一起清掉（参考站这列就是
      「答案最后一次被写的时间」）；
    * 状态与导入保持一致：有答案 = success、没答案 = question；显式传了 status 以它为准。
    """
    try:
        with DatabaseFactory.session_scope() as session:
            _get_dataset(session, dataset_id)
            sample = (
                session.query(DatasetSample)
                .filter(DatasetSample.id == sample_id, DatasetSample.dataset_id == dataset_id)
                .first()
            )
            if not sample:
                raise ExceptionFactory.not_found(f"样本不存在: {sample_id}")

            if payload.input is not None:
                sample.input_text = payload.input.strip()
            if payload.output is not None:
                text = payload.output.strip()
                sample.output_text = text
                sample.answer_updated_at = utc_now() if text else None
                if payload.status is None:
                    sample.status = "success" if text else "question"
            if payload.tags is not None:
                tags = [t.strip() for t in payload.tags if str(t).strip()]
                sample.tags_json = json.dumps(tags, ensure_ascii=False) if tags else None
            if payload.source_type is not None:
                sample.source_type = payload.source_type
            if payload.source_ref is not None:
                sample.source_ref = payload.source_ref.strip() or None
            if payload.status is not None:
                sample.status = payload.status

            session.flush()
            return {"status": "success", "data": sample.to_dict()}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"更新样本失败: {exc}")
        raise ExceptionFactory.database_error(f"更新样本失败: {exc}")


@router.delete("/{dataset_id}/samples/{sample_id}", summary="删除样本")
def delete_sample(dataset_id: int, sample_id: int):
    """删除单条样本并同步样本数。"""
    try:
        with DatabaseFactory.session_scope() as session:
            dataset = _get_dataset(session, dataset_id)
            sample = (
                session.query(DatasetSample)
                .filter(DatasetSample.id == sample_id, DatasetSample.dataset_id == dataset_id)
                .first()
            )
            if not sample:
                raise ExceptionFactory.not_found(f"样本不存在: {sample_id}")
            session.delete(sample)
            session.flush()
            total = _sync_sample_count(session, dataset)
            return {"status": "success", "data": {"id": sample_id, "total": total}}
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"删除样本失败: {exc}")
        raise ExceptionFactory.database_error(f"删除样本失败: {exc}")


@router.get("/{dataset_id}/export", summary="导出数据集")
def export_dataset(dataset_id: int):
    """导出数据集全部样本为 JSON，便于迁移或备份。"""
    try:
        with DatabaseFactory.session_scope() as session:
            dataset = _get_dataset(session, dataset_id)
            rows = (
                session.query(DatasetSample)
                .filter(DatasetSample.dataset_id == dataset_id)
                .order_by(DatasetSample.id.asc())
                .all()
            )
            return {
                "status": "success",
                "data": {
                    "dataset": dataset.to_dict(),
                    "samples": [s.to_dict() for s in rows],
                },
            }
    except BaseException:
        raise
    except Exception as exc:
        logger.error(f"导出数据集失败: {exc}")
        raise ExceptionFactory.database_error(f"导出数据集失败: {exc}")
