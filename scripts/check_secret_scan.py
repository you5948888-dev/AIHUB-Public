#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""check_secret_scan.py —— **被跟踪文件**里有没有真密钥（第 93 轮，E3 供应链安全）。

## 对标取证（见 `.iteration-refinement/benchmark.md` 工程水准 E3）

Dify 在仓库里公开「依赖 bump 披露 + SOC2/ISO27001 说明」；而本项目此前
**既没有 SECURITY.md，也没有 CI 侧的安全扫描** —— 密钥一旦被误提交进版本库，
CI 一句话都不会说（`.env` 被 `.gitignore` 兜住了，但「兜住一部分」不等于「兜住了」）。

本尺子只做**一件最小的事**：把「被 git 跟踪的文件」逐个读一遍，命中密钥模式就报出来。

## 为什么扫「被跟踪文件」而不是「整个工作区」

`.env` 里有真密钥，但它**按设计不进版本库**（`.gitignore`）。若扫整个工作区，
每次本地跑都会命中你在用的 `.env` —— 那不是缺陷，是把「本地配置」误报成「泄露」。
版本库会不会泄露密钥，只取决于**进了版本库的那些文件**，所以口径就取 `git ls-files`。

## 「没量成」不许与「被测对象有毛病」同形（第 66/78/79/80 轮那条判据的又一次应用）

`git ls-files` 跑不通（git 不在、不是仓库）时**不是**「扫到 0 个文件、全部干净」，
而是 `mark_no_env()` → 退出码 **4**。把「没量成」记成「通过」，与记成「有毛病」，
两者都错。

用法：
    python scripts/check_secret_scan.py [--self-check]
退出码同共享尺子（0 通过 / 1 有失败 / 2 自检失败 / 3 没量 / 4 无环境 / 5 下限陈旧）。
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts._ui_ruler import Ruler  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]

#: 规则表：(人名, 正则, 说明)。正则写成**字面量**，判据只看被跟踪文件的正文。
#: 这些模式本身不会命中本文件 —— 正则里的字符类（`[A-Za-z0-9]{20,}` 之类）
#: 让「模式源码」不构成一个连续的真令牌（举例：`sk-[A-Za-z0-9]{20,}` 里的
#: `sk-` 后面紧跟的是 `[`，不是 20 位字母数字）。
RULES: list[tuple[str, str, str]] = [
    ("OpenAI/DeepSeek 风格 sk- 令牌", r"sk-[A-Za-z0-9]{20,}", "形如 sk-… 的 API key"),
    ("GitHub 个人访问令牌", r"ghp_[A-Za-z0-9]{36}", "形如 ghp_… 的 PAT"),
    ("AWS Access Key ID", r"AKIA[0-9A-Z]{16}", "形如 AKIA… 的长期凭证"),
    ("PEM 私钥块", r"-----BEGIN [A-Z ]*PRIVATE KEY-----", "贴进来的私钥文件内容"),
    ("Slack 令牌", r"xox[baprs]-[A-Za-z0-9-]{10,}", "形如 xoxb-… 的机器人令牌"),
]

#: 白名单：允许出现「像密钥」字面量的**文件路径（POSIX 相对仓库根）→ 理由**。
#: 每一条都必须写明理由；白名单本身也要能被自检（见 `self_check`）。
ALLOWLIST: dict[str, str] = {
    "scripts/check_secret_scan.py": "规则表/自检样本本身写着这些模式（不是真密钥）",
}

#: 被跟踪文件数的**非空性下限**（防 `git ls-files` 读空 —— 那样「全部干净」不可采信）。
#: 先量后设：第 93 轮加入本文件时实测 33x 个；文件总数会随迭代增长，故用下限而非等值。
MIN_TRACKED_FILES = 300

#: 规则表条数下限（规则被清空 → 「没命中」这件事没有意义）。
MIN_RULES = 5

#: 本尺子的 record() 条数（`Ruler.min_checks` 数的是 record() 次数）。
MIN_CHECKS = 3


def scan_text(text: str) -> list[tuple[str, str]]:
    """纯函数：在一段文本里找密钥模式，返回 ``[(规则名, 命中片段), ...]``。

    抽成纯函数是为了让 `--self-check` 能直接喂合成文本，不必去动真实仓库，
    也让守卫测试能在临时文件上验证「牙口」。
    """
    hits: list[tuple[str, str]] = []
    for name, pat, _why in RULES:
        for m in re.finditer(pat, text):
            hits.append((name, m.group(0)[:16]))
    return hits


