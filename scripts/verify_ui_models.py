"""模型管理六页端到端验收（第 13 轮）。

本轮 §8 整表走查的对象是「模型管理」组下的六个页面：
    models / deploy / trainDataset / evalDataset / qaPairs / modelEval

三个 P0 缺陷都是**先取证再修**的，脚本里对每条都留了「改之前是什么样」：

  1. `/api/models/list` 把 API Key 明文吐给浏览器（整站 83 个 GET 里唯一一个）；
  2. `/api/models/switch` 返回 success、`current_provider` 也变了，
     实际调用一点没变——数据库默认项的优先级高于环境变量；
  3. `/api/models/endpoints` 与 `/endpoints/{kind}/probe` 零前端调用方，
     而页面 crumb 却承诺了「连通性 · 服务化清单」。

四个容易踩的坑（与 verify_ui_content.py 同一套）：

1. **必须等 boot 跑完再 showPage。** `pages` 注册在 `bootOnce()` 之前，
   而 boot 末尾会 `showPage('chat')`；只等 `pages` 存在就切页会被顶掉。
2. **`page.evaluate` 会 await 返回的 Promise。** 传 async 函数会把脚本挂住；
   写成块体 `() => { … }`。
3. **断言之前先断言前提。** 「失败时不显示旧数字」这种断言，在本来就没有数字时
   恒真；所以先确认数字真的出现过，再去验失败态。
4. **失败态用 `page.route` 造，不能靠拔网线。** 拔网线会连静态资源一起断，
   测出来的是「页面打不开」而不是「接口失败」。

用法：
    # 先起服务
    DATABASE_URL="sqlite:///<仓库根>/data/af_walk.db" PORT=8098 \
      PYTHONPATH="<仓库根>/.pylibs" python -m app.main
    # 再跑
    PYTHONPATH="<仓库根>/.pylibs" python scripts/verify_ui_models.py [base_url]

退出码 0 = 全部通过。
"""

import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts._ui_ruler import (  # noqa: E402
    NAV_COUNT_JS,
    Ruler,
    browser_stack,
    load_playwright,
    require_service,
)

import httpx
sync_playwright, _PW_NO_ENV = load_playwright()

#: 命令行面（第 128 轮 W66）：位置参数与 ``AF_BASE`` 同一语义（位置参数优先）；
#: 拼错的开关当场报错 —— 原先多余参数被静默忽略，``--self-chek`` 照样跑完。
BASE = next((a for a in sys.argv[1:] if not a.startswith("-")), None) or os.environ.get("AF_BASE", "http://127.0.0.1:8098")

#: 参数门必须排在「无浏览器 / 服务未就绪」两次退出之前，否则拼错的开关会拿到
#: 退出码 4，把「参数错了」伪装成「没量成」。
_ARGS = {"prog": "verify_ui_models.py", "summary": "浏览器验收：模型管理页", "flags": (), "positional": 1}

if __name__ == "__main__":
    from _cli_guard import guard

    _rc = guard(sys.argv[1:], **_ARGS)
    if _rc is not None:
        sys.exit(_rc)
CHROME = r"C:\Users\admin\AppData\Local\ms-playwright\chromium-1124\chrome-win\chrome.exe"

# 疑似密钥字面量：够长且只含 base64/hex 常用字符
_SECRET_RE = re.compile(r"[A-Za-z0-9_\-]{24,}")
_SECRET_HINTS = ("key", "secret", "token", "password")

# 断言记进共享尺子（第 34 轮）。min_checks 是**下限**，取第 34 轮实测值：
# 低于它说明这把尺子没量到东西（断言被删、循环提前退出、分支不再走到），
# 那时「全绿」不可采信。
_RULER = Ruler("models", min_checks=107)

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


def api_post(path: str, body: dict):
    r = httpx.post(f"{BASE}{path}", json=body, timeout=30, trust_env=False)
    return r.status_code, r.json()


def unwrap(d):
    return d.get("data") if isinstance(d, dict) and "data" in d else d


