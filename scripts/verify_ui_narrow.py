"""第 19 轮：在真浏览器里验收「窄屏导航」。

靶子是**窄屏下入口失去可辨识性**这一类缺陷：
· 全部导航项的文字标签全被 CSS 隐藏，唯一的辨认手段是 `title` ——
  而 title 在触摸设备上不会弹出，手机上看到的就是一排没有名字的图形；
· 其中两个（索引问题、技能）的图标名 `link` / `zap` 根本不在 ICONS 表里，
  `ICONS[n]||''` 把它静默渲染成空 svg —— 连图形都没有；
· 三组图标被两个入口共用（clipboard / edit / usercheck），窄屏下无法区分。

覆盖：
· 全部导航项的图标都真的画出了图形（不是空 svg）；
· 390px 下点顶栏 ☰ → 侧栏展开成带文字的抽屉，全部标签可见；
· 三条收起路径：点导航项、点遮罩、按 Esc；
· 宽屏（>980px）：☰ 是**折叠入口**（点它侧栏收成 64px 图标条）、侧栏默认 240px、不存在抽屉展开态。

## 第 85 轮：尺子拿「旧事实」量新代码

本尺子原先把「这个站有多少页 / 多少分组」**写死在判据里**（`33` / `7`），
而 `NAV` 早已长到 **41 / 10**。实测（真浏览器，2026-10-18）：

    量了 64 条断言 · 57 通过 · 7 失败   →   退出码 1「失败」
    !! 宽屏 33 个标签全部可见   — 可见 41
    !! 宽屏 7 个分组名可见      — 实测 10
    !! 导航项 33 个             — 实测 41
    !! 逐页量覆盖了全部 33 页   — 实测 41 页
    !! 33 个文字标签全部可见    — 可见 41
    !! 7 个分组名全部可见       — 可见 10
    !! 33 个导航项都在 Tab 序列里且声明了 role

7 条全是**假失败**：页面一处毛病都没有，是**尺子自己抱着旧数字**。
这正是本项目反复吃亏的那条（第 66/78/79/80 轮同族）：
**「没量成」/「事实变了」不许与「被测对象有毛病」同形** —— 只不过这次
它换了个方向，从「尺子瞎了报绿」变成「尺子抱着旧数字报红」。

修法（判据同第 83/84 轮：**一个语义只许有一个来源**）：判据一律问页面自己的
`NAV` —— 走 `scripts/_ui_ruler.NAV_COUNT_JS` 这个**唯一出口**，不再写死数字；
另加两条**字面量地板**（`NAV_PAGES_FLOOR` / `NAV_GROUPS_FLOOR`）挡
「清单被静默删减」（渲染与清单一起缩时 `==` 照样成立）。
同族的写死数字还有几处（`models` / `auth` / `permissions` / `deeplink` 的
「`>= 33`」），本轮一并收口。

用法：先起服务（PORT=8098），再跑本脚本。
"""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts._ui_ruler import (  # noqa: E402
    NAV_COUNT_JS,
    Ruler,
    browser_stack,
    load_playwright,
    nav_click,
    require_service,
)

sync_playwright, _PW_NO_ENV = load_playwright()

#: 命令行面（第 128 轮 W66）：位置参数与 ``AF_BASE`` 同一语义（位置参数优先）；
#: 拼错的开关当场报错 —— 原先多余参数被静默忽略，``--self-chek`` 照样跑完。
BASE = next((a for a in sys.argv[1:] if not a.startswith("-")), None) or os.environ.get("AF_BASE", "http://127.0.0.1:8098")

_ARGS = {"prog": "verify_ui_narrow.py", "summary": "浏览器验收：窄屏宽度下的布局与触摸目标", "flags": (), "positional": 1}

if __name__ == "__main__":
    from _cli_guard import guard

    _rc = guard(sys.argv[1:], **_ARGS)
    if _rc is not None:
        sys.exit(_rc)
