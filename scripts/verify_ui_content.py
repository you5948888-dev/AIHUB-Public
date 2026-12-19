"""内容生成页端到端验收（第 12 轮）。

本轮 §8 整表走查的对象是「模板生成」+「生成记录」两个页面。四个缺陷
都是**先取证再修**的，脚本里对每一条都留了「改之前是什么样」的注释。

四个容易踩的坑（都写进脚本了）：

1. **必须等 boot 跑完再 showPage。** `pages` 注册在 `bootOnce()` 之前，
   而 boot 末尾会 `showPage('chat')`；只等 `pages` 存在就切页会被顶掉。
2. **`page.evaluate` 会 await 返回的 Promise。** `() => ctGenerate()` 是
   async 函数，直接返回 Promise 会把脚本挂住几十秒；写成块体 `() => { … }`。
3. **停止按钮要「生成中」才有意义。** 模型返回很快时流早就结束了，
   量到的 display 一定是收回后的状态，会误判成「没生效」。
4. **守卫要能对旧代码失败。** 「失败时分页条为空」这种断言，在数据
   不超过一页时本来就为空，等于没断言——所以先 `pagerReset` 把分页逼出来，
   确认它真的渲染了，再去验失败态。

**第 85 轮修补**：第 54 轮把「分类筛选」的权威来源搬到了数据态
``window.__crCat``（下拉选项按已加载记录**动态**生成），而本脚本仍在
``$('crCat').value='__probe__'`` 上写 DOM —— 筛选压根没生效，读到的是全部
40 行，后面三条「按分类筛选 / 批量删除后…」的断言全红在一个**假前提**上。
现在改走真入口 ``crCatSet()``（下拉 onchange 调的就是它），并在需要清空筛选的
两处**连数据态一起清**。这与第 76 轮删掉 ``window.__iqPage``、第 85 轮
``trLoad`` 被覆盖是同一族：**尺子在探一个已经被搬走/删掉的机制**。

用法：
    # 先起服务
    DATABASE_URL="sqlite:///<仓库根>/data/af_walk.db" PORT=8098 \
      PYTHONPATH="<仓库根>/.pylibs" python -m app.main
    # 再跑
    PYTHONPATH="<仓库根>/.pylibs" python scripts/verify_ui_content.py [base_url]

退出码 0 = 全部通过。
"""

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# 仓库根（第 39 轮）：下面那句报错提示要把**本机真实路径**念给用户听，
# 写死盘符会在目录改名后指着一个不存在的地方。`as_posix()` 给出 `D:/repo`
# 形式 —— `sqlite:///` 需要的就是这个写法。
_REPO_ROOT = Path(__file__).resolve().parent.parent

from scripts._ui_ruler import Ruler, browser_stack, load_playwright, require_service  # noqa: E402

import httpx
sync_playwright, _PW_NO_ENV = load_playwright()

#: 命令行面（第 128 轮 W66）：位置参数与 ``AF_BASE`` 同一语义（位置参数优先）；
#: 拼错的开关当场报错 —— 原先多余参数被静默忽略，``--self-chek`` 照样跑完。
BASE = next((a for a in sys.argv[1:] if not a.startswith("-")), None) or os.environ.get("AF_BASE", "http://127.0.0.1:8098")

#: 参数门必须排在「无浏览器 / 服务未就绪」两次退出之前，否则拼错的开关会拿到
#: 退出码 4，把「参数错了」伪装成「没量成」。
_ARGS = {"prog": "verify_ui_content.py", "summary": "浏览器验收：内容生成页", "flags": (), "positional": 1}

if __name__ == "__main__":
    from _cli_guard import guard

    _rc = guard(sys.argv[1:], **_ARGS)
    if _rc is not None:
        sys.exit(_rc)
CHROME = r"C:\Users\admin\AppData\Local\ms-playwright\chromium-1124\chrome-win\chrome.exe"
PROBE_TAG = "__r12probe__"

# 断言记进共享尺子（第 34 轮）。min_checks 是**下限**，取第 34 轮实测值：
# 低于它说明这把尺子没量到东西（断言被删、循环提前退出、分支不再走到），
# 那时「全绿」不可采信。
_RULER = Ruler("content", min_checks=51)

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


