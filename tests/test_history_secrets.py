"""第 105 轮（H12）：历史密钥审计必须有牙，且不得把密钥写进报告。

## 这一轮补的是什么

第 93 轮的 `check_secret_scan.py` 只看 `git ls-files`（当前被跟踪的文件）。
一个密钥曾在历史提交里出现过、后来被删掉，工作区是干净的，但 `.git` 里还在 ——
`clone` 的人照样拿得到。本轮的尺子扫 `rev-list --objects --all` 可达的全部 blob。

## 守卫的三件事

1. **牙口**：合成令牌必须被报出来，干净文本不许误报，行号/指纹要算对；
2. **报告不泄露**：命中结果只含规则/行号/指纹，**不含密钥原文**；
3. **登记不腐坏**：已知暴露（首次审计实测到的那一个 GitHub PAT）必须逐条有路径、
   指纹与状态；`SECURITY.md` 必须写着 SLA、处置模板与轮换记录。

历史扫描本身要求完整克隆（CI 里 `fetch-depth: 0`），所以在**普通 test job**
里只验纯函数，不跑 `audit()` —— 浅克隆下跑历史等于「没量」，那不是本 job 的事。
"""

from __future__ import annotations

import ast
import hashlib
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_history_secrets.py"
SECURITY = ROOT / "SECURITY.md"
CI = ROOT / ".github" / "workflows" / "ci.yml"


