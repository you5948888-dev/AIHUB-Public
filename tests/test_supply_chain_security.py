"""第 93 轮（E3）：供应链安全文件 + 「密钥扫描」这道防线。

## 对标取证（见 `.iteration-refinement/benchmark.md` 工程水准 E3）

Dify 公开「依赖 bump 披露 + SOC2/ISO27001 说明」；本项目此前**既没有**
`SECURITY.md`、`.github/dependabot.yml`、`ISSUE_TEMPLATE`，CI 里**也没有任何安全扫描
job** —— `.env` 被 `.gitignore` 兜住了，但「兜住一部分」不等于「兜住了」：进了版本库的
任何一处密钥，CI 一句话都不会说。

本文件钉四件事，缺一不可：

1. **披露通道** —— `SECURITY.md` 写明支持的版本、**私密**报告渠道（不要开公开 Issue）、
   以及密钥泄露后的轮换指引；
2. **依赖更新可审计** —— `.github/dependabot.yml` 同时覆盖 `pip` 与 `github-actions`，
   每个 ecosystem **只登记一次**（写两遍就是「第二处来源」，迟早漂移）；
3. **Issue 模板** —— 三份模板在场，且 `config.yml` 关掉空白 Issue；
4. **密钥扫描有牙且接线** —— `scripts/check_secret_scan.py` 能抓住植入的假令牌、
   不误报干净文本，并被 CI 的 `security` job（**唯一一个**）真正跑起来。

## 为什么断言读的是「源文件的哪一段」

`SECURITY.md` / `dependabot.yml` 都是配置与文档，判据只能落在它们的**正文**上
（不是注释）。所以本文件的读法沿用 `test_ci_walk_job.py` 的一套：剥掉 YAML 注释再匹配，
避免「注释里写了一句说明」被当成实现（第 78/85 轮教训）。
"""

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.check_secret_scan import (  # noqa: E402
    ALLOWLIST,
    RULES,
    scan_text,
    tracked_files,
)

SECURITY = ROOT / "SECURITY.md"
DEPENDABOT = ROOT / ".github" / "dependabot.yml"
ISSUE_DIR = ROOT / ".github" / "ISSUE_TEMPLATE"
ISSUE_BUG = ROOT / ".github" / "ISSUE_TEMPLATE" / "bug_report.yml"
ISSUE_FEATURE = ROOT / ".github" / "ISSUE_TEMPLATE" / "feature_request.yml"
ISSUE_CONFIG = ROOT / ".github" / "ISSUE_TEMPLATE" / "config.yml"
CI = ROOT / ".github" / "workflows" / "ci.yml"
SCANNER = ROOT / "scripts" / "check_secret_scan.py"

#: 扫描器的规则表条数下限（清空规则表 → 「没命中」这件事没有意义）。
MIN_RULES = 5


def _strip_yaml_comments(src: str) -> str:
    """剥掉 YAML 注释 —— 判据只看**实现**，注释里引用过不算（第 78/85 轮）。"""
    out = []
    for ln in src.splitlines():
        m = re.search(r"(?:^|\s)#", ln)
        out.append(ln[: m.start()] if m else ln)
    return "\n".join(out)


def _jobs() -> dict[str, str]:
    """把 `ci.yml` 的 job 切成 `{job 名: job 块}`（块内注释已剥）。"""
    jobs: dict[str, str] = {}
    cur: str | None = None
    in_jobs = False
    for ln in _strip_yaml_comments(CI.read_text(encoding="utf-8")).splitlines():
        if re.match(r"^jobs:\s*$", ln):
            in_jobs = True
            continue
        if not in_jobs:
            continue
        if ln and not ln.startswith(" "):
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


class TestSecurityPolicyIsDisclosed:
    """第 93 轮：泄露密钥该找谁、怎么处理，得写明白。"""

    def test_the_security_policy_exists(self):
        assert SECURITY.exists(), (
            "仓库根没有 `SECURITY.md` —— 安全报告入口缺失（E3 的靶子又回来了）"
        )

    def test_it_names_supported_versions_and_a_private_channel(self):
        text = SECURITY.read_text(encoding="utf-8")
        assert "支持的版本" in text, "SECURITY.md 没写支持哪些版本"
        assert "security/advisories/new" in text, (
            "SECURITY.md 没有**私密**报告渠道（应给 GitHub security advisories 链接）"
        )
        assert "不要" in text and "公开 Issue" in text, (
            "SECURITY.md 没提醒「不要开公开 Issue」—— 公开贴细节等于二次泄露"
        )

    def test_it_gives_key_rotation_guidance(self):
        text = SECURITY.read_text(encoding="utf-8")
        assert "轮换" in text, "SECURITY.md 没有密钥轮换指引"
        assert ("吊销" in text or "revoke" in text), (
            "SECURITY.md 没说「先吊销旧 key」—— 只改本地文件是不够的"
        )


