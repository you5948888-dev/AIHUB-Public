#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""final_sweep.py —— 「这一轮迭代能不能收尾」得是一条**可执行的判据**。

第 67 轮新增。起因：连续 66 轮迭代后，问题变成了
「什么时候算做完？」—— 而「我觉得差不多了」不是判据。

本脚本把「收尾」写成四个必须同时成立的**可观察条件**：

| 条件 | 判据 | 不成立说明什么 |
|------|------|----------------|
| A 回归 | `pytest tests/ -q` 全绿 | 有东西坏了 |
| B 变异 | `check_guards_mutation.py` 全抓住 | 有守卫没牙（守不住任何东西） |
| C 横向 | 清单内全部横向尺子通过 | 存量还有同类缺陷 |
| D 走查 | `verify_ui_walk.py` 全过（含播种） | 真浏览器里有问题 |

**四条缺一不可，且「没跑的阶段不许算通过」** ——
这是本脚本最要紧的一条规矩（第 48 轮的账：只断「33/33 通过」的尺子，
在空库走查时输出与真跑一模一样）。所以：

- 需要服务却没起 → 该阶段记 **未执行**，最终结论只能是「**证据不全**」，
  绝不是「可以收尾」；
- 退出码：`0` 可以收尾 / `1` 还不能（有失败） / `4` 证据不全（有阶段没跑）。

用法：
    python scripts/final_sweep.py            # 全量（含变异与浏览器走查，约 15 分钟）
    python scripts/final_sweep.py --fast     # 只跑 A + C（约 5 分钟，迭代中用）
    python scripts/final_sweep.py --stages=c    # 只跑指定阶段（可用逗号分隔，如 --stages=b,c）
    python scripts/final_sweep.py --base http://127.0.0.1:8091   # 覆盖默认（默认取配置端口）

默认 base 的端口**取自 ``config.yaml`` 的 ``server.port``**（第 97 轮）：
改前写死 8098，而配置默认是 8090 —— 同一语义两处来源，收尾时必须手工
``--base`` 才对得上，忘了就报「没量成」。

**注意：本脚本不做任何修复。** 它只回答「能不能收尾」。
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts._ui_ruler import (  # noqa: E402
    EXIT_FLOOR_STALE,
    EXIT_NO_ENV,
    EXIT_OK,
    STRICT_FLOOR_ENV,
    Ruler,
    child_pythonpath,
)

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable

#: 横向尺子清单；清单有几把就实跑几把（数量不另写常量，避免清单增项后摘要撒谎）。
#: `needs_server=True` 的必须起服务才能跑，否则该阶段记「未执行」。
HORIZONTAL = [
    ("check_list_contract.py", True),
    ("check_field_contract.py", False),
    ("check_clipped_content.py", True),
    ("check_static_guard_teeth.py", False),
    ("check_scanner_file_coverage.py", False),
    ("check_guard_targets_exist.py", False),
    ("check_table_ui.py", True),
    ("check_duplicate_defs.py", False),
    ("verify_db_sources.py", False),
    ("check_ui_ruler_contract.py", False),
    # 第 68 轮：异步架构的真浏览器验收（失败态 / 控制台留痕 / 重试恢复）。
    ("verify_ui_async.py", True),
    # 第 72 轮：文档↔代码的配置契约（此前 11 把尺子都没查这一维）。
    ("check_doc_env_contract.py", False),
    # 第 93 轮（E3 供应链安全）：被跟踪文件里不许出现密钥模式。
    ("check_secret_scan.py", False),
    # 第 94 轮（E2 LLM/RAG 评测门禁）：用本仓评测器跑内嵌黄金集，对分数设阈值。
    ("check_eval_gate.py", False),
    # 第 95 轮（E4 可观测性上探）：trace → OTLP/JSON 结构合规（含未配置 collector 时的 no-op）。
    ("check_otlp_export.py", False),
    # 第 103 轮（H8）：final_sweep.HORIZONTAL 与 verify_ui_all.sh 两份清单对账
    # （取证：verify_ui_async.py 只在 HORIZONTAL、浏览器验收一直没跑过它）。
    ("check_ruler_registry.py", False),
    # 第 114 轮（W11）：三把尺子——「声明了但没被消费」这一类缺陷的判据本身。
    # 之前所有尺子都只查「有没有」，没有一把能回答「收下了读不读」。
    ("check_request_field_consumption.py", False),
    ("check_enum_branch_coverage.py", False),
    ("check_unwired_modules.py", False),
    # 第 115 轮：文档里的**文件路径与行号**必须真的存在。
    # 起因：本轮删完死码做走查，一次性脚本量出 56 处失效引用 —— 前四把「消费类」尺子
    # 一把都抓不到它，因为文档不参与导入图、也不发请求。
    ("check_doc_file_references.py", False),
    # 第 116 轮（D24）：符号级「接通了却没人调」。C 尺子量到模块为止，
    # 本轮把 55 条量不出来的一切（方法、类、装饰器、便捷函数）纳入射程。
    ("check_unwired_symbols.py", False),
]

