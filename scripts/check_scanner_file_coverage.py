#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""check_scanner_file_coverage.py —— 扫描器「读了多少个文件」得是能观察的数。

第 46 轮新增。这一轮把第 45 轮的教训（**「判不了」是第三种状态，必须有第三种输出**）
做成一把横跨多个扫描器的尺子。

**取证（决定性实验）**：把 `app/api/knowledge_base_api.py` 整个移走（27 → 26 个 API 文件），
`check_field_contract.py` 仍然打印 `尺子判定：通过`、`rc=0`、
「扫到字段读取 **251** 处」—— **它一个字都没少，也没提一句**。
根因是三个 `except (OSError, UnicodeDecodeError): continue`：
读不出来的文件**从扫描范围里消失了**，于是「少读了一个文件」与
「那个文件本来就没东西」在输出上完全同形。

本尺子不重复解业务语义，只做一件最小的事：
**在真实文件系统上量「每个被登记的文件，扫描器的 rglob/glob 到底看得见几个」**，
并把「读不出来的」单独报出来。这样任何一次「悄悄少读」都会让数字变化。

用法：
    python scripts/check_scanner_file_coverage.py [--self-check]
退出码同共享尺子。`SCANNERS` 表里的每一条都要能被解析出「它扫的目录 + 后缀」。
"""

from __future__ import annotations

import ast
import io
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts._ui_ruler import Ruler  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]

#: （脚本名, 它扫描的源码里的目录表达式正则）
#: 只登记**会因「读不出来」而静默少读**的扫描器（有 `except ...: continue` 的）。
SCANNERS = [
    ("check_field_contract.py", r"\(ROOT /\s*\"(\w+)\"\)\.rglob\(\"\*\.py\"\)"),
    ("check_field_contract.py", r"API_DIR\s*=\s*ROOT\s*/\s*\"(\w+)\"\s*/\s*\"(\w+)\""),
    # 第 114 轮（W11）：三把「声明了但没被消费」尺子要读整棵 app 树。
    # 一个文件读不出来 = 一整类缺陷从扫描范围里消失，和它们自己要抓的缺陷同形。
    ("check_request_field_consumption.py", r'APP = ROOT / "app"'),
    ("check_enum_branch_coverage.py", r'APP = ROOT / "app"'),
    ("check_unwired_modules.py", r'APP = ROOT / "app"'),
]

#: 每个「扫描器 → 目录」的**实测** .py 数上限（先量后设）。任何一次少读都会掉下去。
#: 用**精确值**而不是「≥ 某数」：本尺子要抓的是「少读了」，不是「目录太小」。
#: 少读一个文件 → 实测值 < 登记值 → 判负。多读（新增文件）也判负 → 提示更新本表
#: （这是刻意的：**扫描范围的变化必须有人过目**）。
EXPECTED = {
    # 第 50 轮：196 → 199（新增 app/models/analysis.py、
    # app/services/analysis_service.py、app/api/analysis_api.py）；
    # 27 → 28（app/api 增 1 个文件）。
    # 第 56 轮：199 → 201（新增 app/api/trash_api.py、
    # app/services/trash_service.py）；28 → 29。
    # 第 60 轮：201 → 203（新增 app/api/help_api.py、
    # app/core/app_info.py）；29 → 30。
    # 第 95 轮：203 → 204（新增 app/monitoring/otlp.py —— OTLP 导出编码器）。
    # 第 96 轮：204 → 207（新增 app/models/experiment.py、app/evaluation/experiments.py
    # —— 数据集实验与回归对比；app/models/workflow_version.py —— 工作流版本快照）。
    # 第 102 轮：207 → 209（新增 app/core/migrations.py —— Alembic 唯一入口；
    # app/services/bootstrap.py —— 管理员创建的唯一实现，从 app/main.py 抽出）。
    # 第 115 轮（死码删除）：209 → 156（删掉 53 个 app 模块：app/ai_models 整包、
    # app.agents 的 11 个旧一代智能体、app.tools.builtin 的 6 个未注册工具、
    # marketplace / notification / prompts / scheduler / utils.exporter /
    # core.{security,cache_advanced,semantic_cache} / monitoring.{log_analyzer,tracing} /
    # retrieval 的 4 个第二套实现 / workflow 的 4 个第二套引擎）。
    # app/api 没动：删的全是「界面有、链路没有」的那一侧，路由一个没少。
    # 第 116 轮（W30 删 app/exceptions/ 整包）：156 → **155**（四把扫 app 全树的尺子同轮改）。
    # 第 118 轮（W27 删第二条智能体栈）：155 → **151**
    # （app/services/qa_service.py 与 app/agents/{base_agent,coordinator,router}.py）。
    # 第 121 轮（W25 审计落库）：151 → **152**（新增 app/models/audit_log.py；
    # 四把扫 app 全树的尺子同轮改）。
    # 第 122 轮（W62/W63 共享客户端与向量库缓存）：152 → **153**
    # （新增 app/core/http_client.py；四把扫 app 全树的尺子同轮改）。
    # 第 124 轮（多副本/跨进程）：153 → **154**（新增 app/core/file_lock.py）。
    # 第 127 轮（W70 跨副本缓存失效）：154 → **155**（新增 app/core/shared_revision.py）。
    # 第 128 轮复测对上：第 127 轮只改了 check_unwired_modules 的登记值，
    # 这四把扫 app 全树的尺子漏了一处 —— 正是本尺子「登记值必须等于实测」要抓的。
    # 第 129 轮（W47 第二套限流）：155 → **154**（删 app/enterprise/rate_limiter.py）。
    # 第 130 轮（W46/W48 未初始化企业栈）：154 → **151**
    # （删 app/enterprise/{database,cache,message_queue}.py）。
    # 第 133 轮（W71）：151 → **152**（新增 app/core/vectorstore_settings.py）。
    # 第 134 轮（W72）：152 → **153**（新增 app/runtime/run_signals.py）。
    # 第 136 轮（W72 残项）：153 → **154**（新增 app/runtime/run_lease.py）。
    # 第 137 轮（W72 最后残项）：154 → **155**（新增 app/core/cluster_stats.py）。
    # 第 144 轮（登录验证码）：155 → **156**（新增 app/core/captcha.py）；
    # 这一轮只跑了局部套件，没跑门 C，四处登记表漏改，第 145 轮全量跑才抓到。
    # 第 149 轮（入库队列）：156 → **159**（新增 app/models/ingest_task.py、
    # app/services/ingest_queue.py、app/worker.py）。**同一类漏改第二次发生**：
    # 这一轮又只跑了局部套件，直到全量里 final_sweep 的「没服务应为 4」变红才暴露
    # —— check_scanner_file_coverage 全量跑是登记表漏改的唯一现场。
    ("check_field_contract.py", "app"): 164,
    ("check_field_contract.py", "app/api"): 31,
    # 第 114 轮（W11）：三把新尺子扫的都是 app 全树（同一个实测值）。
    ("check_request_field_consumption.py", "app"): 164,
    ("check_enum_branch_coverage.py", "app"): 164,
    ("check_unwired_modules.py", "app"): 164,
}

#: 每个「扫描器 → 目录」在文件系统上的真实文件数下限（保底，防目录被清空）。
#: 第 209 轮：`app` 实测 160（第 199 轮新增 `app/models/kb_tag_link.py` 时没回填，
#: 这一轮跑尺子才发现登记比实测少 1 —— 「多读了 1 个」和「少读了」一样要报）。
#: 第 210 轮新增 `app/utils/text.py`，实测 161。
#: 第 216 轮新增 `app/models/training_model.py` + `app/api/training_model_api.py`，实测 163（api 31）。
MIN_FILES = 20

#: 本尺子的 record 条数（`Ruler.min_checks` 数的是 record() 次数）。
MIN_CHECKS = 2


def _dirs_declared_in(script: Path):
    """从脚本源码里解析出「它扫描的目录集合」。

    只看两类可静态求值的形态：
      · `(ROOT / "app").rglob("*.py")`   —— rglob 的根目录 + 后缀
      · `API_DIR = ROOT / "app" / "api"` —— 一个被 glob 直接用的常量目录
    解析不出来就**报出来**（第 45 轮教训：判不了不能说成没问题），
    返回 ([], [解析失败的原因])。
    """
    try:
        src = script.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return [], [f"读不出 {script.name}：{exc}"]

    dirs: list[Path] = []
    problems: list[str] = []

    # 形态一：(ROOT / "app" ...).rglob("*.py")
    for m in re.finditer(r"\(ROOT\s*/\s*((?:\s*\"[^\"]+\"\s*/?\s*)+)\)\.rglob\(",
                         src):
        parts = re.findall(r"\"([^\"]+)\"", m.group(1))
        dirs.append(ROOT.joinpath(*parts))
    # 形态二：常量目录 + glob
    for m in re.finditer(r"^\s*([A-Z_]+)\s*=\s*ROOT\s*/\s*((?:\"[^\"]+\"\s*/?\s*)+)$",
                         src, re.MULTILINE):
        parts = re.findall(r"\"([^\"]+)\"", m.group(2))
        if m.group(1) in ("APP", "API_DIR", "SCRIPTS", "TESTS", "TEMPLATES"):
            dirs.append(ROOT.joinpath(*parts))

    if not dirs:
        problems.append(f"{script.name}：一个扫描目录都没解析出来")
    return dirs, problems


def _count_py(d: Path) -> int:
    if not d.is_dir():
        return -1  # 目录都不存在，单独报（不混进「0 个文件」）
    return len(list(d.rglob("*.py")))


def collect():
    """返回 (entries, problems)。

    entries = [(脚本名, 目录, 真实 .py 数), ...]
    problems = [不可解析 / 目录不存在 / 低于下限 的说明]
    """
    entries = []
    problems = []
    seen = set()
    for name, _pat in SCANNERS:
        script = ROOT / "scripts" / name
        if not script.exists():
            problems.append(f"找不到 {name}")
            continue
        dirs, probs = _dirs_declared_in(script)
        problems.extend(probs)
        for d in dirs:
            key = (name, str(d))
            if key in seen:
                continue
            seen.add(key)
            n = _count_py(d)
            entries.append((name, d, n))
            try:
                rel_key = str(d.relative_to(ROOT)).replace("\\", "/")
            except ValueError:
                rel_key = str(d)
            exp = EXPECTED.get((name, rel_key))
            if n == -1:
                problems.append(f"{name} 声明的扫描目录不存在：{d}")
            elif n < MIN_FILES:
                problems.append(
                    f"{name} 扫描目录 {rel_key} 只有 {n} 个 .py（下限 {MIN_FILES}）"
                    " —— 扫描范围缩小了"
                )
            elif exp is not None and n != exp:
                direction = "少读了" if n < exp else "多读了"
                problems.append(
                    f"{name} 扫描目录 {rel_key} 实测 {n} 个 .py，登记 {exp} 个"
                    f"（{direction} {abs(n - exp)} 个）—— 「读不到」被静默跳过了"
                )
    return entries, problems


# ---------------------------------------------------------------------------
# 自检：四侧
# ---------------------------------------------------------------------------

def self_check():
    problems = []
    # 非空性：必须解析出至少一条扫描目录
    entries, probs = collect()
    if not entries:
        problems.append("非空性失败：一条扫描目录都解析不出来（尺子已经量不到东西）")
    # 敏感性：造一个不存在的目录，必须被报出来
    fake = ROOT / "app" / "no_such_dir_zzz"
    if _count_py(fake) != -1:
        problems.append("敏感性失败：不存在的目录没被报成 -1")
    # 特异性：真实存在的 app 目录，必须 > 0
    real = _count_py(ROOT / "app")
    if real <= 0:
        problems.append(f"特异性失败：app 目录真实存在却数出 {real} 个 .py")
    # 「低于下限」必须真的会报警：临时把下限抬到不可能的值
    global MIN_FILES
    saved = MIN_FILES
    try:
        MIN_FILES = 10 ** 9
        _e, probs2 = collect()
        if not probs2:
            problems.append("敏感性失败：把下限抬到不可能的值，却没有任何报警")
    finally:
        MIN_FILES = saved
    return problems


def main() -> int:
    if "--self-check" in sys.argv:
        problems = self_check()
        if problems:
            print("尺子自检失败（这次的数字不可采信）：")
            for p in problems:
                print(f"  · {p}")
            return 2
        print("尺子自检 通过 · 四侧（敏感性/特异性/非空性/目标正确）都成立")
        return 0

    ruler = Ruler("scanner_file_coverage", MIN_CHECKS)

    problems = self_check()
    if problems:
        print("  尺子自检 失败")
        for p in problems:
            print(f"  **失败** {p}")
        print("  尺子自检失败 —— 下面的数字不可采信")
        return 2
    print("  尺子自检 通过（敏感性 + 特异性 + 非空性 + 目标正确）")

    entries, problems = collect()
    n_dirs = len(entries)
    n_bad = len(problems)

    ruler.record(n_dirs >= MIN_CHECKS,
                 "解析出来的扫描目录数",
                 f"{n_dirs} 个（下限 {MIN_CHECKS}）")
    ruler.record(n_bad == 0,
                 "扫描范围内「读不到 / 少读」的目录数（必须为 0）",
                 f"{n_bad} 个")

    print(f"扫描器覆盖：{n_dirs} 个目录")
    for name, d, n in entries:
        try:
            rel = d.relative_to(ROOT)
        except ValueError:
            rel = d
        print(f"  · {name:32s} {str(rel):20s} {n} 个 .py")
    print()
    if problems:
        for p in problems:
            print(f"  **失败** {p}")
    return ruler.finish()


#: 命令行面（第 128 轮 W66）：拼错的开关必须当场报错，不能静默跑全量。
_ARGS = {"prog": "check_scanner_file_coverage.py", "summary": "扫描器覆盖：每个被测文件都被某把尺子扫到", "flags": ("--self-check",), "positional": 0}


if __name__ == "__main__":
    from _cli_guard import guard

    _rc = guard(sys.argv[1:], **_ARGS)
    if _rc is not None:
        sys.exit(_rc)
    sys.exit(main())
