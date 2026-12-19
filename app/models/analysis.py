"""文件分析：业务 / 标签分类 / 标签 / 文件 四张表。

对标参考 UI 的「文件分析」组：业务管理（标签分类管理 · 标签管理）·
文件管理 · 文件列表。

**为什么不是给每张表一个文件**：这四张表是一条链上的四种东西——
一个文件属于一个业务、挂若干标签，标签属于一个标签分类。
拆成四个文件只会让「谁引用谁」散落各处，读代码时要在四个文件之间跳。

与知识库文档（``documents``）的关系：**不重叠**。
``documents`` 是「已入库、可被检索的内容」；这里的 ``analysis_files`` 是
「待分析 / 已登记的业务文件」，可以**一键入知识库**（生成一条 document），
但两者生命周期独立——不是同一份数据的两种视图，所以不共用表。
"""

from sqlalchemy import Column, DateTime, Integer, String, Text

from ..core.database import Base
from ..utils.helpers import utc_now
from .base import fmt_datetime


class Business(Base):
    """业务：文件分析里的顶层分组（例如「合同审核」「客户资料」）。"""

    __tablename__ = "analysis_businesses"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(120), nullable=False, unique=True, index=True)
    code = Column(String(60), nullable=True)  # 业务编码，可选
    description = Column(Text, nullable=True)
    created_at = Column(DateTime, default=utc_now, index=True)
    updated_at = Column(DateTime, default=utc_now, onupdate=utc_now)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "code": self.code or "",
            "description": self.description or "",
            "created_at": fmt_datetime(self.created_at),
            "updated_at": fmt_datetime(self.updated_at),
        }


class TagCategory(Base):
    """标签分类：标签的归组（例如「文档类型」「密级」）。"""

    __tablename__ = "analysis_tag_categories"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(120), nullable=False, unique=True, index=True)
    description = Column(Text, nullable=True)
    color = Column(String(20), nullable=True)  # 前端展示色，可选
    sort_order = Column(Integer, default=0)
    # 第 237 轮：参考站「业务管理」两个弹窗与两张表都有「是否启用」。0/1 存（同 0018 的 monitor）；
    # 存量一律 1（迁移 0019 的 server_default），没有证据说老数据是停用的。
    enabled = Column(Integer, nullable=False, default=1, server_default="1")
    created_at = Column(DateTime, default=utc_now, index=True)
    updated_at = Column(DateTime, default=utc_now, onupdate=utc_now)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description or "",
            "color": self.color or "",
            "sort_order": self.sort_order or 0,
            "enabled": bool(1 if self.enabled is None else self.enabled),
            "created_at": fmt_datetime(self.created_at),
            "updated_at": fmt_datetime(self.updated_at),
        }


class Tag(Base):
    """标签：挂在文件上的自由标签，归属一个标签分类。"""

    __tablename__ = "analysis_tags"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(120), nullable=False, index=True)
    category_id = Column(Integer, nullable=True, index=True)  # 归属标签分类；空值视为未分类
    color = Column(String(20), nullable=True)
    # 第 237 轮：参考站「添加标签」弹窗有「备注（0 / 50）」与「是否启用（是 否）」。
    description = Column(Text, nullable=True)
    enabled = Column(Integer, nullable=False, default=1, server_default="1")
    created_at = Column(DateTime, default=utc_now, index=True)
    updated_at = Column(DateTime, default=utc_now, onupdate=utc_now)

    def to_dict(self, category_name: str | None = None) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "category_id": self.category_id,
            "category_name": category_name or "",
            "color": self.color or "",
            "description": self.description or "",
            "enabled": bool(1 if self.enabled is None else self.enabled),
            "created_at": fmt_datetime(self.created_at),
            "updated_at": fmt_datetime(self.updated_at),
        }


#: 文件来源的展示名（第 210 轮）。后端唯一来源，前端不再自己映射一份。
SOURCE_TEXT = {
    "local": "本地上传",
    "url": "链接导入",
    "kb": "知识库同步",
}

#: 语种的展示名。语种由解析时按正文判定（CJK 占比），没解析过就是空。
LANGUAGE_TEXT = {
    "zh": "中文",
    "en": "英文",
    "other": "其他",
}

#: 解析详情的展示名，取值与 ``documents.status`` 同一套词汇；没有关联文档 = unparsed。
PARSE_TEXT = {
    "unparsed": "未解析",
    "pending": "待解析",
    "processing": "解析中",
    "completed": "解析完成",
    "failed": "解析失败",
}