#: 本脚本的 record() 条数下限。
#: **实测值本身（第 37 轮规矩：先量后设，不留余量）** ——
#: 一次完整跑（含 --fast）都是 5 条：A / B / C-全通过 / C-无未执行 / D。
#: 第一版我按「A+B+C×2+D=6」**假设**着写了 6，结果全跑也报「没量」（rc=3）——
#: 恰好是这条规矩禁止的做法。
MIN_CHECKS = 5

#: 门 B（变异检验）的**独占**超时（秒）。
#: **第 87 轮实测**：整轮 **2438s（约 40 分钟）** —— 540 条变异每条都要起一次
#: pytest（收集 46 个测试文件后按 `-k` 去选）。原先沿用 `run()` 的 1800s 默认，
#: 第 87 轮实测被**顶爆**（`TimeoutExpired`）：这一阶段会假超时，而且中途 kill
#: 还会在**被跟踪文件里留下注入的变异**（第 87 轮实测留下过一条）。故单独给一个
#: 约 1.5 倍实测值的上限，留一点机器差异余量；其余阶段仍用 `run()` 的默认。
#:
#: **第 95 轮实测**：锚点涨到 **571** 条，3600s 被**顶爆**（`TimeoutExpired`），
#: 且确实又留下一条残留变异（`app/services/trash_service.py`，已 `git checkout` 还原）。
#: 该轮同时有**别的工作区在并发跑 pytest**（换页把每条变异的耗时拉长约 40%）。
#: 571 条按 540→2438s 的实测线性外推约 2578s，1.5 倍 ≈ 3867s；再留一档机器差异 **4800s**。
MUTATION_TIMEOUT = 4800

#: 门 B 的**分片清单**（全量时按批跑，每批一个独立进程）。
#:
#: **第 95 轮**：571 条变异单进程连跑实测三次失败 —— OOM（`WinError 1455`）、
#: 3600s 超时、以及一次静默死亡（日志 6 小时不更新、进程全无、无 traceback）。
#: 单进程长跑在本机不可靠，故把全量拆成互不重叠的前缀批：前缀 `M1` 命中
#: 1、10–19、100–199；`M6,M7,M8,M9` 命中 6–9、60–99。各批合计 = 全量。
#: **分片的绿不等于全量的绿** —— 故汇总时必须校验「各批实跑条数之和」等于
#: 锚点自检报出的总数，对不上就判**覆盖不全**（见 `_mutation_batches()`）。
MUTATION_BATCHES = ("M1", "M2", "M3", "M4", "M5", "M6,M7,M8,M9")

#: 单批的超时（秒）。分片后每批约 10 分钟，1800 足够；整轮上限由 MUTATION_TIMEOUT 表达。
MUTATION_BATCH_TIMEOUT = 1800

#: 子进程超时被杀的退出码（约定同 ``timeout(1)``）。**单列一档**：
#: 它既不是「被测对象失败」(1)，也不是「无环境」(4)，而是「这一次没量完」。
#:
#: **第 116 轮**：原先 `run()` 没接 `TimeoutExpired` —— 门 D 走查挂死 1800s 时，
#: 收尾脚本直接以 traceback 崩掉，而**子进程已经逐页打印的定位信息整段丢失**，
#: 「卡在哪一页」只能靠人再走一遍。与第 95/98/115 轮同一条规矩：
#: **诊断不许在子进程边界上被吞掉。**
EXIT_TIMEOUT = 124

#: 门 D 单阶段的上限（秒）。实测走查约 2 分钟；1800s 的默认给了挂死 30 分钟的空间。
WALK_TIMEOUT = 900


