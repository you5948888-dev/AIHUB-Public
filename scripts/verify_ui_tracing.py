"""第 10 轮端到端验收：运行追踪页的人工抽读。

不只看单测绿灯：真实起服务、真实浏览器、真实数据，确认

1. 顶部统计与列表**口径一致**（都是全量，不是首屏那一批）；
2. **筛选**真的作用于列表与统计，且空结果与「暂无」文案不同；
3. 列表加载失败时统计卡**一起**进入失败态（不留旧数字）；
4. 任务标题截断留省略号且有全文提示；
5. 成本不把「未收录价目」说成 ``$0.00000``；
6. 打开一次运行能看到链路与事件，且全程无脚本错误。

用法：
    # 先起服务（另开一个终端），并播种数据
    DATABASE_URL="sqlite:///<仓库根>/data/af_walk.db" PORT=8098 \
      PYTHONPATH="<仓库根>/.pylibs" python -m app.main
    DATABASE_URL="sqlite:///<仓库根>/data/af_walk.db" \
      PYTHONPATH="<仓库根>/.pylibs" python scripts/verify_ui_walk.py   # 播种 + 全站走查
    PYTHONPATH="<仓库根>/.pylibs" python scripts/verify_ui_tracing.py [base_url]

退出码 0 = 全部通过。
"""

import os
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts._ui_ruler import Ruler, browser_stack, load_playwright, require_service  # noqa: E402

sync_playwright, _PW_NO_ENV = load_playwright()

#: 命令行面（第 128 轮 W66）：位置参数与 ``AF_BASE`` 同一语义（位置参数优先）；
#: 拼错的开关当场报错 —— 原先多余参数被静默忽略，``--self-chek`` 照样跑完。
BASE = next((a for a in sys.argv[1:] if not a.startswith("-")), None) or os.environ.get("AF_BASE", "http://127.0.0.1:8098")

#: 参数门必须排在「无浏览器 / 服务未就绪」两次退出之前，否则拼错的开关会拿到
#: 退出码 4，把「参数错了」伪装成「没量成」。
_ARGS = {"prog": "verify_ui_tracing.py", "summary": "浏览器验收：运行追踪页", "flags": (), "positional": 1}

if __name__ == "__main__":
    from _cli_guard import guard

    _rc = guard(sys.argv[1:], **_ARGS)
    if _rc is not None:
        sys.exit(_rc)

_CHROME_HINTS = (
    os.environ.get("AF_CHROME"),
    r"C:\Users\admin\AppData\Local\ms-playwright\chromium-1124\chrome-win\chrome.exe",
)

# 断言记进共享尺子（第 34 轮）。min_checks 是**下限**，取第 34 轮实测值：
# 低于它说明这把尺子没量到东西（断言被删、循环提前退出、分支不再走到），
# 那时「全绿」不可采信。
_RULER = Ruler("tracing", min_checks=12)

# 浏览器栈不可用 → 声明「无环境」（第 78 轮）。退出码 4 与「失败」(1) 分开 ——
# 两者的修法完全相反：去装浏览器 vs 去修布局。
if _PW_NO_ENV:
    _RULER.mark_no_env(_PW_NO_ENV)
    sys.exit(_RULER.finish())
# 第 36 轮：本脚本原先的 check() 是**反的参数顺序**（`check(名字, 真假)`），
# 与其余 15 个脚本相反。12 处调用点已在第 36 轮逐个对调，
# 现在与其余脚本共用同一个签名（`check(真假, 名字, 说明)`）。
check = _RULER.check


def _chrome():
    for p in _CHROME_HINTS:
        if p and Path(p).exists():
            return p
    for name in ("chrome", "chromium", "google-chrome", "msedge"):
        found = shutil.which(name)
        if found:
            return found
    return None


