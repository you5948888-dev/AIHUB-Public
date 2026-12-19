"""第 24 轮：在真浏览器 + 真服务上验收「URL 即页面状态」（深链接 / F5 / 前进后退）。

修复前的实测（PORT=8098，真浏览器）：

    点导航进「知识库」后      location.hash = ''      URL 一直是 /
    在「知识库」页按 F5       curPageId 从 kb 变成 chat，标题「AI 对话」
    直接访问 /#kb             被忽略，落到 chat
    点 kb → tools 后按「后退」 curPageId 仍是 chat，但地址栏写着 #kb
                              —— URL 与界面互相矛盾
    33 个页面里 URL 可直达     1 个（还是因为它恰好是默认页；当时共 33 页）
    应用内切页产生的历史条目   0
    /#no-such-page            静默落到 chat，一个字都不说
    （「最近访问」的 4 个 chip 曾全是空白按钮；第 167 轮该条已随功能删除）

本脚本验收修复后的行为：全部页面 URL 直达、F5 保住位置、后退/前进可用、
非法 id 明确报错、未保存守卫在后退时同样生效且 URL 会还原。

## 第 85 轮：清单停在 33 页，8 页从没被量过

本脚本自己的 `PAGES` 清单**停在上古的 33 页**（缺 home / materials /
textTemplates / 文件分析 3 页 / trash / help），而 `NAV` 早已是 41 页 ——
那 8 页**从来没被「URL 直达」量过**。另外 `alive >= 33` 这个下限也写死了
旧事实：在 41 页的站里「不小于 33」等于放掉 8 页。
现在清单与 `NAV` 逐字对齐、页数一律问 `NAV_COUNT_JS`（唯一出口），
并由 `tests/test_ruler_nav_counts.py` 钉住「只改一边就红」。

用法：先起服务，再跑本脚本（AF_BASE 可覆盖地址）。
"""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _ui_ruler import (  # noqa: E402
    NAV_COUNT_JS,
    Ruler,
    browser_stack,
    load_playwright,
    require_service,
)

sync_playwright, _PW_NO_ENV = load_playwright()

#: 命令行面（第 128 轮 W66）：位置参数与 ``AF_BASE`` 同一语义（位置参数优先）；
#: 拼错的开关当场报错 —— 原先多余参数被静默忽略，``--self-chek`` 照样跑完。
BASE = next((a for a in sys.argv[1:] if not a.startswith("-")), None) or os.environ.get("AF_BASE", "http://127.0.0.1:8098")

_ARGS = {"prog": "verify_ui_deeplink.py", "summary": "浏览器验收：深链接直达", "flags": (), "positional": 1}

# 参数门必须排在「无浏览器 / 服务未就绪」两次退出之前：否则 `--help` 和拼错的开关
# 会先撞上退出码 4，把「参数错了」伪装成「没量成」。
if __name__ == "__main__":
    from _cli_guard import guard

    _rc = guard(sys.argv[1:], **_ARGS)
    if _rc is not None:
        sys.exit(_rc)

CHROME = r"C:\Users\admin\AppData\Local\ms-playwright\chromium-1124\chrome-win\chrome.exe"

PAGES = [
    # 第 179 轮：与 NAV 对齐（参考站的 8 个一级项 / 21 个页面）
    "chat", "kb",
    "content", "materials", "contentHistory", "textTemplates",
    "agents",
    "bizManage", "fileManage", "fileList",
    "ppt", "pptTpl",
    "models", "trainDataset", "evalDataset", "qaPairs", "modelEval",
    # 第 193 轮：系统管理组里「登录日志」换成 loginLog；会话日志（logs）撤出导航，
    # 挪到 SUBPAGES —— 它仍然存在、仍然可直达，所以照样要量 URL 直达。
    "settings", "loginLog", "deploy", "recommend",
]
#: 第 165 轮：这几页从导航撤下（智能问答 / 知识库管理收成一级单页，没有下拉），
#: 但**页面还在**、由页内入口进入 —— 它们同样要量「URL 直达」。
#: 第 193 轮：`logs`（会话日志）从导航撤下，也进这份清单。
SUBPAGES = ["conversations", "kbSearch", "indexQuestions", "home", "help", "logs"]
#: 第 85 轮：这份清单原先停在**上古的 33 页**（缺 home / materials /
#: textTemplates / 文件分析 3 页 / trash / help 共 8 页），那 8 页**从来没被
#: 「URL 直达」量过**——「清单静默缩小」就是「没量成」的另一种写法。
#: 现在它与 `NAV` 逐字对齐，并由 `tests/test_ruler_nav_counts.py` 钉住
#: （加页时只改一边就红）。

# 断言记进共享尺子（第 34 轮）。min_checks 是**下限**，取第 34 轮实测值：
# 低于它说明这把尺子没量到东西（断言被删、循环提前退出、分支不再走到），
# 那时「全绿」不可采信。
_RULER = Ruler("deeplink", min_checks=28)

# 浏览器栈不可用 → 声明「无环境」（第 78 轮）。退出码 4 与「失败」(1) 分开 ——
# 两者的修法完全相反：去装浏览器 vs 去修布局。
if _PW_NO_ENV:
    _RULER.mark_no_env(_PW_NO_ENV)
    sys.exit(_RULER.finish())