#: 默认 base 的**端口只有一个来源**：``config.yaml`` 的 ``server.port``。
#:
#: 第 97 轮修的就是这里：原先写死 ``http://127.0.0.1:8098``，而配置默认端口是
#: 8090 —— 同一个语义两处来源必然漂移（判据同 R83/R84）。结果是**默认跑法根本
#: 连不上自己起的那台服务**，只能每次手工 ``--base``；忘了就整轮记「未执行」，
#: 退出码 4 看起来还像「环境没配好」。
#:
#: 走 ``get_config`` 而不是自己读 YAML：优先级（``PORT`` 环境变量 > ``config.yaml``）
#: 与 ``app/main.py`` 起服务时完全一致，不再抄第二份。
def default_base() -> str:
    """默认要连的服务地址：``http://127.0.0.1:<配置端口>``。

    客户端永远连**本机回环**：``server.host`` 是**监听地址**（默认 ``0.0.0.0``，
    表达「监听所有网卡」），不是「该连哪里」——两者是不同的语义，不是同一事实
    的两处声明，故这里不读它。
    """
    from app.core.config import get_config

    port = int(get_config("server.port", 8090))
    return f"http://127.0.0.1:{port}"


def env() -> dict:
    """子进程环境：依赖口径**照抄调用方那一份**（`child_pythonpath()`）。

    **第 81 轮**：这里原先写死 ``str(ROOT / ".pylibs")`` —— 那既**丢掉**了
    仓库根，又强行掺入 cp313 的本地依赖目录。后果是**每个阶段的所有子进程**
    都带着一份「只配套托管解释器」的路径，跑在别的解释器上就会在导入期崩，
    而崩掉在汇总里长得像「真的失败了」。（实测：`verify_db_sources.py` 的探针
    就是被这么掺崩的。）依赖口径只有调用方知道，这里不猜。
    """
    e = dict(os.environ)
    e["PYTHONPATH"] = child_pythonpath()
    return e


def child_text(v) -> str:
    """``TimeoutExpired.stdout/stderr`` 归一成 str（text=True 下通常是 str，但不保证）。"""
    if v is None:
        return ""
    return v.decode("utf-8", "replace") if isinstance(v, bytes) else v


def failure_lines(out: str) -> list[str]:
    """从子进程输出里挑出**真的失败断言**，挑不到再退回尾部 6 行。

    门 B 从第 115/116 轮起就按 ``✗`` 点名，门 D 却一直只留最后两行
    （``汇总 0 / 41`` 与 ``尺子判定：失败``）—— 第 119 轮收尾实测：走查因为
    **没播种**而失败，汇总照样是「0/41 页有问题」，真正的失败断言
    （``[FAIL] 播种已执行``）被那两行盖住，读起来像「脚本自己坏了」。
    与门 B 同一个修法：先按失败标记点名，再退回尾部。
    """
    lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
    named = [ln for ln in lines if "[FAIL]" in ln or "✗" in ln]
    return named or lines[-6:]


def run(cmd: list[str], timeout: int = 1800, strict_floor: bool = False) -> tuple[int, str]:
    """跑一个子进程。

    ``strict_floor=True`` 时给子进程带上 ``AF_UI_STRICT_FLOOR=1``（开关名只有一个
    来源 ``_ui_ruler.STRICT_FLOOR_ENV``）。**只门 C 用它**：横向验收
    （``verify_ui_all.sh``）一直开着这一档，门 C 是这个语义的**另一个**消费端 ——
    不同口径的两个出口必然漂移（第 89 轮实测：``check_doc_env_contract`` 下限 7、
    实测 9，在门 C 报「通过」，只在横向验收里才露成「下限陈旧(5)」）。
    门 A（pytest）与门 B（变异）不受它影响，故默认关。
    """
    child_env = env()
    if strict_floor:
        child_env[STRICT_FLOOR_ENV] = "1"
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(ROOT),
            env=child_env,
            capture_output=True,
            text=True,
            timeout=timeout,
            encoding="utf-8",
            errors="replace",
        )
    except subprocess.TimeoutExpired as exc:
        # 超时也必须**带回子进程已经打印的那部分输出**（理由见 EXIT_TIMEOUT 的注释）。
        partial = child_text(exc.stdout) + child_text(exc.stderr)
        return EXIT_TIMEOUT, partial + f"\n**超时**：{timeout}s 内没跑完，子进程已被杀\n"
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def server_is_up(base: str) -> bool:
    """服务在不在。**问活的对象**，不猜（第 30 轮的规矩）。"""
    try:
        import httpx

        with httpx.Client(timeout=5, trust_env=False) as c:
            return c.get(base + "/health").status_code == 200
    except Exception:  # noqa: BLE001
        return False


