"""知识库构建与文档入库。

答辩定位：
- 文档来源：`knowledge_base/` 和 `knowledge_base/uploads/`。
- 文档解析：PDF 走 `table_extractor.py`，其他格式走 LangChain Loader。
- 文档切块：表格单独保留，普通文本按长度和中文标点切分。
- 向量库：使用本地 BGE embedding 写入 Chroma `vectorstore/`。
"""

import functools
import importlib.util
import json
import os
import re
import shutil
import threading
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Dict, Iterable, Optional

from langchain_core.documents import Document

from ..core import get_logger
from ..core.provider_settings import embed_settings
from ..core.supported_formats import supported_formats
from ..core.vectorstore_settings import VectorstoreTarget, vectorstore_target

if TYPE_CHECKING:  # pragma: no cover - 只给类型检查器用
    from langchain_chroma import Chroma

# 重依赖（torch / chromadb / document_loaders / text_splitters / pdfplumber）
# **刻意不放在模块顶层**（第 126 轮）：``app.rag.indexing`` 被诊断接口和半个
# 入库链路引用，而这一串导入在 Windows 冷盘上实测要 34 秒——用户点开知识库页
# 看「向量模型状态」时，整个事件循环会跟着停摆，同一时刻的登录页/健康检查
# 全部排队。谁真正用到，谁在函数里导入；诊断接口再把检查丢进线程池。
logger = get_logger(__name__)

# app/rag/ 下的模块，向上回溯到项目根目录，保证 knowledge_base/、vectorstore/ 保持在仓库根。
BASE_DIR = Path(__file__).resolve().parents[2]
# 目录说明：
# - knowledge_base：系统原始知识库，按学院/通用/上传等目录组织。
# - vectorstore：Chroma 持久化目录，保存切块后的向量索引。
# - bge-base-zh-v1.5：本地 embedding 模型，负责把文本变成向量。
KNOWLEDGE_BASE_DIR = BASE_DIR / "knowledge_base"
UPLOAD_DIR = KNOWLEDGE_BASE_DIR / "uploads"
VECTORSTORE_DIR = BASE_DIR / "vectorstore"
EMBEDDING_MODEL_DIR = BASE_DIR / "bge-base-zh-v1.5"
CONVERTED_DOC_CACHE_DIR = BASE_DIR / ".cache" / "converted_docs"

# 支持的文档格式。**权威源是 ``config.yaml`` 的 ``supported_extensions``**
# （第 30 轮）：这里不再自己写一份清单，而是从 ``core.supported_formats`` 派生。
#
# 修之前这里有**第二份**硬编码清单，与配置文件、前端 accept、前端说明文字
# 一共四处各自声明同一个事实，其中前端那句说明已经漏了 `.markdown`。
# 保留这个模块级别名是为了不动 5 处调用点（`in` 判断与错误文案），
# 但它们读到的值现在只有一个来源。
SUPPORTED_EXTENSIONS = set(supported_formats())


def ensure_directories() -> None:
    """创建知识库、上传目录和向量库目录。"""

    KNOWLEDGE_BASE_DIR.mkdir(parents=True, exist_ok=True)
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    VECTORSTORE_DIR.mkdir(parents=True, exist_ok=True)


def convert_legacy_doc_to_docx(file_path: Path) -> Path | None:
    """将旧版 `.doc` 转为 `.docx`，避免解析器不支持老 Word 格式。"""

    if file_path.suffix.lower() != ".doc":
        return None

    try:
        stamp = f"{file_path.stat().st_size}_{int(file_path.stat().st_mtime)}"
    except OSError:
        stamp = uuid.uuid4().hex

    CONVERTED_DOC_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    converted_path = CONVERTED_DOC_CACHE_DIR / f"{file_path.stem}__{stamp}.docx"
    try:
        if converted_path.exists() and converted_path.stat().st_mtime >= file_path.stat().st_mtime:
            return converted_path
    except OSError:
        pass

    pythoncom = None
    word = None
    doc = None
    try:
        try:
            import pythoncom as pythoncom_module

            pythoncom = pythoncom_module
            pythoncom.CoInitialize()
        except Exception:
            pythoncom = None

        import win32com.client

        word = win32com.client.DispatchEx("Word.Application")
        word.Visible = False
        word.DisplayAlerts = 0
        doc = word.Documents.Open(str(file_path), False, True)
        doc.SaveAs2(str(converted_path), 16)
        return converted_path
    except Exception as exc:
        print(f"[DOC转换失败] {file_path}: {exc}")
        return None
    finally:
        if doc is not None:
            try:
                doc.Close(False)
            except Exception:
                pass
        if word is not None:
            try:
                word.Quit()
            except Exception:
                pass
        if pythoncom is not None:
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass


@functools.lru_cache(maxsize=8)
def get_embedding_model(kb_id: Optional[int] = None):
    """获取向量模型实例（进程内缓存，按知识库区分）。

    解析优先级：
    1. **知识库绑定的向量模型**——不同知识库可用不同模型，
       前提是它们各自独占一个向量集合（见 ``get_vectorstore``）；
    2. **全局配置**：远程 OpenAI 兼容服务（``embed_settings()`` 可用时），
       否则回退本地 HuggingFace 模型。

    缓存按 kb_id 区分：不同知识库可能绑定不同模型，
    共用一个实例会导致「用 A 的模型查 B 的库」。

    Args:
        kb_id: 知识库 ID；不传表示使用全局默认模型
    """
    bound = _kb_embedding_config(kb_id)
    if bound:
        if bound["provider"] == "local" or not bound["base"]:
            # 本地权重或未配地址：走本地模型（模型名可以是 HF 仓库名）
            return _build_local_embedding(bound["model"])
        return _build_remote_embedding({"model": bound["model"], "base": bound["base"], "key": bound["key"]})

    remote = embed_settings()
    if remote.get("available"):
        return _build_remote_embedding(remote)

    return _build_local_embedding()


