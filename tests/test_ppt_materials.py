"""PPT 素材的文本抽取（第 249 轮）。

两件事必须钉住：

1. **轻量模块不许拖进重依赖**：`app/core/text_extract.py` 的存在理由就是
   「抽文本不需要 torch」。一旦有人为图方便把 `torch` / `langchain` 搬进来，
   它就退化回 `app/rag/indexing.py`，拆分白做 —— 用 AST 检查，不看注释。
2. **清单只有一份**：接口校验、解析分支、前端 accept 都派生自同一处。
"""

import ast
import io
from pathlib import Path

import pytest

from app.core.text_extract import (
    SUPPORTED_MATERIAL_EXTENSIONS,
    TEXT_EXTENSIONS,
    decode_text,
    ext_of,
    extract_text,
)

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "app" / "core" / "text_extract.py"


class TestNoHeavyImports:
    """拆分的意义全在这条上。"""

    FORBIDDEN = ("torch", "langchain", "langchain_core", "langchain_community",
                 "chromadb", "sentence_transformers")

    def test_module_never_imports_models_or_vectorstores(self):
        tree = ast.parse(MODULE.read_text(encoding="utf-8"))
        found = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                found += [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                found.append(node.module)
        bad = [m for m in found if any(m == f or m.startswith(f + ".") for f in self.FORBIDDEN)]
        assert not bad, f"轻量模块里出现了重依赖：{bad}（会让上传接口重新背上 30 秒冷启动）"

    def test_pdf_and_docx_are_imported_lazily(self):
        """pdfplumber / docx 只能出现在函数体内的 import（模块顶层不能拉起）。"""
        tree = ast.parse(MODULE.read_text(encoding="utf-8"))
        top = []
        for node in tree.body:
            if isinstance(node, ast.Import):
                top += [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                top.append(node.module)
        assert "pdfplumber" not in top and "docx" not in top, (
            "解析器被提到模块顶层了：只想抽个 txt 的场景也会背上它"
        )


#: 一份最小可用 PDF（一页、一行英文），只为了证明 .pdf 分支真的调了 pdfplumber。
#: 造它不需要 reportlab（本机没装），pdfplumber 能直接读。
MIN_PDF = b"""%PDF-1.4
1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj
2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj
3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 300 200]/Resources<</Font<</F1 4 0 R>>>>/Contents 5 0 R>>endobj
4 0 obj<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>endobj
5 0 obj<</Length 62>>stream
BT /F1 18 Tf 30 120 Td (Quarterly revenue up 18 percent) Tj ET
endstream
endobj
trailer<</Root 1 0 R>>
"""


class TestPdfAndApi:
    def test_pdf_branch_really_parses(self):
        text = extract_text("probe.pdf", MIN_PDF)
        assert "Quarterly revenue" in text, f"pdf 没抽到文字：{text[:60]!r}"



class TestExtract:
    def test_text_family_decodes(self):
        assert extract_text("a.txt", "中文".encode("utf-8")) == "中文"
        assert extract_text("a.md", "说明".encode("utf-8")) == "说明"
        assert extract_text("a.csv", "a,b\n1,2".encode("utf-8")) == "a,b\n1,2"

    def test_gb18030_fallback(self):
        assert extract_text("a.txt", "中文".encode("gb18030")) == "中文"
        assert decode_text(b"\xff\xfe\x00\x00bad") is None

    def test_docx_text(self):
        import docx

        doc = docx.Document()
        doc.add_paragraph("第一段")
        doc.add_paragraph("第二段")
        buf = io.BytesIO()
        doc.save(buf)
        text = extract_text("a.docx", buf.getvalue())
        assert "第一段" in text and "第二段" in text

    def test_unsupported_format_is_rejected_with_the_list(self):
        with pytest.raises(ValueError) as ei:
            extract_text("a.zip", b"PK\x03\x04")
        assert "暂不支持" in str(ei.value)
        assert "pdf" in str(ei.value), "拒绝时要把支持清单说出来"

    def test_corrupt_pdf_is_a_value_error_not_a_crash(self):
        with pytest.raises(ValueError):
            extract_text("a.pdf", b"%PDF-1.4 not really a pdf")


    def test_xlsx_text(self):
        """xlsx 走 openpyxl：表名 + 逐行「单元格 | 单元格」。"""
        import openpyxl

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "营收"
        ws.append(["季度", "营收"])
        ws.append(["2026Q1", 1234])
        buf = io.BytesIO()
        wb.save(buf)
        text = extract_text("a.xlsx", buf.getvalue())
        assert "# 营收" in text, f"没带表名：{text!r}"
        assert "2026Q1 | 1234" in text, f"行没拼好：{text!r}"

    def test_pptx_text(self):
        """pptx 走 python-pptx：逐页取文本框。"""
        from pptx import Presentation

        deck = Presentation()
        slide = deck.slides.add_slide(deck.slide_layouts[5])
        slide.shapes.title.text = "季度汇报"
        buf = io.BytesIO()
        deck.save(buf)
        text = extract_text("a.pptx", buf.getvalue())
        assert "第 1 页" in text, f"没带页码标记：{text!r}"
        assert "季度汇报" in text, f"没取到标题：{text!r}"

    def test_pptx_is_claimed_only_when_the_library_exists(self):
        """python-pptx 没进 requirements：本机不该宣称支持 pptx。

        宣称了却解析不了 = 「界面允许、后端拒绝」，正是 supported_formats 那边立过的规矩。
        """
        import importlib.util

        has = importlib.util.find_spec("pptx") is not None
        assert (".pptx" in SUPPORTED_MATERIAL_EXTENSIONS) is has, (
            "pptx 的宣称与 python-pptx 是否安装不一致（清单不能多宣称）"
        )

    def test_ext_of(self):
        assert ext_of("A.PDF") == ".pdf"
        assert ext_of("noext") == ""
        assert ext_of("a.b.txt") == ".txt"

    def test_supported_list_is_the_single_source(self):
        assert SUPPORTED_MATERIAL_EXTENSIONS[: len(TEXT_EXTENSIONS)] == TEXT_EXTENSIONS
        assert ".pdf" in SUPPORTED_MATERIAL_EXTENSIONS
        assert ".docx" in SUPPORTED_MATERIAL_EXTENSIONS
        # 前端 accept 与接口校验同源：accept 里出现的每个扩展名都必须被后端接受
        index = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
        accept_line = [
            line for line in index.splitlines() if 'accept=".txt' in line
        ]
        assert accept_line, "找不到上传控件的 accept"
        accept = accept_line[0].split('accept="')[1].split('"')[0].split(",")
        missing = [e for e in accept if e not in SUPPORTED_MATERIAL_EXTENSIONS]
        assert not missing, f"前端允许但后端不收：{missing}"
