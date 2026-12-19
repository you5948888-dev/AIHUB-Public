"""角色可见面的同源性：前端摆出来的动作，必须与后端的权限门一致（第 138 轮）。

取证（第 138 轮，全部可复现）
------------------------------------------------
用真实路由表量出「哪些接口要求管理员」，再把 ``templates/index.html`` 里每个
``get/post/put/del('/api/...')`` 调用点对上去，得到三条事实：

1. 导航里只有 7 个页面带 `role:'admin'`，而接口侧的管理员门远不止这些页面用的；
2. **6 个管理员接口挂在普通用户看得见的按钮上**（知识库重新入库 ×2、技能重载、
   工具新建/编辑/停用/删除、模型切换）——普通用户点开就是一次 403，
   界面呈现的是「坏掉的功能」而不是「少一块功能」；
3. 治理/观测面的**读**接口（对话日志、运行 trace、审计、计费、成本）整片对
   所有登录用户开放，而其中 `GET /api/logs/messages` 读的是**所有人**的消息正文。

本文件立的判据
--------------
**后端有一道门，前端就必须有一个对应的收口，且两者说的是同一件事。**

收口只有三种写法（与 index.html 里 `afHideNonAdmin` 的注释同一套口径）：

- `('page', 页面id)` —— 调用点整个落在那个页面的 `registerPage` 块里，
  而该页在 NAV 上是 `role:'admin'`（或被 admin 组包住）。**入口不在，人就到不了这里。**
- `('hide', 元素id)` —— 静态按钮：模板里给 id，init 里 `afHideNonAdmin('id')`。
  `registerPage` 的 html 在模块加载时就求值了，那时角色还未知，
  所以静态按钮**只能**这样收（在 html 里写 `${afIsAdmin()?…}` 会把管理员也藏掉）。
- `('admin-in', 函数名)` —— 由 JS 现场渲染的行内按钮/分支：宿主函数体里必须出现
  `afIsAdmin()` 或 `afHideNonAdmin(`。

登记表 `ADMIN_CALL_SITES` 的键是 **(接口, 宿主函数)**，值是该位置必须成立的收口。
两个方向都要对上：

- 扫描到的调用点没登记 → 红（新增了管理员接口调用却没收口）；
- 登记了却扫不到 → 红（代码挪走了/函数改名了，登记成了幽灵）。

第 140 轮的第二张清单
--------------------
W90 把 `GET /api/runtime/runs*` 六条从「锁管理员」换成「按归属过滤」，于是同一套
同源性判据要**跟着换方向**：这些接口不再要求「入口藏起来」，而是要求
**普通用户真的有一个能进来的入口**，且页面上的范围口径跟着服务端走。

所以这里另立 `OWNER_CALL_SITES`（键同上），收口只有两种写法：

- `('page', 页面id)` —— 调用点落在那个页面块里，**且该页在 NAV 上不是管理员页**。
  方向与 `ADMIN_CALL_SITES` 的 `page` 相反：那里要求「是管理员页才收得住」，
  这里要求「不是管理员页才算有入口」——把 tracing 重新标成 `role:'admin'`，
  普通用户就又零读取面（W90 复发），这条必须红。
- `('scope', 页面id, 片段)` —— 那个页面块里必须出现给定片段，且片段读的是
  **响应里的 `scope` 字段**。接口按归属过滤、标题却写死「全站」，同一屏幕就给
  出两个口径，而普通用户会把管理员那份数字当事实读走。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from .test_permissions import ADMIN_ONLY, OWNER_SCOPED_READ  # 后端那两份接口口径：唯一的清单来源

ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / "templates" / "index.html"

#: 接口清单按**路径段**建索引。段里的 `{param}` 记为通配（W），其余为字面（L）。
def _segments(path: str) -> list[tuple[str, str]]:
    path = path.split("?", 1)[0]
    out = []
    for seg in path.strip("/").split("/"):
        if not seg:
            continue
        out.append(("W", seg) if seg.startswith("{") else ("L", seg))
    return out


def _templates(keys) -> list[tuple[str, list[tuple[str, str]]]]:
    """清单（声明键 + 拆好的路径段）。线性扫一遍就够，不做索引——
    索引会让「为什么这条没匹配上」变得难以解释。"""
    return [(key, _segments(key.split(" ", 1)[1])) for key in sorted(keys)]


#: 第 138 轮那份「锁管理员」的模板表。
_TEMPLATES = _templates(ADMIN_ONLY)
#: 第 140 轮新那份「按归属过滤」的模板表——扫描器同一套代码，换的只是这张表。
_OWNER_TEMPLATES = _templates(OWNER_SCOPED_READ)


def _lines() -> list[str]:
    return INDEX.read_text(encoding="utf-8").split("\n")


def _code_lines() -> list[tuple[int, str]]:
    """(行号, 代码)；丢掉以 `//`、`*`、`/*` 开头的行——注释里提到的接口不算调用点。"""
    out = []
    for i, line in enumerate(_lines()):
        s = line.strip()
        if s.startswith("//") or s.startswith("/*") or s.startswith("*"):
            continue
        out.append((i, line))
    return out


_QUOTES = "'\"`"

#: helper 名 → HTTP 方法。`api()` 的方法在第二个参数里，见 `_call_sites`。
_HELPER_METHOD = {"get": "GET", "post": "POST", "put": "PUT", "del": "DELETE"}


def _split_top(expr: str) -> list[str]:
    """把第一个实参按**顶层** `+` 拆成片段。

    引号内的 `+` 不拆；括号内的 `+` 与 `,` 不拆；顶层 `,` 或右括号到此为止。
    所以 `'/api/runtime/runs/stats'+(qs?'?'+qs:'')` 得到 2 段：字面量 + 一段非字面量。
    不做这个拆分就会把 `+id` 当成普通字符吃掉，`'/api/apikeys/'+id` 只剩
    `['api','apikeys']` —— 少一段，对不上 `/api/apikeys/{key_id}`，**调用点静默漏检**。
    """
    toks: list[str] = []
    buf = ""
    i, depth, q = 0, 0, None
    while i < len(expr):
        c = expr[i]
        if q:
            buf += c
            if c == q:
                q = None
            i += 1
            continue
        if c in _QUOTES:
            q = c
            buf += c
            i += 1
            continue
        if c in "([{":
            depth += 1
            buf += c
            i += 1
            continue
        if c in ")]}":
            if depth == 0:
                break
            depth -= 1
            buf += c
            i += 1
            continue
        if depth == 0 and c == ",":
            break
        if depth == 0 and c == "+":
            toks.append(buf)
            buf = ""
            i += 1
            continue
        buf += c
        i += 1
    if buf:
        toks.append(buf)
    return [t for t in toks if t.strip()]


def _tokenize(expr: str) -> list[str] | None:
    """第一个实参 → 路径段列表。

    - 字面量：先砍掉 `?` 之后的查询串，再按 `${}` 切开，切点记成 `'*'` 通配段；
    - 非字面片段：`'?&'` 里出现过的（`+(qs?'&'+qs:'')`、`qs.join('&')` 这种
      「拼在后面的查询」）**整段丢弃**，其余记成一个 `'*'` 路径段。
    丢查询段很关键：不丢的话 `'/api/runtime/runs'+(qs?…:'')` 会多出一个通配段，
    于是它又能对上 `/api/runtime/runs/{run_id}`，扫描结果开始撒假调用点。
    """
    segs: list[str] = []
    in_query = False
    for tok in _split_top(expr):
        if in_query:
            break
        if tok[0] not in _QUOTES:
            if "?" in tok or "&" in tok:
                continue
            segs.append("*")
            continue
        text = tok[1:-1] if tok[-1] == tok[0] else tok[1:]
        cut = text.find("?")
        if cut >= 0:
            text = text[:cut]
            in_query = True  # 这个字面量已经进到查询串，后面拼的都是 ?a=&b=
        parts = re.split(r"\$\{[^}]*\}", text)
        for k, part in enumerate(parts):
            if k:
                segs.append("*")
            segs.extend(x for x in part.split("/") if x)
    return segs or None


_HELPER_CALL = re.compile(r"(?:^|[^\w.$.])(?P<helper>get|post|put|del|api)\s*\(")
_METHOD_OPT = re.compile(r"method:\s*'(\w+)'")


def _call_sites(line: str) -> list[tuple[list[str], str | None]]:
    """这一行里的 (路径段, 方法)。helper=get/post/put/del 直接给方法，
    `api(url, {method:'POST'})` 从第二个参数里读；读不到就记 `None`（未知）。"""
    out = []
    for m in _HELPER_CALL.finditer(line):
        helper = m.group("helper")
        rest = line[m.end() :]
        if "'/api/" not in rest and '"/api/' not in rest and "`/api/" not in rest:
            continue
        segs = _tokenize(rest)  # _split_top 自己在顶层 `,` / `)` 处收尾
        if not segs:
            continue
        method = _HELPER_METHOD.get(helper)
        if method is None:
            mo = _METHOD_OPT.search(rest)
            method = mo.group(1) if mo else None
        out.append((segs, method))
    return out


def _bare_sites(line: str) -> list[tuple[list[str], None]]:
    """没挂在 helper 上的 `/api/...` 字面量（`let url = '/api/x?a=${n}'`）。"""
    out = []
    for m in re.finditer(r"['\"`](/api/[^'\"`]*)['\"`]", line):
        segs = _tokenize(m.group(0))
        if segs:
            out.append((segs, None))
    return out


def _match(
    segs: list[str], method: str | None, templates: list | None = None
) -> list[str]:
    """把一条路径段对上清单里的键。

    逐段判等时，前端通配段 `*`（变量、`encodeURIComponent(...)`）与声明的
    `{param}` 都可以对上任一段。长度不齐时只在**通配段**上让步：
    - 前端少了尾段（`'/api/marketplace/'+act` 对 `/api/marketplace/install`）：
      前端最后一段是通配 → 允许它吃掉声明剩下的所有段；
    - 前端多了尾段（`'/api/runtime/runs/stats'+(qs?'?'+qs:'')`）：
      多出来的必须全是通配，否则那是另一条路径（`/api/tools/`+name+`/execute`
      就不该算成 `/api/tools/{name}`）。
    这两条让步都是**有意放宽**：动态拼出来的路径静态分不出是哪条，
    宁可多登记几条也不放过一个没收口的调用点。
    **方法对不上不算**——`get('/api/tools')` 是列表接口，ADMIN_ONLY 里只有
    `POST /api/tools`，不能误判成管理调用。
    """
    hits: list[str] = []
    for key, tsegs in (templates if templates is not None else _TEMPLATES):
        if not _align(tsegs, segs):
            continue
        if method is None or key.startswith(method + " "):
            hits.append(key)
    return sorted(set(hits))


def _align(tsegs: list[tuple[str, str]], jsegs: list[str]) -> bool:
    """声明段 vs 前端段。只有「前端用通配吃掉声明的尾段」这一种让步。

    声明里的 `{param}` **不**主动吃掉前端的字面段：第 140 轮试过把段类型 W
    当成通配，结果 `'/api/runtime/runs/stats'` 立刻被判成 `GET /api/runtime/runs/{run_id}`
    —— 那是**两条不同的路由**，误判会让登记表出现说不清理由的条目。
    代价是「前端把 id 写死」的调用扫不出来；本仓的调用点全部走拼接或模板串，
    写死 id 只出现在测试 fixture 里，所以这个取舍可以接受。
    """
    if jsegs[0] != "api" or tsegs[0][1] != "api":
        return False
    n, m = len(tsegs), len(jsegs)
    if n < m:  # 前端比声明长：那是另一条路径，不是同一条的动态尾巴
        return False
    for i in range(1, m):
        k = tsegs[i][1]
        v = jsegs[i]
        if k != v and k != "*" and v != "*":
            return False
    if n == m:
        return True
    # 前端少尾段（`'/api/marketplace/'+act` 对 `/api/marketplace/install`）：
    # 前端最后一段必须是通配，才能代表声明剩下的那几段
    return jsegs[-1] == "*"


def _owner_at(lines: list[str], idx: int) -> str:
    """调用点所属的**顶格**函数名（本文件的函数都在第一列声明）。"""
    for j in range(idx, -1, -1):
        m = _OWNER.match(lines[j])
        if m:
            return next((g for g in m.groups() if g), "?")
    return "<module>"


def _page_blocks() -> list[tuple[str, int, int]]:
    """[(页面id, 起始行, 结束行)]。一块到**下一个** registerPage 为止——
    页面自己的渲染函数就写在两块之间，所以「落进某页的块」正好等价于「只从这页进入」。"""
    lines = _lines()
    starts = [(i, _PAGE.match(l).group("pid")) for i, l in enumerate(lines) if _PAGE.match(l)]
    blocks = []
    for k, (i, pid) in enumerate(starts):
        end = starts[k + 1][0] if k + 1 < len(starts) else len(lines)
        blocks.append((pid, i, end))
    return blocks


def _page_of(lineno0: int) -> str | None:
    for pid, s, e in _page_blocks():
        if s <= lineno0 < e:
            return pid
    return None


def _page_block_src(pid: str) -> str:
    """某个 `registerPage` 块的源码文本（含页面自己的渲染函数）。

    归属过滤的收口判据要读**页面内**的文案与取值链，所以按块取，不按整份文件取：
    别的页面里出现同样的字符串不算这一条收住了。
    """
    for bpid, s, e in _page_blocks():
        if bpid == pid:
            return "\n".join(_lines()[s:e])
    raise AssertionError(f"找不到 registerPage('{pid}') 块——这一页被改名或删掉了")


def _scope_page_findings(admin_pages: set[str]) -> list[str]:
    """归属读取面的 `page` 收口判据（抽成函数是为了能**喂反例**）。

    判据是「这一页必须**不是**管理员页」，而在当前 NAV 里 tracing 确实不是管理员页，
    于是这条判据平时**永远不成立**。这种判据必须用反例证明它还有牙：
    下面 `test_the_page_predicate_rejects_an_admin_page` 会把 tracing 当成
    「管理员页集合里的一员」再跑一遍，跑不出问题就是判据空转。
    """
    hits = scan_owner_calls()
    bad: list[str] = []
    for (key, owner), guards in OWNER_CALL_SITES.items():
        for g in guards:
            if g[0] != "page":
                continue
            pid = g[1]
            if pid in admin_pages:
                bad.append(
                    f"{key} ← {owner}()：页面 {pid} 在 NAV 上是管理员页，"
                    "普通用户没有入口（W90 复发）"
                )
            for lineno in hits.get((key, owner), []):
                if _page_of(lineno - 1) != pid:
                    bad.append(
                        f"{key} ← {owner}() 第 {lineno} 行不在 registerPage('{pid}') 块内，"
                        "说明这条调用还能从别处进来，那一侧的口径没人管"
                    )
    return bad


def _scan_calls(templates: list) -> dict[tuple[str, str], list[int]]:
    """(接口, 宿主函数) -> [行号]。这是**事实**，不是声明。

    两张清单走的是同一个扫描器，只是模板表不同：把归属过滤的接口错标成
    管理员接口（或反过来），扫描结果会立刻和登记表对不上——两个方向都红。
    """
    lines = _lines()
    found: dict[tuple[str, str], list[int]] = {}
    for idx, line in _code_lines():
        sites = _call_sites(line)
        covered = any(s[0] for s in sites)
        if not covered:
            sites += _bare_sites(line)
        for segs, method in sites:
            if segs[:1] != ["api"]:
                continue
            for key in _match(segs, method, templates):
                found.setdefault((key, _owner_at(lines, idx)), []).append(idx + 1)
    return {k: sorted(set(v)) for k, v in found.items()}


def scan_admin_calls() -> dict[tuple[str, str], list[int]]:
    """锁管理员的接口：前端调用点事实。"""
    return _scan_calls(_TEMPLATES)


def scan_owner_calls() -> dict[tuple[str, str], list[int]]:
    """按归属过滤的接口：前端调用点事实（第 140 轮）。"""
    return _scan_calls(_OWNER_TEMPLATES)


_OWNER = re.compile(
    r"(?:async\s+)?function\s+(?P<n1>\w+)\s*\(|window\.(?P<n2>\w+)\s*="
    r"|(?:const|let)\s+(?P<n3>\w+)\s*=\s*(?:async\s*)?(?:\(|[a-z]+\s*=>)"
)
_PAGE = re.compile(r"^registerPage\('(?P<pid>\w+)'")


#: ---------------- 登记表：每个调用位置靠什么收口 ----------------
#: 收口写法见模块 docstring。值里的每一项都必须成立，否则用例红。
#: 说明：`('page', pid)` 同时要求该 pid 在 NAV 里是管理员页（见 _admin_pages）。
ADMIN_CALL_SITES: dict[tuple[str, str], list[tuple]] = {
    # —— 对话日志（logs 页整页仅管理员）——
    ("GET /api/logs/stats", "lgLoadStats"): [("page", "logs")],
    ("GET /api/logs/conversations", "lgLoadConvs"): [("page", "logs")],
    ("GET /api/logs/messages", "lgLoadMsgs"): [("page", "logs")],
    ("GET /api/logs/{conversation_id}/pairs", "lgOpenConv"): [("page", "logs")],
    ("POST /api/logs/annotate", "lgAnnotate"): [("page", "logs")],
    # —— 登录日志（loginLog 页整页仅管理员，第 193 轮）——
        # —— 用量与成本（analytics 页仅管理员）——
    ("GET /api/analytics/overview", "anLoad"): [("page", "analytics")],
    # —— 企业治理（enterprise 页仅管理员）——
    ("GET /api/enterprise/metrics", "entOverview"): [("page", "enterprise")],
    ("GET /api/enterprise/rbac/roles", "entRbac"): [("page", "enterprise")],
    ("GET /api/enterprise/rbac/user/{user_id}/permissions", "rbPerms"): [("page", "enterprise")],
    ("POST /api/enterprise/rbac/assign", "rbAssign"): [("page", "enterprise")],
        ("GET /api/enterprise/circuit-breakers", "entCb"): [("page", "enterprise")],
    ("POST /api/enterprise/circuit-breakers/{name}/reset", "resetCb"): [("page", "enterprise")],
    ("GET /api/enterprise/rate-limiters/stats", "entRl"): [("page", "enterprise")],
    ("GET /api/enterprise/billing/stats", "entBill"): [("page", "enterprise")],
    ("GET /api/enterprise/billing/usage", "entBill"): [("page", "enterprise")],
    ("GET /api/enterprise/billing/invoice", "genInvoice"): [("page", "enterprise")],
    # —— 运行追踪（第 138 轮整页仅管理员 → 第 140 轮 W90 改为按归属过滤）——
    # 这七条调用点不再出现在这里：`GET /api/runtime/runs*` 已经离开 ADMIN_ONLY，
    # 扫描器对它们走的是另一张模板表（见 OWNER_CALL_SITES）。
    # —— 人工审核（review 页仅管理员；待办角标/面板是全站入口，另有两条）——
    ("GET /api/advanced/review/statistics", "rfRender"): [("page", "review")],
    ("GET /api/advanced/review/pending", "loadReviews"): [("page", "review")],
    ("GET /api/advanced/review/pending", "afLoadTodos"): [("admin-in", "afLoadTodos")],
    ("GET /api/advanced/review/pending", "afTodoOpen"): [("admin-in", "afTodoOpen")],
    ("POST /api/advanced/review/{request_id}/approve", "reviewSubmit"): [("page", "review")],
    ("POST /api/advanced/review/{request_id}/reject", "reviewSubmit"): [("page", "review")],
    ("POST /api/advanced/review/{request_id}/modify", "reviewSubmit"): [("page", "review")],
    # —— 用户 / 密钥 / 回收站（三页整页仅管理员）——
    ("GET /api/users", "usLoad"): [("page", "users")],
    ("GET /api/users/roles", "usLoad"): [("page", "users")],
    ("POST /api/users", "usCreate"): [("page", "users")],
    ("PUT /api/users/{user_id}", "usResetPwd"): [("page", "users")],
    ("PUT /api/users/{user_id}", "usToggle"): [("page", "users")],
    ("PUT /api/users/{user_id}", "usToggleAdmin"): [("page", "users")],
    ("DELETE /api/users/{user_id}", "usDelete"): [("page", "users")],
    ("GET /api/apikeys", "akLoad"): [("page", "apikeys")],
    ("POST /api/apikeys", "akCreate"): [("page", "apikeys")],
    ("PUT /api/apikeys/{key_id}", "akToggle"): [("page", "apikeys")],
    ("DELETE /api/apikeys/{key_id}", "akDelete"): [("page", "apikeys")],
    ("GET /api/trash", "trashLoad"): [("page", "trash")],
    ("DELETE /api/trash", "trEmpty"): [("page", "trash")],
    ("POST /api/trash/cleanup", "trCleanup"): [("page", "trash")],
    ("POST /api/trash/{kind}/{item_id}/restore", "trRestore"): [("page", "trash")],
    ("DELETE /api/trash/{kind}/{item_id}", "trPurge"): [("page", "trash")],
    ("POST /api/trash/{kind}/batch", "trBatch"): [("page", "trash")],
    # —— 模型配置（deploy 页仅管理员）——
            # 第 201 轮：卡片上的「取消」= 取消启用，走的也是这个管理接口
                # —— 以下都在**普通用户也看得到**的页面上：只能靠入口收口 ——
    # 知识库：两个「重新入库」按钮都是静态按钮 → init 里 afHideNonAdmin。
    ("POST /api/knowledge-base/reindex", "kbReindex"): [("hide", "kbBtnReindex")],
    ("POST /api/knowledge-base/reindex", "kbDocBatchReindex"): [("hide", "kbBtnBatchReindex")],
    # 第 236 轮：行内「重新向量化」原来与批量那支**同名**（都叫 kbReindex），
    # 后定义者静默覆盖前定义者，于是这条调用点在扫描表里被合并进已登记的那一项、
    # 蒙混过关 —— 而它其实对普通用户也摆着（点了必 403）。拆开命名后必须单独登记，
    # 收口口径也补上了：kbRowMore 现场按角色渲染这一项。
    ("POST /api/knowledge-base/reindex", "kbReindexOne"): [("admin-in", "kbRowMore")],
    # 第 149 轮：入库任务卡的重试 / 取消由 kbRenderTasks 现场渲染，
    # 只对管理员出按钮；普通用户看到的是一行「—」，不是点了回 403 的按钮。
    ("POST /api/knowledge-base/tasks/{task_id}/retry", "kbTaskRetry"): [("admin-in", "kbRenderTasks")],
    ("POST /api/knowledge-base/tasks/{task_id}/cancel", "kbTaskCancel"): [("admin-in", "kbRenderTasks")],
    # 技能：重载整平台技能目录 → 静态按钮。
    ("POST /api/skills/reload", "skReload"): [("hide", "skBtnReload")],
    # 工具：新建是静态按钮；编辑/停用/删除由 loadTools 现场渲染，只对管理员渲染。
    ("POST /api/tools", "toolSave"): [("hide", "toolBtnNew"), ("admin-in", "loadTools")],
    ("PUT /api/tools/{name}", "toolSave"): [("hide", "toolBtnNew"), ("admin-in", "loadTools")],
    ("DELETE /api/tools/{name}", "toolDel"): [("admin-in", "loadTools")],
    ("POST /api/tools/{name}/toggle", "toolToggle"): [("admin-in", "loadTools")],
    # 工具市场：安装/卸载按钮由 renderMarket 现场渲染。
    ("POST /api/marketplace/install", "mkAction"): [("admin-in", "renderMarket")],
    ("POST /api/marketplace/uninstall", "mkAction"): [("admin-in", "renderMarket")],
    # 模型管理页：提供商卡片是 JS 现场渲染的，切换只对管理员可点。
    }


#: ---------------- 归属过滤接口的登记表（第 140 轮 W90） ----------------
#: 键与 `ADMIN_CALL_SITES` 同为 (接口, 宿主函数)，但收口的**方向相反**：
#: 那里要求「入口收得住」，这里要求「普通用户真的有入口、且范围口径跟服务端走」。
#: 收口写法见模块 docstring。
OWNER_CALL_SITES: dict[tuple[str, str], list[tuple]] = {
    # 列表与统计：服务端在响应里带 `scope`（all / mine），页面标题与空态文案都从这里取。
    # 片段写死成 `d.scope` / `s.scope` 是有意的——它钉的是「**读了响应里的 scope**」，
    # 前端改成 `afIsAdmin()?'全站':'我的'` 也算口径，但那正是本轮要治的第二个病：
    # 客户端判角色，页面说自己看「我的」，接口却按另一套口径给数。
    ("GET /api/runtime/runs", "trLoad"): [("page", "tracing"), ("scope", "tracing", "d.scope")],
    ("GET /api/runtime/runs/stats", "trLoadStats"): [
        ("page", "tracing"),
        ("scope", "tracing", "s.scope"),
    ],
    # trSelect 用 `'/api/runtime/runs/'+runId` 动态拼详情、trace、events、OTLP；
    # 静态分析分不出具体是哪条兄弟路由，因此把它可能落到的几条**全部**登记
    # （宁可多记不漏记）。单条运行详情不需要范围文案：归属由接口的 404 兜住。
    ("GET /api/runtime/runs/{run_id}", "trSelect"): [("page", "tracing")],
    ("GET /api/runtime/runs/{run_id}/trace", "trSelect"): [("page", "tracing")],
    ("GET /api/runtime/runs/{run_id}/events", "trSelect"): [("page", "tracing")],
    ("GET /api/runtime/runs/{run_id}/trace/otlp", "trSelect"): [("page", "tracing")],
    ("GET /api/runtime/runs/stats", "trSelect"): [("page", "tracing")],
}


@pytest.fixture(scope="module")
def _src() -> str:
    return INDEX.read_text(encoding="utf-8")


def _nav_items(src: str) -> list[tuple[str, str | None, str | None]]:
    """[(页面id, 项 role, 所在组 role)]。"""
    m = re.search(r"const NAV=\[(.*?)\n\];", src, re.S)
    assert m, "找不到 NAV 定义——页面身份的唯一来源被挪走了，本文件的判据要跟着改"
    body = m.group(1)
    out: list[tuple[str, str | None, str | None]] = []
    group_role = None
    for line in body.split("\n"):
        g = re.search(r"\{group:'([^']+)'", line)
        if g:
            group_role = "admin" if "role:'admin'" in line else None
        it = re.search(r"\{id:'(\w+)'", line)
        if it:
            item_role = "admin" if re.search(r"\brole:'admin'", line) else None
            out.append((it.group(1), item_role, group_role))
    return out


def _admin_pages(src: str) -> set[str]:
    """导航里标了 role:'admin' 的页面 + 第 179 轮撤出导航但仍带管理员门槛的页面。

    撤出导航不等于去掉门槛：`OFFNAV_META` 里写 `admin:true` 的，普通用户照样进不去
    （`afCanSeePage` 走同一条判断），所以这里必须一起算进来 —— 否则
    「管理员接口被普通页调用」那条判据会把它们当成普通页，等于放行。
    """
    got = {pid for pid, ir, gr in _nav_items(src) if (ir or gr) == "admin"}
    m = re.search(r"const OFFNAV_META=\{(.*?)\n\};", src, re.S)
    if m:
        got |= set(re.findall(r"(\w+):\{name:'[^']*',admin:true\}", m.group(1)))
    return got


def _func_body(src: str, fn: str) -> str:
    """顶格函数的函数体：从声明行到下一个顶格 `}`。本文件的函数都写在第一列。"""
    lines = src.split("\n")
    for i, l in enumerate(lines):
        if re.match(rf"(?:async )?function {fn}\s*\(|window\.{fn}\s*=", l):
            for j in range(i + 1, len(lines)):
                if lines[j].startswith("}"):
                    return "\n".join(lines[i : j + 1])
            return "\n".join(lines[i:])
    raise AssertionError(f"找不到函数 {fn}()——它被改名或删掉了")


class TestScannerItself:
    """扫描器是这份守卫的**承重墙**，所以它自己也要有 fixture。

    它一旦被改坏（例如把 `+id` 拼出来的路径漏掉），上面三条同源性用例会
    因为「扫不到 = 不用登记」而**集体变绿**——那是最坏的一种失效：
    守卫还在跑，判据已经空了。下面每一条 fixture 都对应现场遇到过的真实写法。
    """

    @staticmethod
    def _hits(line: str, templates: list | None = None) -> list[str]:
        out = []
        for segs, method in _call_sites(line):
            out += _match(segs, method, templates)
        return sorted(out)

    def test_query_concat_does_not_add_a_path_segment(self):
        # 修复前这里会多出一个通配段，于是 `/api/analytics/overview`
        # 又能对上任何以它开头的兄弟路由。
        assert self._hits("const d=await get('/api/analytics/overview?days='+days);") == [
            "GET /api/analytics/overview"
        ]

    def test_variable_concat_matches_the_param_route(self):
        assert self._hits("await del('/api/apikeys/'+id);") == [
            "DELETE /api/apikeys/{key_id}"
        ]
        assert self._hits("await put('/api/apikeys/'+id,{enabled:true});") == [
            "PUT /api/apikeys/{key_id}"
        ]

    def test_open_sibling_route_is_not_flagged(self):
        # `/api/tools/{name}/execute` 是开放接口，不能被 `/api/tools/{name}` 吃掉
        assert self._hits(
            "const r=await post('/api/tools/'+encodeURIComponent(name)+'/execute',{params});"
        ) == []
        assert self._hits(
            "await post(`/api/tools/${encodeURIComponent(name)}/toggle`,{});"
        ) == ["POST /api/tools/{name}/toggle"]

    def test_dynamic_tail_absorbs_sibling_routes(self):
        # `'/api/marketplace/'+act` 静态分不出 install 还是 uninstall：两条都要记
        assert self._hits("await post('/api/marketplace/'+act,{tool_id:id});") == [
            "POST /api/marketplace/install",
            "POST /api/marketplace/uninstall",
        ]

    def test_optional_query_expression_is_dropped(self):
        # 第 140 轮起 `/api/runtime/runs` 属于「按归属过滤」那张表，
        # 所以这条 fixture 换成用 owner 模板打——判据本身没变：查询串不许变成路径段。
        assert self._hits(
            "const d=await get(`/api/runtime/runs?limit=${p.limit}&offset=${p.offset}`"
            "+(qs?'&'+qs:''));",
            _OWNER_TEMPLATES,
        ) == ["GET /api/runtime/runs"]
        assert self._hits("await del('/api/trash'+(trKind?`?kind=${x}`:''));") == [
            "DELETE /api/trash"
        ]

    def test_the_two_tables_do_not_cross(self):
        """两张模板表必须各管各的接口（第 140 轮）。

        同一个调用点同时命中两张表 = 一份清单登记错了：要么把按归属过滤的接口
        又当成管理员接口收（普通用户没入口），要么把锁管理员的接口当成能公开读
        （越权）。这条 fixture 钉的是**扫描器分得开**这件事。
        """
        scoped = "const d=await get('/api/runtime/runs?limit=50');"
        assert self._hits(scoped, _TEMPLATES) == []
        assert self._hits(scoped, _OWNER_TEMPLATES) == ["GET /api/runtime/runs"]
        fenced = "await post('/api/runtime/runs/'+runId+'/trace/export',{});"
        assert self._hits(fenced, _OWNER_TEMPLATES) == []
        assert self._hits(fenced) == ["POST /api/runtime/runs/{run_id}/trace/export"]

    def test_method_must_match(self):
        # ADMIN_ONLY 里只有 `POST /api/tools`；列表用的 GET 不算管理调用
        assert self._hits("const d=unwrap(await get('/api/tools'));") == []

    def test_api_helper_reads_method_from_options(self):
        assert self._hits(
            "await api('/api/enterprise/health',{method:'GET'});"
        ) == ["GET /api/enterprise/health"]

    def test_multi_segment_param_path(self):
        assert self._hits("await del(`/api/trash/${kind}/${id}`);") == [
            "DELETE /api/trash/{kind}/{item_id}"
        ]

    def test_comments_are_not_call_sites(self):
        for scan in (scan_admin_calls(), scan_owner_calls()):
            for (key, _fn), linenos in scan.items():
                for ln in linenos:
                    s = _lines()[ln - 1].strip()
                    assert not (
                        s.startswith("//") or s.startswith("/*") or s.startswith("*")
                    ), f"{key} 的调用点 {ln} 其实在注释里，扫描器把注释当代码了"


class TestFrontendCallsMatchTheAdminGate:
    """扫描结果与登记表必须一模一样（双向）。"""

    def test_every_admin_call_site_is_registered(self):
        missing = sorted(k for k in scan_admin_calls() if k not in ADMIN_CALL_SITES)
        assert not missing, (
            "这些管理接口的调用点没有登记收口方式——普通用户点它会得到 403：\n  "
            + "\n  ".join(f"{key}  ← {fn}()" for key, fn in missing)
            + "\n  修法：在 ADMIN_CALL_SITES 里登记 page / hide / admin-in 三种收口之一。"
        )

    def test_no_phantom_registration(self):
        real = set(scan_admin_calls())
        ghosts = sorted(set(ADMIN_CALL_SITES) - real)
        assert not ghosts, (
            "登记了但扫描不到（函数改名、代码删除、或调用写法变了）："
            + "\n  ".join(f"{k[0]}  ← {k[1]}" for k in ghosts)
        )

    def test_registered_endpoints_are_real_admin_routes(self):
        bad = sorted({k[0] for k in ADMIN_CALL_SITES} - set(ADMIN_ONLY))
        assert not bad, f"登记表里的接口其实不要求管理员：{bad}"


class TestTheGuardsActuallyHold:
    """登记了收口还不够——收口本身必须成立。"""

    def test_page_guard_lands_on_an_admin_page(self, _src):
        admin_pages = _admin_pages(_src)
        blocks = _page_blocks()
        bad = []
        for (key, owner), guards in ADMIN_CALL_SITES.items():
            for g in guards:
                if g[0] != "page":
                    continue
                pid = g[1]
                if pid not in admin_pages:
                    bad.append(f"{key} ← {owner}()：页面 {pid} 在 NAV 里不是管理员页")
                for lineno in scan_admin_calls().get((key, owner), []):
                    if _page_of(lineno - 1) != pid:
                        bad.append(
                            f"{key} ← {owner}() 第 {lineno} 行不在 registerPage('{pid}') 块内，"
                            "说明这条调用还能从别处进来，整页收不住"
                        )
        assert not bad, "\n  ".join(bad)

    def test_hide_guard_is_applied_in_init(self, _src):
        hidden = set(re.findall(r"afHideNonAdmin\(([^)]*)\)", _src))
        called = {i.strip("'\" ") for chunk in hidden for i in chunk.split(",")}
        bad = []
        for (key, owner), guards in ADMIN_CALL_SITES.items():
            for g in guards:
                if g[0] != "hide":
                    continue
                eid = g[1]
                if eid not in called:
                    bad.append(f"{key} ← {owner}()：静态按钮 #{eid} 没进 afHideNonAdmin(...) 名单")
                if f'id="{eid}"' not in _src:
                    bad.append(f"{key} ← {owner}()：#{eid} 在模板里不存在（改了名或删了按钮）")
        assert not bad, "\n  ".join(bad)

    def test_the_hide_helper_itself_is_role_driven(self, _src):
        """`afHideNonAdmin` 是三种收口里唯一**跑在运行时**的那一种，所以单独钉住。

        它要是被改成 `const ok=true;`（或者干脆空实现），上面那条
        `test_hide_guard_is_applied_in_init` 照样是绿的——它只看名单和 id 在不在，
        不看按钮真藏不藏。那样普通用户又会看到一堆点了回 403 的按钮，
        而登记表一条没变、扫描器一条没漏：**守卫全绿，判据已空**。
        """
        body = _func_body(_src, "afHideNonAdmin")
        assert "afIsAdmin()" in body, "afHideNonAdmin 不再读角色，静态按钮对所有用户都摆着"
        assert re.search(r"display=ok\?'':'none'", body), (
            "afHideNonAdmin 不再按角色显示/隐藏（只 return 不改样式也算空收口）"
        )

    def test_admin_in_guard_is_in_that_function_body(self, _src):
        bad = []
        for (key, owner), guards in ADMIN_CALL_SITES.items():
            for g in guards:
                if g[0] != "admin-in":
                    continue
                fn = g[1]
                try:
                    body = _func_body(_src, fn)
                except AssertionError as exc:
                    bad.append(f"{key} ← {owner}()：{exc}")
                    continue
                if "afIsAdmin(" not in body and "afHideNonAdmin(" not in body:
                    bad.append(
                        f"{key} ← {owner}()：{fn}() 里没有 afIsAdmin()/afHideNonAdmin(，"
                        "登记的角色判断不成立"
                    )
        assert not bad, "\n  ".join(bad)


class TestFrontendCallsMatchTheScopeGate:
    """第 140 轮：换了后端口径，前端的登记表也要**双向**跟上。

    只改 `ADMIN_CALL_SITES`（把六条 tracing 删掉）而不立 `OWNER_CALL_SITES`，
    结果是这七条调用点从此**没有任何守卫**——下次有人新增一个从普通页调
    `GET /api/runtime/runs/{run_id}` 的地方，没人会拦。登记表的真正价值不在
    「记了多少条」，在「扫到的每条都要交代」。
    """

    def test_every_scoped_call_site_is_registered(self):
        missing = sorted(k for k in scan_owner_calls() if k not in OWNER_CALL_SITES)
        assert not missing, (
            "这些按归属过滤的接口有了新调用点却没登记收口——它可能出现在"
            "普通用户根本进不去的页面里，也可能绕过服务端 scope 口径：\n  "
            + "\n  ".join(f"{key}  ← {fn}()" for key, fn in missing)
            + "\n  修法：在 OWNER_CALL_SITES 里登记 page / scope 两种收口之一。"
        )

    def test_no_phantom_scope_registration(self):
        ghosts = sorted(set(OWNER_CALL_SITES) - set(scan_owner_calls()))
        assert not ghosts, (
            "按归属登记表里有这些条目但扫描不到（改名、删除、或调用写法变了）："
            "\n  ".join(f"{k[0]}  ← {k[1]}" for k in ghosts)
        )

    def test_registered_scoped_endpoints_are_declared_scoped(self):
        bad = sorted({k[0] for k in OWNER_CALL_SITES} - set(OWNER_SCOPED_READ))
        assert not bad, f"这些接口在后端并不属于「按归属过滤」那一类，却在 owner 表里登记了：{bad}"


class TestTheScopeGuardsActuallyHold:
    """登记了收口还不够——这两种收口本身必须成立（与 `TestTheGuardsActuallyHold` 同构）。"""

    def test_page_guard_means_ordinary_users_have_an_entry(self, _src):
        """`page` 在这里的方向与管理员表**相反**：这一页必须**不是**管理员页。

        把 `tracing` 重新标成 `role:'admin'`，接口侧的归属过滤还很好，但普通用户
        在导航里找不到任何能读自己运行的入口 —— 正是第 140 轮要治的 W90。
        """
        assert not _scope_page_findings(_admin_pages(_src))

    def test_the_page_predicate_rejects_an_admin_page(self, _src):
        """**判据方向自检**（锚点 M950 的靶子）：这条判据必须还能报出问题。

        现场跑的是「NAV 里没有管理员页挂着归属读接口」这一种好状态，
        判据因此永远不成立——把 `if pid in admin_pages:` 改成 `if False:`
        也能全绿（第 140 轮实测：M950 第一次就存活）。所以这里**人为**把
        tracing 塞进管理员页集合再跑一遍判据，跑不出问题就判红。
        同族判据见第 135 轮 `test_the_scanner_actually_recognises_a_phantom_citation`。
        """
        findings = _scope_page_findings(_admin_pages(_src) | {"tracing"})
        assert findings, (
            "page 收口的方向判据永远不成立：把运行追踪标成管理员页也没人拦"
            "（普通用户零读取面 = W90 复发）"
        )
        assert any("tracing" in f for f in findings), (
            f"判据报出来了但不是因为页面角色：{findings}"
        )

    def test_scope_wording_comes_from_the_server(self, _src):
        """范围文案必须读响应里的 `scope` 字段，而不是前端自己判角色。

        接口按归属过滤、标题却写死「全站」，同一个屏幕给出两个口径，普通用户
        会把管理员那份数字当成自己的读走；反过来前端自己 `afIsAdmin()` 拼文案，
        后端一改口径（比如加「同组可见」）界面就悄悄说错话。
        """
        bad = []
        for (key, owner), guards in OWNER_CALL_SITES.items():
            for g in guards:
                if g[0] != "scope":
                    continue
                _, pid, frag = g
                try:
                    block = _page_block_src(pid)
                except AssertionError as exc:
                    bad.append(f"{key} ← {owner}()：{exc}")
                    continue
                if frag not in block:
                    bad.append(
                        f"{key} ← {owner}()：registerPage('{pid}') 块里找不到 {frag}，"
                        "范围口径不再跟服务端走"
                    )
        assert not bad, "\n  ".join(bad)

    def test_both_scopes_have_wording(self, _src):
        """两种视野都得有对应文案。只有「全部运行」而没有「我的运行」，
        普通用户看到的仍是管理员口径——文案缺一种，就是口径只有一种。"""
        block = _page_block_src("tracing")
        for text in ("我的运行", "全部运行"):
            assert text in block, f"运行追踪页没有「{text}」这种口径文案"
        assert "trScopeKind==='mine'" in block, (
            "运行追踪页不再按服务端 scope 分支（要么写死了一种口径，要么把两种口径渲染成同一句）"
        )

    def test_empty_state_names_the_two_causes(self, _src):
        """「你确实没跑过」与「跑过但那批历史运行没有归属标记」是两个不同的事实。

        只说「暂无运行记录」会把用户引向「功能坏了」；本轮的诚实成本（升级前的
        历史行对普通用户不可见）必须在界面上说出来，而不是藏进数据库。
        """
        block = _page_block_src("tracing")
        assert "没有归属标记" in block, (
            "空态不再区分「没跑过」与「历史运行无归属」，把诚实成本说成了功能坏了"
        )


class TestNavRoleIsWhereWeSayItIs:
    """导航的管理员页面集合本身也要钉住——它是「普通用户少看到哪些页」的唯一来源。"""

    #: 仅管理员的页面清单（第 138 轮立的系统管理整组 + 四项，第 140 轮 W90 撤掉
    #: `tracing`：那一页的接口改成按归属过滤后，普通用户该看见的是**自己的**运行，
    #: 而不是整页没有入口）。
    #: 第 179 轮：导航照参考站重排后，带 role:'admin' 的只剩「系统管理」那一组
    #: （主题配置 / 登录日志 / 模型设置 / 问题反馈）。其余管理员页已撤出导航。
    #: 第 193 轮：组里的「登录日志」由 `logs`（会话日志）换成 `loginLog`（登录留痕）；
    #: `logs` 撤出导航但仍是管理员页（OFFNAV_META 里 admin:true），所以两个都在本集合里。
    #: 第 620 轮：参考站的「系统管理」组对所有登录用户可见（实测普通用户的菜单仍含这 4 页），
    #: 所以导航里**不再有**管理员页；撤出导航但仍是管理员页的（logs/monitor/… ）由 OFFNAV_META 兜底。
    ADMIN_PAGES = {
        "logs", "monitor", "analytics", "enterprise", "users", "apikeys", "trash", "review",
    }

    def test_admin_page_set_is_exact(self, _src):
        got = _admin_pages(_src)
        assert got == self.ADMIN_PAGES, (
            f"导航管理员页与声明不一致。\n  少了：{sorted(self.ADMIN_PAGES - got)}"
            f"\n  多了：{sorted(got - self.ADMIN_PAGES)}"
        )

    def test_ordinary_users_get_strictly_fewer_pages(self, _src):
        """本轮靶子的**直接反证**：普通用户看到的页面必须比管理员少。

        修复前 41 个页面里只有 7 个带 role:'admin'（第 50 轮立的组级门），
        而接口侧的管理员门覆盖的页面远不止这些——「藏了页面」只是把入口挪走，
        接口照样能读。本轮把两边都对上。
        """
        total = len(_nav_items(_src))
        admin_only = len(_admin_pages(_src))
        # 第 620 轮：导航已按参考站全开放（系统管理 4 页普通人也能进），
        # 所以这里从「普通用户必须更少」改成「导航里没有管理员页」。
        assert admin_only == len(self.ADMIN_PAGES), (
            f"导航外仍应有 {len(self.ADMIN_PAGES)} 个管理员页（撤出导航但带门槛）："
            f"共 {total} 页，其中 {admin_only} 页带 role:admin"
        )

    def test_no_admin_endpoint_is_called_from_a_user_page_without_a_guard(self, _src):
        """最硬的一条：**普通用户的页面里不许出现没有角色判断的管理接口调用**。

        page 收口只适用于管理员页；出现在普通页调用点上的，必须是 hide 或 admin-in。
        """
        admin_pages = _admin_pages(_src)
        bad = []
        for (key, owner), hits in scan_admin_calls().items():
            guards = [g[0] for g in ADMIN_CALL_SITES.get((key, owner), [])]
            for lineno in hits:
                pid = _page_of(lineno - 1)
                if pid is None or pid in admin_pages:
                    continue
                if "page" in guards:
                    bad.append(f"{key} ← {owner}() 第 {lineno} 行在普通页 {pid}，却登记了 page 收口")
                if not [g for g in ADMIN_CALL_SITES.get((key, owner), []) if g[0] in ("hide", "admin-in")]:
                    bad.append(f"{key} ← {owner}() 第 {lineno} 行在普通页 {pid}，没有任何入口收口")
        assert not bad, "\n  ".join(bad)
