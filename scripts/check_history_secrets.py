#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""check_history_secrets.py —— **git 历史**里有没有真密钥（第 105 轮，H12）。

## 为什么还要扫历史（第 93 轮只扫了「当前被跟踪的文件」）

第 93 轮的 `check_secret_scan.py` 只看 `git ls-files` —— 那挡住的是「以后
再误提交」。它挡不住**已经提交过**的东西：一个密钥在某个历史提交里出现过，
即使后来删掉、工作区现在是干净的，它仍然躺在 `.git` 里 —— 任何能 `clone`
的人都拿得到。`SECURITY.md` 若只承诺「当前文件干净」，那是把历史留在了盲区。

## 口径

* **对象来源**：`git rev-list --objects --all`（所有 ref 可达的对象），
  再用 `cat-file --batch` 读 blob 正文 —— 不 checkout、不改工作区；
* **规则**：**直接复用** `check_secret_scan.RULES`（一种语义一个来源）；
* **不打印密钥**：报告里只有「路径 / 规则 / 次数 / 指纹（sha256 前 12 位）/
  行号」，连截断的片段都不打 —— 审计报告本身不许成为新的泄露面；
* **白名单**：`HISTORY_ALLOWLIST` 只按路径放行「规则表自身」（扫描器样本文件），
  其余**一律按 `(路径, 指纹, 规则)` 三元组逐条放行**（`BENIGN_FIXTURES`）——
  路径级放行等于把整个文件的审计目标藏起来，日后混进真密钥就报不出来。
  放行登记只许落在 `tests/` 与 `scripts/` 下，条条带理由，并在自检里验；
* **没量成**：git 不可用 / 历史读不出 → `mark_no_env()` → 退出码 4，
  与「历史干净」区分。

用法：
    python scripts/check_history_secrets.py [--self-check] [--json]
退出码同共享尺子（0 通过 / 1 有失败 / 2 自检失败 / 3 没量 / 4 无环境 / 5 下限陈旧）。
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts._ui_ruler import Ruler  # noqa: E402
from scripts.check_secret_scan import RULES  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / "logs" / "history-secrets.json"

#: 历史里**允许**出现「像密钥」字面量的路径 → 理由。
#: 只放测试夹具/文档示例；每一条都必须在自检里通过「理由非空」。
#: 第 105 轮首次审计时按实测逐条登记（见报告）。
HISTORY_ALLOWLIST: dict[str, str] = {
    "scripts/check_secret_scan.py": "规则表/自检样本本身写着这些模式（不是真密钥）",
}

#: **测试夹具放行**：按「路径 + 规则 + 指纹」逐条放行，**不按路径**放行。
#:
#: 为什么需要它（第 113 轮实测）：第 108 轮的交付包测试曾把
#: 一个**假** PEM 头写成字面量提交进历史（`tests/test_handover.py:43`）。
#: 该文件当前版本已改成运行时拼接（不再命中），但历史 blob 里的那份永远在。
#: 若按路径整条放行，同一路径日后混进**真**密钥就再也报不出来；
#: 按指纹放行只放过「就是这一处」，别的命中照样判负。
BENIGN_FIXTURES: list[dict[str, str]] = [
    {
        "path": "tests/test_handover.py",
        "fingerprint": "3021d90eb943",
        "rule": "PEM 私钥块",
        "reason": "第 108 轮交付包测试造的假私钥头（只有 PEM 头、没有密钥体），"
        "工作区现行版本已改为运行时拼接，命中只存在于历史 blob",
    },
]

#: 允许被放行的路径前缀 —— 生产代码里出现「像密钥」的字面量永远不许放行。
_FIXTURE_PATH_PREFIXES = ("tests/", "scripts/")

#: **已裁定**的历史暴露（按路径 + 指纹），不是「白名单」，是**待轮换的旧账**。
#:
#: 公开快照由干净工作树导出，只保留一个初始提交，不继承旧私有仓库的历史对象，
#: 因此这里没有登记项。**新增命中**一律判负；若将来从旧历史转公开，必须先重写历史，
#: 而不是在这里留一条「已知暴露」当作豁免。
KNOWN_EXPOSURES: list[dict[str, str]] = []