# 服务预检（第 82 轮）：本尺子原先「先开浏览器、后连服务」，`goto` 无预检无兜底 ——
# 服务没起时 httpx 的 ConnectError 崩成退出码 1（与「真的量到缺陷」同形）。
# 统一走共享入口：探不通 → mark_no_env + 退出码 4。
require_service(_RULER, BASE)
_TICK = [0]


def check(ok, name, detail=""):
    return _RULER.check(ok, name, detail)


def hard_goto(page, frag=""):
    """整页重新加载到指定 fragment（带变化的 query，避免退化成同文档跳 hash）。"""
    _TICK[0] += 1
    page.goto(f"{BASE}/?t={_TICK[0]}{frag}", wait_until="domcontentloaded")
    try:
        page.wait_for_function(
            "() => typeof curPageId !== 'undefined'", timeout=8000
        )
    except Exception:  # noqa: BLE001
        pass
    page.wait_for_timeout(400)


def wait_page(page, timeout=10000):
    page.wait_for_function(
        "() => typeof curPageId !== 'undefined' && !!curPageId", timeout=timeout
    )


def cur(page):
    return page.evaluate("() => (typeof curPageId === 'undefined' ? null : curPageId)")


def go_nav(page, pid):
    page.evaluate(
        "(id) => { const el=document.querySelector('.nav-item[data-id=\"'+id+'\"]');"
        " if(el){el.scrollIntoView();el.click();} }",
        pid,
    )
    page.wait_for_timeout(320)


def body_text(page):
    return page.evaluate("() => (document.getElementById('content')||{}).innerText || ''")


def title_of(page):
    return page.evaluate("() => document.getElementById('pageTitle').textContent")


def modal_open(page):
    return page.evaluate(
        "() => { const m=document.getElementById('modalMask');"
        " return !!(m && m.classList.contains('show')); }"
    )