def scan_secrets(obj, path="") -> list[str]:
    """在响应里找疑似明文密钥。返回命中路径列表。

    只看**值**不看键名：`has_key` 这种布尔字段是我们要的，
    而 `"text_key": "kJ94..."` 这种才是泄漏。
    """
    hits = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            hits += scan_secrets(v, f"{path}/{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            hits += scan_secrets(v, f"{path}[{i}]")
    elif isinstance(obj, str):
        # provider id（company_internal）也长这样，排除掉已知的非密钥值
        if _SECRET_RE.fullmatch(obj) and not obj.startswith(("company_", "http", "BAAI", "Qwen", "DeepDecide", "BGE")):
            hits.append(f"{path}={obj[:6]}…")
    return hits


def main() -> int:  # noqa: PLR0915
    # 服务没起 = **无环境**（退出码 4）（第 80 轮）：原先这里 `return 2`，
    # 而 2 是 `EXIT_SELF_CHECK_FAILED`（尺子坏了、数字不可采信）的码，张冠李戴。
    require_service(_RULER, BASE)

    endpoints = unwrap(api_get("/api/models/endpoints"))
    kinds = unwrap(api_get("/api/models/kinds"))
    providers = unwrap(api_get("/api/models/providers"))
    current = api_get("/api/models/current")
    metrics = unwrap(api_get("/api/model-eval/metrics"))
    tasks = unwrap(api_get("/api/model-eval/tasks"))
    ds_by_kind = {k: unwrap(api_get(f"/api/datasets?kind={k}")) for k in ("train", "eval", "qa")}

    # ---------- 纯接口侧：密钥与口径 ----------
    print("\n== 接口侧：密钥与口径 ==")
    lst_body = httpx.get(f"{BASE}/api/models/list", timeout=20, trust_env=False).text
    check("text_key" not in lst_body and "api_key" not in lst_body,
          "/api/models/list 不返回明文密钥", lst_body[:80])
    check('"has_key"' in lst_body, "/api/models/list 用 has_key 表达「配没配」")
    check(not scan_secrets(json.loads(lst_body)), "/api/models/list 无任何疑似密钥字面量")

    ep_secret = scan_secrets(endpoints)
    check(not ep_secret, "/api/models/endpoints 无任何疑似密钥字面量", "; ".join(ep_secret[:2]))

    avail = {p["id"]: p["available"] for p in current["providers"]}
    check(avail.get("openai") is False,
          "未配置的 OpenAI 显示为不可用（修复前是「可用」）", json.dumps(avail, ensure_ascii=False))

    code_ok, sw = api_post("/api/models/switch", {"provider": "mimo"})
    check(code_ok == 400, "切到未配置的提供商被明确拒绝", f"HTTP {code_ok} {sw}")

    code_ok, sw = api_post("/api/models/switch", {"provider": "company_internal"})
    check(code_ok == 200 and sw.get("applied") and not sw.get("env_only"),
          "切到已配置的提供商：applied 非空且 env_only 为空",
          f"applied={len(sw.get('applied') or [])} env_only={len(sw.get('env_only') or [])}")
    eff = sw.get("effective") or {}
    check(all(eff.get(k, {}).get("source") == "database" for k in ("text", "vision", "embedding", "sparse")),
          "切换后四类来源都是 database（真的落到了默认项）",
          json.dumps({k: v.get("source") for k, v in eff.items()}, ensure_ascii=False))

    counts_all = providers["counts"]
    counts_filtered = unwrap(api_get("/api/models/providers?kind=text"))["counts"]
    check(counts_all == counts_filtered,
          "按类型筛选不改写统计数（修复前其余类型会变成 0）",
          f"{counts_filtered} vs {counts_all}")

    for ep in endpoints:
        st, pr = api_post(f"/api/models/endpoints/{ep['kind']}/probe", {})
        check(st == 200 and "ok" in unwrap(pr),
              f"探测 {ep['kind']} 失败也返回 200（诊断接口不成为故障点）", f"HTTP {st}")
        break  # 其余三类同构，跑一个够了，省得每次都打真实服务

    # ---------- 浏览器侧 ----------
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
        page.on(
            "request",
            lambda req: posts.append(req.url) if req.method == "POST" else None,
        )

        def open_page(pid: str):
            page.goto(BASE, wait_until="domcontentloaded")
            page.wait_for_function(
                f"() => typeof pages === 'object' && !!pages.{pid}"
                " && !!document.querySelector('.page.active')",
                timeout=20000,
            )
            page.evaluate(f"() => showPage('{pid}')")
            # 第 25 轮：**必须确认真的切过去了**。
            # `boot()` 末尾也会 `showPage`（首屏），只等「pages 存在 + 有 active 页」
            # 会让它的那次切页落在我们后面，把当前页顶回 chat——
            # 后续所有 `$('xx')` 读到的仍是目标页的 DOM（它在文档里，只是不 active），
            # 于是断言照样绿，**只有依赖 `curPageId` 的检查会莫名失败**
            # （实测「离开模型评测页后轮询被停掉」两次运行一红一绿）。
            page.wait_for_function(f"() => curPageId === '{pid}'", timeout=20000)
            page.wait_for_timeout(1200)

        def fail_route(pattern: str):
            page.route(pattern, lambda route: route.fulfill(status=500, body="boom"))

        def run_and_wait(expr: str, timeout: int = 60000):
            """触发一个 async 函数，并等它**整个**结束（不是等中间信号、也不是 sleep）。

            这条是踩出来的：``mdProbeAll()`` 的末尾还有一次 ``await mdLoad()``，
            而 ``mdMsg`` 在它收尾**之前**就被清空。只等 ``mdMsg === ''`` 的话，
            脚本会与那一次加载赛跑——实测（修复前）请求顺序是

                REQ  /api/models/endpoints   ← mdProbeAll 收尾的那一次
                MARK 已挂上 500 拦截
                REQ  /api/models/endpoints   ← 脚本自己触发的失败加载
                RES  500 …                   ← 错误提示先渲染
                RES  200 …                   ← 成功响应后到，把错误提示**覆盖**掉

            于是「清单加载失败时给出失败原因」3 次里错 2 次，
            而单看代码完全看不出问题——典型的「测试超时≠环境抖动」。

            判据：**凡断言「失败态」的地方，都要确认没有在途的成功请求会覆盖它。**
            """
            page.evaluate(
                "(e) => { window.__afDone = false;"
                " Promise.resolve(eval(e)).then("
                "   () => { window.__afDone = true; },"
                "   () => { window.__afDone = true; }); }",
                expr,
            )
            page.wait_for_function("() => window.__afDone === true", timeout=timeout)

        # ================= models =================
        print("\n== 页面：模型管理（models） ==")
        open_page("models")

        rows = page.evaluate("() => document.querySelectorAll('#mdTb tr').length")
        check(rows == len(endpoints), "服务化清单条数与接口一致", f"{rows} vs {len(endpoints)}")
        check(page.evaluate("() => document.querySelectorAll('#mdTb button').length") == len(endpoints),
              "每一行都有探测入口")
        check(page.evaluate("() => $('mdTb').innerText").find(endpoints[0]["name"]) >= 0,
              "清单里显示了模型类型名")

        cards = page.evaluate("() => document.querySelectorAll('#providerList .toolcard').length")
        check(cards == len(current["providers"]), "提供商卡片数与接口一致", f"{cards} vs {len(current['providers'])}")
        # 第 200 轮：侧栏底部的提供商药丸已按用户要求删除，这条判据随之撤掉

        # 未配置的卡片：点了必须拦住，且不发 switch 请求
        posts.clear()
        page.evaluate("""() => {
          const c=[...document.querySelectorAll('#providerList .toolcard')]
            .find(x=>x.dataset.ok!=='true');
          if(c)c.click();
        }""")
        page.wait_for_timeout(900)
        check(not any("/api/models/switch" in u for u in posts),
              "点未配置的提供商不会发出切换请求", "; ".join(posts[:2]))
        check(page.evaluate("() => document.body.innerText").find("该提供商未配置") >= 0,
              "点未配置的提供商给出了原因")

        # 已配置的卡片：走了统一的结果呈现
        page.evaluate("""() => {
          const c=[...document.querySelectorAll('#providerList .toolcard')]
            .find(x=>x.dataset.ok==='true');
          if(c)c.click();
        }""")
        page.wait_for_timeout(2500)
        msg = page.evaluate("() => $('mdSwitchMsg').innerText")
        check("已生效" in msg, "切换结果里明确写出「已生效」的部分", msg[:60])
        check("Qwen" in msg or "→" in msg, "切换结果里列出了生效的模型", msg[:60])

        # 探测：单点 + 全部
        run_and_wait("mdProbe('text')", timeout=120000)
        check(page.evaluate("() => $('mdMsg').textContent") == "",
              "单个探测结束后进度文案已收回")
        run_and_wait("mdProbeAll()", timeout=180000)
        check(page.evaluate("() => document.body.innerText").find("探测完成") >= 0,
              "全部探测给出汇总结果")

        # 清单接口失败
        page.unroute("**/api/models/endpoints")
        fail_route("**/api/models/endpoints")
        run_and_wait("mdLoad()")
        tb = page.evaluate("() => $('mdTb').innerText")
        check("加载失败" in tb or "失败" in tb, "清单加载失败时给出失败原因", tb.replace("\n", " ")[:50])
        check("重试" in tb, "清单加载失败给了重试入口")
        page.unroute("**/api/models/endpoints")
        run_and_wait("mdLoad()")
        check(page.evaluate("() => document.querySelectorAll('#mdTb tr').length") == len(endpoints),
              "点重试后清单真的恢复了")

        # 提供商接口失败
        fail_route("**/api/models/current")
        run_and_wait("loadProviders()")
        pl = page.evaluate("() => $('providerList').innerText")
        check("失败" in pl, "提供商加载失败时给出失败原因", pl.replace("\n", " ")[:50])
        # 第 200 轮：同上，侧栏不再显示提供商名，这条判据撤掉
        page.unroute("**/api/models/current")
        run_and_wait("loadProviders()")

        # ================= deploy =================
        print("\n== 页面：模型配置（deploy） ==")
        open_page("deploy")

        # 第 196 轮：整页照参考站改成「左树 + 卡片」，原来量统计卡/表格/类型下拉的三条随之改判
        cards = page.evaluate("() => document.querySelectorAll('#mpCards .dscard').length")
        check(cards == len(providers["items"]), "模型卡片数与接口一致", f"{cards} vs {len(providers['items'])}")
        tree = page.evaluate("() => $('msetTree').innerText")
        for word in ("全部模型", "在线模型", "私有模型"):
            check(word in tree, f"左树有「{word}」")
        check(page.evaluate("() => (document.querySelectorAll('#mpCards .pill.good').length>0)"),
              "有且标注了「当前」使用的模型")
        check(page.evaluate("() => $('msetTitle').innerText") == "全部模型",
              "右栏标题是「全部模型」")

        # 左树点一个提供商 → 只留该提供商的卡片
        # 第 295 轮：左树的两个段默认是收起的（照参考图 20），所以先展开「在线模型」，
        # 否则这把尺子会在「一个提供商都找不到」的情况下静默跳过整段检查。
        page.evaluate("() => { if(![...document.querySelectorAll('#msetTree .mset-ti')]"
                      ".some(e=>!['全部模型','在线模型','私有模型'].includes(e.innerText.trim()))) "
                      "{ msetCollapse('online'); msetCollapse('local'); } }")
        page.wait_for_timeout(300)
        first_provider = page.evaluate(
            "() => { const el=[...document.querySelectorAll('#msetTree .mset-ti')]"
            ".find(e=>e.innerText && !['全部模型','在线模型','私有模型'].includes(e.innerText.trim()));"
            " return el?el.innerText.trim():''; }")
        if first_provider:
            page.evaluate("(name) => { const el=[...document.querySelectorAll('#msetTree .mset-ti')]"
                          ".find(e=>e.innerText.trim()===name); if(el)el.click(); }", first_provider)
            page.wait_for_timeout(500)
            filtered = page.evaluate("() => document.querySelectorAll('#mpCards .dscard').length")
            check(filtered >= 1 and filtered <= len(providers["items"]),
                  f"点「{first_provider}」后只剩该提供商的卡片", f"{filtered} 张")
            page.evaluate("() => msetPick('all','全部模型')")
            page.wait_for_timeout(300)

        # 类型清单失败：原因写在工具条右侧（统计卡已撤）
        fail_route("**/api/models/kinds")
        page.evaluate("() => { mpInit(); }")
        page.wait_for_timeout(1500)
        check("模型类型加载失败" in page.evaluate("() => $('mpMsg').innerText"),
              "类型清单失败时明说原因",
              page.evaluate("() => $('mpMsg').innerText").replace("\n", " ")[:50])
        check("重试" in page.evaluate("() => $('mpMsg').innerText"), "失败态给了重试入口")
        # 类型没就绪时点「添加模型」必须拦住
        check(page.evaluate("() => $('modalMask').classList.contains('show')") is False,
              "（前置）当前没有打开的弹窗")
        page.evaluate("() => { mpNew(); }")
        page.wait_for_timeout(600)
        check(page.evaluate("() => $('modalMask').classList.contains('show')") is False,
              "类型清单未就绪时不弹新增表单")
        check(page.evaluate("() => document.body.innerText").find("类型清单未加载") >= 0,
              "类型清单未就绪时说明了原因")
        page.unroute("**/api/models/kinds")
        page.evaluate("() => { mpInit(); }")
        page.wait_for_timeout(1800)
        check(page.evaluate("() => document.querySelectorAll('#mpCards .dscard').length") == len(providers["items"]),
              "点重试后卡片恢复了")

        # 配置列表失败：卡片区进失败态，不留旧卡片
        fail_route("**/api/models/providers**")
        page.evaluate("() => { mpLoad(); }")
        page.wait_for_timeout(1500)
        check(page.evaluate("() => document.querySelectorAll('#mpCards .dscard').length") == 0,
              "配置加载失败时不残留旧卡片")
        check("失败" in page.evaluate("() => $('mpCards').innerText"),
              "配置加载失败时给出原因", page.evaluate("() => $('mpCards').innerText")[:50])
        page.unroute("**/api/models/providers**")
        page.evaluate("() => { mpLoad(); }")
        page.wait_for_timeout(1500)

        # 新增表单：启用勾选框必须真的在，并且能被回读
        page.evaluate("() => { mpNew(); }")
        page.wait_for_timeout(600)
        check(page.evaluate("() => !!document.querySelector('#mpfEnabled')"),
              "新增配置表单里有「启用」勾选框（修复前没有，且更新时写死 true）")
        check(page.evaluate("() => $('mpfEnabled').checked") is True, "新增时默认勾选启用")
        page.evaluate("() => { $('mpfEnabled').checked=false; }")
        check(page.evaluate("() => mpReadForm().enabled") is False,
              "表单能回读出「未勾选」（修复前恒为 true，编辑已停用配置会把它偷偷启用）")
        page.evaluate("() => { closeModal(); }")
        page.wait_for_timeout(400)

        # ================= 数据集三页 =================
        # 第 190 轮：训练数据集页照参考站改成**卡片网格**（页内标题「数据集管理」+
        # 按名称搜索 / 查询 / 创建数据集 + 卡片）；第 191 轮：评测数据集页同样改成卡片网格
        # （左 300px 类别面板 + 基础/自定义两段 + 筛选行 + 卡片）；第 192 轮：问答对页
        # 从「数据集 7 列表格」改成参考站的**问答对表**（9 列，勾选 + 8 列）。
        # 三页各有一块，没有共用表格了。
        print("\n== 页面：qaPairs（问答对表） ==")
        open_page("qaPairs")
        # 期望条数：前端是把各 qa 数据集的样本聚合起来（后端没有跨集列表），
        # 所以期望值也按同样口径算 —— 上限与页面上的 QA_DS_MAX / QA_DS_SAMPLES 一致。
        qa_ds = (ds_by_kind["qa"]["items"] or [])[:20]
        qa_expect = 0
        for _ds in qa_ds:
            _s = unwrap(api_get(f"/api/datasets/{_ds['id']}/samples?limit=200&offset=0")) or {}
            qa_expect += len(_s.get("items") or [])
        check(page.evaluate("() => $('qaKw').placeholder") == "请输入问题、答案",
              "搜索框占位照参考站是「请输入问题、答案」",
              page.evaluate("() => $('qaKw').placeholder"))
        ths = page.evaluate("() => [...document.querySelectorAll('#page-qaPairs table.tb thead th')]"
                            ".map(t=>t.textContent.trim()).slice(1)")
        check(ths == ["问题", "来源方式", "具体来源", "答案", "状态", "问题更新时间",
                      "答案更新时间", "操作"],
              "表头 8 列照参考站顺序", str(ths))
        # 第 208 轮：来源方式 / 具体来源 / 状态 / 答案更新时间 四列有了真字段，筛选与生成答案都启用
        check(page.evaluate("() => $('qaSourceType').disabled") is False,
              "「来源方式」下拉可用（后端已有 source_type）")
        check(page.evaluate("() => $('qaSource').disabled") is False,
              "「具体来源」输入框可用（后端已有 source_ref）")
        check(page.evaluate("() => $('qaGenBtn').disabled") is False,
              "「生成答案」可用（后端已有 /api/datasets/answers/generate）")
        # 参考站这一页有分页条（实测「共 0 条 / 1 / 10条/页」），默认 10 条/页，
        # 所以屏幕上最多 10 行 —— 期望值要按 min(总条数, 每页条数) 算。
        n = page.evaluate("() => document.querySelectorAll('#qaTb tr').length")
        check(n == max(min(qa_expect, 10), 1), "问答对条数与接口一致（按每页 10 条）",
              f"{n} vs {qa_expect}")
        pager = page.evaluate("() => $('qaPager').innerText")
        check("条/页" in pager, "表尾有「条/页」选择器（参考站有分页条）", pager[:40].replace("\n", " "))
        if qa_expect > 10:
            check("2" in pager, "超过一页时出现第 2 页", pager[:60].replace("\n", " "))
        meta = page.evaluate("() => $('qaMeta').textContent")
        check(meta.startswith(f"共 {qa_expect} 条"), "计数行与屏幕上的条数一致", meta[:60])
        if qa_expect:
            first = page.evaluate("() => [...document.querySelectorAll('#qaTb tr')[0]"
                                  ".querySelectorAll('td')].slice(1).map(td=>td.textContent.trim())")
            # 第 208 轮：四列都有真值了 —— 来源方式必须是三种之一，状态必须是 启用/停用
            check(first[1] in ("手动添加", "对话提取", "知识库"),
                  "来源方式渲染的是真值（三种来源之一）", str(first[:3]))
            check(first[4] in ("启用", "停用"), "状态渲染的是真值", first[4])
            # 关键字过滤：参考站占位说「问题、答案」都参与匹配
            page.evaluate("() => { $('qaKw').value='zzz-no-such-token'; qaRender(); }")
            page.wait_for_timeout(300)
            check("没有匹配" in page.evaluate("() => $('qaTb').innerText"),
                  "按关键字过滤后落空态并说明是「没有匹配」")
            page.evaluate("() => { $('qaKw').value=''; qaRender(); }")
            page.wait_for_timeout(300)

        # 列表失败：计数必须清掉、表里给原因与重试
        fail_route("**/api/datasets?kind=qa*")
        page.evaluate("() => { qaLoad(); }")
        page.wait_for_timeout(1300)
        check(page.evaluate("() => $('qaMeta').textContent") == "",
              "加载失败时不留旧的「共 N 条」",
              page.evaluate("() => $('qaMeta').textContent"))
        check("失败" in page.evaluate("() => $('qaTb').innerText"), "加载失败时表格给出原因")
        check("重试" in page.evaluate("() => $('qaTb').innerText"), "给了重试入口")
        page.unroute("**/api/datasets?kind=qa*")
        page.evaluate("() => { qaLoad(); }")
        page.wait_for_timeout(1600)
        check(page.evaluate("() => $('qaMeta').textContent").startswith(f"共 {qa_expect} 条"),
              "重试后恢复")

        # 添加问答对：单条 / 批量两段都在（批量是我们原有的导入能力，收进同一个弹窗）
        page.evaluate("() => { qaNewPair(); }")
        page.wait_for_timeout(700)
        check(page.evaluate("() => !!document.querySelector('#qaAddDs')"),
              "「添加问答对」弹窗里有数据集下拉")
        check(page.evaluate("() => $('qaModeOne').style.display") != "none",
              "默认停在「单条」")
        page.evaluate("() => { qaSetMode('batch'); }")
        page.wait_for_timeout(200)
        check(page.evaluate("() => $('qaModeBatch').style.display") != "none"
              and page.evaluate("() => $('qaModeOne').style.display") == "none",
              "切到「批量」后只显示批量输入框")
        page.evaluate("() => { closeModal(); }")
        page.wait_for_timeout(300)

        # ---- 评测数据集：左类别面板 + 基础/自定义两段 + 卡片网格（第 191 轮）----
        print("\n== 页面：evalDataset（卡片网格 + 类别面板） ==")
        open_page("evalDataset")
        want = ds_by_kind["eval"]
        check(page.evaluate("() => $('evCatKw').placeholder") == "输入类别搜索",
              "左栏类别搜索框占位照参考站是「输入类别搜索」",
              page.evaluate("() => $('evCatKw').placeholder"))
        check(page.evaluate("() => $('evCatAdd').disabled") is True,
              "后端暂无类别接口，加号按钮禁用（不假装能新建）")
        cats = page.evaluate("() => document.querySelectorAll('#evCats .evitem').length")
        check(cats == 1, "类别只有「全部」一项（后端无 category 字段）", f"{cats}")
        check(page.evaluate("() => document.querySelector('#evCats .evitem-d').textContent") == "—",
              "类别描述渲染「—」而不是编一个")
        segs = page.evaluate("() => [...document.querySelectorAll('#page-evalDataset .evseg-i')]"
                             ".map(b=>b.textContent.trim())")
        check(segs == ["基础数据集", "自定义数据集"], "两段文案照参考站", str(segs))
        check(page.evaluate("() => document.querySelector('#page-evalDataset .evseg-i.on')"
                            ".textContent.trim()") == "自定义数据集",
              "默认落在有数据的「自定义数据集」段（基础段后端无来源）")
        check(page.evaluate("() => $('evKw').placeholder") == "请输入数据集名称、描述",
              "筛选框占位照参考站")
        cards = page.evaluate("() => document.querySelectorAll('#evGrid .dscard').length")
        check(cards == len(want["items"]), "卡片数与接口一致", f"{cards} vs {len(want['items'])}")
        check(page.evaluate("() => $('evMeta').textContent")
              == f"共 {len(want['items'])} 个数据集",
              "计数行与屏幕上的卡片数一致",
              page.evaluate("() => $('evMeta').textContent"))
        if want["items"]:
            first = want["items"][0]
            check(page.evaluate("() => document.querySelector('#evGrid .dscard-n').textContent")
                  == first["name"], "卡片标题是数据集名称")
        # 基础数据集段：后端无来源，必须写明原因而不是空白
        page.evaluate("() => evSetSeg('base')")
        page.wait_for_timeout(300)
        check("未接入" in page.evaluate("() => $('evGrid').innerText"),
              "「基础数据集」段说明后端未接入该来源")
        page.evaluate("() => evSetSeg('custom')")
        page.wait_for_timeout(300)
        # 失败态：计数清空、网格给原因与重试
        fail_route("**/api/datasets?kind=*")
        page.evaluate("() => { evLoad(); }")
        page.wait_for_timeout(1300)
        check(page.evaluate("() => $('evMeta').textContent") == "",
              "评测数据集加载失败时不留旧的「共 N 个」",
              page.evaluate("() => $('evMeta').textContent"))
        check("失败" in page.evaluate("() => $('evGrid').innerText"),
              "加载失败时网格给出原因")
        check("重试" in page.evaluate("() => $('evGrid').innerText"), "给了重试入口")
        page.unroute("**/api/datasets?kind=*")
        page.evaluate("() => { evLoad(); }")
        page.wait_for_timeout(1300)
        check(page.evaluate("() => $('evMeta').textContent")
              == f"共 {len(want['items'])} 个数据集", "重试后恢复")
        if want["items"]:
            did = want["items"][0]["id"]
            page.evaluate(f"() => {{ dsView('eval', {did}); }}")
            page.wait_for_timeout(1600)
            check(page.evaluate("() => $('dsDetail_eval').style.display") == "block",
                  "点卡片能打开样本区")
            check(page.evaluate("() => $('dsDM_eval').textContent").startswith("共 "),
                  "样本区写出了样本总数",
                  page.evaluate("() => $('dsDM_eval').textContent"))
            fail_route("**/api/datasets/*/samples*")
            page.evaluate(f"() => {{ dsLoadSamples('eval', {did}); }}")
            page.wait_for_timeout(1300)
            check(page.evaluate("() => $('dsDM_eval').textContent") == "",
                  "样本加载失败时不留旧的「共 N 条」")
            check("失败" in page.evaluate("() => $('dsSTb_eval').innerText"),
                  "样本加载失败时给出原因")
            page.unroute("**/api/datasets/*/samples*")
            page.evaluate(f"() => {{ dsLoadSamples('eval', {did}); }}")
            page.wait_for_timeout(1300)
            page.evaluate("() => { dsHideDetail('eval'); }")
            check(page.evaluate("() => $('dsDetail_eval').style.display") == "none",
                  "「收起」能关掉样本区")
        else:
            check("还没有评测数据集" in page.evaluate("() => $('evGrid').innerText"),
                  "评测数据集空态给了出口（提示先创建）")

        # ---- 训练数据集：卡片网格（第 190 轮）----
        print("\n== 页面：trainDataset（卡片网格） ==")
        open_page("trainDataset")
        want = ds_by_kind["train"]
        check(page.evaluate("() => document.querySelector('#page-trainDataset h3').textContent.trim()")
              == "数据集管理", "训练数据集页内标题是「数据集管理」",
              page.evaluate("() => document.querySelector('#page-trainDataset h3').textContent"))
        check(page.evaluate("() => $('dsKw_train').placeholder") == "按名称搜索",
              "搜索框占位照参考站是「按名称搜索」",
              page.evaluate("() => $('dsKw_train').placeholder"))
        check("创建数据集" in page.evaluate("() => $('dsTrainAdd').innerText"),
              "右侧有「创建数据集」入口")
        cards = page.evaluate("() => document.querySelectorAll('#dsGrid_train .dscard').length")
        check(cards == len(want["items"]), "卡片数与接口一致", f"{cards} vs {len(want['items'])}")
        check(page.evaluate("() => $('dsMeta_train').textContent")
              == f"共 {len(want['items'])} 个数据集",
              "计数行与屏幕上的卡片数一致",
              page.evaluate("() => $('dsMeta_train').textContent"))
        if want["items"]:
            first = want["items"][0]
            check(page.evaluate("() => document.querySelector('#dsGrid_train .dscard-n').textContent")
                  == first["name"], "卡片标题是数据集名称")
            check("创建时间：" in page.evaluate(
                "() => document.querySelector('#dsGrid_train .dscard-t').textContent"),
                "卡片底部有「创建时间：」")

        # 失败态：计数清空、网格给原因与重试
        fail_route("**/api/datasets?kind=*")
        page.evaluate("() => { dsTrainLoad(); }")
        page.wait_for_timeout(1300)
        check(page.evaluate("() => $('dsMeta_train').textContent") == "",
              "训练数据集加载失败时不留旧的「共 N 个」",
              page.evaluate("() => $('dsMeta_train').textContent"))
        check("失败" in page.evaluate("() => $('dsGrid_train').innerText"),
              "加载失败时网格给出原因")
        check("重试" in page.evaluate("() => $('dsGrid_train').innerText"), "给了重试入口")
        page.unroute("**/api/datasets?kind=*")
        page.evaluate("() => { dsTrainLoad(); }")
        page.wait_for_timeout(1300)
        check(page.evaluate("() => $('dsMeta_train').textContent")
              == f"共 {len(want['items'])} 个数据集", "重试后恢复")

        if want["items"]:
            did = want["items"][0]["id"]
            page.evaluate(f"() => {{ dsView('train', {did}); }}")
            page.wait_for_timeout(1600)
            check(page.evaluate("() => $('dsDetail_train').style.display") == "block",
                  "点卡片能打开样本区")
            check(page.evaluate("() => $('dsDM_train').textContent").startswith("共 "),
                  "样本区写出了样本总数",
                  page.evaluate("() => $('dsDM_train').textContent"))
            fail_route("**/api/datasets/*/samples*")
            page.evaluate(f"() => {{ dsLoadSamples('train', {did}); }}")
            page.wait_for_timeout(1300)
            check(page.evaluate("() => $('dsDM_train').textContent") == "",
                  "样本加载失败时不留旧的「共 N 条」")
            check("失败" in page.evaluate("() => $('dsSTb_train').innerText"),
                  "样本加载失败时给出原因")
            page.unroute("**/api/datasets/*/samples*")
            page.evaluate(f"() => {{ dsLoadSamples('train', {did}); }}")
            page.wait_for_timeout(1300)
            # 收起（参考站没有这个面板，是我们自己的样本管理入口，得能收回去）
            page.evaluate("() => { dsHideDetail('train'); }")
            check(page.evaluate("() => $('dsDetail_train').style.display") == "none",
                  "「收起」能关掉样本区")
        else:
            check("请先创建" in page.evaluate("() => $('dsGrid_train').innerText")
                  or "还没有数据集" in page.evaluate("() => $('dsGrid_train').innerText"),
                  "训练数据集空态给了出口（提示先创建）")

        # ================= modelEval =================
        print("\n== 页面：模型评测（modelEval） ==")
        open_page("modelEval")

        # 第 201 轮：整页照参考站改成「左表单 + 右测评日志结果」。
        txt = page.evaluate("() => document.querySelector('#page-modelEval').innerText")
        for label in ("选择模型", "选择数据集", "数据集数量", "并发数", "生成温度"):
            check(label in txt, f"左栏有「{label}」")
        check(page.evaluate("() => $('meConcurrency').disabled"),
              "「并发数」禁用（后端评测接口没有这个参数）")
        check(page.evaluate("() => $('meTemp').disabled"),
              "「生成温度」禁用（后端评测接口没有这个参数）")
        mopts = page.evaluate("() => document.querySelectorAll('#meModel option').length")
        check(mopts >= 1, "模型下拉有选项", f"{mopts}")
        dsopts = page.evaluate("() => document.querySelectorAll('#meDataset option').length")
        check(dsopts >= len(ds_by_kind["eval"]["items"]),
              "评测数据集下拉覆盖接口返回的数据集", f"{dsopts}")
        check("暂无结果" in page.evaluate("() => $('meResultBody').innerText"),
              "结果区初始是空态（不摆一张空表）")

        # 指标接口失败 → 点「开始评测」必须说「未能加载」，不能说「请选择数据集」
        fail_route("**/api/model-eval/metrics")
        page.evaluate("() => { meLoadMetrics(); }")
        page.wait_for_timeout(1300)
        page.evaluate("() => { meCreate(); }")
        page.wait_for_timeout(700)
        body_text = page.evaluate("() => document.body.innerText")
        check("评测指标未能加载" in body_text, "指标没加载出来时报的是「未能加载」")
        check("请先选择评测数据集" not in body_text,
              "没有把「加载失败」错报成「你没选数据集」（那会把用户引向错误方向）")
        page.unroute("**/api/model-eval/metrics")
        page.evaluate("() => { meLoadMetrics(); }")
        page.wait_for_timeout(1200)
        check(page.evaluate("() => meMetricsList.length") > 0, "指标清单重试后恢复")

        # 模型评测记录：参考站是个入口按钮，点开是历史任务
        page.evaluate("() => { meHistory(); }")
        page.wait_for_timeout(1500)
        hist = page.evaluate("() => $('meHistBox').innerText")
        check(f"共 {tasks['total']} 个任务" in hist, "记录里的任务计数与接口一致", hist[:40])
        fail_route("**/api/model-eval/tasks")
        page.evaluate("() => { meLoadTasks(); }")
        page.wait_for_timeout(1300)
        check("失败" in page.evaluate("() => $('meHistBox').innerText"),
              "任务记录加载失败时给出原因")
        page.unroute("**/api/model-eval/tasks")
        page.evaluate("() => { meLoadTasks(); }")
        page.wait_for_timeout(1300)
        check(f"共 {tasks['total']} 个任务" in page.evaluate("() => $('meHistBox').innerText"),
              "重试后任务记录恢复")
        page.evaluate("() => { meHistoryClose(); }")
        page.wait_for_timeout(300)

        # 离开页面必须停掉轮询
        check(page.evaluate("() => curPageId") == "modelEval",
              "（前置）当前页确实是 modelEval", str(page.evaluate("() => curPageId")))
        # 先把页面自己的定时器停掉再装探针：直接覆盖 mePollTimer 会泄漏真定时器
        page.evaluate("() => { meStopPoll(); mePollTimer=setInterval(()=>{}, 1000); }")
        check(page.evaluate("() => mePollTimer !== null"), "（前置）轮询定时器确实起来了")
        page.evaluate("() => { showPage('chat'); }")
        page.wait_for_timeout(700)
        check(page.evaluate("() => mePollTimer === null"),
              "离开模型评测页后轮询被停掉（修复前会一直在后台请求）")
        check(page.evaluate("() => meAway === true"),
              "离开时记下了「已经走了」（迟到响应才不会把轮询拉起来）")

        # ============ 系统监控：/info 显示的必须是真值 ============
        # 修复前：/info 的 llm_provider 读的是 config.yaml 里**不存在**的 llm 段
        # （全仓也没有 config.set("llm...")），于是恒等于硬编码兜底 "tongyi"。
        # 而监控页「系统信息」把这个 JSON 原样 <pre> 出来 —— 用户看到的提供商
        # 既不是配置里的、也不是实际生效的。
        # 第 195 轮：「主题配置」页（原系统设置）照参考站换成外观配置，不再渲染 /info，
        # 这一段只剩系统监控页一个宿主（少 3 条断言，下限已按实测重设）。
        print("\n== 页面：系统监控（/info 报的是真值吗） ==")
        info = api_get("/info") or {}
        live = (api_get("/api/models/current") or {}).get("current_provider")
        check(bool(live), "（前提）拿到实际生效的提供商", str(live))
        for pid, box in (("monitor", "sysInfo"),):
            open_page(pid)
            # 第 25 轮：原来这里是「切页后固定 sleep 1500ms 再读」——
            # 与本项目第 16 轮登记过的「脚本与在途请求赛跑」是同一类。
            # 实测同一份代码两次运行一绿一红（读到的是「加载中…」）。
            # 判据：**要断言「渲染完了」，就等它真的渲染完**，不要猜时长。
            try:
                page.wait_for_function(
                    f"() => {{ const e=$('{box}');"
                    " return !!e && e.innerText.includes('llm_provider'); }",
                    timeout=20000,
                )
            except Exception:
                pass
            txt = page.evaluate(f"() => $('{box}').innerText")
            check('"llm_provider"' in txt, f"{pid} 页确实把 /info 渲染出来了", txt[:50].replace("\n", " "))
            check(f'"llm_provider": "{live}"' in txt,
                  f"{pid} 页显示的提供商与实际生效一致", f"期望 {live}")
            check("tongyi" not in txt, f"{pid} 页不再出现硬编码兜底串 tongyi")
        check((info.get("config") or {}).get("llm_provider") == live,
              "/info 的 llm_provider 与 /api/models/current 同源",
              f"{(info.get('config') or {}).get('llm_provider')} vs {live}")
        check("cache_backend" in (info.get("config") or {}),
              "/info 报的是真实缓存后端，而不是幽灵键 cache.enabled")
        check("cache_enabled" not in (info.get("config") or {}),
              "幽灵键 cache.enabled 已消失")

        # ================= 全站导航 =================
        print("\n== 全站导航 ==")
        nav = page.evaluate("() => [...document.querySelectorAll('.nav-item')].map(n=>n.dataset.id)")
        # 页数问页面自己的 `NAV`（第 85 轮）：原先写死 `>= 33`，而事实早已是 41 ——
        # 一个「不小于 33」的下限在 41 页的站里等于**放掉 8 页**，
        # 而且它拿的是**旧事实**（判据见 `_ui_ruler.NAV_COUNT_JS`）。
        navc = page.evaluate(NAV_COUNT_JS)
        unregistered = page.evaluate(
            "() => [...document.querySelectorAll('.nav-item')].map(n=>n.dataset.id)"
            ".filter(id=>!pages[id])"
        )
        check(not unregistered, "每个导航项都有对应页面", "; ".join(unregistered))
        check(len(nav) == navc["visiblePages"],
              f"导航项数量与 NAV 相符（{len(nav)}/{navc['visiblePages']}）")
        err_before = len(errors)
        for pid in nav:
            page.evaluate(f"() => showPage('{pid}')")
            page.wait_for_timeout(220)
        check(len(errors) == err_before, "逐个打开全部页面无新增 JS 报错",
              "; ".join(errors[err_before:][:3]))

        check(not errors, "全程无 JS 报错", "; ".join(errors[:3]))
        real_bad = [b for b in bad if "500" not in b]
        check(not real_bad, "全程无非预期失败请求", "; ".join(real_bad[:3]))

        browser.close()

    return _RULER.finish()


if __name__ == "__main__":
    sys.exit(main())
