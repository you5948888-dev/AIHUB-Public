#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""check_eval_gate.py —— 把「LLM/RAG 评测」变成一道**有指标阈值**的 CI 门（第 94 轮，E2）。

## 对标取证（见 `.iteration-refinement/benchmark.md` 工程水准 E2）

promptfoo 把 LLM 提示词评测做成 **CI 用例并原生输出 JUnit XML**；RAGAS 把
忠实度/相关性等做成**可断言的指标**。而本项目此前有 `RAGEvaluator`（规则法度量）
与 `tests/test_evaluation.py`（断言「语义正确」，如「0 分不能被剔除」），
却**没有任何一处对「分数本身够不够高」设阈值** —— 评测能跑，但**跑出来掉多少都不报红**。
（这与第 92 轮 E1 那条「覆盖率只上传不拦截」是同一个病：**有度量、无门槛**。）

## 本尺子做什么（裁定 D07：不引重依赖，用本仓评测器 + 内嵌黄金集）

跑两组**内嵌的**样本，用本仓 `RAGEvaluator` 度量，对分数设阈值：

* **golden 集**（问题/答案/上下文/标准答案都对得上）——综合分、忠实度必须**够高**；
* **bad 集**（答案与问题/上下文完全无关）——综合分必须**够低**；
* **判别力**（golden 均值 − bad 均值）必须**够大** —— 证明这把尺子不是「一律给高分」
  （若只断言 golden 高、不断言 bad 低，一个恒返回 0.9 的坏评测器会整条通过）。

## 为什么确定可复现

`RAGEvaluator` 在拿不到 LLM 时**恒走规则法**（`llm_available=False`，实测），
分数只由 2-gram 重叠与数字匹配决定 —— 与解释器、机器、网络**无关**，可复现。
这正是门禁必须的性质：接 LLM 的评测会把不确定性带进 CI。

## 「没量成」不许与「被测对象有毛病」同形（第 66/78/79/80 轮那条判据的又一次应用）

评测器导入不了（依赖没装 / 环境不对）时**不是**「分数为 0、评测不合格」，
而是 `mark_no_env()` → 退出码 **4**。把「没量成」记成「被测对象有毛病」，修法会指错方向。

用法：
    python scripts/check_eval_gate.py [--self-check]
