"""第 94 轮（E2）：LLM/RAG 评测的**门禁**（不是「能跑评测」，而是「分数掉下去要报红」）。

## 对标取证（见 `.iteration-refinement/benchmark.md` 工程水准 E2 / `decisions.md` D07）

promptfoo 把 LLM 提示词评测做成 **CI 用例**并原生输出 JUnit；RAGAS 把忠实度/相关性
做成**可断言的指标**。本项目此前有 `RAGEvaluator` 与 `tests/test_evaluation.py`，
但**没有一处对分数本身设阈值** —— 评测跑出来掉多少都不报红。这和第 92 轮 E1 那条
「覆盖率只上传不拦截」是同一种病：**有度量、无门槛**。

本文件钉五件事，缺一不可：

1. **阈值在场且逐字等于实测**（先量后设）—— 地板/上限/边距不许被悄悄改成 0；
2. **判据有牙** —— golden 合格数全过；坏答案得高分、金坏同分（无判别力）都必须被判失败；
3. **单起一个 CI job 真的跑它**（与现有 job 并行、不起服务）；
4. **进 `final_sweep.HORIZONTAL`** —— 本地收尾（门 C）也要跑；
5. **「没量成」不许与「评测不合格」同形** —— 评测器导入不了必须报**无环境(4)**，
   而不是「分数 0、评测不过」。判据落在**源码结构**上（顶层不许 import `app`）。
"""

import ast
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.check_eval_gate import (  # noqa: E402
    BAD,
    BAD_OVERALL_CEIL,
    DISCRIMINATION_MARGIN,
    GOLDEN,
    GOLDEN_FAITHFULNESS_FLOOR,
    GOLDEN_OVERALL_FLOOR,
    MIN_CHECKS,
    judge,
)

GATE = ROOT / "scripts" / "check_eval_gate.py"
CI = ROOT / ".github" / "workflows" / "ci.yml"


def _strip_yaml_comments(src: str) -> str:
    """剥掉 YAML 注释 —— 判据只看**实现**，注释里引用过不算（第 78/85 轮教训）。"""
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


class TestTheGateRulerHasTeeth:
    """第 94 轮：这把尺子必须先量过自己 —— 合格数字全过、坏数字必须被抓。"""

    def test_it_passes_a_clean_set_of_numbers(self):
        verdict = judge(3, 2, 0.80, 0.17, 1.0, True)
        failed = [n for ok, n, _d in verdict if not ok]
        assert not failed, f"合格的一组数字被判失败：{failed} —— 特异性失效"

    def test_it_flags_a_low_golden_score(self):
        verdict = judge(3, 2, 0.10, 0.17, 1.0, True)
        assert not all(ok for ok, _n, _d in verdict), (
            "golden 综合分远低于地板却没被判失败 —— 尺子没有牙"
        )

    def test_it_flags_bad_answers_scoring_high(self):
        verdict = judge(3, 2, 0.80, 0.80, 1.0, True)
        assert not all(ok for ok, _n, _d in verdict), (
            "坏答案得高分却没被判失败 —— 门禁形同虚设"
        )

    def test_it_flags_a_flat_evaluator(self):
        """恒返回同分的坏评测器必须被抓：金坏同分 = 无判别力。"""
        verdict = judge(3, 2, 0.50, 0.50, 1.0, True)
        assert not all(ok for ok, _n, _d in verdict), (
            "金坏同分（无判别力）却没被判失败 —— 只断言「golden 高」会漏掉它"
        )

    def test_it_flags_an_empty_sample_set(self):
        verdict = judge(0, 0, 0.0, 0.0, 0.0, True)
        assert not all(ok for ok, _n, _d in verdict), (
            "样本为空，判据却全过 —— 「通过」不可采信"
        )

    def test_the_sample_sets_are_not_empty(self):
        assert len(GOLDEN) >= 2, f"golden 集只剩 {len(GOLDEN)} 条"
        assert len(BAD) >= 2, f"bad 集只剩 {len(BAD)} 条"


