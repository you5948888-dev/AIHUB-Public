"""第 30 轮：在真浏览器里验收「支持的文档格式只有一个来源」。

## 修之前

「支持哪些格式」这**一个事实**在本仓里被声明了四处：

    ① config.yaml 的 supported_extensions   —— 没有任何代码读
    ② app/rag/indexing.py 的 SUPPORTED_EXTENSIONS —— 校验用
    ③ templates/index.html 的 <input accept="…">  —— 选择框过滤
    ④ templates/index.html 上传卡片那句说明文字   —— **漏了 .markdown**

四处「几乎一致」，但那是靠人肉同步维持的，而且 ④ 已经错了：
界面上写着「支持 pdf/txt/md/doc/docx/xls/xlsx」，而 .markdown 实际支持 ——
**界面在陈述一个错误的事实**。

## 本脚本验收什么（真浏览器 + 真服务，不是读源码）

1. 上传卡片那句说明文字**真的把 markdown 念出来**（这就是修掉的那个错误事实）；
2. 说明文字与 ``<input accept>`` **与接口返回值逐字一致** ——
   三处不一致就说明「又有人自己拼了一份」；
3. 说明文字与 accept **彼此同源**（同一条清单的两种渲染）；
4. 接口失败时**不装成默认值**：说明文字如实说「加载失败」，
   并且把 accept 摘掉（留一份可能过期的白名单会造出
   「界面允许、后端拒绝」这种最难查的分歧）；
5. 页面在格式清单到达之前显示的是「还没拿到」的样子，不是一份具体清单
   （第 85 轮：把接口**挂住不响应**，让「到达之前」成为确定状态 ——
   原先这条成败取决于「localhost 够不够快」，会随机报红）。

用法：先起服务，再跑本脚本。
    AF_BASE=http://127.0.0.1:8098 python scripts/verify_ui_formats.py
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

_ARGS = {"prog": "verify_ui_formats.py", "summary": "浏览器验收：支持的文档格式清单", "flags": (), "positional": 1}

# 参数门必须排在「无浏览器 / 服务未就绪」两次退出之前：否则 `--help` 和拼错的开关
# 会先撞上退出码 4，把「参数错了」伪装成「没量成」。
if __name__ == "__main__":
    from _cli_guard import guard

    _rc = guard(sys.argv[1:], **_ARGS)
    if _rc is not None:
        sys.exit(_rc)

CHROME = r"C:\Users\admin\AppData\Local\ms-playwright\chromium-1124\chrome-win\chrome.exe"

# 断言记进共享尺子（第 34 轮）。min_checks 是**下限**，取第 34 轮实测值：
# 低于它说明这把尺子没量到东西（断言被删、循环提前退出、分支不再走到），
# 那时「全绿」不可采信。
_RULER = Ruler("formats", min_checks=15)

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


def open_kb(page, url=BASE):
    """进知识库页并等格式清单落定。

    判据不能是「文字不等于 …」—— 那在接口失败时也成立（会变成「加载失败」）。
    等的是**接口那一次请求完成**，再由断言去分辨落成了哪一种。
    """
    page.goto(url, wait_until="domcontentloaded")
    page.wait_for_function(
        "() => typeof curPageId !== 'undefined' && !!curPageId", timeout=25000
    )
    page.evaluate("() => showPage('kb')")
    page.wait_for_function("() => curPageId === 'kb'", timeout=25000)
    page.wait_for_function(
        "() => { const e=document.getElementById('kbFmtText'); return e && e.textContent !== '…'; }",
        timeout=25000,
    )


def main():
    with browser_stack(_RULER) as p:
        b = p.chromium.launch(executable_path=CHROME, args=["--no-proxy-server"])
        ctx = b.new_context(viewport={"width": 1440, "height": 900})
        page = ctx.new_page()

        # ---- 先拿接口的权威答案（用页面自己的 fetch，避免另写一套请求逻辑）----
        # **必须先 goto**：``page.evaluate`` 里的 fetch 用相对路径，
        # 在 about:blank 上会报「Failed to parse URL」——
        # 那不是接口问题，是还没站在站点上。
        page.goto(BASE, wait_until="domcontentloaded")
        api = page.evaluate(
            """async () => {
                 const r = await fetch('/api/kb/status');
                 return await r.json();
               }"""
        )
        want_text = api.get("supported_formats_text")
        want_accept = api.get("supported_formats_accept")
        want_list = api.get("supported_formats")

        print("=" * 72)
        print("① 接口给出了清单与两种渲染（前端才能只赋值不拼装）")
        check(bool(want_list), "接口返回 supported_formats", str(want_list))
        check(bool(want_text), "接口返回 supported_formats_text", str(want_text))
        check(bool(want_accept), "接口返回 supported_formats_accept", str(want_accept))
        check(
            want_accept == ",".join(want_list),
            "accept 就是清单的逗号拼接（两种渲染同源）",
            f"{want_accept}",
        )
        check(
            want_text == "/".join(e.lstrip(".") for e in want_list),
            "说明文字就是清单的去点斜杠拼接（两种渲染同源）",
            f"{want_text}",
        )

        print("=" * 72)
        print("② 界面把接口的答案原样念出来（不再自己拼一份）")
        open_kb(page)
        ui_text = page.inner_text("#kbFmtText")
        ui_accept = page.get_attribute("#kbFiles", "accept")
        check(
            ui_text == want_text,
            "说明文字与接口逐字一致",
            f"界面={ui_text!r} 接口={want_text!r}",
        )
        check(
            ui_accept == want_accept,
            "accept 与接口逐字一致",
            f"界面={ui_accept!r} 接口={want_accept!r}",
        )

        print("=" * 72)
        print("③ **修掉的那个错误事实**：说明文字必须把 markdown 念出来")
        # 修之前界面上写的是「支持 pdf/txt/md/doc/docx/xls/xlsx」——漏了 markdown，
        # 而 .markdown 文件其实能上传、能入库。用户读到的是错的那句。
        check(".markdown" in want_list, "接口清单里确实有 .markdown", str(want_list))
        check(
            "markdown" in ui_text,
            "说明文字里念到了 markdown（修之前这里漏了）",
            f"界面={ui_text!r}",
        )
        check(
            ".markdown" in (ui_accept or ""),
            "选择框也允许 .markdown（说明与过滤同源）",
            f"accept={ui_accept!r}",
        )

        print("=" * 72)
        print("④ 接口失败时不装成默认值")
        page2 = ctx.new_page()
        page2.route(
            "**/api/kb/status",
            lambda route: route.fulfill(
                status=500,
                content_type="application/json",
                body='{"status":"error","message":"R30-模拟接口故障"}',
            ),
        )
        open_kb(page2)
        fail_text = page2.inner_text("#kbFmtText")
        fail_accept = page2.get_attribute("#kbFiles", "accept")
        check(
            "加载失败" in fail_text,
            "说明文字如实说「加载失败」而不是给一份清单",
            f"{fail_text!r}",
        )
        check("R30-模拟接口故障" in fail_text, "失败原因被念出来（可排查）", f"{fail_text!r}")
        check(
            fail_accept is None,
            "拿不到清单时 accept 被摘掉（不留可能过期的白名单）",
            f"accept={fail_accept!r}",
        )
        check(
            "pdf" not in fail_text,
            "失败态里没有出现任何具体格式（那会是一个看着很确定的假事实）",
            f"{fail_text!r}",
        )

        print("=" * 72)
        print("⑤ 清单到达之前显示的是「还没拿到」")
        page3 = ctx.new_page()
        # 让清单接口**一直不返回**：这样「到达之前」才是一个**确定**的状态，
        # 而不是「服务在 localhost 上太快、读到时请求早回来了」的一场赌博（第 85 轮）。
        # 原先有两处让「首屏那一刻」溜掉：
        #   · `page3.evaluate("() => showPage('kb')")` —— evaluate 会 **await 返回的
        #     Promise**（项目里反复记过：要写成块体 `() => { … }`），而 showPage
        #     内部 `await init()` 又 await 了这次 fetch —— evaluate 返回时清单已到；
        #   · 即使不等它，本机 1~3ms 的往返也让 wait_for_function + evaluate
        #     两次通信的时间就够请求跑完。
        page3.route("**/api/kb/status", lambda route: None)  # 挂住，不响应
        page3.goto(BASE, wait_until="domcontentloaded")
        page3.evaluate("() => { showPage('kb'); }")
        page3.wait_for_function("() => curPageId === 'kb'", timeout=25000)
        # 首屏那一刻（清单还被挂着、没到）读一次 —— 占位必须是省略号，不是清单
        early = page3.evaluate(
            "() => (document.getElementById('kbFmtText')||{}).textContent"
        )
        check(
            early in ("…", None) or "加载" in (early or ""),
            "占位内容是「还没拿到」的样子，不是一份具体清单",
            f"{early!r}",
        )

        b.close()

    return _RULER.finish()


if __name__ == "__main__":
    sys.exit(main())
