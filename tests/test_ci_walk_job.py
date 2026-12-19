"""CI 里那把「41 页真浏览器走查」，以及它依赖的「起服务」唯一出口（第 88 轮）。

第 77 轮把守卫搬进 CI 时，把「41 页真浏览器走查」**明确排除**在外 ——
理由写在 `.github/workflows/ci.yml` 的 `guards` job 注释与 `docs/交接上下文.md` §10：
「需要起服务 + 浏览器」。于是这条**唯一的页面级端到端检查**一直只在本地跑：
PR 上再出现「追踪页取数函数被同名函数静默覆盖」（第 85 轮）这类缺陷，
CI 一句话都不会说 —— 静态断言与接口测试都看不见它。

第 88 轮补上：新增 `walk` job，跑 `scripts/verify_ui_walk.sh`。
本文件钉住**接线**，缺一不可：

1. CI 里**恰有一个** job 跑那把走查的入口（多了乱了，少了就没人跑）；
2. 那个 job **先装浏览器栈**（playwright + Chromium）—— 否则走查只会报「无环境」(4)，
   那不是「通过了」，是「没量成」；
3. **CI 自己不许再抄一段「起服务」** —— 它必须把这件事交给走查入口去复用唯一来源
   （`scripts/_ui_server.sh`）。抄一份的下场在第 46/81/82 轮反复出现过。
4. shell 侧「起服务 + 等 /health」**只有一处来源**：只有 `_ui_server.sh` 里有那个形态，
   其余 `.sh` 都不许再有（含 `verify_ui_all.sh` / `verify_permissions_e2e.sh` ——
   第 88 轮正是把这两份近乎逐字重复的实现收口了）。
5. 第 124 轮再加一条：**「前缀赋值再执行」不许经外部 `env`**。本机 PATH 首位的
   `~/.local/bin/env` 是个只调 PATH、不 exec 参数的垫片，`env VAR=x cmd` 空跑还退 0 ——
   门 D 因此把「命令根本没执行」报成「多半是端口冲突」，白排查一轮。
   该语义收进 `_ui_server.sh::run_with_env`，三个调用方共用。

为什么第 3、4 条值得单列：这个项目的账本是「一个语义抄多份，就会被抄错
（份数 − 正确份数）次」——`verify_permissions_e2e.sh` 那份抄漏的正是
`--noproxy '*'`，于是它会永远等不到 `/health` 200 却把账记到「产品缺陷」头上。
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
CI = ROOT / ".github" / "workflows" / "ci.yml"

#: 走查的「环境备齐 + 一把跑完」入口（bash 侧）。
WALK_ENTRY = "scripts/verify_ui_walk.sh"
WALK_ENTRY_SH = SCRIPTS / "verify_ui_walk.sh"

#: shell 侧「起服务」的唯一来源。
SERVER_LIB = "_ui_server.sh"
SERVER_LIB_SH = SCRIPTS / "_ui_server.sh"

#: 「起服务」这一语义在源码里的**两个必需特征**：起 `app.main` + 等 `/health`。
#: 两个都出现才算「这里抄了一份起服务」，避免把只提到其中一个的地方误伤。
_SERVER_LAUNCH = "-m app.main"
_HEALTH = "/health"

#: CI 的 job 条数下限。**实测值本身**（第 37 轮规矩：先量后设、不留余量）——
#: 第 88 轮实测：test / lint / guards / walk 共 4 个。
#: 它是这份尺子的「非空性」：解析器读空时 `jobs` 为空，下面每条断言都会空转通过。
MIN_JOBS = 4


def _usable_bash():
    """找一个**真能执行脚本**的 bash；找不到返回 None（第 236 轮）。

    现场读数（2026-11-11）：本机 `shutil.which("bash")` 落到
    `C:\\Windows\\System32\\bash.EXE` —— 那是 WSL 的入口，而这台机器
    **没装分发**，于是每次 `bash probe.sh` 都只打印「适用于 Linux 的 Windows
    子系统没有已安装的分发」并退 1。

    这与「shell 入口写错了」在断言层面完全同形（都是 rc=1 / 缺输出），
    结果三条真守卫（起服务、停服务、环境分发）**永远红着**——
    红到没人再看它，比不跑更糟。所以先把「没有能干活的 bash」这一种状态
    单独判出来：优先 Git Bash（与脚本里的 MSYS 分支同一套路径处理），
    并**真的跑一句 `echo` 验证**，不许只看文件在不在。
    """
    cands = []
    if os.name == "nt":
        # 按**装在哪**去找 Git Bash，不猜固定路径：本机 Git 装在 D:\tool\Git，
        # 写死 Program Files 会漏掉它，于是「有 bash」被误判成「没 bash」——
        # 那比红更糟：真守卫被静默跳过了。
        for pat in (
            r"C:\Program Files\Git\bin\bash.exe",
            r"C:\Program Files\Git\usr\bin\bash.exe",
            r"C:\Program Files (x86)\Git\bin\bash.exe",
        ):
            if Path(pat).exists():
                cands.append(pat)
        git = shutil.which("git")
        if git:
            g = Path(git).resolve()
            for up in (g.parent, g.parent.parent):
                for sub in ("bin/bash.exe", "usr/bin/bash.exe"):
                    p = up / sub
                    if p.exists():
                        cands.append(str(p))
            try:
                ep = subprocess.run(
                    [git, "--exec-path"], capture_output=True, text=True, timeout=30, encoding="utf-8"
                ).stdout.strip()
            except (OSError, subprocess.SubprocessError):
                ep = ""
            if ep:
                root = Path(ep)
                if len(root.parents) > 2:
                    root = root.parents[2]   # <Git>/mingw64/libexec/git-core -> <Git>
                    for sub in ("bin/bash.exe", "usr/bin/bash.exe"):
                        p = root / sub
                        if p.exists():
                            cands.append(str(p))
    found = shutil.which("bash")
    if found:
        cands.append(found)
    for exe in cands:
        try:
            proc = subprocess.run(
                [exe, "-c", "echo af-bash-ok"],
                capture_output=True, text=True, timeout=60, encoding="utf-8",
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if proc.returncode == 0 and "af-bash-ok" in (proc.stdout or ""):
            return exe
    return None


BASH = _usable_bash()

#: 没有能干活的 bash = **没量成**，不是通过。skip 的理由会原样打出来。
requires_bash = pytest.mark.skipif(
    BASH is None,
    reason="本机没有能执行脚本的 bash（Windows 上 which bash 常指向未装分发的 WSL）：这条守卫没量成，不算通过",
)


def _strip_shell_comments(src: str) -> str:
    """剥掉整行注释 —— 判据看的是**实现**，不是注释里引用的原文。

    （第 78/85 轮教训：变异目录的 `old`/`new` 会引用别处代码原文，
    按「字符串包含」判会把注释误当实现。）
    """
    return "\n".join(
        ln for ln in src.splitlines() if not ln.strip().startswith("#")
    )


def _strip_yaml_comments(src: str) -> str:
    """剥掉 YAML 的注释（行首或空白后的 `#`）。判据同样只看实现。

    不剥会立刻出事：`guards` job 的注释里写着「已接进 walk job，入口是
    scripts/verify_ui_walk.sh」，纯字符串判据会把 `guards` 也算成「跑了它」。
    """
    out = []
    for ln in src.splitlines():
        m = re.search(r"(?:^|\s)#", ln)
        out.append(ln[: m.start()] if m else ln)
    return "\n".join(out)


def _jobs() -> dict[str, str]:
    """把 `ci.yml` 的 job 切成 `{job 名: job 块}`（块内的注释已剥掉）。

    不引 `pyyaml`：本判据只需要「按顶格 `jobs:` 下的二级键切块」，
    少一个依赖就少一处「装不上即崩」的口径（第 81 轮的教训）。
    """
    jobs: dict[str, str] = {}
    cur: str | None = None
    in_jobs = False
    for ln in _strip_yaml_comments(CI.read_text(encoding="utf-8")).splitlines():
        if re.match(r"^jobs:\s*$", ln):
            in_jobs = True
            continue
        if not in_jobs:
            continue
        if ln and not ln.startswith(" "):      # 回到顶格 → jobs 段结束
            in_jobs = False
            cur = None
            continue
        m = re.match(r"^  ([A-Za-z0-9_-]+):\s*$", ln)
        if m:
            cur = m.group(1)
            jobs[cur] = ""
            continue
        if cur is not None:
            jobs[cur] += ln + "\n"
    return jobs


def _starts_a_server(code: str) -> bool:
    return _SERVER_LAUNCH in code and _HEALTH in code


class TestTheWalkIsWiredIntoCi:
    """第 88 轮：走查不再只活在本地。"""

    def test_the_jobs_ledger_is_non_empty_and_measured(self):
        """尺子先量自己：job 台账读空时，下面的「恰有一个」会空转通过。"""
        jobs = _jobs()
        assert len(jobs) >= MIN_JOBS, (
            f"只解析出 {len(jobs)} 个 job（下限 {MIN_JOBS}）—— "
            f"要么 ci.yml 结构变了，要么解析器瞎了；解析结果={sorted(jobs)}"
        )
        assert "walk" in jobs, f"没有 walk job：{sorted(jobs)}"

    def test_exactly_one_job_runs_the_walk_entry(self):
        runners = [n for n, b in _jobs().items() if WALK_ENTRY in b]
        assert runners == ["walk"], (
            f"跑 `{WALK_ENTRY}` 的 job 应当恰有一个（walk），实得 {runners} —— "
            "少了没人跑（页面级缺陷静默合入），多了口径就乱了"
        )

    def test_that_job_installs_a_browser_stack(self):
        body = _jobs()["walk"]
        assert "playwright install" in body and "chromium" in body, (
            "walk job 没有先装浏览器栈 —— 走查会只报「无环境」(4)："
            "那不是通过，是「没量成」，与「页面有毛病」必须分得开"
        )

    def test_ci_does_not_re_implement_starting_the_server(self):
        """CI 自己不许抄「起服务」—— 交给入口去复用唯一来源。"""
        code = _strip_yaml_comments(CI.read_text(encoding="utf-8"))
        assert not _starts_a_server(code), (
            "ci.yml 里又出现了一份「起 app.main + 等 /health」—— "
            f"这段语义的唯一出口是 `scripts/{SERVER_LIB}`，CI 应经 "
            f"`{WALK_ENTRY}` 复用它，而不是自己抄一份"
        )


class TestStartingTheServerHasOneSource:
    """第 88 轮：「起服务 + 等 /health」在 shell 侧只许有一处来源。"""

    def test_the_library_is_the_real_thing(self):
        assert SERVER_LIB_SH.exists(), f"唯一来源 {SERVER_LIB} 不见了"
        code = _strip_shell_comments(SERVER_LIB_SH.read_text(encoding="utf-8"))
        assert _starts_a_server(code), (
            f"{SERVER_LIB} 里没有「起 app.main + 等 /health」—— "
            "那它就不是那个唯一来源，这条判据本身失效（宁可判负也不空转）"
        )

    def test_the_walk_entry_sources_that_library(self):
        assert WALK_ENTRY_SH.exists(), f"{WALK_ENTRY} 不在仓库里"
        # 剥注释：文件头的说明里**引用**了这个库名（那不算 source 了它）——
        # 与 `_jobs()` 里同一个理由（第 78/85 轮：注释会骗过「包含」判据）。
        code = _strip_shell_comments(WALK_ENTRY_SH.read_text(encoding="utf-8"))
        assert re.search(r"^\s*\.\s+.*" + re.escape(SERVER_LIB), code, re.M), (
            f"{WALK_ENTRY} 的**代码**里没有 source `{SERVER_LIB}` —— "
            "它若自己起服务，CI 跑的那份就与本地那份分了家"
        )

    def test_no_other_shell_entry_copies_it(self):
        offenders = []
        for sh in sorted(SCRIPTS.glob("*.sh")):
            if sh.name == SERVER_LIB:
                continue
            if _starts_a_server(_strip_shell_comments(sh.read_text(encoding="utf-8"))):
                offenders.append(sh.name)
        assert not offenders, (
            f"这些 shell 入口又各自抄了一份「起服务」：{offenders} —— "
            f"第 88 轮已把 `verify_ui_all.sh` / `verify_permissions_e2e.sh` 收口到 "
            f"`{SERVER_LIB}`；新增/改动时请改为 `. \"$(pwd)/scripts/{SERVER_LIB}\"` + `start_server`"
        )


class TestLaunchCommandActuallyExecutes:
    """第 124 轮：「前缀赋值再执行」不许走 PATH 上的 `env`（门 D 被它骗过一整轮）。

    现场读数：`bash scripts/verify_ui_walk.sh` 报
    「服务进程已退出（多半是端口冲突）」、退出码 3，而 `logs/verify-ui-server-8098.log`
    是 **0 字节**、8098 端口**根本没人监听**。手工把同一行命令前台跑，服务正常起来。
    真因是 `$PATH` 首位的 `~/.local/bin/env` —— 一个**只调 PATH、不 exec 参数**的垫片：
    `env VAR=x cmd` 于是变成「什么都不干、退 0」。`start_server` 用 `env "$@" …` 起服务，
    进程秒退，就被它的兜底文案说成了「多半是端口冲突」。

    这条判据要钉的不是「别用 env」这个写法，而是**别再让一种失败冒充另一种失败**：
    ① 「起服务」的实现里不许出现 `env KEY=V cmd` 这种经外部 `env` 的启动形态；
    ② 库必须真的提供 `run_with_env`（唯一出口，三个调用方共用）；
    ③ 行为：把 PATH 换成「有个吞参数的 env 垫片」，`run_with_env` 仍必须把命令执行掉。
    """

    def test_the_library_provides_the_launch_helper(self):
        code = _strip_shell_comments(SERVER_LIB_SH.read_text(encoding="utf-8"))
        assert re.search(r"^run_with_env\(\)\s*\{", code, re.M), (
            f"{SERVER_LIB} 里没有 `run_with_env()` 的定义 —— 调用方 source 它却拿不到函数，"
            "「前缀赋值再执行」又散回各份实现"
        )

    def test_no_shell_entry_launches_via_the_env_utility(self):
        # 判据盯的是「`env` 站在**命令词**的位置」，不是「后面跟了 KEY=VAL」——
        # 现场那行是 `env "$@" DATABASE_URL=…`，赋值藏在 `"$@"` 后面，
        # 只认 `env KEY=` 的判据会把它整个放过（第 124 轮门 B 实测：M770 第一版未被抓住）。
        # 前视排除 `run_with_env`（前面是 `_`）与 `/usr/bin/env`（前面是 `/`）。
        offenders = []
        for sh in sorted(SCRIPTS.glob("*.sh")):
            code = _strip_shell_comments(sh.read_text(encoding="utf-8"))
            if re.search(r"(?<![\w./-])env\s+\S", code):
                offenders.append(sh.name)
        assert not offenders, (
            f"这些 shell 又用外部 `env KEY=V cmd` 起进程：{offenders} —— "
            "PATH 上一个吞参数的 env 垫片会让整条命令空跑还退 0（第 124 轮门 D 就是这么"
            "把「命令没执行」报成「端口冲突」的）；请改用 `_ui_server.sh` 的 `run_with_env`"
        )

    @requires_bash
    def test_helper_executes_the_command_even_with_a_fake_env_on_path(self, tmp_path):
        """把 `env` 换成「只退 0、不 exec」的垫片，`run_with_env` 仍须真的跑起来。"""
        import os
        import subprocess
        import sys

        fake_bin = tmp_path / "bin"
        fake_bin.mkdir()
        shim = fake_bin / "env"
        # 与现场那个垫片同形：读参数、调 PATH、**从不 exec**。
        shim.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        shim.chmod(0o755)

        probe = tmp_path / "probe.sh"
        probe.write_text(
            'AF_ROOT="%s"\nPY="%s"\n. "$AF_ROOT/scripts/%s"\n'
            'run_with_env AF_FAKE_ENV_PROBE=marked "$PY" '
            "-c \"import os;print(os.environ['AF_FAKE_ENV_PROBE'])\"\n"
            % (
                ROOT.as_posix(),
                sys.executable.replace("\\", "\\\\"),
                SERVER_LIB,
            ),
            encoding="utf-8",
        )

        bash = BASH
        assert bash, "本机没有 bash —— 这三个 shell 入口根本无法运行"
        env = dict(os.environ)
        env["PATH"] = f"{fake_bin.as_posix()}{os.pathsep}{env.get('PATH', '')}"
        proc = subprocess.run(
            [bash, str(probe)],
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
            encoding="utf-8",
            errors="replace",
        )
        assert proc.returncode == 0, (
            f"`run_with_env` 在假 env 的 PATH 下没跑成（rc={proc.returncode}）：{proc.stderr[-400:]}"
        )
        assert "marked" in proc.stdout, (
            f"命令被 PATH 上的 env 垫片吞掉了却照样退 0 —— stdout={proc.stdout[-400:]!r}。"
            "这正是第 124 轮门 D「服务进程已退出 + 日志 0 字节」的成因"
        )


class TestStartServerRefusesAnUnsetCallerContract:
    """第 124 轮 W76：`start_server` 缺调用方口径时必须**退 2**，不许带着坏 DB 起来。

    现场：手工 `source` 这个库时忘了 `export AF_ROOT`，于是拼出
    `sqlite:////data/x.db`（四斜杠 = 空 host + 绝对路径）。服务照样启动、
    `/health` 照样 200、`start_server` 照样报「服务就绪」，
    而每一个列表接口都 500 `unable to open database file` ——
    门 C 的 `check_list_contract` 于是把**启动方式少了一步**报成「被测对象有毛病」。
    """

    def _run(self, body: str) -> subprocess.CompletedProcess:
        bash = BASH
        assert bash, "本机没有 bash —— shell 入口根本无法运行"
        fd, probe = tempfile.mkstemp(suffix=".sh")
        os.close(fd)
        Path(probe).write_text(body, encoding="utf-8")
        try:
            return subprocess.run(
                [bash, probe],
                cwd=str(ROOT),
                env=dict(os.environ),
                capture_output=True,
                text=True,
                timeout=120,
                encoding="utf-8",
                errors="replace",
            )
        finally:
            os.unlink(probe)

    @requires_bash
    def test_missing_af_root_is_refused_before_anything_starts(self):
        proc = self._run(
            'PY="%s"\n. "%s/scripts/%s"\nstart_server 8090 data/af_w76_probe.db\n'
            % (sys.executable.replace("\\", "\\\\"), ROOT.as_posix(), SERVER_LIB)
        )
        assert proc.returncode == 2, (
            f"缺 AF_ROOT 时 start_server 没有退 2（实际 rc={proc.returncode}）—— "
            "它会带着 `sqlite:////data/…` 起一个 /health 200、列表全 500 的服务，"
            "门 C 的读数就变成「被测对象有毛病」"
        )
        assert "AF_ROOT" in proc.stderr, (
            f"报错没点名缺的是哪个口径：stderr={proc.stderr[-300:]!r}"
        )
        assert not (ROOT / "data" / "af_w76_probe.db").exists(), (
            "缺口径时仍然碰了 DB —— 校验必须排在任何副作用之前"
        )

    def test_the_library_documents_this_precondition(self):
        code = _strip_shell_comments(SERVER_LIB_SH.read_text(encoding="utf-8"))
        assert re.search(r"local -a missing=\(\)", code), (
            "`start_server` 里的调用方口径校验不见了（只剩文件头一句「调用方必须先定义」"
            "是挡不住空 AF_ROOT 的，第 124 轮实测过）"
        )


class TestStopServerReleasesThePort:
    """第 125 轮 W79：停服务的判据是「端口真的不回了」，不是「`$SRV` 进程没了」。

    实测：Git Bash 下 `start_server 8123 …` 拿到 `SRV=3545`，`kill -0 $SRV` 说它已经
    死了，而 `netstat` 里 8123 仍被 **24056** 监听 —— `$!` 是 MSYS 壳的 pid，
    原生 python 是另一个 Windows pid。孤儿服务不会自己退出：下一次
    `start_server` 只会报「端口已被占用」（退 2 = 没量成），或者验收悄悄打到上一版代码上。
    """

    def _run(self, body: str) -> subprocess.CompletedProcess:
        bash = BASH
        assert bash, "本机没有 bash —— shell 入口根本无法运行"
        fd, probe = tempfile.mkstemp(suffix=".sh")
        os.close(fd)
        Path(probe).write_text(body, encoding="utf-8")
        try:
            return subprocess.run(
                [bash, probe],
                cwd=str(ROOT),
                env=dict(os.environ),
                capture_output=True,
                text=True,
                timeout=180,
                encoding="utf-8",
                errors="replace",
            )
        finally:
            os.unlink(probe)

    def test_stop_server_kills_the_real_listener_not_just_the_shell(self):
        code = _strip_shell_comments(SERVER_LIB_SH.read_text(encoding="utf-8"))
        assert re.search(r"^_kill_port_listener\(\)\s*\{", code, re.M), (
            "没有「按端口找监听者」的实现 —— 只 kill `$SRV` 在 Git Bash 下留下孤儿服务"
        )
        assert 'SRV_PORT="$port"' in code, "start_server 没记住端口，stop_server 无从按端口收尾"
        assert "netstat -ano" in code and "taskkill //F //PID" in code, (
            "Windows 分支没有按 netstat 的 PID 结束监听者"
        )
        assert 'lsof -ti "tcp:$port"' in code, "POSIX 分支没有按端口结束监听者"

    def _free_port(self) -> int:
        import socket

        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            return int(sock.getsockname()[1])

    @requires_bash
    def test_the_port_is_actually_released_after_stop(self):
        port = self._free_port()
        db = f"data/_r125_stop_probe_{port}.db"
        proc = self._run(
            'PY="%s"\nAF_ROOT="%s"\nexport AF_ROOT\nexport PY\nexport PYTHONUTF8=1\n'
            '. "%s/scripts/%s"\nstart_server %d %s\nstop_server\necho STOPPED\n'
            % (
                sys.executable.replace("\\", "\\\\"),
                ROOT.as_posix(),
                ROOT.as_posix(),
                SERVER_LIB,
                port,
                db,
            )
        )
        try:
            assert proc.returncode == 0, (
                f"起停服务失败（rc={proc.returncode}）\nstdout={proc.stdout[-400:]}\nstderr={proc.stderr[-600:]}"
            )
            assert "STOPPED" in proc.stdout
            import socket

            with socket.socket() as sock:
                sock.settimeout(1.0)
                assert sock.connect_ex(("127.0.0.1", port)) != 0, (
                    f"stop_server 之后端口 {port} 仍可连接 —— 孤儿服务会一直占着端口，"
                    "下一次 start_server 报「端口已被占用」，验收可能打到上一版代码上（W79）"
                )
        finally:
            for suffix in ("", "-wal", "-shm", "-journal"):
                candidate = ROOT / (db + suffix)
                if candidate.exists():
                    candidate.unlink()
            self._kill_listener(port)

    @staticmethod
    def _kill_listener(port: int) -> None:
        """清理这个端口上的监听者。

        变异检验会故意跑「不按端口收尾」的版本 —— 断言失败之后那个孤儿服务
        还占着端口，必须由用例自己收掉，否则后面每次门 B 都多一个残留进程。
        """
        import psutil

        me = os.getpid()
        for conn in psutil.net_connections(kind="inet"):
            if not conn.laddr or conn.laddr.port != port or conn.status != psutil.CONN_LISTEN:
                continue
            if conn.pid and conn.pid != me:
                try:
                    psutil.Process(conn.pid).kill()
                except Exception:
                    pass
