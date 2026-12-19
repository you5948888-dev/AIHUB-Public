"""H6：依赖审计必须有牙，锁文件与解释器标准必须对得上。

这类审计最容易退化成「打印一堆红字但仍返回 0」或「基线无限扩张」。
所以这里守三件事：

1. **新增判负、存量放行、陈旧提示** 三条路径都能量到；
2. 基线条目必须逐条写明严重度与结论，不能只有一句「已知」；
3. `requirements.lock` / CI / pyproject 的解释器与直依赖版本必须一致 ——
   否则「锁定环境」只是另一个声明。
"""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_dependency_audit.py"
BASELINE = ROOT / "security" / "pip-audit-baseline.json"
LOCK = ROOT / "requirements.lock"
REQUIREMENTS = ROOT / "requirements.txt"
PYPROJECT = ROOT / "pyproject.toml"
CI = ROOT / ".github" / "workflows" / "ci.yml"
DOCKERFILE = ROOT / "Dockerfile"


def _load():
    spec = importlib.util.spec_from_file_location("check_dependency_audit", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _lock_versions() -> dict[str, str]:
    out: dict[str, str] = {}
    for line in LOCK.read_text(encoding="ascii").splitlines():
        if not line or line.startswith("#"):
            continue
        name, _, rest = line.partition("==")
        version = rest.split(";")[0].strip()
        out[name.lower().replace("_", "-")] = version
    return out


class TestAuditHasTeeth:
    def test_new_finding_fails_and_stale_entry_is_reported(self):
        mod = _load()
        allowed = {
            "old|CVE-OLD": {"package": "old", "id": "CVE-OLD", "severity": "LOW", "reason": "无修复"},
        }
        findings = [{"package": "new", "version": "1", "id": "CVE-NEW", "fixes": ["2.0"]}]
        new, stale = mod.compare(findings, allowed)
        assert [f["id"] for f in new] == ["CVE-NEW"]
        assert stale == ["old|CVE-OLD"], "已消失的基线条目没有提示删除，基线会永久堆积"

    def test_known_finding_is_not_new(self):
        mod = _load()
        allowed = {
            "pkg|CVE-1": {"package": "pkg", "id": "CVE-1", "severity": "HIGH", "reason": "无修复"},
        }
        findings = [{"package": "pkg", "version": "1", "id": "CVE-1", "fixes": []}]
        new, stale = mod.compare(findings, allowed)
        assert new == [] and stale == []

    def test_self_check_passes_and_excludes_installer_pip(self):
        mod = _load()
        assert mod.AUDIT_EXCLUDED == {"pip"}
        assert mod.self_check() == [], "依赖审计的自检没有通过 —— 排除/拍平逻辑退化了"

    def test_bad_baseline_entries_are_rejected(self):
        mod = _load()
        _allowed, problems = mod._validate_baseline(
            {"allowed": [{"package": "x", "id": "CVE-X", "severity": "SEVERE", "reason": ""}]}
        )
        assert len(problems) >= 2, "缺理由 / 严重度非法的基线条目必须被拒绝"


class TestBaselineIsHonest:
    def test_every_entry_has_severity_and_a_written_conclusion(self):
        mod = _load()
        import json

        data = json.loads(BASELINE.read_text(encoding="utf-8"))
        allowed, problems = mod._validate_baseline(data)
        assert problems == []
        assert allowed, "基线不能为空；首次审计已实测到存量漏洞"
        for entry in data["allowed"]:
            assert entry["severity"] in mod.SEVERITIES
            assert len(entry["reason"].strip()) >= 20, f"{entry['package']} 的结论太短，等于没写"
            assert entry.get("status") == "accepted-with-compensating-controls"

    def test_residual_packages_are_the_ones_we_adjudicated(self):
        mod = _load()
        import json

        data = json.loads(BASELINE.read_text(encoding="utf-8"))
        packages = {e["package"] for e in data["allowed"]}
        assert packages == {
            "chromadb",
            "transformers",
            "torch",
        }, f"残留风险包变了：{sorted(packages)} —— 升级/新增后必须重新裁定并更新基线"

    def test_every_residual_entry_carries_an_alias_or_a_reason_to_upgrade(self):
        import json

        data = json.loads(BASELINE.read_text(encoding="utf-8"))
        for entry in data["allowed"]:
            aliases = entry.get("aliases") or []
            assert aliases, f"{entry['package']} {entry['id']} 没有 CVE/GHSA 别名，报告无法对外沟通"
            if entry["fixes"]:
                assert (
                    "升级" in entry["reason"] or "修复" in entry["reason"]
                ), f"{entry['package']} {entry['id']} 有修复版本，结论里必须写升级计划"


class TestLockAndInterpreterAreOneSource:
    def test_lock_has_the_upgraded_security_fixes_and_no_removed_jose(self):
        versions = _lock_versions()
        expected = {
            "fastapi": "0.159.1",
            "starlette": "1.3.1",
            "aiohttp": "3.14.4",
            "urllib3": "2.8.0",
            "pillow": "13.0.0",
            "python-multipart": "0.0.31",
            "unstructured": "0.24.1",
            "chromadb": "1.5.9",
            "pyjwt": "2.15.1",
        }
        for name, version in expected.items():
            assert versions.get(name) == version, f"{name} 未锁到 {version}"
        assert "python-jose" not in versions, "python-jose 有算法混淆 CVE，必须已移除"
        assert "ecdsa" not in versions, "ecdsa 只为 python-jose 存在；迁移后不应残留"

    def test_lock_is_ascii_and_keeps_windows_only_markers(self):
        text = LOCK.read_text(encoding="ascii")
        assert (
            'pywin32==311; platform_system == "Windows"' in text
        ), "锁文件在 Linux CI 上安装 pywin32 会失败；平台标记不能被 pip freeze 丢掉"

    def test_requirements_and_lock_pin_the_same_direct_versions(self):
        versions = _lock_versions()
        for line in REQUIREMENTS.read_text(encoding="utf-8").splitlines():
            line = line.split("#", 1)[0].strip()
            if not line or line.startswith("-") or "==" not in line:
                continue
            name, _, rest = line.partition("==")
            if ";" in rest:
                continue
            version = rest.split()[0].strip()
            key = name.lower().replace("_", "-")
            if key in versions:
                assert versions[key] == version, f"{name}: requirements={version}, lock={versions[key]}"

    def test_only_python_312_is_declared(self):
        pyproject = PYPROJECT.read_text(encoding="utf-8")
        assert 'requires-python = ">=3.12"' in pyproject
        assert "3.10" not in pyproject and "3.11" not in pyproject
        ci = CI.read_text(encoding="utf-8")
        matrix = re.search(r"python-version:\s*\[([^\]]+)\]", ci)
        assert (
            matrix and matrix.group(1).strip() == '"3.12"'
        ), f"CI 仍在跑多套解释器：{matrix.group(1) if matrix else '?'}"
        assert "python:3.12-slim" in DOCKERFILE.read_text(encoding="utf-8")


class TestCIAuditJobIsWired:
    def test_dependency_audit_job_installs_the_lock_and_runs_the_ruler(self):
        text = CI.read_text(encoding="utf-8")
        assert re.search(r"(?m)^  dependency-audit:\s*$", text), "CI 没有 dependency-audit job"
        assert "scripts/check_dependency_audit.py" in text
        assert "pip install -r requirements.lock" in text
        assert "timeout-minutes:" in text
        assert "pip-audit-report-" in text, "审计报告失败时也必须上传，否则门红了没有证据"