class AnalysisFile(Base):
    """文件分析里的一份文件。

    ``knowledge_base_id`` / ``document_id`` 记录「这份文件已被送入哪个知识库」，
    为空表示还没入过库。用两列而不是直接复用 ``documents``：
    一个分析文件可能重复入库（换库、改分块策略），历史要留痕。
    """

    __tablename__ = "analysis_files"

    id = Column(Integer, primary_key=True, autoincrement=True)
    file_name = Column(String(255), nullable=False, index=True)
    file_path = Column(String(600), nullable=True)
    file_size = Column(Integer, default=0)
    file_type = Column(String(30), nullable=True)  # 扩展名，不含点
    business_id = Column(Integer, nullable=True, index=True)
    #: 标签 id 的 JSON 数组。用小表存而不是多对多关联表：
    #: 标签数量少、查询总是「取这份文件的全部标签」，
    #: 关联表带来的 join 成本换不来收益；且删除标签时不需要级联清理。
    tag_ids_json = Column(Text, nullable=True)
    status = Column(String(20), default="pending")  # pending/analyzing/completed/failed
    summary = Column(Text, nullable=True)  # 分析结论（可选）
    #: 第 205 轮：参考站的「上传文件」弹窗要求填**任务名称**，列表也有一列「任务名称」。
    task_name = Column(String(200), nullable=True)
    knowledge_base_id = Column(Integer, nullable=True)
    document_id = Column(Integer, nullable=True)  # 已入库时对应的 documents.id
    # ---- 第 212 轮：参考站「编辑」弹窗里的三个抽取字段（摘要已有）----
    #: 相关事件（自由文本，人工可改）
    events = Column(String(500), nullable=True)
    #: 人物
    persons = Column(String(500), nullable=True)
    #: 组织
    organizations = Column(String(500), nullable=True)
    #: 第 210 轮：来源 —— local（本地上传）/ url（链接导入）/ kb（知识库同步）。
    #: 参考站的列表与管理页都有「来源」列，此前我们拿 business_name 冒充，语义是错的。
    source = Column(String(20), default="local", nullable=True)
    # 语种不在这里存：它是**解析结果**，落在 ``documents.metadata_json`` 里，
    # 列表读出来显示。两处各存一份迟早不一致。
    # ---- 第 217 轮：真上传的原件 ----
    #: 从原件解析出的文本（只有走 /files/upload 才有；手输名字登记的没有）
    content = Column(Text, nullable=True)
    #: 解析出的字符数。0 = 没解析出文本（格式不支持或空文件），不是「解析失败」的伪装
    parsed_chars = Column(Integer, default=0)
    created_at = Column(DateTime, default=utc_now, index=True)
    updated_at = Column(DateTime, default=utc_now, onupdate=utc_now)
    # 软删除（第 56 轮）：进回收站可恢复，永久删除时才真删。
    deleted_at = Column(DateTime, nullable=True, index=True)

    def to_dict(
        self,
        business_name: str | None = None,
        tags: list | None = None,
        parse: dict | None = None,
    ) -> dict:
        return {
            "id": self.id,
            "file_name": self.file_name,
            "file_path": self.file_path,
            "file_size": self.file_size or 0,
            "file_type": self.file_type or "",
            "business_id": self.business_id,
            "business_name": business_name or "",
            "tag_ids": parse_json_tags(self.tag_ids_json),
            "tags": tags or [],
            "status": self.status or "pending",
            "status_text": STATUS_TEXT.get(self.status, self.status),
            "summary": self.summary or "",
            # 字数只在这里给一次：关联文档记的源字数优先，否则用上传时从原件解析出的字数。
            # 第 217 轮踩过坑：下面 R210 那个同名 key 把这个值静默覆盖成 None。
            "parsed_chars": (parse or {}).get("chars") or self.parsed_chars or 0,
            "events": self.events or "",
            "persons": self.persons or "",
            "organizations": self.organizations or "",
            "task_name": self.task_name or "",
            "knowledge_base_id": self.knowledge_base_id,
            "document_id": self.document_id,
            "in_kb": bool(self.document_id),
            # 第 210 轮：来源 / 语种 / 解析详情 —— 三列都回带展示名
            "source": self.source or "local",
            "source_text": SOURCE_TEXT.get(self.source or "local", self.source or ""),
            "language": (parse or {}).get("language") or "",
            "language_text": LANGUAGE_TEXT.get((parse or {}).get("language") or "", ""),
            "parse_status": (parse or {}).get("status") or ("unparsed" if not self.document_id else "pending"),
            "parse_status_text": PARSE_TEXT.get(
                (parse or {}).get("status") or ("unparsed" if not self.document_id else "pending"),
                "",
            ),
            "chunk_count": (parse or {}).get("chunks") or 0,
            "created_at": fmt_datetime(self.created_at),
            "updated_at": fmt_datetime(self.updated_at),
        }


STATUS_TEXT = {
    "pending": "待分析",
    "analyzing": "分析中",
    "completed": "已完成",
    "failed": "分析失败",
}


def parse_json_tags(raw) -> list:
    """解析标签 id 数组；用 parse_json 会把数组静默丢成空（见 base.parse_json）。"""
    if not raw:
        return []
    import json

    try:
        data = json.loads(raw)
        return data if isinstance(data, list) else []
    except Exception:  # noqa: BLE001
        return []
