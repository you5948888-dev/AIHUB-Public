"""第 23 轮立、第 126 轮随「独立登录页」重写的鉴权验收尺子。

最初（第 23 轮）验收的是「鉴权中间件 + 401 弹窗登录」：

    /api/users      200  直接列出用户名
    /api/apikeys    200  直接列出密钥前缀

`require_auth` 只挂在 ``/api/auth/me`` 与 ``/api/auth/refresh`` 上，
而前端从不调用它们——整套 JWT / RBAC 从来没被执行过。

第 126 轮用户报「前端没有做登录界面」：当时的登录只有两种形态——
首屏 401 之后弹一个模态框，以及退出登录时往内容区塞一块「登录墙」。
鉴权关闭时两者都看不到，观感就是「没有登录界面」
（第 126 轮当时出厂默认是 ``false``；第 143 轮起出厂默认已改为 ``true``，
默认启动就落在独立登录页。这里记的是当时的状态，脚本本身仍用环境变量
显式打开鉴权来验收）。
本轮改为**独立全屏登录页** ``#afLoginGate``（``.app`` 的兄弟节点，
不占内容区），``boot()`` 先问鉴权状态、再决定渲染登录页还是应用。

本脚本验收修复后的行为：

· 无凭据打业务接口 → 401；页面 / 探针 / 登录 / 状态查询 → 200；
· 用公开默认密钥伪造的 Token → 401（不依赖开关）；
· 真浏览器：首屏直接是登录页（应用尚未渲染），页面上有服务状态；
· 错误口令 → 页面内报错且不登录；口令可显隐；记住密码只存密文、退出后回填；
· 登录成功后登录页关闭、应用才启动、页面数据真的重取；
· 每个请求都带上 ``Authorization``；刷新不掉登录；
· 退出登录 → 回到登录页，业务接口重新 401，但页面 DOM 一个不少；
· 再登录 → 应用恢复；深链 ``#/kb`` 登录后落到知识库；
· 独立页 runtime.html 的三处 fetch 也带凭据。

用法：先起服务（带 AF_AUTH_ENABLED=true），再跑本脚本。
"""

import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts._ui_ruler import (  # noqa: E402
    NAV_COUNT_JS,
    CaptchaSolveError,
    Ruler,
    browser_stack,
    load_playwright,
    login_body,
    nav_click,
    require_service,
    solve_captcha,
)

import httpx
sync_playwright, _PW_NO_ENV = load_playwright()

BASE = os.environ.get("AF_BASE", "http://127.0.0.1:8098")
CHROME = r"C:\Users\admin\AppData\Local\ms-playwright\chromium-1124\chrome-win\chrome.exe"
PUBLIC_DEFAULT = "your-secret-key-change-in-production"

# 断言记进共享尺子（第 34 轮）。min_checks 是**下限**，取第 148 轮实测值 87
# （第 144 轮 86 + 本轮「退出后口令回填」与「本地只存密文」两条、删掉旧的
# 「退出后口令框为空」一条：-1+2=+1）：
# 低于它说明这把尺子没量到东西（断言被删、循环提前退出、分支不再走到），
# 那时「全绿」不可采信；高于它说明加了断言却没重新记录（严格档会判 5）。
_RULER = Ruler("auth", min_checks=87)

# 浏览器栈不可用 → 声明「无环境」（第 78 轮）。退出码 4 与「失败」(1) 分开 ——
# 两者的修法完全相反：去装浏览器 vs 去修布局。
if _PW_NO_ENV:
    _RULER.mark_no_env(_PW_NO_ENV)
    sys.exit(_RULER.finish())
check = _RULER.check

# 服务没起 → 声明「无环境」（退出码 4）（第 80 轮）。**本文件原先没有这道预检**：
# 第一个业务请求就把 httpx 的 ConnectError 抛出去 → 解释器给的退出码 1，
# 与「尺子真的量到了缺陷」同形，而修法完全相反（去起服务 vs 去修鉴权）。
require_service(_RULER, BASE)


def head(title):
    print()
    print("=" * 72)
    print(title)
    print("=" * 72, flush=True)