def _session_scope():
    """拿一个会话。脚本不在应用进程里，得自己按同一个 DATABASE_URL 初始化。

    必须显式指定 URL，否则会退到 config.yaml 的默认库——那样临时记录
    会落在**生产库**上，比不清理更糟。
    """
    from app.core.database import DatabaseFactory

    if not DatabaseFactory._initialized:  # noqa: SLF001
        url = os.environ.get("DATABASE_URL")
        if not url:
            raise RuntimeError(
                "请先导出 DATABASE_URL（与服务进程一致），例如 "
                f'DATABASE_URL="sqlite:///{_REPO_ROOT.as_posix()}/data/af_walk.db"'
            )
        DatabaseFactory.initialize(url)
    return DatabaseFactory.session_scope()


def seed_probe_records(n: int = 3) -> list[int]:
    """落几条可辨认的临时记录，供批量删除做真删往返。

    走界面生成太慢（每次要等模型），而这里要验的是「删」不是「生成」。
    用完立刻删干净，不留痕。
    """
    from app.models.content_record import ContentRecord

    ids = []
    with _session_scope() as session:
        for i in range(n):
            rec = ContentRecord(
                template_id=PROBE_TAG,
                template_name="走查临时记录",
                category="__probe__",
                params_json=json.dumps({"values": {}, "tone": None, "length": None}),
                output=f"第 12 轮走查临时记录 {i}",
                model="probe",
                char_count=12,
                elapsed_ms=1,
            )
            session.add(rec)
            session.flush()
            ids.append(rec.id)
    return ids


def cleanup_probe_records() -> int:
    """把残留的走查临时记录删掉（上一次跑崩了会留下）。"""
    from app.models.content_record import ContentRecord

    with _session_scope() as session:
        rows = session.query(ContentRecord).filter(ContentRecord.template_id == PROBE_TAG).all()
        n = len(rows)
        for r in rows:
            session.delete(r)
    return n