#: 下限（先量后设）：公开快照只有 1 个提交、约 460 个 blob。
#: 它挡的是「git 读空了却报干净」。
MIN_COMMITS = 1
MIN_BLOBS = 400

#: 判据自身的 record() 条数
#: （commits / blobs / 规则表 / 新增命中 / 已知暴露 / 报告落盘）。
MIN_CHECKS = 6

#: 单条规则在单个 blob 里的命中数上限（防止一份巨大夹具把内存/报告撑爆）。
MAX_HITS_PER_BLOB = 100


def _git_bytes(*args: str, stdin: bytes | None = None) -> bytes | None:
    """跑一条 git 命令；**失败返回 None**（=没量成），不抛异常。"""
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(ROOT),
            input=stdin,
            capture_output=True,
            timeout=300,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout


def all_objects() -> tuple[int, list[tuple[str, str]]] | None:
    """``(commit 数, [(blob sha, 路径), ...])``；读不出返回 None。"""
    count_raw = _git_bytes("rev-list", "--count", "--all")
    listing = _git_bytes("rev-list", "--objects", "--all")
    if count_raw is None or listing is None:
        return None
    try:
        commits = int(count_raw.strip() or b"0")
    except ValueError:
        return None
    pairs: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for line in listing.decode("utf-8", "replace").splitlines():
        parts = line.split(" ", 1)
        if len(parts) != 2:
            continue  # 无路径的是 commit/tree 行
        sha, path = parts
        if not re.fullmatch(r"[0-9a-f]{40}", sha):
            continue
        key = (sha, path)
        if key in seen:
            continue
        seen.add(key)
        pairs.append(key)
    return commits, pairs


def _read_blobs(shas: list[str]) -> dict[str, bytes]:
    """一次 `cat-file --batch` 读回全部对象正文；解析失败的跳过（由上层记为没量）。"""
    if not shas:
        return {}
    out = _git_bytes("cat-file", "--batch", stdin=("\n".join(shas) + "\n").encode())
    if out is None:
        return {}
    bodies: dict[str, bytes] = {}
    pos = 0
    while pos < len(out):
        nl = out.find(b"\n", pos)
        if nl < 0:
            break
        header = out[pos:nl].decode("ascii", "replace").split()
        pos = nl + 1
        if len(header) != 3:
            # `<sha> missing` 之类的行没有正文
            continue
        sha, kind, size_s = header[0], header[1], header[2]
        try:
            size = int(size_s)
        except ValueError:
            break
        body = out[pos : pos + size]
        pos += size + 1  # 正文后跟一个换行
        if kind == "blob":
            bodies[sha] = body
    return bodies


def _hits_in_text(text: str) -> list[tuple[str, int, str]]:
    """返回 ``[(规则名, 行号, 指纹), ...]`` —— **不返回命中的原文**。

    规则表复用 `check_secret_scan.RULES`；这里只自己算行号与指纹，
    因为那个模块的 `scan_text()` 按设计只给截断片段，审计报告不该带片段。
    """
    out: list[tuple[str, int, str]] = []
    for name, pat, _why in RULES:
        for m in re.finditer(pat, text):
            lineno = text.count("\n", 0, m.start()) + 1
            fingerprint = hashlib.sha256(m.group(0).encode("utf-8")).hexdigest()[:12]
            out.append((name, lineno, fingerprint))
            if len(out) >= MAX_HITS_PER_BLOB:
                return out
    return out


def _fixture_keys() -> set[tuple[str, str, str]]:
    """夹具放行键集合：`(路径, 指纹, 规则)` 三元组，**不是路径白名单**。"""
    return {(f["path"], f["fingerprint"], f["rule"]) for f in BENIGN_FIXTURES}


