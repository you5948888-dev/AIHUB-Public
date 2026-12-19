"""第 20 轮：在真浏览器里验收「系统管理」6 页（§8 整表走查）。

这 6 页（监控 / 用量分析 / 企业治理 / 用户与权限 / 系统设置 / API 密钥）
此前从未做过 §8 整表走查，而文档里写着「§8 整表走查已覆盖全部功能」。
走查出的四组缺陷共同点是：**界面给出了一个错误的事实**。

覆盖：
· 主题配置页（原「系统设置」）：第 195 轮按参考站换成外观配置，量的是
  「色板 / 组件预览 / 上传禁用 / 日历」有没有摆齐（原来那 9 条「读失败不许
  说成未配置」的断言已随页面一起撤掉 —— 那一页不再读接口）；
· 用户与权限 / API 密钥：失败时元信息行必须改口，不能留着「共 N 个」这种
  看起来正常的数字（第 9 轮 PPT 页的 ppMeta 是同一个病）；
· 用量分析：失败时统计卡 / 两个分布 / 计价说明一律进入失败态，不留旧数字；
· 系统监控：有刷新入口、有时间戳、进页面会重新取数；
· `registerPage` 的 refresh 参数真的接上了（原来 showPage 读的 `p.refresh`
  永远 undefined —— 死分支，33 个页面全部只取一次数）。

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

_ARGS = {"prog": "verify_ui_admin.py", "summary": "浏览器验收：管理页（用户 / 权限）", "flags": (), "positional": 1}

if __name__ == "__main__":
    from _cli_guard import guard

    _rc = guard(sys.argv[1:], **_ARGS)
    if _rc is not None:
        sys.exit(_rc)
CHROME = r"C:\Users\admin\AppData\Local\ms-playwright\chromium-1124\chrome-win\chrome.exe"

FAIL = "async () => { throw new Error('模拟：接口不可达'); }"
RESTORE = "() => { window.api = window.__realApi; }"

# 断言记进共享尺子（第 34 轮）。min_checks 是**下限**，取第 34 轮实测值：
# 低于它说明这把尺子没量到东西（断言被删、循环提前退出、分支不再走到），
# 那时「全绿」不可采信。
_RULER = Ruler("admin", min_checks=34)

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


def txt(page, sel):
    return " ".join(page.evaluate("(s) => (document.querySelector(s)||{}).innerText || ''", sel).split())


def wait_ready(page, sel, timeout=15000):
    """等到该容器不再显示「加载中」——不这么等，就会与在途请求赛跑。"""
    page.wait_for_function(
        """(s) => {
            const el = document.querySelector(s);
            if (!el) return false;
            const t = (el.innerText || '').trim();
            return t && !t.includes('加载中');
        }""",
        arg=sel,
        timeout=timeout,
    )


with browser_stack(_RULER) as p:
    browser = p.chromium.launch(executable_path=CHROME, args=["--no-proxy-server"])
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    reqs, errors = [], []
    page.on("request", lambda r: reqs.append(r.url))
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(BASE, wait_until="domcontentloaded")
    page.wait_for_function(
        "() => typeof showPage === 'function' && !!pages.settings", timeout=20000
    )
    page.evaluate("() => { window.__realApi = api; }")
    page.wait_for_timeout(600)

    # ================= 1. registerPage 的 refresh 真的接上了 =================
    print("== 1. registerPage 的 refresh 参数 ==")
    reg = page.evaluate(
        """() => {
            const want = ['monitor','analytics','enterprise','users','apikeys','settings'];
            return Object.fromEntries(want.map(id => [id, typeof (pages[id]||{}).refresh]));
        }"""
    )
    missing = [k for k, v in reg.items() if v != "function"]
    check(not missing, "系统管理 6 页都登记了 refresh（离开再回来会重新取数）",
          f"缺: {missing}")

    # ================= 2. 主题配置页：版式与开关 =================
    # 第 195 轮：这一页从「模型配置表 + 服务信息」换成参考站的外观配置
    # （系统主题色 / 导航选中色 / logo 与背景上传 / logo 名称 / 首页标题 / AI 配置，
    #   右栏是 8 段组件预览）。原来那 9 条「读失败不许说成未配置」的断言失去被测对象，
    # 已随用例一并删除；这里改成量新页面**摆没摆齐**。
    print("\n== 2. 主题配置页：版式与开关 ==")
    page.evaluate("() => showPage('settings')")
    page.wait_for_function(
        "() => document.querySelectorAll('#thmPrimary .thm-c').length === 6", timeout=15000
    )
    thm = page.evaluate(
        """() => ({
            primary: document.querySelectorAll('#thmPrimary .thm-c').length,
            nav: document.querySelectorAll('#thmNav .thm-c').length,
            secs: document.querySelectorAll('.thm-sec').length,
            ups: [...document.querySelectorAll('.thm-up')].map(b => b.disabled),
            robots: document.querySelectorAll('#thmRobots .thm-rbi').length,
            cal: document.querySelectorAll('#thmCal .thm-cal-tb th').length,
        })"""
    )
    check(thm["primary"] == 6 and thm["nav"] == 6, "两组色板各 6 颗（参考站实测）", str(thm))
    check(thm["secs"] == 8, "组件预览 8 段一段不少", str(thm["secs"]))
    check(bool(thm["ups"]) and all(thm["ups"]), "两个上传框都禁用（后端无上传接口）", str(thm["ups"]))
    check(thm["robots"] == 7, "AI 配置 6 个预置头像 + 1 个禁用加号", str(thm["robots"]))
    check(thm["cal"] == 7, "日历是 7 列（日一二三四五六）", str(thm["cal"]))

    # ================= 3. 列表页元信息行必须改口 =================
    print("\n== 3. 列表页元信息行（失败时不许留着「共 N」）==")
    for pid, fn, meta, tb in (
        ("users", "usLoad()", "usMeta", "usTb"),
        ("apikeys", "akLoad()", "akMeta", "akTb"),
    ):
        page.evaluate("(id) => showPage(id)", pid)
        wait_ready(page, f"#{tb}")
        before = page.evaluate("(s) => document.querySelector(s).textContent", f"#{meta}")
        check("共" in before, f"[{pid}] 正常态元信息行报数", repr(before))
        page.evaluate(f"() => {{ window.api = {FAIL}; }}")
        page.evaluate(f"() => {fn}")
        page.wait_for_timeout(800)
        after = page.evaluate("(s) => document.querySelector(s).textContent", f"#{meta}")
        check("失败" in after, f"[{pid}] 失败态元信息行改口", repr(after))
        check("共" not in after, f"[{pid}] 失败态不再留着「共 N」这种正常数字", repr(after))
        check("重试" in txt(page, f"#{tb}"), f"[{pid}] 表体给了重试按钮")
        page.evaluate(RESTORE)
        page.evaluate(f"() => {fn}")
        wait_ready(page, f"#{tb}")
        check("共" in page.evaluate("(s) => document.querySelector(s).textContent", f"#{meta}"),
              f"[{pid}] 重试后元信息行恢复")

    # ================= 4. 用量分析：失败态不留旧数字 =================
    print("\n== 4. 用量分析页：失败态不留旧数字 ==")
    page.evaluate("() => showPage('analytics')")
    wait_ready(page, "#anStats")
    before = txt(page, "#anStats")
    check("运行次数" in before, "正常态统计卡有数据", before[:50])
    page.evaluate(f"() => {{ window.api = {FAIL}; }}")
    page.evaluate("() => anLoad()")
    page.wait_for_timeout(900)
    after = txt(page, "#anStats")
    check("加载失败" in after, "统计卡进入失败态", after[:60])
    check("运行次数" not in after, "统计卡不再保留旧数字")
    check("加载失败" in txt(page, "#anStrategy"), "策略分布进入失败态")
    check("加载失败" in txt(page, "#anModel"), "模型分布进入失败态")
    check("失败" in page.evaluate("() => $('anNote').textContent"), "计价说明改口",
          repr(page.evaluate("() => $('anNote').textContent")))
    check("失败" in page.evaluate("() => $('anMsg').textContent"), "顶部状态行说失败",
          repr(page.evaluate("() => $('anMsg').textContent")))
    check("重试" in after, "统计卡给了重试按钮")
    page.evaluate(RESTORE)
    page.evaluate("() => anLoad()")
    wait_ready(page, "#anStats")
    check("运行次数" in txt(page, "#anStats"), "重试后统计卡恢复")

    # ================= 5. 系统监控：刷新入口 + 时间戳 + 进页面取数 =================
    print("\n== 5. 系统监控页 ==")
    page.evaluate("() => showPage('monitor')")
    wait_ready(page, "#monStats")
    info = page.evaluate(
        """() => ({
            buttons: [...pages.monitor.el.querySelectorAll('button')].map(b => b.innerText.trim()),
            msg: $('monMsg').textContent,
        })"""
    )
    check("刷新" in info["buttons"], "页面上有刷新按钮", str(info["buttons"]))
    check("更新于" in info["msg"], "写出了「数据是什么时候的」", repr(info["msg"]))
    n0 = len([u for u in reqs if u.endswith("/metrics")])
    page.click(".page#page-monitor button:has-text('刷新')")
    page.wait_for_timeout(1200)
    n1 = len([u for u in reqs if u.endswith("/metrics")])
    check(n1 > n0, "点刷新真的重新取数", f"{n0} → {n1}")
    page.evaluate("() => showPage('analytics')")
    page.wait_for_timeout(400)
    page.evaluate("() => showPage('monitor')")
    page.wait_for_timeout(1500)
    n2 = len([u for u in reqs if u.endswith("/metrics")])
    check(n2 > n1, "离开再回来会重新取数（refresh 生效）", f"{n1} → {n2}")
    page.evaluate(f"() => {{ window.api = {FAIL}; }}")
    page.evaluate("() => monLoad()")
    page.wait_for_timeout(900)
    check("加载失败" in txt(page, "#monStats"), "失败态监控卡显示失败",
          txt(page, "#monStats")[:50])
    check(page.evaluate("() => $('monMsg').textContent") == "",
          "失败时不留下「更新于 …」这种会骗人的时间戳")
    page.evaluate(RESTORE)

    # ================= 6. 企业治理：切标签会重新取数 =================
    print("\n== 6. 企业治理页 ==")
    page.evaluate("() => showPage('enterprise')")
    wait_ready(page, "#entOver")
    m0 = len([u for u in reqs if "enterprise/metrics" in u])
    page.evaluate("() => document.querySelector('#entSeg button[data-p=\"sub-ent-rl\"]').click()")
    page.wait_for_timeout(900)
    page.evaluate("() => document.querySelector('#entSeg button[data-p=\"sub-ent-over\"]').click()")
    page.wait_for_timeout(900)
    m1 = len([u for u in reqs if "enterprise/metrics" in u])
    check(m1 > m0, "切回「总览」会重新取指标", f"{m0} → {m1}")
    page.evaluate("() => showPage('analytics')")
    page.wait_for_timeout(400)
    page.evaluate("() => showPage('enterprise')")
    page.wait_for_timeout(1500)
    m2 = len([u for u in reqs if "enterprise/metrics" in u])
    check(m2 > m1, "离开再回来会重新取当前标签的数（refresh 生效）", f"{m1} → {m2}")

    check(not errors, "全程无 JS 报错", "; ".join(errors[:3]))
    browser.close()

sys.exit(_RULER.finish())