class TestTheThresholdsArePinnedToMeasuredValues:
    """第 94 轮：阈值是「门槛」，被改成 0 等于没设门槛。逐字钉住（先量后设）。"""

    def test_the_thresholds_are_pinned_to_the_measured_values(self):
        # 括号内为第 94 轮实测值；留确定性余量但不许抹平。
        assert GOLDEN_OVERALL_FLOOR == 0.79, (  # 实测 0.7963
            f"golden 综合分地板被改成 {GOLDEN_OVERALL_FLOOR} —— 调低到 0 就没门槛了"
        )
        assert DISCRIMINATION_MARGIN == 0.40, (  # 实测 0.6241
            f"判别力边距被改成 {DISCRIMINATION_MARGIN} —— 调低到 0 会放过「金坏同分」的坏评测器"
        )
        assert BAD_OVERALL_CEIL == 0.25, (  # 实测 0.1722
            f"bad 综合分上限被改成 {BAD_OVERALL_CEIL}"
        )
        assert GOLDEN_FAITHFULNESS_FLOOR == 0.90, (  # 实测 1.0
            f"golden 忠实度地板被改成 {GOLDEN_FAITHFULNESS_FLOOR}"
        )

    def test_the_declared_check_count_matches_the_verdict(self):
        assert len(judge(3, 2, 0.8, 0.1, 1.0, True)) == MIN_CHECKS, (
            f"判据条数与 MIN_CHECKS={MIN_CHECKS} 对不上 —— 严格档会报「下限陈旧」"
        )


class TestTheGateIsWiredIntoCi:
    """第 94 轮：尺子再准，不接线也只在本地活着。"""

    def test_exactly_one_job_runs_the_gate(self):
        runners = [n for n, b in _jobs().items() if "scripts/check_eval_gate.py" in b]
        assert runners == ["eval"], (
            f"跑评测门禁的 job 应当恰有一个（eval），实得 {runners} —— "
            "少了没人跑（评测掉分静默合入），多了口径就乱了"
        )

    def test_that_job_does_not_need_a_server(self):
        body = _jobs()["eval"]
        assert "app.main" not in body and "/health" not in body, (
            "eval job 不该起服务 —— 评测门禁用规则法、纯进程内，起服务只会让它变脆"
        )


class TestTheGateIsRegisteredAsAHorizontalRuler:
    """第 94 轮：本地收尾（`final_sweep` 门 C）也要跑它。"""

    def test_the_gate_is_registered_as_a_horizontal_ruler(self):
        from scripts import final_sweep as FS

        names = [n for n, _ in FS.HORIZONTAL]
        assert "check_eval_gate.py" in names, (
            "评测门禁没进 `final_sweep.HORIZONTAL` —— 本地收尾不会跑它"
        )


class TestNoEnvIsNotReportedAsAFailure:
    """第 94 轮：评测器导入不了 = **没量成(4)**，不是「评测不合格(1)」。"""

    def test_the_evaluator_import_is_lazy(self):
        """顶层不许 import `app` —— 依赖缺失时 ImportError 会在导入期抛 → 退出码 1（与失败同形）。"""
        tree = ast.parse(GATE.read_text(encoding="utf-8"))
        for node in tree.body:  # 只看**模块顶层**
            if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("app"):
                raise AssertionError(
                    f"顶层 import 了 {node.module!r} —— 依赖缺失时会在导入期抛，"
                    "退出码 1 与「评测不合格」同形（应改为函数内延迟导入）"
                )
            if isinstance(node, ast.Import):
                for a in node.names:
                    if a.name.startswith("app"):
                        raise AssertionError(f"顶层 import 了 {a.name!r}（见上）")

    def test_it_marks_no_env_when_the_evaluator_is_unavailable(self):
        src = GATE.read_text(encoding="utf-8")
        assert "mark_no_env" in src, (
            "导入不了评测器时没有 `mark_no_env()` —— 「没量成」会被报成「评测不合格」"
        )
        assert "_load_evaluator" in src, "没有把评测器导入收进 `_load_evaluator()` 单一出口"


class TestTheGateRunsGreenOnTheRepo:
    """第 94 轮：整把尺子跑一遍，退出码必须是 0（评测分数达标）。"""

    def test_the_repo_passes_its_own_eval_gate(self):
        proc = subprocess.run(
            [sys.executable, str(GATE)], cwd=str(ROOT),
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=300,
        )
        assert proc.returncode == 0, (
            f"评测门禁没通过（rc={proc.returncode}）：rc=1 是分数掉到阈值以下，"
            f"rc=4 是评测器导入不了（没量成）。输出尾部：\n{proc.stdout[-800:]}\n{proc.stderr[-400:]}"
        )
