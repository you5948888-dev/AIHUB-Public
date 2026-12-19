"""浏览器尺子的第三态：浏览器栈不可用时必须是「无环境」(4)，不是「失败」(1)（第 78 轮）。

## 缺陷形态（本轮实测）

20 把浏览器验收尺子（19 个 `verify_ui_*.py` + `scripts/check_clipped_content.py`）
原先都在**模块顶层**写：

    from playwright.sync_api import sync_playwright

浏览器栈没装时，ImportError 在**导入期**抛出，解释器给的退出码是 **1** ——
与「尺子真的量到了缺陷」**完全同形**。而两者的修法完全相反：前者去装浏览器，
后者去修布局。共享尺子 `scripts/_ui_ruler.py` 里的 `EXIT_NO_ENV = 4` 早就定义好了，
却**从来没有在这些尺子上出现过**（第 66 轮只修了 `check_list_contract.py` 一把）。

## 本组守卫钉四件事

1. **接线**（静态）：每把尺子都走 `load_playwright()`，且 20 个文件里
   **顶层**不再有裸 `from playwright … import`；
2. **真会返回 4**（行为）：在「import playwright 必失败」的合成环境里真跑，
   退出码必须 4、输出必须含「无环境」、且**不得**有 Traceback；
3. **起不来也是 4**（第 79 轮，行为）：在「import 成功、`launch()` 必抛错」的
   合成环境里真跑，退出码同样必须是 4 —— 「装了 playwright 却没装 Chromium」
   不许与「尺子量到了缺陷」同形；
4. **名单不漏**（覆盖）：`scripts/` 下凡是提到 `sync_playwright` 或
   `browser_stack(` 的文件都必须在 `BROWSER_RULERS` 名单里 ——
   新增一把没接线的尺子会红。

## 第 79 轮补上「浏览器起不来」这条通路

第 78 轮只堵住了 **import 期**。装了 playwright 却没
`playwright install chromium` 时：`import playwright` **成功**，第 78 轮那条
导入期守卫整条走不到；`p.chromium.launch(...)` 抛
`Error: Executable doesn't exist ...`，异常在模块体 / `main()` 里炸开
→ 解释器给的退出码**还是 1**（第 79 轮取证：4/4 脚本实测 rc=1）。

本轮把 20 把尺子的 `with sync_playwright() as p:` 统一换成
`with browser_stack(尺子) as p:`（`scripts/_ui_ruler.py`，兜 start 与 launch
两处、**不包 with 正文**），并在这里补两条守卫：

* `test_it_opens_the_browser_through_the_shared_manager`（接线）；
* `test_a_broken_browser_is_also_no_env`（行为，用「launch 必抛错」的桩包）。

## 为什么用「桩包」而不是环境开关

第 2、3 条都要求**确定性**：本地没装 playwright、CI 装了 —— 两种环境的判定
必须一致。做法是在临时目录里造一个 `playwright` 包：

* 第 2 条：`import` 就 `raise ImportError`；
* 第 3 条：`import` 正常，但 `sync_playwright().start().chromium.launch()`
  `raise` 一个 `Error("Executable doesn't exist …")`。

把它放在 `PYTHONPATH` 最前面（排在 site-packages 之前，装了也挡得住）。
好处是**生产代码里没有测试开关**：真实代码路径（`load_playwright` 的
`except ImportError`、`browser_stack` 的 launch 兜底）被真的走到。
判据同「哨兵值必须挑别处没有的」。
"""

from __future__ import annotations

import ast
import contextlib
import http.server
import os
import re
import subprocess
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(ROOT))

from scripts._ui_ruler import child_pythonpath  # noqa: E402

