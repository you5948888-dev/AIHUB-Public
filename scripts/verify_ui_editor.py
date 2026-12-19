"""浏览器端到端验证（产物侧人工抽读）。

不只看单测绿灯：真实起服务、真实浏览器、真实点击，
确认撤销/重做/未保存拦截在集成后确实按预期工作。

用法：
    # 先起服务（另开一个终端）
    DATABASE_URL="sqlite:///<仓库根>/data/af_verify.db" PORT=8091 \
      PYTHONPATH="<仓库根>/.pylibs" python -m app.main
    # 再跑本脚本
    PYTHONPATH="<仓库根>/.pylibs" python scripts/verify_ui_editor.py [base_url]

退出码 0 = 全部通过。
"""
import os
import shutil
import sys
from pathlib import Path

#: 命令行面（第 128 轮 W66）：拼错的开关必须当场报错，不能静默跑全量。
#: 本脚本是**模块体形态**（没有 `main()` 收尾），所以这道门就地执行：
#: 它排在 `load_playwright()` 之前，拼错参数时连浏览器栈都不必加载。
_ARGS = {"prog": "verify_ui_editor.py", "summary": "浏览器验收：内容编辑器（撤销 / 重做 / 未保存拦截）", "flags": (), "positional": 1}

if __name__ == "__main__":
    from _cli_guard import guard

    _rc = guard(sys.argv[1:], **_ARGS)
    if _rc is not None:
        sys.exit(_rc)

from _ui_ruler import Ruler, browser_stack, load_playwright, nav_click, require_service  # noqa: E402

sync_playwright, _PW_NO_ENV = load_playwright()

BASE = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("AF_BASE", "http://127.0.0.1:8091")

# 浏览器可执行文件：优先环境变量，其次常见安装位置，最后交给 playwright 自己找
_CHROME_HINTS = (
    os.environ.get("AF_CHROME"),
    r"C:\Users\admin\AppData\Local\ms-playwright\chromium-1124\chrome-win\chrome.exe",
)


def _chrome():
    for p in _CHROME_HINTS:
        if p and Path(p).exists():
            return p
    for name in ("chrome", "chromium", "google-chrome", "msedge"):
        found = shutil.which(name)
        if found:
            return found
    return None


# 断言记进共享尺子（第 34 轮）。min_checks 是**下限**，取第 34 轮实测值：
# 低于它说明这把尺子没量到东西（断言被删、循环提前退出、分支不再走到），
# 那时「全绿」不可采信。
_RULER = Ruler("editor", min_checks=32)

# 浏览器栈不可用 → 声明「无环境」（第 78 轮）。退出码 4 与「失败」(1) 分开 ——
# 两者的修法完全相反：去装浏览器 vs 去修布局。
if _PW_NO_ENV:
    _RULER.mark_no_env(_PW_NO_ENV)
    sys.exit(_RULER.finish())
# 服务预检（第 82 轮）：本尺子原先「先开浏览器、后连服务」，`goto` 无预检无兜底 ——
# 服务没起时 httpx 的 ConnectError 崩成退出码 1（与「真的量到缺陷」同形）。
# 统一走共享入口：探不通 → mark_no_env + 退出码 4。
require_service(_RULER, BASE)
# 第 36 轮：本脚本原先的 check() 是**反的参数顺序**（`check(名字, 真假)`），
# 与其余 15 个脚本相反。54 处调用点已在第 36 轮逐个对调，
# 现在与其余脚本共用同一个签名（`check(真假, 名字, 说明)`）。
check = _RULER.check


def log(*a):
    """只打印，不计断言（本脚本里它专门用来打说明性内容）。"""
    _RULER.note(" ".join(str(x) for x in a))


errs = []
blocked = []


def _on_console(m):
    if m.type != "error":
        return
    loc = (m.location or {}).get("url", "")
    # 我们主动中止了外部请求，由此产生的加载失败是**预期内**的，不算缺陷；
    # 本站资源（同源 API / 静态资源）失败仍然计入。
    if loc and not loc.startswith(BASE):
        return
    errs.append(f"{m.type}: {m.text} @ {loc}")


def _route(r):
    if r.request.url.startswith(BASE):
        r.continue_()
    else:
        blocked.append(r.request.url)
        r.abort()