def main():
    with browser_stack(_RULER) as pw:
        br = pw.chromium.launch(executable_path=CHROME, args=["--no-proxy-server"])
        ctx = br.new_context(viewport={"width": 1440, "height": 900})
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))

        print(f"== 1. {len(PAGES)} 个页面都能用 URL 直达（走 boot 从 URL 读首屏这条路）==")
        bad = []
        # 页内子页（导航里没有、但确实存在的页面）同样要量 URL 直达 ——
        # 只列进清单不遍历，就是「清单看着全、其实没量」。
        for pid in PAGES + SUBPAGES:
            hard_goto(page, f"#/{pid}")
            got = cur(page)
            if got != pid:
                bad.append(f"{pid}→{got!r}")
        check(
            not bad,
            f"{len(PAGES)} 个页面 URL 直达（{len(PAGES) - len(bad)}/{len(PAGES)}）",
            "; ".join(bad[:5]),
        )

        print()
        print("== 2. 点导航后 URL 跟着变 ==")
        hard_goto(page)
        h0 = page.evaluate("() => location.hash")
        check(h0 == "#/home", "首屏默认页写进 URL", f"hash={h0!r}")
        go_nav(page, "kb")
        h1 = page.evaluate("() => location.hash")
        check(h1 == "#/kb", "点「知识库」后 hash=#/kb", f"hash={h1!r}")
        n_before = page.evaluate("() => history.length")
        go_nav(page, "kb")
        n_after = page.evaluate("() => history.length")
        check(n_before == n_after, "重复点同一页不产生多余历史条目",
              f"{n_before} → {n_after}")

        print()
        print("== 3. F5 保住位置 ==")
        for pid in ("kb", "models", "settings"):
            go_nav(page, pid)
            before = cur(page)
            page.reload(wait_until="domcontentloaded")
            wait_page(page)
            page.wait_for_timeout(500)
            after = cur(page)
            check(before == after == pid, f"在「{title_of(page)}」刷新后仍在 {pid}",
                  f"{before!r} → {after!r}")

        print()
        print("== 4. 后退 / 前进真的能用 ==")
        hard_goto(page)
        go_nav(page, "kb")
        go_nav(page, "tools")
        check(cur(page) == "tools", "先到 tools", f"curPageId={cur(page)!r}")
        page.go_back()
        page.wait_for_timeout(800)
        back_to = cur(page)
        back_hash = page.evaluate("() => location.hash")
        check(back_to == "kb" and back_hash == "#/kb",
              "后退回到上一页 kb，且 URL 与界面一致",
              f"curPageId={back_to!r} hash={back_hash!r}")
        page.go_forward()
        page.wait_for_timeout(800)
        check(cur(page) == "tools", "前进回到 tools", f"curPageId={cur(page)!r}")

        print()
        print("== 5. 非法 / 边界 URL 要说人话 ==")
        hard_goto(page, "#/no-such-page")
        txt = body_text(page)
        check("no-such-page" in txt, "不存在的 id 被指名道姓地说出来",
              txt.strip().replace("\n", " ")[:70])
        check("页面不存在" in title_of(page), "标题写明「页面不存在」",
              f"title={title_of(page)!r}")
        check("刷新页面重试" not in txt, "链接拼错时不再误导用户去「刷新页面重试」")

        n_err = len(errors)
        hard_goto(page, "#/%E4%B8%AD")
        check(len(errors) == n_err, "非法编码的 hash 不导致脚本崩溃",
              "; ".join(errors[n_err:][:2]))
        check("页面不存在" in title_of(page), "非法编码的 hash 也被当成「找不到这个页面」",
              f"title={title_of(page)!r}")

        hard_goto(page, "#/")
        check(cur(page) is not None, "空 id 的 hash（#/）落到默认页而不是白屏",
              f"curPageId={cur(page)!r}")

        print()
        print("== 6. 未保存守卫在「后退」时同样生效（新入口必须接上已有守卫）==")
        hard_goto(page)
        go_nav(page, "workflows")
        page.evaluate("() => { try { wfDirty = true; } catch (e) {} }")
        dirty_ok = page.evaluate("() => { try { return !!wfDirty; } catch (e) { return false; } }")
        check(dirty_ok, "能把工作流页置为「有未保存修改」")
        if dirty_ok:
            page.evaluate("() => { location.hash = '#/kb'; }")
            page.wait_for_timeout(800)
            check(modal_open(page), "按后退时弹出了「未保存的修改」确认框")
            if modal_open(page):
                page.click("#cfmNo")
                page.wait_for_timeout(800)
                check(cur(page) == "workflows", "取消后仍留在工作流页",
                      f"curPageId={cur(page)!r}")
                hh = page.evaluate("() => location.hash")
                check(hh == "#/workflows",
                      "取消后 URL 也还原（否则地址栏与界面互相矛盾）", f"hash={hh!r}")
            page.evaluate("() => { location.hash = '#/kb'; }")
            page.wait_for_timeout(800)
            if modal_open(page):
                page.click("#cfmYes")
                page.wait_for_timeout(900)
            check(cur(page) == "kb", "确认放弃后真的切到知识库",
                  f"curPageId={cur(page)!r}")
            page.evaluate("() => { try { wfDirty = false; } catch (e) {} }")

        print()
        print("== 7. 侧栏高亮 / 标题 / URL 三者一致 ==")
        mism = []
        for pid in ("kb", "models", "settings", "tools"):
            go_nav(page, pid)
            got = page.evaluate(
                """() => {
                    const a = document.querySelector('.nav-item.active');
                    return {
                        hl: a ? a.dataset.id : null,
                        h: location.hash,
                        t: document.getElementById('pageTitle').textContent
                    };
                }"""
            )
            if got["hl"] != pid or got["h"] != f"#/{pid}" or not got["t"]:
                mism.append((pid, got))
        check(not mism, "侧栏高亮 / 标题 / URL 三者一致", str(mism[:3]))

        print()
        print("== 9. 走错一次 URL 之后，应用还能不能正常用 ==")
        # 全部页面的 DOM 都是 #content 的子节点。若「页面不存在」这条分支
        # 用 `#content.innerHTML = 报错` 来渲染，就会把所有页面一起清掉——
        # 之后点任何导航都不会有任何变化（页面的 el 已经脱离文档），
        # 只有 F5 能救。第 24 轮让这条分支第一次能被 URL 触发。
        hard_goto(page, "#/no-such-page")
        go_nav(page, "kb")
        page.wait_for_timeout(900)
        after = cur(page)
        txt = body_text(page)
        # 第 85 轮：页数**问页面自己的 `NAV`**（`NAV_COUNT_JS` 是唯一出口）——
        # 原先写死 `>= 33`，而事实已是 41：下限比事实低 8，等于放掉 8 页。
        # 这里**保持 `>=`**：`.page` section 除了登记的 41 页，还会多出
        # 「页面不存在」那一个（实测 42 个）—— `==` 会把合法多出来的那个
        # 判成缺陷（第 85 轮实测踩过）。
        navc = page.evaluate(NAV_COUNT_JS)
        alive = page.evaluate(
            "() => document.querySelectorAll('#content .page').length"
        )
        check(after == "kb", "走错一次 URL 后，点导航仍能切到知识库",
              f"curPageId={after!r}")
        check("知识库" in txt or "文档" in txt,
              "内容区真的渲染出了知识库（不是一片空白）",
              txt.strip().replace("\n", " ")[:70])
        check(alive >= navc["pages"],
              f"全部 {navc['pages']} 个页面的 DOM 仍在文档里", f"实测 {alive} 个 section")

        print()
        print("== 10. 无脚本错误 ==")
        noise = ("Failed to load resource", "net::", "ERR_", "Fetch API cannot load")
        real = [e for e in errors if not any(n in e for n in noise)]
        check(not real, "整个流程没有脚本错误", "\n".join(real[:3]))

        br.close()

    print()
    print(f"===== {_RULER.passed}/{_RULER.total} 通过 =====")
    if _RULER.failed:
        print("失败项：")
        for _ok, name, detail in _RULER.failed:
            print(f"  - {name} {detail}")
    return _RULER.finish()


if __name__ == "__main__":
    sys.exit(main())