#: 20 把浏览器尺子（第 78 轮实点：19 个 `verify_ui_*.py` + `check_clipped_content.py`）。
#: **必须与磁盘上真实存在的、提到 `sync_playwright` 的文件逐个对齐** ——
#: 由 `test_register_matches_the_files_on_disk` 反向钉住。
BROWSER_RULERS = (
    "check_clipped_content.py",
    "verify_ui_admin.py",
    "verify_ui_agents.py",
    "verify_ui_async.py",
    "verify_ui_auth.py",
    "verify_ui_content.py",
    "verify_ui_deeplink.py",
    "verify_ui_editor.py",
    "verify_ui_evaluation.py",
    "verify_ui_formats.py",
    "verify_ui_iq.py",
    "verify_ui_kb_refresh.py",
    "verify_ui_models.py",
    "verify_ui_narrow.py",
    "verify_ui_permissions.py",
    "verify_ui_ppt.py",
    "verify_ui_reflection.py",
    "verify_ui_tracing.py",
    "verify_ui_walk.py",
    "verify_ui_workflow.py",
)


def _source(name: str) -> str:
    return (SCRIPTS / name).read_text(encoding="utf-8")


#: 真在**代码位置**调用的三个入口 —— 用来认「这个文件是不是一把浏览器尺子」。
#: `load_playwright`（第 78 轮）/ `sync_playwright`（老写法）/ `browser_stack`（第 79 轮）。
_BROWSER_BOOTSTRAP_CALLS = frozenset({"load_playwright", "sync_playwright", "browser_stack"})


def _is_browser_ruler(p: Path) -> bool:
    """磁盘上这个文件算不算「一把浏览器尺子」。

    判据走 **AST**，不看字符串字面量 —— 这是被实测逼出来的：第 79 轮给
    `scripts/check_guards_mutation.py` 加了两条变异（M504/M505），它们的
    `old`/`new` 里**引用了别处的代码原文**（`sync_playwright()`、
    `browser_stack(_RULER)`），纯字符串判据当场把「变异目录」误判成一把尺子，
    全量回归因此红了一条。**误报比漏报更危险**（本仓吃过好几次亏，见 §5.14）。

    改看真实代码位置后，「有没有走共享入口」这件事反而判得更准：

      · 真 `import` 了 `playwright*`；或
      · 真的**调用**了 `load_playwright` / `sync_playwright` / `browser_stack`。

    放在**模块级**而不是塞进测试方法里：`check_guard_targets_exist.py` 会把
    「嵌套函数里的读取处」数两遍（它按 `ast.walk` 逐个 FunctionDef 扫，嵌套的
    那个会被内外各扫一次），而这个文件那 2 处「判不了」是 R78 登记在
    `MAX_UNRESOLVED` 上的实测值 —— 放模块级就不多不少，不必去动那个上限。
    """
    try:
        tree = ast.parse(p.read_text(encoding="utf-8"))
    except SyntaxError:
        return False
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if (node.module or "").split(".")[0] == "playwright":
                return True
        elif isinstance(node, ast.Import):
            if any(a.name.split(".")[0] == "playwright" for a in node.names):
                return True
        elif isinstance(node, ast.Call):
            fn = node.func
            name = fn.id if isinstance(fn, ast.Name) else getattr(fn, "attr", "")
            if name in _BROWSER_BOOTSTRAP_CALLS:
                return True
    return False


#: 「20 把尺子都走了共享的 browser_stack」的接线判据（第 79 轮）。
#: 用正则而不是子串 —— `browser_stack(` 出现在注释里不算数。
_WITH_BROWSER_STACK = re.compile(r"with\s+browser_stack\(\s*[\w]+\s*\)\s+as\s+\w+:")

#: 「服务没起」用的地址：**保证解析不了的域名**（RFC 2606 保留 `.invalid`）。
#:
#: 用途（第 87 轮 M502）：把「服务那半边」也换成不满足，两条无环境通路在**输出措辞**
#: 上就能分辨 —— 那条 `if _PW_NO_ENV:` 守卫活着时会**先**声明「浏览器栈不可用」，
#: 绝不会去探服务；被写成恒假时才会直奔服务预检、理由是「服务未就绪」。两者都是 4，
#: 所以只看退出码分辨不了（M502 正是这么漏掉的）。
DEAD_BASE = "http://af-service-down.invalid"

