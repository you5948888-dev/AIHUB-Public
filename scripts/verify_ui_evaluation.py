"""第 17 轮：在真浏览器里验收评估页——分数必须带上「谁算的、哪些没参与」。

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

_ARGS = {"prog": "verify_ui_evaluation.py", "summary": "浏览器验收：评测页", "flags": (), "positional": 1}

if __name__ == "__main__":
    from _cli_guard import guard

    _rc = guard(sys.argv[1:], **_ARGS)
    if _rc is not None:
        sys.exit(_rc)
CHROME = r"C:\Users\admin\AppData\Local\ms-playwright\chromium-1124\chrome-win\chrome.exe"

# 断言记进共享尺子（第 34 轮）。min_checks 是**下限**，取第 34 轮实测值：
# 低于它说明这把尺子没量到东西（断言被删、循环提前退出、分支不再走到），
# 那时「全绿」不可采信。
_RULER = Ruler("evaluation", min_checks=17)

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


with browser_stack(_RULER) as p:
    browser = p.chromium.launch(executable_path=CHROME, args=["--no-proxy-server"])
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))

    page.goto(BASE, wait_until="domcontentloaded")
    page.wait_for_function(
        "() => typeof pages === 'object' && !!pages.evaluation && !!document.querySelector('.page.active')",
        timeout=20000,
    )
    page.evaluate("() => showPage('evaluation')")
    page.wait_for_timeout(1500)

    # ---- 说明卡片：中文名 + 权重 + 依据（来自后端自描述）----
    print("\n== 评估指标说明卡片 ==")
    desc = page.evaluate("() => $('evMetrics').innerText")
    check("上下文相关性" in desc, "说明卡片用中文名（不是内部字段名）", desc.replace("\n", " ")[:60])
    check("context_relevancy" not in desc, "说明卡片不再拿内部字段名当标题")
    check("权重" in desc, "说明卡片写了权重")
    check("计算依据" in desc, "说明卡片写了计算依据")

    # ---- 跑一次评估：答案与上下文无关 ----
    print("\n== 单次评估：答案完全跑题 ==")
    page.evaluate(
        """() => {
            $('evQ').value = '学分要求';
            $('evA').value = '今天天气很好，适合出门散步。';
            $('evC').value = '培养方案显示最低毕业学分为 160。';
            $('evG').value = '160 学分';
            window.runEval();
        }"""
    )
    page.wait_for_function(
        "() => { const t=$('evResult').innerText; return t.indexOf('%')>=0 && t.indexOf('评估中')<0; }",
        timeout=60000,
    )
    out = page.evaluate("() => $('evResult').innerText")
    print("   页面文字:", out.replace("\n", " | ")[:200])

    check("综合得分" in out, "有综合得分")
    # 修复前这条是 43%（黄色）；真实口径 13%
    check("13%" in out, "综合分是真实口径 13%（修复前虚高到 43%）", out.replace("\n", " ")[:80])
    check("43%" not in out, "没有出现被 0 分剔除抬高的 43%")
    check("规则法" in out, "每个指标标了来源（规则法）")
    check("依据：" in out, "每个指标标了计算依据")
    check("权重" in out, "每个指标标了权重")
    check("context_precision" not in out, "不再拿内部字段名当标签")
    check("上下文精确度" in out, "用中文名")
    check("大模型不可用" in out, "说清了大模型不可用（分数是规则法算的）")

    # ---- 不给标准答案：正确性必须显示成「未计算」而不是不画 ----
    print("\n== 单次评估：不给标准答案 ==")
    page.evaluate(
        """() => {
            $('evG').value = '';
            $('evA').value = '最低 160 学分。';
            window.runEval();
        }"""
    )
    page.wait_for_function(
        "() => { const t=$('evResult').innerText; return t.indexOf('%')>=0 && t.indexOf('评估中')<0; }",
        timeout=60000,
    )
    page.wait_for_timeout(300)
    out2 = page.evaluate("() => $('evResult').innerText")
    print("   页面文字:", out2.replace("\n", " | ")[:220])
    check("正确性" in out2, "未计算的指标仍然显示出来（不是直接不画）")
    check("未参与综合分" in out2, "并说明了为什么没参与")
    check("未计算" in out2, "标了「未计算」而不是显示成 0%")

    check(not errors, "全程无 JS 报错", "; ".join(errors[:3]))
    browser.close()

sys.exit(_RULER.finish())