def _load_module():
    import importlib.util

    spec = importlib.util.spec_from_file_location("check_history_secrets", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _fake_github_token() -> str:
    """运行时拼出来 —— 本文件不能留下一个**连续**的 token 字面量。"""
    return "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"


class TestTheScannerHasTeeth:
    def test_synthetic_token_is_caught_with_line_and_fingerprint(self):
        mod = _load_module()
        token = _fake_github_token()
        text = "clean\nTOKEN = '" + token + "'\n"
        hits = mod._hits_in_text(text)
        assert hits, "合成 GitHub PAT 没被报出来 —— 尺子没有牙"
        rule, lineno, fingerprint = hits[0]
        assert "GitHub" in rule
        assert lineno == 2, f"行号算错了：{lineno}"
        assert fingerprint == hashlib.sha256(token.encode()).hexdigest()[:12]
        assert re.fullmatch(r"[0-9a-f]{12}", fingerprint)

    def test_clean_text_is_not_flagged(self):
        mod = _load_module()
        assert mod._hits_in_text("def f():\n    return 'hello'\n") == []

    def test_hits_never_contain_the_secret_itself(self):
        """报告元数据里不许出现原文 —— 审计报告不能成为新的泄露面。"""
        mod = _load_module()
        token = _fake_github_token()
        for _rule, _line, fingerprint in mod._hits_in_text(token):
            assert token not in fingerprint
            assert len(fingerprint) == 12


class TestKnownExposuresAreRecordedHonestly:
    def test_every_known_exposure_has_path_fingerprint_and_status(self):
        mod = _load_module()
        assert mod.KNOWN_EXPOSURES == [], (
            "公开快照由干净工作树导出，没有旧历史暴露，登记表必须为空；"
            "若要复用旧私有仓库的历史，请先重写历史而不是在这里登记豁免"
        )

    def test_audit_separates_new_from_registered_exposure(self, monkeypatch):
        """已登记的历史暴露可以不挡 CI；**新**命中必须单列出来。"""
        mod = _load_module()
        token = _fake_github_token()
        fingerprint = hashlib.sha256(token.encode()).hexdigest()[:12]
        rule = mod._hits_in_text(token)[0][0]
        registered_path = "old_script.py"
        monkeypatch.setattr(
            mod,
            "KNOWN_EXPOSURES",
            [
                {
                    "path": registered_path,
                    "fingerprint": fingerprint,
                    "rule": rule,
                    "status": "待撤销",
                }
            ],
        )
        monkeypatch.setattr(
            mod,
            "all_objects",
            lambda: (
                7,
                [
                    ("sha-old", registered_path),
                    ("sha-new", "new_script.py"),
                ],
            ),
        )
        body = ("clean\nTOKEN = '" + token + "'\n").encode()
        monkeypatch.setattr(mod, "_read_blobs", lambda shas: {"sha-old": body, "sha-new": body})

        report = mod.audit()

        assert report["commits"] == 7
        assert report["blobs_scanned"] == 2
        assert [f["path"] for f in report["known_findings"]] == [registered_path]
        assert [f["path"] for f in report["new_findings"]] == ["new_script.py"]
        assert len(report["findings"]) == 2

    def test_allowlist_entries_carry_a_reason(self):
        mod = _load_module()
        for path, why in mod.HISTORY_ALLOWLIST.items():
            assert path.strip() and why.strip(), f"白名单 {path} 没有理由"


class TestFixtureAllowlistIsNarrow:
    """夹具放行只许放过「测试路径上的这一个指纹」（第 113 轮）。

    起因：现行历史审计实测到 `tests/test_handover.py` 的一个命中 ——
    那是第 108 轮交付包测试造的**假** PEM 头（现行版本已改成运行时拼接，
    只有历史 blob 里还在）。最省事的修法是把这个路径整条加进白名单，
    但那等于**把这个文件的审计目标永久藏起来**：日后真密钥混进同一个
    测试文件就再也报不出来。所以放行键是 `(路径, 指纹, 规则)` 三元组。
    """

    def _report(self, mod, findings):
        return {
            "commits": mod.MIN_COMMITS + 1,
            "blobs_scanned": mod.MIN_BLOBS + 1,
            "binary_skipped": 0,
            "allowed_paths": [],
            "findings": findings,
            "new_findings": findings,
            "known_findings": [],
            "fixture_findings": findings,
        }

    def test_entries_are_scoped_to_test_paths_and_a_single_fingerprint(self):
        mod = _load_module()
        rule_names = {name for name, _pat, _why in mod.RULES}
        assert mod.BENIGN_FIXTURES, "夹具登记表为空 —— 这条守卫等于没跑"
        for entry in mod.BENIGN_FIXTURES:
            assert entry["path"].startswith(
                ("tests/", "scripts/")
            ), f"夹具放行落在生产路径 {entry['path']} —— 生产代码不许放行"
            assert re.fullmatch(r"[0-9a-f]{12}", entry["fingerprint"])
            assert entry["rule"] in rule_names, f"登记的规则名不存在：{entry['rule']}"
            assert entry["reason"].strip(), f"夹具放行 {entry['path']} 没写理由"

    def test_self_check_rejects_a_fixture_on_a_production_path(self, monkeypatch):
        """自检必须有牙：把放行登记挪到 `app/` 就要被报出来。"""
        mod = _load_module()
        monkeypatch.setattr(
            mod,
            "BENIGN_FIXTURES",
            [{"path": "app/core/leak.py", "fingerprint": "a" * 12, "rule": mod.RULES[0][0], "reason": "x"}],
        )
        problems = mod.self_check(self._report(mod, []))
        assert any("生产代码不许放行" in p for p in problems), problems

    def test_self_check_rejects_an_unparseable_or_unreasoned_entry(self, monkeypatch):
        mod = _load_module()
        monkeypatch.setattr(
            mod,
            "BENIGN_FIXTURES",
            [
                {"path": "tests/x.py", "fingerprint": "短", "rule": mod.RULES[0][0], "reason": "有理由"},
                {"path": "tests/y.py", "fingerprint": "b" * 12, "rule": "没有这条规则", "reason": ""},
            ],
        )
        problems = mod.self_check(self._report(mod, []))
        assert any("指纹格式不对" in p for p in problems), problems
        assert any("规则名不存在" in p for p in problems), problems
        assert any("没有写明理由" in p for p in problems), problems

    def test_a_different_hit_at_the_same_path_is_still_new(self, monkeypatch):
        """放行只放过**那一个指纹**；同一个文件的另一处命中必须仍然判负。

        这条就是「按路径放行」和「按指纹放行」的区别 ——
        如果实现退化成路径白名单，本用例立刻红。
        """
        mod = _load_module()
        registered = mod.BENIGN_FIXTURES[0]
        allowed_token = "-----BEGIN " + "PRIVATE KEY-----"
        other_token = "-----BEGIN " + "RSA PRIVATE KEY-----"
        allowed_fp = hashlib.sha256(allowed_token.encode()).hexdigest()[:12]
        assert registered["fingerprint"] == allowed_fp, "夹具登记的指纹与被测字面量对不上了"

        monkeypatch.setattr(
            mod,
            "all_objects",
            lambda: (
                7,
                [("sha-allowed", registered["path"]), ("sha-other", registered["path"])],
            ),
        )
        monkeypatch.setattr(
            mod,
            "_read_blobs",
            lambda shas: {
                "sha-allowed": ("x\n" + allowed_token + "\n").encode(),
                "sha-other": ("x\n" + other_token + "\n").encode(),
            },
        )
        report = mod.audit()
        assert [f["fingerprint"] for f in report["fixture_findings"]] == [allowed_fp]
        assert [
            f["fingerprint"] for f in report["new_findings"]
        ] != [], "同一路径的另一处命中被当成夹具放行了 —— 白名单按路径生效了"
        assert all(f["fingerprint"] != allowed_fp for f in report["new_findings"])

    def test_record_count_matches_min_checks(self):
        """`Ruler.min_checks` 数的是 record() 次数，写错就是「没量」。"""
        src = SCRIPT.read_text(encoding="utf-8")
        tree = ast.parse(src)
        records = [
            n
            for n in ast.walk(tree)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "record"
        ]
        declared = None
        for node in tree.body:
            if (
                isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id == "MIN_CHECKS"
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, int)
            ):
                declared = node.value.value
        assert declared is not None, "找不到模块级 MIN_CHECKS"
        assert declared == len(records), (
            f"MIN_CHECKS={declared}，但 main() 里 record() 有 {len(records)} 处 —— "
            "下限与现实不符会让尺子判「没量」或漏掉一条断言"
        )

    def test_rules_are_imported_not_copied(self):
        """密钥规则只许有一个来源：复用 check_secret_scan.RULES。"""
        tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
        imported = {
            (n.module, alias.name) for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) for alias in n.names
        }
        assert (
            "scripts.check_secret_scan",
            "RULES",
        ) in imported, "历史扫描必须复用 check_secret_scan.RULES —— 两套规则迟早分叉"


