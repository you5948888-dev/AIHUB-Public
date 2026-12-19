"""第 25 轮：在真浏览器 + 真服务上验收「权限强制 + 强制改密」。

修复前的实测（PORT=8099，一个**普通用户**的 Token）：

    GET    /api/users                     → 200，读到全部用户名
    PUT    /api/users/2 {is_admin:true}   → 200，自己变成管理员
    PUT    /api/users/1 {password:...}    → 200，随后用新口令登录 admin 成功
    DELETE /api/users/3                   → 200
    界面上的「改密码」入口                → 一个都没有

根因：``require_admin`` 全仓**零调用**，``app/api/user_api.py`` 连一个
``Depends`` 都没有，而 RBAC 那一套只用于展示（角色分配存在内存里、全仓无人消费）。

本脚本验收修复后的行为：

· 无凭据打管理接口 → 401；普通用户 Token → 403；管理员 Token → 200；
· 普通用户不能提升自己、不能改别人的口令、不能建密钥 / 换模型 / 装工具；
· 普通用户**能**改自己的口令（这是新增的能力，也是「强制改密」的出口）；
· 真浏览器：非管理员打开「用户与权限」页，看到的是「需要管理员权限」，
  不是「加载失败 + 重试」；
· 真浏览器：管理员打开同一页，用户列表正常；
· 真浏览器：口令是系统设定的账号登录后弹出**关不掉**的改密框，
  改完立刻能正常使用（不需要重新登录、不需要 F5）。

用法：先起服务（AF_AUTH_ENABLED=true + 固定 AF_JWT_SECRET +
AF_ADMIN_PASSWORD），再跑本脚本。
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

BASE = os.environ.get("AF_BASE", "http://127.0.0.1:8100")
CHROME = r"C:\Users\admin\AppData\Local\ms-playwright\chromium-1124\chrome-win\chrome.exe"
ADMIN_USER = os.environ.get("AF_ADMIN_USER", "admin")
ADMIN_PASSWORD = os.environ.get("AF_ADMIN_PASSWORD", "")

# 断言记进共享尺子（第 34 轮）。min_checks 是**下限**，取**最近一次实测值**：
# 低于它说明这把尺子没量到东西（断言被删、循环提前退出、分支不再走到），
# 那时「全绿」不可采信。
# 第 138 轮实测 **104**（本轮 +22：角色可见面 ⑧之二 与登录墙修复后的重跑）。
# 第 144 轮实测 **109**（+5：登录页验证码栏可见、图真的下发、提交带码、
# 登录失败自动换图、逻辑登录也走/不过验证码）。
_RULER = Ruler("permissions", min_checks=109)

# 浏览器栈不可用 → 声明「无环境」（第 78 轮）。退出码 4 与「失败」(1) 分开 ——
# 两者的修法完全相反：去装浏览器 vs 去修布局。
if _PW_NO_ENV:
    _RULER.mark_no_env(_PW_NO_ENV)
    sys.exit(_RULER.finish())
check = _RULER.check

# 服务没起 → 声明「无环境」（退出码 4）（第 80 轮）。**本文件原先没有这道预检**：
# 紧接着的第一批管理接口请求就会抛 httpx 的 ConnectError → 退出码 1，
# 与「尺子真的量到了权限缺陷」同形（而修法完全相反）。
require_service(_RULER, BASE)

# 没给管理员口令 → 也是「没量成」，退出码 4（第 145 轮收 W101）。
# 原先照常往下跑：登录 422 → token 为空 → 后续请求头成了 `Bearer `，
# httpx 抛 `LocalProtocolError` → 退出码 1，与「量到了权限缺陷」同形。
# 本尺子量的是权限面，而权限面必须站在管理员身份上才量得到；
# 口令缺失不是页面缺陷，也不是尺子坏了，是环境没给够。
if not ADMIN_PASSWORD:
    _RULER.mark_no_env(
        "未提供 AF_ADMIN_PASSWORD：本尺子要用内置管理员登录后量权限面；"
        "设为真服务启动时使用的同一个值再跑（export AF_ADMIN_PASSWORD=...）"
    )
    sys.exit(_RULER.finish())


def head(title):
    print()
    print("=" * 72)
    print(title)
    print("=" * 72, flush=True)


# 沙箱里 http_proxy 会劫持 127.0.0.1，必须 trust_env=False
client = httpx.Client(base_url=BASE, trust_env=False, timeout=20.0)

# 管理接口清单：与 tests/test_permissions.py 的 ADMIN_ONLY 同源同义。
# 这里故意**重新列一遍**而不是 import 测试模块——验收脚本要能在没有
# 测试依赖的环境里跑；两处不一致会立刻在这条断言上暴露出来。
ADMIN_PROBES = [
    ("GET", "/api/users"),
    ("GET", "/api/apikeys"),
    ("POST", "/api/users"),
    ("PUT", "/api/users/1"),
    ("DELETE", "/api/users/1"),
    ("POST", "/api/apikeys"),
    ("POST", "/api/models/switch"),
    ("POST", "/api/models/providers"),
    ("POST", "/api/marketplace/install"),
    ("POST", "/api/skills/reload"),
    ("POST", "/api/knowledge-base/rebuild-index"),
    ("POST", "/api/enterprise/rbac/assign"),
    ("POST", "/api/enterprise/circuit-breakers/llm/reset"),
]

head("① 无凭据打管理接口：必须被拒（401，来自鉴权中间件）")
for method, path in ADMIN_PROBES:
    r = client.request(method, path, json={})
    check(r.status_code == 401, f"{method} {path} 无凭据 → 401", f"实际 {r.status_code}")

head("② 准备账号：管理员 + 一个普通用户")
check(bool(ADMIN_PASSWORD), "验收环境提供了 AF_ADMIN_PASSWORD", f"{ADMIN_PASSWORD!r}")
r = client.post("/api/auth/login", json=login_body(client, ADMIN_USER, ADMIN_PASSWORD))
admin_token = (r.json().get("data") or {}).get("access_token") or "" if r.status_code == 200 else ""
check(bool(admin_token), f"管理员 {ADMIN_USER} 用 AF_ADMIN_PASSWORD 登录成功",
      f"实际 {r.status_code} {r.text[:80]}")

stamp = int(time.time())
normal_user = f"perm{stamp}"
normal_pwd = "perm-pass-123456"
r = client.post("/api/auth/register", json={"username": normal_user, "password": normal_pwd, "nickname": "普通账号"})
check(r.status_code == 200, "注册一个普通用户（/api/auth/register 免鉴权）", f"实际 {r.status_code}")
r = client.post("/api/auth/login", json=login_body(client, normal_user, normal_pwd))
normal_token = (r.json().get("data") or {}).get("access_token") or ""
check(bool(normal_token), "普通用户登录成功")
r = client.get("/api/auth/me", headers={"Authorization": "Bearer " + normal_token})
check((r.json().get("data") or {}).get("is_admin") is False, "这个账号确实不是管理员")

head("③ 普通用户打管理接口：必须 403（修复前是 200）")
normal_h = {"Authorization": "Bearer " + normal_token}
admin_h = {"Authorization": "Bearer " + admin_token}
bad = []
for method, path in ADMIN_PROBES:
    r = client.request(method, path, headers=normal_h, json={})
    if r.status_code != 403:
        bad.append(f"{method} {path} → {r.status_code}")
    check(r.status_code == 403, f"{method} {path} 普通用户 → 403", f"实际 {r.status_code} {r.text[:60]}")
check(not bad, "全部管理接口对普通用户都是 403", "; ".join(bad))

head("④ 本轮最严重的三条：普通用户不能提升自己 / 接管管理员 / 删账号")
r = client.get("/api/users", headers=normal_h)
me_id = None
if r.status_code == 403:
    # 读不到用户列表，就直接用「猜自己 id」的方式：先读 /me
    me = client.get("/api/auth/me", headers=normal_h).json().get("data") or {}
    me_id = me.get("id")
check(me_id is not None, "拿到普通用户自己的 id", f"id={me_id}")
r = client.put(f"/api/users/{me_id}", headers=normal_h, json={"is_admin": True})
check(r.status_code == 403, "普通用户不能把自己变成管理员", f"实际 {r.status_code}")
me_after = client.get("/api/auth/me", headers=normal_h).json().get("data") or {}
check(me_after.get("is_admin") is False, "权限确实没有变（不是「接口说不行但库里变了」）")

r = client.put("/api/users/1", headers=normal_h, json={"password": "hijacked-123"})
check(r.status_code == 403, "普通用户不能改管理员的登录口令", f"实际 {r.status_code}")
r = client.post("/api/auth/login", json=login_body(client, ADMIN_USER, "hijacked-123"))
check(r.status_code != 200, "被拒之后管理员原口令仍然有效（口令没被改掉）", f"实际 {r.status_code}")

r = client.delete("/api/users/1", headers=normal_h)
check(r.status_code == 403, "普通用户不能删除管理员账号", f"实际 {r.status_code}")

head("⑤ 管理员打同样的接口：必须放行")
r = client.get("/api/users", headers=admin_h)
check(r.status_code == 200, "管理员读用户列表 → 200", f"实际 {r.status_code}")
users = (r.json().get("data") or []) if r.status_code == 200 else []
check(len(users) >= 1, "管理员确实读到了用户数据", f"{len(users)} 条")

head("⑥ 自助改口令：普通用户能改自己的（这是新增的出口）")
r = client.post(
    "/api/auth/password",
    headers=normal_h,
    json={"old_password": normal_pwd, "new_password": "perm-new-456789"},
)
check(r.status_code == 200, "普通用户改自己的口令 → 200", f"实际 {r.status_code} {r.text[:100]}")
new_token = (r.json().get("data") or {}).get("access_token") or ""
check(bool(new_token), "改完口令换发了一张新 Token")
r = client.post("/api/auth/login", json=login_body(client, normal_user, "perm-new-456789"))
check(r.status_code == 200, "用新口令能登录", f"实际 {r.status_code}")
r = client.post("/api/auth/login", json=login_body(client, normal_user, normal_pwd))
check(r.status_code == 401, "旧口令已经不能登录", f"实际 {r.status_code}")

r = client.post(
    "/api/auth/password",
    headers={"Authorization": "Bearer " + new_token},
    json={"old_password": "not-the-old-one", "new_password": "whatever-123456"},
)
check(r.status_code == 400, "旧口令填错 → 400（不是「静默改成功」）", f"实际 {r.status_code} {r.text[:80]}")
r = client.post(
    "/api/auth/password",
    headers={"Authorization": "Bearer " + new_token},
    json={"old_password": "perm-new-456789", "new_password": "admin123"},
)
check(r.status_code == 400, "新口令不能设成出厂默认值", f"实际 {r.status_code} {r.text[:80]}")

head("⑦ 账号状态变了，已签发的 Token 必须立刻跟着变（第 29 轮）")
# 修复前实测（同一台服务、基线 200）：停用 / 重置口令 / 降级三件事都只改了
# **库里的字段**，而中间件当时只读 Token 声明，于是「停用」只挡住了重新登录，
# 「降级」则完全没生效——被撤权的管理员还能把自己加回来。
#
# 这三条会**毁掉**一个账号（降级 + 重置 + 停用），所以用一个一次性账号，
# 不碰上面那个普通用户——后面 ⑧ 还要用它登录浏览器。
stamp2 = int(time.time()) % 100000
victim_user = f"permvictim{stamp2}"
r = client.post("/api/users", headers=admin_h,
                json={"username": victim_user, "nickname": "一次性账号",
                      "password": "victim-pass-123456", "is_admin": True})
check(r.status_code in (200, 201), "建一个一次性管理员账号", f"实际 {r.status_code} {r.text[:80]}")
victim_id = (r.json().get("data") or {}).get("id")

# 管理员替别人设的口令 → 本人必须先改一次，改完才拿得到「干净」的 Token
r = client.post("/api/auth/login", json=login_body(client, victim_user, "victim-pass-123456"))
vtok = (r.json().get("data") or {}).get("access_token") or ""
client.post("/api/auth/password", headers={"Authorization": "Bearer " + vtok},
            json={"old_password": "victim-pass-123456", "new_password": "victim-pass-654321"})
r = client.post("/api/auth/login", json=login_body(client, victim_user, "victim-pass-654321"))
vtok = (r.json().get("data") or {}).get("access_token") or ""
victim_h = {"Authorization": "Bearer " + vtok}
check(client.get("/api/users", headers=victim_h).status_code == 200,
      "基线：这个账号**凭库里的身份**打得通管理接口（基线不成立就什么都证明不了）", "")
check(client.get("/api/conversations", headers=victim_h).status_code == 200,
      "基线：普通业务接口也是 200", "")

r = client.put(f"/api/users/{victim_id}", headers=admin_h, json={"is_admin": False})
check(r.status_code == 200, "C 管理员把他降级（撤掉 is_admin）", f"实际 {r.status_code}")
r = client.get("/api/users", headers=victim_h)
check(r.status_code == 403, "C 降级后他手上的旧 Token 立刻失去管理权限（修复前是 200）", f"实际 {r.status_code}")

r = client.put(f"/api/users/{victim_id}", headers=admin_h, json={"password": "reset-by-admin-123456"})
check(r.status_code == 200, "B 管理员重置他的口令", f"实际 {r.status_code}")
r = client.get("/api/conversations", headers=victim_h)
check(r.status_code == 403, "B 重置口令后对方**当前会话**立刻被拦（修复前是 200）", f"实际 {r.status_code}")
check(r.json().get("must_change_password") is True, "B 403 里带了标记，前端知道该弹改密框")

r = client.put(f"/api/users/{victim_id}", headers=admin_h, json={"is_active": False})
check(r.status_code == 200, "A 管理员停用该账号", f"实际 {r.status_code}")
r = client.get("/api/conversations", headers=victim_h)
check(r.status_code == 401, "A 停用后旧 Token 立刻作废（修复前是 200）", f"实际 {r.status_code}")
check("停用" in r.text, "A 401 说得出原因（而不是一句「未认证」）", r.text[:60])
r = client.post("/api/auth/login", json=login_body(client, victim_user, "reset-by-admin-123456"))
check(r.status_code == 401, "A 对照：重新登录同样被挡住（停用是全面的，不只是踢掉当前会话）",
      f"实际 {r.status_code}")

head("⑧ 真浏览器：非管理员打开「用户与权限」页，必须说清原因")
with browser_stack(_RULER) as p:
    b = p.chromium.launch(executable_path=CHROME, args=["--no-proxy-server"])
    ctx = b.new_context(viewport={"width": 1440, "height": 900})
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(f"console.{m.type}: {m.text}") if m.type == "error" else None)

    def reset_session():
        """把浏览器会话彻底清干净，回到**登录墙**（第 126 轮之后的首屏）。

        **不能只调 ``afLogout()``**：它走 ``confirmAsync``（要等用户点确认），
        在无人值守的验收脚本里会一直挂着。而且 ``afLogout`` 清的是内存态 +
        localStorage，若前一个账号的 Token 还在，下一个账号打开页面时
        会「看着像没登录，实际仍带着旧凭据」——第 25 轮首次跑本脚本时
        ⑧ 就是这样拿到 ``label='未登录'`` 的假失败。

        第 138 轮补：这里原先等的是「``curPageId`` 已有值」——那是**登录墙之前**
        的旧首屏（应用先画 41 个页面骨架，再由 401 弹模态登录框）。第 126 轮把
        登录改成全屏 ``#afLoginGate``（应用启动前不渲染任何页面），这个等待
        在真浏览器里必然 30 秒超时，本尺子从 ⑧ 第一步就崩、退码 1 ——
        看着像「被测对象有毛病」，其实是**尺子还停在旧世界里**（门 D 自第 125 轮
        起按用户指令推迟，所以这一路烂了 12 轮没人发现）。现在等墙起来。
        """
        page.goto(BASE + "/", wait_until="domcontentloaded")
        page.wait_for_function("() => typeof afSetToken === 'function'", timeout=30000)
        page.evaluate("() => { try{ localStorage.removeItem('af-token'); }catch(e){} }")
        page.reload(wait_until="domcontentloaded")
        page.wait_for_function(
            "() => { const g = document.getElementById('afLoginGate');"
            " return g && g.classList.contains('show'); }",
            timeout=30000,
        )
        page.wait_for_timeout(500)

    def login_ui(u, pw):
        """走**登录墙**登录；会话中途掉线时同一个入口也可能是模态框。

        两个入口不是重复代码：``#afGate*`` 是首屏（应用还没启动），
        ``#afL*`` 是应用运行中收到 401 后由统一出口弹出的那张框。
        按「墙在不在」分支，两条都验的是**页面自己的**登录路径。
        """
        reset_session()
        page.fill("#afGateUser", u)
        page.fill("#afGatePass", pw)
        # 第 144 轮：服务端默认开着验证码，页面这一栏就存在；尺子从共享目录
        # 读出答案填进去（与真人走同一条路径）。读不到 = 尺子没量成（退出码 4）。
        if page.evaluate(
            "() => { const f = document.getElementById('afGateCaptchaField');"
            " return !!f && !f.hidden; }"
        ):
            try:
                solve_captcha(page)
            except CaptchaSolveError as exc:
                _RULER.mark_no_env(str(exc))
                sys.exit(_RULER.finish())
        page.click("#afGateGo")
        page.wait_for_function(
            "() => { const g = document.getElementById('afLoginGate');"
            " return g && !g.classList.contains('show');"
            " }",
            timeout=30000,
        )
        page.wait_for_function("() => typeof curPageId !== 'undefined' && !!curPageId", timeout=30000)
        page.wait_for_timeout(2000)
        return page.evaluate("() => document.getElementById('afUserName').textContent")

    label = login_ui(normal_user, "perm-new-456789")
    check(label == "普通账号", "浏览器里以普通账号登录成功", f"label={label!r}")

    page.evaluate("() => showPage('users')")
    page.wait_for_timeout(2500)
    txt = page.evaluate("() => document.getElementById('content').innerText")
    check("需要管理员权限" in txt, "普通用户看到「需要管理员权限」", txt.strip()[:60].replace("\n", " "))
    check("加载失败" not in txt, "没有把它说成「加载失败」（那是把人引向查服务）")
    has_retry = page.evaluate(
        "() => !!document.querySelector('#usTb button, #usDenied button')"
    )
    check(not has_retry, "没有给一个点了也没用的「重试」按钮")
    # 第 85 轮：页数**问页面自己的 `NAV`**（`NAV_COUNT_JS` 是唯一出口）——
    # 原先写死 `>= 33`，而事实已是 41：下限比事实低 8，等于放掉 8 页。
    # （`.page` section 是按 `NAV` **全部**条目建的，与角色可见性无关，
    #  所以取 `pages` 而不是 `visiblePages`——普通账号也照样有 41 个 section；
    #  另保持 `>=`：还可能多出「页面不存在」那一个，`==` 会误伤。）
    navc = page.evaluate(NAV_COUNT_JS)
    n_sections = page.evaluate("() => document.querySelectorAll('#content .page').length")
    check(n_sections >= navc["pages"],
          f"全部 {navc['pages']} 个页面的 DOM 仍然在（报错分支没有拆掉应用）",
          f"{n_sections} 个")

    head("⑧之二 真浏览器：普通用户看到的比管理员少（第 138 轮，第 140 轮改口径）")
    # 导航少 **10** 个入口（系统管理 7 个 + 对话日志 / 人工审核 / 模型配置 3 个）。
    # 第 138 轮这里是 11 个，含「运行追踪」；第 140 轮 W90 把那六条读接口
    # 从「锁管理员」换成「按归属过滤」，于是运行追踪对普通用户**重新出现**——
    # 少的是视野（只看自己的运行），不是整页入口。
    # 这条只在**真浏览器**里量得出来：`afVisibleNav()` 与 `showPage` 的拒绝分支
    # 都依赖登录态里的 `is_admin`，静态扫描只能证明「代码里写了」，不能证明「跑起来真的少了」。
    hidden = navc["pages"] - navc["visiblePages"]
    check(hidden == 10, f"普通用户的可见入口比管理员少 {hidden} 个（应为 10）",
          f"visible={navc['visiblePages']} / pages={navc['pages']}")
    for pid, pname in (("logs", "对话日志"), ("review", "人工审核"),
                       ("deploy", "模型配置")):
        in_nav = page.evaluate(f"() => !!document.querySelector('.nav-item[data-id=\\'{pid}\\']')")
        check(not in_nav, f"导航里没有「{pname}」入口（本轮新标的 3 个管理员页）")
    # 运行追踪反过来：入口**必须在**，否则普通用户零读取面（W90 就是这个）。
    # 判据取导航 DOM 而不是页面文案，是因为整页被拒时页面也会显示空壳——
    # 只有入口本身能证明「他进得来」。
    check(page.evaluate("() => !!document.querySelector('.nav-item[data-id=\\'tracing\\']')"),
          "导航里有「运行追踪」入口（第 140 轮：普通用户该看见自己的运行）")
    page.evaluate("() => showPage('tracing')")
    page.wait_for_timeout(3000)
    tr_txt = page.evaluate("() => document.getElementById('content').innerText")
    check("需要管理员权限" not in tr_txt, "运行追踪页没有把普通用户挡在门外",
          tr_txt.strip()[:60].replace("\n", " "))
    # **视野口径必须由服务端说**：这一页显示的范围只能是「我的运行」。
    # 如果前端改成自己判角色、或者后端把归属过滤删掉，这里会看到「全部运行」
    # 配上一份已经过滤过的数据 —— 界面上那两个口径一旦分家就是本轮的靶子。
    check("统计范围：我的运行" in tr_txt, "统计区标注的视野是「我的运行」",
          f"trScope={tr_txt.strip()[:80]!r}")
    check("全部运行" not in tr_txt, "普通用户页面上不出现「全部运行」口径")
    # 深链接绕不过去：直接 showPage 也必须被拒
    for pid, pname in (("logs", "对话日志"), ("analytics", "用量分析")):
        page.evaluate(f"() => showPage('{pid}')")
        page.wait_for_timeout(1200)
        txt = page.evaluate("() => document.getElementById('content').innerText")
        check("需要管理员权限" in txt, f"直接打开 #{pid} 也是「需要管理员权限」（{pname}）",
              txt.strip()[:50].replace("\n", " "))
    # 页内动作：静态按钮由 init 里的 afHideNonAdmin 收起。
    # 判据取**元素自己的 inline style**（`afHideNonAdmin` 写的那一位），不取
    # `getComputedStyle` —— `#kbBtnBatchReindex` 藏在 `#kbDocBatchBar` 里，
    # 那条工具条没勾选文档时本来就是 `display:none`，计算样式会把「容器藏着」
    # 误读成「角色藏着」（本轮实测：管理员那侧照样报不可见）。
    #
    # **元素不存在必须单独失败**（本轮第二条实测教训）：`!!el && …` 写法把
    # 「找不到元素」和「元素可见」压成同一个 False。id 写错时（我曾把函数名
    # `kbDocBatchReindex` 当元素 id 用）普通用户侧报「仍可见」还算响，
    # 管理员侧 `not role_hidden(...)` 直接**空过**——收口整个消失也能全绿。
    def role_hidden(iid: str):
        state = page.evaluate(
            "() => { const el=document.getElementById('%s'); "
            "return el ? (el.style.display==='none' ? 'hidden' : 'shown') : 'missing'; }" % iid
        )
        check(state != "missing", f"页面上有 #{iid} 这个元素（尺子量的 id 是真的）")
        return state == "hidden"

    for pid, wait in (("kb", 3500), ("skills", 2500), ("tools", 2500)):
        page.evaluate(f"() => showPage('{pid}')")
        page.wait_for_timeout(wait)
    still_visible = [i for i in ("kbBtnReindex", "kbBtnBatchReindex", "skBtnReload", "toolBtnNew")
                     if not role_hidden(i)]
    check(not still_visible, "「重新入库 / 批量重新入库 / 重新扫描 / 新建自定义工具」四个按钮对普通用户不摆出来",
          f"仍可见：{still_visible}")
    # 模型管理页：提供商卡片仍然展示（有哪些提供商不是秘密），但切换动作说明要管理员
    page.evaluate("() => showPage('models')")
    page.wait_for_timeout(3500)
    ptxt = page.evaluate("() => document.getElementById('providerList').innerText")
    check("切换当前提供商需要管理员权限" in ptxt, "提供商卡片如实说明切换需要管理员",
          ptxt.strip()[:60].replace("\n", " "))
    check("当前" in ptxt or "可用" in ptxt, "普通用户照样看得到提供商与可用性（少的是动作，不是状态）",
          ptxt.strip()[:60].replace("\n", " "))
    # 回到管理员视角前先确认：这些收口不是「所有人都看不见」
    check(page.evaluate("() => typeof afIsAdmin === 'function' && afIsAdmin() === false"),
          "当前会话确实是普通账号（上面的「少」不是拿管理员量的）")

    head("⑨ 真浏览器：管理员打开同一页，用户列表必须正常")
    label = login_ui(ADMIN_USER, ADMIN_PASSWORD)
    # 第 145 轮：内置管理员的昵称就叫「管理员」，名字位撞名时退回账号名（admin），
    # 角色改由名字旁的徽标说明（更长的写法会把 1280 档顶栏挤成竖排，截图取证）。
    # 所以「以管理员登录成功」的判据是**角色徽标**，不是名字位那串字符。
    role = page.evaluate("() => (document.getElementById('afUserRole')||{}).textContent || ''")
    check(role == "管理员" and label not in ("", "未登录"),
          "浏览器里以管理员登录成功（名字位 + 角色徽标「管理员」）",
          f"label={label!r} role={role!r}")
    page.evaluate("() => showPage('users')")
    page.wait_for_timeout(2500)
    txt = page.evaluate("() => document.getElementById('content').innerText")
    check("需要管理员权限" not in txt, "管理员没有看到「需要管理员权限」")
    meta = page.evaluate("() => (document.getElementById('usMeta')||{}).textContent")
    check("共" in (meta or ""), "用户列表真的加载出来了", f"usMeta={meta!r}")
    rows = page.evaluate("() => document.querySelectorAll('#usTb tr').length")
    check(rows >= 1, "表格里有用户行", f"{rows} 行")

    # 第 138 轮的另一半：收口不能把管理员也一起藏掉。
    navc_admin = page.evaluate(NAV_COUNT_JS)
    check(navc_admin["visiblePages"] == navc_admin["pages"],
          f"管理员看得到全部 {navc_admin['pages']} 个入口",
          f"visible={navc_admin['visiblePages']}")
    # 同一页、同一个接口，管理员侧的口径必须是「全部运行」——这一条与上面普通
    # 用户侧那条**成对**才有效：只验一边时，把 scope 写死成任何一种都能全绿。
    page.evaluate("() => showPage('tracing')")
    page.wait_for_timeout(3000)
    tr_admin = page.evaluate("() => document.getElementById('content').innerText")
    check("统计范围：全部运行" in tr_admin, "管理员看的是「全部运行」视野",
          f"trScope={tr_admin.strip()[:80]!r}")
    check("我的运行" not in tr_admin, "管理员侧没被写成「我的运行」（同一接口不能只给一片）")
    page.evaluate("() => showPage('kb')")
    page.wait_for_timeout(3500)
    for aid in ("kbBtnReindex", "kbBtnBatchReindex"):
        check(not role_hidden(aid), f"管理员看得到 {aid}（收口只按角色，不是所有人一律藏）")
    page.evaluate("() => showPage('tools')")
    page.wait_for_timeout(2500)
    check(not role_hidden("toolBtnNew"), "管理员看得到「新建自定义工具」")

    head("⑩ 真浏览器：强制改密（口令由管理员设定 → 登录后关不掉的框）")
    # 管理员新建一个用户：口令是管理员设的，因此该用户首次登录必须改
    forced_user = f"forced{stamp}"
    r = client.post(
        "/api/users",
        headers=admin_h,
        json={"username": forced_user, "password": "admin-set-123456", "nickname": "待改密账号"},
    )
    check(r.status_code == 200, "管理员新建用户成功", f"实际 {r.status_code} {r.text[:80]}")
    created = r.json().get("data") or {}
    check(created.get("must_change_password") is True, "新建用户被标记为「必须先改口令」", str(created.get("must_change_password")))

    # 该用户先登录（接口侧确认拿到的是带 mcp 的 Token）
    r = client.post("/api/auth/login", json=login_body(client, forced_user, "admin-set-123456"))
    fdata = r.json().get("data") or {}
    check((fdata.get("user") or {}).get("must_change_password") is True, "登录响应如实告诉前端要改口令")
    ftok = fdata.get("access_token") or ""
    check(bool(ftok), "待改密账号拿到了 Token（拿不到就别往下走，否则报错会跑偏）",
          f"实际 {r.status_code} {r.text[:100]}")
    if not ftok:
        b.close()
        print()
        print(f"合计 {_RULER.passed}/{_RULER.total} 项通过")
        # 提前退出同样要过尺子：断言数低于下限时退出码是 3（尺子没量），
        # 而不是 1（有失败）——「把一种失败说成另一种失败」是本项目反复吃亏的坑。
        sys.exit(_RULER.finish() or 1)
    r = client.get("/api/conversations", headers={"Authorization": "Bearer " + ftok})
    check(r.status_code == 403, "未改口令的账号读业务数据 → 403", f"实际 {r.status_code}")
    check((r.json() or {}).get("must_change_password") is True, "403 里带了标记，前端能认出该弹改密框")

    # 浏览器里走一遍
    login_ui(forced_user, "admin-set-123456")
    modal_up = page.evaluate("() => document.getElementById('modalMask').classList.contains('show')")
    title = page.evaluate("() => document.getElementById('modalTitle').textContent")
    check(modal_up and title == "必须先修改口令", "登录后自动弹出强制改密框", f"title={title!r}")
    locked = page.evaluate("() => document.getElementById('modalMask').dataset.locked")
    check(locked == "1", "弹窗被标记为不可关闭", f"locked={locked!r}")
    x_display = page.evaluate("() => { const x=document.querySelector('#modalMask .x'); return x?getComputedStyle(x).display:'none'; }")
    check(x_display == "none", "关闭按钮被隐藏", f"display={x_display!r}")

    page.evaluate("() => closeModal()")
    page.wait_for_timeout(400)
    still = page.evaluate("() => document.getElementById('modalMask').classList.contains('show')")
    check(still, "调 closeModal() 也关不掉（不是只藏了个按钮）")

    page.fill("#afCpOld", "admin-set-123456")
    page.fill("#afCpNew", "forced-new-987654")
    page.fill("#afCpNew2", "forced-new-987654")
    page.click("#afCpGo")
    page.wait_for_timeout(3500)
    gone = page.evaluate("() => !document.getElementById('modalMask').classList.contains('show')")
    check(gone, "改完口令后弹窗自动关闭")
    label = page.evaluate("() => document.getElementById('afUserName').textContent")
    check(label == "待改密账号", "顶栏仍是登录状态（不用重新登录）", f"label={label!r}")
    # 改完之后必须真的能用：点导航切页
    nav_click(page, "kb")
    page.wait_for_timeout(2000)
    txt = page.evaluate("() => document.getElementById('content').innerText")
    check("知识库" in txt or "文档" in txt, "改完口令后立刻能正常使用（不需要 F5）", txt.strip()[:40].replace("\n", " "))
    r = client.post("/api/auth/login", json=login_body(client, forced_user, "forced-new-987654"))
    check(r.status_code == 200, "新口令真的生效了", f"实际 {r.status_code}")

    head("⑪ 页面没有脚本级错误")
    noise = ("Failed to load resource", "net::", "ERR_", "Fetch API cannot load", "401", "403")
    real = [e for e in errors if not any(n in e for n in noise)]
    check(not real, "无 ReferenceError / TypeError 之类的脚本错误", "; ".join(real)[:200])

    b.close()

sys.exit(_RULER.finish())