def main() -> int:
    # 服务没起 = **无环境**（退出码 4）（第 80 轮）：原先这里 `return 2`，
    # 而 2 是 `EXIT_SELF_CHECK_FAILED`（尺子坏了、数字不可采信）的码，张冠李戴。
    require_service(_RULER, BASE)

    stale = cleanup_probe_records()
    if stale:
        print(f"  （清掉上一次残留的临时记录 {stale} 条）")
    probe_ids = seed_probe_records(3)
    print(f"  临时记录 id = {probe_ids}")

    tmpl = api_get("/api/content/templates")["data"]

    with browser_stack(_RULER) as p:
        exe = CHROME if Path(CHROME).exists() else None
        browser = p.chromium.launch(executable_path=exe, args=["--no-proxy-server"])
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        errors: list[str] = []
        bad: list[str] = []
        gen_bodies: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on(
            "response",
            lambda r: bad.append(f"{r.status} {r.request.method} {r.url}") if r.status >= 400 else None,
        )
        page.on(
            "request",
            lambda req: gen_bodies.append(req.post_data or "")
            if "/api/content/generate" in req.url
            else None,
        )

        def open_page(pid: str):
            page.goto(BASE, wait_until="domcontentloaded")
            page.wait_for_function(
                f"() => typeof pages === 'object' && !!pages.{pid}"
                " && !!document.querySelector('.page.active')",
                timeout=20000,
            )
            page.evaluate(f"() => showPage('{pid}')")
            page.wait_for_timeout(1600)

        def fill_form(value: str):
            page.evaluate(
                "(v) => document.querySelectorAll('#ctForm [data-v]')"
                ".forEach(el => { el.value = v; })",
                value,
            )

        def wait_gen_done(timeout: int = 120000):
            page.wait_for_function(
                "() => { const m=document.getElementById('ctMeta').textContent;"
                " return m && m.indexOf('生成中') === -1; }",
                timeout=timeout,
            )

        open_page("content")

        # ---- 1. 模板库加载态与计数 ----
        # 重建后计数文案是「N 个模板」（不是「N 个」）—— 判据跟着文案走，别只改一半。
        check(
            page.evaluate("() => $('ctCount').textContent")
            == f"{len(tmpl['templates'])} 个模板",
            "模板库计数与接口一致",
            page.evaluate("() => $('ctCount').textContent"),
        )
        check(
            page.evaluate("() => document.querySelectorAll('#ctTpl option').length")
            == len(tmpl["templates"]),
            "模板列表条数与接口一致",
        )

        # ---- 2. 语气/篇幅：模板声明时控件改作模板变量输入 ----
        # 第 128 轮修：本轮重建后模板列表从 ``#ctList .conv`` 改成 ``#ctTpl option``，
        # 篇幅控件从 ``ctLength`` 改成 ``ctChars``；旧探针在运行时撞 null。
        page.evaluate("() => ctSelect('social_post')")
        page.wait_for_timeout(400)
        check(
            page.evaluate("() => $('ctTone').dataset.soft") == "var"
            and page.evaluate("() => $('ctChars').dataset.soft") == "var",
            "模板声明「语气/篇幅」时控件改作模板变量输入",
        )
        tone_opts = page.evaluate("() => [...$('ctTone').options].map(o => o.textContent)")
        check(
            tone_opts == ["请选择语言风格"] + list(tmpl.get("tones") or []),
            "语言风格选项来自接口 tones（前端不写死清单）",
            str(tone_opts)[:80],
        )
        check(
            bool(page.evaluate("() => $('ctTone').title")),
            "下拉有说明（tooltip）",
            page.evaluate("() => $('ctTone').title"),
        )

        # ---- 3. 声明过的软参数不再多给一套输入 ----
        # 重建后 ``ctGenerate`` 用 ``#ctTone`` 覆盖 ``values['语气']``；若去重名单
        # 写错键名，这里会多出一个被无声丢弃的文本框。
        check(
            page.evaluate("() => document.querySelectorAll('#ctVars [data-v=\"语气\"]').length") == 0,
            "声明「语气」的模板不再渲染同名的第二套输入",
        )
        check(
            page.evaluate(
                "() => [...document.querySelectorAll('#ctVars [data-v]')].map(x => x.dataset.v)"
            )
            == ["主题", "平台"],
            "去重只去掉固定项，模板自己的其它变量照常渲染",
            str(page.evaluate("() => [...document.querySelectorAll('#ctVars [data-v]')].map(x => x.dataset.v)")),
        )

        # ---- 4. 未声明该变量的模板仍是软参数 ----
        page.evaluate("() => ctSelect('ad_slogan')")
        page.wait_for_timeout(400)
        check(
            page.evaluate("() => $('ctTone').dataset.soft") == "param",
            "未声明该变量的模板下，下拉仍是软参数",
        )

        # ---- 5. 请求体：声明过的软参数不再重复发送 ----
        # 先把下拉选上，才看得出「发没发」
        page.evaluate("() => { $('ctTone').value='活泼幽默'; }")
        fill_form("AIHUB")
        gen_bodies.clear()
        page.evaluate("() => { ctGenerate(); }")
        wait_gen_done()
        body_param = json.loads(gen_bodies[-1]) if gen_bodies else {}
        check(
            body_param.get("tone") == "活泼幽默",
            "模板未声明时，下拉作为软参数随请求发出",
            f"tone={body_param.get('tone')!r}",
        )

        page.evaluate("() => ctSelect('social_post')")
        page.wait_for_timeout(400)
        page.evaluate("() => { $('ctTone').value='活泼幽默'; }")
        page.evaluate(
            "() => { document.querySelectorAll('#ctForm [data-v]')"
            ".forEach(el => { if(!el.value) el.value = '走查'; }); }"
        )
        gen_bodies.clear()
        page.evaluate("() => { ctGenerate(); }")
        wait_gen_done()
        body_var = json.loads(gen_bodies[-1]) if gen_bodies else {}
        # 重建后请求体固定带 tone/length 两个键，未声明时值为 null ——
        # 判据要看「值为空」而不是「键不存在」（后者是旧前端的写法）。
        check(
            not body_var.get("tone") and not body_var.get("length"),
            "模板已声明时，同名下拉不再作为软参数重复发送（矛盾指令的根源）",
            f"tone={body_var.get('tone')!r} length={body_var.get('length')!r}",
        )
        check(
            (body_var.get("values") or {}).get("语气") == "活泼幽默",
            "该模板下语气走的是模板变量",
            str((body_var.get("values") or {}).get("语气")),
        )

        # ---- 6. 生成：停止按钮的出现与收回 ----
        page.evaluate("() => ctSelect('ad_slogan')")
        page.wait_for_timeout(300)
        fill_form("AIHUB")
        check(
            page.evaluate("() => $('ctStopBtn').offsetParent === null"),
            "生成前停止按钮不可见",
        )
        page.evaluate("() => { ctGenerate(); }")
        page.wait_for_timeout(1200)
        check(
            page.evaluate("() => $('ctStopBtn').offsetParent !== null"),
            "生成中停止按钮可见",
        )
        wait_gen_done()
        check(
            page.evaluate("() => $('ctStopBtn').offsetParent === null"),
            "生成结束后停止按钮已收回（改之前会一直挂着）",
        )
        check(
            page.evaluate("() => $('ctMeta').innerHTML.indexOf('记录 #') > -1"),
            "生成完成后显示了记录号",
            page.evaluate("() => $('ctMeta').textContent"),
        )
        check(
            page.evaluate("() => !!document.querySelector('#ctMeta a[onclick^=\"ctOpenRecord\"]')"),
            "记录号是可点击的链接（不是死数字）",
        )
        check(
            page.evaluate("() => window.__ctAbort === null"),
            "生成结束后中断句柄已清空（不留残留控制器）",
        )

        # ---- 7. 停止：已生成内容必须保留 ----
        # 必须**等到真的有内容流出来**再停。模型有时会先「想」几秒才吐第一个字，
        # 此时 $('ctResult') 还是空的，量到的「0 → 0」什么也证明不了。
        # 万一流已经跑完，停就成了空操作，重来一次。
        stopped_meta = ""
        before_stop = after_stop = 0
        for _ in range(3):
            page.evaluate("() => ctSelect('work_summary')")
            page.wait_for_timeout(400)
            fill_form("本周")
            page.evaluate("() => { ctGenerate(); }")
            page.wait_for_function("() => $('ctResult').textContent.length > 5", timeout=90000)
            before_stop = page.evaluate("() => $('ctResult').textContent.length")
            page.evaluate("() => { ctStop(); }")
            page.wait_for_timeout(1500)
            stopped_meta = page.evaluate("() => $('ctMeta').textContent")
            after_stop = page.evaluate("() => $('ctResult').textContent.length")
            if "已停止" in stopped_meta:
                break
        check("已停止" in stopped_meta, "停止后状态明确写「已停止生成」", stopped_meta)
        check(
            before_stop > 5 and after_stop >= before_stop,
            "停止后已生成的内容没有被清掉",
            f"{before_stop} → {after_stop}",
        )
        check(
            page.evaluate("() => $('ctStopBtn').offsetParent === null"),
            "停止后停止按钮也收回",
        )

        # ---- 8. 生成记录：列表口径 ----
        page.evaluate("() => showPage('contentHistory')")
        page.wait_for_timeout(1600)
        total = api_get("/api/content/records?limit=200")["data"]["total"]
        meta = page.evaluate("() => $('crMeta').textContent")
        check(meta == f"共 {total} 条", "记录总数与接口一致", f"页面「{meta}」接口 {total}")
        # 第 25 轮更正：生成记录页是**分页**的（`pagerReset('cr.records',40)`）。
        # 原来这里断言「行数 == 总数」，只在库里不足一页时才成立——
        # 记录数涨到 147 之后必然失败。**验收脚本的断言绑定了「当时还没有分页」
        # 这个事实**，而分页是正当设计：正确的契约是
        # 「行数 == min(总数, 单页上限)」+「超出时如实给出加载更多」。
        limit = page.evaluate("() => pagerState('cr.records').limit")
        rows = page.evaluate("() => document.querySelectorAll('[data-crsel]').length")
        check(
            rows == min(total, limit),
            "列表行数与接口一致（受单页上限约束）",
            f"rows={rows} min(total={total}, limit={limit})={min(total, limit)}",
        )
        if total > limit:
            more = page.evaluate("() => $('crMore').innerText")
            check(
                "加载更多" in more and str(limit) in more,
                "总数超出单页时如实给出「加载更多（已显示 N / 总数）」",
                more.replace("\n", " "),
            )
        check(
            page.evaluate("() => document.querySelectorAll('#crTb tr').length") > 0
            and page.evaluate("() => $('crTb').innerText.indexOf('暂无') === -1"),
            "有数据时不会误显示空态",
        )

        # ---- 9. 详情卡：出口齐 ----
        first_id = page.evaluate("() => +document.querySelector('[data-crsel]').dataset.crsel")
        page.evaluate("(id) => { crView(id); }", first_id)
        page.wait_for_timeout(1200)
        check(
            page.evaluate("() => $('crDetailCard').style.display !== 'none'"),
            "点「查看」能打开详情卡",
        )
        btns = page.evaluate("() => $('crDetailCard').innerText")
        check(
            "复制正文" in btns and "下载" in btns and "复用参数再生成" in btns,
            "详情卡出口齐（复制 / 下载 / 复用再生成）",
            btns.replace("\n", " ")[:60],
        )

        # ---- 10. 列表列照参考站（第 186 轮）----
        # 参考站的「我的报告」只有 标题 / 最近编辑 / 操作 三列，没有勾选列与批量条；
        # 原来第 10–12 节量的「勾选跨重渲染保留 / 换筛选清空 / 批量删除」三条随之撤掉。
        page.evaluate("() => crLoad()")
        page.wait_for_timeout(1500)
        heads = page.evaluate("() => [...document.querySelectorAll('#crTb')].length && "
                              "[...document.querySelectorAll('.tb thead th')].map(e=>e.innerText.trim())")
        check(
            heads[:3] == ["标题", "最近编辑", "操作"],
            "「我的报告」三列照参考站（标题 / 最近编辑 / 操作）",
            f"实测 {heads[:4]}",
        )
        check(
            page.evaluate("() => document.querySelectorAll('[data-crsel]').length") == 0,
            "勾选列已随列撤掉（参考站没有）",
        )

        # ---- 13. 接口失败时统计与分页一起进失败态 ----
        # 注意用 crLoad(true)：crLoad() 非追加分支会把 limit 重置回 40，
        # 数据不超过一页时分页条本来就是空的——那样后面的断言等于没断言。
        page.evaluate("() => { window.__crCat=''; $('crCat').value=''; pagerReset('cr.records', 2); }")
        page.evaluate("() => crLoad(true)")
        page.wait_for_timeout(1500)
        check(
            page.evaluate("() => $('crMore').innerHTML.trim().length > 0"),
            "（前置）分页条确实渲染出来了，后面的断言才有意义",
        )
        check(
            page.evaluate("() => $('crMeta').textContent").startswith("共 "),
            "（前置）正常加载时统计是真实数字",
            page.evaluate("() => $('crMeta').textContent"),
        )
        page.route("**/api/content/records*", lambda route: route.abort())
        page.evaluate("() => crLoad()")
        page.wait_for_timeout(1600)
        check(
            page.evaluate("() => $('crMeta').textContent") == "",
            "加载失败时不再挂着上一次的「共 N 条」",
            f"crMeta={page.evaluate('() => $(`crMeta`).textContent')!r}",
        )
        check(
            page.evaluate("() => $('crMore').innerHTML") == "",
            "加载失败时分页条一并清掉（不留可点的假分页）",
        )
        check(
            page.evaluate("() => /失败|错误/.test($('crTb').innerText)"),
            "加载失败时表格给出失败原因",
            page.evaluate("() => $('crTb').innerText").replace("\n", " ")[:60],
        )
        page.unroute("**/api/content/records*")
        page.evaluate("() => crLoad()")
        page.wait_for_timeout(1500)
        check(
            page.evaluate("() => $('crMeta').textContent").startswith("共 "),
            "恢复后能重新加载出来",
            page.evaluate("() => $('crMeta').textContent"),
        )

        # ---- 14. 模板生成 → 记录详情：出口闭环 ----
        page.evaluate("() => showPage('content')")
        page.wait_for_timeout(1000)
        rec_id = page.evaluate(
            "() => { const a=document.querySelector('#ctMeta a[onclick^=\"ctOpenRecord\"]');"
            " return a ? +a.getAttribute('onclick').match(/\\d+/)[0] : null; }"
        )
        if rec_id is None:
            rec_id = api_get("/api/content/records?limit=1")["data"]["items"][0]["id"]
        page.evaluate("(id) => { ctOpenRecord(id); }", rec_id)
        page.wait_for_timeout(2200)
        check(page.evaluate("() => curPageId") == "contentHistory", "从生成结果能跳到生成记录页")
        check(
            page.evaluate("() => $('crDetailCard').style.display !== 'none'")
            and str(rec_id) in page.evaluate("() => $('crDetailTitle').textContent"),
            "跳过去后详情卡已打开且正是那条记录",
            page.evaluate("() => $('crDetailTitle').textContent"),
        )

        # ---- 15. 空态要有出口 ----
        # 记录列表为空时只写「暂无生成记录」，用户不知道下一步该干什么。
        # 用 route 直接喂一个空列表，避免为了造空态去删真实数据。
        page.route(
            "**/api/content/records*",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps({"status": "success", "data": {"items": [], "total": 0}}),
            ),
        )
        # 同理要**连数据态一起清**：只清 <select> 的话，``__crCat`` 还停在
        # 上一步设的 ``__probe__``，空态文案会变成「该分类下暂无记录」，
        # 下面那条「空态文案明确」就量错了东西。
        page.evaluate("() => { window.__crCat=''; $('crCat').value=''; crLoad(); }")
        page.wait_for_timeout(1200)
        check(
            page.evaluate("() => $('crMeta').textContent") == "共 0 条",
            "空数据时统计如实写 0",
            page.evaluate("() => $('crMeta').textContent"),
        )
        empty_txt = page.evaluate("() => $('crTb').innerText")
        check("还没有生成记录" in empty_txt, "空态文案明确", empty_txt.replace("\n", " ")[:40])
        check(
            page.evaluate("() => !!document.querySelector('#crTb button')"),
            "空态给了出口按钮（不再是一句无路可走的「暂无记录」）",
        )
        page.unroute("**/api/content/records*")
        page.evaluate("() => crLoad()")
        page.wait_for_timeout(1400)

        # ---- 16. 模板库加载失败可重试 ----
        # 模板库是这一页的唯一入口；失败后没有重试按钮就是死路一条，
        # 因为页面 init 只跑一次（p.inited 已置真）。
        page.route("**/api/content/templates", lambda route: route.abort())
        page.goto(BASE, wait_until="domcontentloaded")
        page.wait_for_function(
            "() => typeof pages === 'object' && !!pages.content"
            " && !!document.querySelector('.page.active')",
            timeout=20000,
        )
        page.evaluate("() => showPage('content')")
        page.wait_for_timeout(2000)
        check(
            page.evaluate("() => /加载失败/.test($('ctVars').innerText)"),
            "模板库加载失败时给出失败原因",
            page.evaluate("() => $('ctVars').innerText").replace("\n", " ")[:50],
        )
        check(
            page.evaluate("() => $('ctCount').textContent") == "",
            "模板库加载失败时不显示计数（不留假数字）",
            f"ctCount={page.evaluate('() => $(`ctCount`).textContent')!r}",
        )
        check(
            page.evaluate("() => /重试/.test($('ctVars').innerText)"),
            "模板库加载失败给了重试入口",
        )
        page.unroute("**/api/content/templates")
        page.evaluate("() => { ctLoad(); }")
        page.wait_for_timeout(1600)
        check(
            page.evaluate("() => document.querySelectorAll('#ctTpl option').length")
            == len(tmpl["templates"]),
            "点重试后模板库真的恢复了",
            f"{page.evaluate('() => document.querySelectorAll(`#ctTpl option`).length')} 条",
        )

        # ---- 17. 无脚本错误 / 无失败请求 ----
        check(not errors, "全程无 JS 报错", "; ".join(errors[:3]))
        real_bad = [b for b in bad if "/api/content/records" not in b]
        check(not real_bad, "全程无非预期失败请求", "; ".join(real_bad[:3]))

        browser.close()

    cleanup_probe_records()
    return _RULER.finish()


if __name__ == "__main__":
    sys.exit(main())
