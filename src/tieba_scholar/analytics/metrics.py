"""Statistical, information-theoretic, and hypothesis-testing primitives."""

from __future__ import annotations

import math
from typing import Sequence

import numpy as np
from scipy import stats


def wilson_ci(successes: int, total: int, confidence: float = 0.95) -> tuple[float, float, float]:
    """Compute proportion and Wilson score confidence interval (p, low, high).

    Preferred over Wald intervals for small samples and extreme proportions.
    """
    if total <= 0:
        return (0.0, 0.0, 0.0)
    # min/max propagate NaN, which collapsed the interval to a point.
    confidence = float(confidence)
    if not math.isfinite(confidence):
        confidence = 0.95
    confidence = min(0.999999, max(0.000001, confidence))
    k = max(0, min(int(successes), int(total)))
    p = k / total
    z = float(stats.norm.ppf(1.0 - (1.0 - confidence) / 2.0))
    z2 = z * z
    denom = 1.0 + z2 / total
    center = (p + z2 / (2.0 * total)) / denom
    margin = (z / denom) * math.sqrt((p * (1.0 - p) / total) + (z2 / (4.0 * total * total)))
    return (p, max(0.0, center - margin), min(1.0, center + margin))


def shannon_entropy(counts: Sequence[float], base: float = 2.0) -> float:
    """Compute Shannon entropy H = -sum(p_i * log_base(p_i))."""
    if not math.isfinite(float(base)) or base <= 1.0:
        raise ValueError("entropy base 必须是有限且 > 1")
    arr = np.asarray([c for c in _finite(counts) if c > 0], dtype=float)
    if arr.size == 0:
        return 0.0
    # 先按 max 归一化再求和：极大有限值（如 1e308）直接求和会上溢为 inf，
    # 概率归一化对整体缩放不变，结果语义不受影响。
    arr = arr / arr.max()
    probs = arr / arr.sum()
    # M-11: 跨度极大的输入在归一化后极小项下溢为 0.0，0*log(0)=NaN 会被
    # max(0.0, NaN) 静默吞成 0.0；先把 0 概率项过滤掉再求熵。
    probs = probs[probs > 0]
    return float(max(0.0, float(-np.sum(probs * (np.log(probs) / math.log(base))))))


def _finite(values: Sequence[float]) -> list[float]:
    out: list[float] = []
    for value in values:
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(number):
            out.append(number)
    return out


def pielou_evenness(counts: Sequence[float]) -> float:
    """Normalized Shannon diversity J = H / log2(S) in [0, 1]."""
    nonzero = [c for c in _finite(counts) if c > 0]
    if len(nonzero) <= 1:
        return 0.0
    h = shannon_entropy(nonzero, base=2.0)
    # Float error can push an all-equal distribution to 1.0000000000000002.
    return float(min(1.0, max(0.0, h / math.log2(len(nonzero)))))


def herfindahl_index(counts: Sequence[float]) -> float:
    """Herfindahl-Hirschman Index (HHI = sum(s_i^2)) in (0, 1]. Higher = more concentrated."""
    arr = np.asarray([c for c in _finite(counts) if c > 0], dtype=float)
    if arr.size == 0:
        return 0.0
    # 先按 max 归一化再求和：极大有限值直接求和会上溢为 inf；
    # HHI 对整体缩放不变，结果语义不受影响。
    arr = arr / arr.max()
    shares = arr / arr.sum()
    return float(np.sum(shares * shares))


def gini_coefficient(values: Sequence[float]) -> float:
    """Compute Gini coefficient in [0, 1] for non-negative numeric arrays."""
    arr = np.asarray([v for v in _finite(values) if v >= 0], dtype=float)
    if arr.size == 0 or np.all(arr == 0):
        return 0.0
    # 先按 max 归一化再求和：极大有限值直接求和会上溢为 inf/nan；
    # Gini 对整体缩放不变，结果语义不受影响。
    arr = arr / arr.max()
    arr.sort()
    n = arr.size
    idx = np.arange(1, n + 1, dtype=float)
    value = float((2.0 * np.sum(idx * arr)) / (n * np.sum(arr)) - (n + 1.0) / n)
    return float(min(1.0, max(0.0, value)))


def burstiness_index(timestamps: Sequence[int | float]) -> float:
    """Barabási & Goh (2008) burstiness parameter B = (sigma - mu) / (sigma + mu) in [-1, 1].

    B -> -1: periodic/regular; B ~ 0: Poisson/random; B -> +1: highly bursty activity.
    """
    ts = sorted(t for t in _finite(timestamps) if t > 0)
    if len(ts) < 3:
        return 0.0
    iet = np.diff(ts)
    # M-08: 间隔量级 >= 1e154 时 mean/std 直接上溢为 inf，B 退化为 nan。
    # 先按最大间隔归一化（B 对整体缩放不变），再算均值与标准差。
    scale = float(np.max(iet)) if iet.size else 0.0
    if scale > 0:
        iet = iet / scale
    mu = float(np.mean(iet))
    sigma = float(np.std(iet, ddof=1)) if len(iet) > 1 else 0.0
    denom = sigma + mu
    if denom <= 0:
        return 0.0
    return float((sigma - mu) / denom)


