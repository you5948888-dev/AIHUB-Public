#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""check_dependency_audit.py —— 依赖漏洞审计：新增漏洞一律判负（第 109 轮，H6）。

## 为什么要有基线，而不是「一律 0 漏洞」

2026-10-23 实测（`pip-audit 2.10.1` + OSV 严重度，升级后的锁定环境）：
**16 条公告 / 3 个包**（CRITICAL 3、HIGH 8、MODERATE 1；按去重后的 12 条
公告计）。它们全部是**上游无修复版本**或修复只在 5.x 的包（`chromadb`、
`transformers`、`torch`），且本项目只使用本地/受信模型与本地 Chroma 客户端，
攻击面已逐条写进基线。升级前实测是 120 条 / 21 个包，本轮升级消掉了
`aiohttp`、`starlette`、`pillow`、`unstructured`、`python-jose` 等的高危项。

所以判据分成两档（与历史密钥扫描同一形态）：

* **新增**漏洞（不在基线里）→ **一律失败**；
* **已裁定**的存量漏洞 → 逐条打印；每条必须写明严重度、有无修复、结论。
  上游发布修复后，下一轮升级并**删除基线条目**（脚本会提示「基线已陈旧」）。

## 为什么用「已安装环境」而不是 `-r requirements.lock`

`pip-audit -r` 只解析声明、不看实际装了什么；平台标记、可选依赖、间接依赖
都可能与真实运行环境不同。CI 先 `pip install -r requirements.lock`，再审计
**装出来的环境** —— 审计对象就是实际运行的那一套。

用法：
    python scripts/check_dependency_audit.py [--self-check] [--write-baseline]
退出码：0 通过 / 1 有新增漏洞 / 2 自检或基线损坏 / 4 pip-audit 没量成。
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
# 第 144 轮（W75 残项）：本脚本会打印中文判定（「自检 通过」「**没量成**」），
# 却一直没经过共享尺子 —— 输出编码跟着本机 locale 走，CI 的非 CJK locale 上
# 会 UnicodeEncodeError 崩在收尾打印，退出码读作「有失败」。import 即钉 UTF-8。
from scripts._ui_ruler import EXIT_NOT_MEASURED  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / "security" / "pip-audit-baseline.json"
REPORT = ROOT / "logs" / "pip-audit-current.json"

#: 基线条目的严重度只认这几个（与 OSV 对齐）；UNKNOWN 也要显式写。
SEVERITIES = ("CRITICAL", "HIGH", "MODERATE", "LOW", "UNKNOWN")

#: pip 是安装器本身，不是应用运行时依赖。审计它会把宿主工具链的版本噪音
#: 混进应用基线（CI runner 与本地开发机的 pip 版本不同），却无法通过
#: ``requirements.lock`` 控制。pip 的安全更新由构建环境负责，不在这里判负。
AUDIT_EXCLUDED = {"pip"}


def _pip_audit() -> tuple[dict | None, str]:
    """跑 pip-audit，返回 `(JSON, 错误说明)`；没量成时 JSON 为 None。"""
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "pip_audit", "--format", "json", "--progress-spinner", "off"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=900,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"起不了 pip-audit：{exc!r}"
    # pip-audit 发现漏洞时退出码是 1，JSON 仍然是完整的 —— 不能只看 returncode
    try:
        return json.loads(proc.stdout), ""
    except json.JSONDecodeError:
        detail = (proc.stderr or proc.stdout).strip().splitlines()
        return None, f"pip-audit 没给出 JSON：{(detail[-1] if detail else '无输出')[:300]}"


def findings_from(raw: dict) -> list[dict]:
    """把 pip-audit 的 JSON 拍平成 `[{package, version, id, fixes}]`。"""
    out: list[dict] = []
    for dep in raw.get("dependencies", []):
        if str(dep.get("name", "")).lower() in AUDIT_EXCLUDED:
            continue
        for vuln in dep.get("vulns", []) or []:
            out.append(
                {
                    "package": dep.get("name", "?"),
                    "version": dep.get("version", "?"),
                    "id": vuln.get("id", "?"),
                    "fixes": sorted(vuln.get("fix_versions", []) or []),
                }
            )
    return sorted(out, key=lambda f: (f["package"], f["id"]))


def _validate_baseline(data: dict) -> tuple[dict[str, dict], list[str]]:
    """校验基线条目；坏条目不能静默变成「放行」。"""
    allowed: dict[str, dict] = {}
    problems: list[str] = []
    for entry in data.get("allowed", []):
        key = f"{entry.get('package')}|{entry.get('id')}"
        if not entry.get("package") or not entry.get("id"):
            problems.append(f"基线条目缺 package/id：{entry!r}")
            continue
        if entry.get("severity") not in SEVERITIES:
            problems.append(f"{key} 的 severity 不合法：{entry.get('severity')!r}")
        if not str(entry.get("reason", "")).strip():
            problems.append(f"{key} 没有写明结论/理由")
        allowed[key] = entry
    return allowed, problems