def tracked_files() -> list[str] | None:
    """`git ls-files` 的名单（POSIX 相对路径）。**跑不通就返回 None**（=没量成）。"""
    try:
        proc = subprocess.run(
            ["git", "ls-files", "-z"],
            cwd=str(ROOT), capture_output=True, timeout=120,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    raw = proc.stdout.decode("utf-8", "replace")
    return [p for p in raw.split("\0") if p]


def scan_repo() -> tuple[int, list[str]] | None:
    """扫全部被跟踪文件（跳过白名单），返回 ``(扫描文件数, 问题列表)``。

    返回 ``None`` 表示「没量成」（git 不可用）。
    读不出的文件**不静默跳过**：单列成问题（第 45/46 轮：少读一个文件不许与
    「那个文件本来就没东西」同形）。
    """
    files = tracked_files()
    if files is None:
        return None
    problems: list[str] = []
    scanned = 0
    for rel in files:
        key = rel.replace("\\", "/")
        if key in ALLOWLIST:
            continue
        path = ROOT / rel
        try:
            data = path.read_bytes()
        except OSError as exc:
            problems.append(f"{key}: 读不出（{type(exc).__name__}）—— 不静默跳过")
            continue
        scanned += 1
        text = data.decode("utf-8", "replace")
        for name, hit in scan_text(text):
            problems.append(f"{key}: 命中「{name}」—— {hit}…")
    return scanned, problems


# ---------------------------------------------------------------------------
# 自检：三侧（敏感性 / 特异性 / 非空性）
# ---------------------------------------------------------------------------

def self_check() -> list[str]:
    """证明这把尺子有牙。返回问题列表（空 = 通过）。

    * 敏感性：植入一个**运行时拼出来**的假令牌，必须命中；
    * 特异性：一段干净文本必须**不**命中；
    * 非空性：规则表不能为空；每条规则的 name/pat/why 都要有；
    * 白名单自检：登记的每条路径**真的存在**（否则白名单形同虚设，且迟早变成
      「允许一个不存在的文件」这种无意义条目）。
    """
    problems: list[str] = []
    # 运行时拼出样本（不写字面量，否则本文件会命中自己）。
    planted = "sk-" + "a1B2c3D4" * 3  # 24 位
    if not scan_text(planted):
        problems.append("敏感性失败：植入的假 sk- 令牌没被命中")
    # PEM 样本同样拼出来 —— 直接写字面量会命中本文件。
    pem_sample = "-----BEGIN " + "OPENSSH PRIVATE KEY-----"
    if not scan_text(pem_sample):
        problems.append("敏感性失败：植入的 PEM 私钥块没被命中")
    if scan_text("这是一段没有任何密钥的普通文本，含 sk- 三个字符。"):
        problems.append("特异性失败：干净文本被误报")
    if len(RULES) < MIN_RULES:
        problems.append(f"非空性失败：规则表只有 {len(RULES)} 条（下限 {MIN_RULES}）")
    for name, pat, why in RULES:
        if not (name and pat and why):
            problems.append(f"规则表有条目缺字段：{name!r}")
    for rel, why in ALLOWLIST.items():
        if not (ROOT / rel).exists():
            problems.append(f"白名单指向的文件不存在：{rel}（理由：{why}）")
    return problems


def main() -> int:
    if "--self-check" in sys.argv:
        problems = self_check()
        if problems:
            print("尺子自检失败（这次的数字不可采信）：")
            for p in problems:
                print(f"  · {p}")
            return 2
        print("尺子自检 通过 · 敏感性/特异性/非空性/白名单都成立")
        return 0

    ruler = Ruler("secret_scan", MIN_CHECKS)

    problems = self_check()
    if problems:
        print("  尺子自检 失败")
        for p in problems:
            print(f"  **失败** {p}")
        print("  尺子自检失败 —— 下面的数字不可采信")
        return 2
    print("  尺子自检 通过（敏感性 + 特异性 + 非空性）")

    got = scan_repo()
    if got is None:
        print("**没量成**：`git ls-files` 跑不通（git 不在 / 不是仓库）")
        ruler.mark_no_env("git ls-files 跑不通 —— 这次没量成，不是「全部干净」")
        return ruler.finish()
    scanned, findings = got

    ruler.check(scanned >= MIN_TRACKED_FILES,
                "被跟踪文件数（非空性）",
                f"{scanned} 个（下限 {MIN_TRACKED_FILES}）")
    ruler.check(not findings,
                "命中密钥模式的被跟踪文件数（必须为 0）",
                f"{len(findings)} 处")
    ruler.check(len(RULES) >= MIN_RULES,
                "规则表条数（非空性）",
                f"{len(RULES)} 条（下限 {MIN_RULES}）")

    print(f"被跟踪文件扫描：{scanned} 个（规则 {len(RULES)} 条）")
    if findings:
        print()
        for f in findings:
            print(f"  **失败** {f}")
    return ruler.finish()


#: 命令行面（第 128 轮 W66）：拼错的开关必须当场报错，不能静默跑全量。
_ARGS = {"prog": "check_secret_scan.py", "summary": "被跟踪文件的密钥模式扫描", "flags": ("--self-check",), "positional": 0}


if __name__ == "__main__":
    from _cli_guard import guard

    _rc = guard(sys.argv[1:], **_ARGS)
    if _rc is not None:
        sys.exit(_rc)
    sys.exit(main())
