"""第 22 轮：在真浏览器里验收「索引问题」页的勾选与搜索。

这一页此前有三个缺陷（取证：真浏览器 + 真服务）：
· **勾选只存在 DOM 里** —— ``iqLoad`` 整块重建 tbody，翻页 / 排序 / 搜索 /
  单条启停 / 批量生成跑完都会把它静默抹掉（实测：勾 2 条 → 重渲染 → 0 条，
  列表仍有 6 行），再点「批量删除」只得到「请先勾选条目」；
· **搜索框无防抖** —— 敲 6 个字符发 6 次请求；
· **筛选时不重置分页偏移** —— 在第 2 页搜一个只在第 1 页出现的词会得到空
  （实测：offset=50 + 有匹配的关键词 → 0 行；offset=0 → 1 行）。

本脚本验收修复后的行为：
· 勾选后任何一次重渲染都保得住，批量条显示「已选 N 条」，全选框半选态正确；
· 搜索框敲 6 个字符只发 1 次请求，且偏移归零；
· 「编辑」走详情接口，不再因「列表只返回 100 条」而报「未找到该条目」；
· 批量删除成功后选择被清空。

**第 85 轮修补**：③④ 的探针原先探的是 ``window.__iqPage`` —— 那是本页
**第 76 轮就删掉**的「自制分页」状态对象（那一轮把表尾统一到共享 ``pagerBar``）。
探针于是一直在**引用一个不存在的符号**：③ 直接抛
``Cannot set properties of undefined (setting 'offset')``，脚本红在「尺子坏了」上，
而不是红在「被测对象有毛病」上 —— 门 D 连跑 8 轮都没抓到这条，因为本机那时
跑不了浏览器（第 85 轮才发现**其实能跑**）。
现在改为探**唯一来源** ``PAGER[IQ_PAGER_KEY]``（共享 ``pagerBar`` 的真状态）。

用法：先起服务（PORT=8098），再跑本脚本。
"""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts._ui_ruler import Ruler, browser_stack, load_playwright, require_service  # noqa: E402

import httpx
sync_playwright, _PW_NO_ENV = load_playwright()

#: 命令行面（第 128 轮 W66）：位置参数与 ``AF_BASE`` 同一语义（位置参数优先）；
#: 拼错的开关当场报错 —— 原先多余参数被静默忽略，``--self-chek`` 照样跑完。
BASE = next((a for a in sys.argv[1:] if not a.startswith("-")), None) or os.environ.get("AF_BASE", "http://127.0.0.1:8098")

_ARGS = {"prog": "verify_ui_iq.py", "summary": "浏览器验收：索引问题页", "flags": (), "positional": 1}

if __name__ == "__main__":
    from _cli_guard import guard

    _rc = guard(sys.argv[1:], **_ARGS)
    if _rc is not None:
        sys.exit(_rc)
CHROME = r"C:\Users\admin\AppData\Local\ms-playwright\chromium-1124\chrome-win\chrome.exe"

# 断言记进共享尺子（第 34 轮）。min_checks 是**下限**，取第 34 轮实测值：
# 低于它说明这把尺子没量到东西（断言被删、循环提前退出、分支不再走到），
# 那时「全绿」不可采信。
_RULER = Ruler("iq", min_checks=16)

# 浏览器栈不可用 → 声明「无环境」（第 78 轮）。退出码 4 与「失败」(1) 分开 ——
# 两者的修法完全相反：去装浏览器 vs 去修布局。
if _PW_NO_ENV:
    _RULER.mark_no_env(_PW_NO_ENV)
    sys.exit(_RULER.finish())
check = _RULER.check

# 服务没起 → 声明「无环境」（退出码 4）（第 80 轮）。**本文件原先没有这道预检**：
# 紧接着的 `with httpx.Client(...)` 就是第一个请求，连不上时它抛 ConnectError →
# 退出码 1，与「尺子真的量到了缺陷」同形（而修法完全相反）。
require_service(_RULER, BASE)


