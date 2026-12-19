"""数据集实验的纯逻辑：合成测试集、配对比较。

两件事都刻意**不依赖数据库、不调用外部模型**：

- 合成用固定的改写前缀，同输入必然同输出，回归对比才有可复现的基线；
- 配对比较只做符号检验近似，不引入 scipy（本机自用，没必要为一个
  近似检验新增依赖）。

答案质量评分走 ``app/evaluation/rag_evaluator.py``（有模型时用它精判，
无模型时启发式并在结果里标注来源）；第 131 轮删掉了没人调用的
``judge_answer`` —— 它重复了那条路径，且没有任何接口或页面能到达。
"""

from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

# 同义改写前缀。顺序固定，派生结果才确定（不能依赖随机数或集合迭代顺序）。
_REWRITE_PREFIXES: Tuple[str, ...] = (
    "请简要回答：",
    "用一句话说明：",
    "请说明：",
    "简要介绍一下：",
)

# 逐样本记录里不属于指标字段的键（用于配对与统计时跳过）。
_SAMPLE_META_KEYS = {"sample_index", "index"}


def synthesize_dataset(seed_samples: Sequence[Mapping[str, Any]], variants: int = 2) -> List[Dict[str, Any]]:
    """从种子样本派生确定性的改写测试集。

    只做**改写**，不生成新事实：``reference`` / ``contexts`` 原样保留，
    这样合成出来的样本仍可用同一套答案评审口径。

    Args:
        seed_samples: 种子样本，每项至少包含 ``question``，可选 ``reference`` / ``contexts``
        variants: 每条种子派生几个变体，必须 ≥ 1

    Returns:
        派生样本列表（不含种子本身），每项带 ``origin='synthetic'``
        与 ``variant_of``（种子在输入中的下标）。

    Raises:
        ValueError: 没有种子样本，或 variants 非法 / 种子缺少 question
    """
    if not seed_samples:
        raise ValueError("种子样本为空，无法合成测试集")
    if variants < 1:
        raise ValueError(f"variants 必须 ≥ 1，当前为 {variants}")

    synthetic: List[Dict[str, Any]] = []
    for seed_index, seed in enumerate(seed_samples):
        question = str(seed.get("question") or "").strip()
        if not question:
            raise ValueError(f"第 {seed_index} 条种子样本缺少 question")

        for variant_index in range(variants):
            # 用「种子下标 + 变体下标」共同决定前缀：既保证确定性，
            # 又让不同种子的改写样式错开，测试集不会全是同一种说法。
            prefix = _REWRITE_PREFIXES[(seed_index * variants + variant_index) % len(_REWRITE_PREFIXES)]
            item: Dict[str, Any] = {
                "question": f"{prefix}{question}",
                "origin": "synthetic",
                "variant_of": seed_index,
            }
            reference = seed.get("reference")
            if reference is not None:
                item["reference"] = reference
            contexts = seed.get("contexts")
            if contexts:
                item["contexts"] = list(contexts)
            synthetic.append(item)

    return synthetic


def _is_number(value: Any) -> bool:
    """判断是否为可参与统计的数值（排除 bool：True 会被当成 1）。"""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _sign_test_significant(wins_a: int, wins_b: int) -> bool:
    """符号检验的正态近似。

    只看胜/负计数（平局退出），``|wins_a - wins_b| >= 1.96 * sqrt(n)``
    视为显著。**明确这是近似**：样本很少时它会偏乐观（例如 5 胜 0 负
    恰好越线，而精确二项检验的 p 约 0.0625）。所以返回值只是「值得再看一眼」
    的提示，不是统计学结论。
    """
    decisive = wins_a + wins_b
    if decisive == 0:
        return False
    diff = abs(wins_a - wins_b)
    return diff / (decisive**0.5) >= 1.96


def _index_samples(per_sample: Sequence[Mapping[str, Any]]) -> Dict[Any, Mapping[str, Any]]:
    """把逐样本得分按样本编号建成索引。

    优先用显式 ``sample_index`` / ``index``；没有就按数组位置配对。
    两份 run 的样本顺序理应一致，但**顺序不是契约**，显式编号更可靠。
    """
    indexed: Dict[Any, Mapping[str, Any]] = {}
    for position, row in enumerate(per_sample):
        if not isinstance(row, Mapping):
            continue
        key = row.get("sample_index", row.get("index", position))
        indexed[key] = row
    return indexed


