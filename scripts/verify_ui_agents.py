"""智能体编排页端到端验收（第 11 轮）。

为什么需要它：本轮的缺陷全都**不在单个函数里**，而在「界面 → 接口 → 运行时」
这条链的接缝上——单测各自都过，链路是断的。所以这里用真实浏览器 +
真实服务 + 真实数据，把链走通一遍。

两条踩过的坑（都写进脚本里了）：

1. **必须按 id 选智能体，不能按列表下标。** 列表排序是
   ``is_default desc, updated_at desc, id desc``，保存一次就会把它顶到最前，
   下标全部错位——上一版脚本因此误报「保存没生效」。
2. **必须等 boot 跑完再动手。** `pages` 注册在 `bootOnce()` 之前，
   而 boot 末尾会 `showPage('chat')`；只等 `pages` 存在就 showPage，
   会被 boot 顶掉，量到的是另一个页面。

用法：
    # 先起服务
    DATABASE_URL="sqlite:///<仓库根>/data/af_walk.db" PORT=8098 \
      PYTHONPATH="<仓库根>/.pylibs" python -m app.main
    # 再跑
    PYTHONPATH="<仓库根>/.pylibs" python scripts/verify_ui_agents.py [base_url]

退出码 0 = 全部通过。
"""

import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts._ui_ruler import Ruler, browser_stack, load_playwright, require_service  # noqa: E402

import httpx
sync_playwright, _PW_NO_ENV = load_playwright()

#: 命令行面（第 128 轮 W66）：位置参数与 ``AF_BASE`` 同一语义（位置参数优先）；
#: 拼错的开关当场报错 —— 原先多余参数被静默忽略，``--self-chek`` 照样跑完。
BASE = next((a for a in sys.argv[1:] if not a.startswith("-")), None) or os.environ.get("AF_BASE", "http://127.0.0.1:8098")

#: 参数门必须排在「无浏览器 / 服务未就绪」两次退出之前，否则拼错的开关会拿到
#: 退出码 4，把「参数错了」伪装成「没量成」。
_ARGS = {"prog": "verify_ui_agents.py", "summary": "浏览器验收：智能体页", "flags": (), "positional": 1}

if __name__ == "__main__":
    from _cli_guard import guard

    _rc = guard(sys.argv[1:], **_ARGS)
    if _rc is not None:
        sys.exit(_rc)
CHROME = r"C:\Users\admin\AppData\Local\ms-playwright\chromium-1124\chrome-win\chrome.exe"

# 断言记进共享尺子（第 34 轮）。min_checks 是**下限**，取第 34 轮实测值：
# 低于它说明这把尺子没量到东西（断言被删、循环提前退出、分支不再走到），
# 那时「全绿」不可采信。
_RULER = Ruler("agents", min_checks=18)

# 浏览器栈不可用 → 声明「无环境」（第 78 轮）。退出码 4 与「失败」(1) 分开 ——
# 两者的修法完全相反：去装浏览器 vs 去修布局。
if _PW_NO_ENV:
    _RULER.mark_no_env(_PW_NO_ENV)
    sys.exit(_RULER.finish())
check = _RULER.check


def api(path: str):
    r = httpx.get(f"{BASE}{path}", timeout=15, trust_env=False)
    r.raise_for_status()
    return r.json()