def _kb_embedding_config(kb_id: Optional[int]) -> Optional[Dict[str, str]]:
    """取知识库绑定的向量模型配置；未绑定或查询失败返回 None。"""
    if not kb_id:
        return None
    try:
        from ..core.database import DatabaseFactory
        from ..models import KnowledgeBase, ModelProvider

        with DatabaseFactory.session_scope() as session:
            kb = session.query(KnowledgeBase).filter(KnowledgeBase.id == kb_id).first()
            if not kb or not kb.embedding_model:
                return None
            row = (
                session.query(ModelProvider)
                .filter(ModelProvider.kind == "embedding", ModelProvider.model == kb.embedding_model)
                .first()
            )
            return {
                "model": kb.embedding_model,
                "provider": (row.provider if row else "custom") or "custom",
                "base": (row.base or "") if row else "",
                "key": (row.api_key or "") if row else "",
                "dimension": row.dimension if row else None,
            }
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"读取知识库向量模型配置失败（回退全局）: {exc}")
        return None


def kb_embedding_dimension(kb_id: Optional[int]) -> Optional[int]:
    """取知识库实际使用的向量维度，用于一致性校验。

    优先用知识库绑定的模型；未绑定时用全局配置的模型推断。
    """
    bound = _kb_embedding_config(kb_id)
    model = (bound or {}).get("model") or embed_settings().get("model") or ""
    if bound and bound.get("dimension"):
        return bound["dimension"]
    try:
        from ..models.model_provider import guess_dimension

        return guess_dimension(model)
    except Exception:  # noqa: BLE001
        return None


def check_dimension_consistency(kb_id: Optional[int] = None) -> Dict:
    """检查向量库内已存维度与当前模型维度是否一致。

    不一致时 Chroma 会**直接拒绝**查询向量（``expecting embedding with
    dimension of X, got Y``）。这个异常在上层容易被静默降级成 BM25 掩盖，
    用户只看到「检索没结果」，根本想不到是换过模型导致的。

    这里主动检测并说明，让问题可见、可处置。

    Returns:
        {"stored": 库内维度或 None, "current": 当前模型维度或 None,
         "consistent": 是否一致, "count": 条数, "hint": 处置建议}
    """
    result = {"stored": None, "current": None, "consistent": True, "count": 0, "hint": ""}
    try:
        current = kb_embedding_dimension(kb_id)
        result["current"] = current

        vectorstore = get_vectorstore(kb_id)
        collection = vectorstore._collection
        result["count"] = collection.count()
        if not result["count"]:
            return result  # 空库无从比较，视为一致

        got = collection.get(include=["embeddings"], limit=1)
        embeddings = got.get("embeddings")
        if embeddings is None or not len(embeddings):
            return result
        stored = len(embeddings[0])
        result["stored"] = stored

        if current and stored != current:
            result["consistent"] = False
            result["hint"] = (
                f"库内向量为 {stored} 维，当前向量模型输出 {current} 维，二者不可比。"
                "请改用生成这些向量的模型，或清空文档后用新模型重新入库。"
            )
    except Exception as exc:  # noqa: BLE001
        result["hint"] = f"检测失败：{type(exc).__name__}: {exc}"
    return result


def _build_remote_embedding(settings: Dict[str, str]):
    """构造远程 OpenAI 兼容 embedding 客户端。"""
    try:
        from langchain_openai import OpenAIEmbeddings
    except ImportError as exc:  # pragma: no cover - 依赖声明存在，缺失属环境异常
        raise ImportError("缺少 langchain-openai 依赖，请执行 `pip install -r requirements.txt`。") from exc

    logger.info(f"向量模型: 远程 {settings['model']} @ {settings['base']}")
    return OpenAIEmbeddings(
        model=settings["model"],
        base_url=settings["base"],
        api_key=settings["key"] or "not-needed",
        # 自建 OpenAI 兼容服务普遍不接受「预分词」输入（会收到 token id 数组而报错），
        # 关闭该优化以保证兼容性。
        check_embedding_ctx_length=False,
    )


def _build_local_embedding(model_name: Optional[str] = None):
    """构造本地 HuggingFace embedding 客户端。

    Args:
        model_name: 指定模型（HF 仓库名或本地目录）；不传则按环境变量/约定目录解析
    """
    import torch  # 见文件顶部说明：torch 导入以十秒计，只在真用本地模型时拉起

    model_kwargs = {"device": "cuda" if torch.cuda.is_available() else "cpu"}
    encode_kwargs = {"normalize_embeddings": True}

    try:
        from langchain_huggingface import HuggingFaceEmbeddings
    except ImportError as exc:
        raise ImportError("缺少 langchain-huggingface 依赖，请执行 `pip install -r requirements.txt`。") from exc

    model_name = (model_name or "").strip() or resolve_embedding_model_name()
    logger.info(f"向量模型: 本地 {model_name}")
    return HuggingFaceEmbeddings(
        model_name=model_name,
        model_kwargs=model_kwargs,
        encode_kwargs=encode_kwargs,
    )


