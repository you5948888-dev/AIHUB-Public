"""前端硬编码 `limit=N` 的普查守卫（第 64 轮）。

**起因**：第 63 轮修完会话列表的静默截断后，按项目规矩问一句
「同类错误出现 N 次就要问为什么有 N 次」—— 一普查，前端有 15 处硬编码 limit。

其中抓到两处**真缺陷**与一处**我自己埋的假数字**：

1. 审核页 `limit=20`，界面**一个计数都不显示** —— 有 35 条待审核时
   用户只看到 20 条，以为就这么多。
2. 文件管理页 `limit=200`，却显示「共 N 条」（N 是全量）——
   **计数与表格说的不是一回事**。
3. 工作台用 `limit=1` 数会话，而该接口当时返回裸列表 ——
   代码取的是**列表长度**，于是「会话数」恒为 1。这是第 55 轮我自己埋的，
   第 64 轮普查才抓到。

**判据（本表每一行都要能回答）**：*用户在界面上能不能看出「这里只显示了前 N 条」？*
答不上来的，要么补披露文案，要么把数字挪进命名常量并在界面说明。
"""

from __future__ import annotations

import io
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
INDEX = ROOT / "templates" / "index.html"

#: 每一处硬编码 limit 的分类。
#: key = (接口路径, limit 值)，value = 理由。
#:
#: 分类只有三种，**没有第四种**：
#:   DISCLOSED  —— 界面已如实说明「只显示前 N 条 / 最多 N 条」
#:   COMPLETE   —— 接口返回 total 且界面用的是 total（不是本页条数）
#:   SAMPLED    —— 语义上就是「最近 N 条」的取样，界面文案已体现
LIMIT_SITES: dict[tuple[str, int], tuple[str, str]] = {
    ("/api/knowledge-base/documents", 1): ("COMPLETE", "工作台概览：读 data.total 计数"),
    ("/api/knowledge-base/documents", 8): ("SAMPLED", "工作台最近活动：文案写明「最多 8 条」"),
    ("/api/knowledge-base/documents", 500): ("DISCLOSED", "知识库文档列表：报「共 N 篇」并带筛选"),
    ("/api/knowledge-base/tasks", 20): ("DISCLOSED", "入库任务卡：被截断时报「只显示最近 N 条任务（共 M 条）」"),
    ("/api/conversations", 1): ("COMPLETE", "工作台概览：读 meta.total 计数"),
    ("/api/conversations", 8): ("SAMPLED", "工作台最近活动：文案写明「最多 8 条」"),
    ("/api/conversations", 100): ("DISCLOSED", "会话管理页：报「共 N 条 · 只列出前 M 条」"),
    ("/api/content/records", 1): ("COMPLETE", "工作台概览：读 data.total 计数"),
    ("/api/content/records", 8): ("SAMPLED", "工作台最近活动：文案写明「最多 8 条」"),
    ("/api/knowledge-base/index-questions", 1): ("COMPLETE", "工作台概览：读 data.total 计数"),
    # 第 195 轮：推荐列表随「问题反馈」页改版一起撤掉，这条登记同步删除
    # （`test_no_stale_registrations` 会抓「表里还有、源码里没有」）。
    # 第 808 轮：「反馈记录」改读问题反馈表（问题/用户/状态/创建时间），页面用 total 报「共 N 条」
    ("/api/feedbacks/issues", 100): ("COMPLETE", "反馈记录：读 data.total 报「共 N 条」，并可按住状态筛选"),
    ("/api/enterprise/audit/logs", 100): ("DISCLOSED", "审计日志：带筛选与条数说明"),
    ("/api/ppt/materials", 50): ("SAMPLED", "PPT 生成页的素材选择器：只用于挑一条素材，取最近 50 个"),
    ("/api/enterprise/billing/usage", 50): ("SAMPLED", "用量明细：语义即「最近若干条」"),
}
#: 注意：`/api/ppt/list`（演示文稿列表）与 `/api/conversations?limit=50`（对话页侧栏）
#: **不在这张表里** —— 它们已改成命名常量（`PP_LIST_LIMIT` / `SIDEBAR_CONV_LIMIT`）
#: 并在界面如实说明，由 `TestNamedLimitsAreDisclosed` 那一组守。
#: 本表只登记「字面量数字」；命名常量由
#: `TestNamedLimitsAreDisclosed` 那一组守。