退出码同共享尺子（0 通过 / 1 有失败 / 2 自检失败 / 3 没量 / 4 无环境 / 5 下限陈旧）。
"""

from __future__ import annotations

import sys
from pathlib import Path

#: 评测器 / 度量在 `app/`，而本脚本在 `scripts/` —— 显式把仓库根放进 sys.path
#: （`python scripts/xxx.py` 时 sys.path[0] 是 scripts/，不是仓库根；第 39 轮规矩）。
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts._ui_ruler import Ruler  # noqa: E402

# ---------------------------------------------------------------------------
# 阈值（**先量后设**：第 94 轮实测值写在括号里，取值留确定性余量，不拍脑袋）
# ---------------------------------------------------------------------------

#: golden 集的平均综合分地板。第 94 轮实测 **0.7963**。
GOLDEN_OVERALL_FLOOR = 0.79
#: bad 集的平均综合分上限。第 94 轮实测 **0.1722**。
BAD_OVERALL_CEIL = 0.25
#: 判别力边距（golden 均值 − bad 均值）。第 94 轮实测 **0.6241**。
DISCRIMINATION_MARGIN = 0.40
#: golden 集的平均忠实度地板。第 94 轮实测 **1.0**。
GOLDEN_FAITHFULNESS_FLOOR = 0.90
#: 每一组样本数的非空性下限（样本被清空 → 「通过」不可采信）。
MIN_SAMPLES = 2

#: 本尺子的 record() 条数下限（`Ruler.min_checks` 数的是 record() 次数）。
#: `judge()` 恒返回 6 条判据，故为 6（先量后设；严格档下需逐字相等）。
MIN_CHECKS = 6

# ---------------------------------------------------------------------------
# 内嵌样本集（自包含：不起服务、不连库、不需要密钥）
# ---------------------------------------------------------------------------

#: golden 集：答案基于上下文、有据可依（规则法应当给出**高分**）。
GOLDEN = [
    {
        "query": "人工智能专业毕业学分要求",
        "answer": "最低160学分",
        "contexts": ["人工智能专业最低毕业学分要求为160学分。"],
        "ground_truth": "160学分",
    },
    {
        "query": "计算机专业学分要求",
        "answer": "最低160学分",
        "contexts": ["计算机专业最低毕业学分要求为160学分。"],
        "ground_truth": "160学分",
    },
    {
        "query": "图书馆开放时间",
        "answer": "每日8点到22点",
        "contexts": ["图书馆每日8:00至22:00开放，节假日不休。"],
        "ground_truth": "8点到22点",
    },
]

#: bad 集：答案与问题/上下文完全无关（规则法应当给出**低分**）。
BAD = [
    {
        "query": "学分要求",
        "answer": "今天天气很好，适合出门散步。",
        "contexts": ["培养方案显示最低毕业学分为 160。"],
    },
    {
        "query": "图书馆开放时间",
        "answer": "我喜欢吃苹果和香蕉。",
        "contexts": ["图书馆每日8:00至22:00开放。"],
    },
]


# ---------------------------------------------------------------------------
# 度量（真实评测器；导入失败即「没量成」）
# ---------------------------------------------------------------------------

def _load_evaluator():
    """**延迟**导入本仓评测器；不可用时返回 ``(None, 理由)``，绝不抛异常。

    与 `_ui_ruler.load_playwright()` 同一形态：若在**模块顶层** import，
    依赖缺失时 ImportError 在导入期抛出 → 退出码 1，与「评测不合格」同形。
    搬进函数体后，调用方据理由 `mark_no_env()` → 退出码 4。
    """
    try:
        from app.evaluation.rag_evaluator import RAGEvaluator
    except Exception as exc:  # noqa: BLE001 —— 导入不了一律算「没量成」，不挑异常类型
        return None, f"评测器不可用（{exc!r}）—— 先装依赖：pip install -r requirements.txt"
    return RAGEvaluator, None


def measure(evaluator, samples) -> dict:
    """用评测器度量一组样本，返回 ``{count, mean_overall, mean_faithfulness, metrics_ok}``。

    ``metrics_ok``：每个指标都写明了「谁算的、中文名」（诚实性），
    源自评测器自己的 `details`（不另造一份口径）。
    """
    overalls: list[float] = []
    faithfulness: list[float] = []
    metrics_ok = True
    for s in samples:
        r = evaluator.evaluate(**s)
        overalls.append(float(r.overall_score))
        faithfulness.append(float(r.faithfulness))
        m = (r.details or {}).get("metrics", {})
        if not isinstance(m, dict) or not m:
            metrics_ok = False
            continue
        for info in m.values():
            if info.get("method") not in ("llm", "rule"):
                metrics_ok = False
            if not info.get("name") or str(info.get("name")).isascii():
                metrics_ok = False
    n = len(samples)
    return {
        "count": n,
        "mean_overall": (sum(overalls) / n) if n else 0.0,
        "mean_faithfulness": (sum(faithfulness) / n) if n else 0.0,
        "metrics_ok": metrics_ok,
    }


def judge(n_golden: int, n_bad: int, g_mean: float, b_mean: float,
          g_faith: float, metrics_ok: bool) -> list[tuple[bool, str, str]]:
    """纯函数：把两组度量值判成 6 条判据。抽成纯函数是为了让自检能直接喂合成数字。

    每一条的**含义**都必须能单独说清（哪条判据拦下的），否则「全绿」可能只是「根本没测」。
    """
    margin = g_mean - b_mean
    return [
        (n_golden >= MIN_SAMPLES and n_bad >= MIN_SAMPLES,
         "评测样本非空性（golden / bad 各不少于下限）",
         f"golden {n_golden} / bad {n_bad}（下限 {MIN_SAMPLES}）"),
        (g_mean >= GOLDEN_OVERALL_FLOOR,
         "golden 平均综合分 ≥ 地板",
         f"{g_mean:.4f}（地板 {GOLDEN_OVERALL_FLOOR}）"),
        (b_mean <= BAD_OVERALL_CEIL,
         "bad 平均综合分 ≤ 上限（坏答案不许得高分）",
         f"{b_mean:.4f}（上限 {BAD_OVERALL_CEIL}）"),
        (margin >= DISCRIMINATION_MARGIN,
         "判别力（golden 均值 − bad 均值）≥ 边距",
         f"{margin:.4f}（边距 {DISCRIMINATION_MARGIN}）"),
        (g_faith >= GOLDEN_FAITHFULNESS_FLOOR,
         "golden 平均忠实度 ≥ 地板（答案有据可依）",
         f"{g_faith:.4f}（地板 {GOLDEN_FAITHFULNESS_FLOOR}）"),
        (metrics_ok,
         "指标自描述完整（每个指标都写明方法与中文名）",
         "完整" if metrics_ok else "缺字段或拿了内部字段名当标签"),
    ]


# ---------------------------------------------------------------------------
# 自检：三侧（敏感性 / 特异性 / 非空性）
# ---------------------------------------------------------------------------

def self_check() -> list[str]:
    """证明这把尺子有牙。返回问题列表（空 = 通过）。**不需要评测器**（纯判据）。"""
    problems: list[str] = []

    # 特异性：合格的一组数字必须**全部**判过。
    good = judge(len(GOLDEN), len(BAD), 0.80, 0.17, 1.0, True)
    if not all(ok for ok, _n, _d in good):
        problems.append(f"特异性失败：合格数字被判失败 {[n for ok, n, _d in good if not ok]}")

    # 敏感性：golden 分低到地板以下，必须被判失败。
    low = judge(len(GOLDEN), len(BAD), 0.10, 0.17, 1.0, True)
    if all(ok for ok, _n, _d in low):
        problems.append("敏感性失败：golden 综合分远低于地板却没被判失败")

    # 敏感性：判别力塌陷（金=坏）必须被判失败 —— 恒返回同分的坏评测器要能被抓。
    flat = judge(len(GOLDEN), len(BAD), 0.50, 0.50, 1.0, True)
    if all(ok for ok, _n, _d in flat):
        problems.append("敏感性失败：金坏同分（无判别力）却没被判失败")

    # 敏感性：bad 集得了高分必须被判失败。
    bad_high = judge(len(GOLDEN), len(BAD), 0.80, 0.80, 1.0, True)
    if all(ok for ok, _n, _d in bad_high):
        problems.append("敏感性失败：坏答案得高分却没被判失败")

    # 非空性：样本数不足时，「通过」不可采信。
    empty = judge(0, 0, 0.0, 0.0, 0.0, True)
    if all(ok for ok, _n, _d in empty):
        problems.append("非空性失败：样本为空，判据却全过")

    # 阈值非空性：地板/上限/边距不得为 0（0 会让判据形同虚设）。
    for name, val in (("GOLDEN_OVERALL_FLOOR", GOLDEN_OVERALL_FLOOR),
                      ("DISCRIMINATION_MARGIN", DISCRIMINATION_MARGIN),
                      ("GOLDEN_FAITHFULNESS_FLOOR", GOLDEN_FAITHFULNESS_FLOOR)):
        if val <= 0:
            problems.append(f"阈值非空性失败：{name}={val}（0 等于没设门槛）")

    # 判据条数必须逐字等于声明的下限（严格档下靠它对账）。
    if len(judge(3, 2, 0.8, 0.1, 1.0, True)) != MIN_CHECKS:
        problems.append(f"判据条数与 MIN_CHECKS={MIN_CHECKS} 对不上")

    return problems


def main() -> int:
    if "--self-check" in sys.argv:
        problems = self_check()
        if problems:
            print("尺子自检失败（这次的数字不可采信）：")
            for p in problems:
                print(f"  · {p}")
            return 2
        print("尺子自检 通过 · 敏感性/特异性/非空性都成立")
        return 0

    ruler = Ruler("eval_gate", MIN_CHECKS)

    problems = self_check()
    if problems:
        print("  尺子自检 失败")
        for p in problems:
            print(f"  **失败** {p}")
        print("  尺子自检失败 —— 下面的数字不可采信")
        return 2
    print("  尺子自检 通过（敏感性 + 特异性 + 非空性）")

    evaluator_cls, reason = _load_evaluator()
    if reason:
        print(f"**没量成**：{reason}")
        ruler.mark_no_env(reason)
        return ruler.finish()

    evaluator = evaluator_cls()
    g = measure(evaluator, GOLDEN)
    b = measure(evaluator, BAD)
    print(f"golden：{g['count']} 条 · 平均综合分 {g['mean_overall']:.4f} · "
          f"平均忠实度 {g['mean_faithfulness']:.4f}")
    print(f"bad：   {b['count']} 条 · 平均综合分 {b['mean_overall']:.4f}")
    print()

    for ok, name, detail in judge(g["count"], b["count"], g["mean_overall"],
                                  b["mean_overall"], g["mean_faithfulness"],
                                  g["metrics_ok"]):
        ruler.check(ok, name, detail)
    return ruler.finish()


#: 命令行面（第 128 轮 W66）：拼错的开关必须当场报错，不能静默跑全量。
_ARGS = {"prog": "check_eval_gate.py", "summary": "评测门禁：内嵌黄金集跑分并卡阈值", "flags": ("--self-check",), "positional": 0}


if __name__ == "__main__":
    from _cli_guard import guard

    _rc = guard(sys.argv[1:], **_ARGS)
    if _rc is not None:
        sys.exit(_rc)
    sys.exit(main())
