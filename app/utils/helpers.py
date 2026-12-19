"""工具函数库。

第 116 轮 W31 删掉了 **15 个**「有实现、没人调」的函数：generate_id、truncate_text、
extract_numbers、normalize_query、hash_text、safe_json_loads、format_datetime、
parse_datetime、merge_dicts、is_valid_email、is_valid_phone、calculate_similarity、
batch_process、clean_text、flatten_dict。判据是符号级尺子
``scripts/check_unwired_symbols.py``：它们在 ``app/``、``templates/``、``config/`` 里
**一个消费者都没有**，而每一项「真正在用的那一份」都在别处 —— 缓存 key 走 ``core/cache``、
配置合并走 ``deepmerge``、字段校验走 ``models`` 的 Pydantic、相似度在 ``evaluation`` 里
有真实现、截断在 ``templates/`` 的 slice 里做。
最后两个是立尺过程中现量的两种**假绿**：``clean_text`` 只是撞上了
``app/rag/indexing.py`` 里**另一个同名函数**；``flatten_dict`` 只调用自己 —— 递归不算消费者。
留在这里的四个都有实测消费点。
"""

import re
from datetime import datetime, timezone
from typing import List
from urllib.parse import quote


def content_disposition_attachment(filename: str, *, fallback: str = "download") -> str:
    """构造「以附件下载」的 ``Content-Disposition`` 头（兼容中文文件名）。

    中文名直接写进 ``filename=`` 会被部分浏览器按 latin-1 解码成乱码，
    因此按 RFC 5987 同时给出两个参数：老浏览器读 ``filename``（ASCII 回退名），
    现代浏览器优先读 ``filename*=UTF-8''<百分号编码>``。

    Args:
        filename: 期望的文件名（可含中文）
        fallback: ASCII 回退名（当 ``filename`` 里几乎没有 ASCII 字符时使用）
    """
    name = (filename or "").strip() or fallback
    # 纯中文名剥掉非 ASCII 后会变成空串或只剩 ".html" 这种「隐藏文件名」，
    # 所以按「主干 + 扩展名」分别处理，主干空了就用 fallback 顶替。
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    ascii_stem = stem.encode("ascii", "ignore").decode()
    # 引号与换行会破坏头部语法
    ascii_stem = re.sub(r'["\r\n]', "", ascii_stem).strip() or fallback
    safe_ascii = re.sub(r'["\r\n]', "", ext)
    safe_ascii = f"{ascii_stem}.{safe_ascii}" if safe_ascii else ascii_stem
    return f"attachment; filename=\"{safe_ascii}\"; filename*=UTF-8''{quote(name)}"


def utc_now() -> datetime:
    """返回当前 UTC 时间（naive，与既有 SQLite DateTime 存储兼容）。

    `datetime.utcnow()` 已在 Python 3.12 弃用；统一使用该函数替代，
    避免 aware/naive 混用导致的比较异常。
    """
    return datetime.now(timezone.utc).replace(tzinfo=None)


def extract_keywords(text: str, min_length: int = 2, max_length: int = 4) -> List[str]:
    """提取关键词。

    Args:
        text: 文本
        min_length: 最小词长
        max_length: 最大词长

    Returns:
        关键词列表
    """
    pattern = f"[\u4e00-\u9fff]{{{min_length},{max_length}}}"
    return re.findall(pattern, text)


_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")


def chinese_ngrams(text: str, n: int = 2) -> List[str]:
    """提取中文 n-gram 词项。

    中文没有天然的空格分词，检索/关键词匹配采用 n-gram 切分。
    仅对每段「连续汉字」做 n-gram，跨边界（数字、英文、标点）不切分，
    因此「最低160学分」会得到「最低」「学分」两段各自的 n-gram。

    与 extract_keywords 的区别：extract_keywords 用贪婪区间匹配整段汉字，
    会把「人工智能专业」整体当作一个关键词，无法用于关键词覆盖率计算；
    本函数返回真正的逐字滑动 n-gram。

    Args:
        text: 输入文本
        n: n-gram 长度，默认 2（二元语法）

    Returns:
        n-gram 词项列表，例如 chinese_ngrams("人工智能专业") -> ["人工","工智","智能","能专","专业"]
    """
    grams: List[str] = []
    for run in _CJK_RE.findall(text):
        for i in range(len(run) - n + 1):
            grams.append(run[i : i + n])
    return grams