#: 必须真的出现在源码里的披露文案（防止「登记了理由但界面没写」）。
DISCLOSURE_TEXT = [
    "只列出前",          # 会话管理页 / 文件管理页
    "已达单次上限",      # 审核页
    "可能还有更多",      # 审核页
    "只列出最近",        # 对话页侧栏（第 65 轮补）
    "只显示最近",        # 入库任务卡（第 149 轮）
]


def scan_limit_sites() -> dict[tuple[str, int], int]:
    """扫描 `get('...limit=N...')` 形式的硬编码 limit。"""
    src = io.open(INDEX, encoding="utf-8").read()
    found: dict[tuple[str, int], int] = {}
    for m in re.finditer(r"get\(\s*[`']([^`']*?limit=(\d+)[^`']*)", src):
        path, n = m.group(1).split("?")[0], int(m.group(2))
        found[(path, n)] = found.get((path, n), 0) + 1
    return found


class TestEveryHardcodedLimitIsClassified:
    def test_scan_finds_the_sites(self):
        sites = scan_limit_sites()
        assert len(sites) >= 10, f"只扫到 {len(sites)} 处，尺子可能瞎了"

    def test_every_site_is_registered(self):
        sites = scan_limit_sites()
        unknown = sorted(k for k in sites if k not in LIMIT_SITES)
        assert not unknown, (
            "这些硬编码 limit 没有分类：\n  "
            + "\n  ".join(f"{p}?limit={n}" for p, n in unknown)
            + "\n判据：用户在界面上能不能看出「这里只显示了前 N 条」？"
            "\n答不上来就补披露文案，或把它挪进命名常量并在界面说明。"
        )

    def test_no_stale_registrations(self):
        """登记了但源码里已经没有的站点也要报出来（表会烂）。"""
        sites = scan_limit_sites()
        stale = sorted(k for k in LIMIT_SITES if k not in sites)
        assert not stale, f"表里这些站点已不存在，请删掉：{stale}"

    def test_disclosed_sites_really_disclose(self):
        """登记成 DISCLOSED 的，披露文案必须真的在源码里。"""
        disclosed = [k for k, (kind, _) in LIMIT_SITES.items() if kind == "DISCLOSED"]
        assert disclosed, "一条 DISCLOSED 都没有 —— 分类表退化了"
        src = io.open(INDEX, encoding="utf-8").read()
        for text in DISCLOSURE_TEXT:
            assert text in src, f"披露文案「{text}」不在源码里（登记了理由却没写）"

    def test_categories_are_from_the_closed_set(self):
        for key, (kind, why) in LIMIT_SITES.items():
            assert kind in ("DISCLOSED", "COMPLETE", "SAMPLED"), f"{key} 的分类不合法：{kind}"
            assert len(why) >= 6, f"{key} 的理由太短，等于没写"


class TestTheWorkbenchCountsAreReal:
    """工作台概览的四项计数必须是**真数字**（第 64 轮修的那个假 1）。"""

    def test_count_helper_prefers_meta_total(self):
        src = io.open(INDEX, encoding="utf-8").read()
        i = src.find("window.hmLoad=async()=>{")
        seg = src[i : i + 2000]
        assert "raw.meta.total" in seg, "计数没有优先读 meta.total"

    def test_bare_list_is_not_counted_by_length(self):
        """裸列表**没有**总数信息 —— 它的长度在 limit=1 时恒为 1。

        第 55 轮的写法是 `if(Array.isArray(v))return v.length`，
        于是「会话数」永远是 1（看起来完全正常的一个数字）。
        """
        src = io.open(INDEX, encoding="utf-8").read()
        i = src.find("window.hmLoad=async()=>{")
        seg = src[i : i + 2000]
        assert "if(Array.isArray(v))return null" in seg, (
            "裸列表仍按长度当总数 —— limit=1 时恒为 1（假数字）"
        )
        assert "if(Array.isArray(v))return v.length" not in seg

    def test_workbench_uses_limit_one_for_counting(self):
        """计数用 limit=1 是对的（只要读 total）—— 别改成拉全量。"""
        src = io.open(INDEX, encoding="utf-8").read()
        i = src.find("window.hmLoad=async()=>{")
        seg = src[i : i + 2000]
        assert "limit=1" in seg, "计数没有用 limit=1（会白拉一堆数据）"


