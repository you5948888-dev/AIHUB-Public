"""工具函数库测试。

第 116 轮 W31 删掉了 15 个零消费函数，本文件随之只留有消费者的那四个；
``content_disposition_attachment`` 的界面口径由 ``tests/test_ppt_api.py`` 的下载头断言覆盖。
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from app.utils.helpers import chinese_ngrams, extract_keywords, utc_now


class TestExtractKeywords:
    def test_basic(self):
        words = extract_keywords("人工智能专业")
        assert len(words) >= 1

    def test_mixed_text(self):
        words = extract_keywords("深度学习是机器学习的一部分")
        assert "深度学习" in words

    def test_no_chinese(self):
        assert extract_keywords("abc 123") == []


class TestChineseNgrams:
    def test_bigram(self):
        assert chinese_ngrams("人工智能") == ["人工", "工智", "智能"]

    def test_trigram(self):
        assert chinese_ngrams("人工智能专业", n=3) == ["人工智", "工智能", "智能专", "能专业"]

    def test_run_boundaries(self):
        # 跨数字/标点不切分，仅对连续汉字段做 n-gram
        result = chinese_ngrams("最低160学分")
        assert "最低" in result
        assert "学分" in result

    def test_empty(self):
        assert chinese_ngrams("") == []
        assert chinese_ngrams("123") == []


class TestUtcNow:
    def test_returns_naive_utc_not_local(self):
        """naive 是刻意的（库里存 SQLite DateTime，aware/naive 混用会比不过），但**值必须是 UTC**。

        参照不能写成 ``datetime.now()``：本机偏移非零时它恒红，
        而在 UTC 机器上「返回本地时间」的实现又能侥幸通过——两头都不是判据。
        """
        from datetime import datetime, timezone

        now = utc_now()
        offset = datetime.now().astimezone().utcoffset()

        assert now.tzinfo is None
        reference = datetime.now(timezone.utc).replace(tzinfo=None)
        assert abs((reference - now).total_seconds()) < 60
        if offset and offset.total_seconds():
            assert abs((datetime.now() - now).total_seconds()) > 3600


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