def fill_captcha(page):
    """登录页若开着验证码，就从共享目录读出答案填进去（第 144 轮）。

    返回「页面上有没有这一栏」。读不到答案 = **尺子没量成**（退出码 4）：
    页面说要验证码，而尺子读不到那张图的记录，说明 ``AF_CAPTCHA_DIR``
    与服务端不一致 —— 那不是被测对象的毛病（判据同第 66/78/79/80 轮）。
    """
    shown = page.evaluate(
        "() => { const f = document.getElementById('afGateCaptchaField');"
        " return !!f && !f.hidden; }"
    )
    if not shown:
        return False
    try:
        solve_captcha(page)
    except CaptchaSolveError as exc:
        _RULER.mark_no_env(str(exc))
        sys.exit(_RULER.finish())
    return True


# 沙箱里 http_proxy 会劫持 127.0.0.1，必须 trust_env=False
client = httpx.Client(base_url=BASE, trust_env=False, timeout=15.0)

head("① 无凭据打业务接口：必须全部被拒")
LEAKED = [
    "/api/users",
    "/api/agents",
    "/api/knowledge-base/bases",
    "/api/apikeys",
    "/api/conversations",
    "/api/runtime/runs",
]
for p in LEAKED:
    r = client.get(p)
    check(r.status_code == 401, f"{p} 无凭据 → 401", f"实际 {r.status_code}")

head("② 页面与「还没有身份时就得能用」的接口：必须仍然可达")
for p in ("/", "/health", "/metrics/prometheus", "/api/auth/status", "/docs"):
    r = client.get(p)
    check(r.status_code == 200, f"{p} → 200", f"实际 {r.status_code}")

st = client.get("/api/auth/status").json().get("data", {})
check(st.get("enabled") is True, "状态接口如实上报「鉴权已启用」", str(st))
check("secret" not in str(st.get("secret_source", "")), "状态接口不返回密钥本身", str(st.get("secret_source")))
check(st.get("secret_source", "").startswith(("env:", "config:")), "密钥来自显式配置（非临时随机）", str(st))

head("③ 用公开默认密钥伪造的 Token：必须被拒（与开关无关）")
import jwt  # noqa: E402

forged = jwt.encode({"sub": "forged", "user_id": 999, "is_admin": True}, PUBLIC_DEFAULT, algorithm="HS256")
r = client.get("/api/users", headers={"Authorization": "Bearer " + forged})
check(r.status_code == 401, "公开默认密钥伪造的 Token → 401", f"实际 {r.status_code}")

head("④ 准备一个真实账号")
user = f"e2e{int(time.time())}"
password = "e2e-pass-123456"
r = client.post("/api/auth/register", json={"username": user, "password": password, "nickname": "验收账号"})
check(r.status_code == 200, "注册成功（/api/auth/register 免鉴权）", f"实际 {r.status_code} {r.text[:80]}")
r = client.post("/api/auth/login", json=login_body(client, user, password))
check(r.status_code == 200, "登录成功", f"实际 {r.status_code}")
token = (r.json().get("data") or {}).get("access_token") or ""
check(bool(token), "登录返回了 access_token")
r = client.get("/api/conversations", headers={"Authorization": "Bearer " + token})
check(r.status_code == 200, "带真 Token 的业务接口 → 200", f"实际 {r.status_code}")
# 第 25 轮：`/api/users` 从「任何登录用户都能读」改成「只有管理员能读」。
# 这里注册出来的账号**不是**管理员，因此必须是 403——不是 200（漏了鉴权），
# 也不是 500（没接住）。第 23 轮这条断言写的是 200，它随第 25 轮的修复
# 一起过时了：**验收脚本的期望值也是产品契约的一部分，改契约就得改它。**
r = client.get("/api/users", headers={"Authorization": "Bearer " + token})
check(r.status_code == 403, "普通账号读用户列表 → 403（第 25 轮新增的强制点）", f"实际 {r.status_code}")
r = client.post("/api/auth/login", json=login_body(client, user, "wrong-password"))
check(r.status_code == 401, "错误口令 → 401", f"实际 {r.status_code}")

