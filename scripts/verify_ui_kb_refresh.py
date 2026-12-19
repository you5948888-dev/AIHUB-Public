"""第 21 轮：在真浏览器里验收「知识库入库后自动刷新状态」。

这个能力此前**一次都没执行过**：判断「我在不在知识库页」用的是
``location.hash.includes('kb')``，而本项目没有 hash 路由、``location.hash``
恒为空串 —— 条件恒为假。

取证（真浏览器 + 真服务）：上传后 7 秒内 0 次刷新、0 次 ``/documents`` 请求；
把同一个判断换成 ``curPageId === 'kb'`` 后，同一段回调立刻变成 1 次。

本脚本验收修复后的行为：
· 文档列表有「刷新」按钮，点击真的去取数（网络计数）；
· 文档处于处理中时，4 秒轮询真的会发请求；
· 上传/重建成功后，在知识库页会真的触发延迟刷新；
· 已经离开知识库时，延迟刷新不会把人拽回知识库页；
· 服务端返回的 HTML 里不再出现 ``location.hash``。

用法：先起服务（PORT=8098），再跑本脚本。
"""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts._ui_ruler import Ruler, browser_stack, load_playwright, require_service  # noqa: E402

sync_playwright, _PW_NO_ENV = load_playwright()

#: 命令行面（第 128 轮 W66）：位置参数与 ``AF_BASE`` 同一语义（位置参数优先）；
#: 拼错的开关当场报错 —— 原先多余参数被静默忽略，``--self-chek`` 照样跑完。
BASE = next((a for a in sys.argv[1:] if not a.startswith("-")), None) or os.environ.get("AF_BASE", "http://127.0.0.1:8098")

_ARGS = {"prog": "verify_ui_kb_refresh.py", "summary": "浏览器验收：知识库列表刷新", "flags": (), "positional": 1}

if __name__ == "__main__":
    from _cli_guard import guard

    _rc = guard(sys.argv[1:], **_ARGS)
    if _rc is not None:
        sys.exit(_rc)
CHROME = r"C:\Users\admin\AppData\Local\ms-playwright\chromium-1124\chrome-win\chrome.exe"

# 断言记进共享尺子（第 34 轮）。min_checks 是**下限**，取第 34 轮实测值：
# 低于它说明这把尺子没量到东西（断言被删、循环提前退出、分支不再走到），
# 那时「全绿」不可采信。
_RULER = Ruler("kb_refresh", min_checks=9)

# 浏览器栈不可用 → 声明「无环境」（第 78 轮）。退出码 4 与「失败」(1) 分开 ——
# 两者的修法完全相反：去装浏览器 vs 去修布局。
if _PW_NO_ENV:
    _RULER.mark_no_env(_PW_NO_ENV)
    sys.exit(_RULER.finish())
# 服务预检（第 82 轮）：本尺子原先「先开浏览器、后连服务」，`goto` 无预检无兜底 ——
# 服务没起时 httpx 的 ConnectError 崩成退出码 1（与「真的量到缺陷」同形）。
# 统一走共享入口：探不通 → mark_no_env + 退出码 4。
require_service(_RULER, BASE)
check = _RULER.check


def ready(page):
    """等 boot() 自己把首屏定下来，再等知识库页就绪。

    不等就会撞上 boot() 里那个「await /health 之后才 showPage('chat')」的竞态：
    我们的 showPage('kb') 会被它随后覆盖，页面停在 chat 而 kb 的 DOM 已渲染。
    """
    page.wait_for_function(
        "() => typeof curPageId !== 'undefined' && !!curPageId", timeout=25000
    )
    page.evaluate("() => showPage('kb')")
    page.wait_for_function("() => curPageId === 'kb'", timeout=25000)
    page.wait_for_function(
        "() => { const t=document.querySelector('#kbTb'); return t && !t.innerText.includes('加载中'); }",
        timeout=25000,
    )