def audit() -> dict | None:
    """扫全部历史 blob，返回报告字典；读不出返回 None。"""
    meta = all_objects()
    if meta is None:
        return None
    commits, pairs = meta
    allowed = {p.replace("\\", "/") for p in HISTORY_ALLOWLIST}
    targets = [(sha, path) for sha, path in pairs if path.replace("\\", "/") not in allowed]
    bodies = _read_blobs(sorted({sha for sha, _path in targets}))
    if not bodies:
        return None

    known_keys = {(k["path"], k["fingerprint"], k["rule"]) for k in KNOWN_EXPOSURES}
    fixture_keys = _fixture_keys()
    findings: list[dict] = []
    scanned = 0
    binary_skipped = 0
    for sha, path in targets:
        body = bodies.get(sha)
        if body is None:
            continue
        if b"\0" in body[:8000]:
            binary_skipped += 1
            continue
        scanned += 1
        text = body.decode("utf-8", "replace")
        norm = path.replace("\\", "/")
        for rule, lineno, fingerprint in _hits_in_text(text):
            findings.append(
                {
                    "path": norm,
                    "blob": sha,
                    "rule": rule,
                    "line": lineno,
                    "fingerprint": fingerprint,
                    "known": (norm, fingerprint, rule) in known_keys,
                    "fixture": (norm, fingerprint, rule) in fixture_keys,
                }
            )
    return {
        "commits": commits,
        "blobs_scanned": scanned,
        "binary_skipped": binary_skipped,
        "allowed_paths": sorted(allowed),
        "findings": findings,
        "new_findings": [f for f in findings if not f["known"] and not f["fixture"]],
        "known_findings": [f for f in findings if f["known"]],
        "fixture_findings": [f for f in findings if f["fixture"]],
    }


def _write_report(report: dict) -> bool:
    try:
        REPORT.parent.mkdir(parents=True, exist_ok=True)
        REPORT.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        return True
    except OSError:
        return False


def self_check(report: dict | None) -> list[str]:
    problems: list[str] = []
    # 敏感性：合成密钥必须被报出来
    sample = "token = '" + "sk-" + "A1b2C3d4E5f6G7h8I9j0" + "'\n"
    if not _hits_in_text(sample):
        problems.append("敏感性失败：合成 sk- 令牌没被报出来")
    # 特异性：干净文本不许误报
    if _hits_in_text("print('hello')\n"):
        problems.append("特异性失败：干净文本被误报")
    # 白名单条条要有理由（没有理由的放行＝把审计目标藏起来）
    for path, why in HISTORY_ALLOWLIST.items():
        if not why.strip():
            problems.append(f"白名单 {path} 没有写明理由")
    # 已知暴露的登记本身也要有牙：路径/指纹/理由缺一不可
    for entry in KNOWN_EXPOSURES:
        if not entry.get("path") or not entry.get("status", "").strip():
            problems.append("已知暴露登记缺路径或状态说明")
        if not re.fullmatch(r"[0-9a-f]{12}", entry.get("fingerprint", "")):
            problems.append(f"已知暴露的指纹格式不对：{entry.get('fingerprint')!r}")
    # 夹具放行必须**窄**：只放测试/脚本路径、只放到具体指纹、条条带理由
    rule_names = {name for name, _pat, _why in RULES}
    for entry in BENIGN_FIXTURES:
        path = entry.get("path", "")
        if not path.startswith(_FIXTURE_PATH_PREFIXES):
            problems.append(f"夹具放行 {path} 不在 tests/ 或 scripts/ 下 —— 生产代码不许放行")
        if not re.fullmatch(r"[0-9a-f]{12}", entry.get("fingerprint", "")):
            problems.append(f"夹具放行的指纹格式不对：{entry.get('fingerprint')!r}")
        if entry.get("rule") not in rule_names:
            problems.append(f"夹具放行登记的规则名不存在：{entry.get('rule')!r}")
        if not entry.get("reason", "").strip():
            problems.append(f"夹具放行 {path} 没有写明理由")
    # 非空性：真仓库必须真扫到历史
    if report is None:
        problems.append("非空性失败：历史读不出来（没量成）")
        return problems
    if report["commits"] < MIN_COMMITS:
        problems.append(
            f"非空性失败：只读到 {report['commits']} 个提交（下限 {MIN_COMMITS}）" " —— 历史没读全，「干净」不可采信"
        )
    if report["blobs_scanned"] < MIN_BLOBS:
        problems.append(f"非空性失败：只扫到 {report['blobs_scanned']} 个 blob（下限 {MIN_BLOBS}）")
    return problems