class TestTruncationIsDisclosedWhereItMatters:
    def test_review_page_states_its_cap(self):
        src = io.open(INDEX, encoding="utf-8").read()
        assert "REVIEW_LIMIT" in src, "审核页的条数上限没有命名常量"
        assert "已达单次上限" in src, "审核页没有说明「已达单次上限」"
        assert "reviewMeta" in src, "审核页没有计数位"

    def test_file_manage_page_separates_total_from_listed(self):
        src = io.open(INDEX, encoding="utf-8").read()
        assert "FM_LIMIT" in src, "文件管理页的上限没有命名常量"
        i = src.find("async function fmLoad(){")
        seg = src[i : i + 1400]
        assert "只列出前" in seg, "文件管理页只报总数，用户以为表格里就是全部"
        assert "总数读取失败" in seg, "总数读不出来时没有明说"


#: 命名常量「真的进了 URL」的写法。每一条都是本仓里真实存在的一种：
#:   `'...?limit='+NAME`   字符串拼接
#:   `` `...?limit=${NAME}` `` 模板串
#:   `new URLSearchParams({limit:String(NAME)})`  —— 第 64 轮起文件管理页就是这种
#: 加新写法必须同时加到这里，否则尺子会把「用了」读成「没用」。
URL_LIMIT_FORMS = (
    "limit='+{n}",
    "limit='+ {n}",
    "limit=${{{n}}}",
    "limit:String({n})",
)


def url_uses_limit(src: str, name: str) -> bool:
    return any(form.format(n=name) in src for form in URL_LIMIT_FORMS)


class TestNamedLimitsAreDisclosed:
    """命名常量形式的条数上限（扫描器看不到数字，所以要单独守）。

    第 65 轮起因：第 64 轮我把对话页侧栏的 `limit=50` 登记成
    「SAMPLED（语义即最近若干条）」，可**界面其实一个字都没写** ——
    侧栏就是一份会话列表，用户看不出它只列了最近 50 个。
    **登记的理由本身也要能被检验**：光写理由不算披露。
    """

    def test_sidebar_discloses_its_cap_and_gives_an_entry(self):
        src = io.open(INDEX, encoding="utf-8").read()
        i = src.find("async function loadConvs(){")
        assert i > 0, "找不到 loadConvs"
        seg = src[i : i + 2000]
        assert "SIDEBAR_CONV_LIMIT" in src, "侧栏上限没有命名常量"
        assert "只列出最近" in seg, "侧栏被截断时没有如实说明"
        assert "查看全部" in seg, "侧栏截断时没给入口（只显示不给路 = 死路，§8 D1/D2）"
        assert "meta" in seg, "侧栏没有读总数，无法判断是否被截断"

    def test_all_named_limits_exist(self):
        """命名常量都要在、并且**值就是那个已经登记过的上限**。

        只查「有 `const NAME=`」会放过「常量还在但值被改动」——
        值一改，界面披露的「只列出最近 N 条」就与后端请求的条数对不上。
        """
        src = io.open(INDEX, encoding="utf-8").read()
        for name, value in (
            ("SIDEBAR_CONV_LIMIT", 50),
            ("REVIEW_LIMIT", 20),
            ("FM_LIMIT", 200),
            ("PP_LIST_LIMIT", 500),
        ):
            assert f"const {name}={value};" in src, (
                f"命名常量 {name} 的值不是登记的 {value}（被改动了？）"
            )
            assert url_uses_limit(src, name), f"{name} 定义了却没被用在 URL 里"

    def test_the_url_matcher_is_not_vacuous(self):
        """尺子自检：认得出真写法，也认得出**假的**。

        第 236 轮踩的坑：文件管理页用的是
        `new URLSearchParams({limit:String(FM_LIMIT)})`，常量明明进了 URL，
        旧判据只看三种拼接写法，于是把它报成「定义了却没被用在 URL 里」——
        **尺子瞎了**和**代码错了**报的是同一句话，必须能分开。
        """
        src = io.open(INDEX, encoding="utf-8").read()
        assert url_uses_limit(src, "FM_LIMIT"), "真实写法没被认出"
        assert url_uses_limit(
            "const qs=new URLSearchParams({limit:String(ABC_LIMIT)});", "ABC_LIMIT"
        ), "URLSearchParams 写法没被认出"
        assert url_uses_limit("get('/api/x?limit='+ABC_LIMIT)", "ABC_LIMIT")
        assert url_uses_limit("get(`/api/x?limit=${ABC_LIMIT}`)", "ABC_LIMIT")
        # 只定义一个常量、URL 里仍写死数字 —— 必须被判成「没用」
        assert not url_uses_limit("const ABC_LIMIT=20; get('/api/x?limit=20')", "ABC_LIMIT")
        assert not url_uses_limit("get('/api/x?limit=20')", "AB")


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