def _load_baseline() -> tuple[dict[str, dict], list[str]]:
    """返回 `({(package,id): entry}, 问题列表)`。基线坏了不能当「空基线」。"""
    if not BASELINE.is_file():
        return {}, []  # 首次运行：没有基线 = 全部算新增（下面会判负）
    try:
        data = json.loads(BASELINE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {}, [f"基线读不出：{exc}"]
    return _validate_baseline(data)


def compare(findings: list[dict], allowed: dict[str, dict]) -> tuple[list[dict], list[str]]:
    """返回 `(新增漏洞, 已不再出现的基线条目 key)`。"""
    new: list[dict] = []
    seen: set[str] = set()
    for f in findings:
        key = f"{f['package']}|{f['id']}"
        seen.add(key)
        if key not in allowed:
            new.append(f)
    stale = sorted(set(allowed) - seen)
    return new, stale


def _write_report(findings: list[dict], allowed: dict[str, dict], new: list[dict]) -> bool:
    counts: dict[str, int] = {s: 0 for s in SEVERITIES}
    for f in findings:
        sev = allowed.get(f"{f['package']}|{f['id']}", {}).get("severity", "UNKNOWN")
        counts[sev] = counts.get(sev, 0) + 1
    payload = {
        "total": len(findings),
        "by_severity": counts,
        "new": new,
        "findings": findings,
    }
    try:
        REPORT.parent.mkdir(parents=True, exist_ok=True)
        REPORT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return True
    except OSError:
        return False


def self_check() -> list[str]:
    problems: list[str] = []
    allowed = {"pkg|CVE-1": {"package": "pkg", "id": "CVE-1", "severity": "HIGH", "reason": "无修复版本"}}
    findings = [
        {"package": "pkg", "version": "1", "id": "CVE-1", "fixes": []},
        {"package": "new", "version": "1", "id": "CVE-2", "fixes": ["2.0"]},
    ]
    new, stale = compare(findings, allowed)
    if [f["id"] for f in new] != ["CVE-2"]:
        problems.append("敏感性失败：新增漏洞没有被单独列出")
    if stale:
        problems.append(f"特异性失败：仍在的基线条目被当成陈旧 {stale}")
    # 基线消失时必须提示陈旧；否则允许清单会永久堆积
    _new2, stale2 = compare([findings[1]], allowed)
    if stale2 != ["pkg|CVE-1"]:
        problems.append("陈旧性失败：已消失的基线条目没有被报出来")
    # 坏基线条目必须被拒绝（缺理由/严重度非法）
    _allowed2, bad = _validate_baseline(
        {
            "allowed": [
                {"package": "x", "id": "CVE-X", "severity": "SEVERE", "reason": ""},
            ]
        }
    )
    if len(bad) < 2:
        problems.append("敏感性失败：缺理由/严重度非法的基线条目没有被拒绝")
    # 拍平逻辑：一条公告的修复版本要按字典序稳定输出；安装器 pip 不进入应用基线
    flat = findings_from(
        {
            "dependencies": [
                {"name": "p", "version": "1", "vulns": [{"id": "CVE-9", "fix_versions": ["2.0", "1.5"]}]},
                {"name": "pip", "version": "1", "vulns": [{"id": "PYSEC-PIP", "fix_versions": []}]},
            ]
        }
    )
    if flat != [{"package": "p", "version": "1", "id": "CVE-9", "fixes": ["1.5", "2.0"]}]:
        problems.append(f"拍平逻辑不对（或安装器 pip 没有被排除）：{flat}")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="依赖漏洞审计（基线 + 新增判负）")
    parser.add_argument("--self-check", action="store_true")
    parser.add_argument("--write-baseline", action="store_true", help="把当前全部漏洞写成基线（仅限人工裁定后使用）")
    args = parser.parse_args(argv)

    if args.self_check:
        problems = self_check()
        if problems:
            print("自检失败：")
            for p in problems:
                print(f"  · {p}")
            return 2
        print("自检 通过（新增/存量/陈旧三侧都成立）")
        return 0

    raw, why = _pip_audit()
    if raw is None:
        print(f"**没量成**：{why}")
        print("  先安装：pip install pip-audit==2.10.1")
        return EXIT_NOT_MEASURED
    findings = findings_from(raw)
    allowed, baseline_problems = _load_baseline()
    if baseline_problems:
        print("基线损坏（不能当作空基线）：")
        for p in baseline_problems:
            print(f"  **失败** {p}")
        return 2
    new, stale = compare(findings, allowed)
    wrote = _write_report(findings, allowed, new)

    print(
        f"审计范围：{len(raw.get('dependencies', []))} 个已安装包 · "
        f"命中 {len(findings)} 条公告 · 基线放行 {len(allowed)} 条"
    )
    if new:
        for f in new:
            fixes = "、".join(f["fixes"]) or "无修复版本"
            print(f"  **新增** {f['package']} {f['version']} {f['id']}（修复：{fixes}）")
    for key in stale:
        print(f"  [基线陈旧] {key} 已不再出现 —— 请从基线删除")
    if not wrote:
        print("  **失败** 审计报告写不进 logs/pip-audit-current.json")
    if args.write_baseline:
        payload = {
            "generated": "2026-10-23",
            "note": "每条都要写明严重度与结论；修复发布后请删除对应条目。",
            "allowed": [
                {
                    "package": f["package"],
                    "id": f["id"],
                    "severity": "UNKNOWN",
                    "reason": "待人工裁定",
                    "fixes": f["fixes"],
                }
                for f in findings
            ],
        }
        BASELINE.parent.mkdir(parents=True, exist_ok=True)
        BASELINE.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"已写入基线：{BASELINE}（请把 severity/reason 补成裁定结论）")
        return 0
    if new:
        print("结论：有**新增**依赖漏洞，判负。存量漏洞见基线结论。")
        return 1
    print("结论：没有新增依赖漏洞（存量漏洞逐条在基线里写明结论）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