def main() -> int:
    report = audit()
    if "--self-check" in sys.argv:
        problems = self_check(report)
        if problems:
            print("尺子自检失败（这次的数字不可采信）：")
            for p in problems:
                print(f"  · {p}")
            return 2
        print("尺子自检 通过 · 四侧（敏感性/特异性/非空性/白名单理由）都成立")
        return 0

    ruler = Ruler("history_secrets", MIN_CHECKS)
    if report is None:
        ruler.mark_no_env("git 历史读不出（git 不在、不是仓库、或 cat-file 失败）")
        return ruler.finish()

    problems = self_check(report)
    if problems:
        print("  尺子自检 失败")
        for p in problems:
            print(f"  **失败** {p}")
        print("  尺子自检失败 —— 下面的数字不可采信")
        return 2
    print("  尺子自检 通过（敏感性 + 特异性 + 非空性 + 白名单理由）")

    new_findings = report["new_findings"]
    known_findings = report["known_findings"]
    ruler.record(report["commits"] >= MIN_COMMITS, "读到的提交数", f"{report['commits']} 个（下限 {MIN_COMMITS}）")
    ruler.record(
        report["blobs_scanned"] >= MIN_BLOBS, "扫到的历史 blob 数", f"{report['blobs_scanned']} 个（下限 {MIN_BLOBS}）"
    )
    ruler.record(len(RULES) >= 5, "复用的密钥规则数", f"{len(RULES)} 条")
    ruler.record(not new_findings, "历史里的**新增**密钥命中数（必须为 0）", f"{len(new_findings)} 处")
    # 登记必须与历史对得上：历史被改写/克隆不全时，「已知暴露消失」不能
    # 静默变成「干净了」—— 那会让待轮换的旧账连记录一起消失。
    seen = {(f["path"], f["fingerprint"], f["rule"]) for f in known_findings}
    missing = [k for k in KNOWN_EXPOSURES if (k["path"], k["fingerprint"], k["rule"]) not in seen]
    ruler.record(
        not missing,
        "已知暴露登记仍能对上历史（不是白名单）",
        f"{len(known_findings)} 处命中、登记 {len(KNOWN_EXPOSURES)} 条"
        + (f"、对不上 {len(missing)} 条" if missing else ""),
    )
    wrote = _write_report(report)
    ruler.record(wrote, "审计报告落盘（logs/history-secrets.json）", "已写入" if wrote else "写不进去")

    print(
        f"扫描范围：{report['commits']} 个提交 · {report['blobs_scanned']} 个入库文件"
        f"（跳过二进制 {report['binary_skipped']} 个）"
    )
    for f in known_findings:
        print(
            f"  [已知暴露] {f['path']}:{f['line']} {f['rule']}" f"（指纹 {f['fingerprint']}）—— 待撤销，见 SECURITY.md"
        )
    for f in report["fixture_findings"]:
        print(
            f"  [夹具放行] {f['path']}:{f['line']} {f['rule']}"
            f"（指纹 {f['fingerprint']}）—— 按具体指纹放行，同路径别的命中仍判负"
        )
    if new_findings:
        by_path: dict[str, int] = {}
        for f in new_findings:
            by_path[f["path"]] = by_path.get(f["path"], 0) + 1
        for path in sorted(by_path, key=lambda k: -by_path[k])[:20]:
            print(f"  **失败** {path}：{by_path[path]} 处新命中")
        print("  命中明细（不含密钥原文）见 logs/history-secrets.json")
    elif not known_findings:
        print("  全部历史文件干净（白名单路径已按理由放行）")
    else:
        print("  没有新增命中；已知暴露需按 SECURITY.md 的轮换记录处理")
    return ruler.finish()


#: 命令行面（第 128 轮 W66）：拼错的开关必须当场报错，不能静默跑全量。
_ARGS = {"prog": "check_history_secrets.py", "summary": "提交历史里的密钥扫描", "flags": ("--self-check",), "positional": 0}


if __name__ == "__main__":
    from _cli_guard import guard

    _rc = guard(sys.argv[1:], **_ARGS)
    if _rc is not None:
        sys.exit(_rc)
    sys.exit(main())