#: 「装了 playwright 却没装 Chromium」的桩包（第 79 轮）：
#: `import` 正常，但 `sync_playwright().start().chromium.launch()` 必抛错。
#: 消息刻意与 Playwright 真实报错一致（`Executable doesn't exist`）。
_BROKEN_STUB_SYNC_API = '''\
"""第 79 轮桩包：import 成功、launch 必抛错（模拟未 playwright install chromium）。"""


class Error(Exception):
    pass


class _Chromium:
    def launch(self, *args, **kwargs):
        raise Error(
            "Executable doesn't exist at "
            "C:/ms-playwright/chromium-1124/chrome-win/chrome.exe "
            "（模拟：未执行 playwright install chromium）"
        )


class _Playwright:
    chromium = _Chromium()

    def stop(self):
        pass


class _Starter:
    def start(self):
        return _Playwright()


def sync_playwright():
    return _Starter()
'''


def _top_level_playwright_imports(src: str) -> list[int]:
    """返回**顶层**裸 `import playwright` 的行号。

    只看 AST 里 `col_offset == 0` 的 `Import` / `ImportFrom` —— 这样既能抓到
    「还在顶层 import」，又**不会**把 `_ui_ruler.load_playwright()` 函数体里
    那一句（第 78 轮刻意保留、也是全仓唯一的 playwright import）误报成缺陷。
    **误报比漏报更危险**：本仓为此吃过好几次亏（见 §5.14）。
    """
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return []
    bad: list[int] = []
    for node in tree.body:
        if isinstance(node, ast.ImportFrom):
            mod = (node.module or "").split(".")[0]
            if mod == "playwright":
                bad.append(node.lineno)
        elif isinstance(node, ast.Import):
            if any(a.name.split(".")[0] == "playwright" for a in node.names):
                bad.append(node.lineno)
    return bad


def _blocked_playwright_env(tmp_path: Path) -> dict:
    """造一个「import 就抛 ImportError」的 playwright 桩包，排在 `PYTHONPATH` 最前。"""
    pkg = tmp_path / "stub" / "playwright"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text(
        "raise ImportError('模拟：未安装 playwright（第 78 轮守卫）')\n", encoding="utf-8"
    )
    env = dict(os.environ)
    # 第 145 轮全量跑抓到：Windows 上子进程往**管道**写 traceback 时按本地代码页
    # （本机 cp936）编码，而父进程按 utf-8 解码 —— 桩包里那句中文于是变成乱码，
    # 「报错的不是我们的桩包」看着像桩坏了，其实是尺子自己没定编码。
    # 显式把子进程的文本流钉成 utf-8（与父进程 encoding="utf-8" 同口径）。
    env["PYTHONIOENCODING"] = "utf-8"
    # 依赖口径照抄调用方那一份（`child_pythonpath()`，第 81 轮）：原先写 `str(ROOT)`
    # 会丢掉调用方的 `.pylibs`，托管解释器下子进程 `import httpx` 就崩成 rc=1。
    env["PYTHONPATH"] = os.pathsep.join([str(tmp_path / "stub"), child_pythonpath()])
    return env


def _broken_browser_env(tmp_path: Path) -> dict:
    """造一个「import 成功、`launch()` 必抛错」的 playwright 桩包（第 79 轮）。

    与 `_blocked_playwright_env` 的区别只有一个：这次 import **不**失败，
    失败的是**开浏览器**那一步 —— 正是第 79 轮要覆盖的那半条通路。
    """
    pkg = tmp_path / "stub79" / "playwright"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "sync_api.py").write_text(_BROKEN_STUB_SYNC_API, encoding="utf-8")
    env = dict(os.environ)
    # 同 `_blocked_playwright_env`：依赖口径照抄调用方那一份（第 81 轮）。
    env["PYTHONPATH"] = os.pathsep.join([str(tmp_path / "stub79"), child_pythonpath()])
    return env


def _run(script: str, env: dict, *args: str):
    proc = subprocess.run(
        [sys.executable, str(SCRIPTS / script), *args],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
        encoding="utf-8",
        errors="replace",
    )
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


