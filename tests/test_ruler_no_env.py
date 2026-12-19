"""「无环境」是第三种状态（第 66 轮）。

**起因（实测）**：横向存量排查时没起服务，结果

    check_list_contract     rc=1  尺子判定：失败
    check_clipped_content   rc=1  （直接抛 Playwright traceback）

两条都不是「被测对象有毛病」，而是**根本没量成**。`_ui_ruler.py` 里
`EXIT_NO_ENV = 4` 早就定义了，却**从来没有被返回过** —— 尺子没法声明
「这次没环境」。后果很实在：

- 「没起服务」与「真读不到 OpenAPI」在退出码上同形，**修法完全相反**
  （去起服务 vs 去修接口）；
- 没起服务时 25 个接口全报「请求失败」，一个**假失败潮**会训练所有人
  忽略退出码 1 —— 这比漏报更伤。

本组守卫钉住四件事：
① `mark_no_env()` 真的把判定与退出码变成「无环境 / 4」；
② 它的优先级**高于**「有失败」与「没量」（没量成谈不上好坏）；
③ 判定档与退出码的映射表是**闭合**的（新增档忘了加映射会 KeyError）；
④ 「连不上」的识别**认类型也认平台文案**，且不会把普通错误也认成连不上。

## 第 80 轮：补上「**服务没起**」这条通路（本文件的下半部分）

第 66 轮修完 `check_list_contract` / `check_clipped_content` 两把之后，
**浏览器尺子这一族还有 10 把漏着**，而且是两种错法：

* 6 把（`agents` / `content` / `models` / `ppt` / `tracing` / `workflow`）
  连不上时 `print("服务未就绪…")` + **`return 2`** —— 而 `2` 是
  `EXIT_SELF_CHECK_FAILED` 的码，语义是「**尺子自检失败**，数字不可采信」，
  张冠李戴：这是「没量成」，不是「尺子坏了」；
* 3 把（`auth` / `iq` / `permissions`）**压根没有预检**，第一个请求就把
  httpx 的 `ConnectError` 抛出去 → 解释器给的退出码 **1**，与
  「尺子真的量到了缺陷」同形；
* `verify_ui_walk.py` 那份退出码是对的（4），但**绕过了尺子**（不 `mark_no_env`、
  不打汇总行）—— 「没量成」没被**声明**出来，映射又多了一处自己写的来源。

修法是共享入口 `_ui_ruler.require_service()`。本文件补两条守卫：
静态（这 10 把都走它、都不再有 `return 2`）与行为（**把浏览器栈装成可用**、
把服务指到死端口，退出码必须 4 —— 否则「没量成」又和「被测对象有毛病」同形）。
"""

from __future__ import annotations

import ast
import io
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from scripts._ui_ruler import (  # noqa: E402
    EXIT_FOR_VERDICT,
    EXIT_NO_ENV,
    EXIT_OK,
    VERDICT_NO_ENV,
    VERDICT_PASS,
    Ruler,
    child_pythonpath,
)


class TestNoEnvIsAThirdState:
    def test_mark_no_env_changes_verdict_and_exit(self):
        r = Ruler("probe", min_checks=1)
        r.check(True, "一条会通过的断言")
        assert r.verdict() == VERDICT_PASS
        assert EXIT_FOR_VERDICT[r.verdict()] == EXIT_OK

        r.mark_no_env("连不上 127.0.0.1:8098")
        assert r.verdict() == VERDICT_NO_ENV
        assert EXIT_FOR_VERDICT[r.verdict()] == EXIT_NO_ENV == 4

    def test_no_env_beats_failures(self):
        """没量成时谈不上「失败」—— 假失败潮会训练人忽略退出码。"""
        r = Ruler("probe", min_checks=1)
        for i in range(5):
            r.check(False, f"假失败{i}")
        assert r.verdict() == "失败"
        r.mark_no_env("服务没起")
        assert r.verdict() == VERDICT_NO_ENV, "无环境被失败压过了"
        assert EXIT_FOR_VERDICT[r.verdict()] == 4

    def test_no_env_beats_not_measured(self):
        """一条都没量到 + 无环境 → 无环境（前者只是后者的后果）。"""
        r = Ruler("probe", min_checks=10)
        assert r.verdict() == "没量"
        r.mark_no_env("浏览器起不来")
        assert r.verdict() == VERDICT_NO_ENV

    def test_finish_prints_the_reason(self, capsys):
        r = Ruler("probe", min_checks=1)
        r.mark_no_env("连不上 127.0.0.1:8098")
        rc = r.finish()
        out = capsys.readouterr().out
        assert rc == 4, f"退出码应为 4，实际 {rc}"
        assert "无环境" in out
        assert "127.0.0.1:8098" in out, "没有把理由打出来"
        assert "不要读成" in out, "没有提醒不要把无环境读成缺陷"

    def test_every_verdict_has_an_exit_code(self):
        """映射表必须闭合 —— 新增判定档忘了加映射会 KeyError。"""
        from scripts import _ui_ruler as m

        verdicts = {
            m.VERDICT_PASS, m.VERDICT_FAIL, m.VERDICT_NOT_MEASURED,
            m.VERDICT_FLOOR_STALE, m.VERDICT_NO_ENV,
        }
        assert verdicts <= set(EXIT_FOR_VERDICT), (
            f"这些判定档没有退出码：{verdicts - set(EXIT_FOR_VERDICT)}"
        )
        assert len(set(EXIT_FOR_VERDICT.values())) == len(EXIT_FOR_VERDICT), (
            "退出码有重复 —— 两档同码就无法区分"
        )


