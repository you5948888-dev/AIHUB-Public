"""文件分析 API：业务 / 标签分类 / 标签 / 文件。

对标参考 UI 的「文件分析」组。前缀 ``/api/analysis``。

**权限口径**：读取对所有登录用户开放；写操作（增删改）走 ``require_admin``？——
不走。文件分析是业务人员日常操作，不该只有管理员能做。
真正的管理动作（重建索引、切模型）才需要管理员。这里与「知识库」页保持一致：
业务用户能管自己的文件与标签，只有破坏性大的操作（清库重建）才要管理员。
"""

from typing import List, Optional

from fastapi import APIRouter, File, Form, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from ..core import BaseException, get_logger
from ..services.analysis_service import AnalysisService

logger = get_logger(__name__)

router = APIRouter(prefix="/api/analysis", tags=["文件分析"])


# ------------------------------------------------------------------ 请求体


class BusinessRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    code: Optional[str] = Field(None, max_length=60)
    description: Optional[str] = None


class TagCategoryRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    # 参考站两个弹窗的「备注」都是 0 / 50（reference-spec I-24）
    description: Optional[str] = Field(None, max_length=50)
    color: Optional[str] = Field(None, max_length=20)
    sort_order: int = 0
    # 第 237 轮：参考站「是否启用（是 否）」。不传 = 不改（PUT 是无条件覆盖，
    # 缺省当成 False 会把停用过的分类静默改回启用，同 R234 那类坑）。
    enabled: Optional[bool] = None


class TagRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    category_id: Optional[int] = None
    color: Optional[str] = Field(None, max_length=20)
    description: Optional[str] = Field(None, max_length=50)
    enabled: Optional[bool] = None


class AnalysisFileRequest(BaseModel):
    file_name: str = Field(..., min_length=1, max_length=255)
    task_name: Optional[str] = Field(None, max_length=200)   # 第 205 轮：参考站的上传弹窗要填任务名称
    business_id: Optional[int] = None
    file_size: int = 0
    file_type: Optional[str] = Field(None, max_length=30)
    tag_ids: Optional[List[int]] = None
    summary: Optional[str] = None
    # 第 210 轮：来源（local 本地上传 / url 链接导入 / kb 知识库同步）。不传即 local。
    source: Optional[str] = Field(None, pattern="^(local|url|kb)$")
    # 第 212 轮：参考站「编辑」弹窗的三个抽取字段**只在更新时收**。
    # 登记文件时没有内容可抽取，收下也没人读 —— 尺子（check_request_field_consumption）
    # 会把它判成「接口收下却没人读」，所以这里不留。


class AnalysisFileUpdateRequest(BaseModel):
    business_id: Optional[int] = None
    tag_ids: Optional[List[int]] = None
    # 第 212 轮：编辑弹窗的抽取字段（摘要本来就有，见下方）
    events: Optional[str] = Field(None, max_length=500)
    persons: Optional[str] = Field(None, max_length=500)
    organizations: Optional[str] = Field(None, max_length=500)
    status: Optional[str] = None
    summary: Optional[str] = None


class LinkKbRequest(BaseModel):
    knowledge_base_id: int = Field(..., ge=1)
    document_id: int = Field(..., ge=1)


# ------------------------------------------------------------------ 业务


@router.get("/businesses", summary="业务列表")
def list_businesses():
    try:
        return {"status": "success", "data": AnalysisService.list_businesses()}
    except BaseException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.error(f"获取业务列表失败: {exc}")
        raise


@router.post("/businesses", summary="新建业务")
def create_business(payload: BusinessRequest):
    try:
        d = AnalysisService.create_business(payload.name, payload.code, payload.description)
        return {"status": "success", "data": d}
    except BaseException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.error(f"新建业务失败: {exc}")
        raise


@router.put("/businesses/{business_id}", summary="更新业务")
def update_business(business_id: int, payload: BusinessRequest):
    try:
        d = AnalysisService.update_business(business_id, payload.name, payload.code, payload.description)
        return {"status": "success", "data": d}
    except BaseException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.error(f"更新业务失败: {exc}")
        raise


