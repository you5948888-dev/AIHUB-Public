"""轻量文本抽取（第 249 轮）。

**为什么单独一个模块**：`app/rag/indexing.py` 顶部有一段注释写明——torch / chromadb /
document_loaders 那一串导入在 Windows 冷盘上要 34 秒，所以只在真用本地模型时才导入。
但「上传一份 PDF 当素材，抽点文本出来」这件事**不需要任何模型**，却因为解析器长在
`indexing.py` 里，任何想抽文本的接口都得把整条重依赖链拖进来。

这里只依赖 `pdfplumber`（PDF）与 `python-docx`（docx），并且**都在函数里导入**：
纯文本走内存解码，一个上传接口的冷启动不因此变慢。

禁止事项（`tests/test_ppt_materials.py` 用 AST 钉住）：本模块不许 import
`torch` / `langchain*` / `chromadb` / `sentence_transformers` —— 一旦有人为了方便把这些
搬进来，这个模块就退化回 `indexing.py`，拆分也就白做了。
"""

from typing import Optional

#: 纯文本类：直接按编码序列解码，不经过任何解析器。
TEXT_EXTENSIONS = (".txt", ".md", ".markdown", ".csv")

#: 需要解析器的格式（pdf / docx / xlsx）。加新格式=确认这里真有分支，别只改清单。
#: xlsx 用 openpyxl —— 它是 `requirements.txt` 里声明过的依赖（3.1.5）。
PARSED_EXTENSIONS = (".pdf", ".docx", ".xlsx")

#: 「装了才敢宣称」的格式：扩展名 → 需要的模块。
#: **不装就一个字节都不宣称**（宁可少宣称，不可多宣称）：列进来却解析不了，
#: 用户只会看到「界面允许、后端拒绝」。python-pptx 目前没进 requirements，
#: 所以本机默认不支持 pptx；谁要开，先把它加进依赖，这里会自动跟着宣称。
OPTIONAL_PARSERS = {".pptx": "pptx"}


def _available(module: str) -> bool:
    import importlib.util

    return importlib.util.find_spec(module) is not None


def _optional_extensions() -> tuple:
    return tuple(ext for ext, mod in OPTIONAL_PARSERS.items() if _available(mod))


#: 素材允许的扩展名（**清单只在这里声明一次**，接口校验与前端 accept 都从它派生）。
SUPPORTED_MATERIAL_EXTENSIONS = (
    TEXT_EXTENSIONS + PARSED_EXTENSIONS + _optional_extensions()
)

#: UTF-8 优先的编码尝试序列；覆盖中文环境常见的 GB18030/BIG5。
TEXT_ENCODINGS = ("utf-8-sig", "utf-8", "gb18030", "big5")


def ext_of(file_name: str) -> str:
    """取小写扩展名（带点）。没有扩展名返回空串。"""
    name = (file_name or "").strip().lower()
    if "." not in name:
        return ""
    return "." + name.rsplit(".", 1)[-1]


def decode_text(raw: bytes) -> Optional[str]:
    """按编码序列解码；全失败返回 ``None``（调用方决定怎么报错）。"""
    for enc in TEXT_ENCODINGS:
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return None


def _pdf_text(raw: bytes) -> str:
    import io

    import pdfplumber  # 只在真解析 PDF 时拉起

    chunks = []
    with pdfplumber.open(io.BytesIO(raw)) as pdf:
        for page in pdf.pages:
            chunks.append(page.extract_text() or "")
    return "\n".join(c for c in chunks if c.strip())


def _xlsx_text(raw: bytes) -> str:
    import io

    import openpyxl  # 只解析表格时拉起

    book = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    lines = []
    try:
        for sheet in book.worksheets:
            lines.append(f"# {sheet.title}")
            for row in sheet.iter_rows(values_only=True):
                cells = ["" if c is None else str(c) for c in row]
                if any(c.strip() for c in cells):
                    lines.append(" | ".join(cells))
    finally:
        book.close()
    return "\n".join(lines)


def _pptx_text(raw: bytes) -> str:
    import io

    from pptx import Presentation  # 可选依赖（OPTIONAL_PARSERS）

    deck = Presentation(io.BytesIO(raw))
    lines = []
    for index, slide in enumerate(deck.slides, 1):
        lines.append(f"# 第 {index} 页")
        for shape in slide.shapes:
            if getattr(shape, "has_text_frame", False) and shape.text_frame.text.strip():
                lines.append(shape.text_frame.text)
    return "\n".join(lines)


def _docx_text(raw: bytes) -> str:
    import io

    import docx  # python-docx，同样只在真用时导入

    document = docx.Document(io.BytesIO(raw))
    parts = [p.text for p in document.paragraphs if p.text and p.text.strip()]
    for table in document.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells]
            if any(cells):
                parts.append(" | ".join(cells))
    return "\n".join(parts)


def extract_text(file_name: str, raw: bytes) -> str:
    """把一份上传文件的字节抽成纯文本。

    - 扩展名不在 :data:`SUPPORTED_MATERIAL_EXTENSIONS` 里 → ``ValueError``（带支持清单）
    - 纯文本类解码失败 → ``ValueError``（说明试过哪些编码）
    - pdf/docx 抽不出任何文字（扫描件）→ ``ValueError``，别落库一条空素材
    """
    ext = ext_of(file_name)
    if ext not in SUPPORTED_MATERIAL_EXTENSIONS:
        raise ValueError(
            f"暂不支持的格式：{ext or '（无扩展名）'}；"
            f"当前支持 {'/'.join(e.lstrip('.') for e in SUPPORTED_MATERIAL_EXTENSIONS)}"
        )
    if ext in TEXT_EXTENSIONS:
        text = decode_text(raw)
        if text is None:
            raise ValueError(
                "这个文件不是文本编码（试过 " + "/".join(TEXT_ENCODINGS) + "）"
            )
        return text

    try:
        if ext == ".pdf":
            text = _pdf_text(raw)
        elif ext == ".docx":
            text = _docx_text(raw)
        elif ext == ".xlsx":
            text = _xlsx_text(raw)
        else:  # .pptx（只在装了 python-pptx 时才会宣称支持）
            text = _pptx_text(raw)
    except ValueError:
        raise
    except Exception as exc:  # noqa: BLE001 —— 坏文件是用户输入，不是服务端故障
        # 解析器抛什么（pdfplumber 的 PDFSyntaxError、docx 的 BadZipFile…）都收成 400：
        # 用户传了个坏文件，不该看到 500。
        raise ValueError(f"{ext} 解析失败：{exc}")
    if not text.strip():
        raise ValueError(
            "这个文件里没有抽到文字（扫描件/纯图片？）—— 素材需要可读的文本"
        )
    return text