class TestConnectionRefusedIsRecognised:
    def _f(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        import check_list_contract as m

        return m._is_connection_refused

    def test_recognises_httpx_connect_error(self):
        f = self._f()

        class ConnectError(Exception):
            pass

        assert f(ConnectError("something")) is True

    def test_recognises_windows_refused_text(self):
        """Windows 上的文案是 `[WinError 10061] 由于目标计算机积极拒绝...`。"""
        f = self._f()
        exc = Exception("[WinError 10061] 由于目标计算机积极拒绝，无法连接。")
        assert f(exc) is True
        assert f(Exception("connection refused")) is True

    def test_does_not_swallow_other_errors(self):
        """普通错误**不许**被认成「无环境」—— 那会把真缺陷藏起来。"""
        f = self._f()
        assert f(ValueError("OpenAPI 里没有 paths")) is False
        assert f(KeyError("total")) is False
        assert f(Exception("HTTP 500")) is False


class TestTheTwoRulersActuallyReturnFour:
    """端到端：把 BASE 指到一个没人监听的端口，两把尺子都必须给 4。"""

    DEAD = "http://127.0.0.1:59999"

    def _run(self, script: str, *args):
        env = dict(os.environ)
        # 依赖口径照抄本进程那一份（`child_pythonpath()`，第 81 轮）——
        # 原先写死 `ROOT/.pylibs`（cp313），换解释器后子进程在**导入期**崩，
        # 崩掉会被读成 rc=1「真有毛病」，这条用例就变成了量自己的口径。
        env["PYTHONPATH"] = child_pythonpath()
        env["AF_BASE"] = self.DEAD
        proc = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / script), *args],
            cwd=str(ROOT), env=env, capture_output=True, text=True,
            timeout=180, encoding="utf-8", errors="replace",
        )
        return proc.returncode, (proc.stdout or "") + (proc.stderr or "")

    def test_list_contract_says_no_env(self):
        rc, out = self._run("check_list_contract.py")
        assert rc == 4, f"应为 4（无环境），实际 {rc}\n{out[-800:]}"
        assert "无环境" in out
        assert "请先起服务" in out, "没有告诉使用者怎么办"

    def test_clipped_content_says_no_env(self):
        rc, out = self._run("check_clipped_content.py")
        assert rc == 4, f"应为 4（无环境），实际 {rc}\n{out[-800:]}"
        assert "无环境" in out
        assert "Traceback" not in out, "还是把 traceback 抛出来了"