def main() -> int:
    import httpx

    # 等服务就绪；连不上 = **无环境**（退出码 4）（第 80 轮）。
    # 原先这里是一段 12 次重试 + `return 2` —— 而 2 是 `EXIT_SELF_CHECK_FAILED`
    # （尺子坏了、数字不可采信）的码，张冠李戴。
    require_service(_RULER, BASE, hint="先起服务，再跑 scripts/verify_ui_walk.py 播种")

    total = httpx.get(f"{BASE}/api/runtime/runs?limit=1", timeout=20, trust_env=False).json()["total"]
    if total < 60:
        # 数据没播种 → 「首屏当全量」这一整类维度根本执行不到，也是**没量成**，
        # 不是「被测对象有毛病」，更不是「尺子坏了」（第 80 轮）。
        # 原先这里 `return 2`（= 尺子自检失败的码），张冠李戴。
        _RULER.mark_no_env(
            f"运行记录只有 {total} 条（< 60），不足以暴露「首屏当全量」的问题 —— "
            "先跑 scripts/verify_ui_walk.py 播种"
        )
        return _RULER.finish()

    with browser_stack(_RULER) as p:
        exe = _chrome()
        kwargs = {"args": ["--no-proxy-server"]}
        browser = p.chromium.launch(executable_path=exe, **kwargs) if exe else p.chromium.launch(**kwargs)
        page = browser.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(BASE, wait_until="domcontentloaded")
        # 等 boot 跑完再动手（见 verify_ui_walk.py 的说明）
        page.wait_for_function(
            "() => typeof pages === 'object' && !!pages.tracing && !!document.querySelector('.page.active')",
            timeout=20000,
        )
        page.evaluate("() => showPage('tracing')")
        page.wait_for_function("() => typeof trRuns !== 'undefined' && trRuns.length > 0", timeout=30000)
        page.wait_for_timeout(600)

        def stats():
            return " ".join(page.inner_text("#trStats").split())

        # 1) 统计与列表口径一致
        s = stats()
        loaded = page.evaluate("() => trRuns.length")
        check(
            f"运行次数{total}" in s.replace(" ", ""),
            "顶部「运行次数」是全量而非首屏",
            f"后端 total={total} 首屏={loaded} 统计卡={s}",
        )
        check(
            "统计范围" in page.inner_text("#trScope"),
            "统计口径写明了范围",
            page.inner_text("#trScope"),
        )

        # 2) 筛选
        page.evaluate("() => { document.getElementById('trStatus').value = 'failed'; }")
        page.evaluate("() => trLoad()")
        page.wait_for_timeout(1500)
        statuses = page.evaluate("() => [...new Set(trRuns.map(r=>r.status))]")
        check(statuses == ["failed"], "状态筛选只留失败", str(statuses))
        check("当前筛选" in page.inner_text("#trScope"), "统计跟随筛选", page.inner_text("#trScope"))

        page.evaluate("() => { document.getElementById('trQ').value = '不可能匹配的词'; }")
        page.evaluate("() => trLoad()")
        page.wait_for_timeout(1500)
        empty = page.inner_text("#trList").strip()
        check("没有符合条件" in empty, "筛选无结果与「暂无」文案不同", repr(empty[:40]))
        page.evaluate(
            "() => { document.getElementById('trQ').value = ''; document.getElementById('trStatus').value = ''; }"
        )
        page.evaluate("() => trLoad()")
        page.wait_for_timeout(1500)

        # 3) 失败态覆盖统计
        page.evaluate("() => { window.__a = window.api; window.api = async () => { throw new Error('模拟中断'); }; }")
        page.evaluate("() => trLoad()")
        page.wait_for_timeout(900)
        check("统计不可用" in stats(), "列表失败时统计卡一并失败", stats())
        page.evaluate("() => { window.api = window.__a; }")
        page.evaluate("() => trLoad()")
        page.wait_for_timeout(1500)

        # 4) 标题可辨认
        title = page.evaluate("() => document.querySelector('#trList .t1').getAttribute('title')")
        shown = page.evaluate("() => document.querySelector('#trList .t1').textContent")
        check(bool(title) and len(title) > len(shown), "任务标题有全文提示", f"title={title!r}")
        check(shown.endswith("…"), "截断处有省略号", repr(shown))

        # 5) 打开一次运行
        page.evaluate("() => trSelect(trRuns[0].run_id)")
        page.wait_for_timeout(1500)
        main_txt = " ".join(page.inner_text("#trMain").split())
        check("运行概览" in main_txt, "能打开运行详情", main_txt[:80])
        check("$0.00000" not in main_txt, "成本不谎报 0 元", [l for l in main_txt.split("  ") if "成本" in l])
        check(page.evaluate("() => typeof trCopyJson === 'function'"), "有复制运行 JSON 的出口")

        check(not errors, "全程无脚本错误", str(errors[:3]))
        browser.close()

    return _RULER.finish()


if __name__ == "__main__":
    sys.exit(main())