def resolve_embedding_model_name() -> str:
    """确定本地 embedding 模型标识，并在缺失时给出可操作的错误。

    返回本地目录路径或 HuggingFace 仓库名。优先级：
    1. ``EMBEDDING_MODEL`` 环境变量（允许指向在线仓库名，如 ``BAAI/bge-base-zh-v1.5``）；
    2. 仓库内 ``bge-base-zh-v1.5/``（离线部署的默认位置）。
    """
    override = os.environ.get("EMBEDDING_MODEL", "").strip()
    if override:
        return override

    if EMBEDDING_MODEL_DIR.exists():
        return str(EMBEDDING_MODEL_DIR)

    raise FileNotFoundError(
        f"未配置远程向量服务，且本地向量模型目录不存在: {EMBEDDING_MODEL_DIR}。请任选其一："
        "(1) 配置远程向量服务（推荐）：设置 EMBEDDING_URL / EMBEDDING_API_MODEL，"
        "或当前提供商的 {PREFIX}_EMBED_URL / {PREFIX}_EMBED_MODEL；"
        "(2) 将 bge-base-zh-v1.5 模型放入该目录；"
        "(3) 设置 EMBEDDING_MODEL 指向本地模型目录或 HuggingFace 仓库名"
        "（如 BAAI/bge-base-zh-v1.5，需要联网）。"
    )


def infer_document_scope(file_path: Path) -> dict:
    """根据文件夹归属生成检索元数据，用于后续按专业/手册/上传文件过滤。"""

    parent_name = file_path.parent.name
    suffix = file_path.suffix.lower()

    if parent_name == "common":
        college_name = "全校通用"
        major_name = file_path.stem
        category = "handbook"
    elif parent_name == "uploads":
        college_name = "用户上传"
        major_name = file_path.stem
        category = "uploaded"
    else:
        college_name = parent_name
        major_name = file_path.stem
        category = "major"

    return {
        "college": college_name,
        "major": major_name,
        "source_file": file_path.name,
        "file_path": str(file_path),
        "file_ext": suffix,
        "source_category": category,
    }


def normalize_metadata(metadata: dict) -> dict:
    """把复杂元数据转成 Chroma 支持的简单类型。

    答辩说法：每个切块都携带学院、专业、文件名、页码等元数据，后续才能做范围过滤和溯源。
    """

    normalized = {}
    allowed_types = (str, int, float, bool)

    for key, value in metadata.items():
        if isinstance(value, allowed_types):
            normalized[key] = value
            continue

        try:
            normalized[key] = json.dumps(value, ensure_ascii=False)
        except TypeError:
            normalized[key] = str(value)

    return normalized


def _text_loader(file_path: Path):
    """纯文本/Markdown 的文本 loader 选型。

    ``TextLoader`` 的 ``autodetect_encoding=True`` 依赖可选包 ``chardet``，
    且在 Windows 上缺省编码是 GBK——中文知识库文档普遍是 UTF-8，
    直接交给 TextLoader 会抛 ``UnicodeDecodeError``。

    这里改用自带的 ``_read_text``：显式按 UTF-8 优先的编码序列尝试，
    全部失败才退回 TextLoader（保留其兜底能力）。
    """
    try:
        content = _read_text(file_path)
    except OSError:
        from langchain_community.document_loaders import TextLoader

        return TextLoader(str(file_path), autodetect_encoding=True)
    # 复用 langchain Document，保持与其它 loader 一致的下游结构
    return _SimpleTextLoader(content, file_path)


#: UTF-8 优先的多编码尝试序列；覆盖中文环境常见的 GB18030/BIG5。
_TEXT_ENCODINGS = ("utf-8-sig", "utf-8", "gb18030", "big5", "latin-1")


def _read_text(file_path: Path) -> str:
    """按编码序列读取文本，返回首个能成功解码的结果。"""
    raw = file_path.read_bytes()
    if not raw:
        return ""
    for encoding in _TEXT_ENCODINGS:
        try:
            return raw.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    # latin-1 理论上不会失败，走到这里说明数据异常
    raise ValueError(f"无法解码文本文件: {file_path}")


class _SimpleTextLoader:
    """把已解码文本包装成 LangChain ``load()`` 接口的最小 loader。"""

    def __init__(self, content: str, file_path: Path) -> None:
        self._content = content
        self._file_path = file_path

    def load(self) -> list[Document]:
        return [Document(page_content=self._content, metadata={"source": str(self._file_path)})]


def load_via_langchain_loader(file_path: Path) -> list[Document]:
    """非 PDF 文件的统一解析入口。

    txt/md/Word/Excel 走对应 loader；PDF 因为表格多，单独交给 table_extractor。

    Markdown 与纯文本走零依赖的文本通道（``_text_loader``）：这两类文件本质是
    文本，无需 ``unstructured`` 这类重型可选依赖，也避免编码探测失败。
    Word/Excel 仍强依赖 ``unstructured``，缺失时给出可操作提示。
    """

    suffix = file_path.suffix.lower()

    if suffix in {".txt", ".md", ".markdown"}:
        loader = _text_loader(file_path)
    else:
        from langchain_community.document_loaders import (
            UnstructuredExcelLoader,
            UnstructuredWordDocumentLoader,
        )

        if suffix == ".doc":
            loader_path = convert_legacy_doc_to_docx(file_path) or file_path
            loader = _require_unstructured_loader(UnstructuredWordDocumentLoader, str(loader_path), suffix)
        elif suffix == ".docx":
            loader = _require_unstructured_loader(UnstructuredWordDocumentLoader, str(file_path), suffix)
        elif suffix in {".xls", ".xlsx"}:
            loader = _require_unstructured_loader(UnstructuredExcelLoader, str(file_path), suffix)
        else:
            raise ValueError(f"不支持的文档类型: {suffix}")

    return loader.load()


