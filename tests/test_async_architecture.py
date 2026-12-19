"""异步架构守卫（第 68 轮）。

**起因是一个无效的 try/catch。** `showPage` 里原本写的是：

    try{p.init&&p.init();}
    catch(e){console.error(`[showPage] 页面「${id}」初始化失败:`,e);}

而 41 个页面的 `init` **全是 `async function`** —— 同步 try/catch
**抓不到异步拒绝**。后果：页面初始化一失败就变成 unhandled rejection，
页面永远停在「加载中…」，控制台里也没有那条带页面 id 的报错。
用户看到的和「正在加载」一模一样。

本组守卫钉住四件事：

1. **异步初始化必须被 await 并被捕获**（不是裸的同步 try/catch）；
2. **失败要落到界面上**：页面顶部给一个带重试按钮的失败态，
   重试要能真的重跑初始化（`inited` 复位）；
3. **竞态防护存在**：页面令牌 + `afIsCurrentPage`，
   并且共享缓存（知识库文档）真的用了它；
4. **并行化过的函数不许退回串行**（5 处独立读请求）。
"""

from __future__ import annotations

import io
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
INDEX = ROOT / "templates" / "index.html"


def _src() -> str:
    return io.open(INDEX, encoding="utf-8").read()


def _strip_comments(s: str) -> str:
    """去掉 JS 注释。

    **断言前必须去注释**：本轮的修复注释里就原样引用了旧写法
    （「原写法是： try{p.init&&p.init();}」），不去注释的话，
    「旧写法已经不存在」这条断言会被自己的说明文字判负 ——
    第 39 轮 `check_static_guard_teeth.py` 的同一个坑，本文件第三次踩。
    """
    s = re.sub(r"/\*.*?\*/", "", s, flags=re.S)
    s = re.sub(r"//[^\n]*", "", s)
    return s


def _func(name: str, src: str | None = None) -> str:
    """取出一个函数的源码片段。

    **按花括号配对截取，不要用固定长度的窗口**：固定窗口会溢出到
    下一个函数里，把别人的 `await get(...)` 算到自己头上
    （本轮实测：wfInit 因此多报了 3 处，meLoadDatasets / usLoad 各多报 1 处）。
    """
    s = src if src is not None else _src()
    for pat in (rf"^async function {name}\(", rf"^function {name}\(", rf"^window\.{name}=async"):
        m = re.search(pat, s, re.M)
        if not m:
            continue
        start = m.start()
        i = s.find("{", m.end())
        if i < 0:
            continue
        depth = 0
        for j in range(i, len(s)):
            if s[j] == "{":
                depth += 1
            elif s[j] == "}":
                depth -= 1
                if depth == 0:
                    return s[start : j + 1]
        return s[start:]
    raise AssertionError(f"找不到函数 {name}")


class TestAsyncInitIsAwaitedAndCaught:
    def test_show_page_awaits_the_runner(self):
        body = _func("showPage")
        assert "await afRunPageInit(" in body, (
            "showPage 没有等待页面初始化 —— 失败会变成 unhandled rejection"
        )

    def test_the_old_sync_try_catch_is_gone(self):
        """**核心判据**：不许回到「同步 try 包 async init」那种写法。

        那种写法看着像做了错误处理，实际对 async init **完全无效**。
        """
        src = _strip_comments(_src())
        assert "try{p.init&&p.init();}" not in src, (
            "又出现了裸的同步 try/catch 包 async init —— 它抓不到异步拒绝"
        )
        body = _strip_comments(_func("afRunPageInit"))
        assert "await p.init()" in body, "初始化没有被 await"
        assert "await p.refresh()" in body, "刷新没有被 await"

    def test_failure_is_logged_with_the_page_id(self):
        body = _func("afRunPageInit")
        assert "console.error(" in body, "失败没有落到控制台"
        assert "${id}" in body, "错误日志里没有页面 id（排查时不知道是哪个页面炸的）"

    def test_runner_is_awaited_for_refresh_too(self):
        body = _func("showPage")
        assert "p.refresh" in body and "afRunPageInit(id,p,token,true)" in body, (
            "刷新路径没有走同一个（会捕获错误的）执行器"
        )


class TestFailureIsVisibleAndRetryable:
    def test_failed_init_renders_an_error_box(self):
        body = _func("afPageInitFailed")
        assert "errBox(" in body, "失败没有渲染成错误框（§5.1：失败不许伪装成成功）"
        assert "af-init-fail" in body, "没有失败横幅的容器类名"

    def test_retry_resets_inited_so_init_reruns(self):
        """重试必须复位 `inited`：否则 showPage 走「刷新」分支，
        而刷新分支不负责补上没渲染出来的首屏内容。"""
        body = _func("afRetryPage")
        assert "p.inited=false" in body, "重试没有复位 inited（重试会变成只刷新）"
        assert "showPage(id)" in body, "重试没有重新走 showPage"

    def test_success_clears_a_previous_failure_banner(self):
        body = _func("afRunPageInit")
        assert "box.remove()" in body, "成功之后没有撤掉上一轮的失败横幅"