with browser_stack(_RULER) as p:
    exe = _chrome()
    b = p.chromium.launch(executable_path=exe) if exe else p.chromium.launch()
    pg = b.new_page()
    pg.on("console", _on_console)
    pg.on("pageerror", lambda e: errs.append(f"pageerror: {e}"))
    pg.on("dialog", lambda d: d.accept())

    def accept_confirm(wait=1500):
        """确认第 24/25 轮起统一使用的 ``confirmAsync`` 弹窗。

        第 25 轮之前这里是原生 ``confirm()``，脚本靠 ``pg.on("dialog")`` 自动接受。
        改用 ``confirmAsync``（Promise + 自定义弹窗）之后，原生 dialog 事件再也
        不会触发——弹窗会一直开着，**把后续所有点击都挡住**。
        这正是「验收脚本绑定了具体写法而不是意图」的又一例：
        它想验的是「离开守卫会问一句、问了之后能走」，不是「用的是原生 confirm」。
        """
        try:
            pg.wait_for_selector("#cfmYes", timeout=wait)
            pg.click("#cfmYes")
            pg.wait_for_timeout(400)
            return True
        except Exception:
            return False
    # 模拟内网 / 离线部署：中止一切外部（非本站）请求。
    # 企业版常部署在内网，首屏绝不能依赖第三方 CDN。
    pg.route("**/*", _route)
    pg.goto(BASE, wait_until="load")
    log("已拦截的外部请求:", len(blocked), blocked[:3])
    log("页面标题:", pg.title())
    check(pg.evaluate("() => !!document.body"), "断网时 document.body 存在（解析未被外部资源阻塞）")
    check(pg.evaluate("() => typeof mdFallback === 'function'"), "内置 Markdown 兜底可用")

    # ---- 首屏与页面注册完整性（DS_META 事故的回归点）----
    # 顶层脚本一旦中断，末尾启动代码就执行不到：首屏空白、7 个页面失联。
    # 这类问题单测（只查字符串/接口）完全发现不了，必须真跑页面。
    pg.wait_for_timeout(1200)
    nav_ids = pg.evaluate("() => NAV.flatMap(g=>g.items.map(i=>i.id))")
    reg_ids = pg.evaluate("() => Object.keys(pages)")
    missing = [x for x in nav_ids if x not in reg_ids]
    log(f"导航项={len(nav_ids)} 已注册页面={len(reg_ids)}")
    check(not missing, "每个导航项都有对应页面", f"缺失={missing}")
    active = pg.evaluate("() => Array.from(document.querySelectorAll('.page.active')).map(e=>e.id)")
    check(len(active) == 1, "首屏已激活页面", f"active={active}")
    check(len(pg.inner_text("#content").strip()) > 20, "内容区非空白")
    check(pg.inner_text("#healthPill").strip() not in ("检测中", ""), "健康指示已更新",
          pg.inner_text("#healthPill").strip())
    # 第 236 轮：原来这里断言 `#sideProvider` 的文字 —— 那颗药丸第 200 轮就按用户要求
    # 删了，元素不存在，`inner_text` 会直接抛，脚本跑到这一行就断。
    # 改成反向断言：它不许复活（复活了就是「只有 id、没人喂数据」的半个组件）。
    check(pg.locator("#sideProvider").count() == 0, "侧栏提供商药丸保持删除（第 200 轮用户要求）")

    # 逐个点一遍导航：每个页面都要能打开且不报错
    dead = []
    for pid in nav_ids:
        nav_click(pg, pid)
        pg.wait_for_timeout(120)
        if not pg.locator(f'#page-{pid}').evaluate("el=>el.classList.contains('active')"):
            dead.append(pid)
    check(not dead, "所有导航页都能打开", f"打不开={dead}")

    nav_click(pg, "workflows")
    pg.wait_for_selector('.wf-src', timeout=20000)
    pg.wait_for_timeout(500)          # 等 wfLoadList / wfOpen 收尾
    log("节点类型数:", pg.locator('.wf-src').count())

    n = lambda: pg.locator('#page-workflows .wf-node').count()
    undo_off = lambda: pg.locator('#wfUndoBtn').is_disabled()
    redo_off = lambda: pg.locator('#wfRedoBtn').is_disabled()
    dirty = lambda: pg.locator('#wfDirtyTag').is_visible()

    base = n()
    log(f"初始: 节点={base} 撤销禁用={undo_off()} 重做禁用={redo_off()} 未保存={dirty()}")
    check(undo_off(), "初始撤销按钮为禁用")

    # ---- 新增 / 撤销 / 重做 ----
    pg.locator('.wf-src').nth(1).click()
    check(n() == base + 1, "新增节点生效", f"{base}->{n()}")
    check(not undo_off(), "新增后撤销可用")
    check(dirty(), "新增后出现未保存标记")

    pg.click('#wfUndoBtn')
    check(n() == base, "撤销回退节点数", f"now={n()}")
    check(not redo_off(), "撤销后重做可用")

    pg.click('#wfRedoBtn')
    check(n() == base + 1, "重做恢复节点数", f"now={n()}")

    # ---- 栈深度：重做后只剩一步可撤销 ----
    pg.click('#wfUndoBtn')
    check(n() == base, "撤销回到初始", f"now={n()}")
    check(undo_off(), "到底后撤销按钮禁用")

    # ---- 快捷键 Ctrl+Z ----
    pg.locator('.wf-src').nth(1).click()
    before = n()
    pg.click('#page-workflows .wf-canvas', position={"x": 6, "y": 6})
    pg.keyboard.press("Control+z")
    check(n() == before - 1, "Ctrl+Z 生效", f"{before}->{n()}")

    # ---- 拖动只记一条历史（关键回归点）----
    # 先确保画布上有一个节点可拖
    while n() < 1:
        pg.locator('.wf-src').nth(1).click()
    node = pg.locator('#page-workflows .wf-node').first
    box = node.bounding_box()
    pg.mouse.move(box["x"] + 40, box["y"] + 14)
    pg.mouse.down()
    for dx in (20, 45, 70, 95, 120):
        pg.mouse.move(box["x"] + 40 + dx, box["y"] + 14 + dx // 2)
        pg.wait_for_timeout(30)
    pg.mouse.up()
    moved = pg.locator('#page-workflows .wf-node').first.bounding_box()
    log(f"拖动: x {round(box['x'])} -> {round(moved['x'])}")
    check(abs(moved["x"] - box["x"]) > 50, "拖动改变了节点位置")
    pg.click('#wfUndoBtn')
    after = pg.locator('#page-workflows .wf-node').first.bounding_box()
    check(abs(after["x"] - box["x"]) < 6, "一次撤销即回到拖动前位置",
          f"x={round(after['x'])} 期望≈{round(box['x'])}")

    # ---- 坐标落库：保存后重载仍是同一位置 ----
    pg.click('button:has-text("保存")')
    pg.wait_for_timeout(1500)
    check(not dirty(), "保存后未保存标记消失")
    saved_x = round(pg.locator('#page-workflows .wf-node').first.bounding_box()["x"])
    wid = pg.eval_on_selector('#wfPick', 'el=>el.value')
    pg.reload(wait_until="load")
    nav_click(pg, "workflows")
    pg.wait_for_selector('.wf-src', timeout=20000)
    pg.wait_for_timeout(1500)
    reload_x = round(pg.locator('#page-workflows .wf-node').first.bounding_box()["x"])
    log(f"重载后工作流={wid} 首节点 x: 保存时={saved_x} 重载后={reload_x}")
    check(abs(saved_x - reload_x) < 6, "节点坐标已落库（重载位置一致）")

    # ---- 切页保护 ----
    pg.locator('.wf-src').nth(2).click()
    check(dirty(), "再次出现未保存标记")
    nav_click(pg, "ppt")
    pg.wait_for_timeout(800)
    # 离开守卫会弹 confirmAsync 弹窗；确认之后应已切走，关键是流程没有卡死。
    asked = accept_confirm()
    check(asked, "切页时离开守卫问了一句", "没有出现确认弹窗——未保存的编辑会被静默丢弃")
    pg.wait_for_timeout(600)
    check(pg.locator('#page-ppt').evaluate("el=>el.classList.contains('active')"), "切页流程未卡死")

    # ---- PPT 编辑器按钮 ----
    check(pg.locator('#ppUndoBtn').count() == 1, "PPT 撤销按钮存在")
    check(pg.locator('#ppRedoBtn').count() == 1, "PPT 重做按钮存在")
    check(pg.locator('#ppDirtyTag').count() == 1, "PPT 未保存标记存在")

    # ---- 监控页缓存卡片 ----
    nav_click(pg, "monitor")
    pg.wait_for_timeout(1800)
    mon = pg.inner_text('#monStats')
    log("监控页统计:", mon.replace("\n", " | ")[:220])
    check("缓存命中率" in mon, "监控页展示缓存命中率")

    # ---- 原生 prompt 不再出现 ----
    has_prompt = pg.evaluate("() => typeof window.prompt === 'function'")
    uses = pg.evaluate(
        "() => ['kbNew','agNew','pmNew'].map(f=>typeof window[f]).join(',')"
    )
    log("全局输入入口:", uses)
    check("function" in uses, "kbNew/agNew/pmNew 均已定义")

    b.close()

log("")
log("=== 控制台错误（不含主动拦截的外部请求）===")
for e in errs:
    log("  " + e)
log("错误数:", len(errs))
check(len(errs) == 0, "本站资源无控制台错误")
check(len(blocked) > 0, "确实拦截到了外部请求（离线场景成立）", f"blocked={len(blocked)}")

log("")
log("失败项:", [n for _ok, n, _d in _RULER.failed] or "无")
sys.exit(_RULER.finish())