def mutation_batches(mut_only: str) -> tuple[list[str], bool]:
    """门 B 这一轮按哪些批跑；第二个返回值表示是否「全量」。

    子集模式（`--mutations`）只有一批，且**不做覆盖校验**（它本来就没跑全量）；
    全量模式按 `MUTATION_BATCHES` 分片。抽成纯函数，让守卫测试能直接断言
    「全量 = 6 批」「子集 = 1 批」——否则分片清单被掏空（退化成只跑一批）
    时没有任何东西会说话。
    """
    if mut_only:
        return [mut_only], False
    return list(MUTATION_BATCHES), True


def parse_mutation_batch(out: str) -> tuple[int, int]:
    """从一批变异框架的输出里读 ``(实跑条数, 锚点总数)``；读不到的记 ``-1``。

    **为什么要读条数**：分片的绿不等于全量的绿 —— 前缀分组漏了编号、或某批
    静默只跑了一部分，退出码都可能是 0。只有「各批实跑之和 == 锚点总数」
    才能证明这一轮真的把全量都量了。
    """
    ran = anchors = -1
    m = re.search(r"本轮范围：.*?（(\d+) 条）", out)
    if m:
        ran = int(m.group(1))
    m = re.search(r"锚点自检 通过（(\d+) 条变异的锚点都在）", out)
    if m:
        anchors = int(m.group(1))
    return ran, anchors


class OptionError(ValueError):
    """命令行参数给坏了。**必须报错**，不许替换成另一个范围（第 100 轮）。"""


def option_value(argv: list[str], name: str) -> str | None:
    """读 ``--name value`` 或 ``--name=value``；没给返回 ``None``。

    **第 100 轮**：原先三处参数都是「``name`` 在 argv 里且后面还有元素」才读值，
    于是两种坏输入会**静默变成另一种跑法**：
    ``--stages`` 放末尾 → 保持默认 ``"abcd"``（想缩范围却跑了全量）；
    ``--stages=c`` → 等号写法整个被忽略（同样跑全量）。
    「显式给了」与「没给」在行为上必须不同；给了但给坏了，就要报错。
    """
    prefix = name + "="
    hits = [a for a in argv if a == name or a.startswith(prefix)]
    if not hits:
        return None
    if len(hits) > 1:
        raise OptionError(f"{name} 出现了 {len(hits)} 次 —— 只许给一次")
    if hits[0] == name:
        i = argv.index(name)
        if i + 1 >= len(argv) or argv[i + 1].startswith("--"):
            raise OptionError(f"{name} 后面没有值 —— 不许把它当成默认全量")
        return argv[i + 1]
    return hits[0][len(prefix) :]


#: ``--stages`` 允许的分隔符（用法文档承诺「逗号分隔」，实现必须真吃）。
_STAGE_SEPARATORS = ",;|/ \t"


def parse_stages(raw: str | None) -> str:
    """校验 ``--stages`` 的值；缺省 = 全跑，给错 = 报错。

    判据：阶段名是**封闭集合**（a/b/c/d）。未知字母若被静默忽略，
    用户以为选了某阶段、实际没选，汇总还会照常给结论。

    分隔符：用法第 28 行写的是「逗号分隔」，而实现原先按**单字符**校验，
    于是 ``--stages=b,c`` 被逗号顶死、报「未知阶段 ,」—— 文档承诺的写法
    链路里根本不消费（第 114 轮收尾时我自己踩的就是这条）。现在先把分隔符
    剥掉再校验字母；**剥完为空仍要报错**，不许静默回落成全跑。
    """
    if raw is None:
        return "abcd"
    value = raw.strip().lower()
    for sep in _STAGE_SEPARATORS:
        value = value.replace(sep, "")
    if not value:
        raise OptionError("--stages 只有分隔符（至少给一个阶段，如 --stages=b,c）")
    bad = sorted(set(value) - set("abcd"))
    if bad:
        raise OptionError(f"--stages 含未知阶段 {'/'.join(bad)}（只接受 a/b/c/d）")
    return value


