"""第 92 轮（E1）：覆盖率不许「只上传不拦截」—— 地板接上实测值，且只有一个来源。

## 对标取证（见 `.iteration-refinement/benchmark.md` 工程水准 E1）

FastGPT 插件提交要求 **90% 行 / 100% 分支**覆盖、Langflow 建 `codecov.yml` 门禁；
而本项目 CI 的 `test` job 只 `pytest tests/ -v --cov=app --cov-report=xml` **上传**、
**没有地板**；本地 pyproject 的默认 addopts 也只 `--cov-report=html` ——
覆盖率掉多少都**不报红**。判据同第 83/84 轮：**一个语义（覆盖率地板）只许有一个出口。**

## 第 92 轮实测（先量后设）

conda 口径 `1850 passed / 87 skipped`，`TOTAL 59%`（18457 stmts / 7554 miss，987.43s）。
地板**逐字等于实测**（第 37/85 轮规矩：先量后设、不留余量）：`fail_under = 59`。

## 第 112 轮重新实测

补文件分析的「不存在文件 / 重复删除」边界用例后，conda 口径 `2447 passed / 0 skipped`，
`TOTAL 71%`（19131 stmts / 5543 miss，1164.23s；精确值 71.03%）。地板保持 **71**——
它不是「目标」，是这次量出来的值；改动覆盖范围后必须重新实测再回填。

## 第 118 轮重新实测

删掉第二条智能体栈与检索改写/压缩死助手后，conda 口径 `2344 passed / 0 skipped`，
`TOTAL 72%`（15156 stmts / 4225 miss，1152.94s；精确值 72.12%）。整数百分比变了，
地板随实测抬到 **72**——删掉的是低覆盖的死模块，不是覆盖本身变好。

本文件守三件事：

1. **存在且对账** —— `pyproject` 的 `[tool.coverage.report] fail_under` 逐字等于实测地板；
2. **CI 接线** —— `test` job 跑覆盖率（有 `--cov=app`）、**不许关掉**（无 `--no-cov`）、
   也不许把门槛清零（无 `--cov-fail-under=0`）；
3. **本地也设防** —— pyproject 默认 addopts 不许 `--no-cov`。

## 为什么用文本解析、不引 tomllib

项目只支持 CPython 3.12；但覆盖率地板仍用文本解析而不是 `tomllib`，
以免尺子与运行时耦合（第 81 轮「子进程依赖口径」：尺子自己先崩，与「被测对象有毛病」同形）。
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PYPROJECT = ROOT / "pyproject.toml"
CI = ROOT / ".github" / "workflows" / "ci.yml"

#: 第 124 轮**实测**的覆盖率地板（conda 口径 `TOTAL 73%`，2464 passed / 0 skipped；
#: 精确值 73.24%）。
#: 先量后设、逐字相等（第 37/85 轮规矩）。**改代码后须重新实测**，再同步本值与
#: `pyproject.toml` 的 `[tool.coverage.report] fail_under`。
_MEASURED_COVERAGE_FLOOR = 73


def _coverage_report_section() -> str:
    """取 `pyproject` 里 `[tool.coverage.report]` 段的正文（到下一个 `[` 段头为止）。"""
    src = PYPROJECT.read_text(encoding="utf-8")
    m = re.search(r"(?ms)^\[tool\.coverage\.report\]\s*$\n(.*?)(?=^\[|\Z)", src)
    return m.group(1) if m else ""


def _fail_under() -> int | None:
    m = re.search(r"(?m)^\s*fail_under\s*=\s*(\d+)\s*$", _coverage_report_section())
    return int(m.group(1)) if m else None


def _addopts() -> str:
    m = re.search(r"(?m)^\s*addopts\s*=\s*(.+)$", PYPROJECT.read_text(encoding="utf-8"))
    return m.group(1) if m else ""


def _strip_yaml_comments(src: str) -> str:
    """剥掉 YAML 注释 —— 判据只看**实现**，注释里引用过 `--cov` 不算（第 85 轮教训）。"""
    out = []
    for ln in src.splitlines():
        m = re.search(r"(?:^|\s)#", ln)
        out.append(ln[: m.start()] if m else ln)
    return "\n".join(out)


def _jobs() -> dict[str, str]:
    """把 `ci.yml` 的 job 切成 `{job 名: job 块}`（块内注释已剥）。

    不引 `pyyaml`：本判据只需「按顶格 `jobs:` 下的二级键切块」，
    少一个依赖就少一处「装不上即崩」的口径（第 81 轮教训）。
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


class TestTheCoverageFloorHasOneSource:
    """第 92 轮：覆盖率地板必须存在、对账、且真的接线（不是摆设）。"""

    def test_pyproject_defines_the_floor_at_the_measured_value(self):
        """地板**逐字等于实测**：低了就是旧数字，高了就是没人量过的空话。"""
        got = _fail_under()
        assert got is not None, (
            "pyproject 里没有 `[tool.coverage.report] fail_under` —— "
            "覆盖率被收集了却没有地板：掉多少都不报红（本轮的靶子又回来了）"
        )
        assert got == _MEASURED_COVERAGE_FLOOR, (
            f"覆盖率地板 {got} ≠ 实测 {_MEASURED_COVERAGE_FLOOR} —— "
            "改动覆盖范围后请**重新实测**，再同步两处（本文件常量 + pyproject）"
        )

    def test_the_ci_test_job_runs_and_keeps_coverage_on(self):
        """CI 的 `test` job 必须**跑**覆盖率、且不许把地板关掉/清零。"""
        jobs = _jobs()
        assert "test" in jobs, f"CI 里没有 `test` job：{sorted(jobs)}"
        body = jobs["test"]
        assert "--cov=app" in body, "CI 的 `test` job 没有 `--cov=app` —— 不收集覆盖率，那 `fail_under` 就无从生效"
        assert (
            "--no-cov" not in body
        ), "CI 的 `test` job 加了 `--no-cov` —— 把覆盖率地板整个绕过去了（只上传不拦截的翻版）"
        assert "--cov-fail-under=0" not in body, "CI 的 `test` job 把门槛清零（`--cov-fail-under=0`）—— 形同虚设"

    def test_local_default_run_is_gated_too(self):
        """本地默认 `pytest` 也设防：addopts 不许 `--no-cov`。"""
        addopts = _addopts()
        assert (
            "--cov=app" in addopts
        ), "pyproject 的默认 addopts 没有 `--cov=app` —— 本地默认跑不收集覆盖率，地板无从而来"
        assert "--no-cov" not in addopts, "pyproject 默认 addopts 里出现 `--no-cov` —— 本地默认跑把地板绕过去了"