class TestTheSourceKeepsTheBehaviour:
    def test_both_rulers_call_mark_no_env(self):
        for script in ("check_list_contract.py", "check_clipped_content.py"):
            src = io.open(ROOT / "scripts" / script, encoding="utf-8").read()
            assert "mark_no_env(" in src, f"{script} 没有声明无环境的能力"

    def test_clipped_min_checks_has_one_source(self):
        """`MIN_CHECKS` 抽成常量后，全文件**只有一处** `Ruler(...)` 构造。

        **第 78 轮把它从 2 处收紧到 1 处**：原先「正常路径」与「连不上服务」
        各构造一次 —— 两处就是两个来源，迟早分叉。三条无环境通路
        （浏览器栈没装 / 找不到 Chromium / 连不上服务）合并到 `main()` 开头后，
        构造点只剩一个，判据也随之从「都用同一个常量」升级成「只有一个来源」。

        **用 AST 数真实调用点，不要用字符串匹配**：文档串与注释里就写着
        「下限 `min_checks=3` 是 record() 的实际调用次数」——
        注释里的提及会把断言判负（第 39 轮 `check_static_guard_teeth.py`
        的同一个坑）。过滤 `#` 也不够：**文档串不是 `#` 注释**。
        """
        path = ROOT / "scripts" / "check_clipped_content.py"
        src = io.open(path, encoding="utf-8").read()
        assert "MIN_CHECKS = 3" in src, "没有定义 MIN_CHECKS"

        tree = ast.parse(src)
        calls = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            fn = node.func
            if not (isinstance(fn, ast.Name) and fn.id == "Ruler"):
                continue
            for kw in node.keywords:
                if kw.arg == "min_checks":
                    calls.append(kw.value)
        assert len(calls) == 1, (
            "应只有一处 Ruler 构造（第 78 轮把三条无环境通路合并到 main() 开头），"
            f"实际 {len(calls)} 处"
        )
        for v in calls:
            assert isinstance(v, ast.Name) and v.id == "MIN_CHECKS", (
                f"构造点没用常量，而是 {ast.dump(v)} —— 迟早分叉"
            )


# --------------------------------------------------------------------------- #
# 第 80 轮：「服务没起」也是无环境（不是「失败」1，也不是「尺子坏了」2）
# --------------------------------------------------------------------------- #

#: 10 把「开浏览器之前先要连服务」的浏览器尺子（第 80 轮实点）。
SERVICE_RULERS = (
    "verify_ui_agents.py",
    "verify_ui_auth.py",
    "verify_ui_content.py",
    "verify_ui_iq.py",
    "verify_ui_models.py",
    "verify_ui_permissions.py",
    "verify_ui_ppt.py",
    "verify_ui_tracing.py",
    "verify_ui_walk.py",
    "verify_ui_workflow.py",
)

#: 「服务没起」用的地址：**保证解析不了的域名**（RFC 2606 保留 `.invalid`）。
#:
#: 为什么不指针到本机的死端口：本机（含 CI 沙箱）对**被拒的连接**要等约 2.1s
#: 才抛 `ConnectError`（实测），而 `require_service` 一次探测是 12 次紧循环 →
#: **每把尺子 25 秒**，10 把就 4 分钟（第 80 轮实测 254s，那是不可接受的门 A 开销）。
#: 换成解析不了的域名后是 **0.05s**（实测）。
#:
#: 两者走的是**同一条分支**（都抛 `httpx.ConnectError` → `require_service` 判「探不通」），
#: 所以判定不受影响；而「拒绝连接」那一支在本文件上半部分已有覆盖
#: （`check_list_contract` / `check_clipped_content` 就是打本机死端口验的）。
DEAD_BASE = "http://af-service-down.invalid"