def descriptive_stats(values: Sequence[float]) -> dict[str, float]:
    """Return a descriptive summary (mean, std, median, IQR, min, max, p90)."""
    arr = np.asarray(_finite(values), dtype=float)
    if arr.size == 0:
        return {
            "count": 0,
            "mean": 0.0,
            "std": 0.0,
            "min": 0.0,
            "q25": 0.0,
            "median": 0.0,
            "q75": 0.0,
            "iqr": 0.0,
            "p90": 0.0,
            "max": 0.0,
        }
    q25, med, q75, p90 = np.percentile(arr, [25, 50, 75, 90])
    # M-08: 大有限浮点（如 1e200）直接求 mean/std 会上溢为 inf，破坏
    # json.dumps(allow_nan=False)。按 max(|x|) 缩放后再乘回，真值不变。
    scale = float(np.max(np.abs(arr))) if arr.size else 0.0
    scaled = arr / scale if scale > 0 else arr
    mean = float(np.mean(scaled)) * scale if scale > 0 else float(np.mean(arr))
    std = (
        float(np.std(scaled, ddof=1)) * scale
        if arr.size > 1 and scale > 0
        else (float(np.std(arr, ddof=1)) if arr.size > 1 else 0.0)
    )
    return {
        "count": int(arr.size),
        "mean": round(mean, 4),
        "std": round(std, 4),
        "min": round(float(np.min(arr)), 4),
        "q25": round(float(q25), 4),
        "median": round(float(med), 4),
        "q75": round(float(q75), 4),
        "iqr": round(float(q75 - q25), 4),
        "p90": round(float(p90), 4),
        "max": round(float(np.max(arr)), 4),
    }


def pmi_and_lift(
    co_count: int, count_a: int, count_b: int, total_users: int
) -> tuple[float, float]:
    """Pointwise Mutual Information (bits) and Lift between two co-occurring forums."""
    if total_users <= 0 or co_count <= 0 or count_a <= 0 or count_b <= 0:
        return (0.0, 0.0)
    p_ab = co_count / total_users
    p_a = count_a / total_users
    p_b = count_b / total_users
    lift = p_ab / (p_a * p_b)
    pmi = math.log2(lift) if lift > 0 else 0.0
    return (round(pmi, 4), round(lift, 4))


def chi2_two_proportions(k1: int, n1: int, k2: int, n2: int) -> tuple[float | None, float]:
    """Two-sample proportion test using chi-squared (with Yates continuity) or Fisher's exact test."""
    if n1 <= 0 or n2 <= 0:
        return (0.0, 1.0)
    k1 = max(0, min(int(k1), int(n1)))
    k2 = max(0, min(int(k2), int(n2)))
    table = np.array([[k1, n1 - k1], [k2, n2 - k2]], dtype=int)
    if np.any(table.sum(axis=0) == 0) or np.any(table.sum(axis=1) == 0):
        return (0.0, 1.0)
    expected = stats.contingency.expected_freq(table)
    if np.min(expected) < 5:
        _, p_val = stats.fisher_exact(table)
        chi2_stat = None  # chi-square is not defined for Fisher's exact test
    else:
        chi2_stat, p_val, _, _ = stats.chi2_contingency(table, correction=True)
    return (None if chi2_stat is None else round(float(chi2_stat), 4), float(p_val))


def benjamini_hochberg_fdr(p_values: Sequence[float]) -> list[float]:
    """Benjamini-Hochberg FDR adjusted q-values (NaN inputs stay NaN)."""
    m_total = len(p_values)
    if m_total == 0:
        return []
    valid = [
        (i, float(p))
        for i, p in enumerate(p_values)
        if math.isfinite(float(p)) and 0.0 <= float(p) <= 1.0
    ]
    m = len(valid)
    q_values = [float("nan")] * m_total
    if m == 0:
        return q_values
    indexed = sorted(valid, key=lambda x: x[1])
    prev_q = 1.0
    for rank_rev, (orig_idx, p) in enumerate(reversed(indexed)):
        rank = m - rank_rev
        q = min(prev_q, p * m / rank)
        q_values[orig_idx] = min(1.0, max(0.0, q))
        prev_q = q_values[orig_idx]
    return q_values
