#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""verify_ui_async.py —— 异步架构的真浏览器验收（第 68 轮）。

`tests/test_async_architecture.py` 是**静态**守卫：它读源码，确认
「初始化被 await 了」「失败会渲染错误框」。静态守卫能防止回退，
但**证明不了机制真的работает** —— 这是本项目一贯的规矩：
尺子要能被实测检验（第 40 轮起）。

本脚本用真浏览器验三件事：

1. **页面初始化抛错 → 页面上出现失败态**，而不是永远停在「加载中…」。
   （修复前：init 是 async，同步 try/catch 抓不到拒绝 → 静默。）
2. **失败要落到控制台，且带页面 id** —— 排查时要知道是哪个页面炸的。
3. **重试真的会重跑初始化**（`inited` 复位）—— 故障排除后点一下就恢复，
   而不是「重试按钮点了没反应」。

用法：
    python scripts/verify_ui_async.py [base]
退出码同共享尺子（0 通过 / 1 有失败 / 3 没量 / 4 无环境）。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts._ui_ruler import Ruler, browser_stack, load_playwright, require_service  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8098"

#: 本尺子的 record() 条数下限（实测值本身）。
MIN_CHECKS = 6


def main() -> int:
    sync_playwright, _PW_NO_ENV = load_playwright()

    ruler = Ruler("ui_async", min_checks=MIN_CHECKS)

    # 浏览器栈不可用 → 声明「无环境」（第 78 轮）。
    if _PW_NO_ENV:
        ruler.mark_no_env(_PW_NO_ENV)
        return ruler.finish()

    # 服务预检（第 82 轮）：原先靠 `goto` 的 `ERR_CONNECTION` 兜底 —— 那是同一语义
    # 的第二处来源，而且得**先把浏览器开起来**才知道服务没起。统一走共享入口 → 4。
    require_service(ruler, BASE)
    errors: list[str] = []

    with browser_stack(ruler) as pw:
        browser = pw.chromium.launch(executable_path=CHROME, args=["--no-proxy-server"])
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.goto(BASE + "/", wait_until="domcontentloaded")

        # 等 boot 完成（第 16/25 轮的账：等真信号，别猜时长）
        page.wait_for_function(
            "() => typeof curPageId === 'string' && !!document.querySelector('.page.active')",
            timeout=20000,
        )

        # ---- 探针：把「帮助中心」的初始化换成一个会抛错的版本 ----
        page.evaluate("""() => {
          window.__afOrigInit = pages['help'].init;
          pages['help'].inited = false;
          pages['help'].init = async () => {
            await new Promise(r => setTimeout(r, 30));
            throw new Error('探针：故意失败');
          };
        }""")
        errors.clear()
        page.evaluate("() => showPage('help')")
        # 等失败横幅出现（真信号）
        try:
            page.wait_for_selector("#page-help .af-init-fail", timeout=8000)
            banner = True
        except Exception:  # noqa: BLE001
            banner = False
        ruler.check(banner, "初始化抛错后出现失败态（不再停在「加载中…」）")

        text = page.inner_text("#page-help .af-init-fail") if banner else ""
        ruler.check("探针：故意失败" in text, "失败态里带着真实原因",
                    text.replace("\n", " ")[:70])
        ruler.check("重新初始化" in text, "失败态里有重试入口")

        ruler.check(
            any("页面「help」" in e and "初始化失败" in e for e in errors),
            "控制台里有带页面 id 的错误（排查时知道是哪个页面炸的）",
            f"错误条数 {len(errors)}",
        )

        # ---- 重试：把 init 恢复成能成功的版本，点重试应真的恢复 ----
        page.evaluate("""() => {
          pages['help'].init = async () => { await hpLoad(); };
        }""")
        errors.clear()
        page.click("#page-help .af-init-fail button")
        try:
            page.wait_for_function(
                "() => !document.querySelector('#page-help .af-init-fail')", timeout=8000
            )
            recovered = True
        except Exception:  # noqa: BLE001
            recovered = False
        ruler.check(recovered, "点重试后失败态消失（真的重跑了初始化）")
        # 重试后页面内容要真的渲染出来（不能只是把横幅撤掉）。
        # **等真信号**：横幅消失 ≠ 内容渲染完 —— 初始化是异步的，
        # 断言内容必须等到内容真的出现（第 16/25 轮的账：别猜时长）。
        try:
            page.wait_for_function(
                "() => document.querySelector('#page-help')"
                ".textContent.includes('AIHUB')",
                timeout=10000,
            )
            rendered = True
        except Exception:  # noqa: BLE001
            rendered = False
        body = page.inner_text("#page-help")
        ruler.check(rendered, "重试后页面内容真的渲染出来了",
                    body.replace("\n", " ")[:60])

        browser.close()

    print()
    if ruler.failed:
        for _ok, name, detail in ruler.failed:
            print(f"  **失败** {name}" + (f"  — {detail}" if detail else ""))
    return ruler.finish()


#: 命令行面（第 128 轮 W66）：拼错的开关必须当场报错，不能静默跑全量。
_ARGS = {"prog": "verify_ui_async.py", "summary": "浏览器验收：异步任务的失败态 / 重试恢复", "flags": (), "positional": 1}


if __name__ == "__main__":
    from _cli_guard import guard

    _rc = guard(sys.argv[1:], **_ARGS)
    if _rc is not None:
        sys.exit(_rc)
    sys.exit(main())
