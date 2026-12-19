"""前端页面注册守卫（缺口 G9 / G10）。

背景：一次真实事故——
``dsPageHtml()`` 引用了从未定义的 ``DS_META``，在注册「训练数据集」页面时
抛 ReferenceError，**顶层脚本从此中断**。连锁后果：

1. 其后的「模型评测 / 用户与权限 / 系统设置 / API 密钥」四个页面从未注册，
   侧栏有入口、点了毫无反应；
2. 文件末尾的 ``boot()`` 也没执行——首屏不激活任何页面，内容区一片空白，
   健康指示永远停在「检测中」。看起来像「服务挂了」，实际只是脚本中断。

同一次排查还发现两处独立缺陷：
- ``registerPage('skills', ..., '可插拔 · 参数化 · 直接执行', `...`)`` 多传了一个
  参数，真正的 HTML 落到了 init 位置上：页面内容变成一串说明文字，
  初始化永远不执行（``TypeError: p.init is not a function``）。索引问题页同样。
- 前端用 ``?limit=200`` 调 ``/api/knowledge-base/documents``，而接口上限是
  ``le=100``，每次都是 422；「待办聚合」因此长期少报文档数。

**这些缺陷 514 个既有测试全部绿灯**——因为它们只断言字符串在不在、
接口通不通，从不真正把页面跑起来。这里补上两类守卫：

- 静态：``registerPage`` 的参数形状、导航项与页面一一对应；
- 集成：在真实浏览器里加载页面，断言无脚本错误、所有导航项都有页面。
  没装 playwright 时自动跳过（静态守卫仍然生效）。
"""

import io
import json
import re
import shutil
from pathlib import Path

import pytest

_INDEX = Path("templates/index.html")

_NAV_ITEM = re.compile(r"\{id:'([a-zA-Z0-9_]+)',ico:")
_REGISTER = re.compile(r"registerPage\('([a-zA-Z0-9_]+)'")


def _nav_count() -> int:
    """从源码里**现场数**导航项，而不是写死 33/35。

    写死数字的守卫在加一项导航时就红一次，而「红」本身没有信息量 ——
    真正要守的是「导航项数量与页面数量对得上」「数量没被意外清空」。
    第 50 轮把 33 改成这个函数：新增「我的素材 / 文本模板」两项之后，
    三处硬编码的 33 一起报红，而它们守的其实是别的东西。
    """
    return len(_NAV_ITEM.findall(_read_index()))


_CHROME_CANDIDATES = (
    r"C:\Users\admin\AppData\Local\ms-playwright\chromium-1124\chrome-win\chrome.exe",
)


def _read_index() -> str:
    return _INDEX.read_text(encoding="utf-8")


def _code_only(src: str) -> str:
    """去掉注释，供「断言某段代码**不存在**」的守卫使用。

    否则守卫会被**注释里提到的旧写法**误伤：修 bug 时通常会在注释里写
    「原来这里是 xxx」，于是 `assert "xxx" not in src` 直接失败——
    守的是注释，不是代码。
    """
    out, in_block = [], False
    for line in src.split("\n"):
        s = line.strip()
        if in_block:
            if "*/" in s:
                in_block = False
            continue
        if s.startswith("/*"):
            if "*/" not in s:
                in_block = True
            continue
        if s.startswith("//"):
            continue
        out.append(line)
    return "\n".join(out)


#: 顶栏身份节点的**直写**（第 84 轮）。用于把「谁能写顶栏标题/副标题」钉死。
_TOPWRITE = re.compile(r"\$\('(?:pageTitle|pageCrumb)'\)\s*\.textContent\s*=")


def _owner_function(lines, idx: int):
    """向上找最近的**顶格**函数声明，返回其名字 —— 判定这一行归属哪个函数。

    本文件的函数都在第一列声明（如 ``async function showPage(id,opts){``），
    因此「最近一个顶格 `function` 声明」就是当前的宿主函数。
    """
    for j in range(idx, -1, -1):
        m = re.match(r"(?:async\s+)?function\s+(\w+)\s*\(", lines[j])
        if m:
            return m.group(1)
    return None


class TestRegisterPageShape:
    """``registerPage(id, html[, init, refresh])`` 的参数形状（第 83 轮收窄）。

    第 83 轮把 `title`/`crumb` 两个参数**删了** —— 页面身份统一由 `NAV` 提供，
    这里只登记 DOM 与生命周期。
    """

    def _second_arg_first_char(self, src: str, start: int):
        """返回 ``registerPage(`` 之后第 2 个参数（html）的第一个非空白字符。

        第 1 个参数是简单字符串字面量；只看第 2 个参数以什么开头，
        就能识别「多传了一个字符串」这类错位。
        """
        i = start
        depth = 1
        commas = 0
        quote = None
        while i < len(src):
            ch = src[i]
            if quote:
                if ch == "\\":
                    i += 2
                    continue
                if ch == quote:
                    quote = None
            elif ch in "'\"`":
                quote = ch
            elif ch in "([{":
                depth += 1
            elif ch in ")]}":
                depth -= 1
                if depth == 0:
                    return None
            elif ch == "," and depth == 1:
                commas += 1
                if commas == 1:
                    j = i + 1
                    while j < len(src) and src[j] in " \n\r\t":
                        j += 1
                    return src[j] if j < len(src) else None
            i += 1
        return None

    def test_every_call_has_html_as_second_arg(self):
        """第 2 个参数必须是 HTML，不能是普通字符串字面量。

        传成字符串时它会被当成 html，真正的 HTML 落到 init 位置上：
        页面显示一段说明文字、初始化静默不执行。
        正常写法是模板字面量（反引号）或返回 HTML 的调用（如 dsPageHtml('train')），
        唯独不可能是 `'...'` / `"..."`。
        """
        src = _read_index()
        offenders = []
        for m in _REGISTER.finditer(src):
            first = self._second_arg_first_char(src, m.end())
            if first in ("'", '"'):
                offenders.append(f"{m.group(1)} -> 第2参数是字符串字面量（{first}...）")
        assert not offenders, "registerPage 参数错位：\n" + "\n".join(offenders)

    def test_nav_items_all_have_pages(self):
        """导航里的每一项都必须有对应页面，否则就是「有入口无能力」。"""
        src = _read_index()
        nav_ids = _NAV_ITEM.findall(src)
        reg_ids = set(_REGISTER.findall(src))
        # 第 179 轮：导航照参考站重排 —— 8 个一级项、共 21 个页面（实测值）
        assert len(nav_ids) >= 21, f"导航项解析异常，只找到 {len(nav_ids)} 项"
        missing = [i for i in nav_ids if i not in reg_ids]
        assert not missing, f"以下导航项没有注册页面：{missing}"

    def test_ds_meta_defined_before_use(self):
        """DS_META 必须在**任何**读取它的地方之前定义（事故根因）。

        第 192 轮：三页数据集都改成了各自的页面，原来共用 `dsPageHtml()` 已删除，
        所以判据从「在 dsPageHtml 之前」改成「在所有 `DS_META.` 读取点之前」——
        守的还是同一件事：顶层 const 在定义前被读会抛 ReferenceError，
        而那一抛会让**后面所有页面注册与 boot() 全部不执行**（第 24 轮的空白首屏）。
        """
        src = _read_index()
        assert "const DS_META=" in src, "DS_META 未定义——会导致脚本中断"
        def_pos = src.index("const DS_META=")
        uses = [m.start() for m in re.finditer(r"DS_META\s*[.\[]", src)]
        assert uses, "没有任何地方读 DS_META —— 判据前提过期"
        early = [u for u in uses if u < def_pos]
        assert not early, f"DS_META 在定义之前就被读取了 {len(early)} 处（会抛 ReferenceError）"
        for kind in ("train", "eval", "qa"):
            assert f"{kind}:{{label:" in src.replace(" ", ""), f"DS_META 缺少 {kind}"


    def test_boot_registered_early_not_at_end(self):
        """启动逻辑必须注册在脚本靠前位置。

        放在文件末尾直接调用时，中间任何一行抛错都会让它执行不到——
        首屏空白、健康指示卡在「检测中」。
        """
        src = _read_index()
        boot_pos = src.index("async function boot(")
        reg_pos = src.index("registerPage('trainDataset'")
        assert boot_pos < reg_pos, "boot 定义在页面注册之后，脚本中断时启动不了"
        assert "window.addEventListener('load'" in src, "启动未挂在 load 事件上"

    def test_show_page_reports_missing_page(self):
        """未注册的页面要明确报错，不能点了毫无反应。

        第 24 轮把报错逻辑抽到 ``afPageError``（两种原因：脚本中断 / 链接拼错），
        所以断言从「showPage 函数体里有这几个字」升级为「showPage 调用了它，
        而它给出了可读提示」——守的是意图，不是某个函数里的一段字符串。
        """
        src = _read_index()
        m = re.search(r"async function showPage\(id,opts\)\{(.*?)\n\}", src, re.S)
        assert m, "找不到 showPage 实现"
        body = m.group(1)
        assert "afPageError(" in body, "showPage 对未注册页面仍是静默 return"

        # 第 85 轮：签名加了第三个参数 `kind`（`'denied'` = 页面在、但角色看不到）。
        m2 = re.search(r"function afPageError\(id,why,kind\)\{(.*?)\n\}", src, re.S)
        assert m2, "找不到 afPageError 实现"
        err = m2.group(1)
        assert "页面未注册" in err, "报错没有说明原因"
        assert "emptyBox" in err, "未注册页面应给出可读提示"
        assert "afShowNotice(" in err, "提示没有真的落到内容区"

    def test_the_page_not_found_branch_does_not_wipe_the_app(self):
        """报错页**绝不能**写 ``#content.innerHTML``。

        33 个页面的 DOM 全是 ``#content`` 的子节点，往它写一次报错就等于
        把整个应用拆掉：之后点任何导航，``p.el`` 都已脱离文档，
        ``classList.add('active')`` 什么也不显示，页面 init 还会因为
        找不到自己的元素抛 ``Cannot set properties of null``。
        实测（第 24 轮，走一次 ``#/no-such-page``）：文档里剩 0 个 ``.page``
        section，且每点一次导航抛一次错。
        """
        src = _read_index()
        m = re.search(r"function afPageError\(id,why,kind\)\{(.*?)\n\}", src, re.S)
        assert m, "找不到 afPageError 实现"
        err = m.group(1)
        assert "afShowNotice(AF_PAGE_ERROR_ID," in err, (
            "报错页没有走 afShowNotice（独立 section），会连页面 DOM 一起清掉"
        )
        assert "content').innerHTML" not in err, (
            "afPageError 又往 #content 写 innerHTML 了 —— 这会把 33 个页面一起清掉"
        )

    def test_the_login_page_does_not_wipe_the_app(self):
        """全屏登录页必须**盖在**应用上，不能把应用换掉。

        第 23 轮把登录墙写成 ``c.innerHTML=...``，第 24 轮实测发现：
        点一次「退出登录」后文档里剩 0 个 ``.page`` section，重新登录后仍是 0，
        再点导航也救不回来——**退出登录就再也回不来了，只有 F5 能救**。
        第 126 轮把登录墙换成独立全屏登录页，这条判据继续成立：
        登录页是 `.app` 的兄弟节点，显示它不许碰内容区。
        """
        raw = _read_index()
        src = _code_only(raw)
        assert 'id="afLoginGate"' in raw, "找不到登录页的 DOM"
        assert raw.index('id="afLoginGate"') < raw.index('<div class="app">'), (
            "登录页被放进了应用骨架里（必须在其前面作为兄弟节点）"
        )
        m = re.search(r"window\.afShowLoginGate=\(msg(?:,kind)?\)=>\{(.*?)\n\};", src, re.S)
        assert m, "找不到 afShowLoginGate 实现"
        body = m.group(1)
        assert "content').innerHTML" not in body, (
            "登录页又往 #content 写 innerHTML 了 —— 退出登录后应用就回不来了"
        )
        assert "classList.add('show')" in body, "登录页没有真正显示出来"

    def test_content_is_never_written_directly(self):
        """内容区只能通过 afShowNotice 承载「非页面」内容，别处一律不许写。

        这是本轮最贵的一条教训：两处独立的 `#content.innerHTML=` 各拆了一次应用。
        """
        code = _code_only(_read_index())
        bad = [
            ln.strip()
            for ln in code.split("\n")
            if ("$('content')" in ln or 'document.getElementById("content")' in ln)
            and ".innerHTML" in ln
        ]
        assert not bad, "有地方直接往 #content 写 innerHTML：\n" + "\n".join(bad)


class TestDeniedPageIsNotReportedAsMissing:
    """「被拒」与「不存在」必须分开说（第 85 轮）。

    `showPage` 在渲染前挡住「当前角色看不到」的页，但两条路原先**共用同一段文案**：
    标题写「找不到这个页面 / 链接里的页面 id 不在页面清单里」——**页明明在清单里**，
    真正原因是权限；控制台还打 `[showPage] 页面未注册`，把**预期行为**当异常刷屏。

    实测（第 85 轮，真浏览器 + 真服务，非管理员打开 `#/users`）：
    `verify_ui_permissions.py` 为此报 2 条失败 —— 一条断言「看到『需要管理员权限』」，
    一条断言「无脚本级错误」（那条 `console.error` 被算进来了）。

    本组守卫**只在代码上断**（`_code_only` 剥掉注释）——否则注释里写一句
    「原来标题是『找不到这个页面』」就会把「断言不存在」的那条骗绿。
    """

    def _bodies(self):
        src = _code_only(_read_index())
        m = re.search(r"async function showPage\(id,opts\)\{(.*?)\n\}", src, re.S)
        assert m, "找不到 showPage 实现"
        m2 = re.search(r"function afPageError\(id,why,kind\)\{(.*?)\n\}", src, re.S)
        assert m2, "找不到 afPageError 实现"
        return m.group(1), m2.group(1)

    def test_showpage_tells_the_error_path_this_is_a_permission_denial(self):
        """被拒分支必须把「已注册、角色看不到」告诉 afPageError（第三个参数）。"""
        body, _ = self._bodies()
        assert (
            "afPageError(id,'这个功能仅管理员可见。当前账号不是管理员，"
            "如需使用请联系管理员。','denied');" in body
        ), (
            "被拒页被当成了「页面不存在」——没给 afPageError 传 'denied'，"
            "于是顶栏写「找不到这个页面」，把人引去改链接"
        )

    def test_denied_does_not_reuse_the_missing_page_headline(self):
        """同一段文案不许既说「找不到这个页面」又说「不是管理员」。"""
        _, err = self._bodies()
        assert "emptyBox(denied?'需要管理员权限':'找不到这个页面'," in err, (
            "被拒页复用了「找不到这个页面」的标题 —— 两种原因共用一句话，"
            "说错原因，用户就会往错的方向修"
        )
        assert "denied?'需要管理员权限':'页面不存在'" in err, (
            "顶栏标题对被拒页仍写「页面不存在」"
        )

    def test_denied_is_not_logged_as_an_unregistered_page(self):
        """「角色看不到」是预期行为，不许打「页面未注册」错误刷屏。"""
        _, err = self._bodies()
        assert "if(!denied)console.error('[showPage] 页面未注册:',id);" in err, (
            "被拒页又打了「页面未注册」错误 —— 它会让「无脚本级错误」这条判据永远红"
        )


class TestAdminUserInterfaceSplit:
    """第 50 轮：管理员 / 用户界面拆分。

    判据是「界面与接口同口径」：管理员页调的都是 `require_admin` 接口，
    普通用户不该看到入口；但**未开鉴权时全部可见**（那是单机/演示模式，
    没有角色这件事）。这几条守卫钉住的是**几个容易漏的分支**——
    每一条都对应一种「看起来实现了、其实漏了」的写法。
    """

    def test_nav_items_can_declare_a_role(self):
        """`NAV` 里必须真的能声明 role（否则「拆分」只是空话）。"""
        src = _read_index()
        assert "function afNavVisibleFor(" in src, "没有可见性判据"
        assert "role:'admin'" in src, "没有任何一项声明为 admin —— 拆分没生效"
        assert "function afVisibleNav(" in src, "没有按角色生成的导航"

    def test_unauthenticated_sees_everything(self):
        """**未开鉴权时全部可见** —— 这条最容易写成「一律按非管理员」。

        写成 `return !!(afUser && afUser.is_admin)` 时，`afAuthEnabled===false`
        的部署（演示/单机）会凭空少掉整组「系统管理」。
        """
        src = _read_index()
        m = re.search(r"function afIsAdmin\(\)\{(.*?)\n\}", src, re.S)
        assert m, "找不到 afIsAdmin 实现"
        body = _code_only(m.group(1))
        assert "afAuthEnabled" in body, (
            "afIsAdmin 没有处理「未开鉴权」这一分支 —— 演示部署会少一半功能"
        )

    def test_unknown_identity_is_not_admin(self):
        """用户信息还没取到时，`afUser` 是 null —— 必须按「非管理员」处理。

        反过来（未知时当管理员）会先渲染出管理员入口再撤掉，
        等于**先把入口泄露出去**再收回。
        """
        src = _read_index()
        m = re.search(r"function afIsAdmin\(\)\{(.*?)\n\}", src, re.S)
        assert m, "找不到 afIsAdmin 实现"
        body = _code_only(m.group(1))
        # 必须是 `!!(afUser && afUser.is_admin)` 这种「都成立才为真」的写法
        assert "afUser" in body and "is_admin" in body
        assert re.search(r"afUser\s*&&\s*afUser\s*\.\s*is_admin", body), (
            "afIsAdmin 没有要求 afUser 存在 —— 未知身份可能被当成管理员"
        )

    def test_nav_rebuilds_when_the_role_changes(self):
        """登录 / 退出之后导航必须重建，否则角色变了界面不变。"""
        src = _read_index()
        assert "function afBuildNav(" in src, "导航还是 IIFE，无法按角色重建"
        assert "window.afBuildNav=afBuildNav;" in src, "导航重建入口没有暴露"
        # afRenderUser 是唯一身份出口，必须在里面调用重建
        m = re.search(r"function afRenderUser\(\)\{(.*?)\n\}", src, re.S)
        assert m, "找不到 afRenderUser"
        body = _code_only(m.group(1))
        assert "afBuildNav" in body, (
            "afRenderUser 没有重建导航 —— 登录后角色变了但导航不变"
        )
        # 且必须在 early-return 之前（DOM 缺元素时也不该漏掉重建）
        # 第 227 轮：顶栏那排用户控件搬进侧栏账号菜单，early-return 的判据从
        # `if(!area)return`（#afUserArea）改成 `if(!nm)return`（#afUserName）。
        raw = m.group(1)
        assert raw.index("afBuildNav") < raw.index("if(!nm)return"), (
            "afBuildNav 放在了 `if(!nm)return` 之后 —— DOM 缺元素时会漏掉重建"
        )

    def test_deep_link_to_admin_page_is_blocked_and_explained(self):
        """直接改 URL 进管理员页也要挡住，且**说清原因是权限**。

        说成「链接拼错了」会让人反复改链接，而真正原因是角色。
        """
        src = _read_index()
        assert "function afCanSeePage(" in src, "没有页面级可见性判据"
        m = re.search(r"async function showPage\(id,opts\)\{(.*?)\n  if\(!p\)\{", src, re.S)
        assert m, "showPage 的结构变了，守卫需要跟着改"
        guard = m.group(1)
        assert "afCanSeePage(" in guard, "showPage 没有挡住看不见的页面"
        assert "仅管理员可见" in guard, "没有把「权限不足」与「页面不存在」分开说"

    def test_search_cannot_bypass_the_role_split(self):
        """Ctrl+K 搜索不能成为绕过角色可见性的后门。"""
        src = _read_index()
        m = re.search(r"function initSearch\(\)\{(.*?)\n\}\)\(\);", src, re.S)
        assert m, "找不到 initSearch"
        body = m.group(1)
        assert "afVisibleNav()" in body, (
            "全局搜索仍从完整 NAV 取项 —— 普通用户能搜到并进入管理员页"
        )

    def test_revoke_on_role_change_does_not_leave_a_stale_page(self):
        """当前停在管理员页、账号被降权后，不能继续停在那个页面上。

        判据：afRenderUser（身份变化的唯一出口）重建导航之后，
        若当前页已不可见，必须切走。否则会出现「导航里没有了、
        但内容区还开着管理员页」——URL 与界面互相矛盾（第 24 轮那族）。
        """
        src = _read_index()
        m = re.search(r"function afRenderUser\(\)\{(.*?)\n\}", src, re.S)
        body = _code_only(m.group(1))
        assert "afCanSeePage(" in body, (
            "afRenderUser 只重建了导航，没有处理「当前页已不可见」—— "
            "降权后内容区还停着管理员页"
        )


class TestPageTemplates:
    """页面模板字符串本身是否完整（R244 的真缺陷：文件列表页从来没渲染出来过）。

    `registerPage('id',` + 反引号 + 模板 + 反引号 + `, init)` 是一段 JS 模板字符串。
    模板**内部**只要再出现一个反引号（连 HTML 注释里的都不例外），字符串就提前闭合，
    剩下的部分被当成减法：字符串减字符串 = `NaN`，于是 `registerPage` 收到的 html 就是 `NaN`，
    整页渲染成三个字符 `NaN`，点进去时控制台只说「Cannot set properties of null (setting 'textContent')」。

    守卫做法：每个模板从开头那个反引号起，**下一个反引号必须是结尾**（紧跟 `,init` 或 `);`）。
    """

    def test_file_name_cell_carries_a_type_icon(self):
        """参考站「我的素材」文件名格是 **24×24 的类型图标 + 文件名**（R241 实测那格有个 img）。

        我们此前只有文字。做法：按扩展名分七类自绘 SVG（pdf/word/excel/ppt/txt/img/zip），
        认不出的归「其他」——**但不能摆一个通用问号**糊过去，那样等于没给信息。
        """
        src = _read_index()
        assert "function fmIcon" in src, "没有取图标的助手"
        assert "FM_KINDS" in src, "没有扩展名分类表"
        assert ".fm-ico{width:24px;height:24px" in src, "图标不是实测的 24×24"
        assert "fmIcon(it.file_name)" in src, "文件名格没调用图标"
        for ext in ("pdf", "docx", "xlsx", "pptx", "txt", "png", "zip"):
            assert f"'{ext}'" in src, f"分类表里缺 {ext}"

    def test_upload_material_is_a_real_entry(self):
        """「上传文件」不能是装饰：可点、有文件选择、有芯片、随生成提交 material_ids。"""
        src = _read_index()
        assert 'id="ppUploadBtn" disabled' not in src, "上传按钮还是禁用的"
        assert 'id="ppFileInput"' in src, "没有文件选择控件"
        assert 'accept=".txt,.md,.markdown,.csv,.pdf,.docx,.xlsx,.pptx"' in src, \
            "accept 清单与后端不一致（R249 pdf/docx、R250 xlsx、R251 pptx）"
        assert "ppMatsRender" in src, "已上传素材没有渲染出口"
        assert "material_ids:ppMats.map(m=>m.id)" in src, "生成请求没带素材 id"

    def test_kb_picker_is_a_real_entry(self):
        """「选择知识库」不能是装饰：按钮可点、有选择器、选中的 id 随生成请求提交。"""
        src = _read_index()
        assert 'id="ppKbBtn" disabled' not in src, "按钮还是禁用的"
        assert "ppKbPick()" in src, "按钮没接选择器"
        assert "ppKbBadgeSync" in src, "选中数量没有单一出口（徽标）"
        assert "knowledge_base_ids:[...ppKbSel]" in src, "生成请求没带上所选知识库"

    def test_page_templates_are_not_cut_short(self):
        src = _read_index()
        bad = []
        for m in re.finditer(r"registerPage\('([^']+)',`", src):
            pid = m.group(1)
            start = m.end()
            end = src.find("`", start)
            assert end > 0, f"{pid} 的模板没有闭合"
            tail = src[end + 1:end + 40].lstrip()
            if not re.match(r"(,\s*(async\s+function|function|\w+)|[);])", tail):
                line = src.count("\n", 0, end) + 1
                bad.append(f"{pid}（第 {line} 行，闭合后紧跟：{tail[:24]!r}）")
        assert not bad, "这些页面的模板字符串被提前闭合了：" + "、".join(bad)


class TestMaterialsPage:
    """「我的素材」的行内控件（R241 照参考站单页单次取证 `/ui/aiwrite/myMaterials`）。

    参考站那张表第一格是**空表头的勾选列**（`el-table-column--selection`），行尾是
    `el-button--danger is-text` 的**纯图标按钮**（tooltip 提示「删除」）。我们此前两样都没有：
    勾选列漏了 → `mtToggle` / `mtSelAll` 成了没人调的死代码、批量删除永远弹不出来；
    行尾摆的是带「删除」二字的按钮。
    """

    def test_status_column_uses_the_backend_display_name(self):
        """状态列的文案只能来自后端 `status_text`：`pill()` 多收一个显示名参数，
        知识库与我的素材两处都传 `status_text`。此前两处都是 `pill(d.status)`，
        界面上直接印出 `completed`（参考站写「成功」）。"""
        src = _read_index()
        assert "function pill(status,text)" in src, "pill 没有接收显示名的入口"
        assert "esc(text||status)" in src, "pill 收了显示名却没用它，照旧印英文值"
        assert "pill(d.status||EMPTY, d.status_text)" in src, "知识库文档表没传 status_text"
        assert "pill(it.status||EMPTY, it.status_text)" in src, "我的素材表没传 status_text"

    def test_row_has_a_real_selection_column(self):
        src = _read_index()
        assert 'id="mtSelAllCb"' in src, "表头没有全选勾选框"
        assert 'onchange="mtSelAll(this.checked)"' in src, "表头勾选框没接 mtSelAll"
        assert 'onchange="mtToggle(${it.id},this.checked)"' in src, "行内勾选框没接 mtToggle"

    def test_select_all_only_touches_rendered_rows(self):
        """全选只作用于**筛选后**的行：只看见 3 行却把 30 行一起勾上，
        用户点「批量删除」会删掉自己根本没看见的东西。"""
        src = _read_index()
        m = re.search(r"window\.mtSelAll=on=>\{(.*?)\};", src, re.S)
        assert m, "找不到 mtSelAll 实现"
        body = m.group(1)
        assert "mtRows" in body, "全选没用当前渲染出来的行（mtRows）"
        assert "mtItems" not in body, "全选又回到对整个 mtItems 下手了"

    def test_row_delete_is_an_icon_button_like_the_reference(self):
        src = _read_index()
        assert "statusIcon('trash','currentColor')" in src, "行尾删除不是参考站那种图标按钮"
        assert 'title="删除"' in src, "图标按钮没有 tooltip 提示"


class TestPptListPage:
    """「PPT列表」的空态（R242 照参考站 `/ui/ppt/index` 同源量取）。

    参考站空态是**插图 + 文案**：`.empty-ppt-img` 120×120、下留 16；
    文案「暂无PPT数据」14px `rgb(96,98,102)`、下留 24；容器 `padding:60px 20px`、居中列排。

    反例（本轮改掉的写法）：只有 `<div class="empty">暂无PPT数据</div>` ——
    文案碰巧对了，图没有，尺寸全靠手感，下次谁也不知道该不该改。
    """

    def test_empty_state_uses_the_reference_illustration_and_metrics(self):
        from pathlib import Path

        src = _read_index()
        assert "/ui-assets/ppt-empty.png" in src, "空态没有用参考站那张插图"
        asset = Path(__file__).resolve().parents[1] / "templates" / "assets" / "ppt-empty.png"
        assert asset.is_file() and asset.stat().st_size > 1000, f"插图没落盘或太小：{asset}"
        assert 'class="empty-ppt"' in src, "空态容器不是 empty-ppt"
        assert ".empty-ppt img{width:120px;height:120px;margin:0 0 16px}" in src, \
            "插图尺寸不是实测的 120×120 / 下留 16"
        assert "padding:60px 20px" in src, "容器内边距不是实测的 60/20"
        assert "暂无PPT数据" in src, "文案不是参考站那句"


class TestWorkflowPalette:
    """编排页左侧节点面板（R243 照参考站 `/ui/application/{id}/workflow` 取证）。

    参考站条目是 `32px 图标 + 名称 + 一句灰色描述`，描述是**看得见的正文**（`.el-text--small`，
    单行省略）。反例（本轮改掉的写法）：条目里只有名称，描述塞进 `title`，不悬停就看不见 ——
    用户得把每个节点挨个悬停一遍才知道它是干什么的。
    """

    def test_item_renders_name_and_a_visible_description(self):
        src = _read_index()
        assert 'class="meta"' in src, "条目没有名称+描述的容器"
        assert re.search(r'<span class="nm">\$\{esc\(t\.name\)\}</span>', src), "名称没渲染"
        assert re.search(r'<span class="ds">\$\{esc\(t\.desc\|\|\'\'\)\}</span>', src), \
            "描述没渲染（或不是来自后端 node-types 的 desc）"

    def test_description_is_single_line_with_ellipsis(self):
        src = _read_index()
        assert ".wf-src .ds{" in src, "描述没有自己的样式"
        assert "text-overflow:ellipsis" in src, "长描述没有省略号，会把条目撑破"


class TestAnalysisFamilyPages:
    """第 50 轮：「文件分析」家族三个页面（业务管理 / 文件管理 / 文件列表）。

    这一组对着参考 UI 的「文件分析」导航组补齐。守卫钉的是三类
    **「看起来做了、其实没做」** 的写法：

    1. 三个页面必须**真的注册**，且都走 `/api/analysis/*` ——
       注册漏一个，导航点进去就是空白。
    2. 一键入知识库必须**真的回写关联**（调 `/link-kb`）——
       只 toast 一句「已提交」而界面永远显示「未入库」，用户会反复点。
    3. 列表选择状态不能被重渲染**静默抹掉**（第 22 轮那族缺陷：
       勾了 2 条、重渲染后变 0 条，再点批量删除只得到「请先勾选」）。
    """

    def test_three_pages_are_registered(self):
        src = _read_index()
        for pid in ("bizManage", "fileManage", "fileList"):
            assert f"registerPage('{pid}'" in src, f"「文件分析」的 {pid} 页面没注册"

    def test_nav_group_exists_with_distinct_icons(self):
        """三个入口的图标必须两两不同 —— 窄屏只显示图标时才能分开。"""
        src = _read_index()
        pairs = dict(_NAV_ICO.findall(src))
        icos = [pairs.get(p) for p in ("bizManage", "fileManage", "fileList")]
        assert all(icos), f"文件分析组有入口缺图标：{pairs}"
        assert len(set(icos)) == 3, f"文件分析组有两个入口共用图标：{icos}"

    def test_pages_use_the_analysis_api(self):
        """三个页面读的必须是 `/api/analysis/*`，不能是别的家族。"""
        src = _read_index()
        assert "/api/analysis/businesses" in src
        assert "/api/analysis/tag-categories" in src
        assert "/api/analysis/tags" in src
        assert "/api/analysis/files" in src

    def test_tag_tables_and_dialogs_carry_enabled_and_remark(self):
        """R237：参考站两张表都有「是否启用 / 备注」，两个弹窗都有「是 否」与「0 / 50」。

        反例（本轮改掉的写法）：表格那两列直接渲染成「—」，弹窗里干脆没有这两项。
        0019 补了列之后还留「—」，就是拿缺省值冒充真值。
        """
        src = _read_index()
        for name in ("tcEnabled", "tgEnabled"):
            assert f'name="{name}"' in src, f"弹窗缺「是否启用」radio：{name}"
        assert "bzDescCount" in src, "备注没有参考站那样的 0 / 50 计数"
        assert 'maxlength="50"' in src, "备注没按参考站的 50 字上限收"
        assert "${c.enabled?'是':'否'}" in src, "标签分类表的「是否启用」还是写死的"
        assert "${t.enabled?'是':'否'}" in src, "标签表的「是否启用」还是写死的"
        assert "t.description||EMPTY" in src, "标签表的「备注」还在写死「—」"

    def test_inbound_to_kb_writes_back_the_link(self):
        """入知识库必须调 `/link-kb` 真落关联。

        反例（本仓真实出现过的写法）：上传完只 `toast('已提交入库')`，
        关联一次都没写回 —— 列表里那份文件永远显示「未入库」，
        用户以为失败、反复点。
        """
        src = _read_index()
        assert "/link-kb" in src, (
            "没有调用关联接口 —— 入知识库只弹了个提示，关联没落库"
        )
        m = re.search(r"window\.flDoToKb=async id=>\{(.*?)\n\};", src, re.S)
        assert m, "找不到 flDoToKb 实现"
        body = m.group(1)
        assert "/link-kb" in body, "flDoToKb 没有写回关联"
        assert "document_id" in body, "flDoToKb 没有把上传返回的 document_id 关联上"

    def test_inbound_failure_is_a_real_failure_not_a_toast(self):
        """上传没返回 document_id 时必须报出来，不能当成成功。"""
        src = _read_index()
        m = re.search(r"window\.flDoToKb=async id=>\{(.*?)\n\};", src, re.S)
        body = m.group(1)
        assert re.search(r"if\(!docId\)", body), (
            "没有检查上传是否真的返回了 document_id —— "
            "拿不到 id 却继续走，等于把失败当成功"
        )

    def test_file_manage_selection_survives_rerender(self):
        """选择的真相在 `fmSel`（Set）里，渲染时回填 —— 不是只写在 checkbox 上。

        第 22 轮实测过那种写法：勾 2 条 → 重渲染 → 0 条，列表仍有 6 行，
        再点「批量删除」只得到「请先勾选条目」。
        """
        src = _read_index()
        assert "fmSel=new Set()" in src, "文件管理没有用 Set 存选择"
        m = re.search(r"function fmRender\(\)\{(.*?)\n\}", src, re.S)
        assert m, "找不到 fmRender"
        body = m.group(1)
        assert "fmSel.has(f.id)" in body, (
            "fmRender 没有按 fmSel 回填勾选状态 —— 重渲染会静默抹掉已选"
        )

    def test_kb_list_failure_is_not_rendered_as_empty(self):
        """取知识库列表失败 ≠ 一个库都没有。

        旧写法 `catch(e){}` 后继续按空列表弹「当前没有可用知识库」，
        用户会去建重复的库；真实故障被伪装成空状态。
        """
        src = _read_index()
        m = re.search(r"window\.flToKb=async id=>\{(.*?)\n\};", src, re.S)
        assert m, "找不到 flToKb 实现"
        body = m.group(1)
        assert "知识库列表加载失败" in body, "取库列表失败没有报出来"
        assert "catch(e){}" not in body, "取库列表失败被空 catch 吞掉"
        assert "return;" in body, "加载失败后没有中止，仍会弹出「没有知识库」"

    def test_register_keeps_picked_names_with_commas(self):
        """从本地选的文件按整行原名登记，文件名里的逗号不参与分隔。"""
        src = _read_index()
        m = re.search(r"window\.fmFromLocal=\(\)=>\{(.*?)\n\};", src, re.S)
        assert m, "找不到 fmFromLocal"
        assert "join('\\n')" in m.group(1), "选择文件后没按行回填 —— 逗号会拆错文件名"

        m = re.search(r"window\.fmRegister=async\(\)=>\{(.*?)\n\};", src, re.S)
        assert m, "找不到 fmRegister"
        body = m.group(1)
        assert "pickedNames.includes(s)" in body, (
            "没有先按整行匹配已选文件名 ——「a,b.pdf」会被逗号拆成两份"
        )
        assert "raw.split(',')" not in body, "仍在按逗号切整个输入框"

    def test_file_delete_copy_matches_soft_delete(self):
        """后端是软删除进回收站，界面不能说「不可恢复」。"""
        src = _read_index()
        for name in ("fmBatchDelete", "fmDelete", "flDelete"):
            m = re.search(rf"window\.{name}=async[^{{]*\{{(.*?)\n\}};", src, re.S)
            assert m, f"找不到 {name}"
            body = m.group(1)
            assert "回收站" in body, f"{name} 没说明可在回收站恢复"
            assert "不可恢复" not in body, f"{name} 把软删除说成「不可恢复」"

    def test_batch_move_can_unassign_business(self):
        """归档调整要能把文件移出业务（显式 null），不能只换业务。"""
        src = _read_index()
        assert '<option value="__none__">（不归业务）</option>' in src, "批量移动没有「不归业务」选项"
        m = re.search(r"window\.fmBatchMove=async\(\)=>\{(.*?)\n\};", src, re.S)
        assert m, "找不到 fmBatchMove"
        body = m.group(1)
        assert "__none__" in body and "null" in body, "批量移动无法把业务清空"

    def test_partial_upload_is_not_reported_as_total_failure(self):
        """上传成功、关联失败时，文档已经在库里 —— 不能报「入库失败」。"""
        src = _read_index()
        m = re.search(r"window\.flDoToKb=async id=>\{(.*?)\n\};", src, re.S)
        assert m, "找不到 flDoToKb"
        body = m.group(1)
        assert "let docId=null;" in body, "docId 只在 try 里声明，失败分支无法判断是否已上传"
        assert "文档已上传" in body and "未入库" in body, (
            "上传成功但关联失败被报成「入库失败」——文档已经在库里了"
        )
        assert "if(docId){" in body, "失败分支没有区分「上传前失败」和「关联失败」"

    def test_placeholder_notice_when_file_has_no_path(self):
        """只登记了名称/大小的文件，入库内容是占位说明 —— 必须先讲清楚。"""
        src = _read_index()
        m = re.search(r"window\.flToKb=async id=>\{(.*?)\n\};", src, re.S)
        assert m, "找不到 flToKb"
        body = m.group(1)
        assert "f.file_path" in body and "占位" in body, (
            "没有原文件路径时仍弹「送入知识库」而不说明内容只是占位"
        )

    def test_tag_filter_total_matches_the_page(self):
        """按标签筛时，`flLoad` 传的 tag_id 必须真的进查询串。"""
        src = _read_index()
        # 正则**不写死签名**：flLoad 从 () 改成 (append) 时，写死的正则会让
        # 这条守卫静默变成「找不到函数」（第 52 轮实测踩到）。
        m = re.search(r"async function flLoad\([^)]*\)\{(.*?)\n\}", src, re.S)
        assert m, "找不到 flLoad"
        body = m.group(1)
        assert "tag_id" in body, "文件列表没有把标签筛选传给后端"

    def test_tag_search_does_not_refetch_per_keystroke(self):
        """筛选框输入不应每敲一下就打一次后端（应本地过滤或防抖）。

        第 189 轮：参考站「业务管理」只有「标签分类管理 / 标签管理」两段，
        业务搜索框随「业务」段一起撤掉，判据的靶子换成标签管理段的
        「标签名称」框 —— 语义不变：敲字只过滤本地那份数据。
        """
        src = _read_index()
        m = re.search(r'id="tgKw"[^>]*oninput="([^"]+)"', src)
        assert m, "找不到标签名称搜索框"
        assert m.group(1) == "tgRender()", (
            "标签搜索每敲一下都重发请求 —— 应本地过滤"
        )
        body = re.search(r"window\.tgRender=\(\)=>\{(.*?)\n\};", src, re.S)
        assert body, "找不到 tgRender"
        assert "await get(" not in body.group(1), (
            "tgRender 里发了请求 —— 输入框应只过滤已经取回来的那份数据"
        )


class TestExportAndPageSizePreference:
    """第 52 轮：CSV 导出 + 每页条数偏好。

    对标依据：参考 UI 的表尾自带「10条/页」下拉。本项目原先把 limit 写死在
    各页调用里（`pagerReset(K,40)`）—— 用户改不了，等于替用户做决定。

    两条判据最容易写成假象，所以单独钉：
    ① **导出必须能真的在 Excel 里打开** —— 缺 BOM 就是一片乱码，
       缺转义就是错位的列（文件名带逗号是常态）；
    ② **导出的必须是屏幕上那一份** —— 重新拉一遍接口会让筛选条件与内容对不上。
    """

    def test_csv_helper_has_bom_and_escaping(self):
        src = _read_index()
        m = re.search(r"window\.afExportCsv=\(name,headers,rows\)=>\{(.*?)\n\};", src, re.S)
        assert m, "找不到 afExportCsv"
        body = m.group(1)
        assert "\\uFEFF" in body, "缺 BOM —— Excel 打开是乱码"
        assert re.search(r"replace\(/\"\/g\s*,\s*'\"\"'\)", body), (
            "缺引号翻倍 —— 字段里有引号就会把列切错"
        )
        assert re.search(r"/\[\"\\?,\\?n\\?r\]/", body) or '[",\\n\\r]' in body, (
            "缺「需要加引号」的判据 —— 含逗号/换行的字段会被切成多列"
        )
        assert "Blob(" in body and "a.download" in body, "没有落成文件（Blob + download）"

    def test_page_size_preference_is_read_and_written(self):
        src = _read_index()
        m = re.search(r"function pagerReset\(key,limit\)\{(.*?)\n\}", src, re.S)
        assert m, "找不到 pagerReset"
        assert "localStorage.getItem('af.page.'+key)" in m.group(1), (
            "pagerReset 不读偏好 —— 用户改了每页条数，刷新后又被写死值覆盖"
        )
        m2 = re.search(r"window\.afSetPageSize=\(key,n\)=>\{(.*?)\n\};", src, re.S)
        assert m2, "找不到 afSetPageSize"
        body = m2.group(1)
        assert "localStorage.setItem('af.page.'+key" in body, "偏好没写回 localStorage"
        assert "p.reload()" in body, "改了条数却不重载 —— 表里还是旧的条数"

    def test_pager_bar_offers_page_sizes(self):
        """「条/页」选择器是表尾共用的零件（第 76 轮起住在 pagerSizeSel 里）。"""
        src = _read_index()
        m = re.search(r"function pagerSizeSel\(key(?:,\s*sizes)?\)\{(.*?)\n\}", src, re.S)
        assert m, "找不到 pagerSizeSel —— 共用的「条/页」选择器被删了？"
        body = m.group(1)
        assert "条/页" in body, "表尾没有「条/页」选择器"
        assert "[20,40,60,100]" in body, "每页条数档位没了"
        assert "afSetPageSize(" in body, "选择器没接到 afSetPageSize"

    def test_every_pager_hands_over_a_reload(self):
        """用 pagerBar 的页面都要把「改条数后重载」交上去，否则选择器是死的。"""
        src = _read_index()
        calls = re.findall(r"pagerBar\((.*?)\);", src)
        calls = [c for c in calls if c and "function pagerBar" not in c]
        assert len(calls) >= 4, f"只找到 {len(calls)} 处 pagerBar 调用"
        missing = [c for c in calls if c.count(",") < 2]
        assert not missing, f"这些 pagerBar 调用没交 reload 回调：{missing}"

    def test_four_lists_can_export(self):
        """四个表格类列表都要有导出按钮与导出函数（且真的走共享助手）。"""
        src = _read_index()
        for fn, page in (("crExportCsv", "生成记录"), ("flExportCsv", "文件列表"),
                         ("auditExportCsv", "审计日志"), ("kbExportCsv", "知识库文档")):
            assert f'onclick="{fn}()"' in src, f"{page}没有导出按钮"
            m = re.search(rf"window\.{fn}=\(\)=>\{{(.*?)\n\}};", src, re.S)
            assert m, f"找不到 {fn}"
            body = m.group(1)
            assert "afExportCsv(" in body, f"{fn} 没走共享的 afExportCsv"
            # 「没有数据也导出一个空文件」是假象：必须报出来并中止
            assert re.search(r"if\(!rows\.length\)|if\(!crItems\.length\)|if\(!flItems\.length\)", body), (
                f"{fn} 没有空数据判据 —— 会导出一个空文件，用户以为导出成功了"
            )

    def test_audit_export_uses_what_is_on_screen(self):
        """审计导出必须用当前查询结果，不能重新拉一遍（筛选条件会变）。"""
        src = _read_index()
        m = re.search(r"window\.entAudit=async\(\)=>\{(.*?)\n\};", src, re.S)
        assert m, "找不到 entAudit"
        assert "__auditRows=list" in m.group(1), "审计结果没有缓存下来"
        m2 = re.search(r"window\.auditExportCsv=\(\)=>\{(.*?)\n\};", src, re.S)
        assert "__auditRows" in m2.group(1), (
            "导出时没用缓存 —— 导的可能是另一次查询的结果"
        )

    def test_file_list_has_real_pagination(self):
        """文件列表要真的按 offset 翻页并给出 total，条数偏好才有效。"""
        src = _read_index()
        m = re.search(r"async function flLoad\(append\)\{(.*?)\n\}", src, re.S)
        assert m, "找不到 flLoad"
        body = m.group(1)
        assert "offset:String(p.offset)" in body, "flLoad 忽略 offset —— 翻不了页"
        assert "p.total=" in body, "flLoad 没设 total —— 分页器算不出页数"


class TestTaskNotificationCenter:
    """第 53 轮：长任务完成通知。

    缺口是取证出来的：批量生成索引问题 / PPT 生成 / 模型评测 / 文档入库
    这四件事动辄几十秒到几分钟，用户早切走了 —— 只在**当前页**弹 toast
    等于没提醒。所以要有跨页面、跨刷新的通知列表。

    两条最容易写成假象的判据单独钉：
    ① **「跑完才通知」** —— 没有「上一次是不是在跑」这个前提，
       一进页面就会被历史任务的完成提示刷屏；
    ② **打开即已读** —— 否则角标永远挂着，用户学会无视它。
    """

    def test_notification_is_persisted_and_capped(self):
        src = _read_index()
        m = re.search(r"window\.afNotif=\(kind,title,body,pageId\)=>\{(.*?)\n\};", src, re.S)
        assert m, "找不到 afNotif"
        body = m.group(1)
        assert "read:false" in body, "新通知没有未读标记 —— 角标永远不显示"
        assert "AF_NOTIF_MAX" in body, "没有条数上限 —— localStorage 会无限膨胀"
        assert "afNotifSave()" in body, "没有落盘 —— 刷新后通知全丢"
        assert "afNotifBadge()" in body, "没有刷新角标"
        assert re.search(r"unshift\(", body), "最新通知应排在最前"

    def test_badge_reflects_unread_only(self):
        src = _read_index()
        m = re.search(r"window\.afNotifBadge=\(\)=>\{(.*?)\n\};", src, re.S)
        assert m, "找不到 afNotifBadge"
        body = m.group(1)
        assert "filter(x=>!x.read)" in body or "!x.read" in body, (
            "角标算的不是未读数 —— 已读的也会被计入"
        )
        assert "style.display" in body, "没有把 0 未读时的角标藏起来"

    def test_opening_marks_as_read(self):
        src = _read_index()
        m = re.search(r"window\.afNotifOpen=\(\)=>\{(.*?)\n\};", src, re.S)
        assert m, "找不到 afNotifOpen"
        body = m.group(1)
        assert "x.read=true" in body, "打开通知面板没有标记已读 —— 角标永远不消"
        assert "afNotifMarkAll()" in body and "afNotifClear()" in body, (
            "面板缺「全部已读」或「清空」入口"
        )

    def test_relative_time_is_human_readable(self):
        """时间必须说人话：「3 分钟前」比时间戳有用（§8 F3）。"""
        src = _read_index()
        m = re.search(r"window\.afRelTime=ts=>\{(.*?)\n\};", src, re.S)
        assert m, "找不到 afRelTime"
        body = m.group(1)
        for token in ("刚刚", "分钟前", "小时前"):
            assert token in body, f"相对时间缺「{token}」档"

    def test_bell_entry_and_boot_refresh(self):
        src = _read_index()
        assert 'id="afNotifBtn"' in src and 'id="afNotifBadge"' in src, (
            "没有通知入口或角标元素"
        )
        assert "afNotifBadge()" in src, "启动时没有刷新角标"
        # 入口必须在**常驻外壳**里（不能是页面内的按钮——通知的价值就是「你在别处也能看到」）。
        # 第 227 轮：顶栏收成「☰ + 面包屑」，通知搬进侧栏左下角的账号菜单（#afUserDrop），
        # 位置照参考站；判据跟着从「在 .topbar 内」改成「在账号菜单内」。
        menu = src[src.index('id="afUserDrop"') : src.index('id="sfUser"')]
        assert 'id="afNotifBtn"' in menu, "通知入口不在常驻的账号菜单里"

    def test_four_long_tasks_notify(self):
        """四处长任务都要在结束时留一条通知。

        判据要落在**结束那条通知本身**上，而不是「函数体里出现过 afNotif(」——
        后者会被 catch 分支（「…中断」）满足，于是把 `afNotif(...)` 换成
        `void((...))`（通知被悄悄摘掉）也照样判绿。
        """
        src = _read_index()
        checks = [
            (
                "索引问题批量生成",
                r"window\.iqBatchPoll=async\(\)=>\{(.*?)\n\};",
                "afNotif((d.errors||[]).length?'warn':'ok','索引问题批量生成完成'",
            ),
            ("PPT 生成", r"window\.ppGenerate=async\(\)=>\{(.*?)\n\};",
             "afNotif('ok','PPT 生成完成'"),
            # 第 201 轮：通知挂在「刷结果区」上（meView），不再挂在任务列表上
            ("模型评测", r"window\.meView=async id=>\{(.*?)\n\};",
             "afNotif(t.status==='failed'?'err':'ok',"),
            ("文档入库", r"window\.kbLoadDocs=async opts=>\{(.*?)\n\};",
             "afNotif(d.status==='failed'?'err':'ok',"),
        ]
        for name, pat, needle in checks:
            m = re.search(pat, src, re.S)
            assert m, f"找不到「{name}」的实现（守卫要跟着改）"
            assert needle in m.group(1), f"「{name}」结束时没有留通知"

    def test_only_transitions_notify(self):
        """只有「上一次在跑、这一次结束」才通知 —— 否则进页面就刷屏。"""
        src = _read_index()
        # 第 201 轮：结果区改成「刷新任务详情」，通知的判据跟着挪到 meView 里。
        m = re.search(r"window\.meView=async id=>\{(.*?)\n\};", src, re.S)
        assert m, "找不到 meView（通知应该挂在它身上）"
        body = m.group(1)
        # 判据要落在**真实表达式**上：只查「有 wasRunning 这个词」会放过
        # `wasRunning=true`（恒真 = 每次都通知 = 历史任务一次性刷屏）。
        assert re.search(
            r"wasRunning=prev&&\(prev\.status==='running'\|\|prev\.status==='pending'\)",
            body,
        ), (
            "模型评测没有「上一次在跑」判据 —— 历史任务会一次性刷屏"
        )
        m2 = re.search(r"window\.kbLoadDocs=async opts=>\{(.*?)\n\};", src, re.S)
        assert "wasBusy" in m2.group(1), "文档入库没有「上一次状态」判据"

    def test_narrow_screen_keeps_the_entry_reachable(self):
        """待办 / 通知必须在**任何宽度**都点得到 —— 否则就是「有功能无入口」。

        第 53 轮的口径是「≤680px 从顶栏收起，收进账号菜单」；第 227 轮顶栏收成
        「☰ + 面包屑」之后，这两个入口在**所有宽度**上都只有账号菜单这一条路，
        所以判据从「媒体查询有没有收起」改成「菜单里有没有出口、菜单能不能打开」。
        """
        src = _read_index()
        menu = src[src.index('id="afUserDrop"') : src.index('id="sfUser"')]
        assert "afTodoOpen()" in menu, "账号菜单里没有待办入口"
        assert "afNotifOpen()" in menu, "账号菜单里没有通知入口"
        assert "afUserDropToggle()" in src, (
            "左下角用户按钮没有接上这个菜单 —— 有菜单但没有入口打开它"
        )
        assert re.search(r'id="sfUser"[^>]*onclick="afUserMenu\(\)"', src), (
            "打开菜单的不是左下角那颗用户按钮"
        )


class TestFilterMemoryAndMoreExports:
    """第 54 轮：筛选条件记忆（§8 E4）+ 导出覆盖到用户与索引问题。

    两条最容易写成假象的判据：
    ① **回填必须在取数之前** —— 先取数再回填，第一次拉的是「无筛选」的全量，
       界面随后才显示筛选值，用户看到的是「筛选了但结果没筛」；
    ② **动态生成的选项不能靠回填 DOM** —— 分类下拉的 <option> 是取数后才有，
       页面刚进来时读 DOM 读不到，状态必须存在数据里（§5.4）。
    """

    def test_filter_helpers_are_defensive(self):
        src = _read_index()
        for fn in ("afFilterSave", "afFilterRestore", "afFilterClear"):
            assert f"window.{fn}=" in src, f"缺少 {fn}"
        m = re.search(r"window\.afFilterRestore=\(key,pairs\)=>\{(.*?)\n\};", src, re.S)
        body = m.group(1)
        assert "try{" in body and "catch" in body, (
            "afFilterRestore 没有兜异常 —— 存坏的 JSON 会让整个页面初始化崩掉"
        )
        assert "s[id]!=null" in body, (
            "回填没判空值 —— 会把控件清成 undefined"
        )

    def test_restore_happens_before_the_fetch(self):
        """回填必须在取数之前（否则第一次拉的是无筛选的全量）。"""
        src = _read_index()
        m = re.search(r"async function flLoadAll\(\)\{(.*?)\n\}", src, re.S)
        assert m, "找不到 flLoadAll"
        body = m.group(1)
        assert "afFilterRestore(" in body, "文件列表没有回填筛选"
        assert "await flLoad()" in body, "文件列表没有取数"
        assert body.index("afFilterRestore(") < body.index("await flLoad()"), (
            "回填在取数之后 —— 第一次拉的是无筛选的全量，用户看到「筛了但没筛」"
        )

    def test_filter_pairs_have_one_source(self):
        """存取两处必须引用同一份清单，否则迟早分叉。"""
        src = _read_index()
        assert "const FL_FILTERS=" in src, "没有统一的筛选清单常量"
        assert src.count("afFilterSave('fl',FL_FILTERS)") >= 1
        assert src.count("afFilterRestore('fl',FL_FILTERS)") >= 1

    def test_kb_docs_filter_is_data_backed(self):
        src = _read_index()
        assert "localStorage.getItem('af.filter.kbDocs')" in src, (
            "知识库文档筛选没有从存储初始化"
        )
        m = re.search(r"window\.kbDocFilterSet=\(\)=>\{(.*?)\n\};", src, re.S)
        assert "afFilterSave('kbDocs'" in m.group(1), "设置筛选时没有落盘"

    def test_dynamic_options_filter_lives_in_data_not_dom(self):
        """分类下拉的选项是取数后动态生成的 —— 筛选值必须存在数据里。"""
        src = _read_index()
        assert "window.__crCat=" in src, "分类筛选没有数据态（只存 DOM 会静默失败）"
        m = re.search(r"window\.crCatSet=v=>\{(.*?)\n\};", src, re.S)
        assert m, "找不到 crCatSet"
        assert "localStorage.setItem('af.filter.crCat'" in m.group(1), (
            "改分类筛选时没有落盘"
        )
        # crLoad 必须从数据态读，而不是从 <select> 读
        m2 = re.search(r"async function crLoad\([^)]*\)\{(.*?)\n\}", src, re.S)
        assert "const cat=window.__crCat" in m2.group(1), (
            "crLoad 仍从 <select> 读分类 —— 选项还没生成时读到的是空"
        )

    def test_two_more_lists_can_export(self):
        src = _read_index()
        for fn, page in (("usExportCsv", "用户列表"), ("iqExportCsv", "索引问题")):
            assert f'onclick="{fn}()"' in src, f"{page}没有导出按钮"
            m = re.search(rf"window\.{fn}=\(\)=>\{{(.*?)\n\}};", src, re.S)
            assert m, f"找不到 {fn}"
            body = m.group(1)
            assert "afExportCsv(" in body, f"{fn} 没走共享助手"
            assert re.search(r"if\(!rows\.length\)", body), (
                f"{fn} 没有空数据判据 —— 会导出一个空文件"
            )

    def test_partial_export_says_so(self):
        """只导当前页时标题必须写清 —— 不写就是「导出了全库」的假象。"""
        src = _read_index()
        m = re.search(r"window\.iqExportCsv=\(\)=>\{(.*?)\n\};", src, re.S)
        assert m, "找不到 iqExportCsv"
        body = m.group(1)
        assert "当前页" in body, (
            "iqCache 只缓存当前页，导出标题却没写「当前页」—— 用户会以为导了全库"
        )

    def test_user_list_filter_reports_both_counts(self):
        """筛选后要同时给出「总数」与「符合条件数」，只给一个分不清是筛没了还是没有。"""
        src = _read_index()
        m = re.search(r"function usRender\(\)\{(.*?)\n\}", src, re.S)
        assert m, "找不到 usRender"
        body = m.group(1)
        assert "符合条件" in body, "筛选后没有报出符合条件的条数"


class TestWorkbenchPage:
    """第 55 轮：工作台（首页概览）。

    为什么要有这一页：登录进来第一眼该看到「库里有什么、有什么等着我处理、
    系统正不正常」，而不是一个空输入框。

    三条最容易写成假象的判据：
    ① **「读不出来」与「就是 0」必须分开显示** —— 概览卡片上写 0 比不写更糟：
       它给的是一个看起来正常的数字（§5.1）；
    ② **一项接口挂了不该把整块概览变成错误框** —— 逐项兜底；
    ③ **每张卡片都要有失败态** —— 与表格三态同一条规矩（第 51 轮）。
    """

    def test_page_registered_and_reachable(self):
        """第 179 轮：导航照参考站只留 8 个一级项，工作台撤出导航 ——
        但页面必须**仍然注册**，并且在 OFFNAV_META 里有身份（顶栏不能显示裸 id）。"""
        src = _read_index()
        assert "registerPage('home'," in src, "工作台页面没注册"
        assert "home:{name:'工作台'}" in src, "工作台撤出导航后没有在 OFFNAV_META 里登记身份"

    def test_home_is_the_landing_page_with_a_fallback(self):
        """首屏落点从 ``boot`` 移到了 ``afStartApp``（第 126 轮：登录页要先于应用渲染）。"""
        src = _read_index()
        m = re.search(r"function afStartApp\(\)\{(.*?)\n\}", src, re.S)
        assert m, "找不到 afStartApp"
        body = m.group(1)
        assert "pages['home']?'home'" in body, "首屏没有优先落到工作台"
        assert "pages['chat']?'chat'" in body, (
            "去掉对话页的兜底 —— 工作台注册失败时会掉到「第一个可用页面」，不可预期"
        )

    def test_unreadable_is_not_zero(self):
        """概览卡片必须把「读不出来」与「就是 0」分开（§5.1）。"""
        src = _read_index()
        m = re.search(r"function hmRenderStats\(stats,err\)\{(.*?)\n\}", src, re.S)
        assert m, "找不到 hmRenderStats"
        body = m.group(1)
        assert "读不出来" in body, "读不出来时没有明确文案 —— 会被当成 0"
        assert "stats[key]==null" in body, "没有区分 null 与 0 的判据"
        # 取数侧：失败的项要返回 null，而不是 0
        m2 = re.search(r"window\.hmLoad=async\(\)=>\{(.*?)\n\};", src, re.S)
        assert "if(!r.ok)return null" in m2.group(1), (
            "取数失败返回的不是 null —— 卡片上会显示 0"
        )

    def test_one_failed_api_does_not_blank_the_whole_overview(self):
        src = _read_index()
        m = re.search(r"window\.hmLoad=async\(\)=>\{(.*?)\n\};", src, re.S)
        body = m.group(1)
        assert "p.then(v=>({ok:true,v}),e=>({ok:false,e}))" in body, (
            "概览四项没有逐项兜底 —— 一个接口挂掉整块概览会变错误框"
        )

    def test_every_card_has_a_failure_state(self):
        src = _read_index()
        for region, fn in (("hmStats", "hmRenderStats"), ("hmStatus", "hmLoad"),
                           ("hmTodo", "hmLoad"), ("hmNotifs", "hmRenderNotifs")):
            assert f'id="{region}"' in src, f"缺少卡片区域 {region}"
        m = re.search(r"window\.hmLoad=async\(\)=>\{(.*?)\n\};", src, re.S)
        body = m.group(1)
        assert body.count("errBox(") >= 2, "状态卡 / 待办卡没有失败态"
        assert "hmRenderStats(null,e)" in body or "hmRenderStats(null" in body, (
            "概览卡没有失败态渲染"
        )

    def test_each_stat_card_links_into_its_page(self):
        """概览卡片要能点进去 —— 只显示数字而不给入口是死路（§8 D1/D2）。"""
        src = _read_index()
        m = re.search(r"function hmRenderStats\(stats,err\)\{(.*?)\n\}", src, re.S)
        body = m.group(1)
        assert "showPage(" in body, "概览卡片不能点进去"
        for page in ("kb", "conversations", "contentHistory", "indexQuestions"):
            assert f"'{page}'" in body, f"概览缺少指向 {page} 的入口"

    def test_notifications_are_surfaced_on_the_workbench(self):
        """工作台要复用通知中心的数据，而不是另存一份。"""
        src = _read_index()
        m = re.search(r"function hmRenderNotifs\(\)\{(.*?)\n\}", src, re.S)
        assert m, "找不到 hmRenderNotifs"
        body = m.group(1)
        assert "window.__notifs" in body, (
            "工作台另起了一份通知数据 —— 两处会分叉（通知中心那份才是权威）"
        )
        assert "afRelTime(" in body, "没有相对时间"

    def test_quick_entries_are_wired(self):
        src = _read_index()
        for page in ("chat", "kb", "content", "ppt", "indexQuestions", "modelEval", "fileList"):
            assert f"showPage('{page}')" in src, f"快捷入口缺少 {page}"


    def test_recent_activity_card_exists(self):
        """工作台的 crumb 写着「最近活动」——**写了就得有**（第 61 轮）。

        第 55 轮把工作台的 crumb 写成「概览 · 待办 · 最近活动 · 快捷入口」，
        但那张卡片当时没做。**自己的声明也要能对上**：
        用户点进来看不到「最近活动」，会以为是加载失败。
        """
        src = _read_index()
        # 第 179 轮：工作台撤出导航，crumb 不再由 NAV 提供；
        # 这一条改成判「页面还在、身份还在」——导航重排不等于把页面删了。
        assert "registerPage('home'," in src, "工作台页面被删了"
        assert "home:{name:'工作台'}" in src, "工作台没有身份（顶栏会显示裸 id）"
        for word in ("最近活动", "待办"):
            assert word in src, f"工作台里少了「{word}」"
        assert 'id="hmRecent"' in src, "crumb 声明了「最近活动」却没有对应卡片"
        assert "window.hmLoadRecent=" in src, "没有最近活动的加载函数"

    def test_recent_activity_is_tolerant_and_honest(self):
        """逐类兜底 + 读不出来的类别要明说。"""
        src = _read_index()
        m = re.search(r"window\.hmLoadRecent=async\(\)=>\{(.*?)\n\};", src, re.S)
        assert m, "找不到 hmLoadRecent"
        body = m.group(1)
        # 三个请求**每一个**都要带逐项兜底（一类挂掉不许拖垮整块）。
        # 只查「出现过一次 e=>({ok:false,e})」会被另两条请求满足，
        # 于是把其中一条的兜底摘掉（那一类失败即整块空）也照样判绿。
        assert body.count("e=>({ok:false,e})") >= 3, (
            "三类活动没有逐类兜底（一类挂掉整块空）"
        )
        # 判据要落在**面向用户的那句话**上：只查「有『没读出来』四个字」
        # 会被源码注释（`// null = 这一类没读出来`）满足。
        assert "类活动没读出来" in body, (
            "读不出来的类别没有明说 —— 用户会以为「最近就没动过会话」"
        )
        # 空态与失败态都要有
        assert "emptyBox(" in body and "errBox(" in body, "缺空态或失败态"
        assert "afRelTime(" in body, "没有相对时间"

    def test_recent_activity_reuses_existing_endpoints(self):
        """三类活动复用已有列表接口 —— 不另造聚合接口（多一处口径就多一处分叉）。"""
        src = _read_index()
        m = re.search(r"window\.hmLoadRecent=async\(\)=>\{(.*?)\n\};", src, re.S)
        body = m.group(1)
        for ep in ("/api/knowledge-base/documents", "/api/conversations", "/api/content/records"):
            assert ep in body, f"最近活动没有取 {ep}"


class TestLoadingAndEmptyStates:
    """第 96 轮 D1/D2/D3：加载骨架屏、无障碍语义、空态下一步动作。

    三条判据各自的「假绿」写法：
    ① 只说「有 skeleton 这个词」—— 把骨架塞进注释也过；这里抽函数体断言；
    ② 加载态仍复用 `.empty` —— 视觉上「还在来」与「真的没有」同形，
       用户无法判断该等还是该动手；
    ③ 空态只改文案不给动作 —— 一片空白等于死路，必须给出下一步。
    """

    def test_loading_is_skeleton_with_live_region(self):
        src = _read_index()
        m = re.search(r"const loading=\(t,rows=3\)=>`(.*?)`;", src, re.S)
        assert m, "loading() 的结构变了（守卫要跟着改）"
        body = m.group(1)
        assert "sk-list" in body and "sk-row" in body, "加载态不是骨架屏"
        assert 'role="status"' in body and "aria-live" in body, (
            "加载态没有 role=status/aria-live —— 读屏用户不知道页面在加载"
        )
        assert 'class="empty"' not in body, (
            "加载态复用了空态容器 —— 「还在来」和「真的没有」变成同一个样子"
        )

    def test_loading_row_fills_every_column(self):
        src = _read_index()
        m = re.search(r"const loadingRow=\(cols=4,t\)=>\{(.*?)\n\};", src, re.S)
        assert m, "loadingRow() 的结构变了（守卫要跟着改）"
        body = m.group(1)
        assert "Array.from({length:cols}" in body, (
            "表格骨架没有按列数铺 —— 与真实表体不同形，数据到达时整表重排"
        )
        assert "Array.from({length:3}" in body, "骨架行数不是 3（首屏占位太少会跳变）"
        assert 'class="empty"' not in body, "表格加载态又退回了 .empty"

    def test_empty_box_has_icon_hint_and_action(self):
        src = _read_index()
        m = re.search(r"window\.emptyBox=\(msg,hint,btnText,btnJs\)=>\{(.*?)\n\};", src, re.S)
        assert m, "emptyBox 的结构变了（守卫要跟着改）"
        body = m.group(1)
        for token in ("af-empty", "ae-ico", "ae-t", "ae-d", 'role="status"'):
            assert token in body, f"空态缺统一结构「{token}」"
        assert "btnText?`<button" in body, "有动作时没有渲染按钮（下一步成了空话）"

    def test_error_states_use_alert_role(self):
        src = _read_index()
        assert 'class="empty" role="alert"' in src, (
            "加载失败不是 role=alert —— 读屏要等焦点移进来才知道失败了"
        )
        assert 'role="status">需要管理员权限' in src, (
            "403 被当成错误播报 —— 它是「这个身份不该看到」，不是失败"
        )

    def test_page_error_moves_focus_into_action(self):
        src = _read_index()
        assert "afFocusAction('#'+AF_PAGE_ERROR_ID)" in src, (
            "错误页没有把焦点送到「回到首页」—— 键盘用户要自己 Tab 找出口"
        )

    @pytest.mark.parametrize("word", [
        "还没有通知", "没有待处理事项", "暂无历史会话", "知识库目录为空", "暂无模板",
    ])
    def test_key_empty_states_offer_next_step(self, word):
        src = _read_index()
        assert f'<div class="empty">{word}' not in src, (
            f"「{word}」还是裸文本空态 —— 只说了「没有」，没说下一步做什么"
        )
        assert f"emptyBox('{word}'" in src, (
            f"「{word}」没接 emptyBox（图标 + 说明 + 动作）"
        )


class TestExperimentAndVersionEntries:
    """第 96 轮 F7/F8：前端必须有「实验对比」与「版本历史」入口。

    后端能力做得再好，页面上没有入口就等于没做——这是本清单反复出现的
    「能力在库里，用户在页面上找不到」那类差距。
    """

    def test_evaluation_page_has_experiment_compare(self):
        src = _read_index()
        for token in ("evCreateExperiment", "evCompare", "evSynthesize",
                      "/api/evaluation/experiments", "/api/evaluation/datasets/synthesize"):
            assert token in src, f"评测页缺实验对比入口：{token}"

    def test_workflow_page_has_version_history(self):
        src = _read_index()
        for token in ("wfHistoryOpen", "wfRollback", "/versions",
                      "/rollback"):
            assert token in src, f"工作流页缺版本历史入口：{token}"
        assert 'onclick="wfHistoryOpen()"' in src, "工具栏上没有「历史」按钮"


class TestTrashPage:
    """回收站页（第 56 轮）。

    页面的两条判据：
    ① **恢复有副作用要说出来** —— 原归属业务已不存在时归入未分组，
       静默改数据比报错更糟；
    ② **破坏性操作必须二次确认** —— 彻底删除 / 清空都不可逆。
    """

    def test_page_registered_and_admin_only(self):
        src = _read_index()
        assert "registerPage('trash'," in src, "回收站页面没注册"
        # 第 179 轮：回收站随导航重排撤出导航（参考站没有这一项），身份与管理员门槛不变
        assert "trash:{name:'回收站',admin:true}" in src, "回收站撤出导航后没有在 OFFNAV_META 里登记身份"
        # 图标表里没有就会静默渲染成空（第 19 轮教训）
        assert re.search(r"\n  trash:'<path", src), "ICONS 表里没有 trash 图标"

    def test_restore_reports_side_effects(self):
        src = _read_index()
        m = re.search(r"window\.trRestore=async\(kind,id\)=>\{(.*?)\n\};", src, re.S)
        assert m, "找不到 trRestore"
        body = m.group(1)
        assert "d.note" in body, "恢复时没有读后端返回的副作用说明（note）"
        assert "afNotif(" in body, "有副作用的恢复没有留下通知（用户划过就看不到了）"

    def test_destructive_actions_ask_first(self):
        src = _read_index()
        for fn in ("trPurge", "trEmpty"):
            # 正则**不写死参数表**（第 52 轮的教训：写死签名后改签名会静默变成「找不到」）
            m = re.search(rf"window\.{fn}=async\([^)]*\)=>\{{(.*?)\n\}};", src, re.S)
            assert m, f"找不到 {fn}"
            assert "confirmAsync(" in m.group(1), f"{fn} 没有二次确认 —— 不可逆操作不该一键完成"

    def test_tabs_come_from_one_source_and_survive_rerender(self):
        """页签状态存在数据里（trKind），不是只存在 DOM 上（§5.4）。"""
        src = _read_index()
        assert "let trKind=''" in src, "页签状态没有数据态"
        m = re.search(r"window\.trSetKind=k=>\{(.*?)\n\};", src, re.S)
        assert m and "trashLoad()" in m.group(1), "切换页签没有重新取数"
        # 取数要用 trKind，而不是读 DOM
        m2 = re.search(r"async function trashLoad\(\)\{(.*?)\n\}", src, re.S)
        assert "trKind" in m2.group(1), "trLoad 没按数据态过滤"

    def test_retention_policy_is_shown_from_the_api_not_hardcoded(self):
        """保留策略随接口走 —— 写死一个数字，配置改了界面还在撒谎。"""
        src = _read_index()
        m = re.search(r"async function trashLoad\(\)\{(.*?)\n\}", src, re.S)
        assert m, "找不到 trLoad"
        body = m.group(1)
        assert "retention_days" in body, "前端没有读接口的保留策略"
        assert re.search(r"自动清理", body), "没有向用户解释清理机制"
        # 永久保留（<=0）时文案必须不同 —— 「N 天后自动清理」对 0 天是谎话
        assert "永久保留" in body, "没有区分「永久保留」的文案"

    def test_cleanup_is_wired_and_reports_skip(self):
        src = _read_index()
        assert 'onclick="trCleanup()"' in src, "缺「清理过期项」入口"
        m = re.search(r"window\.trCleanup=async\(\)=>\{(.*?)\n\};", src, re.S)
        assert m, "找不到 trCleanup"
        body = m.group(1)
        assert "/api/trash/cleanup" in body, "没接到清理接口"
        assert "skipped" in body, "永久保留时的跳过没有如实反馈（会被读成「清理了 0 条」）"

    def test_batch_operations_are_safe_and_honest(self):
        """批量操作（第 58 轮）的三条判据：

        ① 勾选状态存数据里，重渲染后回填（§5.4）；
        ② 跨类别（「全部」页签）不许批量 —— 成功/失败混在一个计数里说不清；
        ③ 失败必须**逐条列出** —— 只报「N 成功 M 失败」，失败的条目就消失了。
        """
        src = _read_index()
        assert "const trSel=new Set();" in src, "勾选状态没有数据态"
        m = re.search(r"async function trashLoad\(\)\{(.*?)\n\}", src, re.S)
        assert m, "找不到 trLoad"
        body = m.group(1)
        assert "trSel.has(x.id)?'checked':''" in body, "重渲染后没有回填勾选"
        assert "alive.has(id)" in body, "已消失的条目没有从勾选集里剔除 —— 死勾选会带来假操作"
        m2 = re.search(r"window\.trBatch=async action=>\{(.*?)\n\};", src, re.S)
        assert m2, "找不到 trBatch"
        b = m2.group(1)
        assert "confirmAsync(" in b, "批量彻底删除没有二次确认"
        assert "请先切到具体类别" in b, "「全部」页签下没有拦住批量操作"
        assert re.search(r"failed\.map", b), "失败没有逐条列出（用户不知道哪几条没成）"
        assert "afNotif(" in b, "部分失败没有留下通知（toast 一闪就没了）"

    def test_page_has_all_three_states(self):
        src = _read_index()
        m = re.search(r"async function trashLoad\(\)\{(.*?)\n\}", src, re.S)
        body = m.group(1)
        assert "loadingRow(" in body, "缺加载态"
        assert "emptyBox(" in body, "缺空态（空回收站要有引导文案）"
        assert "errBox(" in body, "缺失败态"


class TestHelpCenterPage:
    """帮助中心页（第 60 轮）。

    两条判据：
    ① **快捷键只有一份清单** —— 弹窗与帮助页都从 `AF_SHORTCUTS` 渲染；
       抄两份迟早分叉，而用户最信的就是「帮助里写的」；
    ② **读不出来的数字不许显示成 0** —— 0 会被读成「一个都没有」（§5.1）。
    """

    def test_page_registered_and_reachable_by_everyone(self):
        src = _read_index()
        assert "registerPage('help'," in src, "帮助页没注册"
        # 第 179 轮：帮助页随导航重排撤出导航（参考站没有这一项），身份改由 OFFNAV_META 提供
        assert "help:{name:'帮助中心'}" in src, "帮助页撤出导航后没有在 OFFNAV_META 里登记身份"
        assert re.search(r"\n  help:'<circle", src), "ICONS 表里没有 help 图标"

    def test_shortcuts_have_exactly_one_source(self):
        """清单只许定义一次，弹窗与帮助页都从它渲染。"""
        src = _read_index()
        assert src.count("const AF_SHORTCUTS=[") == 1, "AF_SHORTCUTS 定义数不是 1"
        m = re.search(r"window\.afShortcutHelp=\(\)=>\{(.*?)\n\};", src, re.S)
        assert m, "找不到 afShortcutHelp"
        body = m.group(1)
        assert "AF_SHORTCUTS.map(" in body, (
            "快捷键弹窗又自己写了一份清单 —— 两份迟早分叉"
        )
        # 弹窗里不该再出现硬编码的按键字面量
        assert "Ctrl / Cmd + K" not in body, "弹窗里还有硬编码的按键"

    def test_help_page_renders_the_same_list(self):
        src = _read_index()
        m = re.search(r"async function hpLoad\(\)\{(.*?)\n\}", src, re.S)
        assert m, "找不到 hpLoad"
        body = m.group(1)
        assert "AF_SHORTCUTS.map(" in body, "帮助页没有复用同一份快捷键清单"

    def test_unreadable_numbers_are_not_shown_as_zero(self):
        src = _read_index()
        m = re.search(r"async function hpLoad\(\)\{(.*?)\n\}", src, re.S)
        body = m.group(1)
        # 判据要落在**真实表达式**上：只查「有『读不出来』四个字」会被源码注释
        # （`// 读不出来的项显示「—」而不是 0`）满足 —— 于是把判据换成
        # `String(v||0)`（读不出来显示 0）也照样判绿。
        assert "v==null||v<0" in body, (
            "规模数字读不出来时会显示 0 —— 会被读成「一个都没有」（§5.1）"
        )
        assert "errBox(" in body, "帮助页没有失败态"

    def test_help_page_does_not_redeclare_the_capability_list(self):
        """帮助页的能力/规模必须来自接口，不写死。"""
        src = _read_index()
        m = re.search(r"async function hpLoad\(\)\{(.*?)\n\}", src, re.S)
        body = m.group(1)
        assert "/api/help/about" in body, "帮助页没有取「关于」接口"
        assert "/api/kb/status" in body, "支持格式没有复用已有接口（会分叉）"


class TestConversationListTellsTheTruth:
    """会话列表的「静默截断」（第 63 轮）。

    `GET /api/conversations` 的 `limit` 上限是 100，而前端硬编码 `limit=100`
    **且从不看总数** —— 会话超过 100 条时页面只显示前 100 条，
    用户以为「就这么多」。这是第 7~9 轮那批「静默截断」缺陷的同一个形状。

    修法：接口附加 `meta.total`（`data` 仍是列表，不打断已有消费端），
    前端如实说「共 N 条 · 只列出前 M 条」。
    """

    def test_api_exposes_meta_without_breaking_data_shape(self):
        """接口形状：`data` 仍是列表，`meta` 是**附加**字段。

        （真实调用在 `tests/test_api.py::TestConversationListMeta` 里跑，
        这里只钉住「不许改成五件套」这个决定 —— 改了会同时打断所有消费端。）
        """
        import io
        from pathlib import Path

        src = io.open(
            Path(__file__).parent.parent / "app" / "api" / "conversation_api.py",
            encoding="utf-8",
        ).read()
        assert '"data": conversations,' in src, "data 不再是列表 —— 会打断已有消费端"
        assert '"meta": {' in src, "没有附加 meta"
        for k in ("total", "limit", "offset", "returned", "has_more"):
            assert f'"{k}":' in src, f"meta 缺 {k}"

    def test_meta_total_is_none_not_zero_when_unreadable(self):
        """总数读不出来要给 None，不给 0（0 会被读成「一条都没有」）。"""
        import io
        from pathlib import Path

        src = io.open(
            Path(__file__).parent.parent / "app" / "api" / "conversation_api.py",
            encoding="utf-8",
        ).read()
        assert "total = None" in src, "总数读取失败时没有退回 None"
        assert "统计对话总数失败，meta.total 留空" in src, "失败时没有留痕"

    def test_frontend_reports_truncation(self):
        src = _read_index()
        m = re.search(r"window\.convLoad=async\(\)=>\{(.*?)\n\};", src, re.S)
        assert m, "找不到 convLoad"
        body = m.group(1)
        assert "meta" in body, "前端没有读 meta"
        assert "只列出前" in body, "截断时没有如实说明（用户以为就这么多）"
        assert "总数读取失败" in body, "总数读不出来时没有明说"

    def test_frontend_has_three_states(self):
        src = _read_index()
        m = re.search(r"window\.convLoad=async\(\)=>\{(.*?)\n\};", src, re.S)
        body = m.group(1)
        assert "loadingRow(" in body, "缺加载态"
        assert "emptyBox(" in body, "缺空态"
        assert "errBox(" in body, "缺失败态"
        assert "会话列表加载失败" in body, "失败时没有清掉旧计数（会留下上一次的数字）"

    def test_export_uses_the_rendered_rows(self):
        src = _read_index()
        assert 'onclick="convExportCsv()"' in src, "没有导出入口"
        m = re.search(r"window\.convExportCsv=\(\)=>\{(.*?)\n\};", src, re.S)
        assert m, "找不到 convExportCsv"
        body = m.group(1)
        assert "convRows" in body, "导出没有用当前列出的那一份数据"
        assert "afExportCsv(" in body, "没走共享导出助手"
        assert "if(!convRows.length)" in body, "空数据时没有判据（会导出空文件）"


class TestDocumentListLimit:
    """文档列表上限：前端请求不能超过接口约束，否则整条调用都是 422。"""

    def test_frontend_limits_within_backend_cap(self):
        src = _read_index()
        requested = [int(x) for x in re.findall(r"knowledge-base/documents\?limit=(\d+)", src)]
        assert requested, "没找到文档列表调用"
        backend = Path("app/api/knowledge_base_api.py").read_text(encoding="utf-8")
        m = re.search(r"(?:async )?def get_documents\((.*?)\n\):", backend, re.S)
        assert m, "找不到 get_documents 签名"
        cap = re.search(r"limit: int = Query\(\d+, ge=1, le=(\d+)", m.group(1))
        assert cap, "找不到 limit 上限"
        over = [r for r in requested if r > int(cap.group(1))]
        assert not over, f"前端请求 limit={over} 超过接口上限 {cap.group(1)}，会得到 422"

    def test_backend_accepts_large_page(self):
        from fastapi.testclient import TestClient

        from app.main import app

        with TestClient(app) as c:
            r = c.get("/api/knowledge-base/documents?limit=500")
            assert r.status_code == 200, f"limit=500 被拒: {r.status_code}"
            d = r.json()["data"]
            assert "has_more" in d, "缺少 has_more，前端无法判断是否被截断"


class TestKbDocumentListContract:
    """知识库文档列表：一条渲染路径、真实总数、失败态不等于空态。

    真实事故：``registerPage('kb', ...)`` 的 init 里另写了一份
    「``?limit=100`` + 手工拼 ``<tr>``」的渲染，而接口早已从「纯数组」
    改成 ``{items,total,limit,offset,has_more}``：``docs.length`` 恒为
    ``undefined`` → 恒假 → **首屏永远显示「数据库暂无文档记录」**，
    哪怕库里有几百篇。上传完成后靠 ``pages.kb.inited=false`` 重走这条
    init 路径刷新，于是「上传成功」之后表格依旧声称一篇都没有。
    点一下筛选切到另一条路径，又变成「共 0 篇」。

    这类缺陷在离线 ``file://`` 加载时也照样能测出来——接口全失败，
    界面必须说「加载失败」，而不是「暂无文档」。
    """

    def test_init_path_has_no_divergent_render(self):
        """init 不得再自己拼表格；必须复用 kbLoadDocs()。"""
        src = _read_index()
        assert "$('kbTb').innerHTML=docs.length?" not in src, (
            "知识库 init 里又出现了直连渲染，会与 kbDocRender 走两套逻辑"
        )
        assert "await kbLoadDocs();" in src, "知识库 init 必须走统一的 kbLoadDocs()"

    def test_total_comes_from_backend_not_cache_length(self):
        """「共 N 篇」必须是后端 total，不是本地缓存长度。"""
        src = _read_index()
        assert "const total=kbDocsCache.length" not in src, (
            "仍用缓存长度当总数：超过单页上限时数字会静默偏小"
        )
        assert "__kbDocTotal" in src, "没有读取后端返回的 total"

    def test_has_more_is_consumed(self):
        """接口给了 has_more，前端就必须用起来，否则截断无声。"""
        src = _read_index()
        assert "dr.has_more" in src or "d.has_more" in src, "has_more 未被读取"
        assert "仅加载最新的" in src, "截断时没有向用户说明"

    def test_failure_state_is_distinct_from_empty_state(self):
        """「没取到」不能说成「没有数据」。"""
        src = _read_index()
        assert "kbDocsLoaded" in src, "缺少加载状态标记，失败会落到空态分支"
        assert "文档列表加载失败" in src, "缺少失败态文案"
        assert "该知识库暂无文档" in src, "缺少真正的空态文案"
        # 失败态要能重试——一片空白等于死路
        assert "kbLoadDocs()" in src

    def test_loading_state_exists(self):
        """三态之外还要有「加载中」，否则切换知识库会短暂显示旧库的数据。"""
        src = _read_index()
        assert "kbDocsLoading" in src, "缺少加载态标记"

    def test_switching_kb_resets_before_fetching(self):
        """kbSwitch 必须先清空再拉取，不能把上一个库的文档留在表里。"""
        src = _read_index()
        m = re.search(r"window\.kbSwitch=(?:id|\(\))=>\{(.*?)\n\};", src, re.S)
        assert m, "找不到 kbSwitch"
        body = m.group(1)
        assert "kbDocsLoaded=false" in body, "切换时没有把已加载标记清掉，会显示旧库数据"
        assert body.index("kbDocRender()") < body.index("kbLoadDocs()"), (
            "顺序不对：要先渲染加载态，再发起请求"
        )

    def test_poll_refresh_is_silent(self):
        """轮询是后台行为：不闪加载态，失败也不能擦掉已有列表。"""
        src = _read_index()
        assert "kbLoadDocs({silent:true})" in src, "轮询未走静默刷新"
        m = re.search(r"window\.kbLoadDocs=async opts=>\{(.*?)\n\};", src, re.S)
        assert m, "找不到 kbLoadDocs"
        body = m.group(1)
        assert "silent&&kbDocsLoaded" in body, (
            "静默刷新失败时没有保留已有列表，界面会毫无理由地跳成「加载失败」"
        )

    def test_selection_is_stored_in_data_not_dom(self):
        """勾选状态不能只存在 DOM 里——轮询重建 tbody 会把它抹掉。"""
        src = _read_index()
        assert "kbDocSel" in src, "勾选状态没有独立存储"
        m = re.search(r"function kbDocRender\(\)\{(.*?)\n\}", src, re.S)
        assert m, "找不到 kbDocRender"
        body = m.group(1)
        assert "kbDocSel.has(d.id)" in body, "渲染时没有回填勾选状态"
        assert "kbDocUpdateBatchBar()" in body, (
            "渲染后没有同步批量条：条上会写着「已选 N 篇」而实际一个都没勾"
        )

    def test_batch_actions_report_what_they_skipped(self):
        """批量操作要说明「做了什么、跳过了什么、为什么失败」。"""
        src = _read_index()
        assert "非失败状态已跳过" in src, "批量重新入库跳过的条目没有说明"
        assert "篇失败（" in src, "批量删除失败时没有透出原因"
        assert "[kbDocBatchDelete] 删除文档" in src, "逐条删除失败没有留痕"

    def test_unknown_embedding_state_is_not_reported_as_a_conclusion(self):
        """维度检测超时 ≠ 本地模型缺失，更 ≠ 一致（第 126 轮）。

        后端超时返回 ``local.exists=null`` 与 ``dimension_check.checked=false``；
        界面此前用 ``!local.exists`` 判断，null 会直接落到「本地模型缺失」，
        等于把「没查成」说成了一个确定的结论。
        """
        src = _read_index()
        assert "local.exists===false" in src, "「本地模型缺失」仍会把未知状态算进去"
        assert "local.exists===true" in src, "「本地模型」应是确定存在才给"
        assert "es.dimension_check.checked===false" in src, "维度检测未完成时界面没有任何说明"


class TestChatHistoryIntegrity:
    """对话页：``hist`` 与 DOM 必须一一对应；失败不能伪装成成功。

    第 8 轮 §8 整表走查「智能问答」，起真服务 + 真浏览器取证，查出 5 处：

    - **首次提问不落库**：``curConvId`` 一直是 ``null``，消息一条都存不下，
      而侧栏挂着「历史会话」，用户以为存住了，刷新才发现全没了；
    - **停止生成（无内容）时 ``hist.pop()``** 把用户提问也删了 → DOM 有、hist 没有；
    - **停止生成（有部分内容）时** ``catch`` 与 ``finally`` 各 push 一次 →
      助手消息重复入栈（实测 ``hist`` 出现两条一模一样的 assistant）；
    - **新建会话失败时提示「已开启新对话」** → 失败伪装成成功；
    - **``loadConvs`` 失败**把侧栏渲染成 ``.empty``，并擦掉已经拿到的列表。
    """

    def test_first_message_creates_conversation_lazily(self):
        """首次提问要懒创建会话；但不能在打开页面时就建。"""
        src = _read_index()
        assert "async function ensureConv(" in src, "缺少会话懒创建"
        m = re.search(r"async function doSend\(\)\{(.*?)\n\}", src, re.S)
        assert m, "找不到 doSend"
        assert "await ensureConv(input)" in m.group(1), (
            "首次提问没有创建会话，消息不会落库"
        )
        init = re.search(r"function initChat\(\)\{(.*?)\n\}", src, re.S)
        assert init, "找不到 initChat"
        assert "ensureConv" not in init.group(1), (
            "在 initChat 里建会话会让「打开页面」就产生空会话"
        )

    def test_hist_and_dom_stay_aligned(self):
        """助手消息只能入栈一次；停止时不能把用户提问删掉。"""
        src = _code_only(_read_index())
        m = re.search(r"async function doSend\(\)\{(.*?)\n\}", src, re.S)
        assert m, "找不到 doSend"
        body = m.group(1)
        assert "hist.pop()" not in body, "停止/出错时把用户提问也从 hist 里删了"
        assert body.count("hist.push({role:'assistant'") == 1, (
            "助手消息存在重复入栈（catch 与 finally 各 push 一次）"
        )

    def test_message_index_uses_attribute_not_position(self):
        """消息下标按 data-hidx 定位，不按 DOM 位置。"""
        src = _code_only(_read_index())
        assert "function msgElAt(" in src, "缺少按下标取节点的辅助函数"
        assert "function removeMsgsFrom(" in src, "缺少按下标截断的辅助函数"
        assert "data-hidx=" in src, "消息节点没有带 hist 下标"
        # 不能出现「取全部 .msg 再按下标挑」的写法——
        # 「出错了」气泡同样是 .msg 却不在 hist 里，会把下标整体顶偏。
        # 注意别写成 querySelectorAll('.msg')[idx]：漏掉一层括号就匹配不到。
        assert "querySelectorAll('.msg')" not in src, (
            "仍按 DOM 位置取消息：出错气泡会把下标整体顶偏"
        )

    def test_new_conv_failure_not_reported_as_success(self):
        src = _code_only(_read_index())
        assert "已开启新对话" not in src, "新建会话失败仍被说成成功"

    def test_convs_load_failure_is_distinct_from_empty(self):
        src = _read_index()
        assert "convListOk" in src, "缺少列表加载成功标记"
        # 必须断言「渲染出来的文案」而不是光有这几个字——
        # console.warn('[loadConvs] 历史会话加载失败:',e) 里也有这几个字，
        # 只查子串的话，把失败态 UI 删掉守卫照样通过。
        assert ">历史会话加载失败" in src, "失败态没有渲染出来，与空态没有分开"
        assert 'onclick="loadConvs()"' in src, "失败态没有重试入口"
        assert "暂无历史会话" in src, "缺少真正的空态文案"


@pytest.fixture(scope="module")
def browser_page():
    """在真实浏览器里打开 index.html（file:// 即可，无需起服务）。

    关键：**主动中止所有非 file:// 请求**，模拟离线 / 内网受限环境。
    这既让测试不依赖外网（确定性），也正是必须保证的鲁棒场景——
    断网时首屏仍要可用。没有 playwright / 浏览器时跳过；静态守卫仍会执行。
    """
    pw = pytest.importorskip("playwright.sync_api", reason="未安装 playwright")
    exe = next((p for p in _CHROME_CANDIDATES if Path(p).exists()), None)
    if exe is None:
        exe = shutil.which("chrome") or shutil.which("chromium")
    with pw.sync_playwright() as p:
        try:
            b = p.chromium.launch(executable_path=exe) if exe else p.chromium.launch()
        except Exception as exc:  # noqa: BLE001
            pytest.skip(f"无法启动浏览器：{exc}")
        page = b.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(f"console.{m.type}: {m.text}")
                if m.type == "error" else None)
        page.route("**/*", lambda r: r.continue_()
                   if r.request.url.startswith("file://") else r.abort())
        page.goto(_INDEX.resolve().as_uri(), wait_until="domcontentloaded")
        page.wait_for_timeout(1200)
        # 存一份「原版」请求助手。整个模块共用同一个页面，而很多用例会把
        # window.api 换成桩（``window.api = async () => {...}``）——那是**全局**
        # 覆盖，会串到后面的用例里，让它们再也验证不到真实实现。
        # 需要真实实现的用例先 ``window.api = window.__realApi`` 还原即可。
        page.evaluate("() => { window.__realApi = api; }")
        yield page, errors
        b.close()


def _wait_page(page, timeout: int = 10000):
    """等首屏真的激活了某一页。

    注意 ``curPageId`` 是顶层 ``let``，不挂在 ``window`` 上——
    在 ``page.evaluate`` 里裸写可以取到，写成 ``window.curPageId`` 会永远是
    ``undefined``（第 21 / 22 轮都在这里绕过一次）。
    """
    page.wait_for_function(
        "() => typeof curPageId !== 'undefined' && !!curPageId", timeout=timeout
    )


class TestPermissionUiTellsTheTruth:
    """「没权限」不能显示成「加载失败」。

    第 25 轮：管理接口开始要求管理员之后，非管理员打开「用户与权限」页会拿到
    403。若按普通错误处理，界面说的是「加载失败：需要管理员权限」外加一个
    **重试按钮**——再点一百次也还是 403，用户被引向「服务坏了」这个错误方向。
    这两件事必须分开：前者要说清原因并指路，后者才该给重试。
    """

    def test_err_box_branches_on_the_status_code_not_the_text(self):
        """判据是状态码，不是文案——文案改了守卫不该失效。"""
        src = _code_only(_read_index())
        m = re.search(r"const errBox=\(e,btnText,btnJs\)=>\{(.*?)\n\};", src, re.S)
        assert m, "找不到 errBox"
        body = m.group(1)
        assert "afIsForbidden(e)" in body, "errBox 没有区分 403 与普通失败"
        assert "需要管理员权限" in body, "403 时没有给出原因"
        # 403 分支里不能出现重试按钮：再点也还是 403
        # 第 96 轮 D2：失败分支带上 role="alert" 后，定位串随之更新。
        forbidden_branch = body[body.index("afIsForbidden(e)"): body.index("return `<div class=\"empty\" role=\"alert\"")]
        assert "btnText" not in forbidden_branch, "403 分支里还给了重试按钮"

    def test_the_status_code_is_attached_to_the_error(self):
        """调用方要能按状态码分支，就必须有人把状态码挂上去。"""
        src = _code_only(_read_index())
        assert re.search(r"err\.status\s*=\s*res\.status", src), (
            "api() 没有把状态码挂到 Error 上——调用方只能靠 message 文本判断，"
            "而文案一改就失效"
        )
        assert "const afIsForbidden=e=>" in src, "缺少 afIsForbidden"

    def test_form_modal_can_render_a_password_field(self):
        """重置口令要用密码框；原来只认 'number'，其余一律渲染成 text。"""
        src = _code_only(_read_index())
        m = re.search(r"window\.formModal=\(title,fields,onOk\)=>\{(.*?)\n  \};", src, re.S)
        assert m, "找不到 formModal"
        body = m.group(1)
        assert "'password'" in body, "formModal 不支持 password，口令会明文显示在输入框里"

    def test_the_forced_change_modal_cannot_be_dismissed(self):
        """「必须先改口令」的弹窗关不掉——关掉它等于把人放回一个点不动的界面。"""
        src = _code_only(_read_index())
        assert "{locked:true}" in src, "强制改密弹窗没有加锁"
        m = re.search(r"function closeModal\(\)\{(.*?)\n\}", src, re.S)
        assert m, "找不到 closeModal"
        assert "dataset.locked" in m.group(1), "closeModal 没有检查锁，弹窗还是能关掉"

    def test_a_forbidden_page_renders_the_reason_not_a_failure(self, browser_page):
        """真浏览器：让 /api/users 返回 403，看界面说什么。

        **这是唯一能证明「用户看到的是哪句话」的手段。** 静态断言只能证明
        代码里有那个分支，不能证明它被执行到。
        """
        page, _ = browser_page
        page.evaluate(
            """() => {
                window.api = async () => {
                    const e = new Error('需要管理员权限');
                    e.status = 403;
                    throw e;
                };
            }"""
        )
        try:
            page.evaluate("() => showPage('users')")
            page.wait_for_selector("#usDenied", state="visible", timeout=8000)
            text = page.inner_text("#content")
            assert "需要管理员权限" in text, f"403 没有说清原因：{text[:200]!r}"
            assert "加载失败" not in text, (
                "403 被显示成「加载失败」——用户会去查服务，而不是去要权限"
            )
            # 页面 DOM 必须还在（第 24 轮的教训：报错分支不能拆掉应用）
            assert page.evaluate("() => document.querySelectorAll('#content .page').length") >= 33
        finally:
            page.evaluate("() => { window.api = window.__realApi; }")


class TestPageLoadsWithoutScriptError:
    """在真实浏览器里加载页面——这是唯一能发现「脚本中断」的手段。"""

    def test_no_script_error(self, browser_page):
        _, errors = browser_page
        # 以 file:// 加载时接口请求必然失败，这是环境使然不是代码问题；
        # 这里只关心 ReferenceError / TypeError 这类真正的脚本错误。
        noise = ("Failed to load resource", "net::", "ERR_", "Fetch API cannot load")
        real = [e for e in errors if not any(n in e for n in noise)]
        assert not real, "页面加载出现脚本错误：\n" + "\n".join(real)

    def test_all_nav_items_registered(self, browser_page):
        page, _ = browser_page
        nav = page.evaluate("() => NAV.flatMap(g=>g.items.map(i=>i.id))")
        reg = page.evaluate("() => Object.keys(pages)")
        missing = [x for x in nav if x not in reg]
        assert not missing, f"以下导航项没有注册页面：{missing}"

    def test_first_screen_activated(self, browser_page):
        page, _ = browser_page
        active = page.evaluate(
            "() => Array.from(document.querySelectorAll('.page.active')).map(e=>e.id)"
        )
        assert len(active) == 1, f"首屏应恰好激活一个页面，实际 {active}"

    def test_no_native_prompt_in_pages(self, browser_page):
        """页面加载后不应再有任何模块依赖原生 prompt。"""
        page, _ = browser_page
        assert page.evaluate("() => typeof formModal === 'function'")

    def test_usable_without_network(self, browser_page):
        """断网 / 内网受限时首屏仍必须可用（缺口 G13）。

        背景：``<head>`` 里曾同步加载 CDN 上的 ``marked``。离线时该请求一直挂起，
        HTML 解析器卡在 ``<head>``，``document.body`` 始终不存在——整个应用白屏，
        而控制台里连一条脚本错误都没有，极难排查。
        """
        page, _ = browser_page
        assert page.evaluate("() => !!document.body"), "document.body 不存在——解析被外部资源阻塞"
        assert page.evaluate("() => typeof mdFallback === 'function'"), "缺少内置 Markdown 兜底"
        assert page.evaluate("() => !!document.querySelector('.page.active')"), "首屏没有激活任何页面"

    def test_markdown_fallback_is_xss_safe(self, browser_page):
        """内置 Markdown 渲染器必须先转义再套标记。"""
        page, _ = browser_page
        html = page.evaluate("() => mdFallback('<img src=x onerror=alert(1)>')")
        assert "<img" not in html, "内置渲染器未转义 HTML——存在 XSS 风险"
        assert "&lt;img" in html, "内置渲染器未按预期转义"


class TestNoBlockingExternalResources:
    """外部资源不得阻塞首屏解析（缺口 G13）。"""

    def test_head_has_no_blocking_external_script(self):
        """``<head>`` 里不能有同步外部脚本。

        只要存在 ``<script src="http…">``，离线/内网环境下解析就会卡住，
        而且不会抛出任何脚本错误——排查成本极高。
        """
        src = _read_index()
        head = src[: src.index("</head>")]
        blocking = re.findall(r"<script\s+[^>]*src=[\"']https?://[^>]*>", head)
        assert not blocking, (
            "head 中存在同步外部脚本，离线时会阻塞解析导致白屏：\n" + "\n".join(blocking)
        )

    def test_marked_loaded_non_blocking(self):
        """marked 必须异步加载，失败只降级不阻塞。"""
        src = _read_index()
        assert "cdn.jsdelivr.net/npm/marked" in src, "marked 引用丢失"
        assert "s.async=true" in src, "marked 未声明 async"
        assert "s.onerror" in src, "marked 加载失败未留痕"

    def test_boot_does_not_wait_on_load(self):
        """启动必须挂在 DOMContentLoaded 上，并用幂等标记兜底。

        动态注入的外部脚本会推迟 load 事件；启动若只挂在 load 上，
        离线时首屏会一直空白。
        """
        src = _read_index()
        assert "document.addEventListener('DOMContentLoaded'" in src, "启动未挂在 DOMContentLoaded 上"
        assert "window.addEventListener('load'" in src, "缺少 load 兜底"
        assert "function bootOnce" in src, "缺少幂等启动标记"


class TestDestructiveActionsGuarded:
    """危险操作必须防误触（§8 E），确认走统一弹窗（§8 G）。

    原生 ``confirm()`` 的问题：样式与全局不一致、阻塞主线程、按钮文案不可改
    （只能说「确定 / 取消」，说不出「删除 / 保留」），
    更麻烦的是部分嵌入式 / iframe 环境直接禁用、一律返回 false——
    表现是「点了删除却什么都没发生」，属于静默失败。
    """

    def _html(self) -> str:
        return _read_index()

    def test_no_native_confirm_left(self):
        html = self._html()
        offenders = [
            ln.strip() for ln in html.splitlines()
            if re.search(r"(?<![\w.])confirm\(", ln)
            and "confirmAsync" not in ln
            and not ln.strip().startswith(("/*", "*", "//"))
        ]
        assert not offenders, "仍有原生 confirm()：\n" + "\n".join(offenders)

    def test_confirm_async_is_promise_based(self):
        html = self._html()
        assert "window.confirmAsync=" in html, "缺少统一确认弹窗"
        assert "new Promise(resolve=>" in html, "confirmAsync 不是 Promise 版"
        # 关闭弹窗必须回调 false，否则调用方会永远等待
        close = re.search(r"function closeModal\(\)\{(.*?)\n\}", html, re.S)
        assert close, "找不到 closeModal"
        assert "_confirmResolve" in close.group(1), (
            "closeModal 未回调待决的确认——取消/关闭后调用方会永远悬着"
        )

    def test_chat_sidebar_delete_is_guarded(self):
        """会话侧栏的「×」曾是一点即删，没有任何确认。"""
        m = re.search(
            r"querySelectorAll\('\[data-del\]'\)\.forEach\(btn=>\{\s*\n\s*(btn\.onclick=[^\n]*)",
            self._html(),
        )
        assert m, "找不到会话侧栏删除绑定"
        assert "confirmAsync" in m.group(1), "会话侧栏删除没有确认——一点即删"

    def test_dataset_sample_delete_is_guarded(self):
        """删除数据集样本曾是一点即删。"""
        m = re.search(r"window\.dsDelSample=async\(kind,sid\)=>\{(.*?)\n\};", self._html(), re.S)
        assert m, "找不到 dsDelSample"
        assert "confirmAsync" in m.group(1), "删除数据集样本没有确认——一点即删"

    def test_delete_flow_asks_before_acting(self, browser_page):
        """删除类操作应先弹统一确认框，而不是直接执行。"""
        page, _ = browser_page
        page.evaluate("() => { window.delDoc(999); }")
        page.wait_for_timeout(200)
        assert page.evaluate(
            "() => document.getElementById('modalMask').classList.contains('show')"
        ), "删除文档没有先弹确认框"
        assert "删除" in page.inner_text("#modalTitle")
        page.click("#cfmNo")
        page.wait_for_timeout(100)

    def test_cancel_and_close_resolve_false(self, browser_page):
        """取消 / 关闭弹窗都必须 resolve false——否则调用方永远等待。"""
        page, _ = browser_page
        page.evaluate("() => { window.__a=null; confirmAsync('t','m').then(v=>window.__a=v); }")
        page.wait_for_timeout(100)
        page.click("#cfmNo")
        page.wait_for_timeout(100)
        assert page.evaluate("() => window.__a") is False, "点取消应返回 false"

        page.evaluate("() => { window.__b=null; confirmAsync('t','m').then(v=>window.__b=v); }")
        page.wait_for_timeout(100)
        page.evaluate("() => closeModal()")
        page.wait_for_timeout(100)
        assert page.evaluate("() => window.__b") is False, "关闭弹窗应视为取消"

    def test_native_confirm_never_used(self, browser_page):
        """确认流程不得再走原生 confirm。"""
        page, _ = browser_page
        page.evaluate("() => { window.__n=0; window.confirm=()=>{window.__n++;return true;}; }")
        page.evaluate("() => { window.__c=null; confirmAsync('t','m').then(v=>window.__c=v); }")
        page.wait_for_timeout(100)
        page.click("#cfmYes")
        page.wait_for_timeout(100)
        assert page.evaluate("() => window.__n") == 0, "仍调用了原生 confirm"
        assert page.evaluate("() => window.__c") is True


class TestKbDocumentListInBrowser:
    """知识库文档列表的三态——在真实浏览器里跑。

    离线 ``file://`` 恰好是最方便的「接口全失败」环境：断言界面说的是
    「加载失败」，而不是一个错误的事实「该知识库暂无文档」。
    """

    @staticmethod
    def _open_kb(page):
        page.evaluate("() => showPage('kb')")
        # init 是 async 的，showPage 不 await。先等 init 真正跑起来……
        page.wait_for_function(
            "() => typeof pages !== 'undefined' && pages.kb && pages.kb.inited === true",
            timeout=15000,
        )
        # ……再等文档列表这一次请求尘埃落定（成功或失败都算）。
        # 只等 kbDocsLoaded===false 会假阳性：那是它的初始值。
        page.wait_for_function(
            "() => typeof kbDocsLoaded !== 'undefined'"
            " && (kbDocsLoaded === true || kbDocsError !== '')",
            timeout=15000,
        )
        page.wait_for_timeout(200)

    def test_load_failure_never_claims_empty(self, browser_page):
        page, _ = browser_page
        self._open_kb(page)
        tb = page.inner_text("#kbTb")
        assert "加载失败" in tb, f"接口失败时未提示加载失败，实际：{tb!r}"
        assert "暂无文档" not in tb, (
            "把「没取到」说成了「没有数据」——界面给出了一个错误的事实"
        )

    def test_header_and_checkboxes_present_after_init(self, browser_page):
        """init 走统一渲染后，表头 / 勾选列 / 统计位都在。"""
        page, _ = browser_page
        self._open_kb(page)
        thead = page.inner_html("#kbThead")
        assert "<th" in thead, "首屏没有表头（排序 / 全选丢失）"
        assert page.evaluate(
            "() => document.getElementById('kbDocStat') !== null"
        ), "统计位不存在"

    def test_render_shows_backend_total_and_truncation(self, browser_page):
        """总数取后端 total；被截断时如实说明只加载了前 N 篇。"""
        page, _ = browser_page
        page.evaluate(
            """() => {
                kbDocFilter={keyword:'',status:''};
                kbDocsCache=Array.from({length:500},(_,i)=>({id:i+1,file_name:'d'+i,status:'completed'}));
                window.__kbDocTotal=620;
                kbDocsHasMore=true;
                kbDocsLoaded=true;
                kbDocRender();
            }"""
        )
        stat = page.inner_text("#kbDocStat")
        assert "620" in stat, f"未显示后端真实总数，实际：{stat!r}"
        assert "500" in stat and "仅加载最新的" in stat, f"未说明截断，实际：{stat!r}"

    def test_genuinely_empty_kb_says_empty(self, browser_page):
        """真的没有文档时才说「暂无文档」。"""
        page, _ = browser_page
        page.evaluate(
            """() => {
                kbDocFilter={keyword:'',status:''};
                kbDocsCache=[];
                window.__kbDocTotal=0;
                kbDocsHasMore=false;
                kbDocsLoaded=true;
                kbDocRender();
            }"""
        )
        tb = page.inner_text("#kbTb")
        assert "该知识库暂无文档" in tb, f"空库未给空态，实际：{tb!r}"
        assert "加载失败" not in tb

    def test_filter_after_failure_still_reports_failure(self, browser_page):
        """加载失败后点筛选，不得退化成「共 0 篇」。"""
        page, _ = browser_page
        page.evaluate(
            """() => {
                kbDocsLoaded=false; kbDocsError='boom';
                kbDocsCache=[]; window.__kbDocTotal=0;
                kbDocRender();
                kbDocFilterSet();
            }"""
        )
        tb = page.inner_text("#kbTb")
        stat = page.inner_text("#kbDocStat")
        assert "加载失败" in tb, f"筛选后退化成空态，实际：{tb!r}"
        assert "共 0 篇" not in stat, f"筛选后谎报 0 篇，实际：{stat!r}"

    def test_successful_items_envelope_actually_renders_rows(self, browser_page):
        """**这条才是原始缺陷的正面复现**：接口成功返回 ``{items,total,...}``。

        旧代码把响应当纯数组，``docs.length`` 恒为 undefined → 恒假 →
        明明有 2 篇却显示「数据库暂无文档记录」。离线用例测不出这一条，
        因为离线走的是 catch 分支。这里把 ``api`` 打桩成成功响应。
        """
        page, _ = browser_page
        page.evaluate(
            """() => {
                window.api = async (url) => {
                    if (String(url).includes('/api/knowledge-base/documents')) {
                        return {status:'success', data:{
                            items:[
                                {id:1,file_name:'甲.md',status:'completed',chunk_count:3,file_size:1024},
                                {id:2,file_name:'乙.md',status:'failed',chunk_count:0,file_size:2048}
                            ], total:2, limit:500, offset:0, has_more:false}};
                    }
                    throw new Error('stub: 其余接口不参与本用例');
                };
                kbDocsLoaded = false; kbDocsError = '';
                kbDocsCache = []; window.__kbDocTotal = 0;
                pages.kb.inited = false;
            }"""
        )
        self._open_kb(page)
        tb = page.inner_text("#kbTb")
        assert "甲.md" in tb and "乙.md" in tb, (
            f"接口成功返回 {{items,...}} 却没渲染出行——响应被当成数组了。实际：{tb!r}"
        )
        assert "暂无文档" not in tb, "有数据却声称没有数据"
        stat = page.inner_text("#kbDocStat")
        assert "共 2 篇" in stat, f"统计未取后端 total，实际：{stat!r}"
        assert page.evaluate(
            "() => document.querySelectorAll('[data-kbdoc]').length"
        ) == 2, "勾选列没有渲染，批量操作不可用"

    def test_switching_kb_clears_previous_list_immediately(self, browser_page):
        """切换知识库：立刻清掉上一个库的文档，并给出加载提示。

        否则在新数据回来之前，表格里显示的是**另一个库**的文档——
        用户会以为切换没生效，甚至误删别的库的文档。
        """
        page, _ = browser_page
        page.evaluate(
            """() => {
                kbDocFilter={keyword:'',status:''};
                kbDocsCache=[{id:99,file_name:'上一个库的文档.md',status:'completed'}];
                window.__kbDocTotal=1; kbDocsLoaded=true; kbDocsError=''; kbDocsLoading=false;
                kbDocRender();
                // 让随后的请求一直挂着，模拟慢网络
                window.api = () => new Promise(()=>{});
                kbSwitch(2);
                window.__seenTb=document.getElementById('kbTb').textContent;
                window.__seenStat=document.getElementById('kbDocStat').textContent;
            }"""
        )
        tb = page.evaluate("() => window.__seenTb")
        stat = page.evaluate("() => window.__seenStat")
        assert "上一个库的文档" not in tb, f"切换后仍显示上一个库的文档：{tb!r}"
        assert "加载中" in tb or "加载中" in stat, f"切换后没有加载提示：tb={tb!r} stat={stat!r}"

    def test_silent_poll_failure_keeps_existing_list(self, browser_page):
        """后台轮询失败不能把已经拿到的好数据擦掉。"""
        page, _ = browser_page
        page.evaluate(
            """async () => {
                kbDocFilter={keyword:'',status:''};
                kbDocsCache=[{id:1,file_name:'保留我.md',status:'processing'}];
                window.__kbDocTotal=1; kbDocsLoaded=true; kbDocsError=''; kbDocsLoading=false;
                kbDocRender();
                window.api = async () => { throw new Error('poll down'); };
                await kbLoadDocs({silent:true});
            }"""
        )
        tb = page.evaluate("() => document.getElementById('kbTb').textContent")
        assert "保留我" in tb, f"轮询失败把已有列表擦掉了：{tb!r}"
        assert "加载失败" not in tb, "轮询失败不该把界面切成失败态"

    def test_batch_delete_reports_partial_failure(self, browser_page):
        """部分失败必须如实上报，并且透出原因。

        只说「3 篇失败」而把异常吞掉，用户除了重试无从下手。
        """
        page, _ = browser_page
        page.evaluate(
            """async () => {
                window.confirmAsync = async () => true;
                window.api = async (url) => {
                    const u=String(url);
                    if(u.includes('/documents/2')) throw new Error('权限不足');
                    if(u.includes('/api/knowledge-base/documents')) {
                        return {status:'success',data:{items:[],total:0,limit:500,offset:0,has_more:false}};
                    }
                    return {status:'success',data:{}};
                };
                kbDocFilter={keyword:'',status:''};
                kbDocSel.clear(); kbDocSel.add(1); kbDocSel.add(2);
                kbDocsCache=[{id:1,file_name:'a.md',status:'completed'},
                             {id:2,file_name:'b.md',status:'completed'}];
                window.__kbDocTotal=2; kbDocsLoaded=true; kbDocsLoading=false; kbDocsError='';
                await kbDocBatchDelete();
                window.__toast=document.getElementById('toast').textContent;
            }"""
        )
        t = page.evaluate("() => window.__toast")
        assert "已删除 1 篇" in t, f"部分失败未如实上报：{t!r}"
        assert "1 篇失败" in t, f"未报失败条数：{t!r}"
        assert "权限不足" in t, f"失败原因没有透出，用户无从排查：{t!r}"

    def test_batch_reindex_reports_skipped(self, browser_page):
        """「批量重新入库」只处理失败文档，跳过多少必须说明。"""
        page, _ = browser_page
        page.evaluate(
            """async () => {
                window.api = async (url) => {
                    const u=String(url);
                    if(u.includes('/reindex')) return {status:'success',data:{count:1}};
                    return {status:'success',data:{items:[],total:0,limit:500,offset:0,has_more:false}};
                };
                kbDocFilter={keyword:'',status:''};
                kbDocSel.clear(); kbDocSel.add(1); kbDocSel.add(2); kbDocSel.add(3);
                kbDocsCache=[{id:1,file_name:'a.md',status:'failed'},
                             {id:2,file_name:'b.md',status:'completed'},
                             {id:3,file_name:'c.md',status:'completed'}];
                window.__kbDocTotal=3; kbDocsLoaded=true; kbDocsLoading=false;
                await kbDocBatchReindex();
                window.__toast=document.getElementById('toast').textContent;
            }"""
        )
        t = page.evaluate("() => window.__toast")
        assert "已提交 1 篇" in t, f"提交条数不对：{t!r}"
        assert "2 篇非失败状态已跳过" in t, (
            f"勾了 3 篇只提交 1 篇，却没有说明另外 2 篇被跳过：{t!r}"
        )


class TestKbSelectionSurvivesRerender:
    """勾选状态必须存在数据里，不能只存在 DOM 里。

    入库中的文档每 4 秒轮询一次，每次都重建 tbody——只把勾选放在 DOM 上，
    用户的勾选会被无声抹掉，而批量操作条还停在「已选 N 篇」。
    实际后果是：只要库里有文档在处理，批量删除就永远做不成。
    """

    @staticmethod
    def _seed(page):
        page.evaluate(
            """() => {
                kbDocFilter={keyword:'',status:''};
                kbDocSel.clear();
                kbDocsCache=[
                    {id:1,file_name:'甲.md',status:'processing'},
                    {id:2,file_name:'乙.txt',status:'completed'},
                    {id:3,file_name:'丙.md',status:'completed'}
                ];
                window.__kbDocTotal=3; kbDocsLoaded=true; kbDocsLoading=false; kbDocsError='';
                kbDocRender();
            }"""
        )

    def test_selection_survives_rerender(self, browser_page):
        page, _ = browser_page
        self._seed(page)
        page.evaluate(
            """() => {
                const cb=document.querySelector('[data-kbdoc="1"]');
                cb.checked=true;
                cb.dispatchEvent(new Event('change',{bubbles:true}));
                window.__barBefore=document.getElementById('kbDocBatchCount').textContent;
                kbDocRender();               // 模拟一次轮询重建
                window.__barAfter=document.getElementById('kbDocBatchCount').textContent;
                window.__stillChecked=!!document.querySelector('[data-kbdoc="1"]').checked;
                window.__selected=kbDocSelected().join(',');
            }"""
        )
        assert page.evaluate("() => window.__barBefore") == "已选 1 篇"
        assert page.evaluate("() => window.__stillChecked") is True, (
            "重渲染后勾选被抹掉了——用户选好的文档会在轮询中消失"
        )
        assert page.evaluate("() => window.__barAfter") == "已选 1 篇", (
            "重渲染后批量条与真实勾选不一致"
        )
        assert page.evaluate("() => window.__selected") == "1"

    def test_select_all_respects_current_filter(self, browser_page):
        """全选只作用于当前筛选结果，否则会连带删掉看不见的文档。"""
        page, _ = browser_page
        self._seed(page)
        page.evaluate(
            """() => {
                kbDocFilter={keyword:'md',status:''};
                kbDocRender();
                kbDocSelAll(true);
                window.__sel=[...kbDocSel].sort().join(',');
                window.__visible=kbDocsVisible().map(d=>d.id).join(',');
            }"""
        )
        assert page.evaluate("() => window.__visible") == "1,3"
        assert page.evaluate("() => window.__sel") == "1,3", (
            "全选把被筛掉的文档也勾上了"
        )

    def test_batch_bar_hides_when_selection_becomes_empty(self, browser_page):
        """文档被删掉后，批量条不能还挂着「已选 N 篇」。"""
        page, _ = browser_page
        self._seed(page)
        page.evaluate(
            """() => {
                kbDocSelAll(true);
                window.__barFull=document.getElementById('kbDocBatchBar').style.display;
                // 模拟文档被删光
                kbDocsCache=[];
                window.__kbDocTotal=0;
                kbDocRender();
                window.__barEmpty=document.getElementById('kbDocBatchBar').style.display;
                window.__selAfter=[...kbDocSel].length;
            }"""
        )
        assert page.evaluate("() => window.__barFull") == "flex"
        assert page.evaluate("() => window.__barEmpty") == "none", (
            "列表空了批量条还在，会误导用户"
        )
        assert page.evaluate("() => window.__selAfter") == 0


# 合成一条 SSE 流。**必须自己接上 abort**：合成流不会响应 AbortController，
# 不接的话 reader.read() 永远挂住，doSend 不会返回。
_CHAT_STREAM_OK = """() => {
  window.fetch = async (url, opt) => {
    if (String(url).includes('/chat/stream')) {
      return new Response(
        'data: {"type":"meta","model":"stub"}\\n\\n'
        + 'data: {"choices":[{"delta":{"content":"答"}}]}\\n\\n'
        + 'data: [DONE]\\n\\n',
        {status:200, headers:{'Content-Type':'text/event-stream'}});
    }
    throw new Error('stub: 其余请求不参与本用例');
  };
}"""

_CHAT_STREAM_HANG = """(withPartial) => {
  window.fetch = async (url, opt) => {
    if (String(url).includes('/chat/stream')) {
      let cref = null;
      const rs = new ReadableStream({
        start(c){
          cref = c;
          const enc = new TextEncoder();
          c.enqueue(enc.encode('data: {"type":"meta","model":"stub"}\\n\\n'));
          if (withPartial) c.enqueue(enc.encode('data: {"choices":[{"delta":{"content":"部分内容"}}]}\\n\\n'));
        }
      });
      if (opt && opt.signal) {
        opt.signal.addEventListener('abort', () => {
          try { cref.error(new DOMException('aborted','AbortError')); } catch(e){}
        });
      }
      return new Response(rs, {status:200, headers:{'Content-Type':'text/event-stream'}});
    }
    throw new Error('stub: 其余请求不参与本用例');
  };
}"""

_CHAT_API_STUB = """() => {
  window.api = async (url, opt) => {
    const u = String(url);
    // 只拦「创建会话」这一个 POST：/api/conversations/<id>/messages 也是 POST，
    // 不排除掉会被一起计进 __posted
    if (u.includes('/api/conversations') && !u.includes('/messages')
        && opt && opt.method === 'POST') {
      window.__posted = window.__posted || [];
      window.__posted.push(JSON.parse(opt.body || '{}').title);
      return {status:'success', data:{id:42, title:'x'}};
    }
    if (u.includes('/api/conversations')) return {status:'success', data:[]};
    return {status:'success', data:{}};
  };
}"""


class TestChatBehaviorInBrowser:
    """对话页的真实运行行为——上面那些静态守卫查不到的东西。"""

    @staticmethod
    def _reset(page):
        page.evaluate(
            """() => {
                hist = []; curConvId = null;
                document.getElementById('chatBody').innerHTML = '';
                window.__posted = [];
            }"""
        )

    def test_first_message_creates_conversation(self, browser_page):
        """打开页面直接提问，会话也要落库——这是最自然的用法。"""
        page, _ = browser_page
        page.evaluate(_CHAT_API_STUB)
        page.evaluate(_CHAT_STREAM_OK)
        self._reset(page)
        page.evaluate(
            """async () => {
                document.getElementById('chatInput').value = '第一个问题';
                // 第 164 轮起欢迎态发送会另开页面（D67）；这些用例测的是请求参数，
                // 走「被带过来的那一句」的内联路径 —— 与新页面里的发送是同一条代码。
                window.__afInlineAsk=true;
                await doSend();
                window.__afInlineAsk=false;
            }"""
        )
        assert page.evaluate("() => curConvId") == 42, "首次提问没有创建会话，消息不会落库"
        assert page.evaluate("() => window.__posted") == ["第一个问题"], (
            "会话标题没有取第一句提问"
        )

    def test_stop_without_content_keeps_question(self, browser_page):
        """停止生成且尚无内容时，用户提问必须留在 hist 里。"""
        page, _ = browser_page
        page.evaluate(_CHAT_API_STUB)
        page.evaluate(_CHAT_STREAM_HANG, False)
        self._reset(page)
        page.evaluate(
            """async () => {
                document.getElementById('chatInput').value = '会被停止的问题';
                // 欢迎态发送会另开页面（D67）；这里测的是停止生成，走内联路径。
                window.__afInlineAsk=true;
                const pr = doSend();
                await new Promise(r=>setTimeout(r,500));
                stopGen();
                await pr;
                await new Promise(r=>setTimeout(r,300));
            }"""
        )
        hist = page.evaluate("() => hist.map(m=>m.role+':'+m.content)")
        dom = page.evaluate("() => document.querySelectorAll('#chatBody .msg[data-hidx]').length")
        assert hist == ["user:会被停止的问题"], f"停止后提问从 hist 里丢了：{hist}"
        assert len(hist) == dom, f"DOM({dom}) 与 hist({len(hist)}) 不一致"

    def test_stop_with_partial_content_pushes_once(self, browser_page):
        """停止生成且已有部分内容时，助手消息不能重复入栈。"""
        page, _ = browser_page
        page.evaluate(_CHAT_API_STUB)
        page.evaluate(_CHAT_STREAM_HANG, True)
        self._reset(page)
        page.evaluate(
            """async () => {
                document.getElementById('chatInput').value = '问题A';
                // 欢迎态发送会另开页面（D67）；这里测的是停止生成，走内联路径。
                window.__afInlineAsk=true;
                const pr = doSend();
                await new Promise(r=>setTimeout(r,600));
                stopGen();
                await pr;
                await new Promise(r=>setTimeout(r,300));
            }"""
        )
        hist = page.evaluate("() => hist.map(m=>m.role+':'+m.content)")
        assert hist == ["user:问题A", "assistant:部分内容"], f"助手消息重复入栈：{hist}"
        dom = page.evaluate("() => document.querySelectorAll('#chatBody .msg[data-hidx]').length")
        assert len(hist) == dom, f"DOM({dom}) 与 hist({len(hist)}) 不一致"

    def test_new_conv_failure_is_reported_as_failure(self, browser_page):
        """新建会话失败不能报成「已开启新对话」，也不能动当前对话。

        第 155 轮补一句 ``showPage('chat')``：这条原先**只在别的用例先打开过问答页**时
        才通过（按钮的 onclick 是 initChat 里挂的）。用 ``-k`` 只选这一类用例时
        它就会红，而红的原因跟被测行为毫无关系 —— 依赖执行顺序的用例是陷阱。
        """
        page, _ = browser_page
        page.evaluate("async () => { await showPage('chat'); }")
        page.wait_for_function(
            "() => typeof document.getElementById('newConv').onclick === 'function'", timeout=15000
        )
        page.evaluate(
            """async () => {
                hist = [{role:'user',content:'正在聊的内容'}];
                curConvId = 7;
                window.api = async () => { throw new Error('创建失败'); };
                document.getElementById('newConv').click();
                await new Promise(r=>setTimeout(r,600));
                window.__t = document.getElementById('toast').textContent;
            }"""
        )
        t = page.evaluate("() => window.__t")
        assert "已开启新对话" not in t, f"失败被说成了成功：{t!r}"
        assert "失败" in t, f"没有说明失败：{t!r}"
        assert page.evaluate("() => curConvId") == 7, "失败时不应改动当前会话"
        assert page.evaluate("() => hist.length") == 1, "失败时不应清空当前对话"

    def test_convs_first_load_failure_is_not_empty_state(self, browser_page):
        """历史会话首次加载失败，不能说成「暂无历史会话」。"""
        page, _ = browser_page
        page.evaluate(
            """async () => {
                convListOk = false;
                window.api = async () => { throw new Error('服务不可用'); };
                await loadConvs();
                window.__h = document.getElementById('convBody').textContent;
            }"""
        )
        h = page.evaluate("() => window.__h")
        assert "加载失败" in h, f"失败未提示：{h!r}"
        assert "暂无历史会话" not in h, "把「没取到」说成了「没有数据」"

    def test_convs_refresh_failure_keeps_list(self, browser_page):
        """刷新失败不能把已经拿到的会话列表擦掉。"""
        page, _ = browser_page
        page.evaluate(
            """async () => {
                window.api = async () => ({status:'success', data:[{id:1, title:'保留会话'}]});
                await loadConvs();
                window.__before = document.getElementById('convBody').textContent;
                window.api = async () => { throw new Error('服务不可用'); };
                await loadConvs();
                window.__after = document.getElementById('convBody').textContent;
            }"""
        )
        assert "保留会话" in page.evaluate("() => window.__before")
        after = page.evaluate("() => window.__after")
        assert "保留会话" in after, f"刷新失败把列表擦掉了：{after!r}"
        assert "加载失败" not in after, "刷新失败不该把已有列表换成失败态"


# --------------------------------------------------------------------------- #
# 第 150 轮：智能问答把「有旋钮没入口」补上（kb_id / 策略 / 条数 / 来源归属）
# --------------------------------------------------------------------------- #
_CHAT_STREAM_RAG = """() => {
  const real=window.fetch;
  window.fetch = async (url, opt) => {
    if (String(url).includes('/chat/stream')) {
      window.__lastChatPayload = JSON.parse(opt.body || '{}');
      return new Response(
        'data: {"type":"meta","model":"stub-model","retrieval_mode":"vector",'
        + '"strategy":"mmr","strategy_note":"候选不足，已退回默认召回"}\\n\\n'
        + 'data: {"type":"retrieval","count":2,"sources":['
        + '{"source":"a.md","score":0.12,"content":"片段A",'
        + '"breakdown":{"explain":"向量距离 0.1200（越小越相似）"}},'
        + '{"source":"b.md","score":0.31,"content":"片段B"}]}\\n\\n'
        + 'data: {"choices":[{"delta":{"content":"答"}}]}\\n\\n'
        + 'data: [DONE]\\n\\n',
        {status:200, headers:{'Content-Type':'text/event-stream'}});
    }
    return real(url, opt);
  };
}"""


class TestChatRetrievalHasAnEntry:
    """后端 `/chat/stream` 一直收 `kb_id` / `options.top_k` / `options.strategy`，
    而页面过去把它们写死成「默认库 + none + 6 条」。这一组守两件事：
    这些旋钮在页面上**存在且真的被发出去**；检索来源与生效方式**跟着回答走**。"""

    def test_the_three_retrieval_controls_exist_next_to_the_toggle(self):
        code = _code_only(_read_index())
        for el in ('id="chatKb" class="rag-opt"', 'id="chatStrategy" class="rag-opt"',
                   'id="chatTopK" class="rag-opt"'):
            assert el in code, f"智能问答页缺少检索设置控件：{el}"

    def test_both_lists_come_from_the_backend(self):
        code = _code_only(_read_index())
        assert "'/api/knowledge-base/bases'" in code, "知识库选择器没有从接口取清单"
        assert "'/api/knowledge-base/retrieval-strategies'" in code, (
            "检索策略写死在前端了——新增策略要改两处，迟早对不上"
        )

    def test_the_default_option_says_what_the_backend_means(self):
        code = _code_only(_read_index())
        assert '默认知识库' in code, (
            "不传 kb_id 在后端是**默认库**（向量集合按库隔离），"
            "选项却写「全部知识库」会让用户以为在搜全库"
        )
        assert '全部知识库' not in code.split("registerPage('kb'")[0].split("registerPage('chat'")[1], (
            "对话页的知识库选项仍把「不传 kb_id」说成全部知识库"
        )

    def test_the_payload_is_built_from_the_controls(self):
        code = _code_only(_read_index())
        assert "const rp=useRag?chatRetrievalPayload():{};" in code, (
            "doSend 没有从页面控件取检索设置"
        )
        assert "kb_id:rp.kb_id,options:rp.options" in code, (
            "请求体没有带上 kb_id / options"
        )
        assert "options:{top_k:6,strategy:'none'}" not in code, (
            "检索参数仍是写死的 6 条 / none"
        )

    def test_the_controls_follow_the_rag_toggle(self):
        code = _code_only(_read_index())
        assert "$('ragToggle').onchange=chatSyncRagState;" in code, (
            "RAG 开关没有联动置灰/启用检索控件"
        )
        assert "el.disabled=!on" in code, "开关没有真的改到 disabled 状态"
        assert "['chatKb','chatStrategy','chatTopK'].forEach" in code, (
            "改了选择器没有落盘，下次进来又回到默认值"
        )

    def test_sources_belong_to_the_answer_that_cited_them(self):
        code = _code_only(_read_index())
        assert "function renderSources(sources){" in code
        # 返回 HTML 字符串、由 chatAnswerHtml 拼进消息；不再往面板末尾追加游离节点
        assert "insertAdjacentHTML('beforeend',html)" not in code.split("function renderSources")[1][:600], (
            "检索来源又被追加成面板末尾的游离节点——它会看起来像下一条消息"
        )
        assert "+renderSources(sources);" in code, "回答 HTML 没有拼上来源"
        assert code.count("chatAnswerHtml(full,chatMetaText(meta,retr),sources)") == 2, (
            "正常结束与「生成中断」两条路径都要带上来源与检索说明"
        )

    def test_score_semantics_are_not_flattened(self):
        code = _code_only(_read_index())
        assert "s.breakdown&&s.breakdown.explain" in code, (
            "来源里的分数没有区分检索方式：向量是距离（越小越好），"
            "BM25 是相似度（越大越好），只写「相关度」会把最差的标成最佳"
        )

    def test_meta_reports_mode_strategy_and_degradation(self):
        code = _code_only(_read_index())
        for key in ("ev.retrieval_mode", "ev.strategy", "ev.strategy_note"):
            assert key in code, f"meta 事件里的 {key} 没有被展示"
        assert "向量检索" in code and "BM25 检索" in code and "索引问题命中" in code, (
            "检索方式没有翻译成人话"
        )

    # ---------- 行为：真的发一次请求 ----------

    def _open_chat(self, page):
        page.evaluate("() => showPage('chat')")
        page.wait_for_timeout(400)
        # 整个模块共用一个页面：上个用例留在面板里的消息会让「第一条 bot 消息」
        # 指错对象（来源断言查到旧消息上），所以每次先清场再发。
        page.evaluate(
            """() => {
                hist=[]; curConvId=null;
                document.getElementById('chatBody').innerHTML='';
                document.getElementById('ragToggle').checked=false;
                chatSyncRagState();
            }"""
        )

    def test_rag_on_sends_the_selected_kb_strategy_and_topk(self, browser_page):
        page, _ = browser_page
        page.evaluate(_CHAT_API_STUB)
        page.evaluate(_CHAT_STREAM_RAG)
        self._open_chat(page)
        page.evaluate(
            """() => {
                const kb=document.getElementById('chatKb');
                kb.innerHTML='<option value="">默认知识库</option><option value="7">产品库（3 篇）</option>';
                kb.value='7';
                const st=document.getElementById('chatStrategy');
                st.innerHTML='<option value="none">不做加工</option><option value="mmr">MMR</option>';
                st.value='mmr';
                document.getElementById('chatTopK').value='10';
                document.getElementById('ragToggle').checked=true;
                chatSyncRagState();
                document.getElementById('chatInput').value='问题';
            }"""
        )
        # 第 164 轮起，欢迎态发送会另开页面（D67）；这条用例测的是「请求里带什么参数」，
        # 走的是被带过来的那一句的内联路径（__afInlineAsk），与新页面里的发送完全同一条。
        page.evaluate("async () => { window.__afInlineAsk=true; await doSend(); window.__afInlineAsk=false; }")
        payload = page.evaluate("() => window.__lastChatPayload")
        assert payload.get("kb_id") == 7, f"kb_id 没有随请求发出：{payload}"
        assert payload.get("options") == {"top_k": 10, "strategy": "mmr"}, (
            f"检索参数不是页面选的值：{payload.get('options')}"
        )
        assert payload.get("query") == "问题"

    def test_sources_and_meta_stay_inside_the_answer(self, browser_page):
        page, _ = browser_page
        page.evaluate(_CHAT_API_STUB)
        page.evaluate(_CHAT_STREAM_RAG)
        self._open_chat(page)
        page.evaluate(
            """async () => {
                document.getElementById('ragToggle').checked=true;
                chatSyncRagState();
                document.getElementById('chatInput').value='问题';
                // 第 164 轮起欢迎态发送会另开页面（D67）；这些用例测的是请求参数，
                // 走「被带过来的那一句」的内联路径 —— 与新页面里的发送是同一条代码。
                window.__afInlineAsk=true;
                await doSend();
                window.__afInlineAsk=false;
            }"""
        )
        counts = page.evaluate(
            """() => {
                const m=document.querySelector('#chatBody .msg.bot[data-hidx]');
                const orphan=document.querySelectorAll('#chatBody > .srcbox').length;
                return {sources: m?m.querySelectorAll('.srcbox .src').length:-1, orphan:orphan};
            }"""
        )
        assert counts["sources"] == 2, f"来源没有挂在回答里：{counts}"
        assert counts["orphan"] == 0, "来源仍被追加成面板末尾的游离节点"
        meta = page.evaluate(
            "() => document.querySelector('#chatBody .msg.bot[data-hidx] .mmeta').innerText"
        )
        assert "向量检索" in meta and "策略 mmr" in meta, f"检索方式没写清楚：{meta!r}"
        assert "候选不足" in meta, f"降级说明被吞了：{meta!r}"
        explain = page.evaluate(
            "() => document.querySelector('#chatBody .msg.bot .srcbox .src').innerText"
        )
        assert "越小越相似" in explain, f"向量距离被写成了「相关度」：{explain!r}"

    def test_rag_off_disables_controls_and_sends_plain_messages(self, browser_page):
        page, _ = browser_page
        page.evaluate(_CHAT_API_STUB)
        page.evaluate(_CHAT_STREAM_RAG)
        self._open_chat(page)
        page.evaluate(
            """async () => {
                document.getElementById('ragToggle').checked=false;
                chatSyncRagState();
                document.getElementById('chatInput').value='问题';
                // 第 164 轮起欢迎态发送会另开页面（D67）；这些用例测的是请求参数，
                // 走「被带过来的那一句」的内联路径 —— 与新页面里的发送是同一条代码。
                window.__afInlineAsk=true;
                await doSend();
                window.__afInlineAsk=false;
            }"""
        )
        disabled = page.evaluate("() => [...document.querySelectorAll('.rag-opt')].map(e=>e.disabled)")
        assert disabled and all(disabled), f"RAG 关闭时检索控件仍可改：{disabled}"
        payload = page.evaluate("() => window.__lastChatPayload")
        assert "messages" in payload and "kb_id" not in payload and "options" not in payload, (
            f"未开 RAG 仍带了检索参数：{payload}"
        )

    def test_saved_settings_come_back_after_reload(self, browser_page):
        page, _ = browser_page
        page.evaluate(
            """() => {
                localStorage.setItem('af-chat-retrieval',
                    JSON.stringify({kb:'9',strategy:'rerank',top:'3'}));
                window.api = async (url) => {
                    const u=String(url);
                    if (u.includes('/api/knowledge-base/bases')) {
                        return {status:'success', data:{items:[
                            {id:1,name:'通用库',is_default:true,doc_count:0},
                            {id:9,name:'产品库',is_default:false,doc_count:3}]}};
                    }
                    if (u.includes('retrieval-strategies')) {
                        return {status:'success', data:{items:[
                            {key:'none',name:'不做加工'},{key:'rerank',name:'重排'}]}};
                    }
                    return {status:'success', data:{}};
                };
            }"""
        )
        page.evaluate("async () => { await loadChatRetrieval(); }")
        got = page.evaluate(
            """() => ({
                kb: document.getElementById('chatKb').value,
                strategy: document.getElementById('chatStrategy').value,
                top: document.getElementById('chatTopK').value,
                firstLabel: document.getElementById('chatKb').options[0].textContent,
                firstValue: document.getElementById('chatKb').options[0].value,
                values: [...document.getElementById('chatKb').options].map(o=>o.value),
            })"""
        )
        assert got["kb"] == "9", f"上次选的知识库没有恢复：{got}"
        assert got["strategy"] == "rerank", f"上次选的策略没有恢复：{got}"
        assert got["top"] == "3", f"上次选的条数没有恢复：{got}"
        assert got["firstValue"] == "", "「默认知识库」选项的值不是空（空值才等于不传 kb_id）"
        assert "默认知识库" in got["firstLabel"], f"默认项的措辞不对：{got['firstLabel']!r}"
        assert "通用库" in got["firstLabel"], (
            f"默认项没有点名它是哪一个库：{got['firstLabel']!r}"
        )
        assert got["values"] == ["", "9"], (
            f"默认库在列表里又出现了一次（同一个集合列两遍）：{got['values']}"
        )
        # 本用例把 window.api 换成了桩；不还原会串到后面所有用例
        page.evaluate("() => { window.api = window.__realApi; }")

    def test_changing_a_control_is_remembered(self, browser_page):
        """改了一次选择就要记住——否则用户每次进来都得重选一遍。"""
        page, _ = browser_page
        raw = page.evaluate(
            """() => {
                localStorage.removeItem('af-chat-retrieval');
                const kb=document.getElementById('chatKb');
                kb.innerHTML='<option value="">默认知识库</option><option value="5">库五</option>';
                kb.value='5';
                kb.dispatchEvent(new Event('change'));
                const st=document.getElementById('chatStrategy');
                st.innerHTML='<option value="none">不做加工</option>';
                st.value='none';
                const tk=document.getElementById('chatTopK');
                tk.value='10';
                tk.dispatchEvent(new Event('change'));
                const out=localStorage.getItem('af-chat-retrieval');
                localStorage.removeItem('af-chat-retrieval');
                return out;
            }"""
        )
        assert raw, "改了检索设置没有落盘（下次进来又回到默认值）"
        assert json.loads(raw) == {"kb": "5", "strategy": "none", "top": "10"}, (
            f"落盘的内容不是页面上选的：{raw}"
        )


# --------------------------------------------------------------------------- #
# 第 9 轮：演示文稿（PPT）模块 §8 走查
# --------------------------------------------------------------------------- #
class TestApiErrorShape:
    """前端的通用请求助手必须读懂后端**两种**错误形状。

    后端有两套：
    - 领域异常（``ExceptionFactory.*``）→ ``{status, code, message}``
    - ``HTTPException``                 → ``{detail}``

    只读 ``detail`` 会把前者的真实原因整个丢掉、退化成 ``statusText``，
    界面上就只剩一句「Bad Request」。这是端到端抽读发现的：
    服务端明明写清了「模型服务网关等待模型响应超时（HTTP 504）」，
    用户看到的却是「Bad Request」。
    """

    def test_api_helper_reads_message(self):
        src = _code_only(_read_index())
        m = re.search(r"async function api\(url,opt=\{\}\)\{(.*?)\n\}", src, re.S)
        assert m, "找不到 api()"
        body = m.group(1)
        assert "body.message" in body, "api() 没有读 message —— 领域异常的真实原因会被丢掉"
        assert "body.detail" in body, "api() 没有读 detail —— HTTPException 的原因会被丢掉"

    def test_no_site_only_reads_detail(self):
        """不许再有「只读 detail」的响应处理点。"""
        src = _code_only(_read_index())
        offenders = re.findall(r"throw new Error\(\s*\(?\s*\w+\.detail\s*\|\|", src)
        assert not offenders, f"仍有只读 detail 的地方（会退化成 statusText）：{offenders}"

    def test_domain_error_message_reaches_the_ui(self, browser_page):
        """端到端：后端返回领域异常时，界面要显示 message 而不是 Bad Request。"""
        page, _ = browser_page
        page.evaluate(
            """async () => {
                window.api = window.__realApi;   // 还原真实实现（前面的用例换过桩）
                window.fetch = async () => new Response(
                    JSON.stringify({status:'error', code:1000,
                        message:'模型服务网关等待模型响应超时（HTTP 504）。请稍后重试。'}),
                    {status: 400, statusText: 'Bad Request',
                     headers: {'Content-Type':'application/json'}});
                window.__msg = '';
                try { await post('/api/ppt/generate', {topic:'x'}); }
                catch (e) { window.__msg = e.message; }
            }"""
        )
        msg = page.evaluate("() => window.__msg")
        assert "超时" in msg, f"领域异常的 message 没有传到界面：{msg!r}"
        assert "Bad Request" not in msg, f"退化成 statusText 了：{msg!r}"


class TestPptListContract:
    """演示文稿列表的契约：能看出「被截断了」，失败不伪装成空。"""

    def test_frontend_requests_upper_limit(self):
        """请求必须用接口上限 500，不落回默认 100 条（静默截断）。"""
        src = _code_only(_read_index())
        assert "const PP_LIST_LIMIT=500;" in src, "列表上限没有单一命名来源"
        assert "`/api/ppt/list?limit=${PP_LIST_LIMIT}`" in src, (
            "列表请求没用 PP_LIST_LIMIT，会落回后端默认的 100 条"
        )

    def test_backend_reports_truncation(self):
        """后端必须给出 has_more，否则调用方无从判断是否被截断。"""
        from fastapi.testclient import TestClient

        from app.main import app

        with TestClient(app) as c:
            d = c.get("/api/ppt/list?limit=5").json()["data"]
            assert {"items", "total", "limit", "offset", "has_more"} <= set(d), f"列表响应字段不全：{sorted(d)}"
            assert d["limit"] == 5

    def test_frontend_surfaces_truncation(self):
        """被截断时界面要如实说「仅加载最新的 N 份」。"""
        src = _read_index()
        assert "仅加载最新的" in src, "列表被截断时没有提示，用户会把「少了几条」当成「就这么多」"

    def test_list_failure_sets_meta_too(self):
        """列表加载失败时，元信息行不能停在「加载中…」。"""
        src = _code_only(_read_index())
        m = re.search(r"async function ppLoad\(\)\{(.*?)\n\}", src, re.S)
        assert m, "找不到 ppLoad"
        body = m.group(1)
        assert "ppListError" in body, "没有记录失败原因"
        assert "$('ppMeta')" in body, "失败分支没有更新元信息行"
        catch = body[body.index("catch"):]
        assert "$('ppMeta')" in catch, "元信息行只在成功分支更新——失败时会永远停在「加载中…」"


class TestPptEditSafety:
    """编辑器里的「失败不许伪装成功」。"""

    def test_save_reports_success(self):
        """ppSave 必须返回成败，供预览判断能不能继续。"""
        src = _code_only(_read_index())
        m = re.search(r"window\.ppSave=async\(\)=>\{(.*?)\n\};", src, re.S)
        assert m, "找不到 ppSave"
        body = m.group(1)
        assert "return true" in body and "return false" in body, "ppSave 没有区分成败"

    def test_preview_aborts_when_save_fails(self):
        """保存失败就不能打开预览——否则用户看到的是上一次保存的旧内容。

        断言「保存的返回值被用来提前返回」这个**意图**，而不是某个具体写法：
        写死 `if(!await ppSave())return` 会因为空格/换行差异误报。
        """
        src = _code_only(_read_index())
        m = re.search(r"window\.ppPreview=async\(\)=>\{(.*?)\n\};", src, re.S)
        assert m, "找不到 ppPreview"
        body = m.group(1)
        assert re.search(r"await\s+ppSave\(\)", body), "预览前没有保存"
        assert re.search(r"if\s*\(\s*!\s*await\s+ppSave\(\)\s*\)\s*return", body), "保存失败仍然继续打开预览"

    def test_export_uses_download_not_popup(self):
        """「导出 HTML」要落成文件，且不能依赖弹窗（被拦截就静默失败）。"""
        src = _code_only(_read_index())
        m = re.search(r"function ppDownload\(id\)\{(.*?)\n\}", src, re.S)
        assert m, "找不到 ppDownload"
        body = m.group(1)
        assert "download=1" in body, "导出没有请求附件下载"
        assert "createElement('a')" in body, "导出没有用 <a download> 触发"
        # 导出入口必须走 ppDownload
        for fn in ("ppExportById", "ppExport"):
            m2 = re.search(rf"window\.{fn}=([^\n]*)\n", src)
            assert m2 and "ppDownload" in m2.group(1), f"{fn} 没有走 ppDownload"

    def test_preview_reports_blocked_popup(self):
        """弹窗被拦截时必须说话，不能点了没反应。"""
        src = _code_only(_read_index())
        m = re.search(r"window\.ppPreview=async\(\)=>\{(.*?)\n\};", src, re.S)
        assert m
        assert "if(!w)" in m.group(1), "没有检查 window.open 的返回值（被拦截时是 null）"

    def test_edit_failure_does_not_show_stale_content(self):
        """打开失败不能继续显示上一份文稿的内容。"""
        src = _code_only(_read_index())
        m = re.search(r"window\.ppEdit=async id=>\{(.*?)\n\};", src, re.S)
        assert m, "找不到 ppEdit"
        body = m.group(1)
        catch = body[body.index("}catch(e){"):]
        assert "载入失败" in catch, "打开失败时没有把标题改成失败态"
        assert "errBox" in catch, "打开失败时没有在正文区给出失败提示与重试"

    def test_delete_slide_tells_user_how_to_undo(self):
        """删除不弹确认，就必须告诉用户怎么退回去。"""
        src = _code_only(_read_index())
        m = re.search(r"window\.ppDelSlide=i=>\{(.*?)\n\};", src, re.S)
        assert m, "找不到 ppDelSlide"
        assert "撤销" in m.group(1), "删除后没有提示可撤销"

    def test_generate_has_progress_and_cancel(self):
        """生成可能等几十秒，必须有秒数与取消入口。"""
        src = _code_only(_read_index())
        assert "ppCancelGenerate" in src, "没有取消入口"
        m = re.search(r"window\.ppGenerate=async\(\)=>\{(.*?)\n\};", src, re.S)
        assert m, "找不到 ppGenerate"
        body = m.group(1)
        assert "AbortController" in body, "取消没有真正中止请求"
        assert "ppGenSec" in body, "没有显示已等待秒数"


class TestPptBehaviorInBrowser:
    """在真实浏览器里验证上面几条的**行为**，而不只是代码长什么样。"""

    @staticmethod
    def _open_ppt(page):
        page.evaluate("() => showPage('ppt')")
        page.wait_for_function(
            "() => typeof pages !== 'undefined' && pages.ppt && pages.ppt.inited === true",
            timeout=15000,
        )
        page.wait_for_function("() => !!document.getElementById('ppSlides')", timeout=15000)
        page.wait_for_timeout(200)

    def test_list_failure_not_stuck_on_loading(self, browser_page):
        page, _ = browser_page
        self._open_ppt(page)
        page.evaluate(
            """async () => {
                window.api = async () => { throw new Error('服务不可用'); };
                await ppLoad();
            }"""
        )
        meta = page.inner_text("#ppMeta")
        tb = page.inner_text("#ppGrid")
        assert "加载中" not in meta, f"失败后元信息行仍停在加载中：{meta!r}"
        assert "加载失败" in tb, f"表格没有给出失败态：{tb!r}"
        assert "暂无演示文稿" not in tb, "把「没取到」说成了「没有数据」"

    def test_list_truncation_is_disclosed(self, browser_page):
        page, _ = browser_page
        self._open_ppt(page)
        page.evaluate(
            """async () => {
                window.api = async () => ({status:'success', data:{
                    items:[{id:1,title:'甲',slide_count:2,theme:'blue',created_at:'2026-01-01'}],
                    total:130, limit:500, offset:0, has_more:true}});
                await ppLoad();
            }"""
        )
        meta = page.inner_text("#ppMeta")
        assert "130" in meta, f"没有显示真实总数：{meta!r}"
        assert "仅加载最新的 1 份" in meta, f"被截断却没有说明：{meta!r}"

    def test_preview_does_not_open_when_save_fails(self, browser_page):
        page, _ = browser_page
        self._open_ppt(page)
        opened = page.evaluate(
            """async () => {
                window.__opened = [];
                window.open = u => { window.__opened.push(String(u)); return {}; };
                ppCurrent = {id: 42, slides: [{title:'x', points: [], notes: ''}]};
                document.getElementById('ppEditCard').style.display = 'block';
                ppRenderSlides();
                window.api = async () => { throw new Error('保存失败'); };
                await ppPreview();
                return window.__opened;
            }"""
        )
        assert opened == [], f"保存失败却仍然打开了预览（内容是旧的）：{opened}"

    def test_preview_opens_when_save_succeeds(self, browser_page):
        page, _ = browser_page
        self._open_ppt(page)
        opened = page.evaluate(
            """async () => {
                window.__opened = [];
                window.open = u => { window.__opened.push(String(u)); return {}; };
                ppCurrent = {id: 42, slides: [{title:'x', points: [], notes: ''}]};
                document.getElementById('ppEditCard').style.display = 'block';
                ppRenderSlides();
                window.api = async () => ({status:'success', data:{id:42, slides: ppCurrent.slides}});
                await ppPreview();
                return window.__opened;
            }"""
        )
        assert len(opened) == 1 and "/api/ppt/42/export" in opened[0], f"保存成功却没打开预览：{opened}"

    def test_blocked_popup_is_reported(self, browser_page):
        page, _ = browser_page
        self._open_ppt(page)
        t = page.evaluate(
            """async () => {
                window.open = () => null;   // 模拟被弹窗拦截
                ppCurrent = {id: 42, slides: []};
                document.getElementById('ppEditCard').style.display = 'block';
                ppRenderSlides();
                window.api = async () => ({status:'success', data:{id:42, slides: []}});
                await ppPreview();
                return document.getElementById('toast').textContent;
            }"""
        )
        assert "拦截" in t, f"弹窗被拦截时没有提示：{t!r}"

    def test_delete_slide_gives_feedback(self, browser_page):
        page, _ = browser_page
        self._open_ppt(page)
        r = page.evaluate(
            """() => {
                ppCurrent = {id: 1, slides: [
                    {title:'第一页', points: [], notes: ''},
                    {title:'第二页', points: [], notes: ''}]};
                document.getElementById('ppEditCard').style.display = 'block';
                ppRenderSlides();
                ppDelSlide(0);
                return {n: ppCurrent.slides.length,
                        toast: document.getElementById('toast').textContent,
                        dom: document.querySelectorAll('#ppSlides .item').length};
            }"""
        )
        assert r["n"] == 1 and r["dom"] == 1, f"删除后界面与数据不一致：{r}"
        assert "撤销" in r["toast"], f"删除没有任何反馈：{r['toast']!r}"


class TestContentSoftParamDedup:
    """语气/篇幅这类「软参数」不能和模板自己声明的同名变量打架（第 12 轮）。

    改之前：12 个内置模板里有 3 个把「语气」「篇幅」写进了 ``variables``，
    正文里就有「语气要求：{{语气}}」；前端底部又各有一个同名下拉。
    两边都会进提示词，模型同时收到两条互相矛盾的指令。实测渲染结果：

        语气要求：活泼幽默
        篇幅要求：简短（100 字内）
        ...
        补充要求：语气：专业严谨；篇幅：详细（600 字以上）。
    """

    def _render(self, tpl_id, tone="专业严谨", length="详细（600 字以上）"):
        from app.api.content_api import _build_user_prompt
        from app.content.templates import get_template

        tpl = get_template(tpl_id)
        assert tpl, f"模板不存在: {tpl_id}"
        values = {v: "值" for v in tpl["variables"]}
        return _build_user_prompt(tpl, values, tone, length), tpl

    def test_declared_soft_param_not_appended(self):
        """模板声明了「语气」「篇幅」→ 一个都不许再追加。"""
        text, tpl = self._render("social_post")
        assert "语气" in tpl["variables"] and "篇幅" in tpl["variables"]
        assert "补充要求" not in text, f"social_post 仍追加了软参数：{text}"
        assert "专业严谨" not in text
        assert "详细（600 字以上）" not in text

    def test_undeclared_soft_param_still_appended(self):
        """模板没声明 → 软参数照旧追加（别把功能一起修没了）。"""
        text, tpl = self._render("ad_slogan")
        assert "语气" not in tpl["variables"]
        assert "补充要求：语气：专业严谨；篇幅：详细（600 字以上）。" in text

    def test_partial_overlap_skips_only_the_overlapping_one(self):
        """只声明了「篇幅」时，「语气」仍应作为软参数追加。"""
        text, tpl = self._render("article_outline")
        assert "篇幅" in tpl["variables"] and "语气" not in tpl["variables"]
        assert "补充要求：语气：专业严谨。" in text, text
        assert "详细（600 字以上）" not in text

    def test_no_template_ever_gets_duplicate_instructions(self):
        """全量内置模板扫一遍——这是本轮的核心守卫，新增模板也不会漏。

        这里不走 HTTP（本文件没有 client fixture），直接读内置模板表；
        自定义模板走的是同一个 ``_build_user_prompt``，逻辑是通用的。
        """
        from app.api.content_api import _build_user_prompt
        from app.content.templates import list_templates

        templates = list_templates()
        assert templates
        for tpl in templates:
            values = {v: "值" for v in tpl["variables"]}
            text = _build_user_prompt(tpl, values, "专业严谨", "详细（600 字以上）")
            if "语气" in tpl["variables"]:
                assert "专业严谨" not in text, f"{tpl['id']} 的「语气」被说了两遍：{text}"
            if "篇幅" in tpl["variables"]:
                assert "详细（600 字以上）" not in text, f"{tpl['id']} 的「篇幅」被说了两遍：{text}"

    def test_placeholder_also_counts_as_declared(self):
        """变量表漏登记、但正文里写了占位符，同样不许再追加。"""
        from app.api.content_api import _build_user_prompt

        tpl = {"id": "x", "name": "x", "prompt": "写一段。语气：{{语气}}", "variables": []}
        text = _build_user_prompt(tpl, {"语气": "活泼幽默"}, "专业严谨", None)
        assert "专业严谨" not in text
        assert "活泼幽默" in text


class TestContentGenerationUI:
    """「模板生成」+「生成记录」两个页面的守卫（第 12 轮）。

    这几条缺陷都是**只有真跑页面才看得见**的：单测各自都过，
    问题出在「界面 → 接口 → 用户看到什么」这条链上。
    """

    @staticmethod
    def _html() -> str:
        return _read_index()

    @staticmethod
    def _fn(html: str, sig: str) -> str:
        """截出以 sig 开头、到行首 ``}`` 为止的函数体。"""
        i = html.index(sig)
        return html[i : html.index("\n}", i)]

    def test_stop_button_is_hidden_after_generation(self):
        """停止按钮用完必须收回——否则它一直挂着，点了什么也不会发生。"""
        body = self._fn(self._html(), "window.ctGenerate=async()=>{")
        assert "ctStopBtn" in body, "生成流程没有引用停止按钮"
        fin = body[body.index("}finally{") :]
        assert "ctStopBtn" in fin and "display='none'" in fin, (
            "finally 里没有收回停止按钮：生成结束后它会一直留在界面上"
        )
        assert "__ctAbort=null" in fin, "中断句柄没清空，会留下过期的 AbortController"

    def test_soft_param_dropdown_switches_by_template(self):
        """同名下拉必须按模板是否声明来切换语义，否则就是两套输入各说各话。"""
        html = self._html()
        assert "ctSoftDeclared" in html, "没有「模板是否声明了该变量」的判断"
        assert "ctSyncSoftParams" in html, "选模板时没有同步下拉的语义"
        gen = self._fn(html, "window.ctGenerate=async()=>{")
        assert "ctSoftDeclared('语气')" in gen and "ctSoftDeclared('篇幅')" in gen, (
            "生成时没按模板声明与否决定发不发软参数"
        )
        sel = self._fn(html, "window.ctSelect=id=>{")
        assert "ctSyncSoftParams()" in sel, "ctSelect 里没有同步下拉语义"

    def test_record_list_failure_clears_stats_and_pager(self):
        """加载失败时统计与分页必须一起进失败态。

        只换表格的话，上面还挂着上一次的「共 N 条」、下面还留着可点的分页条，
        界面在说谎——用户以为加载成功了。
        """
        body = self._fn(self._html(), "async function crLoad(append){")
        catch = body[body.index("}catch(e){") :]
        assert "crMeta" in catch, "失败分支没有把统计改成失败态（会留着旧数字）"
        assert "crMore" in catch, "失败分支没有清掉分页条（会留下可点的假分页）"
        assert "errBox(" in catch, "失败分支没有给出失败原因"

    # 第 186 轮：「我的报告」按参考站只留 标题/最近编辑/操作 三列，
    # 勾选列与批量删除随列一起撤掉 —— 原来那三条关于「勾选状态 / 批量条 / 批量删除」
    # 的判据失去被测对象，删掉而不是留着空跑。

    def test_record_copy_uses_the_real_field_name(self):
        """详情接口只返回 output，前端不该再留 d.content 这种历史名字。"""
        body = self._fn(self._html(), "window.crCopy=async id=>{")
        # 先剥掉注释再断言：上一版直接找子串 "d.content"，结果被
        # 「// 原来写成 d.content||d.output」这句说明性注释绊倒——
        # 守卫要盯**代码**，不能连注释一起算（同 _code_only 的由来）。
        code = _code_only(body)
        assert "d.content" not in code, "crCopy 仍在读不存在的 content 字段"
        assert "d.output" in code, "crCopy 没有读真正的正文字段"

    def test_generation_result_links_to_the_record(self):
        """生成完给出的「记录 #N」要能点进去，否则只是一个没人用的数字。"""
        html = self._html()
        assert "ctOpenRecord" in html, "记录号不可点击，出口是断的"
        gen = self._fn(html, "window.ctGenerate=async()=>{")
        assert "ctOpenRecord(" in gen, "生成完成的事件里没有挂上跳转"

    def test_no_dead_placeholder_elements(self):
        """页面上不留「声明了但从不写入」的元素。"""
        html = self._html()
        assert 'id="crMsg"' not in html, "crMsg 是死元素（声明了但没人写）"

    def test_template_library_failure_offers_retry(self):
        """模板库是这一页的唯一入口，失败后必须能重试。

        页面 init 只跑一次（``p.inited`` 在 init 之前就置真了），
        失败后不刷新整页就再也回不来——没有重试按钮就是死路一条。
        """
        body = self._fn(self._html(), "async function ctLoad(){")
        catch = body[body.index("}catch(e){") :]
        assert "errBox(e,'重试'" in catch or 'errBox(e, "重试"' in catch, (
            "模板库加载失败没有重试入口"
        )
        assert "ctCount" in catch, "模板库加载失败后没清掉计数，会留一个假数字"

    def test_empty_record_list_has_an_exit(self):
        """记录为空时要告诉用户下一步去哪，而不是只丢一句「暂无」。"""
        body = self._fn(self._html(), "async function crLoad(append){")
        assert "还没有生成记录" in body, "空态文案缺失"
        assert "showPage('content')" in body, "空态没有出口按钮（用户不知道下一步做什么）"
        assert "该分类下暂无记录" in body, "按分类筛选为空时应与「一条都没有」区分开"


class TestReportWorkbenchWiring:
    """参照图上的每个控件都必须真的接通（第 125 轮）。

    这一页重做时最容易出的事故是「长得像、点了没反应」：加一个下拉、
    把值只收在界面里，或把 FormData 交给一个只会 JSON.stringify 的助手。
    每条用例都对应一个真实出口（后端字段 / 接口 / localStorage）。
    """

    @staticmethod
    def _html() -> str:
        return _code_only(_read_index())

    @staticmethod
    def _fn(html: str, sig: str) -> str:
        i = html.index(sig)
        return html[i : html.index("\n}", i)]

    def test_every_fixed_field_is_sent_to_the_backend(self):
        """固定项不是装饰：五个控件都要出现在生成请求体里。"""
        gen = self._fn(self._html(), "window.ctGenerate=async()=>{")
        for marker, why in (
            ("title:", "标题"),
            ("outline:", "写作要点"),
            ("language:", "输出语言"),
            ("format:fmtName", "文本格式"),
            ("kb_ids:", "引用素材"),
        ):
            assert marker in gen, f"「{why}」只收在界面上，没有发给后端"

    def test_format_dropdown_has_builtin_presets(self):
        """新装的系统里下拉不能只有「默认格式」——「公文格式」要开箱可用。"""
        html = self._html()
        assert "WR_FMT_PRESETS" in html
        assert "公文格式" in html and "通用文稿" in html
        assert "preset:" in html, "内置格式没有作为选项拼进下拉"

    def test_save_button_writes_the_edited_draft_back(self):
        html = self._html()
        save = self._fn(html, "window.ctSaveDoc=async()=>{")
        assert "/api/content/records/" in save and "put(" in save
        assert "ctRecordId" in save, "保存没有瞄准本次生成的记录"
        gen = self._fn(html, "window.ctGenerate=async()=>{")
        assert "ctSaveBtn" in gen and "disabled=false" in gen, (
            "生成完成后没有启用「保存」，按钮永远是灰的"
        )

    def test_export_produces_a_markdown_file(self):
        exp = self._fn(self._html(), "window.ctExport=()=>{")
        assert "Blob" in exp and ".md" in exp and "download" in exp

    def test_zoom_prototype_and_notes_have_real_effects(self):
        html = self._html()
        assert "function ctApplyZoom" in html and "zoom" in self._fn(html, "function ctApplyZoom")
        proto = self._fn(html, "window.ctToggleProto=()=>{")
        assert "contentEditable" in proto and "ctCurrent.prompt" in proto, (
            "原型模式没有把模板提示词摆出来"
        )
        note = self._fn(html, "function ctNoteSave(){")
        assert "localStorage.setItem" in note, "备注没有落盘"
        assert "ctClearVars(" in html, "「清空记忆值」没有入口（ctClearVars 成了死函数）"

    def test_reuse_restores_every_field(self):
        """「复用参数」要回到每个格子：标题/要点/语言/格式/素材都不能丢。"""
        html = self._html()
        reuse = self._fn(html, "window.ctReuse=async(")
        for marker in ("p.title", "p.outline", "p.language", "p.format", "p.kb_ids", "p.tone", "p.length"):
            assert marker in reuse, f"复用参数漏了 {marker}"
        cr = self._fn(html, "window.crReuse=async id=>{")
        assert "ctReuse(" in cr, "生成记录页没有调用新的复用入口"
        assert "ctLength" not in html, "旧版「篇幅」下拉已不存在，仍在引用它（复用时会抛错）"

    def test_kb_commit_failure_leaves_content_generation_alone(self):
        """知识库「确认入库」失败时去清 __ctAbort / 藏 ctStopBtn 是串了页。

        这两行会让正在生成的报告失去「停止」按钮，而原因完全无关。
        """
        body = self._fn(self._html(), "window.kbPreviewCommit=async()=>{")
        assert "ctStopBtn" not in body and "__ctAbort" not in body


class TestFormDataUploadWiring:
    """上传必须真的发 multipart（第 125 轮取证）。

    取证：``api()`` 无条件加 ``Content-Type: application/json``，``post()``
    无条件 ``JSON.stringify`` —— FormData 被序列化成 ``{}``。4 处调用里
    有 2 处是真上传（知识库页、文件分析页），它们**从来没有成功过**；
    调用方还写着 ``{raw:true}``，以为能关掉序列化，而这个开关从未被读过。
    同一轮「报告生成」页的「上传本地文件」也走这条路，所以必须一起修。
    """

    def test_api_passes_formdata_through(self):
        src = _code_only(_read_index())
        api = src[src.index("async function api(") :]
        api = api[: api.index("\n}")]
        assert "opt.body instanceof FormData" in api, "api() 还是无差别按 JSON 发"
        assert api.index("instanceof FormData") < api.index("await fetch("), (
            "FormData 判定必须在发请求之前"
        )
        assert "{'Content-Type':'application/json',...(opt.headers||{})}" in api, (
            "JSON 分支的 Content-Type 不该牵连表单请求"
        )
        assert "afAuthHeaders(" in api

    def test_post_does_not_stringify_formdata(self):
        src = _code_only(_read_index())
        line = next(x for x in src.split("\n") if x.startswith("const post="))
        assert "instanceof FormData" in line, "post() 仍会把 FormData 序列化成 JSON"
        assert line.index("instanceof FormData") < line.index("JSON.stringify")

    def test_raw_switch_is_gone(self):
        src = _code_only(_read_index())
        assert "raw:true" not in src and "raw: true" not in src, (
            "还在传从未被读取的 {raw:true} —— 参数被丢掉，调用方的意图成了注释"
        )

    def test_kb_uploads_carry_the_selected_knowledge_base(self):
        src = _code_only(_read_index())
        mt = src[src.index("window.mtUpload=async()=>{") :]
        mt = mt[: mt.index("\n}")]
        assert "kb_id=" in mt, "知识库页上传没把所选库带上（服务端只认 query 参数）"
        ref = src[src.index("window.ctDoUploadRef=async()=>{") :]
        ref = ref[: ref.index("\n}")]
        assert "kb_id=" in ref and "instanceof FormData" not in ref, (
            "报告生成页的「上传本地文件」没有把落库位置带上"
        )

    def test_file_analysis_ingests_real_file_bytes(self):
        """文件分析页的「入库」原先发 paths/text 表单字段，接口只收文件 —— 422。"""
        src = _code_only(_read_index())
        ins = src[src.index("window.flDoToKb=async") :]
        ins = ins[: ins.index("\n}")]
        assert "new File(" in ins, "没有构造可上传的文件对象（服务端只收 UploadFile）"
        assert "paths" not in ins, "仍在发 paths 这个接口从未接收过的字段"
        assert "link-kb" in ins, "上传成功后没有回写关联"


class TestModelManagementUI:
    """「模型管理」六页的界面守卫（第 13 轮 §8 走查）。

    这一轮的缺陷有个共同点：**能力在，入口不在**，或**两个地方各说各话**。
    crumb 上写着「连通性 · 服务化清单」，界面上却一个按钮都没有；
    切换接口回了 applied/env_only，界面却只弹一句「已切换」。
    静态断言只看得到字符串在不在，这类「承诺了但没接上」必须专门守。
    """

    @staticmethod
    def _html() -> str:
        return _read_index()

    @staticmethod
    def _fn(html: str, sig: str) -> str:
        i = html.index(sig)
        return html[i : html.index("\n}", i)]

    def test_switching_offers_a_picker(self):
        """空态要给出口：没有配置时得告诉用户去哪儿加，而不是只说「暂无」。"""
        body = self._html()
        # 第 196 轮：整页照参考站改成「添加模型 + 卡片」，空态文案随之改成「暂无模型」。
        # 判据要盯**空态那一句**：光有「添加模型」四个字不算数——工具条上本来就有这个按钮，
        # 空态里只写「暂无模型」不给出路，用户照样不知道去哪儿加（M49 就是这么漏的）。
        m = re.search(r"emptyBox\('暂无模型',\s*'([^']*)'\)", body)
        assert m, "模型配置页的空态没有带说明（只有一句「暂无模型」）"
        assert "添加模型" in m.group(1), f"空态没告诉用户去哪儿加：{m.group(1)!r}"

    def test_new_config_requires_kinds(self):
        """类型清单是新增配置的前置条件，没拿到就不该让人填表。

        否则类型下拉是空的，保存时 kind 传空串、接口报错，
        用户只看到「保存失败」，不知道该去重试类型清单。
        """
        html = self._html()
        assert "mpKindsReady" in html, "没有「类型清单是否就绪」的判断"
        for sig in ("window.mpNew=()=>{", "window.mpEdit=id=>{"):
            body = self._fn(html, sig)
            assert "mpKindsReady()" in body, f"{sig} 没有做类型清单前置校验"

    def test_metrics_failure_is_not_reported_as_no_selection(self):
        """「指标没加载出来」和「你没勾指标」是两件事，不能报同一句话。

        报错指错方向比报错更糟：用户会反复去勾选，而真正该做的是重试。
        """
        # 必须先去注释再比顺序：这条检查的说明文字里就引用了「请至少选择一个指标」，
        # 不去注释的话 index() 会命中注释，守卫被自己的注释骗过去。
        body = _code_only(self._fn(self._html(), "window.meCreate=async()=>{"))
        assert "meMetricsList.length" in body, "meCreate 没有先判断指标清单是否加载出来"
        # 第 201 轮：表单照参考站去掉了指标勾选（按数据集默认指标跑），
        # 所以「报错指错方向」这件事换成判「未能加载」这句话本身在不在、以及它排在数据集校验之前。
        assert "评测指标未能加载" in body, "指标没加载出来时没有说「未能加载」"
        assert body.index("评测指标未能加载") < body.index("请先选择评测数据集"), (
            "顺序反了：先报「请选择数据集」再判断清单，等于没判断"
        )

    def test_polling_stops_when_leaving_the_page(self):
        """轮询必须登记离开清理，否则切走后每 2.5 秒仍在发请求。

        这些请求用户完全看不到，却照样计入限流配额——限流事故里正是
        这类「看不见的请求」叠加把配额耗光的。
        """
        html = self._html()
        assert "registerLeaveCleanup" in html, "没有「离开页面时清理」的登记机制"
        assert "LEAVE_CLEANUP[from]" in html, (
            "没有调用离开清理（第 24 轮起收敛到 afLeaveOk，唯一来源是 curPageId）"
        )
        assert "async function afLeaveOk()" in html, "「离开当前页」没有唯一入口"
        # 三条换页路径都必须走它（正常切页 / 页面不存在 / 无权限）——
        # 各写一份迟早分叉，漏掉一条就等于「这条路上未保存的编辑会被静默丢弃」。
        # 第 50 轮从 2 涨到 3：新增了「页面存在但当前角色看不见」这条路径。
        assert html.count("!await afLeaveOk()") == 3, (
            "afLeaveOk 的调用点不是 3 处（正常切页 + 页面不存在 + 无权限）"
        )
        assert "registerLeaveCleanup('modelEval',meLeave)" in html, (
            "模型评测页的轮询没有登记清理"
        )
        # 清理要同时「停表」与「记下已经走了」。
        # 只停表的话，离开时若还有一次请求在途，它回来会把轮询重新拉起来
        # （第 25 轮实测：`meStopPoll()` 确实执行了，700ms 后定时器又在了）。
        # 断言的是**意图**，不是某个函数名——原来这里绑的是 `meStopPoll`，
        # 改成 `meLeave` 之后它就失效了。
        assert "function meLeave()" in html and "meAway=true" in html, (
            "离开清理没有记下「已经走了」，一个迟到的响应就会把轮询拉起来"
        )
        # 启停都要走同一个函数，避免出现「停了一处、漏了另一处」
        # 第 201 轮：轮询的启停都在结果区（meView / meStartPoll），判据跟着改
        poll = self._fn(html, "window.meView=async id=>{")
        assert "meStopPoll()" in poll, "轮询停止没有统一走 meStopPoll"

    def test_every_timer_has_a_matching_stopper(self):
        """每个 setInterval 都要有对应的 clearInterval 路径。"""
        code = _code_only(self._html())
        starts = code.count("setInterval(")
        stops = code.count("clearInterval(")
        assert starts == stops, f"setInterval {starts} 处、clearInterval {stops} 处，有定时器停不掉"


class TestModelServiceListEntry:
    """服务化清单与连通性探测：能力 × 入口（第 13 轮）。

    这两个接口此前**零前端调用方**，而页面 crumb 却承诺了
    「模型仓库 · 连通性 · 服务化清单」——承诺了三件事，界面上一件都没有。
    """

    @staticmethod
    def _html() -> str:
        return _read_index()

    @staticmethod
    def _fn(html: str, sig: str) -> str:
        i = html.index(sig)
        return html[i : html.index("\n}", i)]

    def test_page_crumb_promises_are_backed_by_ui(self):
        html = self._html()
        # 第 83 轮：crumb 的唯一来源是 NAV（registerPage 不再收它）。
        m = re.search(r"\{id:'models',ico:'[^']*',name:'[^']*',crumb:'([^']*)'\}", html)
        assert m, "找不到 models 的 NAV 身份"
        crumb = m.group(1)
        assert "服务化清单" in crumb, "前提变了：crumb 不再承诺服务化清单"
        assert "mdLoad" in html and "mdTb" in html, "crumb 承诺了服务化清单，界面上没有"
        assert "mdProbe" in html, "crumb 承诺了连通性，界面上没有探测入口"

    def test_endpoints_and_probe_have_real_callers(self):
        """两个接口都必须被前端真正调用，而不是「接口在、入口不在」。"""
        code = _code_only(self._html())
        assert "'/api/models/endpoints'" in code, "服务化清单接口没有调用方"
        assert "/api/models/endpoints/${" in code and "/probe" in code, "探测接口没有调用方"

    def test_probe_failure_distinguishes_the_levels(self):
        """探测失败要带上分级（auth / server / down），排查方向完全不同。"""
        body = self._fn(self._html(), "window.mdProbe=async kind=>{")
        assert "d.level" in body or "d.error" in body, "探测失败只报一句「不可用」，没给分级"

    def test_switch_result_is_shown_honestly(self):
        """切换结果必须如实呈现「生效了没」，不能一律弹「已切换」。

        配置解析顺序是「数据库默认项 > 环境变量」，只改环境变量对它毫无影响；
        修复前接口一律回 success，界面一律弹「已切换到 X」，而实际调用没变。
        """
        html = self._html()
        assert "mdShowSwitchResult" in html, "没有专门渲染切换结果的地方"
        body = self._fn(html, "function mdShowSwitchResult(r){")
        assert "r.applied" in body, "没有读取「真正生效」的部分"
        assert "r.env_only" in body, "没有读取「只改了环境变量、不会生效」的部分"
        assert "没有生效" in body, "没有在没生效时明确告诉用户"
        # 全站不允许再出现「无条件宣称切换成功」的老写法
        code = _code_only(html)
        assert "toast('已切换'" not in code, "仍存在无条件宣称「已切换」的写法"

    def test_provider_card_click_goes_through_the_honest_path(self):
        """点提供商卡片必须走 mdShowSwitchResult，不能自己另写一套提示。"""
        body = self._fn(self._html(), "async function loadProviders(){")
        assert "mdShowSwitchResult(r)" in body, "提供商卡片没有走统一的切换结果呈现"

    def test_kind_list_failure_clears_cached_kinds(self):
        """失败态要同时清掉**缓存的状态**，不能只改 DOM。

        `mpInit` 失败时只把下拉写成「类型加载失败」，`mpKinds` 里还留着上一次的清单，
        下一次成功的 `mpLoad` 就会用旧清单把统计卡重画成正常——
        同一屏上两个区块对「类型清单在不在」给出相反答案。
        连带后果：`mpKindsReady()` 判为就绪，类型为空的「新增配置」照样能弹出来。
        """
        body = self._fn(self._html(), "async function mpInit(){")
        catch = body[body.index("}catch(e){") :]
        assert "mpKinds=[]" in catch, "类型清单加载失败时没有清空缓存（界面与状态会各说各话）"
        assert "mpProviders=[]" in catch, "提供商清单加载失败时没有清空缓存"

    def test_metric_list_failure_clears_cached_metrics(self):
        """同上：`meMetricsList` 是「指标有没有」的唯一来源，失败必须清空。

        只换 DOM 的话，`meCreate` 仍以为指标齐全，报出来的会是
        「请先创建并选择评测数据集」——把用户引向完全错误的方向。
        """
        body = self._fn(self._html(), "async function meLoadMetrics(){")
        catch = body[body.index("}catch(e){") :]
        assert "meMetricsList=[]" in catch, "指标加载失败时没有清空缓存"

    def test_prerequisite_checks_come_before_input_validation(self):
        """前置条件（东西没加载出来）要排在输入校验之前。

        排在后面的话，前置条件不满足时用户先看到的是「请选择评测数据集」，
        照做之后回来还是同一个错——真正该做的是重试。
        """
        body = _code_only(self._fn(self._html(), "window.meCreate=async()=>{"))
        i_metric = body.index("meMetricsList.length")
        i_dataset = body.index("请先选择评测数据集")
        assert i_metric < i_dataset, "指标清单的前置检查排在数据集校验之后，等于走不到"
        # 前置检查还必须排在**输入读取**之前：一进 meCreate 先读 meName，
        # 若前置条件排在它后面，用户先看到的是「请输入任务名称」，照做之后
        # 回来还是同一个错。只比「早于数据集校验」不够，一步挪位就能绕开。
        # 第 201 轮：表单第一个输入是「选择模型」，所以判据跟着改成 meModel
        assert i_metric < body.index("$('meModel')"), "指标前置检查排在了输入读取之后"


class TestWorkflowCanvasUI:
    """工作流画布的守卫（第 14 轮）。

    这一轮的缺陷几乎都是**界面在说假话**：保存失败照样执行、
    连线选不中所以条件配不了、加载失败被渲染成「这里本来就什么都没有」。
    """

    @staticmethod
    def _html() -> str:
        return _read_index()

    @staticmethod
    def _fn(html: str, sig: str) -> str:
        """截出以 sig 开头、到行首 ``}`` 为止的函数体。"""
        i = html.index(sig)
        return html[i : html.index("\n}", i)]

    def test_run_aborts_when_save_fails(self):
        """保存失败就不能执行。

        原先 ``wfRun`` 里是 ``await wfSave()`` 之后继续往下跑，保存成没成功
        完全不看：执行的其实是**服务端上一次的定义**，用户刚改的东西一点没参与，
        界面却一本正经地给出了结果——现象是「改了没用」，最难查的那一类。
        """
        body = _code_only(self._fn(self._html(), "window.wfRunGo=async()=>{"))
        assert "wfSave()" in body
        assert "return" in body.split("wfSave()")[1].split("\n")[0], "保存失败后没有中断执行"
        assert "取消执行" in body, "中断时要告诉用户为什么没跑"
        assert body.index("wfSave()") < body.index("/execute"), "执行请求排在了保存之前"

    def test_save_reports_whether_it_succeeded(self):
        """`wfSave` 必须返回成败，否则调用方只能靠猜。"""
        body = _code_only(self._fn(self._html(), "window.wfSave=async()=>{"))
        assert "return true" in body
        # 不能只看整个函数里有没有 `return false`——开头「没选工作流」的
        # guard 也有一句，会把**失败分支漏掉 return** 这件事遮住。
        catch = body[body.index("}catch(e){") :]
        assert "return false" in catch, "保存失败的分支没有返回 false，调用方无从判断"

    def test_workflow_list_failure_is_not_rendered_as_empty(self):
        """列表加载失败要明说 + 可重试，不能只留一个空下拉。

        只留空下拉的话，用户看到的是「一个工作流都没有」——
        他会以为自己的东西全没了，而事实只是这次请求失败了。
        """
        body = _code_only(self._fn(self._html(), "async function wfLoadList(){"))
        # 下拉本身要写明「加载失败」，不能只是把它留空：`wfNotice` 的提示里
        # 也含「加载失败」四个字，只查这四个字会被它遮住。
        assert "加载失败</option>" in body, "失败的下拉没有写明「加载失败」，看着像「本来就没有」"
        assert "wfNotice(" in body, "失败必须显式提示，而不是静默留空"
        assert "wfLoadList()" in body.split("wfNotice(")[1], "提示里要带可点的重试"

    def test_node_type_failure_offers_retry(self):
        """调色板加载失败不能只塞一个死掉的 errBox——用户无处可点。"""
        body = _code_only(self._fn(self._html(), "async function wfLoadTypes(){"))
        assert "wfNotice(" in body
        assert "wfLoadTypes()" in body.split("wfNotice(")[1]

    def test_switch_failure_rolls_back_the_select(self):
        """切换失败要把下拉拨回原值。

        否则界面显示的是新工作流，画布和「保存」却还指着旧的，
        下一次保存会写到别的工作流身上。
        """
        body = _code_only(self._fn(self._html(), "window.wfPickChange=async sel=>{"))
        assert "if(!await wfOpen(target))sel.value=prev;" in body
        assert "wfOpen" in body and "return true" in _code_only(
            self._fn(self._html(), "window.wfOpen=async id=>{")
        ), "wfOpen 要返回成败，否则调用方没法判断"

    def test_message_line_has_a_single_writer(self):
        """顶栏状态文案只有一个出口。

        节点增删、保存、打开、撤销都走 `wfSyncMsg`，否则「6 节点」这种数字
        会在改完画布之后停在旧值上——界面在说假话。
        """
        html = _code_only(self._html())
        body = self._fn(html, "window.wfSave=async()=>{")
        assert "wfSyncMsg()" in body
        for sig in (
            "window.wfAddNode=type=>{",
            "window.wfDelNode=async()=>{",
            "window.wfNew=async()=>{",
            "window.wfDelete=async()=>{",
        ):
            assert "wfSyncMsg()" in self._fn(html, sig), f"{sig} 没有同步顶栏文案"
        # 除了 wfSyncMsg 自己，不应再有碰 wfMsg 这个元素的地方
        assert html.count("$('wfMsg')") == 1, (
            f"顶栏元素被 {html.count(chr(36) + chr(40) + chr(39) + 'wfMsg' + chr(39) + chr(41))} 处引用，"
            "应当只有 wfSyncMsg 一处"
        )

    def test_delete_node_asks_first_and_says_what_else_goes(self):
        """删节点是破坏性操作，且会顺手带走连线——必须先问，并说清带走几条。"""
        body = _code_only(self._fn(self._html(), "window.wfDelNode=async()=>{"))
        # 确认框的结果必须**真的挡住**删除：写成 `if(false&&!await confirmAsync(`
        # 只查 "confirmAsync(" 一样通过，但框根本不会弹。
        assert "if(!await confirmAsync(" in body, "确认框没有被真正接进判断（写成 if(false&&…) 就等于不确认）"
        assert body.index("confirmAsync(") < body.index("wfNodes=wfNodes.filter"), "确认要排在删除之前"
        assert "连线会一并删除" in body, "没有说明会连带删掉连线"

    def test_new_node_does_not_land_on_top_of_the_last_one(self):
        """新节点要错开摆放。

        原先固定步长 40px，而节点宽 152px——连点几下就叠成一摞，
        用户得先把它们一个个拖开才能用。
        """
        body = _code_only(self._fn(self._html(), "window.wfAddNode=type=>{"))
        assert "bottom" in body, "没有按现有节点的最低点来摆放"

    def test_edges_are_selectable_and_conditions_editable(self):
        """连线必须可选、可配条件。

        条件分支挂在**连线**上；连线选不中的话，这个功能等于没有入口——
        「有这个功能，但界面上点不到」。
        """
        html = _code_only(self._html())
        assert "wfSelectEdge" in html, "连线没有选中入口"
        # 光「有这个函数」不够：连线的点击处理必须真的接到它，
        # 否则线上点了没反应，条件面板永远打不开。
        assert "p.onclick=ev=>{ev.stopPropagation();window.wfSelectEdge(i);}" in html, (
            "连线的点击处理没有接到 wfSelectEdge"
        )
        assert "function wfRenderEdgeProps()" in html, "缺少连线属性面板"
        assert "wfEdgeCond" in html, "连线属性面板里没有条件下拉"
        # 画布提示里要点出「点连线可设条件」
        assert "点连线可设条件" in self._html()

    def test_condition_options_come_from_the_backend(self):
        """条件下拉的选项来自接口，不在前端另抄一份。

        各写一份迟早与引擎分叉成「能选但不生效」。
        """
        html = _code_only(self._html())
        assert "/api/workflows/edge-conditions" in html, "条件清单没有从接口取"
        body = self._fn(html, "function wfRenderEdgeProps(){")
        assert "wfCondList" in body, "连线条件下拉没有用接口返回的清单"

    def test_router_branch_order_is_shown_on_the_canvas(self):
        """条件分支节点的两条出线要标出「成立 / 不成立」。

        顺序是隐式的（第 1 条成立、第 2 条不成立），不画在线上，
        用户根本不知道自己连的哪条是「成立」。
        """
        body = _code_only(self._fn(self._html(), "function wfDrawEdges(){"))
        # 不能只查文案在不在：`if(false)` 里照样留着「成立/不成立」两个词，
        # 而线上永远不显示它们。真正挂标签的分支条件也要钉住。
        assert "f.type==='condition'" in body and "seq===1?'成立':'不成立'" in body, (
            "分支标签挂在了死分支上（if(false)），画布上永远不会显示成立/不成立"
        )

    def test_run_result_is_readable(self):
        """执行结果要说清「最后停在哪一步」「走的是哪条分支」。

        只丢一段原始 JSON，用户得自己在里面翻——而那两件事正是他最想知道的。
        """
        html = _code_only(self._html())
        body = self._fn(html, "function wfRunReport(r){")
        assert "current_step" in body and "最后停在" in body
        assert "needs_review" in body, "没有告诉用户走的是哪条分支"
        assert "原始返回" in body, "可读呈现之外仍要保留原始数据"
        # 光有 wfRunReport 这个函数不够：执行结果必须真的走它。
        # 改回 `jsonPre(r)` 的话用户还是只能自己去翻原始 JSON。
        assert "$('wfRunOut').innerHTML=wfRunReport(r)" in html, "执行结果没有走可读呈现（退回了原始 JSON）"


    def test_run_panel_lets_the_user_supply_inputs(self):
        """执行前必须能填入参。

        原先点「执行」直接拿写死的 ``{query:'测试执行'}`` 去跑：用户没有任何
        地方能填 ``{{query}}``，于是「变量」这件事在界面上等于不存在——
        节点里的 ``{{query}}`` 永远只会变成那句「测试执行」。
        """
        html = _code_only(self._html())
        body = self._fn(html, "window.wfRunGo=async()=>{")
        assert "data-runin" in body, "执行时没有收集用户填的入参"
        assert "测试执行" not in html, "执行入参仍被写死"
        # 字段来自「开始」节点声明的入参（后端自描述 → 前端生成表单）
        fields = self._fn(html, "function wfRunFields(){")
        assert "config.inputs" in fields or "config['inputs']" in fields, "入参字段没有来自开始节点的声明"
        assert "wfRunRenderForm" in html, "缺少入参表单的渲染"

    def test_run_report_shows_what_the_nodes_produced(self):
        """节点产出了什么就要显示什么。

        节点真实化之后 results 里有模型回答、召回条数、未解析的变量……
        界面不显示就等于没产出：用户跑完只看到一句 completed，
        还是不知道模型到底说了什么。
        """
        body = self._fn(_code_only(self._html()), "function wfRunReport(r){")
        assert "v.text" in body, "模型/工具产出的正文没有显示"
        for key in ("unresolved", "missing_inputs", "missing_outputs", "note"):
            assert key in body, f"{key} 没有呈现给用户"

    def test_hint_is_rendered_for_every_field_type(self):
        """``hint`` 是字段属性，不该只在 select 上生效。

        原先它写死在 select 分支里：给 text 字段加 hint 就永远看不见，
        而「怎么填这个框」恰恰是 text 字段最需要说明的。
        """
        body = self._fn(_code_only(self._html()), "function wfRenderProps(){")
        # 数「判定点」（``f.hint?``）而不是出现次数：条件里一次、插值里一次，
        # 一行通用渲染本来就会出现两次名字。
        points = body.count("f.hint?")
        assert points == 1, f"hint 有 {points} 处渲染分支，应当收敛成一处通用渲染"
        # 通用渲染要落在 map 收尾处，而不是某个控件分支内部
        assert body.index("f.hint?") > body.index("f.type==='select'")


class TestWorkflowRunBehaviorInBrowser:
    """在真实浏览器里验证「执行」的行为，而不只是代码长什么样。"""

    @staticmethod
    def _stage(page):
        """把画布置成一个带开始节点的工作流（不依赖后端）。"""
        page.evaluate(
            """() => {
                showPage('workflows');
                wfCur = {id: 'wf_probe', name: '探针', version: 1};
                wfNodes = [
                    {id: 'start', type: 'start', name: '开始', config: {inputs: 'query, context'}, x: 20, y: 20},
                    {id: 'agent', type: 'agent', name: '大模型', config: {prompt: '答 {{query}}'}, x: 20, y: 140},
                ];
                wfEdges = [{from: 'start', to: 'agent'}];
            }"""
        )

    def test_run_panel_fields_come_from_the_start_node(self, browser_page):
        page, _ = browser_page
        self._stage(page)
        r = page.evaluate(
            """() => {
                wfRun();
                const els = [...document.querySelectorAll('#wfRunForm [data-runin]')];
                return {names: els.map(e => e.dataset.runin),
                        shown: document.getElementById('wfRunCard').style.display};
            }"""
        )
        assert r["names"] == ["query", "context"], f"入参表单没有按开始节点的声明生成：{r}"
        assert r["shown"] == "block", "执行面板没有打开"

    def test_run_does_not_execute_when_save_fails(self, browser_page):
        page, _ = browser_page
        self._stage(page)
        r = page.evaluate(
            """async () => {
                window.__calls = [];
                window.api = async (u) => { window.__calls.push(String(u)); throw new Error('服务不可用'); };
                await wfRunGo();
                const out = {calls: window.__calls, toast: document.getElementById('toast').textContent};
                window.api = window.__realApi;
                return out;
            }"""
        )
        assert not any("/execute" in c for c in r["calls"]), f"保存失败却仍然执行了：{r['calls']}"
        assert "取消执行" in r["toast"], f"没有告诉用户为什么没跑：{r['toast']!r}"

    def test_run_report_renders_the_model_answer(self, browser_page):
        page, _ = browser_page
        out = page.evaluate(
            """() => {
                document.getElementById('wfRunOut').innerHTML = wfRunReport({
                    current_step: 'agent',
                    results: {agent: {status: 'completed', text: '这是模型的回答'},
                              kb: {status: 'completed', count: 0, note: '未召回任何片段'}},
                });
                return document.getElementById('wfRunOut').innerText;
            }"""
        )
        assert "这是模型的回答" in out, f"节点产出没有显示给用户：{out!r}"
        assert "未召回任何片段" in out, "没有召回的说明被吞掉了"
        assert "agent" in out and "kb" in out


class TestEvaluationPageTellsTheTruth:
    """评估页的数字必须带上「谁算的、哪些没参与」。

    修复前：结果卡片只画一根进度条、拿内部字段名当标签（``context_precision``），
    用户无从知道那是大模型打的还是 2-gram 重叠算的；而未参与综合分的指标
    直接**不画**——用户会以为「这项没问题」，实际是根本没算。
    """

    def test_result_card_shows_method_and_basis(self):
        src = _INDEX.read_text(encoding="utf-8")
        assert "function evRender(" in src, "结果卡片又回到「自己拼指标名」的写法"
        assert "evResult').innerHTML=evRender(r)" in src
        assert "m.method_label" in src, "结果卡片没标来源（规则法 / 大模型评估）"
        assert "method==='llm'" in src, "没有按来源区分显示"
        assert "m.basis" in src, "结果卡片没标计算依据"
        assert "m.weight" in src, "结果卡片没标权重（用户看不出哪项更重）"

    def test_uncomputed_metrics_are_shown_with_a_reason(self):
        src = _INDEX.read_text(encoding="utf-8")
        assert "applicable===false" in src, "未计算的指标又被直接不画了"
        assert "未参与综合分" in src, "没说明它为什么没参与"

    def test_metric_card_and_result_card_share_one_source(self):
        """说明卡片与结果卡片必须用同一份自描述，不能各说各话。"""
        src = _INDEX.read_text(encoding="utf-8")
        assert "d.metrics||[]" in src, "说明卡片又自己解析接口形状了"
        # 断言「没有自己维护一份指标表」要拿**具体的中文名**去查，
        # 不能查 "METRIC_INFO"——注释里会提到后端那个常量名，
        # 守卫读到注释就变成假阳性（这个坑本项目踩过不止一次）。
        assert "上下文相关性" not in src, "前端自己维护了一份指标中文名（应走后端自描述）"
        assert "上下文精确度" not in src


class TestFieldNamesMatchTheApi:
    """前端读的字段名，后端到底有没有。

    第 18 轮查出三处「名字对不上」，共同点是**不报错、不空态，只是那块 UI
    永远不出现**，人工走查极易漏：

    · 反思评估页读 `r.score`，后端给的是 `quality_score` → 分数卡片从未渲染过；
    · 智能体运行结果读 `d.tokens`，后端给的是 `d.usage.total_tokens` → token 标签从未出现；
    · 待办聚合把**纯数组**当 `{items:[...]}` 用 → 待审核数恒为 0。

    机械化排查见 `scripts/check_field_contract.py`。
    """

    def test_reflection_page_reads_the_field_the_api_returns(self):
        src = _INDEX.read_text(encoding="utf-8")
        assert "r.quality_score" in src, "反思评估页没有读 quality_score"
        # 断言的是**那个曾经恒假的条件**，不是 `r.score` 这个前缀——
        # `r.score_source` 是合法字段，用前缀断言会误伤（本项目踩过这类坑）。
        assert "r.score!=null" not in src, "又回到读 r.score 的死条件了"
        assert "r.score*100" not in src, "后端是 0-100 的口径，再乘 100 会显示成 0~10000"

    def test_reflection_page_shows_who_scored_it(self):
        src = _INDEX.read_text(encoding="utf-8")
        assert "r.score_source" in src, "分数没带来源，用户分不清「模型说它差」与「模型没参与」"
        assert "RF_SOURCE_LABEL" in src

    def test_reflection_page_shows_the_improved_answer(self):
        """改进后的正文算出来了就要给用户看，只回一个布尔值等于白花一次调用。"""
        src = _INDEX.read_text(encoding="utf-8")
        assert "r.improved_answer" in src, "界面拿不到改进后的正文"

    def test_agent_run_reads_tokens_from_usage(self):
        src = _INDEX.read_text(encoding="utf-8")
        assert 'class="pill dim">${d.usage.total_tokens} tokens' in src, "token 标签没接上 usage.total_tokens"
        assert 'class="pill dim">${d.tokens} tokens' not in src, "又去读不存在的 d.tokens 了"

    def test_todo_badge_handles_a_bare_array(self):
        src = _INDEX.read_text(encoding="utf-8")
        assert "d.requests" not in _code_only(src), "待办聚合又按不存在的字段取待审核数了"
        assert src.count("Array.isArray(d)?d:(d.items||[])") >= 2, "待审核项没有按纯数组处理"

    def test_pending_reviews_are_actually_counted(self, browser_page):
        """行为验证：接口返回三条待审核时，角标必须显示 3。

        静态断言只能证明「写法对了」；这一条证明**数得对**。
        """
        page, _ = browser_page
        page.evaluate(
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
            }"""
        )
        badge = page.inner_text("#afTodoBadge")
        assert badge.strip() == "3", f"待审核数没有算进角标：{badge!r}"


_NAV_ICO = re.compile(r"\{id:'([a-zA-Z0-9_]+)',ico:'([a-zA-Z0-9_]+)'")
_ICONS_KEY = re.compile(r"^  ([a-zA-Z0-9_]+):'", re.M)
_ICON_CALL = re.compile(r"\b(?:icon|btnIcon)\('([a-zA-Z0-9_]+)'\)")


def _icons_block(src: str) -> str:
    """截出 ``const ICONS={...}`` 这一段——不能全文搜 `key:'`，
    否则 NAV 里的 `ico:'x'` 会被误当成图标定义。"""
    start = src.index("const ICONS={")
    return src[start:src.index("\n};", start)]


class TestNarrowScreenNav:
    """窄屏下侧栏收窄成 62px 图标条，33 个入口的文字标签全被 CSS 隐藏。

    原来的注释写的是「靠 tooltip 辨认」——**而 title 在触摸设备上不会弹出**，
    所以手机上用户看到的是 33 个没有名字的图形。第 19 轮的靶子就是
    「入口失去了可辨识性」，这里把三条底线钉住：

    1. 导航引用的图标名必须真的在 ICONS 表里（曾经 `link` / `zap` 两个名字
       查不到，`ICONS[n]||''` 把它静默渲染成空 svg —— 连图形都没有）；
    2. 两个入口不能共用一个图标（窄屏下同组两项就完全分不开了）；
    3. 窄屏必须能展开成带文字的抽屉，且三条收起路径都通。
    """

    def test_every_nav_icon_name_exists(self):
        """拼错的图标名会静默变成空白——必须由测试拦住，不能靠人看。"""
        src = _read_index()
        defined = set(_ICONS_KEY.findall(_icons_block(src)))
        used = {ico for _, ico in _NAV_ICO.findall(src)}
        assert used, "没解析到任何导航图标名，正则该更新了"
        missing = sorted(used - defined)
        assert not missing, (
            f"NAV 引用了 ICONS 表里没有的图标名：{missing}。"
            "窄屏下这些入口会渲染成一个空方块，用户看不出是什么。"
        )

    def test_every_icon_call_name_exists(self):
        """`icon('x')` / `btnIcon('x')` 这类写死名字的调用同样要查得到。"""
        src = _read_index()
        defined = set(_ICONS_KEY.findall(_icons_block(src)))
        used = set(_ICON_CALL.findall(src))
        assert used, "没解析到任何 icon() 调用，正则该更新了"
        assert not sorted(used - defined), f"写死的图标名不存在：{sorted(used - defined)}"

    def test_icon_lookup_never_falls_back_to_a_blank(self):
        """`ICONS[n]||''` 是「缺就是缺，不能伪装成正常」的反面教材。"""
        code = _code_only(_read_index())
        assert "ICONS[n]||''" not in code, "图标查表又回到「查不到就给空字符串」的静默回退了"
        assert "icoPath" in code, "图标查表没有收敛到统一入口"
        assert "[icon] 未定义的图标名" in code, "图标查不到时必须留痕，不能只有一块占位方块"

    def test_no_two_nav_entries_share_an_icon(self):
        """窄屏下图标是唯一标识，复用即等于两个入口长得一模一样。"""
        pairs = _NAV_ICO.findall(_read_index())
        by_icon: dict[str, list[str]] = {}
        for pid, ico in pairs:
            by_icon.setdefault(ico, []).append(pid)
        shared = {k: v for k, v in by_icon.items() if len(v) > 1}
        assert not shared, f"这些图标被多个入口共用，窄屏下分不开：{shared}"

    def test_narrow_sidebar_can_expand_into_a_labelled_drawer(self):
        """静态形状：抽屉、遮罩、触发按钮、三条收起路径都在。"""
        src = _read_index()
        assert ".side.open{width:228px" in src, "侧栏没有展开态，窄屏下文字标签永远回不来"
        assert ".side:not(.open)" in src, (
            "收窄规则没有按 .open 分流——展开时文字标签仍会被 display:none 压住"
        )
        assert ".nav-mask" in src and 'id="navMask"' in src, "抽屉没有遮罩"
        assert 'id="navToggle"' in src, "窄屏没有展开侧栏的入口"
        assert "afSetNav(false)" in src, "抽屉没有收起路径"
        assert "document.querySelector('.side.open')" in src, "Esc 没有接上侧栏抽屉"

    def test_the_js_breakpoint_agrees_with_the_css_one(self):
        """JS 与 CSS 各写了一份 980px —— 两处必须一致。

        `afSetNav` 用 `matchMedia('(max-width:980px)')` 判断「现在是不是窄屏」，
        而收窄样式写在 CSS 的同一个断点上。改了一处忘了另一处，症状是
        **点按钮毫无反应**（JS 认为不是窄屏）或者**类名加上了但样式不生效**，
        两种都不报错。这是「配置里出现的键必须是真正被读取的键」的同类问题。
        """
        src = _read_index()
        js = re.search(r"NAV_NARROW\s*=\s*'\(max-width:(\d+)px\)'", src)
        assert js, "没找到 NAV_NARROW 断点常量，正则该更新了"
        js_px = int(js.group(1))
        css = [int(m) for m in re.findall(r"@media \(max-width:(\d+)px\)", src)]
        assert js_px in css, (
            f"JS 用的是 {js_px}px，而 CSS 里的断点是 {sorted(set(css))} —— "
            "两边对不上时，窄屏抽屉会静默失效"
        )

    def test_nav_items_are_keyboard_reachable(self):
        """导航项原来是裸 div：Tab 不到、按不动。

        33 个入口里只有前 9 个有 Alt+数字 的快捷键，剩下 24 个对键盘用户
        等于不存在——而界面上完全看不出这件事。
        """
        src = _read_index()
        assert "b.setAttribute('role','button')" in src, "导航项没有 role，读屏不知道它能点"
        assert "b.tabIndex=0" in src, "导航项不在 Tab 序列里，键盘到不了"
        assert "b.onkeydown" in src, "导航项没有键盘激活路径"

    def test_active_page_is_marked_in_exactly_one_place(self):
        """「标记当前页」原来写了两份，加 aria-current 时必然分叉。"""
        src = _read_index()
        assert "function afMarkNav(" in src, "标记当前页没有收敛成单一函数"
        assert src.count("afMarkNav(") >= 3, "标记当前页的调用点没接上"
        assert "classList.toggle('active',n.dataset.id===id)" not in src, (
            "又出现了就地写死的「标记当前页」循环——两份实现迟早分叉"
        )

    def test_narrow_nav_drawer_works_in_browser(self, browser_page):
        """行为验证：390px 下图标画得出来、点开能看到 33 个名字、点了就切页并收起。"""
        page, _ = browser_page
        page.set_viewport_size({"width": 390, "height": 844})
        page.wait_for_timeout(300)

        stats = page.evaluate(
            """() => {
                const items = [...document.querySelectorAll('.nav-item')];
                return {
                    total: items.length,
                    blank: items.filter(el => {
                        // 第 167 轮起分组子项照参考界面**不带图标**；这里只查
                        // 「本来该有图标」的入口（一级单页），空 svg 仍是缺陷。
                        const ico = el.querySelector('.ico');
                        if (!ico) return false;
                        // 第 177 轮起一级入口可能用参考站的彩色 PNG（<img>）——
                        // 那时判据是「有没有 src」，不是「有没有 svg」。
                        const img = ico.querySelector('img');
                        if (img) return !img.getAttribute('src');
                        const svg = ico.querySelector('svg');
                        return !svg || svg.children.length === 0;
                    }).map(el => el.dataset.id),
                    labels: items.filter(el => [...el.children].some(
                        c => !c.classList.contains('ico')
                             && c.getBoundingClientRect().width > 0)).length,
                    width: Math.round(document.querySelector('.side').getBoundingClientRect().width),
                };
            }"""
        )
        assert stats["total"] == _nav_count(), f"导航项数量变了：{stats['total']}"
        assert not stats["blank"], f"这些入口的图标是空 svg：{stats['blank']}"
        assert stats["labels"] == 0, "收起态下标签本该不可见，测量口径或 CSS 变了"
        assert stats["width"] == 62, f"收起态侧栏宽度不是 62px：{stats['width']}"

        page.click("#navToggle")
        page.wait_for_timeout(350)
        opened = page.evaluate(
            """() => {
                const side = document.querySelector('.side');
                const items = [...document.querySelectorAll('.nav-item')];
                const groups = [...document.querySelectorAll('.nav-group')];
                return {
                    open: side.classList.contains('open'),
                    width: Math.round(side.getBoundingClientRect().width),
                    labels: items.filter(el => [...el.children].some(
                        c => !c.classList.contains('ico')
                             && c.getBoundingClientRect().width > 0)).length,
                    heads: groups.filter(g =>
                        g.querySelector('.gt-name').getBoundingClientRect().width > 0).length,
                    totalHeads: groups.length,
                    openItems: groups.filter(g => !g.classList.contains('collapsed'))
                                   .reduce((n, g) => n + g.querySelectorAll('.nav-item').length, 0)
                               + document.querySelectorAll('.nav-single').length,
                };
            }"""
        )
        assert opened["open"], "点了 ☰ 侧栏没有展开"
        assert opened["width"] >= 200, f"展开后侧栏仍然太窄：{opened['width']}px"
        # 第 106 轮起分组是手风琴（最多展开两块）：抽屉里必须能看到**所有板块名**，
        # 但条目只显示已展开板块的那些 —— 折叠板块的条目不该漏出来。
        assert opened["heads"] == opened["totalHeads"], (
            f"抽屉里还有板块名看不到：{opened['heads']}/{opened['totalHeads']}"
        )
        # 一级单页（概览/智能问答/知识库管理/帮助）永远带文字，不随分组展开
        assert opened["labels"] == opened["openItems"], (
            f"可见条目数与展开板块的条目数对不上：{opened['labels']}/{opened['openItems']}"
        )

        # 目标条目所在的板块先展开，再点它（折叠板块里的条目本来就不可见）
        # 目标改成一个**分组内**的页面（kb 现在是一级单页，没有分组可展开）——
        # 这样「折叠板块里的条目先展开再点」这条路径仍然被覆盖。
        page.evaluate(
            "() => { const g=document.querySelector(\".nav-item[data-id='content']\")"
            "               .closest('.nav-group');"
            "        if(g.classList.contains('collapsed'))g.querySelector('.gt').click(); }"
        )
        page.wait_for_timeout(200)
        page.click(".nav-item[data-id='content']")
        page.wait_for_timeout(400)
        after = page.evaluate(
            "() => ({open: document.querySelector('.side').classList.contains('open'),"
            "        cur: curPageId})"
        )
        assert not after["open"], "点了导航项之后抽屉没有收起"
        assert after["cur"] == "content", f"抽屉里的导航项没切到目标页：{after['cur']}"

    def test_nav_is_operable_by_keyboard_in_browser(self, browser_page):
        """行为验证：Tab 能到导航项，Enter 能进页面，当前页带 aria-current。"""
        page, _ = browser_page
        page.set_viewport_size({"width": 390, "height": 844})
        page.wait_for_timeout(300)
        # 从宽屏切到窄屏时抽屉可能还带着 open：先显式收起，再点开 ——
        # 否则这一下点的是「关闭」，焦点自然落不到导航里。
        page.evaluate("() => afSetNav(false)")
        page.wait_for_timeout(150)
        page.click("#navToggle")
        page.wait_for_timeout(350)

        focused = page.evaluate(
            "() => { const a=document.activeElement;"
            "        return a && a.classList.contains('nav-item') ? a.dataset.id : null; }"
        )
        assert focused, f"展开抽屉后焦点没有落在导航里，而在 {focused!r}"

        # 键盘走到「技能」再按 Enter，应当切页
        # 第 106 轮起分组是手风琴：技能所在的板块可能是折叠的，先展开再聚焦。
        # 第 179 轮：技能页撤出导航 → 改用仍在导航里的一级入口「知识库」
        page.evaluate(
            "() => document.querySelector(\".nav-item[data-id='kb']\").focus()"
        )
        page.wait_for_timeout(200)
        page.keyboard.press("Enter")
        page.wait_for_timeout(400)
        assert page.evaluate("() => curPageId") == "kb", "Enter 没有激活导航项"
        assert not page.evaluate(
            "() => document.querySelector('.side').classList.contains('open')"
        ), "键盘激活后抽屉没有收起"

        marked = page.evaluate(
            "() => { const el=document.querySelector('.nav-item.active');"
            "        return el ? el.getAttribute('aria-current') : null; }"
        )
        assert marked == "page", f"当前页没有 aria-current=page：{marked!r}"

    def test_wide_screen_sidebar_is_untouched(self, browser_page):
        """宽屏行为一个字节都不能变——抽屉只对 ≤980px 生效。"""
        page, _ = browser_page
        page.set_viewport_size({"width": 1280, "height": 800})
        page.wait_for_timeout(300)
        state = page.evaluate(
            """() => {
                const side = document.querySelector('.side');
                const btn = document.querySelector('#navToggle');
                const groups = [...document.querySelectorAll('.nav-group')];
                return {
                    width: Math.round(side.getBoundingClientRect().width),
                    btnVisible: btn.getBoundingClientRect().width > 0,
                    labels: [...document.querySelectorAll('.nav-item')].filter(el =>
                        [...el.children].some(c => !c.classList.contains('ico')
                                                   && c.getBoundingClientRect().width > 0)).length,
                    heads: groups.filter(g =>
                        g.querySelector('.gt-name').getBoundingClientRect().width > 0).length,
                    totalHeads: groups.length,
                    openItems: groups.filter(g => !g.classList.contains('collapsed'))
                                   .reduce((n, g) => n + g.querySelectorAll('.nav-item').length, 0)
                               + document.querySelectorAll('.nav-single').length,
                };
            }"""
        )
        # 第 177 轮：照参考站 .aside-box 实测值 240
        assert state["width"] == 240, f"宽屏侧栏宽度被改了：{state['width']}px"
        # 第 183 轮：参考站顶栏左侧一直有 ☰（宽屏点它把侧栏折叠成 64px 图标条）
        assert state["btnVisible"], "宽屏没有 ☰ 折叠入口"
        # 第 106 轮起分组是手风琴（最多展开两块），条目名只在已展开的板块里可见，
        # 但所有板块名本身必须始终可见。
        assert state["heads"] == state["totalHeads"], (
            f"宽屏有板块名不可见：{state['heads']}/{state['totalHeads']}"
        )
        assert state["labels"] == state["openItems"], (
            f"宽屏可见条目数与展开板块的条目数对不上：{state['labels']}/{state['openItems']}"
        )
        # 直接调也不能展开：媒体查询必须挡住它
        page.evaluate("() => afSetNav(true)")
        page.wait_for_timeout(200)
        assert not page.evaluate(
            "() => document.querySelector('.side').classList.contains('open')"
        ), "宽屏下 afSetNav(true) 竟然生效了"

class TestTheSidebarShowsAtMostTwoGroups:
    """第 145 轮：用户要求「里面的页面最多同时打开两个功能列表，
    打开第三个自动关闭第一个」。手风琴第 106 轮就有，但只对 ≤980px 的抽屉生效；
    宽屏侧栏可以十块全开。**同一个侧栏，不该因为屏宽有两种规则。**"""

    def _restore(self, page, saved):
        page.evaluate(
            """(s) => {
                showPage('chat');
                if(s===null)localStorage.removeItem('af-nav');
                else localStorage.setItem('af-nav',s);
                afBuildNav();
            }""",
            saved,
        )

    def test_the_cap_is_not_limited_to_the_narrow_drawer(self):
        code = _code_only(_read_index())
        op = re.search(r"function afNavOpen\(grp\)\{(.*?)\n\}", code, re.S)
        assert op, "找不到 afNavOpen"
        assert "matchMedia(NAV_NARROW)" not in op.group(1), (
            "afNavOpen 仍然只看窄屏——宽屏侧栏又能全开了"
        )
        assert "while(afNavOrder.length>2){" in op.group(1), (
            "afNavOpen 没有「最多两块」的上限"
        )
        build = re.search(r"function afBuildNav\(\)\{(.*?)\n\}", code, re.S)
        assert build, "找不到 afBuildNav"
        assert "const keep=new Set();" in build.group(1), (
            "首次进入又默认展开了板块——首屏就是一堵板块墙（概览已是一级单页，没有可展开的分组）"
        )
        assert "const drop=afNavOrder.pop();" in build.group(1), (
            "保存态没有按 DOM 顺序收敛到两块——手改 localStorage 就能绕过上限"
        )

    def test_a_first_visit_opens_only_the_overview_group(self, browser_page):
        page, _ = browser_page
        saved = page.evaluate("() => localStorage.getItem('af-nav')")
        try:
            page.evaluate("() => { localStorage.removeItem('af-nav'); afBuildNav(); }")
            page.wait_for_timeout(150)
            open_groups = page.evaluate(
                "() => [...document.querySelectorAll('.nav-group:not(.collapsed)')]"
                ".map(g => g.dataset.g)"
            )
            # 第 165 轮：概览 / 智能问答 / 知识库管理 / 帮助 是一级单页（没有下拉），
            # 所以首次进入**没有**可展开的分组。
            assert open_groups == [], (
                f"首次进入展开了 {open_groups}——首屏应当只有入口，没有一堵板块墙"
            )
        finally:
            self._restore(page, saved)

    def test_saved_state_cannot_open_every_group(self, browser_page):
        page, _ = browser_page
        saved = page.evaluate("() => localStorage.getItem('af-nav')")
        try:
            first_two = page.evaluate(
                """() => {
                    const names=[...document.querySelectorAll('.nav-group')].map(g=>g.dataset.g);
                    const st={}; names.forEach(n=>{st[n]=false;});
                    localStorage.setItem('af-nav',JSON.stringify(st));
                    afBuildNav();
                    return names.slice(0,2);
                }"""
            )
            page.wait_for_timeout(150)
            state = page.evaluate(
                """() => ({
                    open:[...document.querySelectorAll('.nav-group:not(.collapsed)')]
                          .map(g=>g.dataset.g),
                    total:document.querySelectorAll('.nav-group').length })"""
            )
            assert state["total"] >= 3, f"板块数不对：{state['total']}"
            assert state["open"] == first_two, (
                f"保存态把 {len(state['open'])} 块全开了（{state['open']}）——"
                "上限必须在构建时也生效"
            )
        finally:
            self._restore(page, saved)

    def test_opening_a_third_group_closes_the_earliest(self, browser_page):
        page, _ = browser_page
        saved = page.evaluate("() => localStorage.getItem('af-nav')")
        try:
            names = page.evaluate(
                """() => { localStorage.removeItem('af-nav'); afBuildNav();
                    return [...document.querySelectorAll('.nav-group')].map(g=>g.dataset.g); }"""
            )
            assert len(names) >= 3, f"可展开板块不足三块，测不了上限：{names}"
            assert "概览" not in names, "概览又变回可展开分组了（它是一级单页）"
            page.evaluate(
                """() => {
                    const g=[...document.querySelectorAll('.nav-group')];
                    g[1].querySelector('.gt').click();
                    g[2].querySelector('.gt').click();
                }"""
            )
            page.wait_for_timeout(150)
            state = page.evaluate(
                """(first) => ({
                    open:[...document.querySelectorAll('.nav-group:not(.collapsed)')]
                          .map(g=>g.dataset.g),
                    firstCollapsed:[...document.querySelectorAll('.nav-group')]
                          .find(g=>g.dataset.g===first).classList.contains('collapsed') })""",
                names[0],
            )
            assert state["open"] == [names[1], names[2]], (
                f"打开第三块后应只剩后两块，实际 {state['open']}"
            )
            assert state["firstCollapsed"], (
                "打开第三块时收掉的不是最早展开的那块——用户正在看的板块被夺走了"
            )
        finally:
            self._restore(page, saved)


class TestTheTopbarSaysWhichRoleYouHave:
    """第 145 轮用户要求「区分管理员和普通用户」。

    导航已经按角色少了 31 条管理员项（第 138 轮），但顶栏上只写名字——
    管理员和普通用户看到的是同一个界面。这里把角色写成名字旁边的徽标；
    窄了就收进账号菜单（那里第 145 轮起也有同一行「角色」）。"""

    def test_the_badge_yields_space_before_the_topbar_does(self):
        """角色的位置变了，但「不能被长昵称压成半截」这个要求还在。

        第 227 轮：徽标从顶栏搬进左下角账号菜单（点开才显示的下拉），
        宽度预算与顶栏不是一回事，所以「≤1200px 藏起来」的媒体查询必须撤掉 ——
        留着它只会把**菜单里**的角色一起藏掉（1024px 打开菜单看不到「普通用户」）。
        """
        code = _code_only(_read_index())
        assert "#afUserRole{display:inline-flex;flex:0 0 auto}" in code, (
            "角色徽标没有固定宽度规则——长昵称会把它压成半截"
        )
        assert "@media (max-width:1200px){#afUserRole{display:none}}" not in code, (
            "旧的顶栏让位规则还在——它会把账号菜单里的角色一起藏掉"
        )

    def test_the_badge_names_the_role_in_both_states(self, browser_page):
        """第 227 轮起，角色不再占顶栏，而是侧栏左下角账号菜单头部的第二枚胶囊。

        判据本身不变（两种身份都写清角色、撞名退回账号名、未登录时不留空徽标），
        只是位置从顶栏换成 ``#afUserDrop``，所以每条断言前都得先把菜单打开 ——
        菜单是 ``hidden`` 的，关着量到的 display 永远是 none。
        """
        page, _ = browser_page
        orig_vp = page.viewport_size
        state = page.evaluate("() => ({auth: afAuthEnabled, user: afUser})")
        try:
            page.set_viewport_size({"width": 1440, "height": 900})
            page.evaluate(
                """() => { afAuthEnabled = true;
                    afUser = {username: 'probe', nickname: '探针', is_admin: true};
                    afRenderUser(); afUserDropOpen(); }"""
            )
            page.wait_for_timeout(150)
            admin = page.evaluate(
                """() => { const el=document.getElementById('afUserRole');
                    return {text: el.textContent.trim(),
                            display: getComputedStyle(el).display,
                            cls: el.className}; }"""
            )
            assert admin["text"] == "管理员", f"管理员徽标写的是 {admin['text']!r}"
            assert admin["display"] != "none", (
                "账号菜单里看不到角色徽标（markup 上带 hidden，JS 必须解掉它）"
            )
            assert "info" in admin["cls"], f"管理员徽标没有用强调色：{admin['cls']}"

            # 内置管理员的**昵称就叫「管理员」**（app/services/bootstrap.py）。
            # 名字位置若原样显示，菜单头会出现两枚一模一样的胶囊 —— 名字和权限
            # 分不清，看图会以为渲染重复了。撞名时退回账号名（admin）。
            page.evaluate(
                """() => { afUser = {username: 'admin', nickname: '管理员', is_admin: true};
                    afRenderUser(); }"""
            )
            page.wait_for_timeout(150)
            pair = page.evaluate(
                """() => ({name: document.getElementById('afUserName').textContent.trim(),
                           role: document.getElementById('afUserRole').textContent.trim()})"""
            )
            assert pair["name"] == "admin", f"撞名时没有退回账号名：{pair['name']!r}"
            assert pair["role"] == "管理员", f"角色徽标写的是 {pair['role']!r}"
            assert pair["role"] != pair["name"], (
                "名字与角色是同一句话（两枚「管理员」胶囊，分不清哪枚是权限）"
            )

            page.evaluate(
                """() => { afUser = {username: 'probe', nickname: '探针', is_admin: false};
                    afRenderUser(); afUserDropOpen(); }"""
            )
            page.wait_for_timeout(150)
            plain = page.evaluate(
                """() => { const el=document.getElementById('afUserRole');
                    return {text: el.textContent.trim(),
                            display: getComputedStyle(el).display,
                            cls: el.className}; }"""
            )
            assert plain["text"] == "普通用户", f"普通用户徽标写的是 {plain['text']!r}"
            assert plain["display"] != "none", "普通用户看不到自己的角色"
            assert "dim" in plain["cls"], f"普通用户徽标不该抢眼：{plain['cls']}"

            # 窄屏不再是「顶栏徽标让位、菜单里补一行」——顶栏已经不放这些了。
            # 换成：窄屏下菜单照样打得开、角色照样看得到。
            page.set_viewport_size({"width": 1024, "height": 900})
            page.wait_for_timeout(150)
            page.evaluate("() => afUserDropOpen()")
            page.wait_for_timeout(120)
            assert page.evaluate(
                "() => getComputedStyle(document.getElementById('afUserRole')).display"
            ) != "none", "1024px 下账号菜单里的角色不见了"

            page.evaluate("() => { afUser = null; afRenderUser(); }")
            page.wait_for_timeout(150)
            anon = page.evaluate(
                """() => { const el=document.getElementById('afUserRole');
                    return {text: el.textContent.trim(),
                            display: getComputedStyle(el).display}; }"""
            )
            assert anon["display"] == "none" and anon["text"] == "", (
                f"未登录时角色徽标还在：{anon}"
            )
        finally:
            page.evaluate("() => afUserDropClose()")
            page.evaluate(
                "(s) => { afAuthEnabled = s.auth; afUser = s.user; afRenderUser(); }", state
            )
            page.evaluate("() => showPage('chat')")
            page.set_viewport_size(orig_vp or {"width": 1280, "height": 720})


class TestTheHelpPageExplainsRolesAndLogs:
    """第 145 轮用户问：「管理员怎么设置，日志在哪里看」。

    答案只存在于源码与运维记忆里，界面上没有——普通用户与管理员看到同一张帮助页。
    事实来源：`app/services/bootstrap.py`（admin / admin123 / AF_ADMIN_PASSWORD）
    与 `app/core/logger.py`（AF_LOG_DIR > config.yaml 的 logging.dir > logs/）。"""

    @pytest.mark.parametrize("admin", [True, False])
    def test_the_help_page_answers_both_questions(self, browser_page, admin):
        page, _ = browser_page
        orig_vp = page.viewport_size
        state = page.evaluate("() => ({auth: afAuthEnabled, user: afUser})")
        try:
            page.evaluate(
                """(admin) => { afAuthEnabled = true;
                    afUser = {username: 'probe', nickname: '探针', is_admin: admin};
                    afRenderUser(); showPage('help'); }""",
                admin,
            )
            page.wait_for_timeout(400)
            text = page.evaluate("() => document.getElementById('hpAccount').innerText")
            assert "探针" in text, f"帮助页没写当前账号：{text[:120]}"
            if admin:
                assert "管理员" in text, "管理员看不到自己的角色"
                assert "AF_ADMIN_PASSWORD" in text, "没有说管理员口令怎么设"
                assert "用户与权限" in text and "设为管理员" in text, (
                    "没有说已有账号怎么提升为管理员"
                )
                assert "logs/app.log" in text and "logs/error.log" in text, (
                    f"没有说日志文件在哪：{text[:200]}"
                )
                assert "AF_LOG_DIR" in text, "没有说日志目录怎么改"
                for banned in ("首次启动", "打印一次", "首次部署"):
                    assert banned not in text, (
                        f"帮助页仍在讲部署期口令打印「{banned}」：{text[:200]}"
                    )
            else:
                assert "普通用户" in text, "普通用户看不到自己的角色"
                assert "仅管理员" in text, "普通用户没有被明确告知这一页只对管理员开放"
                assert "AF_ADMIN_PASSWORD" not in text, (
                    "普通用户的帮助页里出现了管理员口令变量"
                )
                assert "logs/app.log" not in text, (
                    "普通用户的帮助页里出现了服务端日志路径"
                )
        finally:
            page.evaluate(
                "(s) => { afAuthEnabled = s.auth; afUser = s.user; afRenderUser(); }", state
            )
            page.evaluate("() => showPage('chat')")
            page.set_viewport_size(orig_vp or {"width": 1280, "height": 720})

class TestAdminPagesTellTheTruth:
    """§8 整表走查「系统管理」6 页（第 20 轮）。

    这 6 页此前从未走查过，而文档里写着「§8 整表走查已覆盖全部功能」。
    查出的四组缺陷共同点是**界面给出了一个错误的事实**：

    · 系统设置页 5 个接口读失败 → 界面断言「未配置 ×3 / 不可用 / 本地模型」；
    · 用户与权限 / API 密钥 → 失败时元信息行留着「共 N 个」这种看起来正常的数字；
    · 用量分析 → 失败时统计卡原样保留上一轮的数字（同屏一半说失败一半给数字）；
    · 系统监控 → 没有刷新入口；`registerPage` 也没有 refresh 参数，于是
      `showPage` 里 `p.refresh` 是**永远为假的死分支**，33 个页面只取一次数。
    """

    # ---------- 静态：机制本身 ----------

    def test_register_page_accepts_a_refresh_hook(self):
        """`showPage` 一直在读 `p.refresh`，而 registerPage 从来没有这个参数。

        写了却永远不生效的分支，与第 6 轮那条「整块企业配置是死配置」同类。
        """
        src = _read_index()
        # 第 83 轮起签名是 (id, html, init, refresh)；refresh 仍是最后一个参数。
        assert "function registerPage(id,html,init,refresh)" in src, (
            "registerPage 没有 refresh 参数 —— showPage 里那段 p.refresh 永远为假"
        )
        assert "inited:false,refresh}" in src, "refresh 没有存进 pages[id]"

    def test_no_read_failure_is_swallowed_into_null(self):
        """`.catch(()=>null)` 把「读失败」与「空值」合并成同一个 null。

        这是个**全仓**规则，不是某一页的补丁：本轮它出现在系统设置页
        （5 个接口 → 界面断言「未配置 / 不可用 / 本地模型」）和运行追踪页
        （`/trace` → 界面说「本次运行没有记录 span」「无事件」）。
        两处的共同点是：界面把加载失败说成了事实。
        """
        code = _code_only(_read_index())
        assert ".catch(()=>null)" not in code, (
            "又有接口失败被吞成 null —— 界面会把「读不出来」说成「没有」"
        )
        for marker in ("FAIL_TEXT", "failText", "failPill"):
            assert marker in code, f"缺少统一失败文案助手 {marker}"

    def test_trace_failure_is_not_rendered_as_no_events(self, browser_page):
        """链路请求单独失败时，瀑布与事件流必须说「读取失败」。

        原来 `.catch(()=>null)` 之后 `trace` 变成 `{}`，`spans` 与 `evs` 都是空数组，
        界面于是渲染「本次运行没有记录 span」和「无事件」——
        用户会以为这次运行真的什么都没记录。
        """
        page, _ = browser_page
        page.evaluate(
            """() => {
                window.api = async (u) => {
                    const s = String(u);
                    if (s.includes('/trace')) throw new Error('链路接口不可达');
                    return {status:'success', data:{run_id:'r1', status:'completed', task:'t',
                            output:'o', duration_ms:1000, usage:{total_tokens:10}}};
                };
            }"""
        )
        page.evaluate("() => trSelect('r1')")
        page.wait_for_timeout(600)
        text = page.inner_text("#trMain")
        assert "没有记录 span" not in text, f"链路失败被说成了「没有记录 span」：{text[:120]}"
        assert "无事件" not in text, f"链路失败被说成了「无事件」：{text[:120]}"
        assert text.count("加载失败") >= 2, f"瀑布与事件流都该进入失败态：{text[:120]}"
        page.evaluate("() => { window.api = window.__realApi; }")

    def test_analytics_failure_touches_every_container(self):
        """失败态只改一个容器，其余容器就会继续报旧数字。"""
        src = _read_index()
        start = src.index("async function anLoad(){")
        catch = src[start : src.index("\n}", src.index("}catch(e){", start))]
        for sel in ("anStats", "anTrend", "anStrategy", "anModel", "anNote"):
            assert f"'{sel}'" in catch, f"anLoad 的失败分支没有处理 #{sel}"

    # ---------- 行为：真浏览器 ----------

    def _stub_ok_then_fail(self, page):
        """先让接口成功，再让它失败——这样才谈得上「有没有留旧数字」。"""
        page.evaluate("() => { window.api = window.__realApi; }")

    def test_list_meta_lines_change_on_failure(self, browser_page):
        """枚举式守卫：列表页的元信息行必须随失败态改口。

        第 9 轮 PPT 页的 `ppMeta` 修过一次，用户与权限 / API 密钥又漏了——
        而且这两处更糟：它们留着「共 3 条」这种**具体的、看起来正常的数字**。
        以后新增列表页，把 (页面, 加载函数, 元信息元素) 加进这张表即可。
        """
        page, _ = browser_page
        page.evaluate("() => { window.api = window.__realApi; }")
        cases = [("users", "usLoad()", "#usMeta"), ("apikeys", "akLoad()", "#akMeta")]
        for pid, fn, meta in cases:
            page.evaluate("(id) => showPage(id)", pid)
            page.wait_for_timeout(600)
            page.evaluate(f"() => {fn}")
            page.wait_for_timeout(500)
            got = page.inner_text(meta)
            assert "加载失败" in got or "失败" in got, (
                f"[{pid}] 接口失败时元信息行仍是 {got!r} —— 看起来像一次正常加载"
            )
            assert "共" not in got, f"[{pid}] 失败态还留着「共 N」这种正常数字：{got!r}"

    def test_analytics_does_not_keep_stale_numbers_on_failure(self, browser_page):
        """成功一次 → 再失败：统计卡不能继续报上一次的数字。"""
        page, _ = browser_page
        page.evaluate(
            """() => {
                window.api = async () => ({status:'success', data:{
                    summary:{runs:320, tokens:217280, cost_usd:0, success_rate:0.334,
                             avg_duration_ms:3360},
                    trend:[], by_strategy:[], by_model:[], pricing_note:'按 token 计价', days:14}});
            }"""
        )
        page.evaluate("() => showPage('analytics')")
        page.wait_for_timeout(500)
        page.evaluate("() => anLoad()")
        page.wait_for_timeout(400)
        assert "320" in page.inner_text("#anStats"), "打桩成功态没渲染出来，用例前提不成立"

        page.evaluate("() => { window.api = async () => { throw new Error('断了'); }; }")
        page.evaluate("() => anLoad()")
        page.wait_for_timeout(400)
        after = page.inner_text("#anStats")
        assert "320" not in after, (
            f"失败之后统计卡还在报上一次的 320 次 —— 用户会拿旧数字当新数字：{after[:80]}"
        )
        assert "加载失败" in after, f"统计卡没有进入失败态：{after[:80]}"

    def test_monitor_has_a_refresh_entry_and_a_timestamp(self, browser_page):
        page, _ = browser_page
        page.evaluate("() => showPage('monitor')")
        page.wait_for_timeout(600)
        buttons = page.evaluate(
            "() => [...pages.monitor.el.querySelectorAll('button')].map(b => b.innerText.trim())"
        )
        assert any("刷新" in b for b in buttons), f"监控页没有刷新入口：{buttons}"
        assert page.evaluate("() => typeof pages.monitor.refresh") == "function", (
            "监控页没登记 refresh —— 离开再回来看到的还是上一次的 CPU/内存"
        )

    def test_admin_pages_register_a_refresh_hook(self, browser_page):
        """走查过的 6 页都是纯读页面，离开再回来必须重新取数。"""
        page, _ = browser_page
        got = page.evaluate(
            """() => Object.fromEntries(
                ['monitor','analytics','enterprise','users','apikeys','settings']
                  .map(id => [id, typeof (pages[id]||{}).refresh]))"""
        )
        missing = [k for k, v in got.items() if v != "function"]
        assert not missing, f"这些页面没有 refresh，离开再回来是旧数据：{missing}"
class TestPageIdentityHasOneSource:
    """「我在哪一页」只能有一个来源（第 21 轮）。

    知识库的「入库后自动刷新状态」用 ``location.hash.includes('kb')`` 判断，
    而全站从不给 ``location.hash`` 赋值（本项目没有 hash 路由）——**条件恒为假**，
    于是这条对用户明说过的承诺一次都没兑现过。
    实测（真浏览器 + 真服务）：上传后 7 秒内 0 次刷新、0 次 ``/documents`` 请求；
    把同一个判断换成 ``curPageId === 'kb'`` 后，同一段回调立刻变成 1 次。

    顺带：``includes`` 是子串匹配，``#kbSearch`` 也会被当成 ``kb`` ——
    名字匹配太松，与「按名取用」是同一类问题。
    """

    def _html(self) -> str:
        return _read_index()

    def test_page_identity_is_still_not_read_from_the_url(self):
        """「我在哪一页」仍然只认 curPageId，不许反过来读 URL。

        第 21 轮立的规矩：``location.hash.includes('kb')`` 判断当前页，
        而当时 hash 恒为空 —— 条件恒为假，承诺静默失效。

        第 24 轮加了 hash 路由，但方向是**单向的**：curPageId → hash。
        反向读 hash 判断当前页会踩回同一个坑，所以这条守卫依然有效，
        只是判据从「不许出现 location.hash」升级为「只许出现在那两处」：
        读在 ``afHashId()``，写/比较在 ``afSyncHash()``，一共 3 次。
        """
        code = _code_only(self._html())
        n = code.count("location.hash")
        assert n == 3, (
            f"location.hash 应只出现在 afHashId（读 1 处）与 afSyncHash（比较 + 写 2 处），"
            f"实际 {n} 处 —— 散开读写就又变成「同一件事两个来源」"
        )
        assert "function afHashId()" in code, "没有 afHashId()，读 hash 的唯一入口丢了"
        assert "function afSyncHash(id,replace)" in code, (
            "没有 afSyncHash()，写 hash 的唯一入口丢了"
        )

    def test_page_identity_has_a_single_helper(self):
        """页面身份判断收敛到 afOnPage，且唯一来源是 curPageId。"""
        code = _code_only(self._html())
        assert "window.afOnPage=id=>curPageId===id;" in code, (
            "没有 afOnPage 这个唯一入口，页面判断会再次散落各处"
        )

    def test_kb_auto_refresh_is_gated_on_the_current_page(self):
        """知识库那 6 处「只在自己页面上才刷」必须都走 afOnPage。

        六处 = 3 处「上传 / 重试 / 确认入库后延迟整页刷新」+ 1 处文档静默刷新
        + 1 处入库任务轮询（第 149 轮）+ 1 处「旧响应只在自己页面上才应用」的丢弃闸。
        """
        code = _code_only(self._html())
        n = code.count("afOnPage('kb')")
        assert n == 6, (
            f"应为 6 处（3 处延迟整页刷新 + 1 处文档静默刷新 + 1 处任务轮询"
            f" + 1 处旧响应丢弃），实际 {n} 处"
        )

    def test_document_list_has_a_manual_refresh_entry(self):
        """文档列表此前**没有任何手动刷新入口**：自动刷新一坏，就再没别的办法。"""
        html = self._html()
        assert (
            '<button class="btn ghost sm" type="button" onclick="kbLoadDocs()" '
            'title="立刻取一次最新状态，不必等自动刷新">刷新</button>' in html
        ), "文档管理卡片里没有「刷新」按钮"

    def test_auto_refresh_fires_only_on_its_own_page(self, browser_page):
        """在自己页面上真的会刷；在别的页面上不许把人拽回知识库。"""
        page, _ = browser_page
        page.wait_for_function(
            "() => typeof curPageId !== 'undefined' && !!curPageId", timeout=10000
        )
        res = page.evaluate(
            """async () => {
                const orig = window.showPage;
                let calls = 0;
                window.showPage = function () { calls++; return orig.apply(this, arguments); };
                try {
                    await showPage('kb');
                    pages.kb.inited = false;
                    if (afOnPage('kb')) showPage('kb');
                    const onOwn = calls;
                    await showPage('chat');
                    const afterChat = calls;
                    pages.kb.inited = false;
                    if (afOnPage('kb')) showPage('kb');
                    return { onOwn: onOwn, onOther: calls - afterChat, page: curPageId };
                } finally { window.showPage = orig; }
            }"""
        )
        assert res["onOwn"] >= 1, "在知识库页上，自动刷新仍然没有执行"
        assert res["onOther"] == 0, "已经离开知识库，自动刷新仍会把人拽回知识库页"
        assert res["page"] == "chat", "对照实验没生效：页面没真的切走"

    def test_manual_refresh_actually_refetches(self, browser_page):
        """「刷新」按钮必须真的去取数，不是只清一下界面。"""
        page, _ = browser_page
        page.wait_for_function(
            "() => typeof curPageId !== 'undefined' && !!curPageId", timeout=10000
        )
        res = page.evaluate(
            """async () => {
                const orig = window.kbLoadDocs;
                let n = 0;
                window.kbLoadDocs = function () { n++; return orig.apply(this, arguments); };
                try {
                    await showPage('kb');
                    const btn = [...pages.kb.el.querySelectorAll('button')]
                        .find(b => b.innerText.trim() === '刷新');
                    if (!btn) return { found: false, before: n, after: n };
                    const before = n;
                    btn.click();
                    return { found: true, before: before, after: n };
                } finally { window.kbLoadDocs = orig; }
            }"""
        )
        assert res["found"], "知识库文档管理区没有找到「刷新」按钮"
        assert res["after"] == res["before"] + 1, (
            f"点了刷新却没取数：点击前 {res['before']} 次、点击后 {res['after']} 次"
        )
class TestUrlIsThePageState:
    """URL 即页面状态（第 24 轮）。

    修复前的实测（真浏览器 + 真服务，PORT=8098）：

    · 点导航进「知识库」后 ``location.hash`` 仍是 ``''``，URL 一直是 ``/``；
    · 在「知识库」按 F5 → 回到「AI 对话」；
    · 直接访问 ``/#kb`` → 被忽略；
    · 点 kb → tools 后按「后退」→ ``curPageId`` 仍是 chat，地址栏却写着 ``#kb``；
    · 33 个页面里 URL 可直达的只有 1 个，还是因为它恰好是默认页；
    · 应用内切页产生的历史条目数为 0；
    · ``/#no-such-page`` 静默落到 chat，一个字都不说。

    """

    def _html(self) -> str:
        return _read_index()

    # ---- 静态 ----

    def test_show_page_is_the_only_writer_of_the_url(self):
        """写 URL 只能发生在 showPage 成功之后——一处入口，一处出口。"""
        code = _code_only(self._html())
        assert "afSyncHash(id,opts&&opts.replaceHash);" in code, (
            "showPage 没有把页面状态写回 URL，地址栏会与界面脱节"
        )

    def test_hashchange_is_wired_to_one_handler(self):
        code = _code_only(self._html())
        assert "addEventListener('hashchange'" in code, (
            "没有监听 hashchange：手改 URL、按后退/前进时界面不会跟着走"
        )
        assert "async function afOpenFromHash(id)" in code, (
            "没有 afOpenFromHash：URL → 界面这条路的入口丢了"
        )

    def test_boot_reads_the_page_from_the_url(self):
        """F5 / 分享链接要落到同一页——首屏必须从 URL 读，而不是写死 chat。"""
        code = _code_only(self._html())
        assert "const wantHash=afHashId();" in code, "boot 没有读 URL 里的页面"
        assert "showPage(firstId,{replaceHash:true})" in code, (
            "首屏没有用 replaceState 写 hash：会平白多一条「没有 hash」的幻影历史，"
            "用户按一次后退会发现界面没动"
        )

    def test_unknown_page_id_is_reported_not_swallowed(self):
        """链接里的 id 不存在时必须明确说，不能静默落到 chat。"""
        code = _code_only(self._html())
        assert "function afPageError(id,why,kind)" in code
        assert "showPage(wantHash,{fromHash:true})" in code, (
            "boot 没有把「URL 里的页面不存在」当成错误处理"
        )
        assert "'可能是链接拼错了，或这个页面已下线。'" in code, (
            "「链接拼错」与「脚本中断」用了同一句文案——原因说错了，"
            "用户会往错的方向修"
        )

    def test_the_back_button_goes_through_the_leave_guard(self):
        """后退是**新增的换页入口**，必须接上已有的 LEAVE_GUARDS。

        否则用户在应用内按后退，未保存的编辑会被静默丢弃——
        ``beforeunload`` 不会触发（同一个标签页内的换页）。
        """
        code = _code_only(self._html())
        assert "async function afLeaveOk()" in code, (
            "「离开当前页」没有收敛成一个共用函数，两条路径迟早分叉"
        )
        assert "if(ok===false&&curPageId)afSyncHash(curPageId);" in code, (
            "守卫拒绝后没有把 URL 还原：地址栏说着一页、屏幕显示另一页"
        )

    def test_register_page_stores_a_title_not_a_name(self):
        """把字段名钉住：页面对象里存的是 title（第 83 轮起值来自 NAV）。"""
        code = _code_only(self._html())
        # 第 156 轮多存一个 group（顶栏面包屑用），title 仍来自 NAV 的 name
        assert "pages[id]={el:sec,init,title:meta.name,crumb:meta.crumb,group:meta.group||'',inited:false,refresh};" in code

    def test_the_hash_format_cannot_collide_with_an_element_id(self):
        """hash 用 ``#/<id>`` 而不是裸 ``#<id>``。

        ``content`` 既是页面 id 又是 ``<div id="content">`` 的元素 id，
        裸写会让浏览器顺带滚动到那个元素。元素 id 不含 ``/``，加前缀就不撞。
        """
        code = _code_only(self._html())
        assert "const AF_HASH_PREFIX='#/';" in code, (
            "hash 前缀不是 '#/' —— 裸 '#<id>' 会与元素 id 撞车（content 就是一个）"
        )

    def test_re_entering_the_same_page_adds_no_history(self, browser_page):
        """每次重渲染都写一次 hash 会平白多出历史条目——用户按一次后退发现「没动」。"""
        page, _ = browser_page
        _wait_page(page)
        res = page.evaluate(
            """async () => {
                await showPage('chat');
                const n1 = history.length;
                await showPage('chat');
                await showPage('chat');
                return { n1: n1, n2: history.length };
            }"""
        )
        assert res["n1"] == res["n2"], (
            f"重复进入同一页多出了历史条目：{res['n1']} → {res['n2']}"
        )

    # ---- 真浏览器 ----

    def test_url_follows_navigation(self, browser_page):
        page, _ = browser_page
        _wait_page(page)
        res = page.evaluate(
            """async () => {
                await showPage('kb');
                const a = location.hash;
                await showPage('chat');
                const b = location.hash;
                return { a: a, b: b };
            }"""
        )
        assert res["a"] == "#/kb", f"切到知识库后 URL 没跟上：{res['a']!r}"
        assert res["b"] == "#/chat", f"切回对话后 URL 没跟上：{res['b']!r}"

    def test_a_hash_change_switches_the_page(self, browser_page):
        """手改 URL（等价于按后退/前进）时界面要跟着走。"""
        page, _ = browser_page
        _wait_page(page)
        page.evaluate("() => { location.hash = '#/tools'; }")
        page.wait_for_function("() => curPageId === 'tools'", timeout=8000)
        assert page.evaluate("() => curPageId") == "tools"

    def test_unknown_hash_renders_an_explanation(self, browser_page):
        page, _ = browser_page
        _wait_page(page)
        page.evaluate("() => { location.hash = '#/no-such-page'; }")
        page.wait_for_function(
            "() => document.getElementById('pageTitle').textContent === '页面不存在'",
            timeout=8000,
        )
        txt = page.evaluate("() => document.getElementById('content').innerText")
        assert "no-such-page" in txt, "没有把出问题的 id 说出来"
        assert "刷新页面重试" not in txt, "把「链接拼错」说成了「脚本中断」"
        # 收尾：把界面与 URL 都还原，别影响同模块的其它用例
        page.evaluate("() => { location.hash = '#/chat'; }")
        page.wait_for_function("() => curPageId === 'chat'", timeout=8000)

    def test_a_malformed_hash_does_not_break_the_page(self, browser_page):
        page, _ = browser_page
        _wait_page(page)
        page.evaluate("() => { location.hash = '#/%E4%B8%AD'; }")
        page.wait_for_function(
            "() => document.getElementById('pageTitle').textContent === '页面不存在'",
            timeout=8000,
        )
        page.evaluate("() => { location.hash = '#/chat'; }")
        page.wait_for_function("() => curPageId === 'chat'", timeout=8000)

    def test_boot_with_an_unknown_hash_reports_it(self, browser_page):
        """首屏就要从 URL 读，且 URL 里的 id 不存在时要说出来（不是落到 chat）。

        这一项必须**重新加载**页面：同文档改 hash 走的是 hashchange，
        验不到 ``boot()`` 里读 URL 的那一段。
        """
        page, _ = browser_page
        _wait_page(page)
        uri = _INDEX.resolve().as_uri()
        page.goto(uri + "#/no-such-page", wait_until="domcontentloaded")
        page.reload(wait_until="domcontentloaded")
        page.wait_for_function(
            "() => document.getElementById('pageTitle').textContent === '页面不存在'",
            timeout=10000,
        )
        # 收尾：重新加载回默认页，并把 fixture 存的「原版 api」补回来——
        # 重新加载会清掉模块作用域的注入，后面的用例还要用它还原。
        page.goto(uri + "#/chat", wait_until="domcontentloaded")
        page.reload(wait_until="domcontentloaded")
        _wait_page(page)
        page.evaluate("() => { window.__realApi = api; }")


class TestIqSelectionSurvivesRerender:
    """「索引问题」的勾选必须存进数据（第 22 轮）。

    第 7 轮治了知识库文档列表、第 12 轮治了生成记录，这是同一类的**最后一处**：
    勾选只写在 checkbox 上，而 ``iqLoad`` 会整块重建 tbody——
    翻页 / 排序 / 搜索 / 单条启停 / 绑定修改 / 批量生成跑完，任何一条都会把它抹掉。

    实测（真浏览器 + 真服务）：勾 2 条 → ``iqLoad()`` → 勾选 0 条、列表仍有 6 行；
    再点「批量删除」只得到一句「请先勾选条目」。界面从没告诉过用户勾选没了。

    同一轮还清掉三处相邻缺陷：搜索框无防抖（敲 6 个字符发 6 次请求）、
    筛选时不重置分页偏移（有匹配也显示空）、``iqEdit`` 拉一页列表再 find
    （超过 100 条就报「未找到该条目」）。
    """

    def _html(self) -> str:
        return _read_index()

    @staticmethod
    def _fn(code: str, sig: str) -> str:
        body = code[code.index(sig):]
        end = body.find("\n}")
        return body if end < 0 else body[: end + 2]

    def test_selection_is_stored_in_data_not_dom(self):
        """``iqSelected`` 不许再从 DOM 读 checked —— 重渲染后必然读到 0。"""
        code = _code_only(self._html())
        assert "let iqSel=new Set();" in code, "没有把勾选存进数据（Set）"
        body = self._fn(code, "function iqSelected(){")
        assert "document.querySelectorAll" not in body, (
            "iqSelected 还在直接读 DOM 的 checked，重渲染后必然读到 0"
        )
        assert "iqSel" in body, "iqSelected 没有以 iqSel 为准"

    def test_checkbox_restores_selection_on_render(self):
        code = _code_only(self._html())
        assert "iqSel.has(x.id)?'checked':''" in code, "渲染时没有回填勾选状态"

    def test_batch_bar_shows_how_many_are_selected(self):
        """勾了却没有任何反馈，是「静默抹掉」能骗过人的原因之一。"""
        html = self._html()
        assert 'id="iqSelCount"' in html, "没有「已选 N 条」"
        assert "iqRenderBatchBar" in html, "没有同步批量条的函数"
        # 渲染完必须同步，否则条上的数字是假的
        code = _code_only(html)
        assert code.count("iqRenderBatchBar();") >= 3, "渲染后没有同步批量条"

    def test_search_is_debounced_and_resets_paging(self):
        html = self._html()
        code = _code_only(html)
        assert 'oninput="iqSearch()"' in html, (
            "搜索框还是 oninput 直接 iqLoad()，敲几个字就发几次请求"
        )
        body = self._fn(code, "window.iqSearch=()=>{")
        assert "clearTimeout(iqQTimer)" in body, "没有防抖"
        # 第 76 轮起 offset 归零由 iqLoad 的**重置分支**负责，所以搜索必须
        # 不带参调 iqLoad；带了 'page' 就等价于「翻页」，在第 3 页搜一个只在
        # 第 1 页出现的词，会得到「一条都没有」。
        assert re.search(r"iqLoad\(\s*\)", body), (
            "搜索没有走重置路径（iqLoad() 不带参）—— 分页位置不会归零"
        )
        assert "'page'" not in body, "搜索走了翻页路径，分页位置不会被重置"
        load = self._fn(code, "async function iqLoad(")
        assert "pagerReset(" in load and "iqCache=[]" in load, (
            "iqLoad 的重置分支不再重建分页与缓存 —— 翻页会带着上一页的数据"
        )

    def test_edit_uses_the_detail_endpoint(self):
        """列表默认只返回 100 条，拉列表再 find 会把第 101 条判成「不存在」。"""
        code = _code_only(self._html())
        body = self._fn(code, "window.iqEdit=async id=>{")
        assert "index-questions/'+id" in body, (
            "iqEdit 还在拉一页列表再 find —— 超过 100 条时点「编辑」会被告知「未找到该条目」"
        )

    def test_batch_actions_clear_the_selection_after_they_succeed(self):
        code = _code_only(self._html())
        assert code.count("iqClearSel();iqLoad();") == 2, (
            "批量删除 / 批量启停成功后没有清空选择（选择已被消费掉，留着会让数字对不上）"
        )

    # ---- 真浏览器 ----

    _STUB = """() => {
        window.__iqStubN = 0;
        window.api = async (url) => {
            if (String(url).includes('/index-questions?')) {
                window.__iqStubN++;
                return { items: [
                    {id: 1, question: 'q1', answer: 'a1', link_count: 0, source_name: '手工', hit_count: 0, enabled: true},
                    {id: 2, question: 'q2', answer: 'a2', link_count: 0, source_name: '手工', hit_count: 0, enabled: true},
                ], total: 2 };
            }
            return window.__realApi(url);
        };
    }"""

    def test_selection_survives_a_real_rerender(self, browser_page):
        """走真实的 iqLoad 重渲染，勾选必须还在（含批量条与全选框）。"""
        page, _ = browser_page
        page.wait_for_function(
            "() => typeof curPageId !== 'undefined' && !!curPageId", timeout=10000
        )
        res = page.evaluate(
            """async () => {
                const stub = (""" + self._STUB + """)();
                void stub;
                try {
                    pages.indexQuestions.inited = false;
                    await showPage('indexQuestions');
                    const rows = document.querySelectorAll('[data-iqsel]').length;
                    document.querySelector('[data-iqsel="1"]').click();
                    const before = iqSelected().length;
                    const barBefore = ($('iqSelCount') || {}).textContent || '';
                    await iqLoad();                       // 真实的整块重建
                    return {
                        rows: rows,
                        before: before,
                        barBefore: barBefore,
                        after: iqSelected().length,
                        domChecked: [...document.querySelectorAll('[data-iqsel]')].filter(e => e.checked).length,
                        barAfter: ($('iqSelCount') || {}).textContent || '',
                        barVisible: (($('iqBatchBar') || {}).style || {}).display,
                    };
                } finally { window.api = window.__realApi; }
            }"""
        )
        assert res["rows"] == 2, f"桩数据没渲染出来：{res}"
        assert res["before"] == 1, "勾选没有生效"
        assert res["barBefore"] == "已选 1 条", f"批量条数字不对：{res['barBefore']!r}"
        assert res["after"] == 1, "重渲染后勾选被抹掉了"
        assert res["domChecked"] == 1, "重渲染后 checkbox 没有回填勾选"
        assert res["barAfter"] == "已选 1 条", f"重渲染后批量条没同步：{res['barAfter']!r}"
        assert res["barVisible"] == "flex", "批量条没有显示出来"

    def test_search_debounce_and_offset_reset_in_browser(self, browser_page):
        page, _ = browser_page
        page.wait_for_function(
            "() => typeof curPageId !== 'undefined' && !!curPageId", timeout=10000
        )
        res = page.evaluate(
            """async () => {
                const stub = (""" + self._STUB + """)();
                void stub;
                try {
                    pages.indexQuestions.inited = false;
                    await showPage('indexQuestions');
                    pagerState('iq.questions').offset = 50;
                    const inp = document.querySelector('#iqSearch');
                    inp.value = '';
                    const base = window.__iqStubN;
                    for (const ch of 'abc') {
                        inp.value += ch;
                        inp.dispatchEvent(new Event('input'));
                    }
                    const immediate = window.__iqStubN - base;
                    await new Promise(r => setTimeout(r, 600));
                    return {
                        immediate: immediate,
                        after: window.__iqStubN - base,
                        offset: pagerState('iq.questions').offset,
                    };
                } finally { window.api = window.__realApi; }
            }"""
        )
        assert res["immediate"] == 0, f"敲 3 个字符立刻发了 {res['immediate']} 次请求，没有防抖"
        assert res["after"] == 1, f"防抖后应只发 1 次，实际 {res['after']} 次"
        assert res["offset"] == 0, f"搜索时没有把分页偏移归零（仍是 {res['offset']}）"


class TestTopbarSurvivesLongUserContent:
    """第 27 轮：昵称是**用户可控**文本，它会把顶栏撑爆。

    后端允许昵称 **50 字**（`nickname = Column(String(50))`），
    而 `#afUserName` 是个 `.pill`，`.pill{white-space:nowrap}` **没有省略号**——
    它从不截断，只是一路变宽，把右边的入口推出视口。实测：

        3 字「管理员」                                   从不溢出
        20 字「张三（华东区渠道销售部）· 高级客户经理」      700px 起溢出
        50 字（后端上限）                                **1100px 起溢出**，900px 时溢 207px

    判据与第 26 轮的页面标题完全相同：**宽度不能由内容长度决定。**
    """

    def test_the_nickname_pill_is_bounded_and_ellipsised(self):
        """昵称是**用户可控**文本（后端上限 50 字），两处显示点都必须截断。

        第 227 轮：顶栏的 `#afUserName` 没了，显示点变成侧栏底部的 `.sf-name`
        与账号菜单头的 `.um-head .pill` —— 名字搬到哪儿都得有上限。
        """
        code = _code_only(_read_index())
        assert (
            ".sf-name{font-size:14px;color:#333;overflow:hidden;text-overflow:ellipsis;"
            "white-space:nowrap;max-width:120px}" in code
        ), "侧栏名字没有上限与省略号——50 字昵称会把侧栏撑开"
        assert (
            ".um-head .pill{font-size:10px;padding:1px 6px;font-weight:400;max-width:80px;"
            "overflow:hidden;" in code
        ), "账号菜单头里的名字没有上限——50 字昵称会把菜单撑爆"
        # flex:0 0 auto 不能省：overflow:hidden 会让 flex 项的 min-width:auto
        # 解析成 0，于是它变成默认的减震器，连 3 个字的「管理员」都会被压成 47px。
        #
        # 第 236 轮：原来这里断言的是「整个文件里出现过 flex:0 0 auto」——
        # 而这句话在别处（`#afUserName`）也成立，于是把 `.um-head .pill` 里那句删掉，
        # 断言照样过（变异 M210 实测「未被抓住 ✗」）。改成**钉住这条规则本身**。
        assert (
            "text-overflow:ellipsis;white-space:nowrap;flex:0 0 auto;margin:0}" in code
        ), "昵称 pill 会跟着一起缩——短昵称会被截断，比长昵称撑爆更难看"

    def test_the_shock_absorber_is_named_explicitly(self):
        """宽度必须与内容长度解耦 —— 第 227 轮换成「菜单是固定宽度」这条判据。

        原来靠「搜索框 80px 下限」当减震器，把缺口从昵称 pill 上引开；
        顶栏没有搜索框之后，这条不再成立。新的做法更直接：
        账号菜单写死 180px（照参考站实测），昵称与角色在 `.um-head` 里各自截断，
        菜单宽度不随名字长短变化。
        """
        code = _code_only(_read_index())
        assert re.search(r"\.af-usermenu\{[^}]*width:180px", code), (
            "账号菜单没有固定宽度——菜单宽度会随昵称长短变化"
        )
        assert ".um-head .pill{font-size:10px;padding:1px 6px;font-weight:400;max-width:80px" in code, (
            "菜单头里的名字/角色没有设上限，50 字昵称会把菜单撑开"
        )

    def test_the_deleted_sidebar_provider_pill_is_not_revived(self):
        """侧栏那颗「提供商药丸」第 200 轮按用户要求删除，**不许复活**（第 236 轮）。

        原来这条守的是它的省略号规则 —— 可元素早就不在了，于是这条守卫从第 200 轮起
        守的就是一段死 CSS：尺子还在响，靶子已经没了。更要命的是它给后来的改动壮了胆：
        同一个 id 上还挂着三处 JS 赋值，`loadProviders` 的 catch 分支那处**没有守卫**，
        一进异常分支就抛 `Cannot set properties of null`，把「加载失败」的兜底一起打断。

        所以判据反过来：id、JS 写入、样式规则三者**一个都不许回来**。
        三样只回来一样，就是「半个组件」—— 要么静默失效，要么运行时炸。
        """
        code = _code_only(_read_index())
        assert 'id="sideProvider"' not in code, (
            "侧栏提供商药丸又长回来了 —— 它的数据源（afRefreshShell）已经删了"
        )
        assert "$('sideProvider')" not in code, (
            "又有 JS 在给 #sideProvider 赋值 —— 元素不在，这一行运行时要么静默失效、要么抛 null"
        )
        assert "#sideProvider{" not in code, (
            "又给不存在的 #sideProvider 写样式了 —— 留着只会让下一个人以为它还在"
        )

    @pytest.mark.parametrize("width", [1440, 1024, 900, 768, 700, 681])
    def test_a_long_nickname_cannot_push_the_topbar_over(self, browser_page, width):
        """50 字是后端的真实上限，用它量才算量到了最坏情况。"""
        page, _errors = browser_page
        orig_vp = page.viewport_size
        state = page.evaluate("() => ({auth: afAuthEnabled, user: afUser})")
        try:
            page.set_viewport_size({"width": width, "height": 900})
            page.evaluate(
                """() => { afAuthEnabled = true;
                    afUser = {username: 'probe', nickname: '张三'.repeat(25), is_admin: true};
                    afRenderUser(); }"""
            )
            page.wait_for_timeout(200)
            res = page.evaluate(_SHELL_HITS)
            assert res["sw"] <= res["cw"] + 1, (
                f"{width}px 下一个 50 字昵称把顶栏撑爆了："
                f"scrollWidth={res['sw']} clientWidth={res['cw']}（溢 {res['sw'] - res['cw']}px）"
            )
            unreachable = [c for c in res["controls"] if c["hit"] != "self"]
            assert not unreachable, (
                f"{width}px 下这些入口被昵称挤得点不到："
                + "; ".join(f"{c['name']}({c['left']}~{c['right']})" for c in unreachable)
            )
            clipped = page.evaluate(
                """() => { const el = document.getElementById('sfUserName');
                    return {clipped: el.scrollWidth > el.clientWidth + 1,
                            w: Math.round(el.getBoundingClientRect().width)}; }"""
            )
            if width > 980:
                assert clipped["clipped"], (
                    f"{width}px 下侧栏名字宽 {clipped['w']}px 却没有截断——"
                    "50 字不可能装得下，说明 max-width:120px 没生效"
                )
            else:
                # ≤980px 侧栏收成 62px 图标条，名字整行收起（`.side:not(.open) .sf-name`）——
                # 压成 23px 的「半个字」比不显示更难看，长昵称也就无从撑破。
                assert clipped["w"] == 0, (
                    f"{width}px 下侧栏是图标条，名字却还占着 {clipped['w']}px"
                )
        finally:
            page.evaluate(
                "(s) => { afAuthEnabled = s.auth; afUser = s.user; afRenderUser(); }", state
            )
            page.set_viewport_size(orig_vp or {"width": 1280, "height": 720})

    @pytest.mark.parametrize("width", [1440, 1024, 900, 768, 700])
    def test_a_short_nickname_is_never_truncated(self, browser_page, width):
        """加省略号的副作用是「所有昵称都可能被压」——短名字被截断更难看。

        第 27 轮第一版只写了 `overflow:hidden`，没写 `flex:0 0 auto`，
        结果 1024px 下 3 个字的名字被压成 47px 显示成「管理…」。
        **上限是给长名字用的，不是给短名字用的。**
        （第 145 轮：探针名字改成「审计员」——「管理员」会命中「与角色撞名退回
        账号名」的回退，量到的就不再是 3 个字的名字了。）
        """
        page, _errors = browser_page
        orig_vp = page.viewport_size
        state = page.evaluate("() => ({auth: afAuthEnabled, user: afUser})")
        try:
            page.set_viewport_size({"width": width, "height": 900})
            page.evaluate(
                """() => { afAuthEnabled = true;
                    afUser = {username: 'probe', nickname: '审计员', is_admin: true};
                    afRenderUser(); }"""
            )
            page.wait_for_timeout(200)
            info = page.evaluate(
                """() => { const el = document.getElementById('sfUserName');
                    return {clipped: el.scrollWidth > el.clientWidth + 1,
                            w: Math.round(el.getBoundingClientRect().width),
                            text: el.textContent}; }"""
            )
            assert not info["clipped"], (
                f"{width}px 下 3 个字的昵称 {info['text']!r} 被截断了（宽 {info['w']}px）——"
                "上限应该只对长名字生效"
            )
        finally:
            page.evaluate(
                "(s) => { afAuthEnabled = s.auth; afUser = s.user; afRenderUser(); }", state
            )
            page.set_viewport_size(orig_vp or {"width": 1280, "height": 720})


class TestLeavingAPageStopsItsPollingForGood:
    """第 25 轮：离开页面时的清理必须是「粘」的。

    实测（真服务 + 真浏览器，`verify_ui_models.py`）：

        curPageId === 'modelEval'          ← 前置断言：确实在这一页
        meStopPoll() 执行了                ← 清理确实跑了
        但 700 ms 后 mePollTimer !== null  ← 定时器又被装回去了

    根因不在清理，而在**收尾**：`meLoadTasks` 成功之后会
    `if(running&&!mePollTimer) mePollTimer=setInterval(...)`。
    离开页面时若还有一次请求在途，它回来之后就把轮询重新拉了起来——
    用户已经走了，请求照发。

    判据：**清理之后还能被拉起来，等于没清理。**
    同族判据见「后台轮询失败不能擦掉已有好数据」：都是「一次迟到的响应
    改变了不该由它改变的状态」。
    """

    def test_the_rearm_is_gated_on_having_left_the_page(self):
        src = _code_only(_read_index())
        # 第 201 轮：轮询刷的是「当前结果区那个任务」（meView），不再是任务列表
        assert "mePollTimer=setInterval(()=>{" in src and "meView(meViewId)" in src, (
            "模型评测页的轮询实现变了，请同步更新本守卫"
        )
        assert "meAway" in src, (
            "重新起轮询没有判断「是不是已经离开这一页」——"
            "离开之后一个迟到的响应就会把轮询拉起来"
        )
        # 不能改用 `afOnPage`：`showPage` 先跑页面 init、之后才赋 `curPageId`，
        # 首次进入时它恒为假，这一页会永远不起轮询。
        assert "if(running&&!mePollTimer&&afOnPage('modelEval'))" not in src, (
            "用 afOnPage 当「还在这一页」的判据会在首次进入时恒为假"
        )

    def test_leaving_registers_both_stop_and_the_away_flag(self):
        src = _code_only(_read_index())
        assert "registerLeaveCleanup('modelEval',meLeave)" in src, (
            "离开这一页时只停表、不记「已经走了」，在途响应会把轮询拉起来"
        )
        assert "function meLeave()" in src and "meAway=true" in src

    def test_a_late_response_cannot_restart_the_polling(self, browser_page):
        page, _errors = browser_page
        # 按本项目既有约定打桩 `window.api`（fixture 会中止所有非 file:// 请求，
        # 用 page.route 打桩在这里取不到响应）。
        # 第 201 轮：轮询改成「刷当前结果区那个任务」，所以打桩要覆盖任务详情。
        page.evaluate(
            """() => {
                window.api = async (url, opt) => {
                    const u = String(url);
                    if (u.includes('/api/model-eval/tasks/1')) {
                        return { status: 'success', data: {
                            id: 1, name: '探针', status: 'running', progress: 10, result: {},
                        }};
                    }
                    if (u.includes('/api/model-eval/tasks')) {
                        return { status: 'success', data: { items: [], total: 0 }};
                    }
                    return window.__realApi(url, opt);
                };
            }"""
        )
        try:
            page.evaluate("() => { pages.modelEval.inited = false; showPage('modelEval'); }")
            page.wait_for_timeout(600)
            page.evaluate("() => meView(1)")
            page.wait_for_timeout(400)
            assert page.evaluate("() => mePollTimer !== null"), "（前置）有进行中的任务时应起轮询"

            page.evaluate("() => { showPage('chat'); }")
            page.wait_for_timeout(300)
            assert page.evaluate("() => mePollTimer === null"), (
                "离开模型评测页后轮询没有被停掉"
            )

            # 模拟「离开之后才回来的那次响应」
            page.evaluate("() => meView(1)")
            page.wait_for_timeout(400)
            assert page.evaluate("() => mePollTimer === null"), (
                "一个迟到的响应把轮询重新拉起来了——用户已经离开这一页，请求还在发"
            )

            # 再进这一页必须能重新起轮询（否则「离开一次就再也轮询不了」）
            page.evaluate("() => { showPage('modelEval'); }")
            page.wait_for_timeout(600)
            page.evaluate("() => meView(1)")
            page.wait_for_timeout(400)
            assert page.evaluate("() => mePollTimer !== null"), (
                "重新进入这一页后轮询起不来了——用户看着一个停在旧数据的结果区"
            )
        finally:
            page.evaluate("() => { meStopPoll(); window.api = window.__realApi; }")
            page.evaluate("() => { showPage('chat'); }")


# 外壳里「用户能点」的东西 + 它有没有被别的元素盖住。
# 用 elementFromPoint 做命中测试，而不是读 offsetParent：
# 第 26 轮实测 `#afLogoutBtn` 的 offsetParent 非空（「可见」），
# 但整块落在视口外，一个像素都接不到——**「在 DOM 里」不等于「摸得到」**。
#
# 第 227 轮：顶栏收成「☰ + 面包屑」，用户相关入口（待办/通知/改密/退出/健康/搜索）
# 全搬进侧栏左下角的账号菜单。测量面因此从「顶栏」扩到「外壳」——
# 只量顶栏的话，这些入口一条都量不到，守卫会以「找不到入口」的形式误报，
# 而真正要守的意图是**任何宽度下退出口/健康都摸得到**。
_SHELL_HITS = """() => {
    const tb = document.querySelector('.topbar');
    const vw = window.innerWidth, vh = window.innerHeight;
    const out = [];
    const probe = (c) => {
        const r = c.getBoundingClientRect();
        const cs = getComputedStyle(c);
        if (cs.display === 'none' || cs.visibility === 'hidden'
            || r.width === 0 || r.height === 0) return;
        const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
        let hit = null;
        if (cx >= 0 && cx <= vw && cy >= 0 && cy <= vh) {
            const e = document.elementFromPoint(cx, cy);
            hit = e ? (e === c || c.contains(e) ? 'self' : (e.id || e.className || e.tagName)) : null;
        }
        out.push({name: c.id || (c.textContent || '').trim().slice(0, 8) || c.className,
                  left: Math.round(r.left), right: Math.round(r.right), hit});
    };
    for (const c of tb.querySelectorAll('button, input, [onclick]')) probe(c);
    const sf = document.getElementById('sfUser');
    if (sf) probe(sf);
    // 菜单是浮层：先按真实路径打开再量，量完还原。
    // 「菜单关着所以量不到」不能算入口不可达——点开就摸得到；
    // 但必须走 afUserDropOpen（它负责按按钮矩形定位），直接改 hidden 量到的是
    // CSS 里那个未定位的默认位置。
    const d = document.getElementById('afUserDrop');
    if (d) {
        const was = d.hidden;
        if (typeof afUserDropOpen === 'function') afUserDropOpen(); else d.hidden = false;
        for (const c of d.querySelectorAll('button, [onclick]')) probe(c);
        if (!was && typeof afUserDropClose === 'function') { /* 本来就是开的，保持 */ }
        else if (typeof afUserDropClose === 'function') afUserDropClose();
        else d.hidden = was;
    }
    return {vw, controls: out, sw: tb.scrollWidth, cw: tb.clientWidth};
}"""


class TestTopbarEntriesStayReachable:
    """第 26 轮：顶栏右侧整块被挤出视口，手机上「退出」和「登录」都点不到。

    实测（390×844，真服务 + 真浏览器）：顶栏要 564px 而只有 328px，
    `#afUserArea` 落在 395~538、`#healthPill` 落在 548~626，全在视口外；
    而 `.main{overflow:hidden}` 连横向滚动都没有，`elementFromPoint`
    一个像素都接不到。后果不是「不好看」，是：

      · 已登录用户在手机上**退不了登录**；
      · 未登录用户在手机上**登不回去**（登录按钮同样在视口外）。

    根因不是「算错了一个宽度」，而是**取舍方式**：顶栏右侧每加一个动作就多一个按钮，
    第 25 轮加「改密」一处，就把 620px 这一档从「刚好装下」推成「溢出 6px」。
    所以修法必须让**宽度与条目数解耦**（收进账号菜单），而不是把 44px 挪到别处。
    """

    def test_the_account_entries_collapse_into_one_button(self):
        """第 227 轮：不再是「宽屏铺开一排、窄屏收进菜单」，而是**所有宽度**都收在
        侧栏左下角一颗按钮 + 一个下拉菜单里 —— 顶栏宽度与「用户入口有几个」彻底解耦。"""
        code = _code_only(_read_index())
        assert 'id="afUserArea"' not in code, "顶栏那排用户控件还在（#afUserArea）"
        assert re.search(r'id="sfUser"[^>]*onclick="afUserMenu\(\)"', code), (
            "左下角那颗用户按钮没有接上菜单（有菜单没入口）。"
            "这里必须走 afUserMenu 而不是直接 afUserDropToggle：未登录时它直接弹登录框"
        )
        for bid, why in (
            ("afLogoutBtn", "退出登录"),
            ("afPwdBtn", "修改密码"),
            ("afTodoBtn", "待办"),
            ("afNotifBtn", "通知"),
            ("healthPill", "服务状态"),
            ("afSearchBtn", "搜索"),
        ):
            assert f'id="{bid}"' in code, f"账号菜单里缺「{why}」的入口"

    def test_narrow_topbar_gives_up_the_optional_entries(self):
        """顶栏只留「☰ + 面包屑」：其余入口一律不在顶栏里，
        因此也不存在「窄屏才收起」——它们在任何宽度都只在账号菜单里。"""
        code = _code_only(_read_index())
        seg = code[code.index('<div class="topbar">') : code.index('<div class="content"')]
        for gone, why in (
            ("afTodoBtn", "待办"),
            ("afNotifBtn", "通知"),
            ("afHelpBtn", "快捷键"),
            ("gsearchInput", "搜索框"),
            ("afUserArea", "用户区"),
            ("afLogoutBtn", "退出"),
        ):
            assert gone not in seg, f"顶栏里还有「{why}」({gone})——第 227 轮应已搬进账号菜单"
        assert "navToggle" in seg and "pageCrumb" in seg, "顶栏不是「☰ + 面包屑」"

    def test_the_search_entry_lives_in_the_account_menu(self):
        """第 227 轮的坑：搜索框随顶栏一起被删，`initSearch` 因 `if(!input||!box)return`
        直接失效 —— 搜索和 Ctrl+K 一起哑掉，界面却没有任何提示。

        现在输入框住在固定定位的弹层里，入口在账号菜单第一行；下面三条把它钉住。
        """
        code = _code_only(_read_index())
        assert 'id="afSearchBtn"' in code, "账号菜单里没有搜索入口（有代码没入口）"
        assert "afSearchOpen()" in code, "搜索入口点了不打开弹层"
        assert 'id="gsearchInput"' in code, "弹层里没有输入框 —— initSearch 会直接 return"
        assert "afSyncSearchHint" in code, "提示语没有随断点切换"
        assert "i.placeholder=narrow?'搜索…':'搜索功能…  Ctrl + K'" in code, (
            "窄屏提示语里仍留着「Ctrl + K」——触摸设备上没有这个键，"
            "等于在教一个用不上的操作"
        )

    def test_the_page_title_is_the_one_thing_allowed_to_shrink(self):
        """标题是顶栏里唯一长度不受控的元素，必须由它吸收剩余空间。

        第 26 轮第一次修完只量了默认页（「对话」15px）就收工，
        逐页一量才发现 360px 下「RAG 评估」（31px）那页仍把健康指示挤了出去。
        让它 `flex:1 1 auto;min-width:0` + 省略号：**给多少空间用多少**，
        这样以后无论页面叫什么名字，都挤不掉右边的退出口。
        """
        code = _code_only(_read_index())
        assert ".af-title-wrap{flex:1 1 auto;min-width:0;overflow:hidden}" in code, (
            "页面标题没有设成「可收缩 + 省略」，长标题会把顶栏撑爆、把退出口挤出去"
        )
        assert ".topbar .title{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}" in code, (
            "标题没有省略号：收缩之后会变成半截字或者换行撑高顶栏"
        )

    def test_health_is_re_probed_instead_of_probed_once(self):
        """服务中途挂掉，顶栏不能一直说「运行正常」。

        实测（1440×900）：启动后观察 25 秒，`/health` 请求数 0，
        顶栏从 `运行正常` 到 `运行正常` 一动不动。
        **这不是「不够实时」，是「给出了一个错误的事实」**——
        用户会因此去别处排查，而不是去看服务。
        """
        code = _code_only(_read_index())
        assert "afHealthTimer=setInterval" in code, "健康状态只探一次，之后永不更新"
        assert "const h=await get('/health')" not in code, (
            "又回到「启动时探一次就不管了」的写法"
        )
        assert "afCheckHealth()" in code, "没有可重复调用的健康探测入口"

    def test_the_health_indicator_explains_itself(self):
        """窄屏正常态只剩一个圆点，所以它必须能被问、也必须能读出来。"""
        code = _code_only(_read_index())
        assert "hlabel" in code, (
            "健康状态没有把「圆点」和「文字」拆开，就无法做到「按异常程度分配空间」"
        )
        assert "el.setAttribute('aria-label','服务状态：'+text)" in code, (
            "窄屏只剩圆点时读屏用户读不到状态"
        )
        assert "af-alert" in code, "没有告警态，窄屏异常时无法把文字展开"
        assert "afHealthDetail" in code, "圆点不可点开，触摸设备上的用户不知道它是什么"

    def test_the_account_menu_still_leads_to_login(self):
        """手机上一旦退出，最要紧的是能马上登回去——中间不该再多一次点击。"""
        code = _code_only(_read_index())
        assert "if(!afUser)return afLoginForm();" in code, (
            "未登录时账号菜单没有直接弹登录框，用户要先点开菜单再点「登录」"
        )

    def test_the_health_timer_is_really_armed_and_the_pill_opens(self, browser_page):
        """静态断言只能证明「写了 setInterval」，证明不了它真的在跑。

        同族教训：守卫绑定了具体写法（`if(!confirm(`）而不是意图，
        于是迁移到 `confirmAsync` 之后守卫静默失效。这里改成问运行时。
        """
        page, _errors = browser_page
        assert page.evaluate("() => typeof afHealthTimer !== 'undefined'"), (
            "没有 afHealthTimer 这个变量——健康重探的定时器根本没建"
        )
        assert page.evaluate("() => afHealthTimer !== null"), (
            "启动之后健康重探的定时器是空的：服务中途挂掉不会被发现"
        )
        # 圆点/文字必须能被问出「这是什么」
        page.evaluate("() => afHealthDetail()")
        page.wait_for_timeout(250)
        assert page.evaluate(
            "() => document.getElementById('modalMask').classList.contains('show')"
        ), "点健康指示没有弹出说明"
        title = page.evaluate("() => document.getElementById('modalTitle').textContent")
        assert title == "服务状态", f"健康指示弹出的是别的东西：{title!r}"
        body = page.evaluate("() => document.getElementById('modalBody').innerText")
        assert "服务" in body, "服务状态弹层里没有说明"
        foot = page.evaluate("() => document.getElementById('modalFoot').innerText")
        assert "重新检测" in foot, "服务状态弹层里没有「重新检测」，异常时用户只能干等 30 秒"
        assert "监控" in foot, "服务状态弹层没有通往「监控」页的出口"
        page.evaluate("() => closeModal()")
        page.wait_for_timeout(150)

    def test_the_health_poll_pauses_in_a_hidden_tab(self, browser_page):
        """后台标签页不该每 30 秒敲一次 /health；切回来要立刻给新结果。

        「切回来立刻补一次」不是顺手加的：切走期间服务可能已经挂了，
        而用户回到这一页时看到的是**切走之前**的旧状态——
        那又是一条「错误的事实」，正是本轮要修的东西。
        """
        page, _errors = browser_page

        def set_hidden(v):
            page.evaluate(
                """(h) => {
                    Object.defineProperty(document, 'hidden', {value: h, configurable: true});
                    document.dispatchEvent(new Event('visibilitychange'));
                }""",
                v,
            )

        try:
            page.evaluate(
                """() => { window.__healthHits = 0;
                    window.api = async (u, o) => {
                        if (String(u).includes('/health')) { window.__healthHits++; }
                        return window.__realApi(u, o);
                    }; }"""
            )
            assert page.evaluate("() => afHealthTimer !== null"), "（前置）轮询本来就没在跑"

            set_hidden(True)
            page.wait_for_timeout(200)
            assert page.evaluate("() => afHealthTimer === null"), (
                "标签页切到后台后健康轮询没停表——每 30 秒白敲一次 /health"
            )

            page.evaluate("() => { window.__healthHits = 0; }")
            set_hidden(False)
            page.wait_for_timeout(400)
            assert page.evaluate("() => afHealthTimer !== null"), (
                "切回前台后健康轮询没恢复——服务中途挂掉又不会被发现了"
            )
            assert page.evaluate("() => window.__healthHits") >= 1, (
                "切回前台没有立刻补一次探测：用户看到的还是切走之前的旧状态"
            )
        finally:
            page.evaluate("() => { window.api = window.__realApi; }")
            page.evaluate(
                "() => Object.defineProperty(document, 'hidden', {value: false, configurable: true})"
            )
            page.evaluate("() => { if (typeof afStartHealth === 'function') afStartHealth(); }")
            page.wait_for_timeout(100)

    def test_clicking_recheck_actually_re_probes(self, browser_page):
        """「重新检测」不能是个装饰按钮。"""
        page, _errors = browser_page
        try:
            page.evaluate(
                """() => { window.__healthHits = 0;
                    window.api = async (u, o) => {
                        if (String(u).includes('/health')) { window.__healthHits++; }
                        return window.__realApi(u, o);
                    }; }"""
            )
            page.evaluate("() => afHealthDetail()")
            page.wait_for_timeout(200)
            page.evaluate("() => afHealthRecheck()")
            page.wait_for_timeout(500)
            hits = page.evaluate("() => window.__healthHits")
            assert hits >= 1, "点了「重新检测」但没有发出任何 /health 请求"
        finally:
            page.evaluate("() => { window.api = window.__realApi; closeModal(); }")
            page.wait_for_timeout(150)

    def test_get_forwards_its_options(self):
        """`const get=u=>api(u)` 会静默丢掉第二个参数。

        三处 `get(...,{__noAuthRetry:true})` 因此从来没有生效过：
        写着「别弹登录框」的调用照样会弹。参数被丢掉不报错，
        只会让调用方的意图退化成一句注释。
        """
        code = _code_only(_read_index())
        assert "const get=u=>api(u);" not in code, "get 又把第二个参数丢掉了"
        assert "const get=(u,o)=>api(u,o);" in code, "get 没有把 opt 原样转发给 api"

    # ---- 真浏览器：宽度是量出来的，不是算出来的 ----

    @staticmethod
    def _hit_test(page):
        return page.evaluate(_SHELL_HITS)

    def _assert_all_reachable(self, page, label):
        res = self._hit_test(page)
        assert res["sw"] <= res["cw"] + 1, (
            f"{label}：顶栏横向溢出 {res['sw'] - res['cw']}px（scrollWidth={res['sw']} "
            f"clientWidth={res['cw']}）——`.main` 是 overflow:hidden，溢出的部分点不到"
        )
        unreachable = [c for c in res["controls"] if c["hit"] != "self"]
        assert not unreachable, (
            f"{label}：这些入口点不到 → "
            + "; ".join(f"{c['name']}({c['left']}~{c['right']})" for c in unreachable)
        )
        names = {c["name"] for c in res["controls"]}
        # 第 227 轮：退出口与健康指示只剩**一种形态** —— 侧栏左下角的账号菜单。
        # 断言仍认意图（有没有出口），不绑位置；但要求真的在外壳里摸得到。
        assert "navToggle" in names or res["vw"] > 980, (
            f"{label}：窄屏下找不到展开导航的按钮（导航就出不来了）"
        )
        assert "sfUser" in names, (
            f"{label}：左下角账号按钮摸不到——菜单打不开，所有用户入口一起消失"
        )
        assert "afLogoutBtn" in names, (
            f"{label}：账号菜单里找不到「退出登录」（实际 {sorted(names)}）"
        )
        assert "healthPill" in names, (
            f"{label}：账号菜单里找不到健康指示——服务挂了用户看不见"
        )
        return res

    def test_at_390px_every_topbar_entry_is_hit_testable(self, browser_page):
        """390×844 是项目自己声明的窄屏目标（见 verify_ui_narrow.py）。"""
        page, _errors = browser_page
        orig_vp = page.viewport_size
        state = page.evaluate(
            "() => ({auth: afAuthEnabled, user: afUser})"
        )
        try:
            page.set_viewport_size({"width": 390, "height": 844})
            # 鉴权开着、并且已经登录——这是最挤的一种状态（4 个入口）
            page.evaluate(
                """() => {
                    afAuthEnabled = true;
                    afUser = {username: 'probe', nickname: '探针', is_admin: true};
                    afRenderUser();
                }"""
            )
            # 正常态：健康只剩一个圆点
            page.evaluate(
                """() => { window.api = async (u, o) => String(u).includes('/health')
                    ? {status: 'success', data: {status: 'healthy'}}
                    : window.__realApi(u, o); }"""
            )
            page.evaluate("() => afCheckHealth()")
            page.wait_for_timeout(200)
            res = self._assert_all_reachable(page, "390px 正常态")
            assert "healthPill" in {c["name"] for c in res["controls"]}, (
                "正常态下健康指示不可达——服务挂了用户就看不见"
            )
            # 第 227 轮：健康指示搬进账号菜单，不再需要「正常态收成圆点」去腾顶栏宽度。
            # 菜单有一整行的余量，正常态写清「运行正常」反而更有用。
            # **必须先把菜单打开再读 innerText**：菜单关着时元素未被渲染，
            # innerText 会退化成 textContent —— 「文字被 CSS 藏掉」这种破坏就读不出来
            # （M199 第一次重钉就是被这个盲区放过的）。
            page.evaluate("() => afUserDropOpen()")
            page.wait_for_timeout(150)
            normal_text = page.evaluate(
                "() => document.getElementById('healthPill').innerText.trim()"
            )
            assert normal_text, (
                "菜单里的健康指示没有文字——点开菜单也看不出服务是否正常"
            )
            page.evaluate("() => afUserDropClose()")

            # 告警态：健康展开成文字，此时空间最紧
            page.evaluate(
                """() => { window.api = async (u, o) => {
                    if (String(u).includes('/health')) throw new Error('boom');
                    return window.__realApi(u, o); }; }"""
            )
            page.evaluate("() => afCheckHealth()")
            page.wait_for_timeout(200)
            self._assert_all_reachable(page, "390px 告警态")
            page.evaluate("() => afUserDropOpen()")
            page.wait_for_timeout(150)
            alert_text = page.evaluate(
                "() => document.getElementById('healthPill').innerText.trim()"
            )
            page.evaluate("() => afUserDropClose()")
            assert "离线" in alert_text or "异常" in alert_text, (
                f"390px 告警态下健康指示只剩一个圆点（innerText={alert_text!r}），"
                "用户看不出服务已经挂了。「正常时安静、异常时醒目」是这套取舍的前提——"
                "少了后半句，省下来的空间就是用「看不见故障」换的。"
            )
        finally:
            page.evaluate("() => { window.api = window.__realApi; }")
            page.evaluate(
                "(s) => { afAuthEnabled = s.auth; afUser = s.user; afRenderUser(); }", state
            )
            page.set_viewport_size(orig_vp or {"width": 1280, "height": 720})

    @pytest.mark.parametrize("width", [360, 414, 620, 680, 768])
    def test_topbar_fits_across_the_small_widths(self, browser_page, width):
        """断点两侧都要量。第 26 轮漏掉的正是 620 这一档：
        加一个按钮之前它刚好装下，加完就溢出 6px——**边界是最先破的地方**。"""
        page, _errors = browser_page
        orig_vp = page.viewport_size
        state = page.evaluate("() => ({auth: afAuthEnabled, user: afUser})")
        try:
            page.set_viewport_size({"width": width, "height": 844})
            page.evaluate(
                """() => {
                    afAuthEnabled = true;
                    afUser = {username: 'probe', nickname: '探针', is_admin: false};
                    afRenderUser();
                    window.api = async (u, o) => String(u).includes('/health')
                        ? {status: 'success', data: {status: 'healthy'}}
                        : window.__realApi(u, o);
                }"""
            )
            page.evaluate("() => afCheckHealth()")
            page.wait_for_timeout(150)
            self._assert_all_reachable(page, f"{width}px")
        finally:
            page.evaluate("() => { window.api = window.__realApi; }")
            page.evaluate(
                "(s) => { afAuthEnabled = s.auth; afUser = s.user; afRenderUser(); }", state
            )
            page.set_viewport_size(orig_vp or {"width": 1280, "height": 720})

    @pytest.mark.parametrize("width", [360, 390])
    def test_every_page_title_fits_the_narrow_topbar(self, browser_page, width):
        """页面标题是顶栏里**唯一长度不受控**的元素，所以要逐页量。

        第 26 轮第一次修完只量了默认页（标题「对话」）就收工，逐页一量才发现
        360px 下「RAG 评估」「API 密钥」两页仍然溢出、健康指示点不到。
        **同一个顶栏，33 个页面就是 33 种宽度——只量一页等于没量。**
        """
        page, _errors = browser_page
        orig_vp = page.viewport_size
        state = page.evaluate("() => ({auth: afAuthEnabled, user: afUser})")
        try:
            page.set_viewport_size({"width": width, "height": 844})
            page.evaluate(
                """() => { afAuthEnabled = true;
                    afUser = {username: 'probe', nickname: '探针', is_admin: true};
                    afRenderUser(); }"""
            )
            page.wait_for_timeout(150)
            # ---- 三条窄屏顶栏「预算」必须**真的生效**（第 87 轮）----
            # 只逐页量「当前这 33 页刚好装得下」抓不到预算被悄悄放宽：
            # 页面标题是唯一不受控的长度，下一条更长的标题就会破。
            # 所以这里直接量**计算后的 CSS 生效值**，而不是只看结果。
            page.evaluate("() => document.querySelector('.topbar').classList.remove('af-alert')")
            budgets = page.evaluate(
                """() => {
                    const tw=document.querySelector('.af-title-wrap');
                    const tcs=tw?getComputedStyle(tw):null;
                    return {
                        minW: tcs?tcs.minWidth:null,
                        overflow: tcs?tcs.overflow:null,
                    };
                }"""
            )
            # 第 227 轮：顶栏只剩「☰ + 标题」，原来那两条预算（搜索框 80px、
            # ≤380px 把健康圆点让位）失去对象——它们量的元素已经不在顶栏里。
            # 仍然要守的是：**标题容器可收缩**，否则最长的那个页面标题照样把顶栏撑爆
            # （`.main` 是 overflow:hidden，溢出的部分一个像素都点不到）。
            assert budgets["minW"] == "0px" and budgets["overflow"] == "hidden", (
                f"{width}px：标题容器不能收缩（min-width={budgets['minW']}，"
                f"overflow={budgets['overflow']}）—— 长标题会把顶栏撑爆"
            )
            ids = page.evaluate("() => Object.keys(pages)")
            # **现场数**已注册页面，而不是写死 33 —— 写死的守卫在加页时
            # 只会告诉你「数字变了」，而这里真正要守的是「每一页都不横向溢出」。
            expected = len(set(_REGISTER.findall(_read_index())))
            assert len(ids) == expected, f"页面数变了（{len(ids)}，源码注册 {expected}）"
            offenders, narrowest = [], (10 ** 6, "", "")
            for pid in ids:
                page.evaluate("(id) => showPage(id)", pid)
                page.wait_for_timeout(90)
                res = self._hit_test(page)
                unreachable = [c for c in res["controls"] if c["hit"] != "self"]
                title = page.evaluate("() => document.getElementById('pageTitle').textContent")
                title_w = page.evaluate(
                    "() => Math.round(document.getElementById('pageTitle')"
                    ".getBoundingClientRect().width)"
                )
                if title_w < narrowest[0]:
                    narrowest = (title_w, title, pid)
                if res["sw"] > res["cw"] + 1 or unreachable:
                    offenders.append((
                        pid, title, res["sw"] - res["cw"],
                        [c["name"] for c in unreachable],
                    ))
            assert not offenders, (
                f"{width}px 下这些页面把顶栏挤爆了（标题越长越容易）："
                + "; ".join(f"{p}({t!r}) 溢{o}px 点不到{u}" for p, t, o, u in offenders)
            )
            # 「装得下」不够——标题被压成半截同样等于看不见。
            # 360px 下标题一度只剩 19px（一个汉字都显示不全），比不显示更难看。
            assert narrowest[0] >= 24, (
                f"{width}px 下页面标题被压到 {narrowest[0]}px（{narrowest[1]!r} / {narrowest[2]}）——"
                "顶栏是装下了，但用户看不出自己在哪一页。窄屏该让位的是那个绿点，不是标题"
            )
        finally:
            page.evaluate(
                "(s) => { afAuthEnabled = s.auth; afUser = s.user; afRenderUser(); }", state
            )
            page.evaluate("() => showPage('chat')")
            page.set_viewport_size(orig_vp or {"width": 1280, "height": 720})

    def test_the_account_menu_is_the_same_entry_in_both_states(self, browser_page):
        """左下角那颗用户按钮在「已登录」和「未登录」下都得能用 ——
        已登录弹账号菜单，未登录直接给登录框。

        第 227 轮：入口从顶栏的「账号按钮」改成侧栏底部的 `#sfUser`
        （顶栏那排用户控件全部搬进它弹出来的菜单），但「未登录时不多套一层」不变。
        """
        page, _errors = browser_page
        orig_vp = page.viewport_size
        state = page.evaluate("() => ({auth: afAuthEnabled, user: afUser})")
        try:
            page.set_viewport_size({"width": 390, "height": 844})
            # 已登录：左下角写着名字，点开是账号菜单
            page.evaluate(
                """() => { afAuthEnabled = true;
                    afUser = {username: 'probe', nickname: '探针', is_admin: true};
                    afRenderUser(); }"""
            )
            page.wait_for_timeout(150)
            assert page.evaluate(
                "() => document.getElementById('sfUserName').textContent"
            ) == "探针", "已登录时左下角没有显示身份，用户不知道点开是谁的账号"
            page.click("#sfUser")
            page.wait_for_timeout(250)
            assert page.evaluate("() => !document.getElementById('afUserDrop').hidden"), (
                "点左下角用户按钮没有弹出账号菜单"
            )
            body = page.evaluate("() => document.getElementById('afUserDrop').innerText")
            assert "探针" in body, "账号菜单里没写当前身份"
            assert "退出" in body, "账号菜单里没有退出口"
            page.evaluate("() => afUserDropClose()")
            page.wait_for_timeout(150)

            # 未登录：同一颗按钮直接给登录框（不套第二层菜单）
            page.evaluate("() => { afUser = null; afRenderUser(); }")
            page.wait_for_timeout(150)
            assert page.evaluate(
                "() => document.getElementById('sfUserName').textContent"
            ) == "未登录", "未登录时左下角没有说清当前没登录"
            page.click("#sfUser")
            page.wait_for_timeout(250)
            title = page.evaluate("() => document.getElementById('modalTitle').textContent")
            assert title == "登录", f"未登录时点左下角按钮没有直接弹登录框：{title!r}"
            assert page.evaluate("() => !!document.getElementById('afLU')"), "登录框里没有用户名输入框"
        finally:
            page.evaluate("() => { closeModal(); afUserDropClose(); }")
            page.evaluate(
                "(s) => { afAuthEnabled = s.auth; afUser = s.user; afRenderUser(); }", state
            )
            page.set_viewport_size(orig_vp or {"width": 1280, "height": 720})

    def test_the_search_popup_opens_from_the_menu(self, browser_page):
        """第 227 轮：搜索从顶栏搬进弹层，入口在账号菜单 —— 整条链路要真的通。

        只断言「`#afSearchBtn` 在 markup 里」是不够的：
        `initSearch` 一开头就是 `if(!input||!box)return`，输入框不在页面上，
        整段搜索逻辑（渲染、Ctrl+K、结果点击跳页）会**静默全部失效**。
        这里从打开、聚焦、出结果到关闭走一遍，把「有入口没功能」也堵住。
        """
        page, _errors = browser_page
        try:
            page.evaluate("() => { showPage('chat'); afSearchOpen(); }")
            page.wait_for_timeout(200)
            assert not page.evaluate("() => document.getElementById('afSearchPop').hidden"), (
                "afSearchOpen 没有把搜索弹层显示出来"
            )
            assert page.evaluate(
                "() => document.activeElement && document.activeElement.id"
            ) == "gsearchInput", "搜索弹层打开后没有把光标放进输入框"
            # __gsearch 是 initSearch 在自己的闭包里暴露的 —— 它存在就说明那段代码真的跑到了
            assert page.evaluate("() => typeof window.__gsearch === 'function'"), (
                "initSearch 没有初始化（`if(!input||!box)return` 提前退出了）"
            )
            hits = page.evaluate(
                """() => { window.__gsearch('知识');
                    return document.querySelectorAll('#gsearchResults .gresult[data-id]').length; }"""
            )
            assert hits > 0, "搜「知识」没有任何结果——搜索的渲染链路没接上"
            page.evaluate("() => afSearchClose()")
            page.wait_for_timeout(150)
            assert page.evaluate("() => document.getElementById('afSearchPop').hidden"), (
                "afSearchClose 没有把搜索弹层收起"
            )
        finally:
            page.evaluate("() => { afSearchClose(); showPage('chat'); }")


class TestLoginPageIsARealPage:
    """第 126 轮：用户报告「前端没有做登录界面」。

    原先只有 401 后的弹窗与内容区登录墙；首次打开（鉴权开启）先看到应用骨架，
    关掉弹窗只剩加载失败，鉴权关闭时连入口都没有。这一组在真浏览器里验收
    新的全屏登录页：它是 .app 的兄弟节点，显示/隐藏都不许拆应用。
    """

    @staticmethod
    def _reset(page):
        page.evaluate(
            """() => { afHideLoginGate();
                afUser = null; afAuthEnabled = false; afAuthKnown = false;
                afCaptchaEnabled = false; afRenderUser(); }"""
        )

    def test_the_login_page_covers_the_app_without_destroying_it(self, browser_page):
        page, _ = browser_page
        before = page.evaluate("() => document.querySelectorAll('#content .page').length")
        page.evaluate(
            """() => { localStorage.removeItem('af-last-user');
                afAuthEnabled = true; afAuthKnown = true; afUser = null; afRenderUser();
                afShowLoginGate(); }"""
        )
        page.wait_for_timeout(200)
        assert page.evaluate(
            "() => document.getElementById('afLoginGate').classList.contains('show')"
        ), "登录页没有显示"
        assert page.evaluate(
            "() => getComputedStyle(document.getElementById('afLoginGate')).display"
        ) != "none", "登录页 display 仍是 none"
        assert page.evaluate(
            "() => document.getElementById('afGateTitle').textContent"
        ) == "欢迎登录 AI HUB", "登录页标题不对（参考站真界面是 AI HUB，中间有空格）"
        assert page.evaluate(
            "() => document.querySelectorAll('#content .page').length"
        ) == before, "显示登录页把 #content 里的页面 DOM 拆掉了"
        assert page.evaluate("() => document.activeElement && document.activeElement.id") == "afGateUser", (
            "没有记住用户名时焦点应落在用户名输入框"
        )
        self._reset(page)

    def test_the_login_page_rejects_empty_input_without_a_request(self, browser_page):
        page, _ = browser_page
        page.evaluate(
            """() => { afAuthEnabled = true; afAuthKnown = true; afUser = null;
                window.__realFetch2 = window.fetch; window.__seen = [];
                window.fetch = (...a) => { window.__seen.push(String(a[0]));
                    return window.__realFetch2(...a); };
                afShowLoginGate();
                document.getElementById('afGateUser').value = '';
                document.getElementById('afGatePass').value = ''; }"""
        )
        page.evaluate("() => afGateSubmit()")
        page.wait_for_timeout(150)
        assert "请填写用户名和密码" in page.evaluate(
            "() => document.getElementById('afGateMsg').textContent"
        ), "空表单没有给出可读提示"
        assert page.evaluate(
            "() => window.__seen.filter(u => u.includes('/api/auth/login')).length"
        ) == 0, "空表单也发了登录请求"
        page.evaluate("() => { window.fetch = window.__realFetch2; }")
        self._reset(page)

    def test_the_password_visibility_toggle_really_switches(self, browser_page):
        page, _ = browser_page
        page.evaluate(
            """() => { afAuthEnabled = true; afAuthKnown = true; afShowLoginGate();
                const p = document.getElementById('afGatePass');
                p.value = 'secret';
                // 第 218 轮：按钮改成「输入后才出现」（参考站 suffix 行为），
                // 直接写 value 不触发 input 事件，这里补一次，与真人敲键同路径。
                p.dispatchEvent(new Event('input')); }"""
        )
        assert page.evaluate("() => document.getElementById('afGatePass').type") == "password"
        page.click("#afGateEye")
        assert page.evaluate("() => document.getElementById('afGatePass').type") == "text"
        assert page.evaluate("() => document.getElementById('afGateEye').textContent") == "隐藏"
        assert page.evaluate("() => document.getElementById('afGateEye').getAttribute('aria-pressed')") == "true"
        page.click("#afGateEye")
        assert page.evaluate("() => document.getElementById('afGatePass').type") == "password"
        self._reset(page)

    # ---------- 第 144 轮：验证码（字段与服务端开关同源、真能提交） ----------

    def test_the_page_learns_the_captcha_switch_from_the_status_endpoint(self, browser_page):
        """「要不要填验证码」只听 `/api/auth/status`，页面不自己猜。

        守的是**接线**而不是渲染：把 ``afAuthInit`` 里读 ``captcha_enabled``
        那一句改掉，这里会红；下面那条手工设 ``afCaptchaEnabled`` 的用例不会。
        """
        page, _ = browser_page
        self._reset(page)
        page.evaluate(
            """() => { window.__realFetch7 = window.fetch;
                window.fetch = async (u, o) => {
                    if (String(u).includes('/api/auth/status')) {
                        return new Response(JSON.stringify({status:'success', data:{
                            enabled:true, known:true, user:null, captcha_enabled:true}}),
                            {status:200, headers:{'Content-Type':'application/json'}});
                    }
                    if (String(u).includes('/api/auth/captcha')) {
                        return new Response(JSON.stringify({status:'success', data:{
                            captcha_id:'e'.repeat(32),
                            image:'data:image/png;base64,EEEE', expires_in:120}}),
                            {status:200, headers:{'Content-Type':'application/json'}});
                    }
                    return window.__realFetch7(u, o);
                };
                localStorage.removeItem('af-token'); }"""
        )
        try:
            page.evaluate("() => afAuthInit()")
            page.evaluate("() => afShowLoginGate()")
            page.wait_for_function("() => afCaptchaId !== ''", timeout=5000)
            assert page.evaluate("() => afCaptchaEnabled") is True, (
                "状态接口说验证码开着，页面没有跟着打开这一栏"
            )
            assert page.evaluate(
                "() => document.getElementById('afGateCaptchaField').hidden"
            ) is False, "验证码开着，登录页却没有这一栏"
            assert page.evaluate(
                "() => document.getElementById('afGateCaptchaImg').src"
            ).startswith("data:image/png"), "验证码图不是服务端给的那张 PNG"
        finally:
            page.evaluate("() => { window.fetch = window.__realFetch7; }")
            self._reset(page)

    def test_the_captcha_field_follows_the_server_switch(self, browser_page):
        """服务端说关着就不出现；说开着就出现，并且真的去取了图。"""
        page, _ = browser_page
        page.evaluate(
            """() => { afAuthEnabled = true; afAuthKnown = true; afCaptchaEnabled = false;
                afUser = null; afRenderUser(); afShowLoginGate(); }"""
        )
        page.wait_for_timeout(150)
        assert page.evaluate(
            "() => document.getElementById('afGateCaptchaField').hidden"
        ) is True, "服务端没开验证码，页面却摆着一个填了也没人看的框"

        page.evaluate(
            """() => { window.__realFetch4 = window.fetch;
                window.fetch = async (u, o) => {
                    if (String(u).includes('/api/auth/captcha')) {
                        return new Response(JSON.stringify({status:'success', data:{
                            captcha_id:'c'.repeat(32),
                            image:'data:image/png;base64,AAAA', expires_in:120}}),
                            {status:200, headers:{'Content-Type':'application/json'}});
                    }
                    return window.__realFetch4(u, o);
                };
                afCaptchaEnabled = true; afShowLoginGate(); }"""
        )
        page.wait_for_function("() => afCaptchaId !== ''", timeout=5000)
        assert page.evaluate(
            "() => document.getElementById('afGateCaptchaField').hidden"
        ) is False, "服务端开着验证码，登录页却没有这一栏"
        assert page.evaluate(
            "() => document.getElementById('afGateCaptchaImg').hidden"
        ) is False, "验证码图没有显示出来"
        assert page.evaluate(
            "() => document.getElementById('afGateCaptchaImg').src"
        ).startswith("data:image/png"), "验证码图不是服务端给的那张 PNG"
        page.evaluate("() => { window.fetch = window.__realFetch4; }")
        self._reset(page)

    def test_login_submit_carries_the_captcha_pair(self, browser_page):
        """提交体里必须带 captcha_id 与 captcha_code —— 少任一个就是必然 400。"""
        page, _ = browser_page
        page.evaluate(
            """() => { window.__realFetch5 = window.fetch; window.__bodies = [];
                window.fetch = async (u, o) => {
                    if (String(u).includes('/api/auth/login')) {
                        window.__bodies.push(JSON.parse(o.body));
                        return new Response(JSON.stringify({status:'error', message:'用户名或密码错误'}),
                            {status:401, headers:{'Content-Type':'application/json'}});
                    }
                    if (String(u).includes('/api/auth/captcha')) {
                        return new Response(JSON.stringify({status:'success', data:{
                            captcha_id:'d'.repeat(32),
                            image:'data:image/png;base64,BBBB', expires_in:120}}),
                            {status:200, headers:{'Content-Type':'application/json'}});
                    }
                    return window.__realFetch5(u, o);
                };
                afAuthEnabled = true; afAuthKnown = true; afCaptchaEnabled = true;
                afUser = null; afRenderUser(); afShowLoginGate();
                document.getElementById('afGateUser').value = 'probe';
                document.getElementById('afGatePass').value = 'pw-123456'; }"""
        )
        # 取码完成时会清空输入框（旧图上填的字对新图没意义），所以先等图、
        # 再照图填码——顺序反过来的话提交体里是空串，用例量到的就不是接线。
        page.wait_for_function("() => afCaptchaId !== ''", timeout=5000)
        page.evaluate("() => { document.getElementById('afGateCaptcha').value = 'AB3D'; }")
        page.evaluate("() => afGateSubmit()")
        page.wait_for_function("() => window.__bodies.length > 0", timeout=5000)
        body = page.evaluate("() => window.__bodies[0]")
        assert body.get("username") == "probe" and body.get("password") == "pw-123456"
        assert body.get("captcha_code") == "AB3D", f"提交体没带验证码：{body}"
        assert body.get("captcha_id") == "d" * 32, f"提交体没带验证码编号：{body}"
        page.evaluate("() => { window.fetch = window.__realFetch5; }")
        self._reset(page)

    def test_a_failed_login_fetches_a_new_captcha(self, browser_page):
        """验证码一次性：任何失败都要换图，否则第二次提交必定「已过期」。"""
        page, _ = browser_page
        page.evaluate(
            """() => { window.__realFetch6 = window.fetch; window.__capN = 0;
                window.fetch = async (u, o) => {
                    if (String(u).includes('/api/auth/captcha')) {
                        window.__capN++;
                        return new Response(JSON.stringify({status:'success', data:{
                            captcha_id:String(window.__capN).padStart(32, '0'),
                            image:'data:image/png;base64,CCCC', expires_in:120}}),
                            {status:200, headers:{'Content-Type':'application/json'}});
                    }
                    if (String(u).includes('/api/auth/login')) {
                        return new Response(JSON.stringify({status:'error', message:'验证码错误或已过期'}),
                            {status:400, headers:{'Content-Type':'application/json'}});
                    }
                    return window.__realFetch6(u, o);
                };
                afAuthEnabled = true; afAuthKnown = true; afCaptchaEnabled = true;
                afUser = null; afRenderUser(); afShowLoginGate();
                document.getElementById('afGateUser').value = 'probe';
                document.getElementById('afGatePass').value = 'pw-123456'; }"""
        )
        page.wait_for_function("() => window.__capN >= 1", timeout=5000)
        first = page.evaluate("() => afCaptchaId")
        page.evaluate("() => { document.getElementById('afGateCaptcha').value = 'ZZZZ'; }")
        page.evaluate("() => afGateSubmit()")
        page.wait_for_function(
            "(old) => afCaptchaId !== old && afCaptchaId !== ''", arg=first, timeout=5000
        )
        assert "验证码错误或已过期" in page.evaluate(
            "() => document.getElementById('afGateMsg').textContent"
        ), "服务端的验证码原因没有显示给用户"
        assert page.evaluate("() => window.__capN") >= 2, "失败后没有换一张新图"
        page.evaluate("() => { window.fetch = window.__realFetch6; }")
        self._reset(page)

    def test_forgot_password_is_an_in_page_panel_not_a_dead_link(self, browser_page):
        """「忘记密码?」必须通向真实的两个出口，且不被模态层盖住。"""
        page, _ = browser_page
        page.evaluate(
            """() => { afAuthEnabled = true; afAuthKnown = true; afCaptchaEnabled = false;
                afUser = null; afRenderUser(); afShowLoginGate(); }"""
        )
        page.click("#afGateForgot")
        page.wait_for_timeout(150)
        assert page.evaluate("() => document.getElementById('afGateForm').hidden") is True
        assert page.evaluate("() => document.getElementById('afGateForgotPanel').hidden") is False
        panel = page.evaluate(
            "() => document.getElementById('afGateForgotPanel').innerText"
        )
        assert "修改口令" in panel and "重置" in panel, f"忘记密码面板没写清出口：{panel!r}"
        page.evaluate("() => afGateForgotBack()")
        page.wait_for_timeout(100)
        assert page.evaluate("() => document.getElementById('afGateForm').hidden") is False
        assert page.evaluate("() => document.getElementById('afGateForgotPanel').hidden") is True
        self._reset(page)

    def test_remembered_username_is_prefilled_and_password_never_persisted(self, browser_page):
        page, _ = browser_page
        page.evaluate(
            """() => { localStorage.setItem('af-last-user', 'alice');
                localStorage.removeItem('af-saved-login');
                afAuthEnabled = true; afAuthKnown = true; afShowLoginGate();
                document.getElementById('afGatePass').value = 'typed-secret'; }"""
        )
        page.wait_for_timeout(100)
        assert page.evaluate("() => document.getElementById('afGateUser').value") == "alice"
        assert page.evaluate("() => document.getElementById('afGateRemember').checked") is True
        assert page.evaluate("() => document.activeElement.id") == "afGatePass", (
            "记住用户名时焦点应落在口令框"
        )
        page.evaluate("() => afHideLoginGate()")
        assert page.evaluate("() => document.getElementById('afGatePass').value") == "", (
            "关闭登录页后口令仍留在输入框里"
        )
        stored = page.evaluate(
            "() => Object.keys(localStorage).filter(k => /pass|pwd|口令/i.test(k))"
        )
        assert stored == [], f"localStorage 里出现了口令相关键：{stored}"
        page.evaluate("() => localStorage.removeItem('af-last-user')")
        self._reset(page)

    def test_remember_password_stores_only_ciphertext_and_refills_the_form(self, browser_page):
        """第 148 轮：复选框改成「记住密码」，勾了就要真的把账号口令填回来。

        同时守住安全口径：localStorage 里只有 AES-GCM 密文（原文里搜不到口令），
        密钥在 IndexedDB 里且 ``extractable === false``；取消勾选要连密文一起清掉。
        """
        import base64

        page, _ = browser_page
        page.evaluate(
            """() => {
                localStorage.removeItem('af-saved-login'); localStorage.removeItem('af-last-user');
                window.__realFetch7 = window.fetch;
                window.__realAfter7 = window.afAfterLogin;
                window.afAfterLogin = () => {};
                window.fetch = async (u, o) => {
                    if (String(u).includes('/api/auth/login')) {
                        return new Response(JSON.stringify({status:'success', data:{
                            access_token:'tok7',
                            user:{username:'probe', nickname:'探针', is_admin:false}}}),
                            {status:200, headers:{'Content-Type':'application/json'}});
                    }
                    return window.__realFetch7(u, o);
                };
                afAuthEnabled = true; afAuthKnown = true; afCaptchaEnabled = false;
                afUser = null; afRenderUser(); afShowLoginGate();
                document.getElementById('afGateUser').value = 'probe';
                document.getElementById('afGatePass').value = 'vault-secret-7';
            }"""
        )
        label = page.evaluate("() => document.getElementById('afGateRemember').parentElement.innerText")
        assert "记住密码" in label, f"复选框文案不是「记住密码」：{label!r}"
        page.check("#afGateRemember")
        page.click("#afGateGo")
        page.wait_for_function(
            "() => !document.getElementById('afLoginGate').classList.contains('show')",
            timeout=5000,
        )
        page.wait_for_function(
            "() => { const v = localStorage.getItem('af-saved-login'); return !!v && v.length > 20; }",
            timeout=5000,
        )
        raw = page.evaluate("() => localStorage.getItem('af-saved-login')")
        assert "vault-secret-7" not in raw, "密文里能直接搜到口令原文"
        decoded = base64.b64decode(raw, validate=False)
        assert b"vault-secret-7" not in decoded, "base64 解开就是明文口令，等于没加密"
        info = page.evaluate(
            """async () => {
                const db = await new Promise((res, rej) => {
                    const r = indexedDB.open('af-vault', 1);
                    r.onsuccess = () => res(r.result); r.onerror = () => rej(r.error);
                });
                const rec = await new Promise((res, rej) => {
                    const q = db.transaction('keys', 'readonly').objectStore('keys').get('login');
                    q.onsuccess = () => res(q.result); q.onerror = () => rej(q.error);
                });
                const k = rec && rec.key;
                return {type: k && k.constructor.name, extractable: k && k.extractable,
                        algo: k && k.algorithm && k.algorithm.name};
            }"""
        )
        assert info["type"] == "CryptoKey", f"IndexedDB 里没有 CryptoKey：{info}"
        assert info["extractable"] is False, f"密钥可导出，等于把钥匙和锁放在一起：{info}"
        assert info["algo"] == "AES-GCM", f"算法不是 AES-GCM：{info}"

        # 再次打开登录页（等同退出后回来）：账号口令回填、勾选保持
        page.evaluate("() => afShowLoginGate('已退出登录', 'info')")
        page.wait_for_function(
            "() => document.getElementById('afGatePass').value === 'vault-secret-7'",
            timeout=5000,
        )
        assert page.evaluate("() => document.getElementById('afGateUser').value") == "probe"
        assert page.evaluate("() => document.getElementById('afGateRemember').checked") is True
        assert page.evaluate("() => document.activeElement.id") == "afGatePass", (
            "口令回填后焦点应落在口令框，用户只需要点登录"
        )

        # 取消勾选 = 不再记住：change 立刻清掉
        page.uncheck("#afGateRemember")
        page.wait_for_timeout(100)
        assert page.evaluate("() => localStorage.getItem('af-saved-login')") in (None, ""), (
            "取消「记住密码」后密文还留着"
        )

        # 另一条清除路径：取消勾选后**直接登录**（没有 change 事件），
        # 登录成功也必须把旧密文清掉——否则「不记住」只是这一次没写。
        page.evaluate("() => afSaveLogin('probe', 'vault-secret-7')")
        page.wait_for_function("() => !!localStorage.getItem('af-saved-login')", timeout=5000)
        page.evaluate("() => { document.getElementById('afGateRemember').checked = false; }")
        page.fill("#afGateUser", "probe")
        page.fill("#afGatePass", "vault-secret-7")
        page.click("#afGateGo")
        page.wait_for_function(
            "() => !document.getElementById('afLoginGate').classList.contains('show')",
            timeout=5000,
        )
        page.wait_for_function("() => !localStorage.getItem('af-saved-login')", timeout=5000)

        page.evaluate(
            """() => { window.fetch = window.__realFetch7;
                window.afAfterLogin = window.__realAfter7;
                localStorage.removeItem('af-token'); localStorage.removeItem('af-last-user');
                localStorage.removeItem('af-saved-login'); }"""
        )
        self._reset(page)

    def test_a_successful_login_stores_the_token_and_hides_the_page(self, browser_page):
        page, _ = browser_page
        page.evaluate(
            """() => {
                window.__realFetch3 = window.fetch;
                window.__realAfterLogin = window.afAfterLogin;
                window.__afterLoginCalls = 0;
                window.afAfterLogin = () => { window.__afterLoginCalls++; };
                window.fetch = async (u, o) => {
                    if (String(u).includes('/api/auth/login')) {
                        return new Response(JSON.stringify({status:'success', data:{
                            access_token:'probe-token',
                            user:{username:'probe', nickname:'探针', is_admin:false}}}),
                            {status:200, headers:{'Content-Type':'application/json'}});
                    }
                    return window.__realFetch3(u, o);
                };
                localStorage.removeItem('af-token'); localStorage.removeItem('af-last-user');
                afAuthEnabled = true; afAuthKnown = true; afUser = null; afRenderUser();
                afShowLoginGate();
                document.getElementById('afGateUser').value = 'probe';
                document.getElementById('afGatePass').value = 'pw-123456';
                document.getElementById('afGateRemember').checked = true;
            }"""
        )
        page.click("#afGateGo")
        page.wait_for_function(
            "() => !document.getElementById('afLoginGate').classList.contains('show')",
            timeout=5000,
        )
        assert page.evaluate("() => localStorage.getItem('af-token')") == "probe-token"
        assert page.evaluate("() => localStorage.getItem('af-last-user')") == "probe"
        assert page.evaluate("() => afUser && afUser.username") == "probe"
        assert page.evaluate("() => document.getElementById('afUserName').textContent") == "探针"
        assert page.evaluate("() => window.__afterLoginCalls") == 1, (
            "登录成功后没有重取被 401 掉的那一页"
        )
        page.evaluate(
            """() => { window.fetch = window.__realFetch3;
                window.afAfterLogin = window.__realAfterLogin;
                localStorage.removeItem('af-token'); localStorage.removeItem('af-last-user'); }"""
        )
        self._reset(page)

    def test_logout_returns_to_the_login_page_and_keeps_the_app(self, browser_page):
        page, _ = browser_page
        before = page.evaluate("() => document.querySelectorAll('#content .page').length")
        page.evaluate(
            """() => { window.__realConfirm = window.confirmAsync;
                window.confirmAsync = async () => true;
                afAuthEnabled = true; afAuthKnown = true;
                afUser = {username:'probe', nickname:'探针', is_admin:false};
                afSetToken('probe-token'); afRenderUser(); }"""
        )
        page.evaluate("() => afLogout()")
        page.wait_for_timeout(300)
        assert page.evaluate(
            "() => document.getElementById('afLoginGate').classList.contains('show')"
        ), "退出登录没有回到登录页"
        assert page.evaluate("() => localStorage.getItem('af-token')") in (None, ""), "退出后 Token 没清"
        assert "已退出登录" in page.evaluate(
            "() => document.getElementById('afGateMsg').textContent"
        ), "登录页没有说明为什么退回来了"
        assert page.evaluate(
            "() => document.getElementById('afGateMsg').classList.contains('info')"
        ), "主动退出被当成错误显示（红字），用户会以为出了问题"
        assert page.evaluate(
            "() => document.querySelectorAll('#content .page').length"
        ) == before, "退出登录把应用页面拆掉了"
        page.evaluate("() => { window.confirmAsync = window.__realConfirm; }")
        self._reset(page)

    # ---------- 第 146 轮：尺寸、配色、立体感、口令提示 ----------

    def test_the_login_page_geometry_is_measured_not_guessed(self, browser_page):
        """用户两次要求「更大、更紧凑」，验收必须量出来而不是看感觉。

        第 218 轮：表单卡的读数改为参考站真界面实测值（500 宽 / 圆角 20 /
        输入与按钮 40 高），插画仍用自家 SVG（用户点名「图案还用原来的」），
        1366×768 下插画实宽由 flex 剩余空间决定，实测 729。
        """
        page, _ = browser_page
        orig_vp = page.viewport_size
        page.set_viewport_size({"width": 1366, "height": 768})
        try:
            page.evaluate(
                """() => { afAuthEnabled = true; afAuthKnown = true; afUser = null;
                    afRenderUser(); afShowLoginGate(); }"""
            )
            page.wait_for_timeout(250)
            m = page.evaluate(
                """() => {
                    const box = el => { const r = el.getBoundingClientRect();
                        return {w: r.width, h: r.height, l: r.left, r: r.right}; };
                    const art = box(document.querySelector('.af-gate-art'));
                    const card = box(document.getElementById('afGateForm'));
                    return {
                        art, card,
                        user: box(document.getElementById('afGateUser')),
                        go: box(document.getElementById('afGateGo')),
                        scrollH: document.documentElement.scrollHeight,
                        innerH: window.innerHeight,
                    };
                }"""
            )
            assert m["card"]["w"] == 500, f"卡片宽度不是参考站的 500：{m['card']}"
            assert m["user"]["h"] == 40, f"输入框高度不是参考站的 40：{m['user']}"
            assert m["go"]["h"] == 40, f"登录按钮高度不是参考站的 40：{m['go']}"
            # 第 546 轮：Chrome/Edge 渲染尺寸不一致，改用具固有比例的确定尺寸；上限按 Edge 的观感收到 660。
            assert m["art"]["w"] >= 600, f"插画没有铺开（≥600）：{m['art']}"
            assert m["art"]["r"] <= m["card"]["l"], "插画与卡片重叠了"
            assert m["scrollH"] <= m["innerH"] + 1, (
                f"登录页在 1366×768 出现滚动：{m['scrollH']} > {m['innerH']}"
            )
        finally:
            self._reset(page)
            page.set_viewport_size(orig_vp or {"width": 1280, "height": 720})

    def test_the_login_page_uses_the_reference_palette(self, browser_page):
        """四个关键色取自**参考站真界面**（第 218 轮重新取样）：

        按钮 #1b88ff、标题 #1d1d1d、输入框描边 #dcdfe6、
        卡片不再有描边——用阴影 rgba(93,105,144,.16) 托起来（参考站实测）。
        """
        page, _ = browser_page
        page.evaluate(
            """() => { afAuthEnabled = true; afAuthKnown = true; afUser = null;
                afRenderUser(); afShowLoginGate(); }"""
        )
        page.wait_for_timeout(200)
        # 登录页会把焦点放进用户名框，聚焦态描边是另一条规则（#1b88ff）
        # 前一个用例可能把指针留在按钮上（:hover 是另一条规则 #4da2ff）；
        # 聚焦态描边也是另一条规则（#1b88ff）—— 两样都要先退掉再量。
        page.mouse.move(1, 1)
        page.evaluate("() => document.activeElement && document.activeElement.blur()")
        page.wait_for_timeout(250)  # border-color 有 .15s 过渡，等它回落到常态
        got = page.evaluate(
            """() => { const cs = (sel, prop) =>
                    getComputedStyle(document.querySelector(sel))[prop];
                return {go: cs('#afGateGo', 'backgroundColor'),
                        title: cs('#afGateTitle', 'color'),
                        input: cs('#afGateUser', 'borderTopColor'),
                        card: cs('#afGateForm', 'boxShadow')}; }"""
        )
        assert got["go"] == "rgb(27, 136, 255)", f"登录按钮不是参考站的蓝：{got['go']}"
        assert got["title"] == "rgb(29, 29, 29)", f"标题不是参考站的近黑：{got['title']}"
        assert got["input"] == "rgb(220, 223, 230)", f"输入框描边色变了：{got['input']}"
        assert "rgba(93, 105, 144, 0.16)" in got["card"], (
            f"卡片阴影不是参考站的 rgba(93,105,144,.16)：{got['card']}"
        )
        self._reset(page)

    def test_the_art_keeps_its_depth_layers(self, browser_page):
        """「增加一些立体感」落成了可核对的结构：投影滤镜、挤出层、高光、球面渐变。

        第 387 轮：用户要求「按钮不要阴影，增加立体感比如增加侧面」——按钮不再挂投影，
        改为挤出层 + 右下转折线；其余三块仍带投影。
        """
        page, _ = browser_page
        page.evaluate(
            """() => { afAuthEnabled = true; afAuthKnown = true; afUser = null;
                afRenderUser(); afShowLoginGate(); }"""
        )
        page.wait_for_timeout(200)
        got = page.evaluate(
            """() => { const art = document.querySelector('.af-gate-art');
                return {
                    dropShadow: !!art.querySelector('#afArtDrop feDropShadow'),
                    lifted: !!art.querySelector('#afArtLift feDropShadow'),
                    dropUsers: art.querySelectorAll('[filter="url(#afArtDrop)"]').length,
                    cubeShadow: !!art.querySelector('.af-art-cube ellipse, '
                        + '.af-art-cube [filter="url(#afArtDrop)"]'),
                    cubeBack: !!art.querySelector('rect[fill="#8dc0f7"]'),
                    cubeMid: !!art.querySelector('rect[fill="#2f7ff0"]'),
                    ball: !!art.querySelector('circle[fill="url(#afArtBall)"]'),
                    glass: !!art.querySelector('rect[fill="url(#afArtGlass)"]'),
                }; }"""
        )
        assert got["dropShadow"] and got["lifted"], f"插画缺少投影滤镜：{got}"
        assert got["dropUsers"] == 1, f"只允许底板带投影（其余靠侧面）：{got}"
        assert got["cubeShadow"] is False, f"按钮不该挂投影（用户要求靠侧面读立体）：{got}"
        assert got["cubeBack"] and got["cubeMid"], f"立方体没有挤出层：{got}"
        assert got["ball"] and got["glass"], f"球面/玻璃材质丢了：{got}"
        self._reset(page)

    def test_the_picture_avatar_and_lines_are_lifted_too(self, browser_page):
        """用户点名「头像、图片、线条」这些片段也要有立体感。

        整块板的厚度不够：板子里的图示卡、圆形头像、折线若是平涂，
        看上去仍像贴纸。这里量的是**片段自己的厚度**：缩略图、头像、
        紫面板各有一层沿 (-3,3) 的薄后缘（同向、很薄），
        头像改用球面渐变，折线有下方阴影与内侧光晕，表格线有刻痕。
        """
        page, _ = browser_page
        page.evaluate(
            """() => { afAuthEnabled = true; afAuthKnown = true; afUser = null;
                afRenderUser(); afShowLoginGate(); }"""
        )
        page.wait_for_timeout(200)
        got = page.evaluate(
            """() => {
                const pos = el => el.tagName === 'circle'
                    ? [+el.getAttribute('cx'), +el.getAttribute('cy')]
                    : [+el.getAttribute('x'), +el.getAttribute('y')];
                const delta = (back, face) => {
                    const a = pos(back), b = pos(face);
                    return [a[0] - b[0], a[1] - b[1]];
                };
                const photo = document.querySelector('.af-art-photo');
                const avatar = document.querySelector('.af-art-avatar');
                const chart = document.querySelector('.af-art-slab[data-role=chart]');
                return {
                    photo: delta(document.querySelector('.af-art-photo-back'), photo),
                    photoFilter: getComputedStyle(photo).filter,
                    ridge: !!document.querySelector('.af-art-photo-ridge-shadow'),
                    halo: !!document.querySelector('.af-art-photo-sun-halo'),
                    avatar: delta(document.querySelector('.af-art-avatar-back'), avatar),
                    avatarFill: getComputedStyle(avatar).fill,
                    avatarShadow: !!document.querySelector('.af-art-avatar-shadow'),
                    panel: delta(document.querySelector('.af-art-panel-back'),
                                 document.querySelector('.af-art-panel')),
                    strokes: [...chart.querySelectorAll('path[fill=none]')].length,
                    chartShadow: !!chart.querySelector('.af-art-line-shadow'),
                    chartGlow: !!chart.querySelector('.af-art-line-glow'),
                    gridShadow: !!chart.querySelector('.af-art-grid-shadow'),
                };
            }"""
        )
        assert got["photo"] == [-3, 3], f"缩略图没有厚度层：{got['photo']}"
        assert "none" in got["photoFilter"], f"缩略图不该再有投影：{got['photoFilter']}"
        assert got["ridge"] and got["halo"], f"图片里的山脊/日晕还是平涂：{got}"
        assert got["avatar"] == [-2, 2], f"头像没有硬币状的厚度：{got['avatar']}"
        assert "afArtAvatar" in got["avatarFill"], f"头像仍是单色平涂：{got['avatarFill']}"
        assert got["avatarShadow"], "人像剪影没有落影，头像仍贴在卡面上"
        assert got["panel"] == [-3, 3], f"紫面板没有厚度层：{got['panel']}"
        assert got["strokes"] == 4, f"折线缺少光晕或落影：{got['strokes']}"
        assert got["chartShadow"] and got["chartGlow"], (
            f"折线没有下方落影或内侧光晕：{got}"
        )
        assert got["gridShadow"], "表格线没有刻痕，仍是平贴的一条线"
        self._reset(page)

    def test_every_pattern_on_the_picture_is_raised_or_recessed(self, browser_page):
        """第 148 轮：用户要求「立体感分为凹陷或者凸起，阴影，上面的所有图案线条都要有」。

        判据不是「有几个滤镜」，而是**板面里的每个图案都被归了类**：
        凸起（``data-depth="raised"``）必须真的挂上落影；凹陷（``.af-art-groove``）
        必须是上暗下亮的一对刻痕线；剩下的只允许是后缘、板面、镜面高光、
        落影、光晕、光环这些「不是图案本身」的层。任何一件图示元素既没凸起
        也没被刻进去，就算失败——那就是用户说的「还贴着」。
        """
        page, _ = browser_page
        page.evaluate(
            """() => { afAuthEnabled = true; afAuthKnown = true; afUser = null;
                afRenderUser(); afShowLoginGate(); }"""
        )
        page.wait_for_timeout(200)
        got = page.evaluate(
            """() => {
                const art = document.querySelector('.af-gate-art');
                const raised = [...art.querySelectorAll('.af-art-slab [data-depth=raised]')];
                const grooves = [...art.querySelectorAll(
                    '.af-art-slab .af-art-groove[data-depth=recessed]')];
                const unclassified = [...art.querySelectorAll(
                    '.af-art-slab rect, .af-art-slab circle, .af-art-slab path, .af-art-slab text')]
                    .filter(el => !el.closest('.af-art-groove')
                        && !el.classList.contains('af-art-back')
                        && !el.classList.contains('af-art-face')
                        && !el.dataset.depth)
                    .map(el => el.tagName + '.' + (el.getAttribute('class') || ''));
                return {
                    raised: raised.length,
                    lifted: raised.filter(el =>
                        /afArt(Raise|RaiseTiny|Lift|Inner|Drop)/.test(getComputedStyle(el).filter)).length,
                    grooves: grooves.length,
                    pairs: grooves.map(g => [g.querySelectorAll('.af-art-groove-dark').length,
                                             g.querySelectorAll('.af-art-groove-light').length]),
                    raiseFilter: !!art.querySelector('#afArtRaise feDropShadow'),
                    tinyFilter: !!art.querySelector('#afArtRaiseTiny feDropShadow'),
                    unclassified,
                    cubeText: [...art.querySelectorAll('.af-art-cube text')]
                        .map(t => t.dataset.depth),
                    glassBars: [...art.querySelectorAll('[data-role=glass] rect')]
                        .filter(r => +r.getAttribute('height') <= 16)
                        .map(r => r.dataset.depth),
                };
            }"""
        )
        assert got["raiseFilter"] and got["tinyFilter"], f"凸起用的落影滤镜没定义：{got}"
        assert got["raised"] >= 18, f"凸起的图案太少，板面仍大部分是平贴：{got['raised']}"
        assert got["lifted"] == got["raised"], (
            f"有 {got['raised'] - got['lifted']} 个标成凸起的图案没挂落影——它其实还是平的"
        )
        # 第 222 轮：照参考站删掉了远景虚焦面板（它自己带一组刻痕），
        # 现在剩图表卡方格 / 毛玻璃分割线 / 立方体内框三组。
        assert got["grooves"] >= 3, f"凹陷刻痕的组数太少：{got['grooves']}"
        assert all(d >= 1 and d == l for d, l in got["pairs"]), (
            f"凹陷必须是上暗下亮的一对线，这里有组不成对：{got['pairs']}"
        )
        assert got["unclassified"] == [], (
            f"这些图案既没凸起也没被刻进板面：{got['unclassified']}"
        )
        assert got["cubeText"] and all(d == "raised" for d in got["cubeText"]), (
            f"立方体上的 AI/HUB 字还是平贴：{got['cubeText']}"
        )
        assert got["glassBars"] and all(d == "raised" for d in got["glassBars"]), (
            f"玻璃卡里的条目还是平贴：{got['glassBars']}"
        )
        self._reset(page)

    # 参照图 1920×914 上的取样点与读数（左列渐变 / 右列起伏 / 中部空隙 /
    # 右下角亮带）。取样脚本与并排对比图在私有记录里；这里只锁读数。
    _BG_REF = [
        ((0.02, 0.03), (252, 253, 255)),
        ((0.02, 0.30), (237, 247, 255)),
        ((0.02, 0.45), (218, 237, 255)),
        ((0.02, 0.58), (204, 228, 255)),
        ((0.02, 0.66), (196, 223, 255)),
        ((0.02, 0.72), (190, 218, 255)),
        ((0.02, 0.80), (226, 241, 255)),
        ((0.02, 0.93), (236, 246, 255)),
        ((0.98, 0.03), (243, 249, 254)),
        ((0.98, 0.12), (233, 243, 255)),
        ((0.98, 0.20), (222, 235, 255)),
        ((0.98, 0.33), (229, 240, 255)),
        ((0.98, 0.45), (204, 222, 255)),
        ((0.98, 0.58), (215, 231, 255)),
        ((0.98, 0.72), (229, 241, 254)),
        ((0.98, 0.88), (244, 250, 255)),
        ((0.57, 0.45), (244, 250, 254)),
        ((0.57, 0.65), (234, 246, 253)),
        ((0.61, 0.55), (238, 247, 253)),
        ((0.55, 0.80), (223, 239, 252)),
        ((0.58, 0.72), (226, 242, 252)),
        ((0.60, 0.94), (228, 241, 252)),
        ((0.66, 0.86), (221, 237, 252)),
        ((0.72, 0.85), (224, 239, 252)),
        ((0.78, 0.86), (228, 242, 253)),
        ((0.86, 0.84), (231, 243, 254)),
        ((0.93, 0.80), (233, 244, 254)),
        ((0.94, 0.70), (224, 238, 254)),
        ((0.80, 0.93), (240, 248, 254)),
    ]

    def test_the_login_background_reproduces_the_reference_wash(self, browser_page):
        """用户说「颜色和背景和参考图一样」「还有背景，抄的一样」。

        背景不是一句「浅蓝渐变」就算对：左缘竖向的四段色阶、右缘 -13° 绸带
        的起伏、右下角的日光亮带，都要落到可量的读数上。这里在 1920×914
        截屏，按参照图 29 个取样点比 RGB，单通道最大差 ≤ 12、各点平均差 ≤ 4。
        读数来源是参照图本身（1920×914），不是凭感觉调出来的。
        """
        page, _ = browser_page
        Image = pytest.importorskip("PIL.Image", reason="未安装 Pillow")
        orig_vp = page.viewport_size
        page.set_viewport_size({"width": 1920, "height": 914})
        try:
            page.evaluate(
                """() => { afAuthEnabled = true; afAuthKnown = true; afUser = null;
                    afRenderUser(); afShowLoginGate(); }"""
            )
            page.wait_for_timeout(400)  # 登录页淡入动画结束
            # 第 218 轮：卡片加宽到参考站的 500 后，个别取样点会被白卡盖住
            # （它们取的是背景色）。按元素矩形跳过被盖住的点，稍后限制跳过数量。
            boxes = page.evaluate(
                """() => { const r = el => { const b = el.getBoundingClientRect();
                        return {l: b.left, t: b.top, r: b.right, b: b.bottom}; };
                    return [r(document.getElementById('afGateForm')),
                            r(document.querySelector('.af-gate-art'))]; }"""
            )
            shot = page.screenshot()
        finally:
            self._reset(page)
            page.set_viewport_size(orig_vp or {"width": 1280, "height": 720})
        im = Image.open(io.BytesIO(shot)).convert("RGB")
        assert im.size == (1920, 914), f"截图尺寸不是 1920×914：{im.size}"
        w, h = im.size
        rows = []
        skipped = 0
        for (fx, fy), ref in self._BG_REF:
            px, py = int(fx * (w - 1)), int(fy * (h - 1))
            if any(b["l"] - 2 <= px <= b["r"] + 2 and b["t"] - 2 <= py <= b["b"] + 2
                   for b in boxes):
                skipped += 1
                continue
            got = im.getpixel((px, py))
            worst = max(abs(got[i] - ref[i]) for i in range(3))
            mean = sum(abs(got[i] - ref[i]) for i in range(3)) / 3
            rows.append((worst, mean, (fx, fy), got, ref))
        assert skipped <= 4, (
            f"有 {skipped} 个背景取样点被卡片/插画压住——布局已经吃掉大片背景，"
            "这时该改的是几何用例，不是把取样点删掉"
        )
        worst = max(r[0] for r in rows)
        mean = sum(r[1] for r in rows) / len(rows)
        detail = "；".join(
            f"({fx:.2f},{fy:.2f}) 实测#{g[0]:02x}{g[1]:02x}{g[2]:02x}"
            f" 参照#{r[0]:02x}{r[1]:02x}{r[2]:02x} 差{m:.1f}"
            for _, m, (fx, fy), g, r in sorted(rows, key=lambda x: -x[1])[:5]
        )
        assert worst <= 12, f"背景某点偏离参照图超过 12：最大差 {worst}；{detail}"
        assert mean <= 4, f"背景整体偏离参照图超过 4：平均差 {mean:.2f}；{detail}"

    def test_the_login_page_does_not_leak_password_setup_hints(self, browser_page):
        """用户点名要去掉「首次部署：管理员口令在服务端首次启动日志中打印一次」。

        登录页普通用户不该看到部署方才会用的口令来源；状态未知时仍需
        说明 AF_AUTH_ENABLED（那是用户自己能确认的东西）。
        """
        page, _ = browser_page
        page.evaluate(
            """() => { afAuthEnabled = true; afAuthKnown = true; afUser = null;
                afRenderUser(); afShowLoginGate(); }"""
        )
        page.wait_for_timeout(200)
        tip = page.evaluate(
            """() => ({ hidden: document.getElementById('afGateTip').hidden,
                        text: document.getElementById('afGateTip').textContent,
                        gate: document.getElementById('afLoginGate').innerText })"""
        )
        assert tip["hidden"] is True and tip["text"] == "", f"登录态还挂着提示：{tip}"
        for banned in ("首次部署", "首次启动", "打印一次", "AF_ADMIN_PASSWORD"):
            assert banned not in tip["gate"], f"登录页仍出现「{banned}」：{tip['gate'][:160]}"
        self._reset(page)

    def test_login_route_is_a_real_state_when_auth_is_off(self, browser_page):
        page, _ = browser_page
        page.evaluate(
            """() => { afAuthEnabled = false; afAuthKnown = true; afUser = null; afRenderUser();
                location.hash = '#/login'; }"""
        )
        page.wait_for_timeout(250)
        assert page.evaluate(
            "() => document.getElementById('afLoginGate').classList.contains('show')"
        ), "鉴权关闭时 #/login 没有显示登录页状态"
        assert page.evaluate("() => document.getElementById('afGateTitle').textContent") == "无需登录"
        assert page.evaluate("() => document.getElementById('afGateGo').textContent") == "进入系统"
        assert page.evaluate("() => document.getElementById('afGateUserField').hidden") is True
        page.click("#afGateGo")
        page.wait_for_timeout(250)
        assert page.evaluate(
            "() => document.getElementById('afLoginGate').classList.contains('show')"
        ) is False, "「进入系统」没有关闭登录页"
        assert page.evaluate("() => location.hash") != "#/login", "进入系统后 URL 仍停在 #/login"
        self._reset(page)

    def test_unknown_auth_status_is_not_reported_as_off(self, browser_page):
        """没问到状态时不能假装「无需登录」：接口离线不等于鉴权关闭。"""
        page, _ = browser_page
        page.evaluate(
            """() => { afAuthEnabled = false; afAuthKnown = false; afUser = null; afRenderUser();
                afShowLoginGate(); }"""
        )
        page.wait_for_timeout(150)
        assert page.evaluate("() => document.getElementById('afGateTitle').textContent") == "无法确认登录状态"
        assert page.evaluate("() => document.getElementById('afGateGo').textContent") == "仍然进入系统"
        assert "AF_AUTH_ENABLED" in page.evaluate(
            "() => document.getElementById('afGateTip').textContent"
        ), "状态未知时没有告诉用户怎么启用/确认鉴权"
        self._reset(page)

    def test_changing_the_url_while_the_login_page_is_up_is_remembered(self, browser_page):
        """登录页盖着时手改地址：不能悄悄在遮罩后面换页，只能记下来。

        否则登录成功后用户会落在「地址栏写着 A、屏幕上是 B」的状态，
        而 A 页的首屏数据在未登录时全是 401——登录后也没有人再去取。
        """
        page, _ = browser_page
        before_id = page.evaluate("() => curPageId")
        before_hash = page.evaluate("() => location.hash")
        page.evaluate(
            """() => { afAuthEnabled = true; afAuthKnown = true; afUser = null;
                afGateWant = ''; afShowLoginGate(); }"""
        )
        page.evaluate("() => { location.hash = '#/kb'; }")
        page.wait_for_timeout(250)
        assert page.evaluate("() => afGateWant") == "kb", "登录页没有记住地址里的目标页"
        assert page.evaluate("() => curPageId") == before_id, (
            "登录页盖着时应用在遮罩后面偷偷切了页"
        )
        page.evaluate("() => { afGateWant = ''; afHideLoginGate(); }")
        page.evaluate("(h) => { if (h) location.hash = h; }", before_hash)
        page.wait_for_timeout(150)
        self._reset(page)


    def test_the_art_is_drawn_in_one_axonometric_frame(self, browser_page):
        """第 147 轮：用户说图案「还没有做完」，并要求「图形边界平行」。

        第 409 轮：用户澄清「回归回去，不是完全 0 度」——倾斜保持参考图的 -3°，
        立体感来自平行四边形侧面（沿 (30,40) 斜切），不做水平错切。
        这里量的是几何本身，不是"有没有滤镜"。
        """
        page, _ = browser_page
        page.evaluate(
            """() => { afAuthEnabled = true; afAuthKnown = true; afUser = null;
                afRenderUser(); afShowLoginGate(); }"""
        )
        page.wait_for_timeout(200)
        got = page.evaluate(
            """() => {
                const angle = el => {
                    const t = el && el.transform.baseVal.consolidate();
                    return t ? Math.round(Math.atan2(t.matrix.b, t.matrix.a) * 180 / Math.PI * 100) / 100 : null;
                };
                const slabs = [...document.querySelectorAll('.af-art-slab')];
                return {
                    roles: slabs.map(g => g.dataset.role).sort(),
                    angles: slabs.map(angle),
                    floorAngle: angle(document.querySelector('.af-art-floor')),
                    offsets: slabs.map(g => {
                        const face = g.querySelector('.af-art-face');
                        return [...g.querySelectorAll('.af-art-back')]
                            .map(r => [+r.getAttribute('x') - +face.getAttribute('x'),
                                       +r.getAttribute('y') - +face.getAttribute('y')])
                            .sort((a, b) => a[0] - b[0]);
                    }),
                    // 第 350 轮：回到老图案后，最远一层是那块远景虚焦面板，
                    // 量它的虚焦滤镜还在不在。
                    farFilter: getComputedStyle(
                        document.querySelector('.af-art-far')).filter,
                    glassFilter: getComputedStyle(
                        document.querySelector('.af-art-slab[data-role=glass] .af-art-face')).filter,
                    floorLines: [...document.querySelectorAll('.af-art-floor path')]
                        .reduce((n, p) => n + (p.getAttribute('d').match(/M/g) || []).length, 0),
                    dust: document.querySelectorAll('.af-art-dust circle').length,
                };
            }"""
        )
        assert got["roles"] == ["chart", "content", "cube", "glass", "panel"], got
        assert set(got["angles"]) == {-3.0}, f"插画各块不在同一角度，边界不平行：{got['angles']}"
        assert got["floorAngle"] == -3.0, f"地面网格没有跟着同一角度：{got['floorAngle']}"
        assert all(o[1][0] < 0 and o[1][1] > 0
                   and o[0][0] == 2 * o[1][0] and o[0][1] == 2 * o[1][1]
                   for o in got["offsets"]), (
            f"各块厚度不沿同一纵深向量：{got['offsets']}"
        )
        assert "afArtHaze" in got["farFilter"], f"远景面板没有虚焦（贴平了）：{got['farFilter']}"
        assert "none" in got["glassFilter"], f"玻璃卡不该再有投影：{got['glassFilter']}"
        assert got["floorLines"] >= 7, f"地面网格没了：{got['floorLines']}"
        assert got["dust"] >= 5, f"纵深微尘没了：{got['dust']}"
        self._reset(page)

    def test_the_art_rests_on_a_soft_back_panel(self, browser_page):
        """第 380 轮：用户要求「还是直接用 200 轮之前那个」——插画回到 R199/R218 原版。

        那版构图：折线图卡后面垫着一整块更大的远景虚焦面板，全图统一 -7° 斜投影。
        这里守的是它的层次关系：面板真的在、真的是 slab（有厚度层）、真的带虚焦、
        真的画在折线卡更下面、比折线卡大一圈。
        """
        page, _ = browser_page
        page.evaluate(
            """() => { afAuthEnabled = true; afAuthKnown = true; afUser = null;
                afRenderUser(); afShowLoginGate(); }"""
        )
        page.wait_for_timeout(200)
        got = page.evaluate(
            """() => {
                const art = document.querySelector('.af-gate-art');
                const far = art.querySelector('[data-role=panel]');
                const chart = art.querySelector('[data-role=chart]');
                if (!far || !chart) return {far: !!far, chart: !!chart};
                const face = far.querySelector('.af-art-face');
                const cface = chart.querySelector('.af-art-face');
                const b = face.getBoundingClientRect(), c = cface.getBoundingClientRect();
                return {
                    far: true, chart: true,
                    rx: +face.getAttribute('rx'),
                    backs: far.querySelectorAll('.af-art-back').length,
                    farFilter: getComputedStyle(far).filter,
                    farBox: {l: b.left, t: b.top, r: b.right, b: b.bottom, w: b.width, h: b.height},
                    chartBox: {l: c.left, t: c.top, r: c.right, b: c.bottom, w: c.width, h: c.height},
                    farFirst: !!(far.compareDocumentPosition(chart) & 4),
                };
            }"""
        )
        assert got["far"] and got["chart"], f"远景面板或图表卡不见了：{got}"
        assert got["rx"] >= 20, f"远景面板圆角不够：{got['rx']}"
        assert got["backs"] == 2, f"远景面板没有两层厚度：{got['backs']}"
        assert "afArtHaze" in got["farFilter"], f"远景面板没有虚焦（贴平了）：{got['farFilter']}"
        b, c = got["farBox"], got["chartBox"]
        assert b["w"] * b["h"] >= c["w"] * c["h"] * 1.25, (
            f"远景面板不比图表卡大一圈：面板{b} 卡{c}"
        )
        assert got["farFirst"], "远景面板画在图表卡之后（层序反了）"
        self._reset(page)

class TestKbListAndDetailViews:
    """第 151 轮：知识库主画面是「列表」，点行进「展开工作台」。

    列表用自己的分页与检索（前端过滤已取回的清单），详情沿用第 149 轮的
    工作台 DOM——不复制第二套上传/文档界面。
    """

    def test_static_two_pane_markup(self):
        src = _read_index()
        for frag in (
            'id="kbListPane"',
            'id="kbDetailPane"',
            'id="kbTree"',
            'id="kbListTb"',
            'onclick="kbOpen(',
            'onclick="kbBackToList()"',
            '<colgroup>',
            'class="tops"',
            'id="kbListPager"',
        ):
            assert frag in src, f"列表/详情两态缺少结构：{frag}"
        # 表尾只走共用 pagerBar（第 76 轮）：本页不自己画「上一页 / 1 2 3」
        assert "pagerBar('kb'" in src, "知识库列表的长出了自己的分页表尾"
        # 「条/页」也必须交给共用的 afSetPageSize —— 自己改 limit 不会记偏好、也不回第一页
        assert "afSetPageSize('kb'" in src, "知识库的每页条数没接到共用助手"
        # 详情态复用同一个工作台：选择器与文档表格仍只有一份
        assert 'id="kbPick"' not in src, "详情头又长出库选择下拉了"
        assert src.count('id="kbTb"') == 1, "#kbTb 被复制成了两份"

    _KB_STUB = """() => {
      const items=[];
      for(let i=1;i<=12;i++){
        items.push({id:i, name:'知识库 '+i, description:'描述 '+i,
          embedding_model_effective:'BAAI/bgem3', doc_count:i, char_count:i*100,
          is_default:i===1, updated_at:'2026-10-0'+(i%9+1)+'T08:0'+ (i%9) +':00'});
      }
      window.api = async (url) => {
        const u=String(url);
        if(u.includes('/api/knowledge-base/bases'))
          return {status:'success', data:{items, total:items.length}};
        if(u.includes('/api/knowledge-base/documents'))
          return {status:'success', data:{items:[], total:0, limit:500, offset:0, has_more:false}};
        if(u.includes('/api/knowledge-base/tasks'))
          return {status:'success', data:{items:[], total:0}};
        return {status:'success', data:{}};
      };
    }"""

    @staticmethod
    def _open_list(page):
        page.evaluate("() => showPage('kb')")
        page.wait_for_function(
            "() => !!document.getElementById('kbListTb')", timeout=15000
        )
        page.evaluate(
            """async () => {
                kbListView={kw:'',filter:'all'};
                // 每页条数是会记住的偏好（localStorage）；module 级共用一个页面，
                // 不清掉就会把上一条用例选的 20 条/页带进来。
                try{localStorage.removeItem('af.page.kb');}catch(e){}
                pagerReset('kb',10);
                kbBackToList();
                await kbLoadBases();
            }"""
        )
        page.wait_for_timeout(150)

    def test_list_is_the_default_view_with_pagination(self, browser_page):
        page, _ = browser_page
        page.evaluate(self._KB_STUB)
        self._open_list(page)
        assert page.evaluate(
            "() => getComputedStyle(document.getElementById('kbDetailPane')).display"
        ) == "none", "进来就落在了详情态"
        assert page.evaluate(
            "() => getComputedStyle(document.getElementById('kbListPane')).display"
        ) != "none"
        assert page.evaluate("() => document.querySelectorAll('#kbListTb tr').length") == 10, (
            "首页应正好 10 行"
        )
        assert page.inner_text("#kbListStat") == "共 12 条"
        assert "知识库 11" not in page.inner_text("#kbListTb"), "首页混进了第二页的数据"
        page.evaluate("() => kbPageGo(1)")
        page.wait_for_timeout(80)
        assert page.evaluate("() => document.querySelectorAll('#kbListTb tr').length") == 2, (
            "第二页应是剩下的 2 行"
        )
        assert "知识库 12" in page.inner_text("#kbListTb")
        # 直接点页码也要按页码算偏移：回第 1 页、再跳第 2 页
        page.evaluate("() => kbPageJump(1)")
        page.wait_for_timeout(80)
        assert page.evaluate("() => document.querySelectorAll('#kbListTb tr').length") == 10, (
            "跳回第 1 页没有生效"
        )
        page.evaluate("() => kbPageJump(2)")
        page.wait_for_timeout(80)
        assert page.evaluate("() => document.querySelectorAll('#kbListTb tr').length") == 2, (
            "点第 2 页还停在第一段"
        )
        # 每页条数换到 20：12 条全部落在第一页，且位置被拉回开头
        page.evaluate("() => kbPageSizeSet(20)")
        page.wait_for_timeout(80)
        assert page.evaluate("() => document.querySelectorAll('#kbListTb tr').length") == 12, (
            "换每页条数后仍按旧页位置切"
        )
        assert "知识库 1" in page.inner_text("#kbListTb")

    def test_tree_and_keyword_filter_the_same_list(self, browser_page):
        page, _ = browser_page
        page.evaluate(self._KB_STUB)
        self._open_list(page)
        page.evaluate("() => kbSetFilter('default')")
        page.wait_for_timeout(80)
        assert page.evaluate("() => document.querySelectorAll('#kbListTb tr').length") == 1, (
            "默认知识库分类没有收窄列表"
        )
        page.evaluate("() => kbSetFilter('custom')")
        page.wait_for_timeout(80)
        assert page.inner_text("#kbListStat") == "共 11 条", "自建分类计数不对"
        page.evaluate("() => kbSetKw('知识库 7')")
        page.wait_for_timeout(80)
        tb = page.inner_text("#kbListTb")
        assert "知识库 7" in tb and "知识库 8" not in tb, "关键词没有过滤"
        page.evaluate("() => kbSetKw('')")
        page.wait_for_timeout(80)
        assert page.evaluate("() => document.querySelectorAll('#kbListTb tr').length") == 10

    def test_row_opens_detail_and_back_returns(self, browser_page):
        page, _ = browser_page
        page.evaluate(self._KB_STUB)
        self._open_list(page)
        page.evaluate("async () => { await kbOpen(3); }")
        page.wait_for_timeout(250)
        assert page.evaluate(
            "() => getComputedStyle(document.getElementById('kbDetailPane')).display"
        ) != "none", "点行没有进入详情"
        assert page.evaluate(
            "() => getComputedStyle(document.getElementById('kbListPane')).display"
        ) == "none", "详情打开后列表还占着位置"
        # 第 169 轮：库名从「详情头」搬到**左栏顶部**（照截图 16/20），右栏直接从页签开始。
        assert page.inner_text("#kbTreeTitle") == "知识库 3"
        assert page.evaluate("() => kbCurrent") == 3, "详情没有对准被点开的库"
        page.evaluate("() => kbBackToList()")
        page.wait_for_timeout(120)
        assert page.evaluate(
            "() => getComputedStyle(document.getElementById('kbListPane')).display"
        ) != "none", "返回列表没有生效"

    def test_list_failure_is_not_empty_state(self, browser_page):
        page, _ = browser_page
        page.evaluate(
            """() => {
                window.api = async () => { throw new Error('base down'); };
                kbListView={kw:'',filter:'all'};
                pagerReset('kb',10);
                kbPane='list';
            }"""
        )
        page.evaluate("async () => { await kbLoadBases(); }")
        page.wait_for_timeout(120)
        tb = page.inner_text("#kbListTb")
        assert "加载失败" in tb, f"清单加载失败却说成空：{tb!r}"
        assert "还没有知识库" not in tb, "把「没取到」讲成了「没有数据」"


# ============ 第 154 轮：三页区块结构对齐 RAG实战 / 参照图 ============

_KB_PAGE_BLOCK = re.compile(r"registerPage\('kb',`(.*?)`,async function", re.S)


def _kb_block(src: str) -> str:
    m = _KB_PAGE_BLOCK.search(src)
    assert m, "找不到知识库页的模板字符串"
    return m.group(1)


class TestKbDetailTabsInBrowser:
    """真实浏览器里点一遍 Tab —— 静态断言看不出「五个面板同时亮着」这类问题。"""

    def test_switching_tabs_shows_exactly_one_pane(self, browser_page):
        page, _ = browser_page
        page.evaluate("() => { kbRenderTabs(); kbSetTab('docs'); }")
        labels = page.evaluate(
            "() => Array.from(document.querySelectorAll('#kbTabs button')).map(b => b.textContent.trim())"
        )
        # 第 165 轮：五栏与顺序照 RAG实战 kb.html（文档管理 / 召回测试 / 索引问题 / RAG 问答 / 任务队列）
        assert labels == ["文档管理", "召回测试", "索引问题", "RAG 问答", "任务队列"], labels
        for key, pane in (
            ("docs", "kbTabDocs"),
            ("recall", "kbTabRecall"),
            ("index", "kbTabIndex"),
            ("qa", "kbTabQa"),
            ("tasks", "kbTabTasks"),
        ):
            page.evaluate(f"() => kbSetTab('{key}')")
            page.wait_for_timeout(80)
            active = page.evaluate(
                "() => Array.from(document.querySelectorAll('#kbDetailPane .subpane.active')).map(x => x.id)"
            )
            assert active == [pane], f"切到 {key} 后可见面板是 {active}"
            assert page.evaluate("() => kbTab") == key, "kbTab 没有跟上点击"

    def test_recall_tab_injects_the_shared_panel_without_id_collision(self, browser_page):
        page, _ = browser_page
        page.evaluate("() => { kbRenderTabs(); kbSetTab('recall'); }")
        page.wait_for_timeout(150)
        assert page.evaluate("() => document.querySelectorAll('#kbRecallHost .card').length") == 3, (
            "召回测试栏没有注入共享面板"
        )
        assert page.evaluate("() => !!document.getElementById('kbrQuery')"), "注入的面板没有按前缀生成 id"
        assert page.evaluate("() => document.querySelectorAll('#kbrQuery').length") == 1
        assert page.evaluate("() => document.querySelectorAll('#ksQuery').length") == 1, (
            "两处面板撞了 id —— 其中一处会被另一处取到"
        )


class TestChatHeadFollowsCurrentConversation:
    """问答顶栏 = 当前会话的名字，「清空」只在真有内容时出现（第 154 轮）。

    参考 RAG实战 index.html:256-264：``h1#kb-title`` 显示会话标题（无会话时是「RAG 问答」），
    「清空消息」按钮由 ``setClearBtnVisible()`` 控制 —— 空对话上摆一个红色清空按钮
    是纯粹的危险按钮。本仓此前顶栏写死「智能对话」，切到任何会话都不变。
    """

    def test_title_is_derived_not_stored_twice(self):
        src = _code_only(_read_index())
        assert 'id="chatHeadTitle"' in src, "顶栏标题没有可写的宿主"
        assert src.count("function chatHeadSync(") == 1, "顶栏同步有第二份实现"
        m = re.search(r"function chatHeadSync\(\)\{(.*?)\n\}", src, re.S)
        assert m, "找不到 chatHeadSync"
        body = m.group(1)
        assert "convCache" in body and "curConvId" in body, (
            "标题没有从会话清单派生 —— 另存一份 title 迟早与清单对不上"
        )
        assert "let chatHeadTitle=" not in src, "顶栏标题又存了一份独立变量（同一语义的第二处来源）"
        assert "clearChat" in body and "style.display" in body, "「清空」的显隐没有跟着消息数走"
        assert "chatHeadSync();" in src, "没有调用点"
        m2 = re.search(r"function chatSetMode\(hasMessages\)\{(.*?)\n\}", src, re.S)
        assert m2 and "chatHeadSync()" in m2.group(1), (
            "切欢迎态/对话态时不同步顶栏 —— 标题与按钮会停在上一态"
        )

    def test_head_shows_conversation_title_and_hides_clear_on_empty(self, browser_page):
        page, _ = browser_page
        try:
            page.evaluate(
                """() => {
                    window.api = async (url) => {
                        const u = String(url);
                        if (u.includes('/api/conversations/7/messages')) {
                            return {status:'success', data:[{role:'user', content:'你好'}]};
                        }
                        if (u.includes('/api/conversations')) {
                            return {status:'success', data:[{id:7, title:'季度复盘'}], meta:{total:1}};
                        }
                        return {status:'success', data:{}};
                    };
                    curConvId = null; hist = [];
                    document.getElementById('chatBody').innerHTML = '';
                    chatSetMode(false);
                }"""
            )
            page.wait_for_timeout(80)
            assert page.evaluate(
                "() => getComputedStyle(document.getElementById('clearChat')).display"
            ) == "none", "空对话上还摆着「清空」"
            assert page.inner_text("#chatHeadTitle").strip() == "智能对话", "无会话时标题不对"

            page.evaluate("async () => { await loadConvs(); await loadConv(7); }")
            page.wait_for_timeout(200)
            assert page.inner_text("#chatHeadTitle").strip() == "季度复盘", (
                "顶栏没有显示当前会话的名字"
            )
            assert page.evaluate(
                "() => getComputedStyle(document.getElementById('clearChat')).display"
            ) != "none", "有内容时「清空」没有出现"
        finally:
            page.evaluate(
                """() => { window.api = window.__realApi; hist = []; curConvId = null;
                    document.getElementById('chatBody').innerHTML = ''; chatSetMode(false); }"""
            )


class TestHomeAskOpensChatInNewTab:
    """主页只负责「问」，发出去在新页面里答（第 155 轮，按普通用户实际界面）。

    真实产品是 ``/ui/chat?frompage=home``：主页的输入框提交后打开问答页，
    问题跟着过去。本仓此前主页只有一张工作台看板，没有任何提问入口。
    """

    def test_home_has_an_ask_box_wired_to_a_new_tab(self):
        src = _code_only(_read_index())
        assert 'id="hmAsk"' in src and 'id="hmAskBtn"' in src, "主页没有提问输入框/发送按钮"
        assert 'id="hmGreeting"' in src and 'id="hmSugg"' in src, "主页提问区缺问候或建议条"
        m = re.search(r"window\.afAskFromHome=\(\)=>\{(.*?)\n\};", src, re.S)
        assert m, "找不到 afAskFromHome"
        body = m.group(1)
        assert "AF_PENDING_ASK_KEY" in body, "问题没有通过约定键带给新页面"
        assert "afOpenPageInNewTab('chat')" in body, "发送后没有新开问答页"
        assert "removeItem(AF_PENDING_ASK_KEY)" in body, (
            "新标签被拦下时没有清掉待发问题 —— 下次进问答页会问一句用户早忘了的话"
        )

    def test_chat_consumes_the_pending_ask_exactly_once(self):
        src = _code_only(_read_index())
        m = re.search(r"async function chatConsumePendingAsk\(\)\{(.*?)\n\}", src, re.S)
        assert m, "找不到 chatConsumePendingAsk"
        body = m.group(1)
        assert "getItem(AF_PENDING_ASK_KEY)" in body and "removeItem(AF_PENDING_ASK_KEY)" in body, (
            "读一次就该删掉，否则刷新那个标签会把同一句话再问一遍"
        )
        assert "doSend()" in body, "带过来的问题没有走与手打发送同一条路径"
        assert "chatConsumePendingAsk()" in src, "没有调用点 —— 问题会停在输入框里不发"

    def test_greeting_and_suggestions_have_one_source(self):
        """问候语与三条建议只许有一份字面量：主页与问答页都从常量渲染。"""
        src = _read_index()
        # 第 180 轮：问候语照参考站改成「您好，欢迎使用」
        assert src.count("您好，欢迎使用") == 1, "问候语写了两处，改一句得记住改两处"
        for s in ("AIHUB 主要功能有什么？", "AIHUB 支持哪些大语言模型？", "AIHUB 支持哪些文档类型？"):
            assert src.count(s) == 1, f"建议条文案重复：{s}"
        assert "CHAT_GREETING" in src and "suggRows(" in src, "主页与问答页没有共用渲染器"

    def test_home_send_opens_chat_and_carries_the_question(self, browser_page):
        page, _ = browser_page
        try:
            page.evaluate(
                """() => {
                    window.__realOpen = window.open;
                    window.__opened = [];
                    window.open = (u) => { window.__opened.push(u); return {closed:false}; };
                    hmAskInit();
                    document.getElementById('hmAsk').value = 'AIHUB 支持哪些文档类型？';
                    document.getElementById('hmAskBtn').click();
                }"""
            )
            page.wait_for_timeout(120)
            opened = page.evaluate("() => window.__opened")
            assert len(opened) == 1, f"发送没有新开页面：{opened}"
            assert "#/chat" in opened[0], f"新开的不是问答页：{opened[0]}"
            # 第 171 轮：载荷是 JSON `{q, model}`（模型也要跟着走），问题在 q 里
            assert page.evaluate(
                "() => JSON.parse(localStorage.getItem('aihub.pendingAsk')).q"
            ) == "AIHUB 支持哪些文档类型？", "问题没有带给新页面"
            assert page.evaluate("() => document.getElementById('hmAsk').value") == "", (
                "发出去之后主页输入框没有清空"
            )
        finally:
            page.evaluate(
                """() => { window.open = window.__realOpen;
                    try { localStorage.removeItem('aihub.pendingAsk'); } catch (e) {} }"""
            )

    def test_pending_ask_is_sent_once_then_dropped(self, browser_page):
        page, _ = browser_page
        try:
            page.evaluate(
                """() => {
                    window.__realDoSend = doSend;
                    window.__sent = [];
                    window.doSend = async () => { window.__sent.push(document.getElementById('chatInput').value); };
                    localStorage.setItem('aihub.pendingAsk', '主页带过来的问题');
                }"""
            )
            page.evaluate("async () => { await chatConsumePendingAsk(); await chatConsumePendingAsk(); }")
            page.wait_for_timeout(120)
            assert page.evaluate("() => window.__sent") == ["主页带过来的问题"], (
                "同一句带过来的问题被发了不止一次（或一次都没发）"
            )
            assert page.evaluate("() => localStorage.getItem('aihub.pendingAsk')") is None, (
                "读完没有删键 —— 刷新标签会再问一遍"
            )
        finally:
            page.evaluate(
                """() => { window.doSend = window.__realDoSend;
                    try { localStorage.removeItem('aihub.pendingAsk'); } catch (e) {} }"""
            )


class TestChatOptimizeEntry:
    """「问题优化」不是装饰按钮：它把检索策略切到后端真有的「多查询扩展」。"""

    def test_optimize_toggles_multi_query_and_turns_on_retrieval(self, browser_page):
        page, _ = browser_page
        try:
            page.evaluate(
                """() => {
                    window.__realApi = api;
                    window.api = async (u) => String(u).includes('retrieval-strategies')
                        ? {status:'success', data:{items:[{key:'none',name:'不做加工'},
                                                          {key:'multi_query',name:'多查询扩展'}]}}
                        : {status:'success', data:{}};
                    const sel = document.getElementById('chatStrategy');
                    sel.innerHTML = '<option value="none">不做加工</option>'
                                  + '<option value="multi_query">多查询扩展</option>';
                    sel.value = 'none';
                    document.getElementById('ragToggle').checked = false;
                    chatOptimize();
                }"""
            )
            page.wait_for_timeout(80)
            assert page.evaluate("() => document.getElementById('chatStrategy').value") == "multi_query", (
                "点「问题优化」没有把策略切到多查询扩展"
            )
            assert page.evaluate("() => document.getElementById('ragToggle').checked") is True, (
                "开了问题优化却没打开知识库检索 —— 不检索时谈优化问题没有意义"
            )
            page.evaluate("() => chatOptimize()")
            page.wait_for_timeout(80)
            assert page.evaluate("() => document.getElementById('chatStrategy').value") == "none", (
                "再点一次没有切回「不做加工」"
            )
        finally:
            page.evaluate(
                """() => { window.api = window.__realApi;
                    document.getElementById('ragToggle').checked = false;
                    chatSyncRagState(); }"""
            )



class TestCrossPageNavigationIsOneWay:
    """跨页交互只有两种，且全站同一套（第 163 轮，用户裁定「一样的页面交互逻辑」）。

    - **站内切换**：`showPage(id)`（改 hash、切导航高亮、不刷新页面）。
    - **打开新标签**：`afOpenPageInNewTab(id)`（返回 bool，被拦下要能说出来）。

    任何第三种写法（`<a href="javascript:showPage(...)">`、`location.href=`、
    裸 `window.open` 打开站内页）都会让「点按钮会发生什么」因页而异 ——
    这正是用户反复指出的那类不一致。
    """

    def test_only_two_entries_perform_navigation(self):
        src = _code_only(_read_index())
        assert 'href="javascript:showPage' not in src, (
            "还有 `<a href=\"javascript:showPage(...)\">` —— 看起来像链接、其实是按钮，与全站动作语言不一致"
        )
        assert "location.href=" not in src, "有用 location.href 直接跳转（会整页刷新，绕过 showPage）"
        # location.hash 只许出现在 afSyncHash 内部（它是 hash 镜像的唯一写入点）
        i = src.find("function afSyncHash(")
        assert i > 0
        j = src.find("\n}", i)
        body = src[i:j]
        assert "location.hash=" in body, "afSyncHash 里没有写 hash"
        outside = src[:i] + src[j:] + body.replace("location.hash=", "")
        assert "location.hash=" not in outside, "afSyncHash 之外还有人在写 location.hash"

    def test_new_tab_has_exactly_one_implementation(self):
        src = _code_only(_read_index())
        assert src.count("function afOpenPageInNewTab(") == 1, "新标签入口有第二份实现"
        # 站内页只许通过它开新标签：裸 window.open 只留给下载/预览这类非页面地址
        m = re.findall(r"window\.open\(([^)]{0,80})", src)
        for arg in m:
            assert "#/" not in arg and "AF_HASH_PREFIX" not in arg, (
                f"有人用裸 window.open 打开站内页（应走 afOpenPageInNewTab）：{arg}"
            )

    def test_kb_management_carries_the_qa_entry(self):
        """知识库管理自带「RAG 问答」入口（照 RAG实战 的入口卡），问答在**同级**页面里做。

        用户裁定：「不是双向可答，知识库管理功能整个就跟 RAG实战 一样做的一样，
        包括里面展开智能问答」。所以：
        - 知识库详情要有「RAG 问答」这一栏，且是「进入 / 在新标签打开」一对；
        - 问答页顶栏**不**放去知识库的按钮（顶栏只做「对当前会话做什么」）。
        """
        src = _code_only(_read_index())
        m = re.search(r"const KB_TABS=\[(.*?)\];", src, re.S)
        assert m, "没有 KB_TABS"
        keys = [k for k, _ in re.findall(r"\['(\w+)','([^']+)'\]", m.group(1))]
        assert "qa" in keys, f"知识库详情没有「RAG 问答」栏：{keys}"
        assert 'id="kbTabQa"' in src, "缺少 RAG 问答面板"
        assert "kbOpenQa()" in src and "kbOpenQa(true)" in src, (
            "RAG 问答入口缺「进入 / 在新标签打开」之一"
        )
        assert "window.kbOpenQa=newTab=>{" in src, "kbOpenQa 没有按「是否新标签」参数化"
        # 带过去的库选择只有一份真值
        assert "CHAT_RETRIEVAL_KEY" in src and "cur.kb=kbCurrent?String(kbCurrent):'';" in src, (
            "进问答页没有把当前库写进唯一的选择真值"
        )
        # 问答页顶栏不混入跨页入口
        m2 = re.search(r'<div class="chat-head">(.*?)</div>\s*<div class="chat-body"', src, re.S)
        assert m2, "找不到问答页顶栏"
        assert "showPage('kb')" not in m2.group(1), (
            "问答页顶栏又放了去知识库的按钮 —— 用户明确「不是双向可答」"
        )

    def test_chat_welcome_send_opens_a_separate_page(self):
        """同级「智能问答」页：欢迎态发送后**单独开一个页面**承载这次问答（D67）。"""
        src = _code_only(_read_index())
        i = src.find("async function doSend(")
        assert i > 0
        j = src.find("\n}", i)
        head = src[i : i + 1200]
        assert "AF_PENDING_ASK_KEY" in head and "afOpenPageInNewTab('chat')" in head, (
            "欢迎态发送没有开新页面（问题要跟着过去）"
        )
        assert "!curConvId" in head and "__afInlineAsk" in head, (
            "新开页面的条件不对：应当只在「还没有会话」且不是被带过来的问题时才开新页"
        )
        m = re.search(r"async function chatConsumePendingAsk\(\)\{(.*?)\n\}", src, re.S)
        assert m, "找不到 chatConsumePendingAsk"
        body = m.group(1)
        assert "__afInlineAsk=true" in body and "__afInlineAsk=false" in body, (
            "被带过来的问题没有标记为内联发送 —— 新页面会再开一个页面（套娃）"
        )


class TestChatSendOpensItsOwnPage:
    """同级「智能问答」页：发送后单独开一个页面进行问答（第 164 轮，D67）。

    用户裁定：「和知识库管理同级别智能问答，是发送以后单独开一个前端页面，进行智能问答」。
    所以欢迎态（还没有会话）点发送 = 开新页面，问题跟着过去；新页面内联发送，不再套娃。
    """

    def test_welcome_send_opens_a_page_and_carries_the_question(self, browser_page):
        page, _ = browser_page
        try:
            page.evaluate(
                """() => {
                    window.__realOpen = window.open;
                    window.__opened = [];
                    window.open = (u) => { window.__opened.push(String(u)); return {closed:false}; };
                    curConvId = null; hist = []; streaming = false;
                    document.getElementById('chatBody').innerHTML = '';
                    chatSetMode(false);
                    document.getElementById('chatInput').value = '季度目标怎么拆？';
                }"""
            )
            page.evaluate("async () => { await doSend(); }")
            page.wait_for_timeout(200)
            opened = page.evaluate("() => window.__opened")
            assert len(opened) == 1 and "#/chat" in opened[0], f"发送没有另开页面：{opened}"
            assert page.evaluate(
                "() => JSON.parse(localStorage.getItem('aihub.pendingAsk')).q"
            ) == "季度目标怎么拆？", "问题没有跟着新页面过去"
            assert page.evaluate("() => document.getElementById('chatInput').value") == "", (
                "开新页面后当前输入框没有清空"
            )
            assert page.evaluate("() => hist.length") == 0, (
                "欢迎态发送不该在当前页内联发出 —— 那样会同时开页面又发一遍"
            )
        finally:
            page.evaluate(
                """() => { window.open = window.__realOpen;
                    try{localStorage.removeItem('aihub.pendingAsk');}catch(e){} }"""
            )

    def test_carried_question_sends_inline_without_reopening(self, browser_page):
        page, _ = browser_page
        try:
            page.evaluate(
                """() => {
                    window.__realOpen = window.open;
                    window.__opened = [];
                    window.open = (u) => { window.__opened.push(String(u)); return {closed:false}; };
                    window.__realDoSend = doSend;
                    window.__flagDuringSend = null;
                    window.doSend = async () => { window.__flagDuringSend = window.__afInlineAsk; };
                    localStorage.setItem('aihub.pendingAsk', '被带过来的问题');
                }"""
            )
            page.evaluate("async () => { await chatConsumePendingAsk(); }")
            page.wait_for_timeout(150)
            assert page.evaluate("() => window.__flagDuringSend") is True, (
                "被带过来的问题没有标成内联发送 —— 新页面会再开一个页面（套娃）"
            )
            assert page.evaluate("() => window.__opened") == [], "带过来的问题又开了一次页面"
            assert page.evaluate("() => window.__afInlineAsk") is False, (
                "内联标记用完没有复位，之后的发送会一直走内联"
            )
        finally:
            page.evaluate(
                """() => { window.open = window.__realOpen; window.doSend = window.__realDoSend;
                    try{localStorage.removeItem('aihub.pendingAsk');}catch(e){} }"""
            )


class TestEditorPagesTakeTheWholeScreen:
    """第 169 轮：编辑器页照截图 36 是**全屏**的 —— 外壳（侧栏 / 顶栏）收起，
    左上角一个「← 返回列表」；返回列表或切到别的页都必须**复位**。

    这条抓的是「漏复位」：全屏只由一个类（`body.af-fs`）表达，
    少复位一次，用户会停在一屏没有导航的画面上 —— 而且没有任何报错。
    """

    def test_ppt_editor_hides_the_shell_and_restores_it(self, browser_page):
        page, _ = browser_page
        page.evaluate("() => showPage('ppt')")
        page.wait_for_function(
            "() => typeof pages !== 'undefined' && pages.ppt && pages.ppt.inited === true",
            timeout=15000,
        )
        page.evaluate(
            """() => {
                ppCurrent={slides:[{title:'第一页',points:['要点'],notes:'',layout:''}]};
                ppSel=0; ppRenderSlides(); ppSetMode(true);
            }"""
        )
        page.wait_for_timeout(200)
        state = page.evaluate(
            """() => ({
                fs: document.body.classList.contains('af-fs'),
                side: getComputedStyle(document.querySelector('.side')).display,
                top: getComputedStyle(document.querySelector('.topbar')).display,
                rail: document.querySelectorAll('#ppRail .ppe-thumb').length,
                bar: !!document.querySelector('.ppe-bar'),
            })"""
        )
        assert state["fs"] and state["side"] == "none" and state["top"] == "none", (
            f"编辑页没有收起外壳：{state}"
        )
        assert state["bar"], "编辑页没有自己的顶栏（← 返回列表 + 保存）"
        assert state["rail"] == 1, f"左栏缩略图数量不对：{state['rail']}"

        page.evaluate("() => ppSetMode(false)")
        page.wait_for_timeout(150)
        back = page.evaluate(
            """() => ({
                fs: document.body.classList.contains('af-fs'),
                side: getComputedStyle(document.querySelector('.side')).display,
            })"""
        )
        assert not back["fs"] and back["side"] != "none", f"返回列表后外壳没恢复：{back}"

    def test_switching_page_from_an_editor_restores_the_shell(self, browser_page):
        page, _ = browser_page
        page.evaluate("() => showPage('ppt')")
        page.wait_for_function(
            "() => typeof pages !== 'undefined' && pages.ppt && pages.ppt.inited === true",
            timeout=15000,
        )
        page.evaluate("() => ppSetMode(true)")
        page.wait_for_timeout(150)
        page.evaluate("() => showPage('kb')")
        page.wait_for_timeout(200)
        assert page.evaluate("() => document.body.classList.contains('af-fs')") is False, (
            "从编辑页切到别的页后仍是全屏 —— 新页会是一屏没有导航的画面"
        )


class TestChatWelcomeIsTheLauncher:
    """第 170 轮：知识问答的**主界面**是启动页 —— 浅蓝底、没有会话列、
    「问候 + 三行建议 + 一行输入 + 一行说明」；发送后另开一个页面做真正的问答（D67）。

    抓的是两件事：① 主界面不许把历史列表摆出来（参考图里就没有，说明行也写着
    「历史会话留在那边」）；② 一旦有了消息，必须回到会话态（会话列、组合卡都回来）。
    """

    @staticmethod
    def _open(page):
        page.evaluate("() => showPage('chat')")
        page.wait_for_function(
            "() => typeof chatSetMode === 'function' && !!document.getElementById('chatWelcome')",
            timeout=15000,
        )
        page.wait_for_timeout(200)

    def test_welcome_hides_history_and_explains_the_handoff(self, browser_page):
        page, _ = browser_page
        self._open(page)
        page.evaluate("() => { hist=[]; curConvId=null; chatSetMode(false); }")
        page.wait_for_timeout(200)
        st = page.evaluate(
            """() => ({
                cls: document.getElementById('page-chat').classList.contains('af-chat-welcome'),
                conv: getComputedStyle(document.querySelector('#page-chat .convlist')).display,
                chips: getComputedStyle(document.querySelector('#page-chat .cc-chips')).display,
                hint: getComputedStyle(document.querySelector('#page-chat .cc-hint')).display,
                sugg: getComputedStyle(document.querySelector('#page-chat #suggBox')).display,
                canvas: getComputedStyle(document.querySelector('.content')).backgroundColor,
            })"""
        )
        assert st["cls"], "欢迎态没有打上 af-chat-welcome"
        assert st["conv"] == "none", "主界面上还摆着历史会话列 —— 参考站里没有"
        # 主界面**要**保留上传文件 / 模型选择等入口（参考站白卡里就是这五个 + 模型下拉）
        assert st["chips"] != "none", "主界面把上传文件与模型选择也收起来了"
        # 第 180 轮：参考站首页没有「推荐问题」那一排，也没有输入框下的说明行
        assert st["sugg"] == "none", "主界面又摆出了推荐问题 —— 参考站没有"
        assert st["hint"] == "none", "主界面又摆出了说明行 —— 参考站没有"
        assert st["canvas"] == "rgb(242, 243, 245)", f"主界面底色不对：{st['canvas']}"

    def test_session_page_matches_the_reference(self, browser_page):
        """第 172 轮用户给了会话页截图：**左侧会话列 + 顶部问候卡 + 消息 + 组合卡**，
        用户气泡是蓝底白字；顶栏动作（复制/导出/清空）不摆出来。"""
        page, _ = browser_page
        self._open(page)
        page.evaluate("() => { chatSetMode(true); addMsg('user','测试问题'); }")
        page.wait_for_timeout(150)
        st = page.evaluate(
            """() => ({
                welcome: document.getElementById('page-chat').classList.contains('af-chat-welcome'),
                session: document.getElementById('page-chat').classList.contains('af-chat-session'),
                conv: getComputedStyle(document.querySelector('#page-chat .convlist')).display,
                chips: getComputedStyle(document.querySelector('#page-chat .cc-chips')).display,
                head: getComputedStyle(document.querySelector('#page-chat .chat-head')).display,
                greet: getComputedStyle(document.querySelector('#page-chat .chat-welcome')).display,
                sugg: document.querySelectorAll('#page-chat #suggBox span').length,
                bubble: getComputedStyle(document.querySelector('#page-chat .msg.user')).backgroundColor,
                body: getComputedStyle(document.querySelector('#page-chat .chat-body')).display,
                input: getComputedStyle(document.querySelector('#page-chat .cc-row')).display,
                side: getComputedStyle(document.querySelector('.side')).display,
                top: getComputedStyle(document.querySelector('.topbar')).display,
            })"""
        )
        assert not st["welcome"] and st["session"], "有消息了没有切到会话态"
        # 第 173 轮（用户：「新界面没有左侧功能栏」）：会话页是独立的一页，收起全局导航与顶栏
        assert st["side"] == "none", "会话页还摆着全局左侧功能栏 —— 截图里没有"
        assert st["top"] == "none", "会话页还摆着顶栏 —— 截图里没有"
        assert st["conv"] != "none", "会话页没有左侧会话列 —— 截图里有"
        assert st["chips"] != "none", "会话页没有底部入口行（上传文件/模型选择）—— 截图里有"
        assert st["head"] == "none", "会话页还摆着复制/导出/清空 —— 截图里没有"
        assert st["greet"] != "none", "会话页顶部没有问候卡"
        assert st["sugg"] == 3, f"问候卡里的建议不是三行：{st['sugg']}"
        assert st["bubble"] == "rgb(27, 136, 255)", f"用户气泡不是蓝底：{st['bubble']}"
        assert st["body"] != "none" and st["input"] != "none", "会话页把问答本身也收掉了"

    def test_model_choice_travels_with_the_question(self, browser_page):
        """第 171 轮：主界面上选的模型必须跟着问题过去 ——
        否则新页面按服务端默认模型回答，与用户在主界面看到的选项不一致。

        这里不依赖真实模型列表（测试环境的模型接口可能不可用）：
        往下拉里塞一个「测试模型」，看消费待发问题时会不会把它选回去。
        """
        page, _ = browser_page
        self._open(page)
        page.evaluate(
            """() => {
                const s = document.getElementById('chatModel');
                const o = document.createElement('option');
                o.value = '__test_model__'; o.textContent = '测试模型';
                s.appendChild(o);
                localStorage.setItem('aihub.pendingAsk',
                    JSON.stringify({q:'问题', model:'__test_model__'}));
                window.__sent = null;
                window.__realDoSend = window.doSend || doSend;
                window.doSend = async () => {
                    window.__sent = document.getElementById('chatModel').value;
                };
            }"""
        )
        try:
            page.evaluate("async () => { await chatConsumePendingAsk(); }")
            page.wait_for_timeout(200)
            assert page.evaluate("() => window.__sent") == "__test_model__", (
                "新页面没有采用主界面选的模型"
            )
        finally:
            page.evaluate(
                """() => { window.doSend = window.__realDoSend;
                    try{localStorage.removeItem('aihub.pendingAsk');}catch(e){} }"""
            )


class TestAgentListFollowsTheReference:
    """第 174 轮：智能体编排的列表照截图 26 —— 面板内**有标题**、工具条带状态筛选、
    表格有「描述」列、表尾是共用分页条（不是自己画的一行计数）。"""

    @staticmethod
    def _block():
        src = _read_index()
        m = re.search(r"registerPage\('agents',`(.*?)`,async function", src, re.S)
        assert m, "找不到智能体页的模板字符串"
        return m.group(1)

    def test_panel_has_a_title_and_a_state_filter(self):
        b = self._block()
        assert "<h3>智能体编排</h3>" in b, "面板内没有标题（截图 26 有）"
        assert 'id="agState"' in b, "工具条没有状态筛选"
        assert ">查询<" in b, "工具条没有查询按钮"

    def test_table_has_a_description_column_and_shared_pager(self):
        b = self._block()
        assert "<th>智能体描述</th>" in b, "表格没有「智能体描述」列"
        assert 'id="agPager"' in b, "表尾没有分页容器"
        src = _read_index()
        assert "pagerBar('ag',null,agRenderList,'jump')" in src, (
            "智能体列表自己画了分页 —— 必须走共用的 pagerBar"
        )

    def test_filtering_returns_to_the_first_page(self):
        src = _read_index()
        assert "window.agSearchReset=()=>{const p=PAGER['ag'];if(p)p.offset=0;agRenderList();};" in src, (
            "改筛选后没有回到第一页 —— 停在第 3 页看 2 条结果会被当成「搜不到」"
        )


class TestReportTemplatesLanding:
    """第 175 轮：报告生成先进「写作模板」网格（照截图 12），点一张卡才进编辑器（截图 13）。
    原先进这一页直接就是编辑器，模板只能从下拉里选 —— 「选什么」被藏进了表单。

    测试里给一份固定的模板数据（不依赖真实接口）：结构判据只关心
    「按分类分组 + 卡片可点进编辑器 + 有回网格的出口」。
    """

    _STUB = """() => {
      window.api = async () => ({status:'success', data:{templates:[
        {id:'a', key:'a', name:'模板甲', category:'通用写作', description:'说明甲'},
        {id:'b', key:'b', name:'模板乙', category:'科研论文', description:'说明乙'}],
        categories:[]}});
    }"""

    @classmethod
    def _open(cls, page):
        page.evaluate("() => showPage('content')")
        page.wait_for_function("() => typeof ctLoad === 'function'", timeout=15000)
        page.evaluate(cls._STUB)
        page.evaluate("async () => { await ctLoad(); }")
        page.wait_for_timeout(150)

    def test_landing_is_the_template_grid(self, browser_page):
        page, _ = browser_page
        self._open(page)
        st = page.evaluate(
            """() => ({
                grid: getComputedStyle(document.getElementById('ctTplPane')).display,
                edit: getComputedStyle(document.getElementById('ctEditPane')).display,
                cards: document.querySelectorAll('.ct-card').length,
                secs: document.querySelectorAll('.ct-sec').length,
            })"""
        )
        assert st["grid"] != "none" and st["edit"] == "none", f"落地不是模板网格：{st}"
        assert st["cards"] == 2, f"模板卡没渲染出来：{st}"
        assert st["secs"] == 2, f"没有按分类分组：{st}"

    def test_card_opens_the_editor_and_back_returns(self, browser_page):
        page, _ = browser_page
        self._open(page)
        page.click(".ct-card")
        page.wait_for_timeout(200)
        opened = page.evaluate(
            """() => ({
                grid: getComputedStyle(document.getElementById('ctTplPane')).display,
                edit: getComputedStyle(document.getElementById('ctEditPane')).display,
                tpl: document.getElementById('ctTpl').value,
            })"""
        )
        assert opened["grid"] == "none" and opened["edit"] != "none", f"点卡片没进编辑器：{opened}"
        assert opened["tpl"] == "a", f"进编辑器后没有选中被点的那个模板：{opened}"
        page.click(".wr-backrow .kb-back")
        page.wait_for_timeout(200)
        assert page.evaluate(
            "() => getComputedStyle(document.getElementById('ctTplPane')).display"
        ) != "none", "编辑器里没有回模板网格的出口"


class TestSidebarShowsTheSignedInUser:
    """第 176 轮（用户要求）：左下角显示登录用户 —— 头像（名字首字）+ 名字 + 角色。

    身份有两个显示点（顶栏 + 侧栏底部），所以这里钉两件事：
    ① 侧栏那一行确实存在且由**同一个**身份出口（afRenderUser）写入；
    ② 内置管理员「昵称=角色名」时退回账号名 —— 与顶栏同一口径，不许两处说得不一样。
    """

    def test_footer_row_exists(self):
        src = _read_index()
        # 第 227 轮：头像那个「名字首字」`#sfUserInitial` 换成参考站的人形 SVG；
        # 角色 `.sf-role` 保留节点但默认隐藏（参考站侧栏只有「图标 + 名字」，
        # 角色在账号菜单头部那枚胶囊里看）。
        for frag in ('id="sfUser"', 'id="sfUserName"'):
            assert frag in src, f"侧栏底部缺登录用户结构：{frag}"
        assert "sf-role" in src, "角色节点被删了——侧栏与账号菜单共用同一份身份"

    def test_row_is_written_by_the_single_identity_writer(self):
        src = _read_index()
        m = re.search(r"function afRenderUser\(\)\{(.*?)\n\}", src, re.S)
        assert m, "找不到 afRenderUser"
        body = _code_only(m.group(1))
        for frag in ("sfUserName", "sfUserRole"):
            assert frag in body, f"侧栏用户行没有在 afRenderUser 里更新：{frag}"

    def test_signed_in_and_signed_out_states(self, browser_page):
        page, _ = browser_page
        page.wait_for_function("() => typeof afRenderUser === 'function'", timeout=15000)
        res = page.evaluate(
            """() => {
                const read = () => ({
                    name: document.getElementById('sfUserName').textContent,
                    role: document.getElementById('sfUserRole').textContent,
                });
                afAuthEnabled = true;
                afUser = {username:'admin', nickname:'管理员', is_admin:true};
                afRenderUser();
                const inState = read();
                afUser = null;
                afRenderUser();
                const outState = read();
                afAuthEnabled = false;
                afRenderUser();
                const noAuth = read();
                return {inState, outState, noAuth};
            }"""
        )
        assert res["inState"]["name"] == "admin", f"管理员昵称撞角色名时没退回账号名：{res['inState']}"
        assert res["inState"]["role"] == "管理员", f"角色没写进侧栏节点：{res['inState']}"
        assert res["outState"]["name"] == "未登录", f"未登录状态不对：{res['outState']}"
        assert res["noAuth"]["role"] == "未开启鉴权", f"免登录模式没说清楚：{res['noAuth']}"


class TestKnowledgeBaseSplitter:
    """第 182 轮：知识库左栏与右栏之间是可拖拽分隔条（照参考站 .splitter-resizer）。

    钉三件事：拖动真的改宽度、键盘能调、双击回默认；再加一条**幂等**——
    切页会重新调用绑定函数，重复绑定会让一次拖动走两步（用户感觉「拖起来发飘」）。
    """

    @staticmethod
    def _open(page):
        page.evaluate("() => showPage('kb')")
        page.wait_for_function("() => !!document.querySelector('#page-kb .kb-splitter')", timeout=15000)
        page.wait_for_timeout(200)

    @staticmethod
    def _w(page):
        return page.evaluate(
            "() => Math.round(document.querySelector('#page-kb .kbtree').getBoundingClientRect().width)"
        )

    def test_drag_keyboard_and_double_click_reset(self, browser_page):
        page, _ = browser_page
        self._open(page)
        page.evaluate("() => { try{localStorage.removeItem('af-split-kb');}catch(e){} }")
        page.reload(wait_until="domcontentloaded")
        self._open(page)
        w0 = self._w(page)
        # 第 294 轮：参考图 02 实测左栏白卡 260..516（宽 256），不是 260
        assert w0 == 256, f"默认左栏宽度不是参考图量到的 256：{w0}"

        box = page.query_selector("#page-kb .kb-splitter").bounding_box()
        page.mouse.move(box["x"] + 3, box["y"] + 200)
        page.mouse.down()
        page.mouse.move(box["x"] + 103, box["y"] + 200, steps=8)
        page.mouse.up()
        page.wait_for_timeout(150)
        assert self._w(page) == w0 + 100, f"拖动没有改宽度：{self._w(page)}"

        page.focus("#page-kb .kb-splitter")
        page.keyboard.press("ArrowRight")
        page.wait_for_timeout(120)
        assert self._w(page) == w0 + 108, f"键盘没调宽度：{self._w(page)}"

        page.dblclick("#page-kb .kb-splitter")
        page.wait_for_timeout(120)
        assert self._w(page) == 256, f"双击没有回默认：{self._w(page)}"
        assert page.evaluate("() => localStorage.getItem('af-split-kb')") == "256", (
            "宽度没有存下来 —— 下次进来会跳回默认"
        )

    def test_binding_is_idempotent_across_page_switches(self, browser_page):
        page, _ = browser_page
        self._open(page)
        # showPage 是 async 的：必须 await，否则最后一次切页还没落地就去取元素
        page.evaluate("async () => { await showPage('chat'); await showPage('kb');"
                      " await showPage('chat'); await showPage('kb'); }")
        page.wait_for_function(
            "() => document.getElementById('page-kb').classList.contains('active')", timeout=15000
        )
        page.wait_for_timeout(200)
        w0 = self._w(page)
        box = page.query_selector("#page-kb .kb-splitter").bounding_box()
        page.mouse.move(box["x"] + 3, box["y"] + 200)
        page.mouse.down()
        page.mouse.move(box["x"] + 43, box["y"] + 200, steps=6)
        page.mouse.up()
        page.wait_for_timeout(150)
        assert self._w(page) == w0 + 40, (
            f"切页后绑定重复了：拖 40px 宽度却变了 {self._w(page) - w0}px"
        )


class TestSidebarCollapseOnWideScreens:
    """第 183 轮：宽屏顶栏左侧的 ☰ 是**折叠入口**（照参考站 #collapseIcon）——
    点它侧栏收成 64px 图标条（标签/箭头/子项都收起），再点回来；状态要存下来。
    """

    @staticmethod
    def _width(page):
        return page.evaluate("() => Math.round(document.querySelector('.side').getBoundingClientRect().width)")

    def test_collapse_and_restore(self, browser_page):
        page, _ = browser_page
        page.evaluate("() => { try{localStorage.removeItem('af-nav-collapsed');}catch(e){} }")
        page.reload(wait_until="domcontentloaded")
        page.wait_for_function("() => !!document.getElementById('navToggle')", timeout=15000)
        page.wait_for_timeout(300)
        assert self._width(page) == 240, f"默认侧栏不是 240：{self._width(page)}"

        page.click("#navToggle")
        page.wait_for_timeout(250)
        assert self._width(page) == 64, f"折叠后不是 64px 图标条：{self._width(page)}"
        # 第 227 轮：侧栏底部那行改成「图标 + 名字」直排，原来包一层的 .sf-meta 撤掉了。
        st = page.evaluate(
            """() => ({
                label: getComputedStyle(document.querySelector('.nav-item > span:not(.ico)')).display,
                foot: getComputedStyle(document.querySelector('.sf-name')).display,
            })"""
        )
        assert st["label"] == "none", "折叠后导航文字还在（图标条里塞不进文字）"
        assert st["foot"] == "none", "折叠后左下角用户名还在"
        assert page.evaluate("() => localStorage.getItem('af-nav-collapsed')") == "1", "折叠状态没存下来"

        page.click("#navToggle")
        page.wait_for_timeout(250)
        assert self._width(page) == 240, f"再点没有展开：{self._width(page)}"
        assert page.evaluate("() => localStorage.getItem('af-nav-collapsed')") == "0"


class TestKbDialogMatchesTheReference:
    """第 184 轮：知识库弹窗照参考站「创建知识库」重做 ——
    名称 64 / 描述 256 带计数、高级设置默认收起、默认模式两张单选卡（选「分段」才露出分块参数）。
    """

    @staticmethod
    def _open(page):
        page.evaluate("() => showPage('kb')")
        page.wait_for_function("() => typeof kbNew === 'function'", timeout=15000)
        page.evaluate("async () => { await kbNew(); }")
        page.wait_for_function("() => !!document.getElementById('kbeName')", timeout=15000)
        page.wait_for_timeout(150)

    def test_fields_and_counters(self, browser_page):
        page, _ = browser_page
        self._open(page)
        st = page.evaluate(
            """() => ({
                nameMax: document.getElementById('kbeName').maxLength,
                descMax: document.getElementById('kbeDesc').maxLength,
                nameCnt: document.getElementById('kbeNameCnt').textContent.trim(),
                descCnt: document.getElementById('kbeDescCnt').textContent.trim(),
                wide: document.querySelector('#modalMask .modal').classList.contains('wide'),
            })"""
        )
        assert st["nameMax"] == 64 and st["descMax"] == 256, f"长度上限不对：{st}"
        assert st["nameCnt"] == "0 / 64" and st["descCnt"] == "0 / 256", f"计数不对：{st}"
        assert st["wide"], "知识库弹窗不是参考站的 760 宽"

    def test_advanced_collapsed_then_mode_switch(self, browser_page):
        page, _ = browser_page
        self._open(page)
        assert page.evaluate("() => getComputedStyle(document.getElementById('kbeAdv')).display") == "none", (
            "高级设置默认应该是收起的（参考站只露名称与描述）"
        )
        # 第 194 轮：PPT列表也有一个「高级设置」，按文本点会点到那一页去 —— 按 id 点。
        page.click("#kbeAdvBtn")
        page.wait_for_timeout(200)
        assert page.evaluate("() => getComputedStyle(document.getElementById('kbeAdv')).display") != "none", (
            "点「高级设置」没有展开"
        )
        assert page.evaluate("() => getComputedStyle(document.getElementById('kbeChunkBox')).display") == "none", (
            "默认「敏捷」模式不该露出分块参数"
        )
        page.click("text=分段")
        page.wait_for_timeout(200)
        assert page.evaluate("() => getComputedStyle(document.getElementById('kbeChunkBox')).display") != "none", (
            "选「分段」后没有露出分块大小/重叠"
        )


class TestButtonActionsMatchTheReference:
    """第 204 轮：**点下去会发生什么**也要照参考站（在真浏览器里逐个点出来对照的）。

    这一批差异都是「表面一样、点了不一样」：
    - 智能体编排的「编排」在参考站是**跳进工作流画布**，不是弹配置页；
    - 「模型对比」是**独立页**（/ui/modelCompare），不是弹窗；
    - 批量按钮**常驻可用**，没勾选时给一句「请先选择文件」，不是禁用；
    - 知识库行内「更多」是 重新向量化 / 设置 / 标签 / 删除 四项；
    - 「创建应用」弹窗要有**应用类型**（聊天助手 / 工作流）。
    """

    @staticmethod
    def _html():
        return _read_index()

    @staticmethod
    def _fn(html: str, sig: str) -> str:
        i = html.index(sig)
        return html[i : html.index("\n}", i)]

    def test_compose_opens_the_workflow_canvas(self):
        body = self._fn(self._html(), "window.agCompose=async id=>{")
        assert "showPage('workflows')" in body, "「编排」没有跳到工作流画布"
        assert "wfOpen(" in body, "「编排」没有把画布切到该应用的流程上"
        assert "/api/workflows" in body, "「编排」没有按名字找/建该应用的工作流"

    def test_model_compare_is_a_page_not_a_dialog(self):
        src = self._html()
        assert "registerPage('modelCompare'," in src, "「模型对比」没有独立页"
        assert "modelCompare:{name:'模型对比'}" in src, "模型对比页没有身份（顶栏会显示裸 id）"
        body = self._fn(src, "window.meCompare=async()=>{")
        assert "showPage('modelCompare')" in body, "「模型对比」还是弹窗"
        assert "openModal" not in body, "「模型对比」仍然弹窗"

    def test_batch_buttons_are_clickable_not_disabled(self):
        src = self._html()
        for frag in ('id="flAskBtn"', 'id="flDownBtn"', 'id="flDelBtn"'):
            i = src.index(frag)
            seg = src[i:i + 220]
            assert "disabled" not in seg, f"批量按钮被禁用了（参考站是点了给提示）：{frag}"
        body = self._fn(src, "window.flBatchDelete=async()=>{")
        assert "请先选择文件" in body, "没勾选时没有「请先选择文件」的提示"

    def test_kb_row_more_has_the_four_reference_items(self):
        body = self._fn(self._html(), "window.kbRowMore=async id=>{")
        for label in ("重新向量化", "设置", "标签", "删除"):
            assert f"'{label}'" in body, f"「更多」菜单缺「{label}」"

    def test_file_upload_is_a_dialog_with_task_name(self):
        """参考站「上传文件」是弹窗（797×516），第一个字段是任务名称；
        我们原来是页内折叠面板 —— 表面像，点下去两回事。"""
        src = self._html()
        assert "window.fmUpload=()=>{" in src, "「上传文件」没有走弹窗"
        body = self._fn(src, "window.fmUpload=()=>{")
        for label in ("任务名称", "文件名", "选择文件", "业务", "标签"):
            assert label in body, f"上传弹窗缺「{label}」"
        reg = self._fn(src, "window.fmRegister=async()=>{")
        assert "task_name:" in reg, "登记时没有把任务名称发出去"

    def test_generate_answers_dialog_matches_the_reference(self):
        """参考站「生成答案」弹窗两格：AI 模型 / 提示词。"""
        src = self._html()
        body = self._fn(src, "window.qaGen=async(targets)=>{")
        for label in ("AI 模型", "提示词"):
            assert label in body, f"生成答案弹窗缺「{label}」"
        run = self._fn(src, "window.qaGenRun=async()=>{")
        assert "/api/datasets/answers/generate" in run, "没有调用生成答案接口"
        assert "sample_ids" in run, "没把选中的样本 id 发出去"

    def test_create_dataset_dialog_has_import_step(self):
        """参考站「创建数据集」弹窗第三块是**数据导入**，按钮是「开始导入」。"""
        src = self._html()
        body = self._fn(src, "window.dsCreateDlg=kind=>{")
        for label in ("数据集名称", "数据集描述", "数据导入", "开始导入"):
            assert label in body, f"创建数据集弹窗缺「{label}」"
        run = self._fn(src, "window.dsCreateRun=async()=>{")
        assert "/samples" in run, "创建后没有导入样本"
        assert "dsTrainNew=()=>dsCreateDlg('train')" in src, "训练数据集没走新弹窗"
        assert "evNew=()=>dsCreateDlg('eval')" in src, "评测数据集没走新弹窗"

    def test_create_app_dialog_has_app_type(self):
        body = self._fn(self._html(), "window.agNew=()=>{")
        for label in ("应用名称", "应用描述", "选择应用类型", "聊天助手", "工作流"):
            assert label in body, f"创建应用弹窗缺「{label}」"
        save = self._fn(self._html(), "window.agCreate=async()=>{")
        assert "agKind" in save, "创建时没有读应用类型"


class TestModelProviderExtrasSurviveEveryWrite:
    """0018 的四项（权限 / 上下文长度 / 上下文字数 / 监控）在 PUT 里是**无条件覆盖**的。

    这一轮的坑全在「前端不回填」上：卡片的权限是写死的「公用」pill、创建者读的是
    后端根本不存在的 ``created_by``；行内「取消」动作的 PUT 只带旧字段 —— 点一下就把
    权限从公用改回私有、把上下文长度清空，界面上没有任何提示。三条用例各钉一处。
    """

    _FIELDS = ("visibility", "context_length", "context_words", "monitor")

    @staticmethod
    def _fn(src: str, sig: str) -> str:
        i = src.index(sig)
        end = src.find("\n}", i)
        return src[i : end if end >= 0 else len(src)]

    def test_the_form_reads_the_four_fields_back(self):
        """编辑表单必须回读：不回读 = 每次保存都把四项重置成默认值。"""
        body = self._fn(_read_index(), "function mpReadForm(){")
        for key in self._FIELDS:
            assert key in body, f"mpReadForm 没有回读 {key}，编辑一次就被重置"

    def test_the_inline_toggle_sends_the_four_fields(self):
        """行内「取消 / 添加」只改 enabled，其余字段必须原样回填。"""
        body = self._fn(_read_index(), "window.mpToggleEnabled=async id=>{")
        for key in self._FIELDS:
            assert key in body, f"mpToggleEnabled 没有回填 {key}，点「取消」就把它抹成默认值"
        assert "enabled:!x.enabled" in body, "没有改 enabled —— 这条动作本来就是开关"

    def test_the_card_shows_the_real_visibility_and_creator(self):
        """模型卡第三行的权限/创建者取真值，不再是硬编码与不存在的字段。"""
        body = self._fn(_read_index(), "function mpRender(){")
        assert "visibility_text" in body, "模型卡没显示真权限（原来写死「公用」）"
        assert "x.creator" in body, "模型卡没显示真创建者"
        assert "x.created_by" not in body, "model_providers 上没有 created_by，读它只会显示 —"


class TestTableEmptyStateIsTheReferenceOne:
    """表格空态：74px 的 noData 插图 + 「暂无数据」（参考站实测）。

    `test_reference_tables` 守的是「这两页别再手写灰字空态」；这里守**助手本身**——
    它列数拼错、图片路径写错、文案变了，只有真正跑一次 `emptyTable()` 才看得出来。
    """

    def test_the_helper_builds_the_reference_structure(self, browser_page):
        page, _errors = browser_page
        info = page.evaluate(
            """() => {
                if (typeof emptyTable !== 'function') return { missing: true };
                const row = document.createElement('tbody');
                row.innerHTML = emptyTable(7);
                const td = row.querySelector('td');
                const img = row.querySelector('.empty-tb img');
                return {
                    missing: false,
                    cols: td ? td.colSpan : 0,
                    hasImg: !!img,
                    src: img ? img.getAttribute('src') : null,
                    w: img ? img.getAttribute('width') : null,
                    text: (row.querySelector('.empty-tb div') || {}).textContent,
                };
            }"""
        )
        assert not info["missing"], "页面上没有 emptyTable —— 空态会抛 ReferenceError"
        assert info["cols"] == 7, f"空态应横跨 7 列：{info['cols']}"
        assert info["hasImg"], "空态没有插图 —— 参考站是「图 + 暂无数据」"
        assert info["src"] == "/ui-assets/noData.jpg", f"空态插图路径不对：{info['src']}"
        assert info["w"] == "74", f"空态插图宽度应为 74：{info['w']}"
        assert info["text"] == "暂无数据", f"空态文案应为「暂无数据」：{info['text']!r}"


class TestFileDetailIsTheReferenceMailDialog:
    """点文件名弹出的是**全屏**「邮件详情」（参考站 `el-dialog is-fullscreen`），
    四块：标签 / 摘要 / 实体（人员·组织·事件）/ 文件内容；只有右上 ×，没有底部按钮。

    这条守三件事：全屏、四块顺序、空值写半角 `-`（不是破折号，也不是空格子）。
    """

    def test_the_dialog_is_fullscreen_with_four_blocks(self, browser_page):
        """全屏 + **两栏**（左 352px 元信息 / 右自适应正文）+ 四块顺序。

        参考站实测：`section.dialog-content > .left-panel(352) + .content-panel(1508)`，
        左栏 标签 / 摘要 / 实体，右栏 文件内容。
        """
        page, _errors = browser_page
        info = page.evaluate(
            """() => {
                if (typeof flDetail !== 'function') return { missing: true };
                flItems = [{ id: 9001, file_name: 'a.doc', summary: '', persons: '',
                             organizations: '', events: '', tags: [],
                             parsed_chars: 0, has_original: false }];
                flDetail(9001);
                const box = document.querySelector('#modalMask .modal');
                const rows = [...document.querySelectorAll('#modalBody .mdd-sec')];
                const left = document.querySelector('#modalBody .mdd-left');
                const right = document.querySelector('#modalBody .mdd-right');
                const r = box ? box.getBoundingClientRect() : { width: 0, height: 0 };
                return {
                    missing: false,
                    full: box ? box.classList.contains('full') : false,
                    title: document.getElementById('modalTitle').textContent,
                    keys: rows.map(x => (x.querySelector('.mdd-k') || {}).textContent),
                    vals: rows.map(x => ((x.querySelector('.mdd-v') || {}).textContent || '').trim()),
                    foot: document.getElementById('modalFoot').innerHTML.trim(),
                    w: Math.round(r.width),
                    h: Math.round(r.height),
                    vw: window.innerWidth,
                    vh: window.innerHeight,
                    leftW: left ? Math.round(left.getBoundingClientRect().width) : 0,
                    rightW: right ? Math.round(right.getBoundingClientRect().width) : 0,
                };
            }"""
        )
        try:
            assert not info["missing"], "页面上没有 flDetail —— 文件名点了没反应"
            assert info["title"] == "邮件详情", f"标题是 {info['title']!r}"
            assert info["full"], "详情弹窗不是全屏（参考站是 is-fullscreen）"
            assert info["w"] == info["vw"] and info["h"] == info["vh"], (
                f"全屏弹窗没铺满：{info['w']}x{info['h']} vs 视口 {info['vw']}x{info['vh']}"
            )
            assert info["keys"] == ["标签", "摘要", "实体", "文件内容"], (
                f"四块的顺序不对：{info['keys']}"
            )
            assert info["leftW"] == 352, f"左栏宽应为 352（参考站实测）：{info['leftW']}"
            assert info["rightW"] > info["leftW"], (
                f"右栏应比左栏宽（正文要放得下）：左 {info['leftW']} / 右 {info['rightW']}"
            )
            assert info["vals"][0] == "-", f"无标签时应写半角 -：{info['vals'][0]!r}"
            assert info["vals"][1] == "-", f"空摘要应是 -：{info['vals'][1]!r}"
            assert "人员 (0)" in info["vals"][2], f"实体块缺「人员 (0)」：{info['vals'][2]}"
            assert info["vals"][3] == "-", f"没有解析结果时正文区应是 -：{info['vals'][3]!r}"
            assert info["foot"] == "", "参考站这个弹窗没有底部按钮"
        finally:
            page.evaluate("() => closeModal()")

    def test_entity_counts_split_the_text_columns(self, browser_page):
        """实体数量：后端这三列是 String(500) 的文本，按顿号/逗号/分号/空白切分计数。"""
        page, _errors = browser_page
        counts = page.evaluate(
            """() => ({
                empty: flEntityCount(''),
                nullish: flEntityCount(null),
                one: flEntityCount('张三'),
                three: flEntityCount('张三、李四，王五'),
                spaces: flEntityCount('A B  C'),
            })"""
        )
        assert counts["empty"] == 0, "空文本应数 0"
        assert counts["nullish"] == 0, "null 应数 0"
        assert counts["one"] == 1, f"单个实体数错了：{counts['one']}"
        assert counts["three"] == 3, f"顿号/逗号切分错了：{counts['three']}"
        assert counts["spaces"] == 3, f"空格切分错了：{counts['spaces']}"


class TestViewOriginalExpandsInPlace:
    """「查看原文」是**就地展开解析正文**，不是打开原件（参考站实测）。

    参考站：点开后按钮文案变「收起原文」，正文显示在「文件内容」块里、保留换行；
    纯文本渲染（连 `![](…/api/image/…)` 都原样显示，不渲 markdown）。
    """

    def test_the_toggle_fetches_content_and_flips_the_label(self):
        src = _read_index()
        body = src[src.index("window.flViewOriginal=async id=>{"):]
        body = body[: body.index("\n};") + 3]
        assert "/content'" in body or '/content"' in body, "没有调正文接口"
        assert "createObjectURL" not in body, "还在把原件转 blob —— 参考站是就地展开正文"
        assert "window.open" not in body, "还在打开新标签/原件"
        assert "收起原文" in body and "查看原文" in body, "按钮文案没有在两种状态间切换"

    def test_collapsing_restores_the_initial_state(self, browser_page):
        page, _errors = browser_page
        info = page.evaluate(
            """async () => {
                if (typeof flDetail !== 'function' || typeof flViewOriginal !== 'function') {
                    return { missing: true };
                }
                flItems = [{ id: 9002, file_name: 'a.doc', summary: '', persons: '',
                             organizations: '', events: '', tags: [],
                             parsed_chars: 9, has_original: true }];
                flDetail(9002);
                const btn = document.getElementById('flDocBtn');
                const box = document.getElementById('flDocText');
                if (!btn || !box) return { missing: true };
                // 直接摆成「展开态」，再点一次应回到初始态（不依赖网络）
                box.dataset.open = '1';
                box.textContent = '第一段正文';
                btn.textContent = '收起原文';
                await flViewOriginal(9002);
                return {
                    missing: false,
                    open: btn.textContent,
                    text: box.textContent,
                    display: getComputedStyle(box).display,
                };
            }"""
        )
        try:
            assert not info["missing"], "页面上没有 flDetail / flViewOriginal / flDocBtn"
            assert info["open"] == "查看原文", f"收起后按钮文案是 {info['open']!r}"
            assert info["text"] == "-", "收起后正文区应回到 -（参考站的初始态）"
            assert info["display"] != "none", "正文区本身不该被藏起来（它常态就显示 -）"
        finally:
            page.evaluate("() => closeModal()")


class TestAddTagDialogFollowsTheReference:
    """「添加标签」是**二级弹窗**：三列 选择标签分类 / 选择标签 / 已选标签 + 底部 取消 确定。

    参考站实测如此（`el-dialog label-dialog`）。这里守三件：
    ① 三列与底部按钮；② 分类切换会过滤标签；③ 保存时**必须回填**摘要与实体。
    """

    def test_three_columns_and_footer(self, browser_page):
        page, _errors = browser_page
        info = page.evaluate(
            """async () => {
                if (typeof flAddTag !== 'function') return { missing: true };
                tcItems = [{ id: 1, name: '经济' }, { id: 2, name: '计算机' }];
                tgItems = [{ id: 11, name: '财报', category_id: 1 },
                           { id: 12, name: '并购', category_id: 1 },
                           { id: 13, name: 'AI', category_id: 2 }];
                flItems = [{ id: 9101, file_name: 'a.doc', summary: '原摘要', persons: '张三',
                             organizations: '甲公司', events: '签约', tags: [], tag_ids: [11],
                             parsed_chars: 3, has_original: true }];
                await flAddTag(9101);
                const cols = [...document.querySelectorAll('#modalBody .flt-col')].map(c => ({
                    hd: ((c.querySelector('.flt-hd') || {}).textContent || '').trim(),
                    items: [...c.querySelectorAll('.flt-item, .pill')].map(i => i.textContent.trim())
                }));
                return {
                    missing: false,
                    title: document.getElementById('modalTitle').textContent,
                    cols,
                    foot: document.getElementById('modalFoot').innerText.replace(/\s+/g, ' ').trim(),
                };
            }"""
        )
        try:
            assert not info["missing"], "页面上没有 flAddTag"
            assert info["title"] == "添加标签", f"标题是 {info['title']!r}"
            assert [c["hd"] for c in info["cols"]] == ["选择标签分类", "选择标签", "已选标签"], (
                f"三列不对：{[c['hd'] for c in info['cols']]}"
            )
            cats = info["cols"][0]["items"]
            assert cats[0] == "全部" and "经济" in cats and "计算机" in cats, f"分类列不对：{cats}"
            assert len(info["cols"][1]["items"]) == 3, f"标签列应列出全部 3 个：{info['cols'][1]['items']}"
            assert "财报" in info["cols"][2]["items"], (
                f"已选标签没按 tag_ids 回填：{info['cols'][2]['items']}"
            )
            assert "取消" in info["foot"] and "确定" in info["foot"], f"底部按钮不对：{info['foot']}"
        finally:
            page.evaluate("() => closeModal()")

    def test_switching_category_filters_the_middle_column(self, browser_page):
        page, _errors = browser_page
        items = page.evaluate(
            """async () => {
                tcItems = [{ id: 1, name: '经济' }, { id: 2, name: '计算机' }];
                tgItems = [{ id: 11, name: '财报', category_id: 1 },
                           { id: 13, name: 'AI', category_id: 2 }];
                flItems = [{ id: 9102, file_name: 'a.doc', summary: '', persons: '',
                             organizations: '', events: '', tags: [], tag_ids: [],
                             parsed_chars: 0, has_original: false }];
                await flAddTag(9102);
                flAddTagCat('2');
                return [...document.querySelectorAll('#fltTags .flt-item')].map(i => i.textContent.trim());
            }"""
        )
        try:
            assert items == ["AI"], f"切到「计算机」后中列应只剩 AI：{items}"
        finally:
            page.evaluate("() => closeModal()")

    def test_saving_refills_the_parsed_fields(self):
        """PUT 是**无条件覆盖**：只带 tag_ids 会把摘要与实体清空（R223 同类坑）。"""
        body = _read_index()
        body = body[body.index("window.flAddTagSave=async id=>{") :]
        body = body[: body.index("\n};") + 3]
        for key in ("summary:f.summary", "events:f.events", "persons:f.persons",
                    "organizations:f.organizations", "tag_ids:[...fltSel]"):
            assert key in body, f"保存时没回填 {key} —— 改个标签会把解析结果清空"


class TestModelFormControlsFollowE08:
    """参考站 E-08 第二屏实测的控件形态：

    权限是 `el-radio ×2`（各带一句说明「仅当前用户使用」/「所有用户都可使用，不能编辑」）、
    是否监控是 `el-switch`、上下文长度与上下文字数是**同一行两格各 144 宽**、
    模型名称带 `0 / 64` 计数（maxlength=64）。
    """

    def test_radios_switch_inline_lengths_and_counter(self, browser_page):
        page, _errors = browser_page
        info = page.evaluate(
            """() => {
                if (typeof mpForm !== 'function') return { missing: true };
                const host = document.createElement('div');
                host.innerHTML = mpForm(null);
                const radios = [...host.querySelectorAll('input[name="mpfVisibility"]')];
                const mon = host.querySelector('#mpfMonitor');
                const len = host.querySelector('#mpfCtxLen');
                const words = host.querySelector('#mpfCtxWords');
                const nameEl = host.querySelector('#mpfName');
                return {
                    missing: false,
                    radios: radios.map(r => r.value),
                    radioTexts: radios.map(r => (r.closest('.rd') || r.parentElement)
                        .textContent.replace(/\\s+/g, ' ').trim()),
                    monitorTag: mon ? mon.tagName : null,
                    monitorClass: mon ? String(mon.className) : null,
                    sameRow: !!(len && words && len.parentElement === words.parentElement),
                    lenW: len ? len.style.width : null,
                    cnt: ((host.querySelector('#mpfNameCnt') || {}).textContent || '').trim(),
                    maxlen: nameEl ? nameEl.getAttribute('maxlength') : null,
                };
            }"""
        )
        assert not info["missing"], "页面上没有 mpForm"
        assert info["radios"] == ["private", "public"], (
            f"权限应是两枚 radio（私有/公用）：{info['radios']}"
        )
        assert "仅当前用户使用" in info["radioTexts"][0], (
            f"私有的说明文案不对：{info['radioTexts'][0]!r}"
        )
        assert "所有用户都可使用，不能编辑" in info["radioTexts"][1], (
            f"公用的说明文案不对：{info['radioTexts'][1]!r}"
        )
        assert info["monitorTag"] == "BUTTON", "是否监控要是开关（参考站 el-switch），不是 checkbox"
        assert "wr-toggle" in info["monitorClass"], f"监控开关的样式类不对：{info['monitorClass']}"
        assert info["sameRow"], "上下文长度与上下文字数应在同一行（参考站两格各 144 宽）"
        assert info["lenW"] == "144px", f"上下文长度输入框宽应为 144px：{info['lenW']}"
        assert info["cnt"] == "0 / 64", f"名称计数初始应为 0 / 64：{info['cnt']!r}"
        assert info["maxlen"] == "64", f"名称应有 maxlength=64：{info['maxlen']}"