@router.delete("/businesses/{business_id}", summary="删除业务")
def delete_business(business_id: int):
    try:
        return {"status": "success", "data": AnalysisService.delete_business(business_id)}
    except BaseException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.error(f"删除业务失败: {exc}")
        raise


# -------------------------------------------------------------- 标签分类


@router.get("/tag-categories", summary="标签分类列表")
def list_tag_categories():
    try:
        return {"status": "success", "data": AnalysisService.list_tag_categories()}
    except BaseException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.error(f"获取标签分类失败: {exc}")
        raise


@router.post("/tag-categories", summary="新建标签分类")
def create_tag_category(payload: TagCategoryRequest):
    try:
        d = AnalysisService.create_tag_category(
            payload.name, payload.description, payload.color, payload.sort_order, payload.enabled
        )
        return {"status": "success", "data": d}
    except BaseException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.error(f"新建标签分类失败: {exc}")
        raise


@router.put("/tag-categories/{cat_id}", summary="更新标签分类")
def update_tag_category(cat_id: int, payload: TagCategoryRequest):
    try:
        d = AnalysisService.update_tag_category(
            cat_id, payload.name, payload.description, payload.color, payload.sort_order, payload.enabled
        )
        return {"status": "success", "data": d}
    except BaseException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.error(f"更新标签分类失败: {exc}")
        raise


@router.delete("/tag-categories/{cat_id}", summary="删除标签分类")
def delete_tag_category(cat_id: int):
    try:
        return {"status": "success", "data": AnalysisService.delete_tag_category(cat_id)}
    except BaseException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.error(f"删除标签分类失败: {exc}")
        raise


# ------------------------------------------------------------------ 标签


@router.get("/tags", summary="标签列表")
def list_tags(category_id: Optional[int] = Query(None, description="按标签分类过滤")):
    try:
        return {"status": "success", "data": AnalysisService.list_tags(category_id)}
    except BaseException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.error(f"获取标签失败: {exc}")
        raise


@router.post("/tags", summary="新建标签")
def create_tag(payload: TagRequest):
    try:
        d = AnalysisService.create_tag(
            payload.name, payload.category_id, payload.color, payload.description, payload.enabled
        )
        return {"status": "success", "data": d}
    except BaseException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.error(f"新建标签失败: {exc}")
        raise


@router.put("/tags/{tag_id}", summary="更新标签")
def update_tag(tag_id: int, payload: TagRequest):
    try:
        d = AnalysisService.update_tag(
            tag_id, payload.name, payload.category_id, payload.color,
            payload.description, payload.enabled,
        )
        return {"status": "success", "data": d}
    except BaseException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.error(f"更新标签失败: {exc}")
        raise


@router.delete("/tags/{tag_id}", summary="删除标签")
def delete_tag(tag_id: int):
    try:
        return {"status": "success", "data": AnalysisService.delete_tag(tag_id)}
    except BaseException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.error(f"删除标签失败: {exc}")
        raise


# ------------------------------------------------------------------ 文件