class _HealthHandler(http.server.BaseHTTPRequestHandler):
    """只回 200 的假 `/health` —— 让服务预检放行（第 82 轮）。"""

    def do_GET(self):  # noqa: N802
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"status":"ok"}')

    def log_message(self, *args):  # 静音，免得刷屏
        pass


@contextlib.contextmanager
def _live_health_service():
    """起一个只回 200 的假服务，把**服务那半边**先满足（第 82 轮）。

    为什么必须这样：第 80/82 轮之后，**所有**浏览器尺子都**先做服务预检、再开浏览器**
    （`require_service`）。而第 79 轮那条「浏览器起不来 → 4」的判据要覆盖的是
    `browser_stack` 的 launch 兜底 —— 若服务没起，流程在预检处就退出，**走不到 launch**，
    那条判据就退化成「服务没起 → 4」（**又一次「测了个寂寞」**）。
    所以这里必须**只让「浏览器起不来」这一半不满足**，服务那半边要放行。

    回的是 `BaseHTTPRequestHandler` 的默认 200：`require_service` 只认「探不通」，
    200/500 都算「目标在」，所以随便回什么状态都行。
    """
    srv = http.server.HTTPServer(("127.0.0.1", 0), _HealthHandler)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        yield f"http://127.0.0.1:{srv.server_port}"
    finally:
        srv.shutdown()
        th.join(timeout=5)


class TestEveryBrowserRulerIsWired:
    def test_register_matches_the_files_on_disk(self):
        """名单必须与「真的提到 `sync_playwright` 的文件」逐个对齐。

        这一条是**覆盖**判据：新增一把浏览器尺子却忘了接线或登记 → 红。
        少登记一个，等于「没接线的尺子」在名单外静默存在。
        """
        # `_ui_ruler.py` 是**定义**加载器的那个文件 —— 全仓唯一合法保留
        # `sync_playwright` import 的地方（在函数体内），它必然命中，
        # 但它是「尺子的零件」不是「一把尺子」，故排除。
        on_disk = sorted(
            p.name
            for p in SCRIPTS.glob("*.py")
            if p.name != "_ui_ruler.py" and _is_browser_ruler(p)
        )
        only_disk = sorted(set(on_disk) - set(BROWSER_RULERS))
        only_list = sorted(set(BROWSER_RULERS) - set(on_disk))
        assert on_disk == sorted(BROWSER_RULERS), (
            f"名单与磁盘对不上：只在磁盘 {only_disk} · 只在名单 {only_list}"
        )

    @pytest.mark.parametrize("name", BROWSER_RULERS)
    def test_it_uses_the_shared_loader(self, name):
        src = _source(name)
        assert "load_playwright" in src, f"{name} 没有走共享的 load_playwright()"
        assert "_PW_NO_ENV" in src, f"{name} 没有接住「浏览器栈不可用」的理由"
        assert "mark_no_env(_PW_NO_ENV)" in src, (
            f"{name} 没有把「浏览器栈不可用」声明成无环境（会退回与真失败同码）"
        )

    @pytest.mark.parametrize("name", BROWSER_RULERS)
    def test_no_top_level_playwright_import(self, name):
        bad = _top_level_playwright_imports(_source(name))
        assert not bad, (
            f"{name} 还在顶层 import playwright（行 {bad}）—— "
            "浏览器栈没装时会在**导入期**崩成退出码 1"
        )

    @pytest.mark.parametrize("name", BROWSER_RULERS)
    def test_it_opens_the_browser_through_the_shared_manager(self, name):
        """20 把尺子都必须走 `with browser_stack(...) as x:`（第 79 轮）。

        为什么这条**接线**要单独钉：`browser_stack` 是「浏览器起不来 →
        退出码 4」的**唯一**通路。哪把尺子漏了，它就退回「起不来 → 崩成 1」，
        与「尺子量到了缺陷」同形 —— 而且这个缺口**不会**被上面那条
        `load_playwright` 检查（只查 import 期）抓到。
        """
        src = _source(name)
        assert _WITH_BROWSER_STACK.search(src), (
            f"{name} 没有走共享的 browser_stack()（浏览器**起不来**时会崩成退出码 1）"
        )
        assert "with sync_playwright()" not in src, (
            f"{name} 还留着裸的 `with sync_playwright()` —— 请改成 `with browser_stack(...)`"
        )