def _unstructured_available() -> bool:
    """检测 unstructured 是否真的可导入（声明了依赖不等于装上了）。"""
    return importlib.util.find_spec("unstructured") is not None


def _require_unstructured_loader(loader_cls, path_str: str, suffix: str):
    """Word/Excel 解析强依赖 unstructured；缺失时给出可操作的错误信息。"""
    if not _unstructured_available():
        raise ImportError(
            f"解析 {suffix} 文件需要 unstructured 依赖，当前环境未安装。"
            f"请执行 `pip install unstructured` 后重试，或先将文件转为 txt/md/pdf。"
        )
    return loader_cls(path_str, mode="elements")


def enrich_documents(documents: Iterable[Document], base_metadata: dict) -> list[Document]:
    """给每个 Document 补充稳定元数据。

    讲解重点：`doc_id` 区分片段，`chunk_source_index` 记录原始顺序，`file_path` 用于点击溯源。
    """

    enriched = []

    for index, document in enumerate(documents):
        metadata = {
            **base_metadata,
            **document.metadata,
            "doc_id": str(uuid.uuid4()),
            "chunk_source_index": index,
        }
        document.metadata = normalize_metadata(metadata)
        enriched.append(document)

    return enriched


def load_single_document(file_path: str | Path) -> list[Document]:
    """解析单个文件并补齐元数据，是上传入库和全量入库共用的入口。"""

    path = Path(file_path)
    suffix = path.suffix.lower()

    if suffix not in SUPPORTED_EXTENSIONS:
        raise ValueError(f"暂不支持 {suffix} 文件")

    base_metadata = infer_document_scope(path)

    if suffix == ".pdf":
        from .table_extractor import load_pdf_with_tables  # pdfplumber 只在解析 PDF 时拉起

        documents = load_pdf_with_tables(
            file_path=str(path),
            college=base_metadata["college"],
            major=base_metadata["major"],
            source_file=base_metadata["source_file"],
        )
    else:
        documents = load_via_langchain_loader(path)
        for document in documents:
            document.metadata = {
                **document.metadata,
                "doc_type": "text",
            }

    return enrich_documents(documents, base_metadata)


def load_documents(base_path: str | Path = KNOWLEDGE_BASE_DIR) -> list[Document]:
    """扫描知识库目录，加载所有支持格式的文件。

    答辩时如果老师问“知识库文件放哪”，就看这里的 `base_path=KNOWLEDGE_BASE_DIR`。
    """

    all_documents: list[Document] = []
    base_dir = Path(base_path)

    for file_path in sorted(base_dir.rglob("*")):
        if not file_path.is_file():
            continue
        if file_path.suffix.lower() not in SUPPORTED_EXTENSIONS:
            continue

        try:
            documents = load_single_document(file_path)
            all_documents.extend(documents)
            print(f"[加载完成] {file_path.name} -> {len(documents)} 个文档片段")
        except Exception as exc:
            print(f"[加载失败] {file_path}: {exc}")

    return all_documents


