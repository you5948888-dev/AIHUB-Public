"""文本判定小工具（第 210 轮）。

放在 ``utils`` 而不是某个服务里：解析侧（rag/indexing）与分析侧
（services/analysis_service）都要判语种，谁都不该反向依赖对方。
"""


def detect_language(text: str) -> str:
    """按正文判定语种：CJK 占比够高算中文，否则看拉丁字母，都判不出返回空串。

    返回 ``zh`` / ``en`` / ``other`` / ``""``。**判不出来就返回空**，
    调用方显示「—」，不要猜一个语种填上去。
    """
    if not text:
        return ""
    cjk = 0
    latin = 0
    for ch in text:
        o = ord(ch)
        if 0x4E00 <= o <= 0x9FFF or 0x3400 <= o <= 0x4DBF:
            cjk += 1
        elif ("a" <= ch <= "z") or ("A" <= ch <= "Z"):
            latin += 1
    total = cjk + latin
    if not total:
        return ""
    if cjk / total >= 0.15:
        return "zh"
    if latin:
        return "en"
    return "other"