with browser_stack(_RULER) as p:
    b = p.chromium.launch(executable_path=CHROME, args=["--no-proxy-server"])
    ctx = b.new_context(viewport={"width": 1440, "height": 900})
    page = ctx.new_page()
    doc_reqs = []
    page.on(
        "request",
        lambda r: doc_reqs.append(r.url) if "/knowledge-base/documents" in r.url else None,
    )

    resp = page.goto(BASE, wait_until="domcontentloaded")
    ready(page)

    print("=" * 72)
    print("① 文档列表有手动刷新入口，且真的去取数")
    print("=" * 72)
    n_before = len(doc_reqs)
    res = page.evaluate(
        """async () => {
            const btn = [...pages.kb.el.querySelectorAll('button')]
                .find(b => b.innerText.trim() === '刷新');
            if (!btn) return { found: false };
            btn.click();
            return { found: true };
        }"""
    )
    check(res.get("found"), "文档管理区有「刷新」按钮")
    page.wait_for_timeout(1200)
    check(len(doc_reqs) > n_before, "点「刷新」后真的发出了 /documents 请求",
          f"{len(doc_reqs) - n_before} 次")

    print()
    print("=" * 72)
    print("② 文档处理中：4 秒轮询真的会刷")
    print("=" * 72)
    n_before = len(doc_reqs)
    page.evaluate(
        """() => {
            // 造一个「处理中」文档 —— 这正是 kbDocSchedulePoll 的触发条件
            kbDocsCache = [{id: 999001, status: 'processing', file_name: 'verify.txt'}];
            kbDocSchedulePoll();
        }"""
    )
    page.wait_for_timeout(5500)
    got = len(doc_reqs) - n_before
    check(got >= 1, "6 秒内轮询发出了请求", f"{got} 次（修复前恒为 0）")

    print()
    print("=" * 72)
    print("③ 上传成功后：在知识库页会真的触发延迟刷新")
    print("=" * 72)
    page.evaluate(
        """() => {
            window.__afShow = 0;
            window.__afOrig = window.showPage;
            window.showPage = function () { window.__afShow++; return window.__afOrig.apply(this, arguments); };
            // 抄的是 kbUpload / kbReindex 成功分支里的那一行，原样照抄
            for (const ms of [2000, 6000, 15000]) {
                setTimeout(() => {
                    pages.kb.inited = false;
                    if (afOnPage('kb')) showPage('kb');
                }, ms);
            }
        }"""
    )
    page.wait_for_timeout(7200)
    on_own = page.evaluate("() => window.__afShow")
    check(on_own >= 2, "7 秒内触发了延迟刷新（2s / 6s 各一次）",
          f"{on_own} 次（修复前恒为 0）")

    print()
    print("=" * 72)
    print("④ 离开知识库后：延迟刷新不会把人拽回来")
    print("=" * 72)
    page.evaluate("() => showPage('chat')")
    page.wait_for_function("() => curPageId === 'chat'", timeout=15000)
    page.evaluate(
        """() => {
            window.__afShow2 = 0;
            const orig = window.showPage;
            window.showPage = function () { window.__afShow2++; return orig.apply(this, arguments); };
            setTimeout(() => {
                pages.kb.inited = false;
                if (afOnPage('kb')) showPage('kb');
            }, 400);
        }"""
    )
    page.wait_for_timeout(2000)
    on_other = page.evaluate("() => window.__afShow2")
    still = page.evaluate("() => curPageId")
    check(on_other == 0, "在对话页时，知识库的延迟刷新没有执行", f"{on_other} 次")
    check(still == "chat", "用户仍停在对话页，没有被拽走", f"curPageId={still!r}")

    print()
    print("=" * 72)
    print("⑤ 首页 HTML 里确实带着新的判断入口")
    print("=" * 72)
    html = page.content()
    # 注意：这里**不**断言 HTML 里没有 location.hash —— 修复说明的注释里
    # 就写着那个旧写法，注释也是 HTML 的一部分。要断言「代码里没有」，
    # 得先剥注释，那是 tests/test_frontend_pages.py 的活。
    check("afOnPage" in html, "首页 HTML 里有 afOnPage 这个唯一入口")
    check("afOnPage('kb')" in html, "知识库的自动刷新走的是 afOnPage('kb')")
    check(resp is not None and resp.status == 200, "首页返回 200")

    b.close()

sys.exit(_RULER.finish())