def compare_runs(
    per_sample_a: Optional[Sequence[Mapping[str, Any]]],
    per_sample_b: Optional[Sequence[Mapping[str, Any]]],
) -> Dict[str, Any]:
    """对两次 run 的逐样本得分做配对比较。

    **配对**的含义：只比较同一条样本在两份 run 里的得分，避免把样本难度
    差异混进差值。每个指标单独统计胜/负/平，平局计入 ``ties``，
    但**不当作任何一方的优势**。

    Args:
        per_sample_a: A 组逐样本得分，如 ``[{"sample_index": 0, "score": 0.8}, ...]``
        per_sample_b: B 组逐样本得分，样本编号需与 A 对应

    Returns:
        每个指标的 {mean_a, mean_b, delta, wins_a, wins_b, ties, winner}，
        外加总体 winner 与 significant。

    Raises:
        ValueError: 任一份逐样本数据为空，或没有可配对的样本 / 共同指标。
            缺数据时**不判平**——「没测出来」和「打平」是两回事。
    """
    if not per_sample_a or not per_sample_b:
        raise ValueError("缺少逐样本得分，无法做配对比较（不能用汇总指标替代）")

    index_a = _index_samples(per_sample_a)
    index_b = _index_samples(per_sample_b)
    common_keys = [key for key in index_a if key in index_b]
    if not common_keys:
        raise ValueError("两份 run 没有相同的样本编号，无法配对比较")

    # metric -> [(a_score, b_score), ...]
    metric_pairs: Dict[str, List[Tuple[float, float]]] = {}
    for key in common_keys:
        row_a, row_b = index_a[key], index_b[key]
        for metric, value_a in row_a.items():
            if metric in _SAMPLE_META_KEYS or metric not in row_b:
                continue
            value_b = row_b[metric]
            # 只统计两边都真实存在的数值：缺一边就不配对，
            # 不能把「没测」当成 0 分或平局。
            if not _is_number(value_a) or not _is_number(value_b):
                continue
            metric_pairs.setdefault(metric, []).append((float(value_a), float(value_b)))

    if not metric_pairs:
        raise ValueError("两份 run 没有共同的逐样本指标，无法比较")

    metrics: Dict[str, Dict[str, Any]] = {}
    total_wins_a = total_wins_b = total_ties = 0
    for metric, pairs in metric_pairs.items():
        wins_a = sum(1 for a, b in pairs if a > b)
        wins_b = sum(1 for a, b in pairs if a < b)
        ties = sum(1 for a, b in pairs if a == b)
        mean_a = sum(a for a, _ in pairs) / len(pairs)
        mean_b = sum(b for _, b in pairs) / len(pairs)

        if wins_a > wins_b:
            winner = "a"
        elif wins_b > wins_a:
            winner = "b"
        else:
            winner = "tie"

        metrics[metric] = {
            "mean_a": round(mean_a, 4),
            "mean_b": round(mean_b, 4),
            "delta": round(mean_a - mean_b, 4),
            "wins_a": wins_a,
            "wins_b": wins_b,
            "ties": ties,
            "paired_samples": len(pairs),
            "winner": winner,
            "significant": _sign_test_significant(wins_a, wins_b),
        }
        total_wins_a += wins_a
        total_wins_b += wins_b
        total_ties += ties

    if total_wins_a > total_wins_b:
        overall_winner = "a"
    elif total_wins_b > total_wins_a:
        overall_winner = "b"
    else:
        overall_winner = "tie"

    return {
        "paired_samples": len(common_keys),
        "metrics": metrics,
        "winner": overall_winner,
        "wins_a": total_wins_a,
        "wins_b": total_wins_b,
        "ties": total_ties,
        "significant": _sign_test_significant(total_wins_a, total_wins_b),
        "note": "符号检验近似：只看胜/负计数，平局退出检验；样本少时结论偏宽松。"
        "总体计数按指标合并，同一样本在不同指标上各计一次。",
    }