class TestSecurityProcessIsDocumented:
    def test_sla_and_handling_template_are_present(self):
        text = SECURITY.read_text(encoding="utf-8")
        assert "响应时限（SLA）" in text, "SECURITY.md 没有响应时限"
        assert "报告处置模板" in text, "SECURITY.md 没有报告处置模板"
        for level in ("严重（Critical）", "高（High）", "中（Medium）", "低（Low）"):
            assert level in text, f"SECURITY.md 的 SLA 表缺 {level}"

    def test_historical_audit_and_rotation_record_are_present(self):
        text = SECURITY.read_text(encoding="utf-8")
        assert "历史密钥审计" in text
        assert "公开快照" in text, "公开快照必须写明历史裁剪口径"
        assert "先让旧 key 失效" in text, "轮换顺序（先吊销后签发）必须写清楚"
        assert "check_history_secrets.py" in text

    def test_ci_runs_the_history_scan_on_a_full_clone(self):
        text = CI.read_text(encoding="utf-8")
        assert re.search(r"(?m)^  history-security:\s*$", text), "CI 没有 history-security job —— 历史扫描只活在本地"
        assert "check_history_secrets.py" in text
        assert "fetch-depth: 0" in text, "历史扫描必须完整克隆；默认 fetch-depth: 1 会只看到 1 个提交"
