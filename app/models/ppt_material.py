"""PPT 生成素材（第 248 轮，对应参考站生成框上的「上传文件」）。

参考站那一格叫 `.main-file-list`：上传过的文件排成一行，生成时作为参考材料。
我们此前这颗按钮是**禁用**的，因为后端没有素材概念。

这里只收**纯文本类**素材（`.txt/.md/.markdown/.csv`）：读出来直接就是文本，
不引入 pdf/docx 解析器（那条链路在 `app/rag/indexing.py`，顶层就 import torch，
一个上传接口不该被拖进模型依赖）。其它格式**明确拒绝并说明**，不做「收下但解析不出内容」。
"""

from sqlalchemy import Column, DateTime, Integer, String, Text

from ..core.database import Base
from ..core.text_extract import SUPPORTED_MATERIAL_EXTENSIONS
from ..utils.helpers import utc_now
from .base import fmt_datetime

#: 允许的素材扩展名：**声明在 `app/core/text_extract.py`**，这里只做别名 ——
#: 校验、解析分支、前端 accept 三处都从那一份取（第 249 轮）。
MATERIAL_EXTENSIONS = SUPPORTED_MATERIAL_EXTENSIONS

#: 单个素材入库的最大字符数。超出截断并记在 `truncated` 上，而不是静默丢内容。
MAX_MATERIAL_CHARS = 20000

#: 单个素材的**字节**上限（第 252 轮）。`MAX_MATERIAL_CHARS` 管的是入库后的正文长度，
#: 管不住「先把 200MB 读进内存」—— 那一步在读之前就该挡住。
MAX_MATERIAL_BYTES = 10 * 1024 * 1024

#: 素材总条数上限（第 252 轮）。素材没有 TTL，不封顶就会一直堆。
MAX_MATERIALS = 50


class PptMaterial(Base):
    """一份 PPT 素材：文件名 + 正文（纯文本）。"""

    __tablename__ = "ppt_materials"

    id = Column(Integer, primary_key=True, autoincrement=True)
    file_name = Column(String(255), nullable=False)
    ext = Column(String(20), nullable=True)
    size = Column(Integer, default=0)
    content = Column(Text, nullable=False)
    # 第 819 轮：记住上传人——原来任何登录用户都能删别人上传的素材
    owner_id = Column(Integer, nullable=True, index=True)
    owner = Column(String(64), nullable=True)
    created_at = Column(DateTime, default=utc_now, index=True)

    def to_dict(self, with_content: bool = False) -> dict:
        """序列化。**默认不带正文** —— 列表接口把全文吐出来会把响应撑爆。"""
        data = {
            "id": self.id,
            "file_name": self.file_name,
            "ext": self.ext or "",
            "size": self.size or 0,
            "owner": self.owner or "",
            "owner_id": self.owner_id,
            "chars": len(self.content or ""),
            "created_at": fmt_datetime(self.created_at),
        }
        if with_content:
            data["content"] = self.content or ""
        return data