with browser_stack(_RULER) as p:
    b = p.chromium.launch(executable_path=CHROME, args=["--no-proxy-server"])
    ctx = b.new_context(viewport={"width": 1440, "height": 900})
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    sent = []  # 记录实际发出的 Authorization 头
    page.on("request", lambda r: sent.append((r.url, r.headers.get("authorization"))))

    head("⑤ 首屏：直接是登录页，应用尚未渲染")
    page.goto(BASE + "/", wait_until="domcontentloaded")
    page.wait_for_function(
        "() => document.getElementById('afLoginGate')"
        " && document.getElementById('afLoginGate').classList.contains('show')",
        timeout=30000,
    )
    # 第 220 轮：「服务运行正常」那行按用户要求删了（参考站也没有）。这里改等
    # 服务端下发的验证码栏出现 —— 同样能证明「后端起来了、页面拿到了配置」。
    page.wait_for_function(
        "() => { const f = document.getElementById('afGateCaptchaField');"
        " return !!f && !f.hidden; }",
        timeout=15000,
    )
    gate = page.evaluate(
        """() => {
            const g = document.getElementById('afLoginGate');
            const r = g.getBoundingClientRect();
            return {w: r.width, h: r.height, vw: innerWidth, vh: innerHeight,
                    parent: g.parentElement && g.parentElement.tagName,
                    inContent: !!g.closest('#content'),
                    display: getComputedStyle(g).display,
                    started: typeof afAppStarted !== 'undefined' ? afAppStarted : null,
                    pageId: typeof curPageId !== 'undefined' ? curPageId : 'unknown'};
        }"""
    )
    check(gate["display"] != "none", "登录页可见", f"display={gate['display']}")
    check(gate["w"] >= gate["vw"] - 1 and gate["h"] >= gate["vh"] - 1,
          "登录页铺满整个视口（不是一块内容区）",
          f"{gate['w']}x{gate['h']} / 视口 {gate['vw']}x{gate['vh']}")
    check(gate["parent"] == "BODY", "登录页挂在 body 下（.app 的兄弟节点）", str(gate["parent"]))
    check(not gate["inContent"], "登录页不在 #content 里 —— 不会拆掉任何页面 DOM")
    check(gate["started"] is False, "登录页出现时应用还没启动（没有先渲染一屏骨架）", str(gate["started"]))
    check(not gate["pageId"], "登录页出现时没有激活任何页面", str(gate["pageId"]))
    title = page.evaluate("() => document.getElementById('afGateTitle').textContent")
    check(title == "欢迎登录 AI HUB", "页面上写的就是「欢迎登录 AI HUB」", f"标题={title!r}")
    u_vis = page.evaluate("() => !document.getElementById('afGateUserField').hidden")
    p_vis = page.evaluate("() => !document.getElementById('afGatePassField').hidden")
    check(u_vis and p_vis, "用户名与口令输入框都在", f"user={u_vis} pass={p_vis}")
    # 第 144 轮：验证码的**可见性来自服务端**（/api/auth/status 的 captcha_enabled），
    # 所以这里量的是「服务端默认开着 → 页面上就有这一栏，且真的下发了图」。
    # 只看字段存在不够：一个隐藏的框、或 src 是空白的框，提交时一样会 400。
    cap_vis = page.evaluate(
        "() => { const f = document.getElementById('afGateCaptchaField');"
        " return !!f && !f.hidden; }"
    )
    check(cap_vis, "服务端默认开着验证码，登录页上就有这一栏")
    cap_src = page.evaluate(
        "() => { const i = document.getElementById('afGateCaptchaImg');"
        " return i && !i.hidden ? i.getAttribute('src') || '' : ''; }"
    )
    check(cap_src.startswith("data:image/png;base64,"),
          "验证码图真的下发到页面（PNG data URI）", f"src 前缀={cap_src[:24]!r}")
    # 第 220 轮：服务状态那行已删（用户点名不要），由上面的验证码检查兜住后端可用。
    # 第 144 轮：登录页自己要用的端点不算「业务数据」——``/api/auth/status``
    # （认门户开没开鉴权与验证码）与 ``/api/auth/captcha``（那张图）。
    # 这条判据要管的是「还没登录就替用户把业务列表拉了一遍」。
    _AUTH_PAGE_URLS = ("/api/auth/status", "/api/auth/captcha")
    biz = [
        u for u, _ in sent
        if "/api/" in u and not any(p in u for p in _AUTH_PAGE_URLS)
    ]
    check(not biz, "登录前没有替用户去拉任何业务数据", f"{len(biz)} 条：{biz[:3]}")

    head("⑥ 登录页：错误口令留在原地，正确口令才放行")
    login_calls = []
    page.on(
        "response",
        lambda r: login_calls.append((r.status, r.url)) if "/api/auth/login" in r.url else None,
    )
    page.fill("#afGateUser", user)
    page.fill("#afGatePass", "wrong-password")
    # 口令错也必须先过验证码：不填的话服务端在第一句就回 400「请输入验证码」，
    # 这条用例量到的就不是「口令错」了。
    fill_captcha(page)
    first_captcha = page.evaluate("() => afCaptchaId")
    page.click("#afGateGo")
    page.wait_for_function(
        "() => (document.getElementById('afGateMsg')||{}).textContent.trim().length > 0",
        timeout=15000,
    )
    still = page.evaluate("() => document.getElementById('afLoginGate').classList.contains('show')")
    check(still, "错误口令后仍停在登录页")
    has_token = page.evaluate("() => !!localStorage.getItem('af-token')")
    check(not has_token, "错误口令没有写进任何 Token")
    bad_msg = page.evaluate("() => document.getElementById('afGateMsg').textContent")
    check("口令" in bad_msg or "密码" in bad_msg or "登录" in bad_msg,
          "错误口令在页面里给出了能看懂的提示", f"文案={bad_msg!r}")
    retryable = page.evaluate("() => !document.getElementById('afGateGo').disabled")
    check(retryable, "错误口令后「登录」按钮恢复可点（能直接重试）")
    check(any(s == 401 for s, _ in login_calls), "错误口令的登录请求返回 401", str(login_calls[-1:]))
    # 验证码是一次性的：校验时先删再比。页面若不换图，用户第二次提交必然
    # 收到「已过期」——所以「失败后自动换一张」是登录能重试的前提，不是装饰。
    try:
        page.wait_for_function(
            "(old) => afCaptchaId !== old && afCaptchaId !== ''",
            arg=first_captcha,
            timeout=10000,
        )
        refreshed = True
    except Exception:  # noqa: BLE001 —— 没换图就是没换图，记成失败
        refreshed = False
    check(refreshed, "登录失败后自动换了一张验证码（旧图已作废）",
          f"旧 id 前缀={first_captcha[:8]!r}")

    page.click("#afGateEye")
    eye_type = page.evaluate("() => document.getElementById('afGatePass').type")
    check(eye_type == "text", "口令可以明文查看（输错时能核对）", f"type={eye_type}")
    page.click("#afGateEye")
    eye_type2 = page.evaluate("() => document.getElementById('afGatePass').type")
    check(eye_type2 == "password", "再点一次恢复隐藏", f"type={eye_type2}")

    page.check("#afGateRemember")
    typed = page.evaluate(
        "() => [document.getElementById('afGateUser').value, document.getElementById('afGatePass').value]"
    )
    check(typed[0] == user, "用户名已填进登录页输入框", f"{typed[0]!r}")
    sent.clear()
    page.fill("#afGatePass", password)
    fill_captcha(page)
    page.click("#afGateGo")
    page.wait_for_function(
        "() => !document.getElementById('afLoginGate').classList.contains('show')",
        timeout=30000,
    )
    page.wait_for_function("() => typeof curPageId !== 'undefined' && !!curPageId", timeout=30000)
    page.wait_for_timeout(2000)
    check(any(s == 200 for s, _ in login_calls), "正确口令的登录请求返回 200", str(login_calls[-1:]))
    has_token = page.evaluate("() => !!localStorage.getItem('af-token')")
    check(has_token, "Token 落到了 localStorage['af-token']")
    label = page.evaluate("() => document.getElementById('afUserName').textContent")
    check(label == "验收账号", "顶栏显示登录用户", f"label={label!r}")
    modal_up = page.evaluate("() => document.getElementById('modalMask').classList.contains('show')")
    check(not modal_up, "登录成功后没有遗留弹窗")
    page_id = page.evaluate("() => curPageId")
    check(page_id == "home", "登录后落到工作台", f"curPageId={page_id!r}")
    active = page.evaluate("() => document.querySelectorAll('#content .page.active').length")
    check(active == 1, "登录后才有一个页面被激活", f"active={active}")

    api_calls = [u for u, a in sent if "/api/" in u and a and a.startswith("Bearer ")]
    check(len(api_calls) > 0, "登录后的业务请求真的带上了 Authorization", f"{len(api_calls)} 条")
    conv_calls = [u for u in api_calls if "conversations" in u or "models/current" in u]
    check(len(conv_calls) > 0, "登录后重新取了一次页面数据（不是停在空状态）", f"{len(conv_calls)} 条")

    head("⑦ 刷新页面：不该掉登录，也不该再出登录页")
    page.reload(wait_until="domcontentloaded")
    page.wait_for_function("() => typeof curPageId !== 'undefined' && !!curPageId", timeout=30000)
    page.wait_for_timeout(2500)
    gate_up = page.evaluate("() => document.getElementById('afLoginGate').classList.contains('show')")
    check(not gate_up, "刷新后没有再出登录页")
    modal_up = page.evaluate("() => document.getElementById('modalMask').classList.contains('show')")
    check(not modal_up, "刷新后也没有弹登录框")
    label = page.evaluate("() => document.getElementById('afUserName').textContent")
    check(label == "验收账号", "刷新后顶栏仍显示登录用户", f"label={label!r}")

    head("⑧ 独立页 runtime.html 也带凭据（此时浏览器里还有效 Token）")
    r2 = ctx.new_page()
    rt_sent = []
    r2.on("request", lambda r: rt_sent.append((r.url, r.headers.get("authorization"))))
    r2.goto(BASE + "/runtime", wait_until="domcontentloaded")
    r2.wait_for_timeout(2500)
    rt_calls = [u for u, a in rt_sent if "/api/" in u]
    rt_auth = [u for u, a in rt_sent if "/api/" in u and a and a.startswith("Bearer ")]
    check(len(rt_calls) > 0, "runtime.html 发起了接口请求", f"{len(rt_calls)} 条")
    check(len(rt_auth) == len(rt_calls), "runtime.html 的请求全部带了凭据", f"{len(rt_auth)}/{len(rt_calls)}")
    r2.close()

    head("⑨ 退出登录：回到登录页，业务接口重新 401")
    page.evaluate("() => { window.confirmAsync = async () => true; }")
    page.evaluate("() => afLogout()")
    page.wait_for_function(
        "() => document.getElementById('afLoginGate').classList.contains('show')",
        timeout=15000,
    )
    page.wait_for_timeout(600)
    has_token = page.evaluate("() => !!localStorage.getItem('af-token')")
    check(not has_token, "退出后 Token 被清掉")
    msg = page.evaluate("() => document.getElementById('afGateMsg').textContent")
    check("已退出登录" in msg, "登录页说明了「已退出登录」", f"文案={msg!r}")
    neutral = page.evaluate(
        "() => document.getElementById('afGateMsg').classList.contains('info')"
    )
    check(neutral, "主动退出的提示是中性色（不是报错红 —— 退出不是故障）")
    pwd_now = page.evaluate("() => document.getElementById('afGatePass').value")
    check(
        pwd_now == password,
        "勾选「记住密码」后退出再回来，口令已回填",
        f"{pwd_now!r}",
    )
    stored = page.evaluate("() => localStorage.getItem('af-saved-login') || ''")
    check(
        stored != "" and password not in stored,
        "回填的口令在本地只存密文（不是明文）",
        f"长度={len(stored)} 含明文={password in stored}",
    )
    user_now = page.evaluate("() => document.getElementById('afGateUser').value")
    check(user_now == user, "记住了用户名（退出后不必重敲）", f"{user_now!r}")
    check(
        client.get("/api/users").status_code == 401,
        "退出后业务接口重新 401",
        f"{client.get('/api/users').status_code}",
    )

    head("⑩ 退出登录后再登录：页面必须全部回来")
    # 第 23 轮的登录墙写成 `c.innerHTML=...`，而全部页面的 DOM 全是
    # #content 的子节点——退出登录等于把整个应用拆了。第 24 轮实测：
    # 退出后文档里剩 0 个 .page section，重新登录后仍是 0，再点导航也
    # 救不回来，**只有 F5 能救**。
    # 第 126 轮换成独立登录页后，这条约束仍然成立：登录页是 .app 的兄弟，
    # 不碰内容区，所以退出前后页面数必须一致。
    navc = page.evaluate(NAV_COUNT_JS)
    n_sections = page.evaluate("() => document.querySelectorAll('#content .page').length")
    check(n_sections >= navc["pages"],
          f"退出登录后全部 {navc['pages']} 个页面的 DOM 仍在文档里",
          f"实测 {n_sections} 个 section")
    page.fill("#afGatePass", password)
    fill_captcha(page)
    page.click("#afGateGo")
    page.wait_for_function(
        "() => !document.getElementById('afLoginGate').classList.contains('show')",
        timeout=30000,
    )
    page.wait_for_timeout(2000)
    active = page.evaluate("() => document.querySelectorAll('#content .page.active').length")
    check(active == 1, "重新登录后有一个页面被激活（不是停在登录页）", f"active={active}")
    nav_click(page, "kb")
    page.wait_for_timeout(1500)
    kb_txt = page.evaluate("() => document.getElementById('content').innerText")
    check("知识库" in kb_txt or "文档" in kb_txt,
          "退出再登录后，点导航仍能正常切页", kb_txt.strip()[:40].replace("\n", " "))

    head("⑪ 深链：登录页打开时访问 #/kb，登录后要落到知识库")
    ctx2 = b.new_context(viewport={"width": 1280, "height": 800})
    page2 = ctx2.new_page()
    page2.goto(BASE + "/#/kb", wait_until="domcontentloaded")
    page2.wait_for_function(
        "() => document.getElementById('afLoginGate')"
        " && document.getElementById('afLoginGate').classList.contains('show')",
        timeout=30000,
    )
    check(page2.evaluate("() => location.hash") == "#/kb", "深链地址在登录前保留着")
    page2.fill("#afGateUser", user)
    page2.fill("#afGatePass", password)
    fill_captcha(page2)
    page2.click("#afGateGo")
    page2.wait_for_function(
        "() => !document.getElementById('afLoginGate').classList.contains('show')",
        timeout=30000,
    )
    page2.wait_for_timeout(1500)
    landed = page2.evaluate("() => curPageId")
    check(landed == "kb", "登录后落到深链指向的页面", f"curPageId={landed!r}")
    ctx2.close()

    head("⑫ 页面没有脚本级错误")
    noise = ("Failed to load resource", "net::", "ERR_", "Fetch API cannot load", "401")
    real = [e for e in errors if not any(n in e for n in noise)]
    check(not real, "无 ReferenceError / TypeError 之类的脚本错误", "; ".join(real)[:200])

    # ================= ⑬ 长昵称不能把顶栏撑爆 =================
    # 昵称是**用户可控**文本，后端允许 50 字（`nickname = Column(String(50))`），
    # 而 `#afUserName` 是个 `.pill`——`.pill{white-space:nowrap}` 没有省略号。
    # 第 27 轮实测：50 字昵称在 **1100px 起**就把顶栏撑爆（900px 时溢 207px），
    # 把健康指示整个挤出视口；20 字的常见姓名在 700px 也会溢出。
    #
    # 为什么在**这一段**量：1440px 有 spacer 吸收余量，撑不爆——
    # 真正会炸的是 681~1100 这一段。**只在默认视口量等于没量。**
    head("⑬ 长昵称（后端上限 50 字）不能把顶栏撑爆")
    long_name = "张三" * 25
    tight = [1440, 1024, 900, 768, 700, 681]
    page.evaluate(
        """(nm) => { afUser = {username: 'probe', nickname: nm, is_admin: true};
            afRenderUser(); }""",
        long_name,
    )
    for w in tight:
        page.set_viewport_size({"width": w, "height": 900})
        page.wait_for_timeout(180)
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
                const nm = document.getElementById('afUserName');
                return {sw: tb.scrollWidth, cw: tb.clientWidth, bad,
                        nameW: Math.round(nm.getBoundingClientRect().width),
                        clipped: nm.scrollWidth > nm.clientWidth + 1};
            }"""
        )
        check(m["sw"] <= m["cw"] + 1, f"{w}px：长昵称没把顶栏撑爆",
              f"scrollWidth={m['sw']} clientWidth={m['cw']}（溢 {m['sw'] - m['cw']}px）")
        check(not m["bad"], f"{w}px：顶栏每个入口都还点得到", f"点不到 {m['bad']}")
        check(m["clipped"], f"{w}px：长昵称被截断显示（上限生效）",
              f"昵称 pill 宽 {m['nameW']}px")
    # 短昵称不该被截断——上限是给长名字用的
    page.set_viewport_size({"width": 1024, "height": 900})
    page.evaluate(
        """() => { afUser = {username: 'probe', nickname: '管理员', is_admin: true};
            afRenderUser(); }"""
    )
    page.wait_for_timeout(180)
    short_clipped = page.evaluate(
        """() => { const nm = document.getElementById('afUserName');
            return nm.scrollWidth > nm.clientWidth + 1; }"""
    )
    check(not short_clipped, "1024px：3 个字的短昵称没有被截断（上限只该管长名字）")
    page.set_viewport_size({"width": 1440, "height": 900})
    page.evaluate("() => { afUser = null; afRenderUser(); }")
    page.wait_for_timeout(150)

    b.close()

sys.exit(_RULER.finish())
