"""第 18 轮：在真浏览器里验收「反思评估」页与字段名契约。

靶子是**前端读的字段名后端没有**这一类缺陷：不报错、不空态，
只是那块 UI 永远不出现——人工走查最容易漏。

覆盖：
· 反思评估页的分数卡片真的会渲染（曾经读 `r.score`，后端给的是 `quality_score`）；
· 分数带来源（`score_source`），能分清「模型说它差」与「模型没参与」；
· 改进后的正文真的给到用户；
· 智能体运行结果的 token 标签接的是 `usage.total_tokens`；
· 待办角标按**纯数组**数待审核项。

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

_ARGS = {"prog": "verify_ui_reflection.py", "summary": "浏览器验收：反思页", "flags": (), "positional": 1}

if __name__ == "__main__":
    from _cli_guard import guard

    _rc = guard(sys.argv[1:], **_ARGS)
    if _rc is not None:
        sys.exit(_rc)
CHROME = r"C:\Users\admin\AppData\Local\ms-playwright\chromium-1124\chrome-win\chrome.exe"

# 断言记进共享尺子（第 34 轮）。min_checks 是**下限**，取第 34 轮实测值：
# 低于它说明这把尺子没量到东西（断言被删、循环提前退出、分支不再走到），
# 那时「全绿」不可采信。
_RULER = Ruler("reflection", min_checks=16)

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
        "() => typeof pages === 'object' && !!pages.reflection && !!document.querySelector('.page.active')",
        timeout=20000,
    )
    page.evaluate("() => showPage('reflection')")
    page.wait_for_timeout(800)
    page.evaluate("() => { window.__realApi = window.__realApi || api; }")

    # ================= 1. 真接口：分数卡片必须出现 =================
    print("\n== 反思评估：走真接口 ==")
    page.evaluate(
        """() => {
            $('rfQ').value = '人工智能专业毕业学分要求';
            $('rfA').value = '根据培养方案，人工智能专业最低毕业学分要求为 160 学分，'
                           + '其中必修课 120 学分、选修课 40 学分。另外还要求完成实践环节与毕业设计。';
            $('rfC').value = '';
            window.api = window.__realApi;
            window.runReflect();
        }"""
    )
    page.wait_for_function(
        "() => { const t=$('rfResult').innerText; return t.indexOf('质量得分')>=0 && t.indexOf('评估中')<0; }",
        timeout=60000,
    )
    page.wait_for_timeout(300)
    out = page.evaluate("() => $('rfResult').innerText")
    print("   页面文字:", out.replace("\n", " | ")[:200])
    check("质量得分" in out, "分数卡片渲染出来了（曾经因为读 r.score 而永不出现）")
    check("评分来源" in out, "分数带了来源")
    check("仅规则法" in out, "如实说明大模型未参与")
    check("10000" not in out, "没有把 0-100 的分数再乘 100")
    check("无需重新生成" in out, "给出了「要不要重生成」的判断")

    # ================= 2. 打桩：大模型给 0 分时也要如实呈现 =================
    print("\n== 反思评估：大模型给 0 分（打桩） ==")
    page.evaluate(
        """async () => {
            window.api = async () => ({status:'success', data:{
                quality_score: 40.0, quality_level: 'poor', score_source: 'rule+llm',
                issues: ['答案与问题无关'], suggestions: ['紧扣问题作答'],
                need_regenerate: true, has_improved: true,
                improved_answer: '人工智能专业最低毕业学分为 160 学分。'}});
            $('rfQ').value = '学分要求';
            $('rfA').value = '今天天气不错。';
            await runReflect();
        }"""
    )
    page.wait_for_timeout(300)
    out2 = page.evaluate("() => $('rfResult').innerText")
    print("   页面文字:", out2.replace("\n", " | ")[:220])
    check("40" in out2, "显示的是 40 分（0 分被计入综合分后的结果）")
    check("差" in out2, "显示了等级（差）")
    check("规则法 + 大模型" in out2, "标明了这次有大模型参与打分")
    check("建议重新生成" in out2, "0 分答案被标为需要重新生成")
    check("答案与问题无关" in out2, "列出了发现的问题")
    check("紧扣问题作答" in out2, "列出了改进建议")
    check("160 学分" in out2, "改进后的正文给到了用户（不再只回一个布尔值）")

    # ================= 3. 智能体运行结果：token 标签 =================
    print("\n== 智能体运行结果：token 标签（打桩） ==")
    page.evaluate("() => showPage('agents')")
    page.wait_for_timeout(600)
    tok = page.evaluate(
        """async () => {
            window.api = async (u) => {
                const s = String(u);
                if (s.includes('/api/agents/') && s.endsWith('/run'))
                    return {status:'success', data:{
                        status:'success', answer:'你好', sources:[], steps:[],
                        elapsed_ms: 728, collaboration_mode: 'sequential',
                        usage: {prompt_tokens: 66, completion_tokens: 51, total_tokens: 117}}};
                if (s.includes('/api/agents/'))
                    return {status:'success', data:{id:1,name:'t',agent_type:'single',enabled:true,
                        system_prompt:'',temperature:0.7,max_steps:6,strategy:'react',tools:[]}};
                return {status:'success', data:{items:[],counts:{}}};
            };
            agCur = {id:1,name:'t',agent_type:'single',enabled:true,system_prompt:'',
                     temperature:0.7,max_steps:6,strategy:'react',tools:[]};
            agRenderDebug();
            $('agQuery').value = '你好';
            await agRun();
            return $('agRunResult').innerText;
        }"""
    )
    print("   页面文字:", tok.replace("\n", " | ")[:180])
    check("117 tokens" in tok, "token 标签接上了 usage.total_tokens（曾经读不存在的 d.tokens）")
    check("728ms" in tok, "耗时标签仍在")

    # ================= 4. 待办角标：纯数组也要数得对 =================
    print("\n== 待办角标：待审核项是纯数组 ==")
    badge = page.evaluate(
        """async () => {
            window.api = async (u) => {
                const s = String(u);
                if (s.includes('/api/advanced/review/pending'))
                    return {status:'success', data:[{request_id:'a'},{request_id:'b'},{request_id:'c'}]};
                if (s.includes('/api/knowledge-base/documents'))
                    return {status:'success', data:{items:[],total:0,limit:500,offset:0,has_more:false}};
                return {status:'success', data:{}};
            };
            await afLoadTodos();
            return $('afTodoBadge').innerText;
        }"""
    )
    check(badge.strip() == "3", "待审核 3 项被数进角标", f"角标={badge!r}")

    check(not errors, "全程无 JS 报错", "; ".join(errors[:3]))
    browser.close()

sys.exit(_RULER.finish())