class TestTheLoaderItself:
    def test_it_returns_a_reason_instead_of_raising(self, monkeypatch):
        """`load_playwright` 的契约：不可用 → `(None, 理由)`，**绝不**抛异常。

        用 `sys.modules[...] = None` 模拟「导入必失败」——这是导入机制自身
        支持的形态（`import of X halted; None in sys.modules`），
        不需要在生产代码里留开关。
        """
        from scripts import _ui_ruler as m

        monkeypatch.setitem(sys.modules, "playwright.sync_api", None)
        monkeypatch.setitem(sys.modules, "playwright", None)
        fn, reason = m.load_playwright()
        assert fn is None, "不可用时不该返回可调用的东西"
        assert reason and "playwright" in reason.lower(), (
            f"理由里没有可读的内容：{reason!r}（空理由会让调用方的 `if _PW_NO_ENV` 静默失效）"
        )

    def test_the_hint_tells_the_user_what_to_do(self):
        """「无环境」的理由必须给出**下一步动作**，不能只说「失败了」。"""
        from scripts import _ui_ruler as m

        assert "pip install playwright" in m.BROWSER_STACK_HINT


class TestTheNoEnvPathIsActuallyTaken:
    """端到端：浏览器栈不可用时，尺子必须给退出码 4，而不是 1。"""

    def test_the_stub_really_blocks_the_import(self, tmp_path):
        """先证明**合成环境本身有效**，否则下面的「4」可能只是因为别的错。

        判据同「尺子自己得先被量过」：桩包若挡不住（例如 CI 上装了 playwright
        而 `PYTHONPATH` 没排在最前），整组行为断言就退化成「测了个寂寞」。
        """
        env = _blocked_playwright_env(tmp_path)
        proc = subprocess.run(
            [sys.executable, "-c", "import playwright"],
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            encoding="utf-8",
            errors="replace",
        )
        assert proc.returncode != 0, "桩包没挡住 playwright 的导入 —— 合成环境无效"
        assert "模拟：未安装 playwright" in (proc.stderr or ""), (
            f"报错的不是我们的桩包：{(proc.stderr or '')[-300:]}"
        )

    def test_the_broken_stub_really_breaks_the_launch(self, tmp_path):
        """同上一跳的判据：先证明**「起不来」这个合成环境本身有效**（第 79 轮）。

        桩包必须让 `import` 成功、`launch()` 抛错。若它连 launch 都不抛
        （例如 `PYTHONPATH` 没排在最前、真实的 playwright 被用上了），
        下面那条「起不来 → 4」的行为断言就退化成「测了个寂寞」。
        """
        env = _broken_browser_env(tmp_path)
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                "from playwright.sync_api import sync_playwright\n"
                "sync_playwright().start().chromium.launch()\n",
            ],
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            encoding="utf-8",
            errors="replace",
        )
        assert proc.returncode != 0, "桩包的 launch 居然没抛错 —— 合成环境无效"
        blob = (proc.stdout or "") + (proc.stderr or "")
        assert "Executable doesn't exist" in blob, f"报错的不是我们的桩包：{blob[-300:]}"

    @pytest.mark.parametrize(
        ("script", "shape", "reason_contains"),
        [
            ("check_clipped_content.py", "main() 形态", ""),
            ("verify_ui_reflection.py", "模块体形态", "浏览器起不来"),
            ("verify_ui_async.py", "main() 形态且 import 在函数内", "浏览器起不来"),
        ],
    )
    def test_a_broken_browser_is_also_no_env(self, tmp_path, script, shape, reason_contains):
        """装了 playwright 却**起不来**浏览器：也是 4，绝不是「失败」（第 79 轮）。

        `reason_contains` 传空串的（clipped）不锁具体措辞：它在本机存在 Chromium
        时走的是 launch 兜底，在没装 Chromium 的机器上走的是它自己那条
        「找不到 Chromium」预检 —— 两条都该是 4，但措辞不同。

        **第 82 轮**：所有浏览器尺子现在**先做服务预检**（`require_service`）。
        若不把「服务那半边」放行，流程会在预检处退出、**走不到 launch 兜底**，
        这条判据就退化成「服务没起 → 4」（又一次「测了个寂寞」）。
        故这里用 `_live_health_service()` 起一个只回 200 的假服务并指给它，
        **只让「浏览器起不来」这一半不满足**。
        """
        with _live_health_service() as base:
            env = _broken_browser_env(tmp_path)
            env["AF_BASE"] = base
            # async 那把的 BASE 只认 `sys.argv[1]`（**不读** AF_BASE），故单独传位置参数。
            args = (base,) if script == "verify_ui_async.py" else ()
            rc, out = _run(script, env, *args)
        assert rc == 4, f"{script}（{shape}）应为 4（无环境），实际 {rc}\n{out[-800:]}"
        assert "无环境" in out, f"{script} 没有把「无环境」这四个字打出来\n{out[-800:]}"
        if reason_contains:
            assert reason_contains in out, (
                f"{script} 的理由不是「{reason_contains}」—— 说明没走到 launch 兜底\n{out[-800:]}"
            )
        assert "Traceback" not in out, f"{script} 还是把 traceback 抛出来了\n{out[-800:]}"

    @pytest.mark.parametrize(
        ("script", "shape"),
        [
            ("check_clipped_content.py", "main() 形态"),
            ("verify_ui_reflection.py", "模块体形态"),
            ("verify_ui_async.py", "main() 形态且 import 在函数内"),
        ],
    )
    def test_it_returns_no_env_without_a_browser_stack(self, tmp_path, script, shape):
        """浏览器栈不可用 → 4，且**理由必须说成浏览器**（第 87 轮补牙）。

        为什么只看退出码不够：第 79 轮之后每把尺子都还有 `browser_stack` 这条
        **兜底**通路 —— 它内部会再 `load_playwright()` 一次并 `mark_no_env`。
        于是把 `if _PW_NO_ENV:` 那条显式守卫写成**恒假**（变异 M502），尺子照样返回 4，
        只看 rc 的判据会漏掉。（第 87 轮实测：M502 原先「被抓住」只是因为合成环境
        缺 `.pylibs` 时子进程在 `import httpx` 处崩成 1 —— 属于**误抓**，不是这条
        守卫有牙。修好 env 口径后它就露出来了。）

        换成死地址（`DEAD_BASE`）后两条通路分得开：守卫活着 → **先**声明「浏览器栈
        不可用」，不会去探服务；守卫恒假 → 直奔服务预检，理由是「服务未就绪」。
        判据据此**要求浏览器的措辞、且不许出现服务措辞**。
        """
        env = _blocked_playwright_env(tmp_path)
        env["AF_BASE"] = DEAD_BASE
        # async 那把的 BASE 只认 `sys.argv[1]`（**不读** AF_BASE），故单独传位置参数。
        args = (DEAD_BASE,) if script == "verify_ui_async.py" else ()
        rc, out = _run(script, env, *args)
        assert rc == 4, f"{script}（{shape}）应为 4（无环境），实际 {rc}\n{out[-800:]}"
        assert "无环境" in out, f"{script} 没有把「无环境」这四个字打出来\n{out[-800:]}"
        assert "Traceback" not in out, f"{script} 还是把 traceback 抛出来了\n{out[-800:]}"
        assert "服务未就绪" not in out, (
            f"{script}（{shape}）浏览器不可用却被说成了「服务没起」—— 说明那条 "
            f"`if _PW_NO_ENV:` 守卫没生效（第 87 轮 M502 的牙在这里）\n{out[-800:]}"
        )
        assert "浏览器栈不可用" in out or "找不到 Chromium" in out, (
            f"{script}（{shape}）没有把「浏览器栈不可用」声明出来\n{out[-800:]}"
        )


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