def clean_text(text: str) -> str:
    """清洗文本噪声：去掉空字符、中文中间多余空格和重复空行。

    注意只处理**行内**空格，不能碰换行：换行是结构信息，
    标题与正文之间的换行一旦被删掉，Markdown 标题切分就会失效
    （``## 标题`` 会和下一段粘成一行），整篇退化成一个大块。
    """
    text = text.replace("\x00", " ")
    text = re.sub(r"(?<=[\u4e00-\u9fff])[ \t\u3000]+(?=[\u4e00-\u9fff])", "", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    return text.strip()


def clean_documents(documents: Iterable[Document]) -> list[Document]:
    """过滤过短片段，并保证入库前内容和元数据都是干净的。"""

    cleaned: list[Document] = []

    for document in documents:
        content = clean_text(document.page_content)
        if len(content) < 15:
            continue

        document.page_content = content
        document.metadata = normalize_metadata(document.metadata)
        cleaned.append(document)

    return cleaned


# 分块策略：key -> (展示名, 说明)
#
# 不同文档适合不同切法：结构清晰的手册按标题切最自然，
# 会议记录这类松散文本按段落或固定长度更稳。
CHUNK_STRATEGIES = {
    "auto": ("自动", "Markdown 按标题、表格单独保留、其余按语义递归切分"),
    "fixed": ("固定长度", "严格按字符数切分，适合结构松散的长文本"),
    "paragraph": ("按段落", "以空行为界，尽量保留段落完整"),
    "heading": ("按标题", "按 Markdown 或数字标题切分，保留章节语义"),
    "sentence": ("按句子", "按中文标点断句，块更细碎、召回更精确"),
    # 第 828 轮：父子分块——子块负责「被命中」，父块负责「给上下文」。
    # 加在这里，前端的分块策略下拉会自动多一项（它读的是这个清单）。
    "parent_child": ("父子分块", "子块用于检索，命中后取所属父块作为完整上下文"),
}

# 各策略的切分优先级：从粗到细，最后一个空串兜底
_STRATEGY_SEPARATORS = {
    "fixed": [""],
    "paragraph": ["\n\n", "\n", ""],
    "sentence": ["。", "！", "？", "；", "\n", ""],
}

# 中文标点放进 separators，避免把一句中文硬切断
_CHINESE_SEPARATORS = ["\n\n", "\n", "。", "！", "？", "；", "，", " ", ""]

# 普通文本里的标题形态：一、二、… / 1. 2. / 第一章
_PLAIN_HEADING = r"\n(?=(?:第[一二三四五六七八九十]+[章节部分]|[一二三四五六七八九十]+、|\d+[\.、]\s))"

DEFAULT_CHUNK_SIZE = 600
DEFAULT_CHUNK_OVERLAP = 120


def normalize_chunk_params(chunk_size, chunk_overlap) -> tuple:
    """把分块参数收敛到合法范围。

    overlap 必须小于 size，否则切分器会原地打转甚至抛错——
    用户手动调参时很容易调成这种情况。
    """
    try:
        size = int(chunk_size)
    except (TypeError, ValueError):
        size = DEFAULT_CHUNK_SIZE
    size = max(100, min(size, 4000))

    try:
        overlap = int(chunk_overlap)
    except (TypeError, ValueError):
        overlap = DEFAULT_CHUNK_OVERLAP
    overlap = max(0, min(overlap, size - 1))
    return size, overlap


def split_markdown_document(document: Document, chunk_size: int = 700, chunk_overlap: int = 120) -> list[Document]:
    """Markdown 先按标题结构切，再按长度切，尽量保留章节语义。"""

    from langchain_text_splitters import MarkdownHeaderTextSplitter, RecursiveCharacterTextSplitter

    chunk_size, chunk_overlap = normalize_chunk_params(chunk_size, chunk_overlap)
    headers = [
        ("#", "h1"),
        ("##", "h2"),
        ("###", "h3"),
    ]
    splitter = MarkdownHeaderTextSplitter(headers_to_split_on=headers)
    header_docs = splitter.split_text(document.page_content)
    chunks: list[Document] = []

    text_splitter = RecursiveCharacterTextSplitter(
        separators=["\n## ", "\n### ", "\n\n", "\n", "。", "！", "？", "；", "，", " ", ""],
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
    )

    for part in header_docs or [Document(page_content=document.page_content, metadata={})]:
        merged = Document(
            page_content=part.page_content,
            metadata={**document.metadata, **part.metadata},
        )
        chunks.extend(text_splitter.split_documents([merged]))

    return chunks


def split_by_heading(documents: list[Document], chunk_size: int, chunk_overlap: int) -> list[Document]:
    """按标题结构切分。

    Markdown 交给标题切分器；普通文本按「一、」「1.」「第一章」这类
    中文标题形态切开，再对超长的段做二次切分。
    """
    from langchain_text_splitters import RecursiveCharacterTextSplitter

    chunks: list[Document] = []
    text_splitter = RecursiveCharacterTextSplitter(
        separators=_CHINESE_SEPARATORS, chunk_size=chunk_size, chunk_overlap=chunk_overlap
    )

    for document in documents:
        ext = str(document.metadata.get("file_ext", "")).lower()
        if ext in {".md", ".markdown"}:
            chunks.extend(split_markdown_document(document, chunk_size, chunk_overlap))
            continue

        parts = [p for p in re.split(_PLAIN_HEADING, document.page_content) if p.strip()]
        if len(parts) <= 1:
            # 没有可识别的标题，退化为按段落切，至少不把整篇塞成一个块
            chunks.extend(
                RecursiveCharacterTextSplitter(
                    separators=["\n\n", "\n", ""], chunk_size=chunk_size, chunk_overlap=chunk_overlap
                ).split_documents([document])
            )
            continue
        for part in parts:
            sub = Document(page_content=part, metadata=dict(document.metadata))
            chunks.extend(text_splitter.split_documents([sub]))
    return chunks


def _attach_parents(chunks: list, parent_size: int = 1800) -> list:
    """把相邻子块聚成父块，给每个子块写 ``parent_id`` / ``parent_content``。

    第 828 轮：父子分块的核心——检索仍然命中**子块**（粒度小、向量更准），
    但组装上下文时用父块的完整段落，避免「命中一句话、上下文只有一句话」。
    表格块不参与聚合（它们本身就是完整语义单元，混进父块反而模糊）。
    """
    out: list = []
    buf: list = []
    buf_len = 0
    pid = 0

    def _flush():
        nonlocal buf, buf_len, pid
        if not buf:
            return
        pid += 1
        content = "\n".join((c.page_content or "") for c in buf)
        for c in buf:
            c.metadata["parent_id"] = pid
            c.metadata["parent_content"] = content
            out.append(c)
        buf = []
        buf_len = 0

    for ch in chunks:
        if (ch.metadata or {}).get("doc_type") == "table":
            _flush()
            out.append(ch)
            continue
        buf.append(ch)
        buf_len += len(ch.page_content or "")
        if buf_len >= parent_size:
            _flush()
    _flush()
    return out


def split_documents(
    documents: Iterable[Document],
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    chunk_overlap: int = DEFAULT_CHUNK_OVERLAP,
    strategy: str = "auto",
) -> list[Document]:
    """把原始文档拆成适合向量检索的片段。

    Args:
        chunk_size: 单块目标字符数
        chunk_overlap: 相邻块的重叠字符数（必须小于 chunk_size）
        strategy: 见 ``CHUNK_STRATEGIES``；非法值回退 auto

    表格片段始终单独保留并加标记——它们常含关键数值，
    混进正文被切碎后很难再被检索命中。
    """
    from langchain_text_splitters import RecursiveCharacterTextSplitter

    documents = list(documents)
    if strategy not in CHUNK_STRATEGIES:
        strategy = "auto"
    # 父子分块：子块按「自动」切，切完再把相邻子块聚成父块
    _parent_child = strategy == "parent_child"
    if _parent_child:
        strategy = "auto"
    chunk_size, chunk_overlap = normalize_chunk_params(chunk_size, chunk_overlap)

    table_docs: list[Document] = []
    markdown_docs: list[Document] = []
    normal_docs: list[Document] = []

    for document in documents:
        if document.metadata.get("doc_type") == "table":
            document.page_content = "【结构化表格】\n" + document.page_content
            table_docs.append(document)
        elif str(document.metadata.get("file_ext", "")).lower() in {".md", ".markdown"}:
            markdown_docs.append(document)
        else:
            normal_docs.append(document)

    chunks: list[Document] = []
    if strategy == "heading":
        chunks = split_by_heading(normal_docs + markdown_docs, chunk_size, chunk_overlap)
    elif strategy == "auto":
        # 自动：Markdown 走标题切分，其余按中文语义递归切
        #
        # 尊重用户给的 chunk_size——早期这里强制 max(chunk_size, 700)，
        # 结果调小块长完全不生效（每个标题下的内容都被当成「不够长」而不切）。
        for document in markdown_docs:
            chunks.extend(split_markdown_document(document, chunk_size, chunk_overlap))
        if normal_docs:
            chunks.extend(
                RecursiveCharacterTextSplitter(
                    separators=_CHINESE_SEPARATORS,
                    chunk_size=chunk_size,
                    chunk_overlap=chunk_overlap,
                ).split_documents(normal_docs)
            )
    else:
        chunks = RecursiveCharacterTextSplitter(
            separators=_STRATEGY_SEPARATORS[strategy],
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
        ).split_documents(normal_docs + markdown_docs)

    result = table_docs + chunks
    if _parent_child:
        result = _attach_parents(result, parent_size=max(chunk_size * 3, 1800))
    for chunk_index, document in enumerate(result):
        document.metadata["chunk_index"] = chunk_index

    logger.debug(
        f"[切块完成] 策略={strategy} 表格块 {len(table_docs)} 个, " f"文本块 {len(chunks)} 个, 总计 {len(result)} 个"
    )
    return result


def chunk_stats(documents: Iterable[Document], chunks: list[Document]) -> dict:
    """汇总分块效果，供预览界面展示。

    平均块长与最大块长能直观反映「切得是不是太碎 / 太粗」，
    是调参时最有用的两个信号。
    """
    docs = list(documents)
    lengths = [len(c.page_content or "") for c in chunks]
    total_chars = sum(len(d.page_content or "") for d in docs)
    return {
        "source_count": len(docs),
        "source_chars": total_chars,
        "chunk_count": len(chunks),
        "avg_chunk_chars": round(sum(lengths) / len(lengths)) if lengths else 0,
        "max_chunk_chars": max(lengths) if lengths else 0,
        "min_chunk_chars": min(lengths) if lengths else 0,
        "table_chunks": sum(1 for c in chunks if c.metadata.get("doc_type") == "table"),
    }

    return table_docs + split_text_docs


def collection_name_for(kb_id: Optional[int] = None) -> str:
    """按知识库返回向量集合名。

    **必须按知识库隔离**：不同向量模型的维度不同，混进同一个集合会直接报错；
    隔离后每个知识库可以独立选模型，互不干扰。

    默认知识库沿用历史集合名 ``aihub``——既有的向量数据不必迁移。
    """
    try:
        from ..models import DEFAULT_KB_ID

        default_id = DEFAULT_KB_ID
    except Exception:  # noqa: BLE001
        default_id = 1
    if not kb_id or kb_id == default_id:
        return "aihub"
    return f"aihub_kb_{kb_id}"


#: 进程内复用的 Chroma 客户端：``(集合名, id(embedding)) -> (embedding, client)``。
#:
#: 每次检索都新建 ``Chroma(...)`` 的代价是 **22ms**（第 122 轮实测），
#: 其中 ~80% 是 pydantic-settings 在构造时重读 ``.env`` 并遍历字段注解，
#: 余下是打开 SQLite / 加载集合元数据。这笔开销是纯 CPU，
#: 并发时被 GIL 串行化：8 路并发下从 22ms 涨到 160ms，
#: 既压住了 RAG 吞吐（RPS 恒 ~15），又把事件循环拖慢（纯异步探针 c16 617ms）。
#:
#: 用 ``id(embedding)`` 而不是重新解析配置做键：``get_embedding_model`` 本身
#: 按 kb_id 做了 ``lru_cache``，配置变更要生效本来就得 ``cache_clear()``；
#: 键里持有模型对象引用，既保证「换模型必须换客户端」，也不会因为 GC
#: 让 id 被复用而误命中。
_VECTORSTORE_CACHE: Dict[tuple, tuple] = {}
# 可重入（第 133 轮）：``get_vectorstore`` 持锁构造时，远端模式的
# ``_remote_client`` 还要用同一把锁复用 HTTP 客户端。普通 Lock 会自锁死。
_VECTORSTORE_LOCK = threading.RLock()
#: HTTP 模式下按目标复用的 chromadb 客户端。
#:
#: ``HttpClient`` 不是无状态的：每次构造都会新建连接池与心跳会话；
#: 知识库问答的索引问题存储每次调用都构造一次 Chroma，不复用就会按
#: 调用次数泄漏连接。本地模式不经过这里（目录句柄由 Chroma 自己缓存）。
_REMOTE_CLIENTS: Dict[VectorstoreTarget, object] = {}


def reset_vectorstore_cache(kb_id: Optional[int] = None) -> None:
    """丢弃进程内缓存的 Chroma 客户端。

    **删除集合之后必须调用**：缓存里的客户端握着已删除的 collection，
    继续用它检索会报错或读到空集合。换向量模型时由
    ``get_embedding_model.cache_clear()`` 自然分流出新键，无需手工清理。
    """
    with _VECTORSTORE_LOCK:
        if kb_id is None:
            _VECTORSTORE_CACHE.clear()
            return
        name = collection_name_for(kb_id)
        for key in [k for k in _VECTORSTORE_CACHE if k[0] == name]:
            _VECTORSTORE_CACHE.pop(key, None)


def delete_vector_collection(kb_id: Optional[int] = None) -> None:
    """删除知识库的向量集合，并让缓存客户端失效。

    「删集合」和「清缓存」是两个必须成对的动作——只做前者会让缓存里
    的客户端指向一个不存在的集合，后续检索会一直失败到重启为止。
    """
    try:
        get_vectorstore(kb_id).delete_collection()
    finally:
        reset_vectorstore_cache(kb_id)


def _new_chroma(**kwargs) -> "Chroma":
    """真正构造 Chroma 客户端；langchain_chroma / chromadb 在这里才导入。"""
    from langchain_chroma import Chroma

    return Chroma(**kwargs)


def _remote_client(target: VectorstoreTarget):
    """按目标复用 chromadb HTTP 客户端（仅 http 模式调用）。"""
    with _VECTORSTORE_LOCK:
        client = _REMOTE_CLIENTS.get(target)
        if client is None:
            import chromadb

            client = chromadb.HttpClient(
                host=target.host,
                port=target.port,
                ssl=target.ssl,
            )
            _REMOTE_CLIENTS[target] = client
        return client


def chroma_connection(target: VectorstoreTarget) -> Dict[str, object]:
    """构造 Chroma 时的连接参数：本地给目录，HTTP 给共享客户端。

    两者**必须二选一**。同时传 ``client`` 与 ``persist_directory`` 时
    langchain-chroma 用前者并静默忽略后者——那正是「配了不生效」的形状，
    所以这里在参数层面就只给一个。
    """
    if target.is_remote:
        return {"client": _remote_client(target)}
    return {"persist_directory": str(VECTORSTORE_DIR)}


def get_vectorstore(kb_id: Optional[int] = None) -> "Chroma":
    """获取指定知识库的 Chroma 向量库对象，检索和增量入库都会用到。

    **客户端按 (集合, 向量模型) 进程内复用**（第 122 轮）：构造一次 ~22ms，
    检索一次只要 ~9ms，每次新建等于把大头花在打开库上。缓存键带上模型对象，
    换模型后自然落到新客户端，不会拿旧模型的客户端查新集合。
    首次构造用双检锁收口：并发冷启动只建一个，其余等它。
    """
    ensure_directories()
    embedding = get_embedding_model(kb_id)
    name = collection_name_for(kb_id)
    target = vectorstore_target()
    # 缓存键带上连接目标（第 133 轮）：改 mode/host/port 后必须换客户端，
    # 否则会把本地目录的客户端拿去查远程集合（或反过来），读到旧数据。
    key = (name, id(embedding), target)

    cached = _VECTORSTORE_CACHE.get(key)
    if cached is not None:
        return cached[1]

    with _VECTORSTORE_LOCK:
        cached = _VECTORSTORE_CACHE.get(key)
        if cached is None:
            client = _new_chroma(
                **chroma_connection(target),
                embedding_function=embedding,
                collection_name=name,
            )
            # 同一个集合只保留当前模型的客户端，避免反复换模型时无界增长
            for stale in [k for k in _VECTORSTORE_CACHE if k[0] == name]:
                _VECTORSTORE_CACHE.pop(stale, None)
            cached = (embedding, client)
            _VECTORSTORE_CACHE[key] = cached
        return cached[1]


def rebuild_vectorstore(documents: list[Document] | None = None, kb_id: Optional[int] = None) -> dict:
    """重建指定知识库的向量数据。

    只删除该知识库的集合，不动其他库——按库隔离后各库互不影响。
    """

    ensure_directories()
    target = vectorstore_target()

    try:
        # 走唯一入口：删集合与让缓存客户端失效必须成对（第 122 轮）
        delete_vector_collection(kb_id)
    except Exception:  # noqa: BLE001
        # 集合不存在时无需删除
        pass

    if documents is None:
        documents = split_documents(clean_documents(load_documents()))

    # 顶层不再导入 Chroma（见文件头），重建路径要自己取一次；
    # 漏了这行 `python -m app.rag.indexing` 会在 NameError 上直接退出。
    from langchain_chroma import Chroma

    Chroma.from_documents(
        documents=documents,
        embedding=get_embedding_model(kb_id),
        collection_name=collection_name_for(kb_id),
        **chroma_connection(target),
    )

    return {
        "document_count": len(documents),
        "mode": target.mode,
        # HTTP 模式不落地本地目录，写 None 而不是写一个「看起来存在、
        # 其实没被使用」的路径——那会让人以为备份 vectorstore/ 就够了。
        "persist_directory": None if target.is_remote else str(VECTORSTORE_DIR),
    }


def describe_embedding_source() -> str:
    """描述当前生效的向量模型来源，用于日志与错误提示。"""
    remote = embed_settings()
    if remote.get("available"):
        return f"远程 {remote['model']} @ {remote['base']}"
    try:
        return f"本地 {resolve_embedding_model_name()}"
    except FileNotFoundError:
        return "未配置（远程与本地均不可用）"


def _wrap_embedding_error(exc: BaseException, action: str) -> RuntimeError:
    """把底层向量化异常包装成带来源与处置建议的错误。

    Chroma 会在内部调用 embedding function，底层异常（如远程服务 502）
    直接冒泡时看不出是「向量模型」环节出的问题，也不提示该查哪里。
    """
    source = describe_embedding_source()
    return RuntimeError(
        f"{action}失败（向量模型: {source}）：{exc}。"
        "请确认向量服务可用，或改用本地模型；"
        "可访问 GET /api/knowledge-base/embedding-status 查看向量模型连通性自检。"
    )


def delete_vectors_for_source(file_path: str | Path, kb_id: Optional[int] = None) -> int:
    """删除同一源文件的旧向量，返回删除条数（第 149 轮）。

    重新入库是「重算」而不是「再追加」：不先删旧块的话，同一份文件
    每重试一次就多出一份完全相同的片段，检索结果里同一个段落出现 N 次。
    按 ``file_path`` 元数据过滤——所有 loader 都会经 ``enrich_documents``
    带上这个键（``source`` 只在文本 loader 里有，PDF 没有）。

    删除失败只记录 warning：拿不到向量库时，入库本身也会失败并如实上报，
    不必在这里再抛一次把原因搅混。
    """
    try:
        store = get_vectorstore(kb_id)
        where = {"file_path": str(file_path)}
        found = store._collection.get(where=where, include=[])
        count = len(found.get("ids") or [])
        if count:
            store._collection.delete(where=where)
        return count
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"清理旧向量失败（{file_path}）: {exc}")
        return 0


