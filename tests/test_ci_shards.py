"""第 106 轮（H9）：CI 的超时、缓存、分片与失败产物必须有守卫。

## 为什么单开一个守卫文件

CI 的 YAML 是**唯一不会在本地执行**的代码：本地四道门全绿，CI 仍可能因为
一个卡死的 job 等满 6 小时、或分片漏了编号而「每片都绿、全量没跑完」。
这里把四类事实钉成断言：

1. **每个 job 都有 `timeout-minutes`** —— 卡住要失败，不要拖到平台上限；
2. **变异分片 == `final_sweep.MUTATION_BATCHES`**，且各片选中的锚点
   **互不重叠、之和 == 全量**（分片的绿不等于全量的绿）；
3. **失败有产物**：走查失败上传 `logs/`（含逐页报告），测试失败上传日志；
4. **覆盖率的门还在**：`test` job 仍带 `--cov=app`，没有把上传条件删掉。

第 5 条（历史扫描要完整克隆）在 `tests/test_history_secrets.py` 里。
"""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CI = ROOT / ".github" / "workflows" / "ci.yml"


def _load(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _jobs(text: str) -> dict[str, str]:
    """按顶格二级键切 job 块（不引 pyyaml；注释不影响本文件要看的字段）。"""
    jobs: dict[str, str] = {}
    cur = None
    in_jobs = False
    for line in text.splitlines():
        if re.match(r"^jobs:\s*$", line):
            in_jobs = True
            continue
        if not in_jobs:
            continue
        if line and not line.startswith(" "):
            break
        m = re.match(r"^  ([A-Za-z0-9_-]+):\s*$", line)
        if m:
            cur = m.group(1)
            jobs[cur] = ""
            continue
        if cur is not None:
            jobs[cur] += line + "\n"
    return jobs


class TestEveryJobIsBounded:
    def test_every_job_declares_a_timeout(self):
        jobs = _jobs(CI.read_text(encoding="utf-8"))
        assert jobs, "没切出任何 job —— 解析器坏了，后面的判断都不可信"
        missing = [name for name, body in jobs.items() if not re.search(r"(?m)^    timeout-minutes:\s*\d+\s*$", body)]
        assert not missing, f"这些 job 没有 timeout-minutes，卡住会等满平台上限：{missing}"

    def test_pip_caching_is_wired(self):
        text = CI.read_text(encoding="utf-8")
        caches = text.count("actions/cache@v4")
        assert caches >= 6, f"只有 {caches} 处 pip 缓存 —— 每个装依赖的 job 都该缓存，" "否则每次 CI 都从零下载"


class TestMutationShardsCoverEverything:
    def test_ci_shard_list_matches_the_single_source(self):
        final_sweep = _load("final_sweep_for_shards", "scripts/final_sweep.py")
        text = CI.read_text(encoding="utf-8")
        m = re.search(
            r"(?ms)^  mutations:.*?^        shard:\s*(\[.*?\])\s*$",
            text,
        )
        assert m, "CI 的 mutations job 里找不到 shard 矩阵"
        shards = json.loads(m.group(1))
        assert shards == list(final_sweep.MUTATION_BATCHES), (
            f"CI 分片 {shards} 与 final_sweep.MUTATION_BATCHES "
            f"{list(final_sweep.MUTATION_BATCHES)} 不一致 —— 两份清单迟早漂移"
        )
        assert '--only "${{ matrix.shard }}"' in text, "CI 没有把矩阵分片传给 check_guards_mutation.py"

    def test_shards_are_disjoint_and_cover_every_anchor(self):
        final_sweep = _load("final_sweep_for_shards2", "scripts/final_sweep.py")
        guards = _load("guards_for_shards", "scripts/check_guards_mutation.py")
        mutations = guards.active_mutations()
        assert mutations, "活跃锚点清单是空的 —— 分片覆盖无从谈起"
        seen: set[str] = set()
        total = 0
        for shard in final_sweep.MUTATION_BATCHES:
            # 一条矩阵项可以是多个前缀（如 "M6,M7,M8,M9"），
            # 与 CI 传给 `--only` 之后 `parse_only` 的切分口径一致。
            picked = guards.select_mutations(mutations, [p for p in shard.split(",") if p])
            names = [m[0] for m in picked]
            overlap = seen.intersection(names)
            assert not overlap, f"分片 {shard} 与其他分片重叠：{sorted(overlap)[:3]}"
            assert picked, f"分片 {shard} 一条锚点都没选到 —— 该分片是空跑"
            seen.update(names)
            total += len(picked)
        missing = [m[0] for m in mutations if m[0] not in seen]
        assert not missing, f"这些锚点没有被任何分片覆盖：{missing[:5]}"
        assert total == len(mutations), f"各片之和 {total} ≠ 锚点总数 {len(mutations)} —— 分片漏了或重复了"


class TestFailuresLeaveEvidence:
    def test_walk_failure_uploads_logs(self):
        jobs = _jobs(CI.read_text(encoding="utf-8"))
        walk = jobs.get("walk", "")
        assert walk, "CI 里没有 walk job"
        assert "Upload walk logs on failure" in walk
        assert re.search(
            r"(?m)^      if: failure\(\)", walk
        ), "走查的产物上传没有挂在 failure() 上 —— 失败时拿不到逐页报告"
        assert "logs/" in walk

    def test_test_job_failure_uploads_logs(self):
        jobs = _jobs(CI.read_text(encoding="utf-8"))
        test = jobs.get("test", "")
        assert "Upload test logs on failure" in test
        assert re.search(r"(?m)^      if: failure\(\)", test)
        assert "logs/" in test

    def test_coverage_gate_is_still_wired(self):
        jobs = _jobs(CI.read_text(encoding="utf-8"))
        test = jobs.get("test", "")
        assert "--cov=app" in test, "test job 不再收集覆盖率"
        assert "--no-cov" not in test
        assert "codecov-action" in test, "覆盖率上传步骤被删了"