@router.get("/files", summary="文件列表")
def list_files(
    business_id: Optional[int] = Query(None, description="按业务过滤"),
    tag_id: Optional[int] = Query(None, description="按标签过滤"),
    status: Optional[str] = Query(None, description="按状态过滤"),
    keyword: Optional[str] = Query(None, description="按文件名模糊搜索"),
    # 第 214 轮：参考站文件管理工具条的两个筛选
    task_name: Optional[str] = Query(None, description="按任务名称模糊搜索"),
    created_from: Optional[str] = Query(None, description="创建时间起（YYYY-MM-DD，含当天）"),
    created_to: Optional[str] = Query(None, description="创建时间止（YYYY-MM-DD，含当天）"),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    try:
        return {
            "status": "success",
            "data": AnalysisService.list_files(
                business_id=business_id,
                tag_id=tag_id,
                status=status,
                keyword=keyword,
                task_name=task_name,
                created_from=created_from,
                created_to=created_to,
                limit=limit,
                offset=offset,
            ),
        }
    except BaseException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.error(f"获取文件列表失败: {exc}")
        raise


@router.post("/files/upload", summary="上传文件（保存原件并解析文本）")
async def upload_files(
    files: List[UploadFile] = File(..., description="原件；会和元数据一起落盘"),
    task_name: Optional[str] = Form(None),
    business_id: Optional[int] = Form(None),
    tag_ids: Optional[str] = Form(None, description="标签 id 的 JSON 数组"),
):
    """第 217 轮：以前「上传」只登记名字，原件没存，下载按钮只能是句提示。

    这里真的把原件写到 ``data/analysis_uploads``，并解析出文本存进 ``content``。
    解析失败也照样登记成功，只是在 ``parse_note`` 里写明原因。
    """
    import json as _json

    try:
        payload = [(f.filename or "unnamed", await f.read()) for f in files]
        parsed_tags = None
        if tag_ids:
            try:
                parsed_tags = _json.loads(tag_ids)
                if not isinstance(parsed_tags, list):
                    raise ValueError("不是数组")
            except (ValueError, TypeError) as exc:
                raise ExceptionFactory.validation(f"tag_ids 不是 JSON 数组：{tag_ids}") from exc
        d = AnalysisService.upload_files(
            payload,
            task_name=task_name,
            business_id=business_id,
            tag_ids=parsed_tags,
        )
        return {"status": "success", "data": d}
    except BaseException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.error(f"上传分析文件失败: {exc}")
        raise ExceptionFactory.database_error(f"上传分析文件失败: {exc}")


@router.get("/files/{file_id}/download", summary="下载原件")
def download_file(file_id: int):
    path, name = AnalysisService.download_path(file_id)
    return FileResponse(path, filename=name, media_type="application/octet-stream")


@router.get("/files/{file_id}/content", summary="解析后的正文（查看原文）")
def file_content(file_id: int):
    """返回上传时解析出的正文，供「邮件详情」弹窗里就地展开。

    没有解析结果时 ``content`` 为空串 —— 前端显示 `-`，不拿原件二进制冒充正文。
    """
    try:
        return {"status": "success", "data": AnalysisService.file_content(file_id)}
    except BaseException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.error(f"读取文件正文失败: {exc}")
        raise ExceptionFactory.database_error(f"读取文件正文失败：{exc}")


@router.post("/files", summary="登记文件")
def create_file(payload: AnalysisFileRequest):
    try:
        d = AnalysisService.create_file(
            file_name=payload.file_name,
            task_name=payload.task_name,
            business_id=payload.business_id,
            file_size=payload.file_size,
            file_type=payload.file_type,
            tag_ids=payload.tag_ids,
            summary=payload.summary,
            source=payload.source,
        )
        return {"status": "success", "data": d}
    except BaseException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.error(f"登记文件失败: {exc}")
        raise


@router.put("/files/{file_id}", summary="更新文件")
def update_file(file_id: int, payload: AnalysisFileUpdateRequest):
    try:
        d = AnalysisService.update_file(
            file_id,
            business_id=payload.business_id,
            tag_ids=payload.tag_ids,
            status=payload.status,
            summary=payload.summary,
            events=payload.events,
            persons=payload.persons,
            organizations=payload.organizations,
            # 显式传 `null` 表示「移出业务」；字段缺省才表示「不改业务」。
            business_id_provided="business_id" in payload.model_fields_set,
        )
        return {"status": "success", "data": d}
    except BaseException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.error(f"更新文件失败: {exc}")
        raise


@router.delete("/files/{file_id}", summary="删除文件")
def delete_file(file_id: int):
    try:
        return {"status": "success", "data": AnalysisService.delete_file(file_id)}
    except BaseException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.error(f"删除文件失败: {exc}")
        raise


@router.post("/files/{file_id}/link-kb", summary="关联知识库文档")
def link_file_to_kb(file_id: int, payload: LinkKbRequest):
    """把分析文件与一份知识库文档关联（入知识库成功后回调）。"""
    try:
        d = AnalysisService.link_to_knowledge_base(
            file_id, payload.knowledge_base_id, payload.document_id
        )
        return {"status": "success", "data": d}
    except BaseException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.error(f"关联知识库失败: {exc}")
        raise


@router.post("/files/{file_id}/unlink-kb", summary="解除知识库关联")
def unlink_file_from_kb(file_id: int):
    try:
        return {"status": "success", "data": AnalysisService.unlink_knowledge_base(file_id)}
    except BaseException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.error(f"解除知识库关联失败: {exc}")
        raise