def main() -> int:
    # 服务没起 = **无环境**（退出码 4），不是「失败」也不是「尺子自检失败」（第 80 轮）。
    # 原先这里是 `print("服务未就绪…") + return 2` —— 而 2 是 `EXIT_SELF_CHECK_FAILED`
    # 的码，语义是「尺子坏了，这次的数字不可采信」，张冠李戴。
    require_service(_RULER, BASE)

    meta = api("/api/agents/meta")["data"]
    agents = api("/api/agents")["data"]["items"]

    with browser_stack(_RULER) as p:
        exe = CHROME if Path(CHROME).exists() else None
        kwargs = {"args": ["--no-proxy-server"]}
        browser = p.chromium.launch(executable_path=exe, **kwargs) if exe else p.chromium.launch(**kwargs)
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        errors: list[str] = []
        bad: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on(
            "response",
            lambda r: bad.append(f"{r.status} {r.request.method} {r.url}") if r.status >= 400 else None,
        )

        def open_agents():
            page.goto(BASE, wait_until="domcontentloaded")
            # 等 boot 跑完再动手（见文件头说明 2）
            page.wait_for_function(
                "() => typeof pages === 'object' && !!pages.agents"
                " && !!document.querySelector('.page.active')",
                timeout=20000,
            )
            page.evaluate("() => showPage('agents')")
            page.wait_for_timeout(2500)

        def select(agent_id):
            """按 id 选中——下标会因保存而错位。"""
            page.evaluate("(id) => agSelect(id)", agent_id)
            page.wait_for_timeout(700)

        open_agents()

        # 工具 chip 只在选中某个智能体后才渲染，先选一个单智能体
        first_single = next(a for a in agents if a["agent_type"] == "single")
        select(first_single["id"])

        # ---- 1. 工具清单口径与接口一致 ----
        chips = page.evaluate("() => Array.from(document.querySelectorAll('#agTools .ag-chip')).map(e=>e.dataset.name)")
        check(
            len(chips) == len(meta["tools"]),
            "工具 chip 数与接口一致",
            f"页面 {len(chips)} vs 接口 {len(meta['tools'])}",
        )
        check(set(chips) == {t["name"] for t in meta["tools"]}, "工具 chip 的名字与接口完全一致")

        # ---- 2. 自定义工具能挂 ----
        custom = [t["name"] for t in meta["tools"] if t.get("source") == "custom"]
        check(bool(custom), "接口列出了自定义工具", f"{custom}")
        check(all(c in chips for c in custom), "自定义工具出现在可勾选清单里", f"{custom}")

        # ---- 3. 每个 chip 都有说明（tooltip） ----
        tips = page.evaluate("() => Array.from(document.querySelectorAll('#agTools .ag-chip')).map(e=>e.title)")
        empty_tips = [chips[i] for i, t in enumerate(tips) if not t]
        check(not empty_tips, "每个工具 chip 都有说明", f"缺说明：{empty_tips}")

        # ---- 4. 失效的历史工具名被标出来 ----
        stale_ids = []
        for a in agents:
            select(a["id"])
            if page.evaluate(
                "() => { const w=document.getElementById('agTools')?.parentElement;"
                " return !!(w && /已失效/.test(w.innerText)); }"
            ):
                stale_ids.append(a["id"])
        check(bool(stale_ids), "历史遗留的失效工具名被显式标出", f"命中的智能体 {stale_ids}")

        # ---- 5. 多智能体解释了缺失的区块 ----
        multi = next((a for a in agents if a["agent_type"] == "multi"), None)
        if multi:
            select(multi["id"])
            text = page.evaluate("() => (document.getElementById('agMain')||{}).innerText || ''")
            check("不是功能缺失" in text, "多智能体说明了为何没有工具区块")
            check(
                not page.evaluate("() => !!document.getElementById('agTools')"),
                "多智能体确实不渲染工具区块（说明与实现一致）",
            )

        # ---- 6. 往返：勾选 → 保存 → 刷新 → 仍选中 ----
        target_agent = next(
            (a for a in agents if a["agent_type"] == "single" and len(a.get("tools") or []) < 3),
            first_single,
        )
        select(target_agent["id"])
        before = page.evaluate(
            "() => Array.from(document.querySelectorAll('#agTools .ag-chip.on')).map(e=>e.dataset.name)"
        )
        target_tool = page.evaluate(
            "() => { const el=[...document.querySelectorAll('#agTools .ag-chip')]"
            ".find(e=>!e.classList.contains('on')); if(!el) return null; el.click(); return el.dataset.name; }"
        )
        page.evaluate("() => { agSave(); }")
        page.wait_for_timeout(1500)
        open_agents()
        select(target_agent["id"])
        after = page.evaluate(
            "() => Array.from(document.querySelectorAll('#agTools .ag-chip.on')).map(e=>e.dataset.name)"
        )
        check(
            target_tool is not None and target_tool in after,
            "勾选工具 → 保存 → 刷新后仍然选中",
            f"勾了 {target_tool}，刷新后选中 {after}",
        )
        check(
            sorted(set(before) | {target_tool}) == sorted(set(after)),
            "往返后勾选集合与保存前一致",
            f"前 {before}+{target_tool} / 后 {after}",
        )

        # ---- 7. 搜索过滤（第 161 轮起列表是表格：#agTb tr；按应用名称过滤）----
        total_items = page.evaluate("() => document.querySelectorAll('#agTb tr').length")
        first_name = page.evaluate("() => ((document.querySelector('#agTb tr td')||{}).innerText||'').trim()")
        kw = first_name[:2] if first_name else "绝不存在的名字"
        page.fill("#agSearch", kw)
        page.wait_for_timeout(400)
        filtered = page.evaluate("() => document.querySelectorAll('#agTb tr').length")
        check(1 <= filtered <= total_items, "搜索能过滤列表", f"{total_items} → {filtered}")
        page.fill("#agSearch", "绝不可能匹配的字符串")
        page.wait_for_timeout(400)
        empty_text = page.evaluate("() => (document.getElementById('agTb')||{}).innerText || ''")
        check("没有匹配" in empty_text, "搜不到时说明是「没有匹配」而非「暂无」")
        page.fill("#agSearch", "")
        page.wait_for_timeout(400)

        # ---- 8. 新建 / 删除（脚本自清，避免重复跑时重名） ----
        temp_name = f"走查临时智能体{int(time.time())}"
        page.evaluate("() => agNew()")
        page.wait_for_timeout(500)
        page.evaluate(
            "(name) => { const el=document.getElementById('fm_name');"
            " if(el){ el.value=name; el.dispatchEvent(new Event('input')); } }",
            temp_name,
        )
        page.evaluate("() => { const b=document.getElementById('fmOk'); if(b) b.click(); }")
        page.wait_for_timeout(1500)
        created = page.evaluate(
            "(n) => ((document.getElementById('agTb')||{innerText:''}).innerText).includes(n)",
            temp_name,
        )
        check(created, "新建的智能体出现在列表里", temp_name)

        if created:
            new_id = next(
                (a["id"] for a in api("/api/agents")["data"]["items"] if a["name"] == temp_name),
                None,
            )
            if new_id:
                select(new_id)
                # 注意：`agDelete()` 会 await 确认弹窗的 Promise。
                # 写成 `() => agDelete()` 会让 evaluate 一直等这个 Promise，
                # 而弹窗要等脚本去点——死锁。用块体不返回 Promise。
                page.evaluate("() => { agDelete(); }")
                page.wait_for_timeout(600)
                check(page.evaluate("() => !!document.getElementById('cfmYes')"), "删除前有二次确认弹窗")
                page.evaluate("() => { const b=document.getElementById('cfmYes'); if(b) b.click(); }")
                page.wait_for_timeout(1500)
                check(
                    page.evaluate(
                        "(n) => !((document.getElementById('agTb')||{innerText:''}).innerText).includes(n)",
                        temp_name,
                    ),
                    "确认删除后列表里不再有它",
                )
            else:
                check(False, "新建后能从接口查到它")

        # ---- 9. 可疑文案与错误 ----
        page.wait_for_timeout(300)
        body = page.evaluate("() => (document.getElementById('content')||{}).innerText || ''")
        suspects = [s for s in ("undefined", "NaN", "[object Object]", "加载失败", "获取失败") if s in body]
        check(not suspects, "页面正文没有可疑文案", f"{suspects}")
        check(not errors, "没有脚本错误", f"{errors[:3]}")
        check(not bad, "没有失败请求", f"{bad[:3]}")

        browser.close()

    print("\n=== 汇总 ===")
    failed = [n for _ok, n, _d in _RULER.failed]
    print(json.dumps({"total": _RULER.total, "failed": failed}, ensure_ascii=False))
    return _RULER.finish()


if __name__ == "__main__":
    sys.exit(main())
