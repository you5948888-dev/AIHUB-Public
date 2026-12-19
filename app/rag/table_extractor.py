# table_extractor.py
# 专门处理 PDF 中合并单元格表格的提取器
# 核心依赖：pdfplumber（精确的 PDF 表格解析库）
# pip install pdfplumber

import re
from pathlib import Path

import pdfplumber
from langchain_core.documents import Document


def fill_merged_cells(table: list[list]) -> list[list]:
    """
        填充合并单元格（向下填充 None 值）。
    单
        PDF 表格中，合并元格的后续行在解析时显示为 None。
        例如：
          ["通识教育", "通识必修课", "952", "54"]
          [None,       "通识选修课", "160", "10"]   ← None 应填充为 "通识教育"

        此函数将每列中的 None 替换为该列上方最近的非 None 值。
    """
    if not table:
        return table

    # 转置处理：逐列填充
    num_cols = max(len(row) for row in table)

    # 先统一行长度
    padded = [row + [None] * (num_cols - len(row)) for row in table]

    # 逐列向下填充 None
    for col_idx in range(num_cols):
        last_val = None
        for row_idx in range(len(padded)):
            cell = padded[row_idx][col_idx]
            if cell is not None and str(cell).strip():
                last_val = str(cell).strip()
                padded[row_idx][col_idx] = last_val
            elif last_val is not None:
                padded[row_idx][col_idx] = last_val
            else:
                padded[row_idx][col_idx] = ""

    return padded


def clean_cell(text) -> str:
    """清洗单元格文本：去除多余空格、换行，保留有意义内容。"""

    if text is None:
        return ""
    text = str(text).strip()
    # 去除 OCR 产生的字符间空格（如 "学 分" → "学分"）
    text = re.sub(r"(?<=[一-鿿])s+(?=[一-鿿])", "", text)
    # 合并多余空白
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def table_to_structured_text(
    table: list[list],
    table_title: str = "",
    college: str = "",
    major: str = "",
) -> str:
    """
    将表格（二维列表）转换为结构化自然语言文本，便于语义检索。

    输出格式示例：
    【信息工程学院-人工智能专业】最低毕业学分要求：
    - 通识教育 | 通识必修课 | 学时952 | 学分54 | 占比31.58%
    - 通识教育 | 通识选修课 | 学时160 | 学分10 | 占比5.85%
    ...
    """
    if not table or len(table) < 2:
        return ""

    # 第一行为表头
    headers = [clean_cell(h) for h in table[0]]

    # 填充合并单元格后处理数据行
    filled = fill_merged_cells(table[1:])

    lines = []
    prefix = f"【{college}-{major}】" if college and major else ""
    title_line = f"{prefix}{table_title}：" if table_title else f"{prefix}表格数据："
    lines.append(title_line)

    for row in filled:
        cells = [clean_cell(c) for c in row]
        # 过滤全空行
        if not any(cells):
            continue

        parts = []
        for h, c in zip(headers, cells):
            if c:  # 只包含有值的列
                # 将“表头: 单元格值”拼成自然语言，向量检索比原始二维表更容易命中。
                if h:
                    parts.append(f"{h}：{c}")
                else:
                    parts.append(c)

        if parts:
            lines.append("- " + " | ".join(parts))

    return "\n".join(lines)


def extract_text_near_table(page, table_bbox, chars_above=80) -> str:
    """提取表格上方的文字作为表格标题。"""

    x0, top, x1, bottom = table_bbox

    # 向上扩展搜索区域
    search_top = max(0, top - chars_above)
    search_bbox = (x0 - 50, search_top, x1 + 50, top)

    try:
        crop = page.within_bbox(search_bbox)
        text = crop.extract_text() or ""
        # 取最后一行非空内容作为标题
        lines = [l.strip() for l in text.split("\n") if l.strip()]
        return lines[-1] if lines else ""
    except Exception:
        return ""


def load_pdf_with_tables(
    file_path: str,
    college: str = "",
    major: str = "",
    source_file: str = "",
) -> list[Document]:
    """
    使用 pdfplumber 加载 PDF，分别提取：
    1. 普通文本块 → 直接作为 Document
    2. 表格 → 转换为结构化文本 Document

    返回 Document 列表，metadata 包含 college/major/source_file/doc_type
    """
    documents = []

    # pdfplumber 的表格提取设置（针对中文 PDF 优化）
    table_settings = {
        "vertical_strategy": "lines",  # 使用实际表格线检测列
        "horizontal_strategy": "lines",  # 使用实际表格线检测行
        "snap_tolerance": 5,  # 容差 5px，处理轻微偏移
        "join_tolerance": 3,
        "edge_min_length": 10,
        "min_words_vertical": 1,
        "min_words_horizontal": 1,
    }

    base_metadata = {
        "college": college,
        "major": major,
        "source_file": source_file or Path(file_path).name,
    }

    with pdfplumber.open(file_path) as pdf:
        for page_num, page in enumerate(pdf.pages, start=1):
            page_meta = {**base_metadata, "page": page_num}
            # page_meta 会跟随每个片段入库，后续前端才能显示“第几页”。

            # 1. 提取该页所有表格
            tables = page.find_tables(table_settings)
            table_bboxes = []

            for table_obj in tables:
                bbox = table_obj.bbox  # (x0, top, x1, bottom)
                table_bboxes.append(bbox)

                # 提取表格数据
                table_data = table_obj.extract()
                if not table_data:
                    continue

                # 获取表格标题（上方文本）
                title = extract_text_near_table(page, bbox)

                # 转为结构化文本
                structured_text = table_to_structured_text(
                    table_data,
                    table_title=title,
                    college=college,
                    major=major,
                )

                if structured_text and len(structured_text) > 20:
                    # 表格片段设置 doc_type=table，后续 field_boost 会对学分/学时问题额外加权。
                    documents.append(
                        Document(
                            page_content=structured_text,
                            metadata={
                                **page_meta,
                                "doc_type": "table",
                                "table_title": title,
                            },
                        )
                    )

            # 2. 提取表格以外的普通文本
            # 裁剪掉表格区域，只留普通文本
            if table_bboxes:
                # 将表格区域遮住后提取文本
                remaining = page
                try:
                    # 当前版本保留整页文本作为补充证据，表格内容则由上面的结构化表格负责精确命中。
                    text = (
                        page.extract_text(
                            x_tolerance=3,
                            y_tolerance=3,
                        )
                        or ""
                    )
                    # 过滤掉已在表格中提取的内容（简单方法：按行过滤）
                    # 更精确的做法：用 page.filter() 去除表格行坐标
                    if text.strip():
                        documents.append(
                            Document(
                                page_content=text.strip(),
                                metadata={
                                    **page_meta,
                                    "doc_type": "text",
                                },
                            )
                        )
                except Exception as e:
                    print(f"  [警告] 第{page_num}页文本提取失败: {e}")
            else:
                # 无表格，直接提取全页文本
                text = page.extract_text() or ""
                if text.strip():
                    documents.append(Document(page_content=text.strip(), metadata={**page_meta, "doc_type": "text"}))

    return documents
