"""工作流画布端到端验收（第 14 轮）。

本轮 §8 整表走查的对象是「工作流」页（可视化 DAG 画布）。
四个 P0 都是**先取证再修**的，脚本里对每条都留了「改之前是什么样」：

  1. 内置示例 `demo_qa` 在清单里有，`GET /api/workflows/demo_qa` 却只返回
     `{id, name}` —— 画布打开是 0 个节点。「有数据却说没有」的第 6 次。
  2. `wfRun()` 里 `await wfSave()` 之后不看结果就继续跑，保存失败时执行的
     是**服务端上一次的定义**，用户刚改的东西一点没参与。
  3. 条件分支挂在**连线**上，而连线点不中、也没有属性面板——
     有这个功能，界面上没有入口。
  4. `needs_review` 看的是「审核节点的判定」，而模板把条件边挂在了审核节点的
     **上游**，于是它恒为假：内置示例和「条件分流」模板从来没真分过流。

五个容易踩的坑（与 verify_ui_models.py 同一套）：

1. **必须等 boot 跑完再 showPage。** `pages` 注册在 `bootOnce()` 之前，
   而 boot 末尾会 `showPage('chat')`；只等 `pages` 存在就切页会被顶掉。
2. **`page.evaluate` 会 await 返回的 Promise。** 传 async 函数会把脚本挂住；
   写成块体 `() => { … }`。
3. **断言之前先断言前提。** 「失败时不显示旧数字」这种断言，在本来就没有数字时
   恒真；所以先确认数字真的出现过，再去验失败态。
4. **失败态用 `page.route` 造，不能靠拔网线。** 拔网线会连静态资源一起断，
   测出来的是「页面打不开」而不是「接口失败」。
5. **SVG 里画的标签要用 `textContent` 读，不能读 `innerText`。**
   `innerText` 对 SVG 节点不可靠，会读出空串，让人以为标签没画出来。

用法：
    # 先起服务
    DATABASE_URL="sqlite:///<仓库根>/data/af_walk.db" PORT=8098 \
      PYTHONPATH="<仓库根>/.pylibs" python -m app.main
    # 再跑
    PYTHONPATH="<仓库根>/.pylibs" python scripts/verify_ui_workflow.py [base_url]

退出码 0 = 全部通过。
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

#: 参数门必须排在「无浏览器 / 服务未就绪」两次退出之前，否则拼错的开关会拿到
#: 退出码 4，把「参数错了」伪装成「没量成」。
_ARGS = {"prog": "verify_ui_workflow.py", "summary": "浏览器验收：工作流页", "flags": (), "positional": 1}

if __name__ == "__main__":
    from _cli_guard import guard

    _rc = guard(sys.argv[1:], **_ARGS)
    if _rc is not None:
        sys.exit(_rc)
CHROME = r"C:\Users\admin\AppData\Local\ms-playwright\chromium-1124\chrome-win\chrome.exe"

# 断言记进共享尺子（第 34 轮）。min_checks 是**下限**，取第 34 轮实测值：
# 低于它说明这把尺子没量到东西（断言被删、循环提前退出、分支不再走到），
# 那时「全绿」不可采信。
_RULER = Ruler("workflow", min_checks=83)

# 浏览器栈不可用 → 声明「无环境」（第 78 轮）。退出码 4 与「失败」(1) 分开 ——
# 两者的修法完全相反：去装浏览器 vs 去修布局。
if _PW_NO_ENV:
    _RULER.mark_no_env(_PW_NO_ENV)
    sys.exit(_RULER.finish())
check = _RULER.check


def api_get(path: str):
    r = httpx.get(f"{BASE}{path}", timeout=20, trust_env=False)
    r.raise_for_status()
    return r.json()


def api_send(method: str, path: str, body: dict):
    r = httpx.request(method, f"{BASE}{path}", json=body, timeout=30, trust_env=False)
    return r.status_code, r.json()


def unwrap(d):
    return d.get("data") if isinstance(d, dict) and "data" in d else d


def main() -> int:  # noqa: PLR0915
    # 服务没起 = **无环境**（退出码 4）（第 80 轮）：原先这里 `return 2`，
    # 而 2 是 `EXIT_SELF_CHECK_FAILED`（尺子坏了、数字不可采信）的码，张冠李戴。
    require_service(_RULER, BASE)

    wf_list = unwrap(api_get("/api/workflows"))
    node_types = unwrap(api_get("/api/workflows/node-types"))
    conditions = unwrap(api_get("/api/workflows/edge-conditions"))
    templates = unwrap(api_get("/api/workflows/templates"))
    demo = unwrap(api_get("/api/workflows/demo_qa"))

    # ================= 接口侧 =================
    print("\n== 接口侧：节点是不是真的在做事 ==")
    probes = [
        (
            "probe_tool",
            "工具节点真的执行",
            [
                {"id": "start", "type": "start", "config": {}},
                {"id": "calc", "type": "tool",
                 "config": {"tool": "calculator", "args": '{"expression": "6*7"}'}},
            ],
            [{"from": "start", "to": "calc"}],
            {},
        ),
        (
            "probe_code",
            "代码执行节点明确拒绝",
            [
                {"id": "start", "type": "start", "config": {}},
                {"id": "py", "type": "code", "config": {"code": "print(1)"}},
            ],
            [{"from": "start", "to": "py"}],
            {},
        ),
        (
            "probe_start",
            "入口带入参并报出没传的",
            [{"id": "start", "type": "start", "config": {"inputs": "query, context"}}],
            [],
            {"query": "有"},
        ),
        (
            "probe_end",
            "出口报出取不到的输出",
            [
                {"id": "start", "type": "start", "config": {"inputs": "query"}},
                {"id": "end", "type": "end", "config": {"outputs": "query, 不存在"}},
            ],
            [{"from": "start", "to": "end"}],
            {"query": "值"},
        ),
        (
            "probe_agent",
            "大模型节点真的拿到答复（或说清为什么不行）",
            [
                {"id": "start", "type": "start", "config": {}},
                {"id": "agent", "type": "agent", "config": {"prompt": "答：{{query}}"}},
            ],
            [{"from": "start", "to": "agent"}],
            {"query": "x"},
        ),
    ]
    for pid, label, nodes, edges, inputs in probes:
        api_send("DELETE", f"/api/workflows/{pid}", {})
        st, _ = api_send("POST", "/api/workflows",
                         {"id": pid, "name": label, "entry": nodes[0]["id"],
                          "nodes": nodes, "edges": edges})
        if st != 200:
            check(False, label, f"建不出探针工作流（{st}）")
            continue
        st, body = api_send("POST", f"/api/workflows/{pid}/execute", {"inputs": inputs})
        d = unwrap(body) or {}
        results = d.get("results") or {}
        err = d.get("error") or ""
        if pid == "probe_tool":
            check("42" in (results.get("calc") or {}).get("text", ""),
                  label, str(results.get("calc"))[:70])
        elif pid == "probe_code":
            check("不执行" in err and ("工具调用" in err or "大模型" in err), label, err[:80])
            check("py" not in results, "被拒绝的节点没有假装写进产出")
        elif pid == "probe_start":
            stt = results.get("start") or {}
            check(stt.get("received") == ["query"] and stt.get("missing_inputs") == ["context"],
                  label, str(stt)[:70])
        elif pid == "probe_end":
            e = results.get("end") or {}
            check(e.get("outputs") == {"query": "值"} and e.get("missing_outputs") == ["不存在"],
                  label, str(e)[:70])
        elif pid == "probe_agent":
            # 与运行环境无关的判据：要么真的拿到了模型答复，要么说清为什么不行。
            # 两者都不是（例如「成功」但没有正文）就是这一轮要消灭的「假装做事」。
            ag = results.get("agent") or {}
            if err:
                check(
                    any(k in err for k in ("未配置", "不可用", "调用失败", "不完整配置")) and not ag,
                    label,
                    err[:80],
                )
            else:
                check(bool((ag.get("text") or "").strip()) and bool(ag.get("model")),
                      label, f"model={ag.get('model')} text={str(ag.get('text'))[:30]!r}")
        api_send("DELETE", f"/api/workflows/{pid}", {})

    print("\n== 接口侧：内置示例与条件分支 ==")
    check(any(w["id"] == "demo_qa" for w in wf_list), "内置示例出现在工作流清单里")
    check(len(demo.get("nodes") or []) >= 4, "内置示例详情带节点（回归「清单有、详情空」）",
          f"{len(demo.get('nodes') or [])} 个节点")
    check(bool(demo.get("edges")), "内置示例详情带连线")
    check(bool(demo.get("description")), "内置示例详情带描述（不再在转换途中丢掉）")
    check(demo.get("version") == 1 and demo.get("status") == "builtin",
          "内置示例补齐了 version / status 元信息")
    check("nodes" not in wf_list[0], "清单保持轻量，不带节点明细")

    tset = {t["type"] for t in node_types}
    check("review" in tset, "调色板里有「人工审核」节点（接口在、入口不在的回归）")
    cond_t = next(t for t in node_types if t["type"] == "condition")
    expr_f = next(f for f in cond_t["fields"] if f["key"] == "expression")
    check(expr_f["type"] == "select", "条件分支的判断条件是下拉，不是自由填写")
    check([o["value"] for o in expr_f["options"]] == [c["key"] for c in conditions],
          "条件下拉的选项与 /edge-conditions 完全一致（单一来源）")
    check(all(c.get("desc") for c in conditions), "每个条件都带说明，界面能解释它是什么意思")
    rev_t = next(t for t in node_types if t["type"] == "review")
    check(any(f["key"] == "auto_pass" for f in rev_t["fields"]), "人工审核节点带 auto_pass 配置")

    # ---- 条件真的能分流 ----
    tid = "probe_verify_cr"
    api_send("DELETE", f"/api/workflows/{tid}", {})
    st, created = api_send("POST", "/api/workflows/from-template",
                           {"template_key": "condition_route", "workflow_id": tid})
    check(st == 200, "从「条件分流」模板创建工作流", created.get("message", ""))
    routers = [n for n in created["data"]["nodes"] if n["type"] == "condition"]
    check(len(routers) == 1, "模板里有条件分支节点")
    out_edges = [e for e in created["data"]["edges"] if e["from"] == routers[0]["id"]]
    check(len(out_edges) == 2, "条件分支节点有两条出线（成立 / 不成立）", f"{len(out_edges)} 条")

    st, r1 = api_send("POST", f"/api/workflows/{tid}/execute", {"inputs": {"query": "x"}})
    d1 = r1["data"]
    check(d1.get("needs_review") is True, "默认「需要人工审核」：needs_review 为真")
    check(d1.get("current_step") == "end_human", "走「成立」分支（第 1 条出线）",
          str(d1.get("current_step")))

    body = {k: created["data"][k] for k in ("id", "name", "description", "entry", "nodes", "edges")}
    for n in body["nodes"]:
        if n["type"] == "review":
            n["config"]["auto_pass"] = "true"
    st, _ = api_send("PUT", f"/api/workflows/{tid}", body)
    st, r2 = api_send("POST", f"/api/workflows/{tid}/execute", {"inputs": {"query": "x"}})
    d2 = r2["data"]
    check(d2.get("needs_review") is False, "切成自动通过：needs_review 为假")
    check(d2.get("current_step") == "end", "走「不成立」分支（第 2 条出线）",
          str(d2.get("current_step")))
    check(d1.get("current_step") != d2.get("current_step"),
          "同一个工作流因配置不同走向两个不同的终点——这才是「分流」")

    # ---- 模板里的条件名都必须引擎认得 ----
    known = {c["key"] for c in conditions}
    bad_tpl = []
    for t in templates["items"]:
        det = unwrap(api_get(f"/api/workflows/templates/{t['key']}"))["definition"]
        for n in det.get("nodes", []):
            if n.get("type") == "condition" and (n.get("config") or {}).get("expression") not in known:
                bad_tpl.append(f"{t['key']}/{n['id']}")
    check(not bad_tpl, "所有模板的分支条件都是引擎认得的", "; ".join(bad_tpl))

    # ---- 校验四则：都要中文、都要说清怎么改 ----
    print("\n== 接口侧：非法定义的中文报错 ==")
    cases = [
        ("零节点", {"id": "probe_v0", "name": "空", "entry": None, "nodes": [], "edges": []},
         "至少要有一个节点"),
        ("三条出线", {"id": "probe_v1", "name": "三", "entry": "start",
                  "nodes": [{"id": "start", "type": "start", "config": {}},
                            {"id": "r", "type": "condition", "config": {"expression": "has_error"}},
                            {"id": "a", "type": "end", "config": {}},
                            {"id": "b", "type": "end", "config": {}},
                            {"id": "c", "type": "end", "config": {}}],
                  "edges": [{"from": "start", "to": "r"}, {"from": "r", "to": "a"},
                            {"from": "r", "to": "b"}, {"from": "r", "to": "c"}]},
         "两条出线"),
        ("未知条件", {"id": "probe_v2", "name": "未知", "entry": "start",
                  "nodes": [{"id": "start", "type": "start", "config": {}},
                            {"id": "r", "type": "condition", "config": {"expression": "is_technical"}},
                            {"id": "a", "type": "end", "config": {}}],
                  "edges": [{"from": "start", "to": "r"}, {"from": "r", "to": "a"}]},
         "has_error"),
        ("混合出边", {"id": "probe_v3", "name": "混", "entry": "start",
                  "nodes": [{"id": "start", "type": "start", "config": {}},
                            {"id": "a", "type": "agent", "config": {}},
                            {"id": "b", "type": "end", "config": {}},
                            {"id": "c", "type": "end", "config": {}}],
                  "edges": [{"from": "start", "to": "a"},
                            {"from": "a", "to": "b", "condition": "has_error"},
                            {"from": "a", "to": "c"}]},
         "条件分支"),
    ]
    for name, payload, must in cases:
        st, body = api_send("PUT", f"/api/workflows/{payload['id']}", payload)
        msg = body.get("message", "")
        check(st == 400 and must in msg, f"{name} → 400 + 中文可执行提示", msg[:70])

    api_send("DELETE", f"/api/workflows/{tid}", {})
    # 上一轮跑完可能留下草稿，先清掉，保证脚本可以反复跑
    for stale in ("probe_verify_ui", "probe_dqr", "probe_cr"):
        api_send("DELETE", f"/api/workflows/{stale}", {})
    # 造一个可以随便改写的草稿工作流。走查里会加节点、保存、执行——
    # 这些动作不能落在别人的工作流上：跑第二遍就会多出两个节点，
    # 而「跑第二遍结果不一样」的验收脚本等于没验收。
    scratch = "probe_verify_ui"
    st, _ = api_send("POST", "/api/workflows/from-template",
                     {"template_key": "condition_route", "workflow_id": scratch})
    check(st == 200, "造出草稿工作流（走查期间的可改写对象）")
    wf_list = unwrap(api_get("/api/workflows"))

    # ================= 浏览器侧 =================
    with browser_stack(_RULER) as p:
        exe = CHROME if Path(CHROME).exists() else None
        browser = p.chromium.launch(executable_path=exe, args=["--no-proxy-server"])
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        errors: list[str] = []
        bad: list[str] = []
        posts: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on(
            "response",
            lambda r: bad.append(f"{r.status} {r.request.method} {r.url}") if r.status >= 400 else None,
        )
        page.on("request", lambda req: posts.append(req.url) if req.method in ("PUT", "POST") else None)
        # 请求体也要留一份：「用户填的入参真的发出去了吗」只能靠它证明，
        # 看 DOM 是看不出来的（脚本注释里也可能出现同样的字）。
        sent_bodies: list[dict] = []

        def _grab(req):
            if req.method == "POST" and req.url.endswith("/execute"):
                try:
                    sent_bodies.append(req.post_data_json or {})
                except Exception:  # noqa: BLE001
                    sent_bodies.append({})

        page.on("request", _grab)

        def open_page(pid: str):
            page.goto(BASE, wait_until="domcontentloaded")
            page.wait_for_function(
                f"() => typeof pages === 'object' && !!pages.{pid}"
                " && !!document.querySelector('.page.active')",
                timeout=20000,
            )
            page.evaluate(f"() => showPage('{pid}')")
            page.wait_for_timeout(1800)

        # ================= 画布 =================
        print("\n== 页面：工作流画布 ==")
        open_page("workflows")

        check(not errors, "打开页面无脚本级错误", "; ".join(errors[:2]))
        check(not bad, "打开页面无 4xx/5xx 请求", "; ".join(bad[:3]))

        opts = page.evaluate("() => [...document.querySelectorAll('#wfPick option')].map(o=>o.value)")
        check(len(opts) == len(wf_list) + 1, "工作流下拉项数与接口一致",
              f"{len(opts) - 1} vs {len(wf_list)}")

        cur = page.evaluate("() => $('wfPick').value")
        check(bool(cur), "首屏自动打开了第一个工作流")
        detail = unwrap(api_get(f"/api/workflows/{cur}"))
        n_nodes = page.evaluate("() => document.querySelectorAll('.wf-node').length")
        check(n_nodes == len(detail["nodes"]), "画布节点数与详情一致",
              f"{n_nodes} vs {len(detail['nodes'])}")

        msg = page.evaluate("() => $('wfMsg').textContent")
        check(str(len(detail["nodes"])) in msg, "顶栏文案里有节点数", msg)

        pal = page.evaluate("() => document.querySelectorAll('#wfPalette .wf-src').length")
        check(pal == len(node_types), "调色板项数与接口一致", f"{pal} vs {len(node_types)}")

        # 切到草稿上再做会改数据的检查
        page.evaluate(f"() => wfOpen({scratch!r})")
        page.wait_for_timeout(1500)
        scratch_detail = unwrap(api_get(f"/api/workflows/{scratch}"))
        n_nodes = page.evaluate("() => document.querySelectorAll('.wf-node').length")
        check(n_nodes == len(scratch_detail["nodes"]), "草稿打开后画布节点数正确",
              f"{n_nodes} vs {len(scratch_detail['nodes'])}")
        check(page.evaluate("() => $('wfMsg').textContent").find("未保存") < 0,
              "刚打开的工作流不该标「未保存」")

        # ---- 加节点：数量与文案都要跟着变（C4）----
        page.evaluate("""() => {
          const el=[...document.querySelectorAll('#wfPalette .wf-src')].find(x=>x.dataset.t==='review');
          if(el)el.click();
        }""")
        page.wait_for_timeout(500)
        n2 = page.evaluate("() => document.querySelectorAll('.wf-node').length")
        msg2 = page.evaluate("() => $('wfMsg').textContent")
        check(n2 == n_nodes + 1, "点调色板能加出「人工审核」节点", f"{n_nodes} → {n2}")
        check(str(n2) in msg2, "顶栏文案里的节点数跟着更新（不再停在旧值）", msg2)

        # ---- 新节点不能压在旧节点上（C6）----
        boxes = page.evaluate("""() => [...document.querySelectorAll('.wf-node')]
          .map(n=>({x:n.offsetLeft,y:n.offsetTop,w:n.offsetWidth,h:n.offsetHeight}))""")
        overlap = 0
        for i in range(len(boxes)):
            for j in range(i + 1, len(boxes)):
                a, b = boxes[i], boxes[j]
                if a["x"] < b["x"] + b["w"] and b["x"] < a["x"] + a["w"] \
                        and a["y"] < b["y"] + b["h"] and b["y"] < a["y"] + a["h"]:
                    overlap += 1
        check(overlap == 0, "新加节点不与已有节点重叠", f"{overlap} 处重叠")

        # ---- 属性面板：select 字段渲染成下拉 ----
        props = page.evaluate("() => $('wfProps').innerHTML")
        check("审核方式" in props, "选中节点后属性面板出现「审核方式」")
        check(page.evaluate("""() => !!document.querySelector('#wfProps select[data-cfg="auto_pass"]')"""),
              "auto_pass 渲染成了下拉（新增的 select 字段类型）")

        # ---- 连线可选、可配条件（C7）----
        # 注意选 **`#wfSvg > path`**（直接子节点）而不是 `#wfSvg path`：
        # 后者会先命中 `<defs>` 里箭头 marker 的 path，那是不可点的装饰，
        # 点了什么也不会发生——脚本会误报「连线点不中」。
        page.evaluate("""() => {
          const p=document.querySelector('#wfSvg > path');
          if(p)p.dispatchEvent(new MouseEvent('click',{bubbles:true}));
        }""")
        page.wait_for_timeout(500)
        props2 = page.evaluate("() => $('wfProps').innerText")
        check("连线属性" in props2, "点连线后属性面板切成「连线属性」", props2[:40].replace("\n", " "))
        check(page.evaluate("() => !!$('wfEdgeCond')"), "连线属性里有条件下拉")
        cond_opts = page.evaluate("() => [...document.querySelectorAll('#wfEdgeCond option')].map(o=>o.value)")
        check(len(cond_opts) == len(conditions) + 1, "条件下拉 = 「无条件」+ 引擎认得的条件",
              f"{len(cond_opts)} 项")

        # ---- 条件分支节点的两条出线要标出成立 / 不成立 ----
        labels = page.evaluate("() => [...document.querySelectorAll('#wfSvg text')].map(t=>t.textContent)")
        check("成立" in labels and "不成立" in labels, "条件分支的两条出线标了「成立 / 不成立」",
              "、".join(labels[:4]))

        # ---- 给一条普通连线挂上条件，线上要标出条件名 ----
        # （当前打开的模板用「条件分支节点」表达分支，没有带 condition 的连线，
        #  所以这里直接造一条——标签渲染本身就是被守卫的对象。）
        page.evaluate("""() => {
          const i=wfEdges.findIndex(e=>{
            const s=wfNodes.find(n=>n.id===e.from);
            return s && s.type!=='condition';
          });
          if(i>=0){wfEdges[i].condition='has_error';}
          wfRender();
        }""")
        page.wait_for_timeout(400)
        labels2 = page.evaluate("() => [...document.querySelectorAll('#wfSvg text')].map(t=>t.textContent)")
        check("执行出错" in labels2, "带条件的连线标了条件名", "、".join(labels2[:6]))

        # 连线属性面板里该条件应处于选中态
        page.evaluate("""() => {
          const i=wfEdges.findIndex(e=>e.condition==='has_error');
          if(i>=0)wfSelectEdge(i);
        }""")
        page.wait_for_timeout(400)
        check(page.evaluate("() => $('wfEdgeCond').value") == "has_error",
              "连线属性里的条件下拉反映了已选中的条件",
              page.evaluate("() => $('wfEdgeCond').value"))
        check(page.evaluate("() => $('wfProps').innerText").find("不成立时，流程就到此结束") >= 0,
              "选了条件后说明了「不成立会怎样」")
        page.evaluate("""() => {
          const i=wfEdges.findIndex(e=>e.condition==='has_error');
          if(i>=0){wfEdges[i].condition=null;}
          wfSelectEdge(0);
        }""")
        page.wait_for_timeout(400)

        # ---- 删节点要先问（C9）----
        page.evaluate("""() => {
          const p=document.querySelector('#wfSvg > path');
          if(p)p.dispatchEvent(new MouseEvent('click',{bubbles:true}));
        }""")
        page.wait_for_timeout(300)
        page.evaluate("""() => { const n=[...document.querySelectorAll('.wf-node')].pop(); if(n)n.dispatchEvent(new MouseEvent('mousedown',{bubbles:true,clientX:10,clientY:10})); }""")
        page.wait_for_timeout(300)
        before = page.evaluate("() => document.querySelectorAll('.wf-node').length")
        page.evaluate("() => { const b=[...document.querySelectorAll('#wfProps button')].pop(); if(b)b.click(); }")
        page.wait_for_timeout(700)
        modal = page.evaluate("() => $('modalMask').classList.contains('show')")
        check(modal, "删除节点前弹出确认（不再点了就没）")
        page.evaluate("() => closeModal()")
        page.wait_for_timeout(300)
        check(page.evaluate("() => document.querySelectorAll('.wf-node').length") == before,
              "取消确认后节点还在")

        # ---- 端口必须完整可点（第 28 轮）----
        # `.wf-node{overflow:hidden}` 会把 `right:-6px` 的端口裁在节点边界上：
        # 12px 的圆只剩 6px 可见可点，而且**几何中心**落到 .wf-node——
        # 用户的自然动作是瞄准圆心，那一下恰好被当成拖节点（wfLink 始终为 null）。
        # 文档写的是「从右侧圆点拖到左侧圆点连线」，所以这不是外观问题。
        port = page.evaluate(
            """() => {
                const n = document.querySelector('.wf-node');
                if (!n) return null;
                const o = n.querySelector('.wf-port.out').getBoundingClientRect();
                const nr = n.getBoundingClientRect();
                const cy = Math.round(o.top + o.height / 2);
                let clickable = 0;
                for (let x = Math.round(o.left) - 2; x <= Math.round(o.right) + 2; x++) {
                    const el = document.elementFromPoint(x, cy);
                    if (el && el.classList.contains('wf-port')) clickable++;
                }
                const c = document.elementFromPoint(Math.round(o.left + o.width / 2), cy);
                return {w: o.width, clickable, centerHit: !!(c && c.classList.contains('wf-port')),
                        outBeyond: o.right - nr.right};
            }"""
        )
        check(port and port["w"] >= 11, "出端口宽度是 12px", str(port))
        check(port and port["clickable"] >= port["w"] - 1,
              "出端口几乎整圆可点（节点不再裁它）",
              f"{port['clickable']}/{port['w']:.0f}px" if port else "没有节点")
        check(port and port["centerHit"], "出端口**圆心**可点中（按圆心不会被当成拖节点）")
        check(port and port["outBeyond"] > 0, "出端口探出节点外（定位没被改坏）",
              f"探出 {port['outBeyond']:.0f}px" if port else "")

        drag = page.evaluate(
            """() => {
                const ns = [...document.querySelectorAll('.wf-node')];
                if (ns.length < 2) return null;
                // 必须挑一对**尚未连接**的节点：已存在的连线会被判重（只弹提示、不建边），
                // 那样测出来的是「重复连线被拒」，不是「连线能力还在」。
                const has = (a, b) => wfEdges.some(e => e.from === a && e.to === b);
                for (const a of ns) {
                    for (const b of ns) {
                        if (a === b || has(a.dataset.id, b.dataset.id)) continue;
                        const o = a.querySelector('.wf-port.out').getBoundingClientRect();
                        const i = b.querySelector('.wf-port.in').getBoundingClientRect();
                        return {from: a.dataset.id, to: b.dataset.id,
                                ox: Math.round(o.left + o.width / 2),
                                oy: Math.round(o.top + o.height / 2),
                                ix: Math.round(i.left + i.width / 2),
                                iy: Math.round(i.top + i.height / 2)};
                    }
                }
                return null;
            }"""
        )
        if drag:
            edges_before = page.evaluate("() => wfEdges.length")
            page.mouse.move(drag["ox"], drag["oy"])
            page.mouse.down()
            page.wait_for_timeout(150)
            linked = page.evaluate("() => { try { return !!wfLink; } catch (e) { return false; } }")
            page.mouse.move(drag["ix"], drag["iy"], steps=8)
            page.wait_for_timeout(150)
            page.mouse.up()
            page.wait_for_timeout(400)
            edges_after = page.evaluate("() => wfEdges.length")
            check(linked, "按下端口圆心就进入连线状态（wfLink 被置上）")
            check(edges_after > edges_before, "从圆心拖到入端口圆心成功建边",
                  f"{drag['from']} -> {drag['to']}，边数 {edges_before} -> {edges_after}")
            # 撤掉这条测试边，别污染后面的保存 / 执行
            page.evaluate("() => { if (wfEdges.length) { wfEdges.pop(); wfRender(); } }")
            page.wait_for_timeout(300)
        else:
            check(False, "画布上找得到一对尚未连接的节点（才能验证连线）")

        # ---- 保存 → 执行 → 结果可读 ----
        page.evaluate("() => wfSave()")
        page.wait_for_timeout(1500)
        check(page.evaluate("() => $('wfDirtyTag').style.display") == "none", "保存后「未保存」标记消失")
        check(page.evaluate("() => $('wfMsg').textContent").find("未保存") < 0,
              "保存后顶栏文案里的「未保存」也消失（单一出口的收益）")

        page.evaluate("() => wfRun()")
        page.wait_for_timeout(400)
        check(page.evaluate("() => $('wfRunCard').style.display") == "block", "「执行」打开的是入参面板")
        fields = page.evaluate(
            "() => [...document.querySelectorAll('#wfRunForm [data-runin]')].map(e => e.dataset.runin)"
        )
        check(bool(fields), "执行面板按「开始」节点声明的入参生成表单", "、".join(fields))
        check(page.evaluate(
            "() => [...document.querySelectorAll('#wfRunForm [data-runin]')].every(e => e.value === '')"
        ), "入参默认是空的（不再被写死成某个值）")

        page.evaluate(
            """() => {
                const el = document.querySelector('#wfRunForm [data-runin]');
                if (el) { el.value = '端到端走查'; el.dispatchEvent(new Event('input')); }
            }"""
        )
        sent_bodies.clear()
        page.evaluate("() => wfRunGo()")
        page.wait_for_timeout(3000)
        check(any((b.get("inputs") or {}).get("query") == "端到端走查" for b in sent_bodies),
              "用户填的入参真的发到了执行接口", str(sent_bodies[:1])[:80])
        out = page.evaluate("() => $('wfRunOut').innerText")
        check("最后停在" in out, "执行结果说清了最后停在哪一步", out[:60].replace("\n", " "))
        check("需要人工审核" in out, "执行结果说清了走的是哪条分支")
        check("原始返回" in out, "可读呈现之外仍保留原始数据")
        check(bool(page.evaluate("() => wfRunVals")), "入参值被记住，重开面板不用重填",
              str(page.evaluate("() => wfRunVals"))[:60])

        # ---- 失败态：列表加载失败不能说成「没有工作流」----
        print("\n== 页面：加载失败态 ==")
        page.route("**/api/workflows", lambda route: route.fulfill(status=500, body="boom"))
        page.evaluate("() => wfLoadList()")
        page.wait_for_timeout(1200)
        notice = page.evaluate("() => $('wfNotice').innerText")
        check("加载失败" in notice, "工作流列表失败时有明确提示，而不是空下拉", notice[:50].replace("\n", " "))
        check(page.evaluate("() => $('wfNotice').style.display") != "none", "提示条可见")
        check(page.evaluate("() => $('wfNotice').innerHTML").find("重试") >= 0, "提示条里有可点的重试")
        check(page.evaluate("() => $('wfPick').innerText").find("加载失败") >= 0,
              "下拉本身也标成「加载失败」，不是「选择工作流…」")
        page.unroute("**/api/workflows")
        page.evaluate("() => wfLoadList()")
        page.wait_for_timeout(1500)
        check(page.evaluate("() => $('wfPick').innerText").find("加载失败") < 0, "重试后恢复")
        check(page.evaluate("() => document.querySelectorAll('#wfPick option').length") > 1,
              "重试后下拉重新有内容")

        # ---- 失败态：节点类型加载失败要能重试 ----
        page.route("**/api/workflows/node-types", lambda route: route.fulfill(status=500, body="boom"))
        page.evaluate("() => wfLoadTypes()")
        page.wait_for_timeout(1200)
        notice2 = page.evaluate("() => $('wfNotice').innerText")
        check("节点类型加载失败" in notice2, "节点类型失败有明确提示", notice2[:50].replace("\n", " "))
        check(page.evaluate("() => $('wfNotice').innerHTML").find("重试") >= 0, "节点类型失败也能重试")
        page.unroute("**/api/workflows/node-types")
        page.evaluate("() => wfLoadTypes()")
        page.wait_for_timeout(1200)
        check(page.evaluate("() => document.querySelectorAll('#wfPalette .wf-src').length") == len(node_types),
              "重试后调色板恢复")

        # ---- 失败态：切换失败要把下拉拨回去 ----
        other = next((o for o in opts if o and o != scratch), "")
        if other:
            page.route(f"**/api/workflows/{other}", lambda route: route.fulfill(status=500, body="boom"))
            page.evaluate(f"""() => {{ const s=$('wfPick'); s.value={other!r}; wfPickChange(s); }}""")
            page.wait_for_timeout(1500)
            check(page.evaluate("() => $('wfPick').value") == scratch,
                  "切换失败后下拉拨回原值（否则保存会写到别的工作流上）",
                  page.evaluate("() => $('wfPick').value"))
            page.unroute(f"**/api/workflows/{other}")

        # ---- 保存失败不得继续执行（C1）----
        print("\n== 页面：保存失败不得继续执行 ==")
        page.route(f"**/api/workflows/{scratch}", lambda route: route.fulfill(status=500, body="boom")
                   if route.request.method == "PUT" else route.continue_())
        posts.clear()
        page.evaluate("() => wfRunGo()")
        page.wait_for_timeout(2500)
        check(not any(u.endswith(f"/{scratch}/execute") for u in posts),
              "保存失败时不会发出执行请求", "; ".join(posts[:2]))
        check(page.evaluate("() => document.body.innerText").find("已取消执行") >= 0,
              "给了「已取消执行」的说明")
        page.unroute(f"**/api/workflows/{scratch}")

        check(not errors, "整轮走查无脚本级错误", "; ".join(errors[:2]))
        browser.close()

    api_send("DELETE", f"/api/workflows/{scratch}", {})

    print(f"\n合计 {_RULER.total} 项，通过 {_RULER.passed}，失败 {len(_RULER.failed)}")
    return _RULER.finish()


if __name__ == "__main__":
    sys.exit(main())