SEED = "\n".join(f"第 22 轮验收问题 {i} ||| 第 22 轮验收内容 {i}" for i in range(1, 7))
with httpx.Client(trust_env=False, timeout=30) as c:
    r = c.post(f"{BASE}/api/knowledge-base/index-questions/import", json={"text": SEED})
    print(f"播撒数据：{r.status_code} {r.json().get('message', '')}")


def reset_list(page):
    page.evaluate("() => { const s = document.querySelector('#iqSearch'); if (s) s.value = ''; }")
    page.evaluate("() => iqLoad()")
    page.wait_for_function(
        "() => document.querySelectorAll('[data-iqsel]').length > 0", timeout=20000
    )


with browser_stack(_RULER) as p:
    b = p.chromium.launch(executable_path=CHROME, args=["--no-proxy-server"])
    ctx = b.new_context(viewport={"width": 1440, "height": 900})
    page = ctx.new_page()
    reqs = []
    page.on(
        "request",
        lambda r: reqs.append(r.url)
        if "/index-questions?" in r.url or r.url.endswith("/index-questions")
        else None,
    )

    page.goto(BASE, wait_until="domcontentloaded")
    page.wait_for_function("() => typeof curPageId !== 'undefined' && !!curPageId", timeout=25000)
    page.evaluate("() => showPage('indexQuestions')")
    page.wait_for_function("() => curPageId === 'indexQuestions'", timeout=25000)
    reset_list(page)

    print()
    print("=" * 72)
    print("① 勾选后重渲染：选择保得住，且界面说得出「已选几条」")
    print("=" * 72)
    res = page.evaluate(
        """() => {
            document.querySelector('[data-iqsel]').click();
            const second = document.querySelectorAll('[data-iqsel]')[1];
            second.click();
            return { sel: iqSelected().length, bar: ($('iqSelCount')||{}).textContent || '' };
        }"""
    )
    check(res["sel"] == 2, "勾选 2 条后 iqSelected() 读到 2", f"实际 {res['sel']}")
    check(res["bar"] == "已选 2 条", "批量条显示已选数量", f"{res['bar']!r}")

    page.evaluate("() => iqLoad()")   # 真实的整块重建
    page.wait_for_timeout(1200)
    after = page.evaluate(
        """() => ({
            sel: iqSelected().length,
            domChecked: [...document.querySelectorAll('[data-iqsel]')].filter(e => e.checked).length,
            rows: document.querySelectorAll('[data-iqsel]').length,
            bar: ($('iqSelCount')||{}).textContent || '',
        })"""
    )
    check(after["rows"] >= 6, "列表本身还在（不是被筛空）", f"{after['rows']} 行")
    check(after["sel"] == 2, "重渲染后 iqSelected() 仍是 2", f"实际 {after['sel']}")
    check(after["domChecked"] == 2, "重渲染后 checkbox 回填了勾选", f"实际 {after['domChecked']}")
    check(after["bar"] == "已选 2 条", "重渲染后批量条同步", f"{after['bar']!r}")

    print()
    print("=" * 72)
    print("② 全选框的半选态")
    print("=" * 72)
    half = page.evaluate(
        """() => {
            const box = document.querySelector('#page-indexQuestions thead input[type=checkbox]');
            const before = { indeterminate: box.indeterminate, checked: box.checked };
            iqSelAll(true);
            const allSel = { indeterminate: box.indeterminate, checked: box.checked, n: iqSelected().length };
            iqClearSel();
            return { before: before, allSel: allSel, cleared: iqSelected().length };
        }"""
    )
    check(half["before"]["indeterminate"] is True and half["before"]["checked"] is False,
          "部分勾选时全选框是半选态", str(half["before"]))
    check(half["allSel"]["checked"] is True and half["allSel"]["indeterminate"] is False,
          "全选后全选框为选中且非半选", str(half["allSel"]))
    check(half["cleared"] == 0, "「清空选择」真的清空了")

    print()
    print("=" * 72)
    print("③ 搜索框：防抖 + 偏移归零")
    print("=" * 72)
    # 探**真状态**：第 76 轮后 offset 活在共享 pagerBar 的 PAGER[key] 里
    # （`window.__iqPage` 已随自制分页一起删掉，见文件头「第 85 轮修补」）。
    page.evaluate("() => { PAGER[IQ_PAGER_KEY].offset = 50; }")
    before = len(reqs)
    page.evaluate("() => { document.querySelector('#iqSearch').value = ''; }")
    page.click("#iqSearch")
    for ch in "abcdef":
        page.type("#iqSearch", ch, delay=60)
    page.wait_for_timeout(1500)
    got = len(reqs) - before
    check(got == 1, "敲 6 个字符只发 1 次请求（修复前 6 次）", f"{got} 次")
    off = page.evaluate("() => PAGER[IQ_PAGER_KEY].offset")
    check(off == 0, "搜索后分页偏移归零（修复前停在 50）", f"offset={off}")

    print()
    print("=" * 72)
    print("④ 有匹配的关键词在第 2 页也能搜到")
    print("=" * 72)
    page.evaluate("() => { PAGER[IQ_PAGER_KEY].offset = 50; document.querySelector('#iqSearch').value = ''; }")
    page.evaluate("() => iqSearch()")
    page.wait_for_timeout(800)
    page.evaluate("() => { document.querySelector('#iqSearch').value = '第 22 轮验收问题 3'; }")
    page.evaluate("() => iqSearch()")
    page.wait_for_timeout(1200)
    hits = page.evaluate("() => document.querySelectorAll('[data-iqsel]').length")
    check(hits >= 1, "关键词命中了条目（修复前 offset=50 会得到 0 行）", f"{hits} 行")

    print()
    print("=" * 72)
    print("⑤ 「编辑」走详情接口，不依赖「列表前 100 条」")
    print("=" * 72)
    edit_reqs = []
    page.on("request", lambda r: edit_reqs.append(r.url) if "/index-questions/" in r.url else None)
    page.evaluate("() => { document.querySelector('#iqSearch').value = ''; }")
    page.evaluate("() => iqSearch()")
    page.wait_for_timeout(1000)
    first_id = page.evaluate("() => document.querySelector('[data-iqsel]').dataset.iqsel")
    page.evaluate("(id) => iqEdit(parseInt(id, 10))", first_id)
    page.wait_for_timeout(1200)
    modal = page.evaluate("() => (document.querySelector('#modalBody')||{}).innerText || ''")
    # 问题原文在 <input value> 里，**不会**出现在 innerText 里（第一次就栽在这）。
    filled = page.evaluate("() => (document.querySelector('#iqFQ')||{}).value || ''")
    check(f"index-questions/{first_id}" in " ".join(edit_reqs),
          "点「编辑」请求的是按 id 的详情接口", f"id={first_id}")
    check("第 22 轮验收问题" in filled, "编辑表单里带出了问题原文", filled[:40] or modal[:40])
    page.evaluate("() => closeModal()")

    print()
    print("=" * 72)
    print("⑥ 批量删除成功后选择被清空")
    print("=" * 72)
    page.evaluate("() => { document.querySelector('#iqSearch').value = '第 22 轮验收问题 6'; }")
    page.evaluate("() => iqSearch()")
    page.wait_for_timeout(1200)
    page.evaluate(
        """() => {
            const box = document.querySelector('[data-iqsel]');
            if (box) box.click();
        }"""
    )
    page.evaluate(
        """() => {
            window.confirmAsync = async () => true;   // 免掉二次确认弹窗
        }"""
    )
    page.evaluate("() => iqBatchDelete()")
    page.wait_for_timeout(1500)
    left = page.evaluate("() => iqSelected().length")
    bar = page.evaluate("() => ($('iqBatchBar')||{}).style.display")
    check(left == 0, "批量删除后选择已清空", f"iqSelected()={left}")
    check(bar == "none", "批量条随之隐藏", f"display={bar!r}")

    b.close()

sys.exit(_RULER.finish())
