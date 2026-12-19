"""参考站表头对齐的静态守卫（第 209 轮）。

这些表头是从**真实运行界面**上逐个点开读下来的（语料在
``.iteration-refinement/ref/pages/_index.json``，那是 gitignored 的临时目录），
所以这里把实测值**冻结成常量** —— 以后有人改列名/列序，这条会立刻红，
而不用等到有人打开浏览器才发现「跟参考站不一样了」。

只比**每页第一张表**：同一页里可能还有详情态/折叠区的表（知识库、模型管理都有），
拿整页所有 th 去比会得到一堆假差异。
"""

import re
from pathlib import Path

import pytest

INDEX = Path(__file__).resolve().parents[1] / "templates" / "index.html"

#: 页面 id → 参考站实测表头（顺序即列序）
EXPECTED = {
    "kb": ["知识库名称", "描述", "类型", "标签", "文档数", "字符数", "创建人", "操作"],
    "materials": ["文件名", "上传日期", "大小", "状态", "操作"],
    "contentHistory": ["标题", "最近编辑", "操作"],
    "textTemplates": ["名称", "最近编辑", "操作"],
    "agents": ["智能体名称", "智能体描述", "类型", "操作"],
    "bizManage": ["标签分类", "是否启用", "添加/编辑时间", "备注", "操作"],
    "fileManage": ["任务名称", "文件名", "创建时间", "翻译进度", "分析进度",
                   "标签进度", "解析详情", "来源", "剩余时间(单位：秒)", "操作"],
    "fileList": ["原文件名称", "原文件语种", "中文标题", "来源", "创建时间", "操作"],
    "models": ["模型名称", "任务ID", "模型状态", "GPU占用", "微调方法", "模型描述",
               "基础模型", "训练数据集", "预计剩余时长", "训练耗时", "更新时间",
               "训练进度", "操作", "克隆"],
    "qaPairs": ["问题", "来源方式", "具体来源", "答案", "状态", "问题更新时间",
                "答案更新时间", "操作"],
    "loginLog": ["访问编号", "用户名称", "地址", "所属部门", "操作系统", "浏览器", "访问时间"],
}


def _page_block(src: str, page_id: str) -> str:
    """取出 registerPage('<id>', `…`) 的模板串。"""
    m = re.search(rf"registerPage\('{page_id}',`(.*?)`,\s*(?:async\s*)?function", src, re.S)
    assert m, f"找不到页面 {page_id} 的模板串"
    return m.group(1)


def _first_thead_headers(block: str) -> list:
    """只取**第一张表**的表头，空 th（勾选列）不算列名。"""
    m = re.search(r"<thead>(.*?)</thead>", block, re.S)
    assert m, "页面里没有 <thead>"
    heads = []
    for raw in re.findall(r"<th[^>]*>(.*?)</th>", m.group(1), re.S):
        text = " ".join(re.sub(r"<[^>]+>", "", raw).split())
        if text:
            heads.append(text)
    return heads


@pytest.mark.parametrize("page_id,expected", sorted(EXPECTED.items()))
def test_table_headers_match_the_reference(page_id, expected):
    src = INDEX.read_text(encoding="utf-8")
    got = _first_thead_headers(_page_block(src, page_id))
    assert got == expected, (
        f"{page_id} 的表头与参考站实测不一致\n  参考站：{expected}\n  当前值：{got}"
    )


def test_the_expectation_table_is_not_empty():
    """守卫自己先量过：期望表空着就等于什么都没守。"""
    assert len(EXPECTED) >= 11, f"期望表只有 {len(EXPECTED)} 页，明显不全"
    total = sum(len(v) for v in EXPECTED.values())
    assert total >= 70, f"期望的列数只有 {total} 个，明显不全"


def test_empty_cells_use_the_reference_dash():
    """表格里的空单元格统一写半角 `-`，不写破折号。

    参考站语料里那 5 个抓到表格的页（文件列表 / 文件管理 / 模型管理 / 业务管理 /
    事件分析）一共 33 处空单元格，**一处破折号都没有**。我们原先各页各写 `'—'`，
    同一个「没有值」在界面上长了两种样子（R211 只把文件列表两列改成 `-`，其余没跟上）。
    现在统一走 `EMPTY` 常量；这条守住「别再往表格单元格里塞破折号」。
    """
    src = INDEX.read_text(encoding="utf-8")
    assert "const EMPTY='-';" in src, "EMPTY 常量没了——各页会退回各写各的"
    bad = [
        i
        for i, ln in enumerate(src.splitlines(), 1)
        if "<td" in ln and "'—'" in ln
    ]
    assert not bad, f"表格单元格又用破折号占位（行号按 splitlines）：{bad}"


def test_table_empty_state_follows_the_reference():
    """参考站的表格空态是「74px 的 noData 插图 + 暂无数据」，不是一行灰字。

    结构实测自文件管理页：`.el-table__empty-text > div`（margin 74px 0）里放一张
    `img width=74`（noData.jpg），下面一行 `line-height:30px` 的「暂无数据」。
    空态图是从参考站页面的同源请求里取回的（`templates/assets/noData.jpg`，6045 字节）。
    """
    src = INDEX.read_text(encoding="utf-8")
    assert "const emptyTable=" in src, "表格空态助手不见了"
    assert "/ui-assets/noData.jpg" in src, "空态插图路径没了"
    assert (INDEX.parent / "assets" / "noData.jpg").is_file(), "空态插图文件缺失"
    # 已取证的这两页，空态必须走助手 —— 别再手写一行灰字。
    # 只匹配「空态」那种写法（`='<tr><td colspan…'）；加载态走 loadingRow、失败态走 errBox 模板串，不受影响。
    for tb in ("flTb", "fmTb"):
        assert f"$('{tb}').innerHTML='<tr><td colspan" not in src, (
            f"{tb} 又手写空态行 —— 该走 emptyTable(列数)"
        )


def test_file_list_created_at_uses_dots():
    """文件列表的创建时间是**点分隔**（`2026.08.12 09:51:42`），其余各页是横杠。

    参考站实测：文件列表那一行就是 `2026.08.12 09:51:42`；
    登录日志 / 问答对 / 业务管理 / 模型管理语料里共 32 处横杠、0 处点分隔。
    这个差异是真的（不是笔误），别顺手把它并进全站的横杠格式化。
    """
    src = INDEX.read_text(encoding="utf-8")
    assert "function flFmtTime(" in src, "文件列表的时间格式化函数没了"
    assert "flFmtTime(f.created_at)" in src, "文件列表的创建时间没走 flFmtTime"
    start = src.index("function flFmtTime(")
    body = src[start : src.index("\n}", start) + 2]
    assert "`${m[1]}.${m[2]}.${m[3]}${m[4]}`" in body, "flFmtTime 不再是点分隔"
