"""语种判定的守卫（第 210 轮）。

「原文件语种」这一列要么是真判出来的，要么显示「—」。所以判定函数本身
必须能被单测：判不出就返回空串，不能硬塞一个 zh/en。
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from app.utils.text import detect_language


def test_chinese_text_is_zh():
    assert detect_language("这是一份中文合同，甲方与乙方约定交付日期。") == "zh"


def test_english_text_is_en():
    assert detect_language("This is a service agreement between two parties.") == "en"


def test_mixed_document_with_enough_cjk_is_zh():
    # 中英混排的技术文档：中文占比不高但仍是中文正文
    text = "FastAPI 是一个现代 Web 框架，性能很好，支持异步处理与自动文档生成。"
    assert detect_language(text) == "zh"


def test_numbers_only_cannot_be_judged():
    assert detect_language("123 456 789 0.5%") == "", "判不出来就该是空，不是 other"
    assert detect_language("") == ""


def test_no_letters_at_all_is_empty():
    assert detect_language("—— ··· ！？") == ""