class TestRaceGuardExists:
    def test_page_token_api_exists(self):
        src = _src()
        assert "let afPageSeq=0;" in src, "没有页面令牌"
        assert "window.afPageToken=" in src, "没有暴露令牌查询"
        assert "window.afIsCurrentPage=" in src, "没有「我这一轮还算不算数」的判断"

    def test_token_advances_on_every_switch(self):
        body = _func("showPage")
        assert "++afPageSeq" in body, "切页时令牌没有自增"

    def test_cur_page_id_is_set_before_the_await(self):
        """「我在哪一页」必须在页面可见时就为真 —— 初始化现在会被 await。

        赋值晚了，这期间页面自己的轮询守卫 / 自动刷新会认错页面。
        """
        body = _func("showPage")
        i_cur = body.find("curPageId=id")
        i_await = body.find("await afRunPageInit(")
        assert i_cur > 0 and i_await > 0, "找不到 curPageId 赋值或 await"
        assert i_cur < i_await, "curPageId 在 await 之后才赋值 —— 期间 afOnPage 会认错页面"

    def test_shared_cache_uses_the_guard(self):
        """知识库文档加载器写的是**跨页共享**的缓存与标志，必须防陈旧写入。

        判据要落在**守卫与丢弃动作的绑定点**上：只查「有 stillMine()」
        或「有『丢弃本次刷新』」会被定义式与 catch 分支满足 ——
        于是把这一处的 `if(!stillMine()){` 换成 `if(false){`（旧数据覆盖新数据）
        也照样判绿。
        """
        body = _func("kbLoadDocs")
        assert "afPageSeq" in body, "没有在开跑时记下令牌"
        assert re.search(
            r"if\(!stillMine\(\)\)\{\s*console\.info\([^\n]*丢弃本次刷新", body
        ), "陈旧结果没有被 stillMine 守卫挡住（静默丢弃会让人以为没发请求）"
        assert "KB_DOC_PAGES" in body, "没有声明这个加载器服务的页面集合"

    def test_stale_failure_does_not_touch_shared_state(self):
        body = _func("kbLoadDocs")
        # catch 分支里也要先判 stillMine
        i = body.find("}catch(e){")
        assert i > 0, "找不到 catch"
        seg = body[i : i + 400]
        assert "stillMine()" in seg, "陈旧请求失败时会擦掉新数据 / 清掉新一轮的 loading"


class TestIndependentReadsAreParallel:
    """独立读请求必须并发（第 68 轮并行化的 5 处）。"""

    PARALLELISED = {
        "hpLoad": ["/api/help/about", "/api/kb/status"],
        "afLoadTodos": ["/api/knowledge-base/documents", "/api/advanced/review/pending"],
        "usLoad": ["/api/users", "/api/users/roles"],
        "meLoadDatasets": ["/api/datasets", "/api/chat/models"],
        "wfInit": ["/api/prompts", "/api/workflows/edge-conditions"],
    }

    @pytest.mark.parametrize("name", sorted(PARALLELISED))
    def test_uses_all_settled(self, name):
        body = _func(name)
        assert "Promise.allSettled(" in body, (
            f"{name} 的独立请求没有并发 —— 总耗时是各请求之和"
        )

    @pytest.mark.parametrize("name", sorted(PARALLELISED))
    def test_keeps_per_item_fallback(self, name):
        """并发不等于放弃逐项兜底：一项失败不许影响另一项。"""
        body = _func(name)
        assert "status==='fulfilled'" in body, f"{name} 并发后没有逐项判断"
        # 每一项都要有自己的失败分支
        assert body.count("status==='fulfilled'") >= 2, (
            f"{name} 只处理了一项的结果"
        )

    @pytest.mark.parametrize("name", sorted(PARALLELISED))
    def test_no_longer_awaits_them_one_by_one(self, name):
        """并发之后，这些请求不该再各自单独 await。"""
        body = _func(name)
        n_await_req = len(re.findall(r"await\s+(?:unwrap\()?\s*(?:get|post|del)\(", body))
        assert n_await_req == 0, (
            f"{name} 里还有 {n_await_req} 处单独 await 的请求（应该都在 allSettled 里）"
        )

    def test_mon_load_is_parallel(self):
        body = _func("monLoad")
        assert "Promise.allSettled([get('/metrics'),get('/health'),get('/info')])" in body, (
            "监控页三个独立请求没有并发"
        )
        assert "settle(hR," in body and "settle(iR," in body, "健康/系统信息没有逐项兜底"


class TestNothingRegressed:
    def test_page_count_unchanged(self):
        assert len(re.findall(r"registerPage\('", _src())) >= 41, "页面数少了"

    def test_no_unhandled_init_left(self):
        """所有 `p.init` / `p.refresh` 的调用点都必须在执行器里。"""
        src = _src()
        bad = re.findall(r"try\{p\.(init|refresh)\(\)", src)
        assert not bad, f"还有裸调用：{bad}"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