class TestDependabotCoversTheTwoRealSurfaces:
    """第 93 轮：依赖升级走可审计的 PR，而不是某天手工 `pip install -U`。"""

    def test_the_config_exists(self):
        assert DEPENDABOT.exists(), "没有 `.github/dependabot.yml` —— 依赖更新不可审计"

    def test_it_covers_pip_and_github_actions(self):
        src = _strip_yaml_comments(DEPENDABOT.read_text(encoding="utf-8"))
        assert re.search(r"(?m)^version:\s*2\s*$", src), "dependabot.yml 版本不是 2"
        ecos = re.findall(r'package-ecosystem:\s*"([^"]+)"', src)
        assert "pip" in ecos, "dependabot.yml 没覆盖 pip"
        assert "github-actions" in ecos, "dependabot.yml 没覆盖 github-actions（CI 里的 action 版本）"
        assert len(ecos) == len(set(ecos)), (
            f"同一个 ecosystem 登记了多遍：{ecos} —— 第二处来源迟早漂移"
        )

    def test_every_ecosystem_has_a_schedule(self):
        src = _strip_yaml_comments(DEPENDABOT.read_text(encoding="utf-8"))
        n_eco = len(re.findall(r'package-ecosystem:', src))
        n_sched = len(re.findall(r"(?m)^\s*schedule:\s*$", src))
        assert n_sched == n_eco, (
            f"{n_eco} 个 ecosystem，却只有 {n_sched} 个 schedule —— 没法确定更新频率"
        )
        assert re.findall(r"(?m)^\s*interval:\s*\"?weekly\"?\s*$", src), (
            "dependabot.yml 没写更新频率（interval: weekly）"
        )


class TestIssueTemplatesAreInPlace:
    """第 93 轮：模板把「随手开个空 Issue」的入口收掉。"""

    def test_all_three_templates_exist(self):
        assert ISSUE_BUG.exists(), "缺 `.github/ISSUE_TEMPLATE/bug_report.yml`"
        assert ISSUE_FEATURE.exists(), "缺 `.github/ISSUE_TEMPLATE/feature_request.yml`"
        assert ISSUE_CONFIG.exists(), "缺 `.github/ISSUE_TEMPLATE/config.yml`"

    def test_config_disables_blank_issues(self):
        src = ISSUE_CONFIG.read_text(encoding="utf-8")
        assert re.search(r"blank_issues_enabled:\s*false", src), (
            "config.yml 没关掉空白 Issue —— 「没填模板」会与「真的没问题」混在一起"
        )

    def test_bug_template_lists_repro_steps(self):
        src = ISSUE_BUG.read_text(encoding="utf-8")
        assert "复现" in src, "缺陷模板没要求复现步骤 —— 不可复现的报告没法处理"


class TestSecretScanRulerHasTeeth:
    """第 93 轮：扫描器本身必须有牙（能抓植入的假令牌、不误报干净文本）。"""

    def test_the_rule_table_is_not_empty(self):
        assert len(RULES) >= MIN_RULES, f"规则表只剩 {len(RULES)} 条（下限 {MIN_RULES}）"

    def test_it_detects_a_planted_key(self):
        # 运行时拼出来，避免本文件里出现连续的字面量令牌（否则扫描器会命中本文件）。
        planted = "sk-" + "a1B2c3D4" * 3
        assert scan_text(planted), "扫描器抓不到植入的 sk- 令牌 —— 尺子没有牙"

    def test_it_does_not_flag_plain_text(self):
        assert not scan_text("这是一段没有任何密钥的普通文本。"), (
            "扫描器把干净文本误报了 —— 特异性失效"
        )

    def test_it_scans_a_non_empty_tracked_set(self):
        files = tracked_files()
        assert files, "`git ls-files` 一个被跟踪文件都没给出"
        assert len(files) >= 100, f"只扫到 {len(files)} 个被跟踪文件 —— 非空性不可采信"

    def test_the_allowlist_entries_exist(self):
        for rel in ALLOWLIST:
            assert (ROOT / rel).exists(), f"白名单指向不存在的文件：{rel}"

    def test_the_repo_itself_is_clean(self):
        """整把尺子跑一遍，退出码必须为 0（被跟踪文件里没有密钥）。"""
        proc = subprocess.run(
            [sys.executable, str(SCANNER)], cwd=str(ROOT),
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=300,
        )
        assert proc.returncode == 0, (
            f"密钥扫描没通过（rc={proc.returncode}）—— 被跟踪文件里出现了密钥模式，"
            f"或发生了「没量成」(4)：\n{proc.stdout[-800:]}"
        )


class TestTheScanIsWiredIntoCi:
    """第 93 轮：尺子再准，不接线也只在本地活着。"""

    def test_exactly_one_job_runs_the_scanner(self):
        runners = [n for n, b in _jobs().items() if "scripts/check_secret_scan.py" in b]
        assert runners == ["security"], (
            f"跑密钥扫描的 job 应当恰有一个（security），实得 {runners} —— "
            "少了没人跑（密钥静默合入），多了口径就乱了"
        )

    def test_that_job_does_not_need_a_server(self):
        body = _jobs()["security"]
        assert "app.main" not in body and "/health" not in body, (
            "security job 不该起服务 —— 密钥扫描是纯静态的，起服务只会让它变脆"
        )

    def test_the_scanner_is_registered_as_a_horizontal_ruler(self):
        from scripts import final_sweep as FS

        names = [n for n, _ in FS.HORIZONTAL]
        assert "check_secret_scan.py" in names, (
            "密钥扫描没进 `final_sweep.HORIZONTAL` —— 本地收尾不会跑它"
        )