CHROME = r"C:\Users\admin\AppData\Local\ms-playwright\chromium-1124\chrome-win\chrome.exe"

#: 断言记进共享尺子（第 34 轮）。min_checks 是**下限**，取第 145 轮实测值 68：
#: 低于它说明这把尺子没量到东西（断言被删、循环提前退出、分支不再走到），
#: 那时「全绿」不可采信。（第 145 轮：手风琴判据把「41 条全可见」拆成
#: 「展开数 1..2」+「可见 == 展开分组里的条目」，宽屏与抽屉各一条 → 66 → 68。）
_RULER = Ruler("narrow", min_checks=68)

#: 《页面清单》与《分组清单》的**实测条数地板**（第 85 轮实测回填）。
#:
#: 本尺子原先把这两个数字**写死在判据里**（33 / 7），而 `NAV` 早已长到
#: 41 / 10 —— 于是它拿旧事实量新代码，7 条判据全报「失败」，退出码 1
#: 说的是「被测对象有毛病」，真相却是**事实变了**（第 85 轮实测，见文件头）。
#: 现在判据一律问页面自己的 `NAV`（`NAV_COUNT_JS` 是唯一出口）；
#: 这两条地板只挡一件事：**清单被静默删减**（渲染与清单一起缩，`==` 照样成立）。
#: 判据同 `verify_ui_walk` 的 `MIN_PAGES`（第 48 轮）。加页/删页时两者一起改。
#: 第 179 轮：导航照参考站重排（8 个一级项 / 21 个页面），地板同步实测值。
NAV_PAGES_FLOOR = 21
NAV_GROUPS_FLOOR = 8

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


READY = "() => typeof NAV === 'object' && typeof afSetNav === 'function' && !!document.querySelector('.nav-item')"

ICON_STATS = """() => {
    const items = [...document.querySelectorAll('.nav-item')];
    const blank = items.filter(el => {
        const svg = el.querySelector('.ico svg');
        return !svg || svg.children.length === 0;
    }).map(el => el.dataset.id);
    const dup = {};
    NAV.forEach(g => g.items.forEach(it => { (dup[it.ico] = dup[it.ico] || []).push(it.name); }));
    return {total: items.length, blank, reused: Object.entries(dup).filter(([, v]) => v.length > 1)};
}"""

DRAWER_STATE = """() => {
    const side = document.querySelector('.side');
    const labels = [...document.querySelectorAll('.nav-item')]
        .filter(el => [...el.children].some(c => !c.classList.contains('ico')
                                               && c.getBoundingClientRect().width > 0)).length;
    const gt = [...document.querySelectorAll('.nav-group > .gt > span:first-child')]
        .filter(el => el.getBoundingClientRect().width > 0).length;
    // 第 145 轮起侧栏是**全宽度手风琴**：最多两个分组同时展开，标签只应来自
    // 展开着的分组。判据从「41 个全可见」改成「可见 == 展开分组里的条目」，
    // 并单列展开分组数（必须是 1..2）——否则「全部收起」也会让等式成立。
    const openGroups = [...document.querySelectorAll('.nav-group:not(.collapsed)')];
    const expectedLabels = openGroups.reduce(
        (n, g) => n + g.querySelectorAll('.nav-item').length, 0);
    const mask = $('navMask');
    const btn = $('navToggle');
    return {
        open: side.classList.contains('open'),
        width: Math.round(side.getBoundingClientRect().width),
        labels,
        expectedLabels,
        openGroups: openGroups.length,
        groups: gt,
        maskShown: !!mask && getComputedStyle(mask).display !== 'none',
        expanded: btn ? btn.getAttribute('aria-expanded') : null,
        btnVisible: !!btn && btn.getBoundingClientRect().width > 0,
        btnW: btn ? Math.round(btn.getBoundingClientRect().width) : 0,
        btnH: btn ? Math.round(btn.getBoundingClientRect().height) : 0,
        btnSvg: !!btn && !!btn.querySelector('svg path'),
        navItemH: Math.round(document.querySelector('.nav-item').getBoundingClientRect().height),
        docOverflow: document.documentElement.scrollWidth - window.innerWidth,
    };
}"""