def add_documents_to_vectorstore(documents: list[Document], kb_id: Optional[int] = None) -> dict:
    """增量追加文档到指定知识库的向量集合。

    同时把 ``kb_id`` 写进每个块的 metadata——检索侧据此做归属过滤，
    也让「这个片段来自哪个知识库」可追溯。
    """

    ensure_directories()
    if kb_id:
        for doc in documents:
            doc.metadata = {**(doc.metadata or {}), "kb_id": kb_id}
    try:
        vectorstore = get_vectorstore(kb_id)
        vectorstore.add_documents(documents)
    except Exception as exc:
        raise _wrap_embedding_error(exc, "向量化入库") from exc

    target = vectorstore_target()
    return {
        "document_count": len(documents),
        "mode": target.mode,
        "persist_directory": None if target.is_remote else str(VECTORSTORE_DIR),
    }


def ingest_uploaded_files(
    files: list[Path],
    kb_id: Optional[int] = None,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    chunk_overlap: int = DEFAULT_CHUNK_OVERLAP,
    strategy: str = "auto",
) -> dict:
    """上传文件的增量入库流程：解析、清洗、切块、追加到指定知识库。

    分块参数由调用方传入——上传前的预览界面已经让用户确认过，
    这里按同样的参数执行，保证「预览看到的」就是「实际入库的」。
    """

    raw_documents: list[Document] = []
    loaded_files: list[str] = []
    loaded_paths: list[Path] = []
    failed_files: list[str] = []

    for file_path in files:
        try:
            loaded_documents = load_single_document(file_path)
            raw_documents.extend(loaded_documents)
            loaded_files.append(file_path.name)
            loaded_paths.append(file_path)
        except Exception as exc:
            failed_files.append(f"{file_path.name}: {exc}")

    if not raw_documents:
        detail = "；".join(failed_files) if failed_files else "未解析到可入库内容"
        raise ValueError(detail)

    documents = split_documents(
        clean_documents(raw_documents),
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        strategy=strategy,
    )
    if not documents:
        detail = "；".join(failed_files) if failed_files else "解析结果为空或文本内容过短"
        raise ValueError(detail)

    # 先清同一源文件的旧向量再写：重新入库是重算，不是追加
    # （第 149 轮，见 ``delete_vectors_for_source``）。
    for loaded_path in loaded_paths:
        delete_vectors_for_source(loaded_path, kb_id)

    stats = add_documents_to_vectorstore(documents, kb_id)
    # 第 210 轮：解析事实（源文本字数 / 语种）随 stats 回带，由调用方写进文档 metadata。
    # 语种只取前 5000 字判定 —— 长文档整篇扫一遍不值当，前几段足够定性。
    from ..utils.text import detect_language

    head_text = "".join((d.page_content or "")[:5000] for d in raw_documents)
    stats["source_chars"] = sum(len(d.page_content or "") for d in raw_documents)
    stats["language"] = detect_language(head_text)
    stats["chunk_size"] = chunk_size
    stats["chunk_overlap"] = chunk_overlap
    stats["strategy"] = strategy
    stats["uploaded_files"] = loaded_files
    if failed_files:
        stats["failed_files"] = failed_files
    return stats


if __name__ == "__main__":
    ensure_directories()
    stats = rebuild_vectorstore()
    print(json.dumps(stats, ensure_ascii=False, indent=2))