USAGE = """用法：
    python scripts/final_sweep.py [--fast] [--stages=a,b,c,d] [--base URL] [--mutations=M1,...]

阶段：a 回归 / b 变异 / c 横向尺子 / d 浏览器走查
不带参数 = 全量四道门（约 15 分钟）；--fast = 只跑 A + C。
退出码：0 可以收尾 / 1 还不能（有失败） / 2 参数错误 / 4 证据不全（有阶段没跑）。
"""

#: 接受「``--名字 值``」写法的选项；其余以 ``-`` 开头的参数一律报错。
_VALUE_OPTIONS = ("--stages", "--base", "--mutations")


def validate_argv(argv: list[str]) -> None:
    """拒绝未知参数与多余的位置参数（第 123 轮 W64）。

    原先 ``--help`` 与任何拼错的选项都被静默忽略，而默认行为是**跑全量**：
    想查用法却触发了最重的写操作。查用法是只读意图，未知参数也必须报错，
    而不是换一种跑法（与 ``option_value`` 的「不许把它当成默认全量」同一判据）。
    """
    skip_next = False
    for arg in argv:
        if skip_next:
            skip_next = False
            continue
        if arg in ("--help", "-h", "--fast"):
            continue
        if arg in _VALUE_OPTIONS:
            skip_next = True
            continue
        if any(arg.startswith(name + "=") for name in _VALUE_OPTIONS):
            continue
        raise OptionError(f"未知参数 {arg}（用 --help 看用法）")