with browser_stack(_RULER) as p:
    browser = p.chromium.launch(executable_path=CHROME, args=["--no-proxy-server"])

    # ================= 1. 宽屏：一切照旧 =================
    print("== 1. 宽屏 1280×800：不应有任何变化 ==")
    wide = browser.new_page(viewport={"width": 1280, "height": 800})
    wide_errors = []
    wide.on("pageerror", lambda e: wide_errors.append(str(e)))
    wide.goto(BASE, wait_until="domcontentloaded")
    wide.wait_for_function(READY, timeout=20000)
    wide.wait_for_timeout(800)

    w = wide.evaluate(DRAWER_STATE)
    # ---- 《页面清单》的唯一来源（第 85 轮）：问页面自己的 `NAV`，不写死数字 ----
    # 上面两条是**字面量地板**，挡住「清单被静默删减」这一个洞；
    # 下面所有计数判据一律与 `navc` 比，页面加页/分组时**不用改本文件**。
    navc = wide.evaluate(NAV_COUNT_JS)
    check(navc["pages"] == NAV_PAGES_FLOOR,
          f"NAV 清单登记了 {NAV_PAGES_FLOOR} 个页面（地板：防清单被静默删减）",
          f"实测 {navc['pages']}")
    check(navc["groups"] == NAV_GROUPS_FLOOR,
          f"NAV 清单登记了 {NAV_GROUPS_FLOOR} 个分组（地板：防清单被静默删减）",
          f"实测 {navc['groups']}")
    check(w["width"] == 240, "宽屏侧栏仍是 240px", f"实测 {w['width']}")
    check(w["btnVisible"], "宽屏显示 ☰（折叠入口，照参考站顶栏左侧）")
    check(1 <= w["openGroups"] <= 2,
          "宽屏也遵守「最多两个分组展开」", f"展开 {w['openGroups']} 个")
    check(w["labels"] == w["expectedLabels"],
          f"宽屏可见标签 == 展开分组里的条目（{w['openGroups']} 组）",
          f"可见 {w['labels']} / 应有 {w['expectedLabels']}")
    check(w["groups"] == navc["visibleGroups"],
          f"宽屏 {navc['visibleGroups']} 个分组名可见", f"实测 {w['groups']}")
    check(w["navItemH"] <= 46, "宽屏导航项高度 45（参考站实测）", f"实测 {w['navItemH']}px")
    check(not w["open"], "宽屏不存在展开态")

    # 宽屏点 ☰（若存在）不应产生副作用；用 afSetNav 直接调也不能展开
    wide.evaluate("() => afSetNav(true)")
    wide.wait_for_timeout(250)
    check(not wide.evaluate("() => document.querySelector('.side').classList.contains('open')"),
          "宽屏下 afSetNav(true) 被媒体查询挡掉，不会展开")
    check(not wide_errors, "宽屏无 JS 报错", "; ".join(wide_errors[:3]))
    wide.close()

    # ================= 2. 窄屏：图标本身必须画得出来 =================
    print("\n== 2. 窄屏 390×844：图标与标签 ==")
    page = browser.new_page(viewport={"width": 390, "height": 844})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(BASE, wait_until="domcontentloaded")
    page.wait_for_function(READY, timeout=20000)
    page.wait_for_timeout(1000)

    stats = page.evaluate(ICON_STATS)
    check(stats["total"] == navc["visiblePages"],
          f"导航项 {navc['visiblePages']} 个", f"实测 {stats['total']}")
    check(not stats["blank"],
          f"{navc['visiblePages']} 个导航项图标都画出了图形（无空 svg）",
          f"空白图标: {stats['blank']}")
    check(not stats["reused"], "没有两个入口共用同一个图标（窄屏下才分得清）",
          f"复用: {stats['reused']}")

    closed = page.evaluate(DRAWER_STATE)
    check(closed["labels"] == 0, "收起态：文字标签确实不可见（这就是要解决的问题）",
          f"可见 {closed['labels']}")
    check(closed["width"] == 62, "收起态侧栏宽 62px", f"实测 {closed['width']}")
    check(closed["navItemH"] >= 38, "触摸目标已抬高到 ≥38px", f"实测 {closed['navItemH']}px")
    check(closed["docOverflow"] <= 0, "窄屏无横向溢出", f"溢出 {closed['docOverflow']}px")
    check(closed["btnVisible"], "窄屏显示展开侧栏的按钮")
    check(closed["btnSvg"], "按钮里是真图形（内联 SVG），不是 emoji 或文字")
    check(min(closed["btnW"], closed["btnH"]) >= 38,
          "展开按钮的触摸目标 ≥38px",
          f"实测 {closed['btnW']}x{closed['btnH']}")

    # ================= 2b. 窄屏顶栏：每个入口都必须摸得到 =================
    # 为什么单列一节：上面那条「窄屏无横向溢出」量的是**文档**，
    # 而顶栏溢出时 `.main{overflow:hidden}` 会把它裁掉——文档照样不溢出，
    # 断言照样绿，而「退出登录」已经点不到了（第 26 轮实测：390px 下顶栏
    # 要 564px 而只有 328px，`#afUserArea` 落在 395~538）。
    # **量错了对象，比不量更危险：它会给出一个「没问题」的结论。**
    #
    # 本组默认在「鉴权关闭」下跑，而鉴权关闭时 `#afUserArea` 整个是
    # `display:none`——顶栏最挤的那种形态（4 个入口）根本量不到。
    # 所以这里**主动把状态设成最挤的形态**，量完再还原。
    print("\n== 2b. 窄屏 390×844：顶栏每个入口都要能点到 ==")
    _saved = page.evaluate("() => ({auth: afAuthEnabled, user: afUser})")
    page.evaluate(
        """() => { afAuthEnabled = true;
            afUser = {username: 'probe', nickname: '探针', is_admin: true};
            afRenderUser(); }"""
    )
    page.wait_for_timeout(200)

    def topbar_report(pg):
        return pg.evaluate(
            """() => {
                const tb = document.querySelector('.topbar');
                const vw = window.innerWidth;
                const out = [];
                for (const c of tb.querySelectorAll('button, input, [onclick]')) {
                    const r = c.getBoundingClientRect();
                    const cs = getComputedStyle(c);
                    if (cs.display === 'none' || r.width === 0 || r.height === 0) continue;
                    const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
                    let hit = null;
                    if (cx >= 0 && cx <= vw) {
                        const e = document.elementFromPoint(cx, cy);
                        hit = e ? (e === c || c.contains(e) ? 'self'
                                  : (e.id || e.className || e.tagName)) : null;
                    }
                    out.push({name: c.id || c.textContent.trim().slice(0, 8) || c.className,
                              left: Math.round(r.left), right: Math.round(r.right), hit});
                }
                return {vw, controls: out, sw: tb.scrollWidth, cw: tb.clientWidth};
            }"""
        )

    try:
        for state, label in (("good", "正常态"), ("bad", "告警态")):
            page.evaluate(
                """(cls) => {
                    const el = document.getElementById('healthPill');
                    el.className = 'pill ' + cls;
                    el.innerHTML = '<span class="dot"></span><span class="hlabel">'
                                 + (cls === 'good' ? '运行正常' : '离线') + '</span>';
                    afSetAlert(cls !== 'good');
                }""",
                state,
            )
            page.wait_for_timeout(200)
            rep = topbar_report(page)
            check(rep["sw"] <= rep["cw"] + 1, f"{label}：顶栏无横向溢出",
                  f"scrollWidth={rep['sw']} clientWidth={rep['cw']}（溢出 {rep['sw'] - rep['cw']}px）")
            bad = [c for c in rep["controls"] if c["hit"] != "self"]
            check(not bad, f"{label}：顶栏每个入口都能点到",
                  "; ".join(f"{c['name']}({c['left']}~{c['right']})" for c in bad))
            # 断言「必需的几个还在」，而不是「数量 ≥ N」——
            # 数量断言在告警态会误报（那时搜索框是被**故意**收起来的，
            # 因为服务已经挂了，搜到的每个功能页都会是「加载失败」）。
            names = {c["name"] for c in rep["controls"]}
            need = {"navToggle", "afUserMenuBtn", "healthPill"}
            check(need <= names, f"{label}：必需入口都在顶栏上",
                  f"缺 {sorted(need - names)}（实际 {sorted(names)}）")
            if state == "good":
                check("gsearchInput" in names, "正常态搜索框还在（服务好的时候它有用）")
                h = page.evaluate(
                    "() => document.getElementById('gsearchInput').getBoundingClientRect().height"
                )
                check(h >= 34, "搜索框触摸目标 ≥34px", f"实测 {round(h, 1)}px")
            else:
                check("gsearchInput" not in names,
                      "告警态把搜索让了出去（空间留给告警：此刻搜到的功能页全是「加载失败」）")
            vis = page.evaluate("() => document.getElementById('healthPill').innerText.trim()")
            if state == "good":
                check(vis == "", "正常态健康指示收成圆点（空间就是这么省出来的）", f"innerText={vis!r}")
            else:
                check("离线" in vis or "异常" in vis,
                      "告警态健康指示展开文字（异常必须看得见）", f"innerText={vis!r}")

        check(page.evaluate(
            "() => getComputedStyle(document.getElementById('afUserMenuBtn')).display") != "none",
            "窄屏显示了账号菜单按钮")
        hidden = page.evaluate(
            """() => ['afUserName','afPwdBtn','afLoginBtn','afLogoutBtn']
                .filter(id => getComputedStyle(document.getElementById(id)).display !== 'none')"""
        )
        check(not hidden, "窄屏把那一排按钮收了起来（否则会和账号菜单叠在一起）",
              f"仍在显示: {hidden}")
        check(page.evaluate(
            "() => getComputedStyle(document.querySelector('.topbar .af-help-btn')).display") == "none",
            "窄屏收起了「查看快捷键」（触摸设备没有键盘）")
        ph = page.evaluate("() => document.getElementById('gsearchInput').placeholder")
        check("Ctrl" not in ph, "窄屏搜索提示语不提键盘快捷键", f"{ph!r}")

        # ---- 逐页量：**同一个顶栏，每个页面就是一种宽度** ----
        # 页面标题是顶栏里唯一长度不受控的元素（实测「对话」15px、「RAG 评估」31px）。
        # 第 26 轮第一次修完只量了默认页就收工，逐页一量才发现 360px 下
        # 「RAG 评估」「API 密钥」两页仍然溢出。**只量一页等于没量。**
        page.evaluate(
            """() => { const el = document.getElementById('healthPill');
                el.className = 'pill good';
                el.innerHTML = '<span class="dot"></span><span class="hlabel">运行正常</span>';
                afSetAlert(false); }"""
        )
        page.wait_for_timeout(150)
        ids = page.evaluate("() => Object.keys(pages)")
        offenders, widest = [], (0, "", "")
        for pid in ids:
            page.evaluate("(id) => showPage(id)", pid)
            page.wait_for_timeout(110)
            m = page.evaluate(
                """() => {
                    const tb = document.querySelector('.topbar');
                    const vw = window.innerWidth;
                    const bad = [];
                    for (const c of tb.querySelectorAll('button, input, [onclick]')) {
                        const r = c.getBoundingClientRect();
                        if (getComputedStyle(c).display === 'none' || r.width === 0) continue;
                        const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
                        let hit = null;
                        if (cx >= 0 && cx <= vw) {
                            const e = document.elementFromPoint(cx, cy);
                            hit = e ? (e === c || c.contains(e) ? 'self'
                                      : (e.id || e.className)) : null;
                        }
                        if (hit !== 'self') bad.push(c.id || c.textContent.trim().slice(0, 6));
                    }
                    const t = document.getElementById('pageTitle');
                    return {page: curPageId, title: t.textContent,
                            titleW: Math.round(t.getBoundingClientRect().width),
                            overflow: tb.scrollWidth - tb.clientWidth, bad};
                }"""
            )
            if m["titleW"] > widest[0]:
                widest = (m["titleW"], m["title"], m["page"])
            if m["overflow"] > 1 or m["bad"]:
                offenders.append(m)
        check(not offenders, f"{navc['pages']} 个页面逐个量，顶栏都装得下且入口都点得到",
              f"标题最宽 {widest[1]!r}({widest[0]}px)；出问题："
              + "; ".join(f"{m['page']}({m['title']}) 溢{m['overflow']}px 点不到{m['bad']}"
                          for m in offenders))
        check(len(ids) == navc["pages"], f"逐页量覆盖了全部 {navc['pages']} 页",
              f"实测 {len(ids)} 页")
        page.evaluate("() => showPage('chat')")
        page.wait_for_timeout(200)
    finally:
        page.evaluate(
            "(s) => { afAuthEnabled = s.auth; afUser = s.user; afRenderUser(); }", _saved
        )
        page.evaluate("() => { if (typeof afCheckHealth === 'function') afCheckHealth(); }")
        page.wait_for_timeout(300)

    # ================= 3. 点 ☰ 展开 =================
    print("\n== 3. 点顶栏 ☰ → 侧栏展开成带文字的抽屉 ==")
    page.click("#navToggle")
    page.wait_for_timeout(400)
    opened = page.evaluate(DRAWER_STATE)
    check(opened["open"], "侧栏进入展开态")
    check(opened["width"] >= 200, "侧栏展开到 ≥200px", f"实测 {opened['width']}px")
    check(1 <= opened["openGroups"] <= 2,
          "抽屉展开后仍最多两个分组展开", f"展开 {opened['openGroups']} 个")
    check(opened["labels"] == opened["expectedLabels"],
          f"抽屉里可见标签 == 展开分组里的条目（{opened['openGroups']} 组）",
          f"可见 {opened['labels']} / 应有 {opened['expectedLabels']}")
    check(opened["groups"] == navc["visibleGroups"],
          f"{navc['visibleGroups']} 个分组名全部可见", f"可见 {opened['groups']}")
    check(opened["maskShown"], "遮罩已铺开（提示内容被临时盖住）")
    check(opened["expanded"] == "true", "☰ 的 aria-expanded 变成 true")
    check(opened["docOverflow"] <= 0, "展开时仍无横向溢出", f"溢出 {opened['docOverflow']}px")

    # ================= 4. 收起路径之一：点导航项 =================
    print("\n== 4. 收起路径：点导航项 ==")
    nav_click(page, "kb")
    page.wait_for_timeout(600)
    after = page.evaluate(DRAWER_STATE)
    check(not after["open"], "点导航项后抽屉自动收起")
    check(not after["maskShown"], "遮罩同时撤掉")
    check(page.evaluate("() => curPageId") == "kb", "页面确实切到了知识库",
          f"curPageId={page.evaluate('() => curPageId')}")

    # ================= 5. 收起路径之二：按 Esc =================
    print("\n== 5. 收起路径：按 Esc ==")
    page.click("#navToggle")
    page.wait_for_timeout(300)
    page.keyboard.press("Escape")
    page.wait_for_timeout(300)
    esc = page.evaluate(DRAWER_STATE)
    check(not esc["open"], "Esc 收起抽屉")
    check(page.evaluate("() => curPageId") == "kb", "Esc 只收抽屉，不误切页面",
          f"curPageId={page.evaluate('() => curPageId')}")

    # ================= 6. 收起路径之三：点遮罩 =================
    print("\n== 6. 收起路径：点遮罩 ==")
    page.click("#navToggle")
    page.wait_for_timeout(300)
    page.click("#navMask", position={"x": 200, "y": 400})
    page.wait_for_timeout(300)
    masked = page.evaluate(DRAWER_STATE)
    check(not masked["open"], "点遮罩收起抽屉")
    check(not masked["maskShown"], "遮罩自身也隐藏")

    # ================= 7. 展开态下每个入口都能点进去 =================
    print("\n== 7. 展开态下逐个入口可点 ==")
    ids = page.evaluate("() => NAV.flatMap(g => g.items.map(i => i.id))")
    failed = []
    for pid in ids:
        page.evaluate("() => afSetNav(true)")
        page.wait_for_timeout(120)
        try:
            nav_click(page, pid, timeout=3000)
            page.wait_for_timeout(160)
            if page.evaluate("() => curPageId") != pid:
                failed.append(pid)
        except Exception as e:  # noqa: BLE001
            failed.append(f"{pid}:{type(e).__name__}")
    check(not failed, f"{len(ids)} 个入口在抽屉里都能点进去并切页", f"失败: {failed}")
    check(not page.evaluate("() => document.querySelector('.side').classList.contains('open')"),
          "逐个点完之后抽屉处于收起态")

    # ================= 8. 键盘也要能走完这条路 =================
    print("\n== 8. 键盘可达性 ==")
    page.evaluate("() => afSetNav(true)")
    page.wait_for_timeout(350)
    focused = page.evaluate(
        "() => { const a = document.activeElement;"
        "        return a && a.classList.contains('nav-item') ? a.dataset.id : null; }"
    )
    check(bool(focused), "展开后焦点自动落在导航项上", f"当前焦点={focused!r}")

    # 「审核」这一项在收起的分组里：display:none 的元素拿不到焦点，
    # 所以先展开它所在的分组，再走键盘（第 145 轮起宽屏/窄屏都是手风琴）。
    page.evaluate(
        "() => { const el = document.querySelector(\".nav-item[data-id='review']\");"
        "        const g = el && el.closest('.nav-group');"
        "        if (g && g.classList.contains('collapsed')) g.querySelector('.gt').click(); }"
    )
    page.wait_for_timeout(250)
    page.evaluate("() => document.querySelector(\".nav-item[data-id='review']\").focus()")
    page.keyboard.press("Enter")
    page.wait_for_timeout(400)
    check(page.evaluate("() => curPageId") == "review", "Enter 能激活导航项",
          f"curPageId={page.evaluate('() => curPageId')}")
    check(not page.evaluate("() => document.querySelector('.side').classList.contains('open')"),
          "键盘激活后抽屉收起")
    check(page.evaluate(
        "() => { const el = document.querySelector('.nav-item.active');"
        "        return el && el.getAttribute('aria-current') === 'page'; }"),
        "当前页带 aria-current=page（读屏能报出「你在这里」）")
    check(page.evaluate(
        "() => document.querySelectorAll('.nav-item[tabindex=\"0\"][role=\"button\"]').length")
        == navc["visiblePages"],
        f"{navc['visiblePages']} 个导航项都在 Tab 序列里且声明了 role")

    # ================= 9. 内容不许被无声裁掉 =================
    # 第 28 轮的系统性扫描（全部页面 × 1440/390，逐元素比 scrollWidth 与 clientWidth，
    # 再用 elementFromPoint 验证「看不见的是不是也点不到」）在 390px 下查出 38 处
    # 「自己裁掉内容」+ 36 处「越过裁剪祖先」，其中三处独立缺陷：
    #   · 侧栏提供商药丸：紧凑模式下本该隐藏，却被 ID 权重的规则压过而照常渲染，
    #     323.6px 塞进 62px 侧栏，且 scrollWidth==clientWidth 所以连省略号都没有；
    #   · 对话页模型下拉：写死 290px，比容器宽 3px，右缘被裁；
    #   · 工作流画布：302px 的容器装 596px 的内容，且没有任何平移能力，
    #     3 个节点里有 2 个既看不见也点不到。
    print("\n== 9. 窄屏 390×844：内容不许被无声裁掉 ==")
    # 第 200 轮：用户要求删掉侧栏底部的「提供商药丸」（#sideProvider），
    # 原来量它「紧凑模式下被隐藏 / 不越界」的两条判据失去被测对象，随之撤掉。
    page.evaluate("() => showPage('chat')")
    page.wait_for_timeout(400)

    sel = page.evaluate(
        """() => {
            const box = document.querySelector('.chatbox'), s = document.getElementById('chatModel');
            const b = box.getBoundingClientRect(), r = s.getBoundingClientRect();
            return {selL: r.left, selR: r.right, boxL: b.left, boxR: b.right,
                    boxScrollW: box.scrollWidth, boxClientW: box.clientWidth};
        }"""
    )
    check(sel["selR"] <= sel["boxR"] + 1 and sel["selL"] >= sel["boxL"] - 1,
          "对话页模型下拉不越出对话框",
          f"sel=[{sel['selL']:.0f},{sel['selR']:.0f}] box=[{sel['boxL']:.0f},{sel['boxR']:.0f}]")
    check(sel["boxScrollW"] <= sel["boxClientW"] + 1,
          "对话框没有横向溢出",
          f"scrollW={sel['boxScrollW']} clientW={sel['boxClientW']}")

    page.evaluate("() => showPage('workflows')")
    page.wait_for_timeout(900)
    wf = page.evaluate(
        """() => {
            const wrap = document.getElementById('wfWrap');
            const cv = document.getElementById('wfCanvas');
            const before = wrap.scrollLeft;
            const reach = [];
            for (const n of document.querySelectorAll('.wf-node')) {
                wrap.scrollLeft = n.offsetLeft - 10;
                const b = n.getBoundingClientRect();
                const cx = Math.round(b.left + Math.min(b.width - 8, 40));
                const cy = Math.round(b.top + b.height / 2);
                const el = document.elementFromPoint(cx, cy);
                reach.push({name: n.innerText.split('\\n')[0],
                            hit: !!(el && (el === n || n.contains(el)))});
            }
            wrap.scrollLeft = before;
            return {ox: getComputedStyle(wrap).overflowX,
                    wrapW: wrap.clientWidth, scrollW: wrap.scrollWidth,
                    cvW: cv.getBoundingClientRect().width, reach};
        }"""
    )
    check(wf["ox"] in ("auto", "scroll"), "工作流画布容器可横向滚动", f"overflow-x={wf['ox']}")
    check(wf["scrollW"] > wf["wrapW"], "画布内容撑开了可滚区域",
          f"scrollW={wf['scrollW']} clientW={wf['wrapW']}")
    check(wf["cvW"] > wf["wrapW"], "画布按节点范围撑开（不是写死 100%）",
          f"画布宽 {wf['cvW']:.0f}，容器 {wf['wrapW']}")
    _bad = [r["name"] for r in wf["reach"] if not r["hit"]]
    check(bool(wf["reach"]) and not _bad,
          "每个节点滚到之后都能点中（原来只有第一个可达）",
          f"{len(wf['reach'])} 个节点全部可点" if not _bad else f"点不到：{_bad}")

    page.evaluate("() => showPage('chat')")
    page.wait_for_timeout(300)

    check(not errors, "全程无 JS 报错", "; ".join(errors[:3]))
    browser.close()

sys.exit(_RULER.finish())