#: 「浏览器栈装好了」的桩包（第 80 轮）：`import` 成功、`start()` 成功。
#: `launch()` **故意抛错** —— 本轮要测的失败点在**连服务**那一步，正常路径走不到
#: 开浏览器；所以万一服务预检没生效、流程继续跑到了 launch，报错文案会直接指出
#: 「服务预检没生效」，**不会伪装成「浏览器起不来 = 无环境」那种假通过**（第 79
#: 轮的桩包正好相反：那个专门让 launch 抛错来验「起不来 → 4」）。
_IDLE_BROWSER_STUB = '''\
"""第 80 轮桩包：浏览器栈「装好了」（import 成功、start() 成功）。"""


class Error(Exception):
    pass


class _Chromium:
    def launch(self, *args, **kwargs):
        raise Error("桩包：不该走到 launch —— 服务预检没生效（第 80 轮守卫）")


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


def _service_down_env(tmp_path: Path) -> dict:
    """浏览器栈「可用」+ 服务指到死端口的合成环境。"""
    pkg = tmp_path / "stub80" / "playwright"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "sync_api.py").write_text(_IDLE_BROWSER_STUB, encoding="utf-8")
    env = dict(os.environ)
    # 依赖口径照抄调用方那一份（`child_pythonpath()`，第 81 轮）——
    # 原先写 `str(ROOT)` 会**丢掉**调用方的 `.pylibs`：托管解释器下子进程走到
    # `require_service` 里 `import httpx` 就 ModuleNotFoundError → rc=1，
    # 「没量成」又与「被测对象有毛病」同形（第 87 轮门 A 实测 21 条红）。
    env["PYTHONPATH"] = os.pathsep.join(
        [str(tmp_path / "stub80"), child_pythonpath()]
    )
    env["AF_BASE"] = DEAD_BASE
    return env


def _run_in(script: str, env: dict, *args: str):
    proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / script), *args],
        cwd=str(ROOT), env=env, capture_output=True, text=True,
        timeout=180, encoding="utf-8", errors="replace",
    )
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def _code_level_returns_of_two(path: Path) -> list[int]:
    """AST 找出**真代码**里的 `return 2` 行号（不含注释与文档串）。

    为什么不能用子串匹配：本轮好几个文件的文档串与注释里**正写着**
    「不许再 `return 2`」（`test_walk_ruler.py` 第 48 轮踩过同一个坑 ——
    注释会把断言判负）。所以只看 `ast.Return` 且常量恰为 2。
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    lines: list[int] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Return)
            and isinstance(node.value, ast.Constant)
            and node.value.value == 2
        ):
            lines.append(node.lineno)
    return lines


class TestTheSourceUsesTheSharedProbe:
    """静态：10 把尺子的「服务没起」都收口到 `require_service()`（第 80 轮）。"""

    @pytest.mark.parametrize("script", SERVICE_RULERS)
    def test_it_goes_through_the_shared_entry(self, script):
        src = io.open(ROOT / "scripts" / script, encoding="utf-8").read()
        assert "require_service(" in src, (
            f"{script} 没有走共享的 require_service() —— "
            "「服务没起」的判定又多了一处自己写的来源"
        )
        assert "load_playwright" in src, f"{script} 丢了第 78 轮的浏览器栈守卫"

    @pytest.mark.parametrize("script", SERVICE_RULERS)
    def test_no_hand_rolled_two(self, script):
        """不许再自己写 `return 2`：`2` 是 `EXIT_SELF_CHECK_FAILED`。

        它的语义是「**尺子自检失败**，这一轮的数字不可采信」——
        用来表示「服务没起」是张冠李戴（那是「没量成」，该报 4）。
        """
        bad = _code_level_returns_of_two(ROOT / "scripts" / script)
        assert not bad, (
            f"{script} 还在自己写「服务没起 = 2」（行 {bad}）—— "
            "2 是「尺子自检失败」的码，语义对不上"
        )


class TestTheServiceDownPathIsAlsoNoEnv:
    """端到端：**浏览器栈装好了、服务没起** → 10 把尺子都必须给 4。

    为什么必须把浏览器栈「装成可用」：本机没装 playwright，如果不注入桩包，
    每把尺子都会在 `_PW_NO_ENV` 那一关就退出 4 —— 于是这一组断言**测了个寂寞**
    （它证明的是「浏览器栈没装也是 4」，那是第 78 轮已经证过的事）。
    注入一个「import 成功、start 成功」的桩包后，失败点被**逼到连服务那一步**。
    """

    def test_the_idle_stub_really_makes_the_stack_available(self, tmp_path):
        """先证明合成环境**本身有效**：桩包下 import 与 `start()` 都必须成功。

        判据同「尺子自己得先被量过」：桩包若连 import 都过不了，下面那组断言
        就退化成了第 78 轮那条（导入期无环境），而不是本轮要测的服务预检。
        """
        env = _service_down_env(tmp_path)
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                "from playwright.sync_api import sync_playwright\n"
                "pw = sync_playwright().start()\n"
                "print('STARTED', pw.chromium is not None)\n",
            ],
            cwd=str(ROOT), env=env, capture_output=True, text=True,
            timeout=60, encoding="utf-8", errors="replace",
        )
        assert proc.returncode == 0, (
            f"桩包没能让浏览器栈「装好」，合成环境无效：{(proc.stderr or '')[-300:]}"
        )
        assert "STARTED True" in proc.stdout, f"桩包没真的 start：{proc.stdout!r}"

    @pytest.mark.parametrize("script", SERVICE_RULERS)
    def test_it_says_no_env_instead_of_one(self, tmp_path, script):
        rc, out = _run_in(script, _service_down_env(tmp_path))
        assert rc == 4, (
            f"{script} 服务没起时应为 4（无环境），实际 {rc} —— "
            "「没量成」又与「被测对象有毛病」同形了\n" + out[-800:]
        )
        assert "服务未就绪" in out, (
            f"{script} 没有把「服务未就绪」打出来（使用者看不出该去做什么）\n" + out[-800:]
        )
        assert "无环境" in out, (
            f"{script} 没有**声明**「无环境」—— 只返回 4 而不声明，"
            "判定档与退出码就又分处两个来源\n" + out[-800:]
        )
        assert "Traceback" not in out, (
            f"{script} 还是把 traceback 抛出来了（与「量到了真缺陷」同形）\n" + out[-800:]
        )
        assert "服务预检没生效" not in out, (
            f"{script} 走到了开浏览器那一步 —— 说明服务预检整条没生效\n" + out[-800:]
        )


class TestTheRunnerSeparatesNoEnvFromFailure:
    """静态：横向验收把「没量成」(4) 与「有毛病」(1) **分开报**（第 80 轮）。

    为什么这条也要有守卫：`verify_ui_all.sh` 是这些退出码的**消费端**
    （「新退出码消费端必须识别」是本项目的既有规矩）。它原先只有一条路
    （`非零 ⇒ FAILED`），于是「浏览器没装 / 服务没起」会被汇总成
    「以下脚本未通过」—— 使用者跑去查页面，而该做的是装浏览器；
    `final_sweep.py` 早就是这个约定（返回 4 = 证据不全），两边口径必须一致。
    """

    def test_the_dispatch_separates_four_from_the_rest(self):
        src = io.open(ROOT / "scripts" / "verify_ui_all.sh", encoding="utf-8").read()
        assert re.search(r'\[\s*"\$rc"\s+-eq\s+4\s*\]', src), (
            "统一判定里没有把退出码 4 单独分支 —— 「没量成」又会被说成「有毛病」"
        )
        assert "NO_ENV+=(" in src, "没有单独的「没量成」名单"
        assert "FAILED+=(" in src, "「有失败」名单没了"

    def test_the_summary_names_the_two_kinds_apart(self):
        src = io.open(ROOT / "scripts" / "verify_ui_all.sh", encoding="utf-8").read()
        assert "没量成" in src, "汇总行没有把「没量成」单独说出来"
        assert '"${#NO_ENV[@]}" -gt 0' in src, "汇总行没有单独判「有无没量成」"

    def test_all_green_still_requires_both_lists_to_be_empty(self):
        """两个名单都空才叫「全部通过」并 `exit 0`（第 80 轮加了 NO_ENV 之后）。"""
        src = io.open(ROOT / "scripts" / "verify_ui_all.sh", encoding="utf-8").read()
        assert '"${#NO_ENV[@]}" -eq 0' in src, (
            "「全部通过」没有要求「没量成」名单也空 —— 没量成会被报成通过"
        )
        assert "横向验收全部通过" in src, "全绿的措辞被改掉了（消费端认这个字符串）"

    def test_only_no_env_ends_as_evidence_incomplete(self):
        """只剩「没量成」时给 4，而不是 1 —— 与 `final_sweep.py` 同一约定。

        断言的是**文件末尾那个出口**（不是随便哪里的一句 `exit 4`：
        `start_server()` 里早有一句「服务 60 秒没就绪 → exit 4」，那样判会空转）。
        """
        src = io.open(ROOT / "scripts" / "verify_ui_all.sh", encoding="utf-8").read()
        assert "结论不可采信" in src, "没有说明「只有没量成」时结论不可采信"
        assert src.rstrip().endswith("exit 4"), (
            "文件末尾的出口不是 4 —— 「没量成」会被报成「有失败」(1)，"
            "与 final_sweep 的「4 = 证据不全」对不上"
        )

    def test_the_service_dependent_list_contract_is_not_a_plain_failure(self):
        """`list_contract` 有「无环境(4)」通路（第 66 轮），消费端就得分开记（第 82 轮）。

        原先这里是 `[ "$LC_RC" -eq 0 ] || FAILED+=…`，会把 rc=4 记成「未通过」——
        与第 80 轮修掉的那批浏览器尺子**是同一处缺口**，只是入口藏在
        「非 `run_one` 的特殊段」里，第 80 轮只扫了 `run_one` 那条路，没扫到它。
        """
        src = io.open(ROOT / "scripts" / "verify_ui_all.sh", encoding="utf-8").read()
        assert 'record_rc "list_contract(exit=$LC_RC)" "$LC_RC"' in src, (
            "list_contract 有 rc=4 通路却没走 record_rc —— 「没量成」会被记成「未通过」"
        )
        assert '[ "$LC_RC" -eq 0 ] || FAILED+=' not in src, (
            "list_contract 又退回「退出码非 0 一律算失败」—— 4 与 1 未分"
        )


# --------------------------------------------------------------------------- #
# 第 82 轮：「先开浏览器」的那 10 把也必须先做服务预检
# --------------------------------------------------------------------------- #

#: 10 把「先开浏览器、后连服务」的浏览器尺子（第 82 轮实点）。
#: 与 `SERVICE_RULERS`（那 10 把「先连服务」的）**并集**恰好是全部 20 把
#: 浏览器尺子 —— 由 `TestTheTwoTablesCoverEveryBrowserRuler` 反向钉住。
#:
#: 第 80 轮门 D 实测：桩包让 `launch()` 先炸时，它们**停在开浏览器那一步**，
#: **根本没走到连服务** —— 于是第 80 轮那条判据对它们**从未生效**。
#: 它们原先 `page.goto(BASE, …)` 直接写在模块体里，既无服务预检、也无 `try`
#: 兜底（两把 `async` / `clipped_content` 曾经各写一份「goto 抛 ERR_CONNECTION
#: 就当无环境」的兜底，那是同一语义的**第二处来源**，且要先把浏览器开起来才知道
#: 服务没起）。本轮统一收到 `require_service()`：探不通 → `mark_no_env` → 4。
BROWSER_FIRST_RULERS = (
    "check_clipped_content.py",
    "verify_ui_admin.py",
    "verify_ui_async.py",
    "verify_ui_deeplink.py",
    "verify_ui_editor.py",
    "verify_ui_evaluation.py",
    "verify_ui_formats.py",
    "verify_ui_kb_refresh.py",
    "verify_ui_narrow.py",
    "verify_ui_reflection.py",
)


class TestTheBrowserFirstRulersAlsoPrecheckTheService:
    """静态：这 10 把「先开浏览器」的尺子也必须走 `require_service()`（第 82 轮）。"""

    @pytest.mark.parametrize("script", BROWSER_FIRST_RULERS)
    def test_it_goes_through_the_shared_entry(self, script):
        src = io.open(ROOT / "scripts" / script, encoding="utf-8").read()
        assert "require_service(" in src, (
            f"{script} 没有走共享的 require_service() —— 「服务没起」的判定"
            "又多了一处自己写的来源（第 82 轮）"
        )
        assert "load_playwright" in src, f"{script} 丢了第 78 轮的浏览器栈守卫"

    @pytest.mark.parametrize("script", BROWSER_FIRST_RULERS)
    def test_no_hand_rolled_connection_branch(self, script):
        """不许再用「`goto` 抛 ERR_CONNECTION 就当无环境」自己兜（第 82 轮）。

        `async` / `clipped_content` 原先各自写了这么一段 —— 那正是第 80 轮
        修 `walk` 时定下的规矩所不许的：**同一个语义只许有一个出口**。
        判据走 **AST** 里的字符串常量，不看注释文本（本轮那两条收口的注释里
        正写着 `ERR_CONNECTION` 这个词，子串判据会把它们判负）。
        """
        tree = ast.parse(io.open(ROOT / "scripts" / script, encoding="utf-8").read())
        bad = [
            node.lineno
            for node in ast.walk(tree)
            if isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and "ERR_CONNECTION" in node.value
        ]
        assert not bad, (
            f"{script} 又在真代码里按 `ERR_CONNECTION` 自己兜（行 {bad}）—— "
            "收口到 require_service()，别留第二处来源"
        )


class TestTheTwoTablesCoverEveryBrowserRuler:
    """覆盖：两张表并集必须覆盖磁盘上每一把「走 `browser_stack`」的尺子。

    这是第 82 轮**最容易漏**的一处：新增一把「先开浏览器」的尺子却忘了
    登记或接线 —— 它会像本轮修之前那样，服务没起时崩成 rc=1 而不被任何
    守卫发现。判据走 **AST**（同 `test_browser_rulers_no_env._is_browser_ruler`
    的理由：变异目录的 `old`/`new` 会引用别处代码原文，字符串判据会误伤）。
    """

    def test_the_two_tables_partition_the_browser_rulers(self):
        on_disk: set[str] = set()
        for p in (ROOT / "scripts").glob("*.py"):
            try:
                tree = ast.parse(p.read_text(encoding="utf-8"))
            except SyntaxError:
                continue
            if any(
                isinstance(n, ast.Call)
                and (
                    n.func.id
                    if isinstance(n.func, ast.Name)
                    else getattr(n.func, "attr", "")
                )
                == "browser_stack"
                for n in ast.walk(tree)
            ):
                on_disk.add(p.name)
        union = set(SERVICE_RULERS) | set(BROWSER_FIRST_RULERS)
        assert not (set(SERVICE_RULERS) & set(BROWSER_FIRST_RULERS)), "两张表重叠"
        assert union == on_disk, (
            f"没覆盖到：{sorted(on_disk - union)} · 多登记：{sorted(union - on_disk)}"
        )
        assert len(union) == 20, f"应为 20 把浏览器尺子，实际 {len(union)}"


class TestTheBrowserFirstServiceDownPathIsNoEnv:
    """端到端：**浏览器栈装好了、服务没起** → 这 10 把也必须给 4（第 82 轮）。

    用的是第 80 轮那个「import 成功、`start()` 成功」的桩包（`_IDLE_BROWSER_STUB`）
    —— 它的 `launch()` **故意抛错**且文案写着「服务预检没生效」，所以万一服务预检
    整条没生效、流程走到了开浏览器，断言会当场指出，**不会伪装成「浏览器起不来
    = 无环境」那种假通过**。
    """

    @pytest.mark.parametrize("script", BROWSER_FIRST_RULERS)
    def test_it_says_no_env_instead_of_one(self, tmp_path, script):
        env = _service_down_env(tmp_path)
        # `verify_ui_async` 的 BASE 只认 `argv[1]`、**不读 `AF_BASE`**（见其定义处），
        # 其余 9 把读 `AF_BASE`；两条分支都得验，故按脚本传参。
        args = (DEAD_BASE,) if script == "verify_ui_async.py" else ()
        rc, out = _run_in(script, env, *args)
        assert rc == 4, (
            f"{script} 服务没起时应为 4（无环境），实际 {rc} —— "
            "「没量成」又与「被测对象有毛病」同形了\n" + out[-800:]
        )
        assert "无环境" in out, (
            f"{script} 没有**声明**「无环境」—— 只返回 4 而不声明，"
            "判定档与退出码就又分处两个来源\n" + out[-800:]
        )
        # 理由只说「说出一个」就够：`check_clipped_content.py` 在开浏览器之前还有一句
        # 「Chromium 可执行文件存在吗」，**在没装 Chromium 的机器/CI 上**它会先报
        # 「找不到 Chromium」—— 那同样是合法的无环境。本类要钉的是「不许崩成 1」，
        # 而「必须走 require_service」由上面 `TestTheBrowserFirstRulersAlsoPrecheckTheService`
        # 那个**静态**类钉住（那才是本轮的判据，与机器装没装 Chromium 无关）。
        assert ("服务未就绪" in out) or ("找不到 Chromium" in out), (
            f"{script} 没有把「无环境」的**理由**打出来（使用者看不出该去做什么）\n" + out[-800:]
        )
        assert "Traceback" not in out, (
            f"{script} 还是把 traceback 抛出来了（与「量到了真缺陷」同形）\n" + out[-800:]
        )
        # **这条才是本轮的真正证据**：`_IDLE_BROWSER_STUB` 的 `launch()` 故意抛错，
        # 文案写着「服务预检没生效」。若预检没在开浏览器**之前**跑，流程会走到 launch
        # 并把这句打出来 —— 于是「绿色」只说明「浏览器起不来」(4)，而不是「服务没起」(4)。
        assert "服务预检没生效" not in out, (
            f"{script} 走到了开浏览器那一步 —— 说明服务预检整条没生效\n" + out[-800:]
        )


if __name__ == "__main__":
    pytest.main([__file__, "-v"])