def main() -> int:
    argv = sys.argv[1:]
    if "--help" in argv or "-h" in argv:
        print(USAGE)
        return 0
    #: 要跑哪些阶段（默认全跑）。
    #: 存在理由：守卫测试不能通过本脚本再跑一遍 pytest ——
    #: 那会**递归**（test_final_sweep → final_sweep → pytest → test_final_sweep），
    #: 实测直接把机器拖到被 SIGTERM。测试用 `--stages=c` 只跑横向。
    #: **第 100 轮**：解析改为严格 —— 缺值/等号写法/未知阶段都报错（退出码 2）。
    #: **第 123 轮**：``--help`` 打印用法后退出 0；未知参数报错（退出码 2），不再静默跑全量。
    try:
        validate_argv(argv)
        stages = parse_stages(option_value(argv, "--stages"))
        base = option_value(argv, "--base") or default_base()
        mut_only = option_value(argv, "--mutations") or ""
    except OptionError as exc:
        print(f"参数错误：{exc}")
        print(USAGE)
        return 2
    fast = "--fast" in argv
    want = lambda k: k in stages  # noqa: E731
    #: **第 94 轮**：只跑指定变异编号（逗号分隔），把「全量门 B」降频。
    #: 纯增量轮次（只新增尺子/测试/锚点，没动现有锚点的目标文件）不必每回等
    #: 全量的 ~40 分钟；改了现有锚点目标文件的轮次才需要留空跑全量。
    #: 留空 = 全量（默认行为不变）；范围会如实打进汇总，不会被当成「全量已过」。

    ruler = Ruler("final_sweep", min_checks=MIN_CHECKS)
    #: **真正跑过且失败**的阶段（与「未执行」分开数）。
    stage_failures: list[str] = []
    up = server_is_up(base)
    print(f"服务 {base}：{'在' if up else '**不在**'}" f"{'' if up else '（需要服务的阶段会记「未执行」）'}")
    print()

    # ---- A 回归 ----
    if not want("a"):
        ruler.check(False, "A 回归全绿（pytest）", "--stages 未选：**不算通过**")
    else:
        print("== A 回归 ==")
        rc, out = run([PY, "-m", "pytest", "tests/", "-q", "--no-cov", "-p", "no:cacheprovider"])
        tail = [ln for ln in out.strip().splitlines() if "passed" in ln or "failed" in ln or "error" in ln]
        ruler.check(rc == 0, "A 回归全绿（pytest）", tail[-1] if tail else f"rc={rc}")
        if rc != 0:
            stage_failures.append("A 回归")
            print("\n".join(out.strip().splitlines()[-12:]))

    # ---- B 变异 ----
    b_no_env = False
    if fast or not want("b"):
        ruler.check(False, "B 变异检验（本轮跳过）", "--fast/--stages 未跑：**不算通过**")
    else:
        print("== B 变异 ==")
        batches, full = mutation_batches(mut_only)
        if full:
            print(f"  范围：全量，分 {len(batches)} 批（每批一个独立进程）：{'、'.join(batches)}")
        else:
            print(f"  范围：子集 {mut_only}（未跑全量 —— 本轮没有改动现有锚点的目标文件）")
        rc = 0
        ran_total = 0
        anchor_total = -1
        batches_run = 0
        summaries: list[str] = []
        for i, batch in enumerate(batches, 1):
            batches_run = i
            rc_i, out = run([PY, "scripts/check_guards_mutation.py", "--only", batch], timeout=MUTATION_BATCH_TIMEOUT)
            ran, anchors = parse_mutation_batch(out)
            ran_total += max(ran, 0)
            if anchors > 0:
                anchor_total = anchors
            tail = [ln for ln in out.strip().splitlines() if "条变异被守卫抓住" in ln]
            summaries.append(tail[-1] if tail else f"rc={rc_i}")
            if full:
                print(f"  批 {i}/{len(batches)} [{batch}] rc={rc_i}  {summaries[-1]}")
            if rc_i != 0:
                rc = rc_i
                #: **第 98 轮**：把子进程自己给的原因打出来。原先这里只留一行
                #: `rc=N`，于是「没量成」的原因（第 95 轮实测：解释器是「存在但
                #: 已损坏」的托管 Python，`Lib` 缺失）在收尾输出里**整个消失**，
                #: 只能人肉把门 B 重跑一遍才看得见 —— 判「证据不全」却不给证据。
                #:
                #: **第 115 轮补第二层**：同一条「取尾部 6 行」的兜底，对**变异存活**
                #: 恰好把最该看的那一行丢掉。子进程是按编号顺序逐条打印的，
                #: 「M666 … -> 未被抓住 ✗」埋在 112 行中间，而尾部 6 行全是排在它后面的
                #: 「已抓住 ✓」—— 本轮门 B 报 111/112，收尾输出里**读不出是哪一条**，
                #: 只能把整批复跑一遍（约 25 分钟 ×2）才知道。判「哪条守卫没牙」却不给编号，
                #: 与第 95 轮「诊断在子进程边界上被吞掉」是同一类病，同一个修法：
                #: **先按 verdict 关键词点名，再退回尾部。**
                lines = out.strip().splitlines()
                reason = [
                    ln for ln in lines
                    if "**没量成**" in ln or "解释器：" in ln or "现象：" in ln
                ]
                if not reason:
                    #: 变异存活 / 没量成 / 装不上片段：这三类必须**逐条点名编号**。
                    #:
                    #: **第 116 轮**：上一版按 verdict 文案枚举（只认「未被抓住」），
                    #: 于是「没量成 ✗」这一档照旧漏掉 —— 全量门 B 报 109/111，
                    #: 点名区却只打出四条「已抓住 ✓」（尾部兜底），哪两条没量成
                    #: 又得整批复跑才知道。两者在行里共用标记 `✗`，判据就收成
                    #: 「这行里有 ✗」，而不是背文案（背文案就等着第三次漏）。
                    reason = [ln for ln in lines if "✗" in ln or "SETUP-FAIL" in ln]
                if not reason:
                    reason = lines[-6:]
                print("  失败原因（子进程输出）：")
                print("\n".join("    " + ln.strip() for ln in reason))
                break
        # 「分片的绿 ≠ 全量的绿」：各批实跑之和必须等于锚点自检的总数，
        # 否则说明前缀分组漏了编号或某批没跑全 —— 这种绿不许算通过（第 95 轮）。
        #: **第 100 轮**：失败提前 break 时也要如实报告「跑了几批」——原先这条
        #: 校验只在 rc == 0 时才执行，于是「只跑了 1/6 批」在汇总里完全看不见，
        #: 而断言标签还写着「全抓住（分 6 批）」。
        cover_note = ""
        if full and batches_run < len(batches):
            cover_note = (
                f"未跑完：已跑 {batches_run}/{len(batches)} 批，共 {ran_total} 条"
                f"（锚点自检总数 {anchor_total}）—— 剩下的批没有被量"
            )
        elif full and (anchor_total <= 0 or ran_total != anchor_total):
            cover_note = (
                f"覆盖不全：各批实跑合计 {ran_total} 条，" f"锚点自检总数 {anchor_total} —— 分片的绿不等于全量的绿"
            )
            if rc == 0:
                rc = 1
        # 第 85 轮：变异框架自己能量到时才采信读数（它现在会把「解释器起不了
        # pytest」这类**没量成**报成 rc=4）—— 那是「未执行」，不是「真失败」。
        if rc == EXIT_NO_ENV:
            b_no_env = True
            ruler.check(False, "B 变异检验（无环境）", "未执行：**不算通过**")
        else:
            if full and rc == 0:
                b_label = f"B 变异检验全抓住（分 {len(batches)} 批，共 {ran_total} 条）"
            elif full:
                #: 失败时不许写「全抓住」与「分 N 批」——这两句都不是事实。
                b_label = f"B 变异检验未通过（已跑 {batches_run}/{len(batches)} 批，" f"共 {ran_total} 条）"
            else:
                b_label = f"B 变异检验（子集 {mut_only}）"
            ruler.check(rc == 0, b_label, cover_note or (summaries[-1] if summaries else f"rc={rc}"))
            if rc != 0:
                stage_failures.append("B 变异检验")

    # ---- C 横向 ----
    print("== C 横向尺子 ==")
    skipped: list[str] = []
    failed: list[str] = []
    #: 跑了、但尺子报「无环境」(4) 的那些 —— 也是「没量成」，**不是**「被测对象有毛病」。
    #: **第 85 轮**：`final_sweep` 是 `verify_ui_all.sh` 之外**另一个** 4 的消费端，
    #: 这里原先只写 `if rc != 0` → 把「浏览器栈不可用（无环境 4）」与「真有毛病（1）」
    #: 混成一类，于是尺子明明在说「这次没量成」，汇总却报「还不能收尾」。修法与 R82 的
    #: `record_rc()` 同：**把 4 记进「未执行」，其余非 0 才是「失败」**。
    no_env: list[str] = []
    #: 尺子报「下限陈旧」(5) 的那些 —— **第 89 轮**：字面量地板与现场实测对不上
    #: （闸门比记录时松了）。它仍是**必须修**的（不收尾也行，但不能当成「通过」），
    #: 单独列出来是为了让根因可读：这不是「被测对象有毛病」，是**尺子抱着旧数字**。
    stale: list[str] = []
    for script, needs_server in (HORIZONTAL if want("c") else []):
        if needs_server and not up:
            skipped.append(script)
            print(f"  --   {script:34s} 未执行（需要服务）")
            continue
        # 门 C **打开严格档**（第 89 轮）：与 `verify_ui_all.sh` 同口径，否则
        # 「地板陈旧」在收尾这里与「通过」同形 —— 实测它藏了 R88 一整轮。
        rc, out = run([PY, f"scripts/{script}", base] if needs_server else [PY, f"scripts/{script}"], strict_floor=True)
        verdict = ""
        for ln in out.splitlines():
            if "判定" in ln:
                verdict = ln.strip()
        if rc == EXIT_NO_ENV:
            no_env.append(script)
            print(f"  --   {script:34s} rc=4  未执行（无环境）")
            continue
        if rc == EXIT_FLOOR_STALE:
            stale.append(script)
            failed.append(f"{script}（下限陈旧）")
            stage_failures.append(script)
            print(f"  STALE {script:34s} rc=5  下限陈旧  {verdict}")
            continue
        print(f"  {'ok  ' if rc == 0 else 'FAIL'} {script:34s} rc={rc}  {verdict}")
        if rc != 0:
            failed.append(f"{script}（rc={rc}）")
            stage_failures.append(script)
    if stale:
        print(
            f"  **下限陈旧**：{len(stale)} 把尺子的字面量地板与实测不符 —— "
            f"这不是被测对象有毛病，是尺子抱着旧数字，请回填成实测值：{'、'.join(stale)}"
        )
    if want("c"):
        ruler.check(
            not failed,
            "C 横向尺子全部通过",
            "、".join(failed) if failed else f"{len(HORIZONTAL) - len(skipped) - len(no_env)} 把全部通过",
        )
    else:
        # 未选 C 时 failed/skipped 都是空，原来照样打印「21 把全部通过」——
        # 「跳过的绿」比红更糟：读的人只看到全部通过（第 125 轮 W67）。
        ruler.check(False, "C 横向尺子全部通过", "--stages 未选 C：**不算通过**")
    # **未执行不等于通过** —— 这一条是本脚本的核心。
    ruler.check(
        not skipped and not no_env and want("c"),
        "C 横向尺子没有「未执行」的",
        (
            "、".join(skipped + no_env)
            if (skipped or no_env)
            else (f"{len(HORIZONTAL)} 把全跑了" if want("c") else "--stages 未选 C")
        ),
    )

    # ---- D 走查 ----
    #: 走查返回「无环境」(4)（浏览器栈不可用 / 没播种）—— 同样只算「未执行」。
    walk_no_env = False
    if fast or not want("d"):
        ruler.check(False, "D 浏览器走查（本轮跳过）", "--fast/--stages 未跑：**不算通过**")
    elif not up:
        ruler.check(False, "D 浏览器走查（没起服务）", "未执行：**不算通过**")
    else:
        print("== D 浏览器走查 ==")
        rc, out = run([PY, "scripts/verify_ui_walk.py", base], timeout=WALK_TIMEOUT)
        tail = [ln for ln in out.strip().splitlines() if "尺子判定" in ln or "汇总" in ln]
        if rc == EXIT_TIMEOUT:
            # 挂死也是缺陷，而且**卡在哪一页本身就是证据** —— 子进程逐页打印，
            # 最后几行就是「走到哪」。这段原先随 traceback 一起丢了（第 116 轮实测）。
            reached = [ln for ln in out.strip().splitlines() if ln.strip()][-3:]
            print(f"  D 走查超时（{WALK_TIMEOUT}s），子进程最后打印：")
            print("\n".join("    " + ln.strip() for ln in reached))
        if rc == EXIT_NO_ENV:
            walk_no_env = True
            ruler.check(False, "D 浏览器走查（无环境）", "未执行：**不算通过**")
        else:
            if rc not in (0, EXIT_TIMEOUT):
                print("  失败原因（子进程输出）：")
                print("\n".join("    " + ln for ln in failure_lines(out)))
            ruler.check(
                rc == 0,
                "D 浏览器走查全过（含播种）",
                f"超时 {WALK_TIMEOUT}s（没量完）" if rc == EXIT_TIMEOUT
                else (" / ".join(tail[-2:]) if tail else f"rc={rc}"),
            )
            if rc != 0:
                stage_failures.append("D 浏览器走查")

    print()
    print("=" * 60)
    # 「未执行」与「真失败」必须分开数（第 66 轮的账）：
    #   只有未执行 → **证据不全**（这次没量全，去补环境）
    #   有真失败   → **还不能收尾**（真有东西坏了，去修）
    # 两者修法相反，退出码也必须不同。
    not_run: list[str] = list(skipped) + list(no_env)
    if fast or not want("b"):
        not_run += ["B 变异检验"]
    elif b_no_env:
        not_run += ["B 变异检验（无环境）"]
    if fast or not want("d"):
        not_run += ["D 浏览器走查"]
    elif walk_no_env:
        not_run += ["D 浏览器走查（无环境）"]
    if not want("a"):
        not_run += ["A 回归"]
    if not want("c"):
        not_run += ["C 横向尺子"]
    if stage_failures:
        print(f"结论：**还不能收尾** —— 这些阶段真的失败了：{'、'.join(stage_failures)}")
    elif not_run:
        print(f"结论：**证据不全** —— 这些阶段未执行（未执行 ≠ 通过）：{'、'.join(not_run)}")
        ruler.mark_no_env("未执行的阶段：" + "、".join(not_run))
    else:
        print("结论：**可以收尾** —— A/B/C/D 四条同时成立，且没有未执行的阶段。")
        if mut_only:
            print(
                f"      （门 B 本轮跑的是**子集 {mut_only}** —— 未跑全量；"
                "改动了现有锚点目标文件的轮次请留空 `--mutations` 跑全量。）"
            )
    print("=" * 60)
    return ruler.finish()


if __name__ == "__main__":
    sys.exit(main())
