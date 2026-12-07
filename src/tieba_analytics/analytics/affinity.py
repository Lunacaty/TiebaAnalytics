"""Forum composition affinity, distance metrics and family structure analysis.

Each forum is described by the distribution of its members' *other* followed
forums ("composition"). Two forums are "close" when those distributions are
similar. This module turns a set of per-forum member samples into:

* an **affinity matrix** (cosine / JSD / Bhattacharyya) — "家族亲和度";
* a **distance matrix** (Hellinger / Aitchison / JSD distance) — "成分距离";
* **correspondence-analysis / MDS coordinates** so forums can be plotted in 2-D;
* **community labels**, **centrality**, full-space **medoid center** (plus
  stability margin) and **cohesion hub** (from internal mutual follows);
* **internal mutual-follow relations** (rivalry / dependency / ally signals);
* **axis projection** (with self-qualification rate on diagonal and 2-axis
  net polarity) and **LOO centrifugality / belongingness** with small-sample
  noise awareness.
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Sequence

import numpy as np

from ..models import ForumMemberSample


# --------------------------------------------------------------------------- #
# Cross-circle mega-forum stopwords (generic Tieba-wide background noise)
# --------------------------------------------------------------------------- #
# 仅收录全站通吃、跨圈普遍关注的平台/泛娱乐/综合水吧；
# 不收录垂类核心大吧（如 Steam、原神、英雄联盟等），以免误伤垂类圈子信号。
# 若某个停用词恰好是本次分析的成员吧或 --axes，会自动豁免。
DEFAULT_STOPWORD_FORUMS: frozenset[str] = frozenset({
    # 平台 / 官方 / 签到类
    "百度贴吧", "贴吧", "百度", "贴吧意见反馈", "贴吧曝光台", "贴吧小助手",
    "贴吧活动", "签到", "吧主",
    # 全站泛娱乐 / 杂谈 / 情绪 / 日常类
    "搞笑", "内涵段子", "滑稽", "弱智", "沙雕", "吐槽", "吃瓜",
    "日常", "生活", "情感", "树洞", "心情", "故事", "小说",
    "电影", "音乐", "美食", "旅游", "摄影", "壁纸", "头像", "表情包",
    # 全站高泛流量综合 / 抽象 / 跨平台热议大吧
    "孙笑川", "抗压背锅", "李毅", "帝吧", "百度李毅",
    "知乎", "bilibili", "b站", "哔哩哔哩", "抖音", "微博", "小红书", "虎扑", "nga",
    # 泛校园 / 求职 / 消费 / 薅羊毛类
    "大学", "考研", "高考", "公务员", "职场", "兼职",
    "租房", "二手", "闲鱼", "拼多多", "淘宝", "京东", "羊毛", "薅羊毛", "福利",
})


# --------------------------------------------------------------------------- #
# Data preparation
# --------------------------------------------------------------------------- #
def _scaled_total(v: np.ndarray) -> float:
    """BUG-05: 行和的分母——先按最大值缩放再求和，极大有限权重不再上溢。"""
    arr = np.asarray(v, dtype=float)
    if arr.size == 0:
        return 0.0
    scale = float(np.max(np.abs(arr)))
    if scale <= 0.0:
        return 0.0
    return float((arr / scale).sum())


def _normalized(v: np.ndarray) -> np.ndarray:
    """归一化为比例分布：缩放域求和，真值（比例）不变、绝不上溢。"""
    arr = np.asarray(v, dtype=float)
    scale = float(np.max(np.abs(arr))) if arr.size else 0.0
    if scale <= 0.0:
        return arr
    scaled = arr / scale
    total = float(scaled.sum())
    if total <= 0.0:
        return arr
    return scaled / total


def _jsd(p: np.ndarray, q: np.ndarray, eps: float = 1e-12) -> float:
    """Jensen-Shannon divergence in bits for two (non-negative) vectors (vectorized)."""
    p = np.asarray(p, dtype=float)
    q = np.asarray(q, dtype=float)
    ps, qs = _scaled_total(p), _scaled_total(q)
    if ps <= 0.0 or qs <= 0.0:
        return 1.0  # either distribution empty -> no similarity evidence
    p, q = _normalized(p), _normalized(q)
    m = 0.5 * (p + q)
    mask_p = (p > eps) & (m > eps)
    mask_q = (q > eps) & (m > eps)
    jsd = 0.0
    if mask_p.any():
        jsd += 0.5 * float(np.sum(p[mask_p] * np.log2(p[mask_p] / m[mask_p])))
    if mask_q.any():
        jsd += 0.5 * float(np.sum(q[mask_q] * np.log2(q[mask_q] / m[mask_q])))
    return max(0.0, min(1.0, jsd))


def _cosine(a: np.ndarray, b: np.ndarray) -> float:
    # L-02: 权重可达 1e200，未缩放时 norm/dot 上溢为 inf/inf=nan，再被
    # clip 静默折叠成 0.0。余弦相似度对整体缩放不变，先各自归一化再算。
    a = np.asarray(a, dtype=float)
    b = np.asarray(b, dtype=float)
    scale_a = float(np.max(np.abs(a))) if a.size else 0.0
    scale_b = float(np.max(np.abs(b))) if b.size else 0.0
    if scale_a > 0.0:
        a = a / scale_a
    if scale_b > 0.0:
        b = b / scale_b
    na = float(np.linalg.norm(a))
    nb = float(np.linalg.norm(b))
    if na <= 0.0 or nb <= 0.0:
        return 0.0
    return float(np.clip(float(np.dot(a, b)) / (na * nb), -1.0, 1.0))


def _hellinger(p: np.ndarray, q: np.ndarray) -> float:
    p = np.asarray(p, dtype=float)
    q = np.asarray(q, dtype=float)
    ps, qs = _scaled_total(p), _scaled_total(q)
    if ps <= 0.0 or qs <= 0.0:
        return 1.0
    p, q = _normalized(p), _normalized(q)
    return float(math.sqrt(max(0.0, min(1.0, 1.0 - float(np.sum(np.sqrt(p * q)))))))


@dataclass(slots=True)
class CompositionTable:
    """Rows = forums, columns = context forums, values = member counts."""

    forums: list[str]
    contexts: list[str]
    counts: np.ndarray  # shape (n_forums, n_contexts)
    valid_members: np.ndarray  # shape (n_forums,)

    def proportions(self) -> np.ndarray:
        # BUG-05: 缩放域逐行归一化，极大有限权重的行和不再上溢为 inf。
        counts = np.asarray(self.counts, dtype=float)
        if counts.size == 0 or counts.shape[1] == 0:
            return counts  # 无关联上下文：保持空表形状，原样返回
        scale = np.max(np.abs(counts), axis=1, keepdims=True)
        scale = np.where(scale > 0, scale, 1.0)
        scaled = counts / scale
        denom = scaled.sum(axis=1, keepdims=True)
        denom = np.where(denom <= 0, 1.0, denom)
        return scaled / denom

    def coverage_rates(self) -> np.ndarray:
        """Per-forum member coverage rate (counts / valid_members), row-scale invariant."""
        counts = np.asarray(self.counts, dtype=float)
        if counts.size == 0 or counts.shape[1] == 0:
            return counts
        valid = np.asarray(self.valid_members, dtype=float).reshape(-1, 1)
        row_max = np.max(np.abs(counts), axis=1, keepdims=True)
        fallback = np.where(row_max > 0, row_max, 1.0)
        denom = np.where(valid > 0, valid, fallback)
        # Compute in scaled domain to avoid overflow on extreme finite weights.
        scale = np.maximum(np.abs(denom), np.where(row_max > 0, row_max, 1.0))
        return np.clip((counts / scale) / (denom / scale), 0.0, 1.0)

    def tfidf(self) -> np.ndarray:
        n = self.counts.shape[0]
        df = (self.counts > 0).sum(axis=0).astype(float)
        idf = np.log((1.0 + n) / (1.0 + df)) + 1.0
        return self.counts * idf

    def to_dict(self) -> dict[str, Any]:
        return {
            "forums": self.forums,
            "contexts": self.contexts,
            "counts": self.counts.round(4).tolist(),
            "valid_members": self.valid_members.tolist(),
        }




def subsample_forums(
    samples_by_forum: dict[str, Sequence[ForumMemberSample]],
    max_per_forum: int,
) -> dict[str, Sequence[ForumMemberSample]]:
    """Uniformly downsample each forum member list to at most max_per_forum.

    Deterministic stride-based sampling so reruns on the same data produce
    identical results. Empty/hidden follow lists are kept with the same
    stride, otherwise the distribution gets biased toward users with
    richer follow lists.
    """
    if max_per_forum <= 0:
        return samples_by_forum
    out: dict[str, Sequence[ForumMemberSample]] = {}
    for name, samples in samples_by_forum.items():
        n = len(samples)
        if n <= max_per_forum:
            out[name] = samples
            continue
        step = math.ceil(n / max_per_forum)
        out[name] = list(samples[::step])[:max_per_forum]
    return out


def _build_table_from_counters(
    forums: list[str],
    counters: dict[str, dict[str, float] | Counter[str]],
    valid_members: list[float],
    *,
    min_component_share: float = 0.0,
    min_component_count: int = 0,
    protected_forums: set[str] | None = None,
) -> CompositionTable:
    """Materialize a CompositionTable by sparse-filtering each row BEFORE allocating NumPy.

    Avoids allocating a dense (n_forums x 500k) matrix and pure-Python O(F*C)
    filtering loop when rare tail forums exist across large member samples.
    """
    apply_filter = min_component_share > 0 or min_component_count > 0
    protected = protected_forums or set()
    filtered_rows: list[dict[str, float]] = []
    context_set: set[str] = set()

    for i, forum in enumerate(forums):
        raw_row = counters[forum]
        if apply_filter:
            threshold = max(float(min_component_count), float(min_component_share) * valid_members[i])
            row_dict = {
                name: val
                for name, val in raw_row.items()
                if val > 0.0 and (val >= threshold or name in protected)
            }
        else:
            row_dict = {name: val for name, val in raw_row.items() if val > 0.0}
        filtered_rows.append(row_dict)
        context_set.update(row_dict.keys())

    contexts = sorted(context_set)
    counts = np.zeros((len(forums), len(contexts)), dtype=float)
    index = {name: j for j, name in enumerate(contexts)}
    for i, row_dict in enumerate(filtered_rows):
        row_arr = counts[i]
        for name, value in row_dict.items():
            row_arr[index[name]] = value

    return CompositionTable(
        forums=forums,
        contexts=contexts,
        counts=counts,
        valid_members=np.asarray(valid_members, dtype=float),
    )


def build_composition_table(
    samples_by_forum: dict[str, Sequence[ForumMemberSample]],
    *,
    level_to_valid: int = 1,
    exclude_self: bool = True,
    exclude_forums: set[str] | None = None,
    min_component_share: float = 0.0,
    min_component_count: int = 0,
    protected_forums: set[str] | None = None,
) -> CompositionTable:
    """Aggregate per-forum member samples into a forum x context-forum count table.

    ``min_component_share`` / ``min_component_count`` drop rare components per row
    (e.g. a forum followed by only a handful of members). This denoises distance
    and affinity metrics and cuts computation.
    """
    forums = list(samples_by_forum.keys())
    counters: dict[str, dict[str, float]] = {}
    valid_members: list[float] = []
    excl = exclude_forums or set()

    for forum in forums:
        counter: dict[str, float] = {}
        valid_weight = 0.0
        for sample in samples_by_forum[forum]:
            if getattr(sample, "privacy_hidden", False):
                continue
            raw_weight = getattr(sample, "weight", 1.0)
            weight = 1.0 if raw_weight is None else float(raw_weight)
            if not math.isfinite(weight) or weight <= 0:
                continue
            seen: set[str] = set()
            for ff in sample.followed_forums:
                if ff.level < level_to_valid:
                    continue
                fname = ff.fname
                if not fname:
                    continue
                if exclude_self and fname == forum:
                    continue
                if excl and fname in excl:
                    continue
                seen.add(fname)
            if not seen:
                continue
            valid_weight += weight
            if weight == 1.0:
                for fname in seen:
                    counter[fname] = counter.get(fname, 0.0) + 1.0
            else:
                for fname in seen:
                    counter[fname] = counter.get(fname, 0.0) + weight
        counters[forum] = counter
        valid_members.append(valid_weight)

    return _build_table_from_counters(
        forums,
        counters,
        valid_members,
        min_component_share=min_component_share,
        min_component_count=min_component_count,
        protected_forums=protected_forums,
    )


def auto_dimension_count(n_forums: int, n_available: int) -> int:
    """Sublinear dimension cap with stability floor and noise ceiling.

    Replaces the naive ``2 * n_forums`` rule: keeps enough dimensions on small
    circles (floor 20) to prevent center instability while capping large
    circles (ceiling 60) to avoid sparse-tail noise.
    """
    if n_available <= 0:
        return 0
    target = int(round(12.0 + 12.0 * math.log(max(2, int(n_forums)))))
    target = max(20, min(60, target))
    return max(2, min(n_available, target))


def filter_top_components(
    table: CompositionTable,
    k: int,
    *,
    priority_forums: Sequence[str] | None = None,
    must_keep: Sequence[str] | None = None,
) -> CompositionTable:
    """Keep at most ``k`` context dimensions using scale-balanced selection.

    Selection order:
    1. ``must_keep`` (user-selected axes) and ``priority_forums`` (if present);
    2. Per-forum top-m quota (on row-normalized coverage rates) so large forums
       cannot drown out small forums or erase an outlier's signature contexts;
    3. Remaining slots ranked by macro-averaged coverage boosted by cross-forum
       dispersion ``mean(rate) * (1 + 0.5 * std(rate))`` (down-ranking flat,
       ubiquitous noise forums).
    """
    if k <= 0 or k >= len(table.contexts):
        return table

    rates = table.coverage_rates()
    n_forums, n_contexts = rates.shape
    index = {name: j for j, name in enumerate(table.contexts)}
    names = [*(must_keep or []), *(priority_forums or [])]
    priority = list(dict.fromkeys(index[name] for name in names if name in index))
    selected: list[int] = list(priority)
    selected_set: set[int] = set(selected)
    effective_k = max(k, len(priority))

    # Step 2: per-forum top-m quota in round-robin order across active rows.
    active_rows = [i for i in range(n_forums) if float(rates[i].sum()) > 0.0]
    remaining_slots = effective_k - len(selected)
    if active_rows and remaining_slots >= len(active_rows):
        per_forum_m = max(1, min(3, remaining_slots // len(active_rows)))
        per_forum_ranked: list[list[int]] = []
        for i in active_rows:
            ranked_i = sorted(
                [j for j in range(n_contexts) if rates[i, j] > 0.0],
                key=lambda j, row=i: (float(rates[row, j]), table.contexts[j]),
                reverse=True,
            )
            per_forum_ranked.append(ranked_i[:per_forum_m])
        for rank in range(per_forum_m):
            for ranked_i in per_forum_ranked:
                if len(selected) >= effective_k:
                    break
                if rank < len(ranked_i):
                    j = ranked_i[rank]
                    if j not in selected_set:
                        selected.append(j)
                        selected_set.add(j)
            if len(selected) >= effective_k:
                break

    # Step 3: fill remaining slots by macro-mean coverage + dispersion.
    if len(selected) < effective_k:
        active_rates = rates[active_rows] if active_rows else rates
        if active_rates.size > 0:
            macro_mean = active_rates.mean(axis=0)
            dispersion = active_rates.std(axis=0)
            scores = macro_mean * (1.0 + 0.5 * dispersion)
        else:
            scores = np.zeros(n_contexts, dtype=float)
        rest = sorted(
            [j for j in range(n_contexts) if j not in selected_set],
            key=lambda j: (float(scores[j]), table.contexts[j]),
            reverse=True,
        )
        selected.extend(rest[: effective_k - len(selected)])

    keep = sorted(set(selected[:effective_k]))
    return CompositionTable(
        forums=table.forums,
        contexts=[table.contexts[j] for j in keep],
        counts=table.counts[:, keep],
        valid_members=table.valid_members,
    )


# --------------------------------------------------------------------------- #
# Pairwise metrics
# --------------------------------------------------------------------------- #
@dataclass(slots=True)
class PairwiseScore:
    a: str
    b: str
    cosine: float
    jsd_similarity: float
    bhattacharyya: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "a": self.a,
            "b": self.b,
            "cosine": round(self.cosine, 4),
            "jsd_similarity": round(self.jsd_similarity, 4),
            "bhattacharyya": round(self.bhattacharyya, 4),
        }


def _weighted_vectors(table: CompositionTable, weight: str) -> np.ndarray:
    if weight == "tfidf":
        return table.tfidf()
    if weight == "count":
        return table.counts
    if weight == "proportion":
        return table.proportions()
    if weight == "binary":
        return (table.counts > 0).astype(float)
    raise ValueError(f"unsupported weight: {weight!r}")


def _row_unit_l2(mat: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Scale-invariant row L2 normalization (prevents overflow on 1e200 weights)."""
    arr = np.asarray(mat, dtype=float)
    n = arr.shape[0]
    if arr.size == 0 or arr.shape[1] == 0:
        return np.zeros_like(arr), np.zeros(n, dtype=bool)
    scale = np.max(np.abs(arr), axis=1, keepdims=True)
    nonzero = (scale.ravel() > 0.0)
    safe_scale = np.where(scale > 0.0, scale, 1.0)
    scaled = arr / safe_scale
    norms = np.linalg.norm(scaled, axis=1, keepdims=True)
    valid = nonzero & (norms.ravel() > 0.0)
    safe_norms = np.where(norms > 0.0, norms, 1.0)
    return scaled / safe_norms, valid


def _jsd_matrix_from_props(props: np.ndarray, eps: float = 1e-12) -> np.ndarray:
    """Vectorized symmetric pairwise JSD matrix (in bits) from normalized rows."""
    n = props.shape[0]
    jsd_mat = np.zeros((n, n), dtype=float)
    if n <= 1:
        return jsd_mat
    if props.shape[1] == 0:
        jsd_mat.fill(1.0)
        np.fill_diagonal(jsd_mat, 0.0)
        return jsd_mat
    row_sums = props.sum(axis=1)
    empty = row_sums <= 0.0
    # Compute upper triangle row-by-row with NumPy broadcasting (fast & low memory)
    for i in range(n - 1):
        if empty[i]:
            jsd_mat[i, i + 1 :] = 1.0
            jsd_mat[i + 1 :, i] = 1.0
            continue
        p = props[i : i + 1]  # (1, C)
        q = props[i + 1 :]    # (n-1-i, C)
        m = 0.5 * (p + q)
        mp = (p > eps) & (m > eps)
        mq = (q > eps) & (m > eps)
        val = np.zeros(q.shape[0], dtype=float)
        if mp.any():
            ratio_p = np.where(mp, p / np.where(mp, m, 1.0), 1.0)
            val += 0.5 * np.sum(np.where(mp, p * np.log2(ratio_p), 0.0), axis=1)
        if mq.any():
            ratio_q = np.where(mq, q / np.where(mq, m, 1.0), 1.0)
            val += 0.5 * np.sum(np.where(mq, q * np.log2(ratio_q), 0.0), axis=1)
        val = np.clip(val, 0.0, 1.0)
        val = np.where(empty[i + 1 :], 1.0, val)
        jsd_mat[i, i + 1 :] = val
        jsd_mat[i + 1 :, i] = val
    return jsd_mat


def pairwise_affinity(
    table: CompositionTable,
    *,
    weight: str = "tfidf",
) -> list[PairwiseScore]:
    """Compute pairwise affinity between every pair of forums (vectorized)."""
    vectors = _weighted_vectors(table, weight)
    props = table.proportions()
    n = len(table.forums)
    if n <= 1:
        return []

    unit_v, valid_v = _row_unit_l2(vectors)
    cos_mat = np.clip(unit_v @ unit_v.T, -1.0, 1.0) if unit_v.shape[1] > 0 else np.zeros((n, n))
    cos_mat = np.where(np.outer(valid_v, valid_v), np.maximum(0.0, cos_mat), 0.0)

    jsd_mat = _jsd_matrix_from_props(props)

    prop_valid = (props.sum(axis=1) > 0.0) if props.shape[1] > 0 else np.zeros(n, dtype=bool)
    if props.shape[1] > 0:
        sqrt_p = np.sqrt(np.maximum(0.0, props))
        bha_mat = np.clip(sqrt_p @ sqrt_p.T, 0.0, 1.0)
        bha_mat = np.where(np.outer(prop_valid, prop_valid), bha_mat, 0.0)
    else:
        bha_mat = np.zeros((n, n), dtype=float)

    scores: list[PairwiseScore] = []
    forums = table.forums
    for i in range(n):
        fa = forums[i]
        for j in range(i + 1, n):
            scores.append(
                PairwiseScore(
                    a=fa,
                    b=forums[j],
                    cosine=float(cos_mat[i, j]),
                    jsd_similarity=max(0.0, 1.0 - float(jsd_mat[i, j])),
                    bhattacharyya=float(bha_mat[i, j]),
                )
            )
    scores.sort(key=lambda s: (s.cosine + s.jsd_similarity) / 2.0, reverse=True)
    return scores


def affinity_matrix(table: CompositionTable, *, weight: str = "tfidf") -> np.ndarray:
    """Symmetric cosine-affinity matrix (diagonal = 1, vectorized)."""
    vectors = _weighted_vectors(table, weight)
    n = len(table.forums)
    if n == 0:
        return np.zeros((0, 0), dtype=float)
    unit_v, valid_v = _row_unit_l2(vectors)
    if unit_v.shape[1] == 0:
        return np.eye(n, dtype=float)
    mat = np.clip(unit_v @ unit_v.T, 0.0, 1.0)
    mat = np.where(np.outer(valid_v, valid_v), mat, 0.0)
    np.fill_diagonal(mat, 1.0)
    return mat


def distance_matrix(table: CompositionTable, *, metric: str = "hellinger") -> np.ndarray:
    """Symmetric distance matrix between forums (vectorized)."""
    props = table.proportions()
    n = len(table.forums)
    if metric not in {"hellinger", "jsd", "aitchison", "cosine"}:
        raise ValueError(f"unsupported distance metric: {metric!r}")
    if n <= 1:
        return np.zeros((n, n), dtype=float)
    if metric == "hellinger":
        if props.shape[1] == 0:
            dist = np.ones((n, n), dtype=float)
            np.fill_diagonal(dist, 0.0)
            return dist
        valid = props.sum(axis=1) > 0.0
        sqrt_p = np.sqrt(np.maximum(0.0, props))
        dots = sqrt_p @ sqrt_p.T
        dist = np.sqrt(np.clip(1.0 - dots, 0.0, 1.0))
        dist = np.where(np.outer(valid, valid), dist, 1.0)
        np.fill_diagonal(dist, 0.0)
        return dist
    if metric == "jsd":
        dist = np.sqrt(np.maximum(0.0, _jsd_matrix_from_props(props)))
        np.fill_diagonal(dist, 0.0)
        return dist
    if metric == "cosine":
        unit_p, valid_p = _row_unit_l2(props)
        if unit_p.shape[1] == 0:
            dist = np.ones((n, n), dtype=float)
            np.fill_diagonal(dist, 0.0)
            return dist
        cos = np.clip(unit_p @ unit_p.T, 0.0, 1.0)
        cos = np.where(np.outer(valid_p, valid_p), cos, 0.0)
        dist = 1.0 - cos
        np.fill_diagonal(dist, 0.0)
        return dist
    # aitchison: compute CLR ONCE for all rows instead of O(N^2) times!
    counts = np.asarray(table.counts, dtype=float)
    sums = counts.sum(axis=1) if counts.shape[1] > 0 else np.zeros(n, dtype=float)
    empty = sums <= 0.0
    if counts.shape[1] == 0:
        dist = np.ones((n, n), dtype=float)
        np.fill_diagonal(dist, 0.0)
        return _fill_empty_aitchison(dist, empty, 0) if empty.any() else dist
    clr = _clr_rows(counts)
    diff = clr[:, None, :] - clr[None, :, :]
    dist = np.linalg.norm(diff, axis=2)
    np.fill_diagonal(dist, 0.0)
    if empty.any():
        dist = _fill_empty_aitchison(dist, empty, counts.shape[1])
    return dist


def _aitchison(p: np.ndarray, q: np.ndarray, delta: float = 1e-5) -> float:
    p = np.asarray(p, dtype=float)
    q = np.asarray(q, dtype=float)
    if p.size == 0 or q.size == 0 or p.sum() <= 0 or q.sum() <= 0:
        return 1.0  # an empty composition has no finite CLR position
    cp = _clr_rows(p[None, :], delta=delta)[0]
    cq = _clr_rows(q[None, :], delta=delta)[0]
    return float(np.linalg.norm(cp - cq))


# 总惯量低于该阈值时视为数值零（SVD 舍入噪声在 1e-32 量级）。
_ZERO_INERTIA_TOL = 1e-12


def _aitchison_ceiling(dim: int, delta: float = 1e-5) -> float:
    """加性替换下 Aitchison 距离的解析上界（两个成分完全不重叠时取到）。"""
    del dim  # 保留入参以兼容调用方：上界与维度无关
    return math.sqrt(2.0) * math.log(1.0 / delta)


def _fill_empty_aitchison(dist: np.ndarray, empty: np.ndarray, dim: int) -> np.ndarray:
    """零和行（空贴吧）不参与真实测距，取当前矩阵内最大有效距离。"""
    filled = dist.copy()
    valid = ~empty
    ceiling = 0.0
    if int(valid.sum()) >= 2:
        sub = filled[np.ix_(valid, valid)]
        mask = ~np.eye(sub.shape[0], dtype=bool)
        ceiling = float(sub[mask].max())
    if not math.isfinite(ceiling) or ceiling <= 0.0:
        ceiling = _aitchison_ceiling(dim)
    for i in np.flatnonzero(empty):
        for j in range(filled.shape[0]):
            if i == j:
                continue
            filled[i, j] = filled[j, i] = ceiling
    return filled


# --------------------------------------------------------------------------- #
# Dimensional reduction & center detection
# --------------------------------------------------------------------------- #
@dataclass(slots=True)
class Embedding:
    coordinates: dict[str, list[float]]
    explained: list[float]

    def to_dict(self) -> dict[str, Any]:
        return {"coordinates": self.coordinates, "explained": self.explained}


def correspondence_analysis(
    table: CompositionTable,
    *,
    dims: int = 2,
    equal_row_weight: bool = True,
) -> Embedding:
    """Correspondence analysis of the forum x context table.

    Returns row (forum) principal coordinates plus the share of inertia each
    axis explains. When ``equal_row_weight=True`` (default), each active forum
    is row-normalized before SVD so sample-size disparities do not pull the
    origin toward the largest forum.
    """
    dims = max(0, int(dims))
    raw = np.asarray(table.counts, dtype=float)
    if raw.size == 0 or len(table.forums) < 2:
        return Embedding({f: [0.0] * dims for f in table.forums}, [0.0] * dims)

    if equal_row_weight:
        n = table.proportions()
    else:
        n = raw.copy()
        ca_scale = float(np.max(np.abs(n)))
        if ca_scale > 0:
            n = n / ca_scale

    total = float(n.sum())
    if total <= 0 or len(table.forums) < 2:
        return Embedding({f: [0.0] * dims for f in table.forums}, [0.0] * dims)

    p = n / total
    r = p.sum(axis=1)
    c = p.sum(axis=0)
    active_rows = np.flatnonzero(r > 0)
    active_cols = np.flatnonzero(c > 0)
    if len(active_rows) < 2 or len(active_cols) < 2:
        return Embedding({f: [0.0] * dims for f in table.forums}, [0.0] * dims)

    p_active = p[np.ix_(active_rows, active_cols)]
    r_active = p_active.sum(axis=1)
    c_active = p_active.sum(axis=0)
    expected = np.outer(r_active, c_active)
    standardized = (p_active - expected) / np.sqrt(expected)
    u, s, _ = np.linalg.svd(standardized, full_matrices=False)

    inertia = s**2
    total_inertia = float(inertia.sum())
    k = min(dims, len(s))
    if total_inertia <= _ZERO_INERTIA_TOL:
        return Embedding({f: [0.0] * dims for f in table.forums}, [0.0] * dims)
    coords = (u[:, :k] * s[:k]) / np.sqrt(r_active)[:, None]
    explained = (inertia[:k] / total_inertia).tolist() + [0.0] * (dims - k)

    coordinates: dict[str, list[float]] = {}
    active_map = {int(src): int(dst) for dst, src in enumerate(active_rows)}
    for i, forum in enumerate(table.forums):
        if i not in active_map:
            coordinates[forum] = [0.0] * dims
            continue
        row = coords[active_map[i]].tolist() + [0.0] * (dims - k)
        coordinates[forum] = [round(v, 5) for v in row]
    return Embedding(coordinates, [round(v, 4) for v in explained])


def classical_mds(distance: np.ndarray, labels: Sequence[str], *, dims: int = 2) -> Embedding:
    """Classical multidimensional scaling from a distance matrix."""
    dims = max(0, int(dims))
    d = np.asarray(distance, dtype=float)
    n = d.shape[0]
    if n < 2:
        return Embedding({label: [0.0] * dims for label in labels}, [0.0] * dims)
    j = np.eye(n) - np.ones((n, n)) / n
    b = -0.5 * j @ (d**2) @ j
    eigvals, eigvecs = np.linalg.eigh(b)
    order = np.argsort(eigvals)[::-1]
    eigvals = eigvals[order]
    eigvecs = eigvecs[:, order]
    k = min(dims, n)
    positive = np.clip(eigvals[:k], 0.0, None)
    coords = eigvecs[:, :k] * np.sqrt(positive)
    total = float(np.clip(eigvals, 0.0, None).sum())
    if total <= _ZERO_INERTIA_TOL:
        return Embedding({label: [0.0] * dims for label in labels}, [0.0] * dims)
    explained = (positive / total).tolist() + [0.0] * (dims - k)
    coordinates = {
        label: [round(v, 5) for v in coords[i].tolist() + [0.0] * (dims - k)]
        for i, label in enumerate(labels)
    }
    return Embedding(coordinates, [round(v, 4) for v in explained])


def geometric_center(
    coordinates: dict[str, Sequence[float]], valid_forums: set[str] | None = None
) -> str:
    """Return the forum nearest the centroid of the 2-D embedding."""
    names = [name for name in coordinates if valid_forums is None or name in valid_forums]
    if not names:
        return ""
    dims = len(coordinates[names[0]])
    if dims == 0:
        return names[0]
    centroid = [
        sum(float(coordinates[name][d]) for name in names) / len(names) for d in range(dims)
    ]
    return min(
        names,
        key=lambda name: sum(
            (float(coordinates[name][d]) - centroid[d]) ** 2 for d in range(dims)
        ),
    )


def medoid_center(
    distance: np.ndarray,
    labels: Sequence[str],
    valid_forums: set[str] | None = None,
) -> tuple[str, float]:
    """Return the full-space medoid forum and its stability margin.

    The medoid minimizes mean distance to all other valid forums in the full
    distance space (avoiding 2-D projection instability). ``margin`` is the
    gap between the runner-up's mean distance and the winner's mean distance.
    """
    valid_idx = [
        i for i, name in enumerate(labels)
        if valid_forums is None or name in valid_forums
    ]
    if not valid_idx:
        return "", 0.0
    if len(valid_idx) == 1:
        return labels[valid_idx[0]], 0.0

    d = np.asarray(distance, dtype=float)
    scored: list[tuple[float, int]] = []
    denom = float(len(valid_idx) - 1)
    for i in valid_idx:
        mean_d = sum(float(d[i, j]) for j in valid_idx if j != i) / denom
        scored.append((mean_d, i))
    scored.sort(key=lambda pair: (pair[0], labels[pair[1]]))
    best_d, best_i = scored[0]
    second_d = scored[1][0]
    margin = max(0.0, second_d - best_d)
    return labels[best_i], round(margin, 5)


# --------------------------------------------------------------------------- #
# Family structure: communities + centrality + internal mutual-follow relations
# --------------------------------------------------------------------------- #
def detect_communities(affinity: np.ndarray, *, threshold: float = 0.25, iterations: int = 30) -> list[int]:
    """Deterministic label propagation on the thresholded affinity graph."""
    n = affinity.shape[0]
    labels = list(range(n))
    weights = np.where(affinity >= threshold, affinity, 0.0)
    np.fill_diagonal(weights, 0.0)
    neighbors = [[j for j in range(n) if weights[i, j] > 0] for i in range(n)]

    for _ in range(iterations):
        changed = False
        for i in range(n):
            if not neighbors[i]:
                continue
            tally: Counter[int] = Counter()
            for j in neighbors[i]:
                tally[labels[j]] += weights[i, j]
            best = max(tally.items(), key=lambda kv: (kv[1], -kv[0]))[0]
            if best != labels[i]:
                labels[i] = best
                changed = True
        if not changed:
            break

    remap: dict[int, int] = {}
    compact: list[int] = []
    for label in labels:
        remap.setdefault(label, len(remap))
        compact.append(remap[label])
    return compact


@dataclass(slots=True)
class CentralityRow:
    forum: str
    weighted_degree: float
    eigenvector: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "forum": self.forum,
            "weighted_degree": round(self.weighted_degree, 4),
            "eigenvector": round(self.eigenvector, 5),
        }


def centrality(affinity: np.ndarray, labels: Sequence[str]) -> list[CentralityRow]:
    """Weighted-degree and eigenvector centrality over the affinity graph."""
    n = affinity.shape[0]
    if n == 0:
        return []
    weights = np.array(affinity, dtype=float)
    np.fill_diagonal(weights, 0.0)
    degree = weights.sum(axis=1)
    dmax = float(degree.max()) if n else 0.0
    degree_norm = degree / dmax if dmax > 0 else np.zeros(n)

    if dmax <= 0.0:
        return [CentralityRow(forum=labels[i], weighted_degree=0.0, eigenvector=0.0) for i in range(n)]

    try:
        eigvals, eigvecs = np.linalg.eigh(weights)
        top = float(eigvals[-1])
        mask = eigvals >= top - 1e-9 * max(1.0, abs(top))
        if int(mask.sum()) > 1:
            vec = np.linalg.norm(np.abs(eigvecs[:, mask]), axis=1)
        else:
            vec = np.abs(eigvecs[:, -1])
    except np.linalg.LinAlgError:  # pragma: no cover - defensive
        vec = degree.astype(float)
    vmax = float(vec.max()) if vec.size else 0.0
    vec_norm = vec / vmax if vmax > 0 else np.zeros(n)

    rows = [
        CentralityRow(
            forum=labels[i],
            weighted_degree=float(degree_norm[i]),
            eigenvector=float(vec_norm[i]),
        )
        for i in range(n)
    ]
    rows.sort(key=lambda r: (r.eigenvector, r.weighted_degree), reverse=True)
    return rows


@dataclass(slots=True)
class InternalRelationRow:
    """Directed & symmetric internal follow structure between two circle forums."""

    a: str
    b: str
    a_to_b: float
    b_to_a: float
    mutual: float
    asymmetry: float
    external_similarity: float
    rivalry_score: float
    relation: str  # "rivalry" | "dependency" | "ally" | "neutral"

    def to_dict(self) -> dict[str, Any]:
        return {
            "a": self.a,
            "b": self.b,
            "a_to_b": round(self.a_to_b, 4),
            "b_to_a": round(self.b_to_a, 4),
            "mutual": round(self.mutual, 4),
            "asymmetry": round(self.asymmetry, 4),
            "external_similarity": round(self.external_similarity, 4),
            "rivalry_score": round(self.rivalry_score, 4),
            "relation": self.relation,
        }


def build_internal_follow_matrix(
    axis_table: CompositionTable,
) -> tuple[list[list[float | None]], dict[str, float], str, dict[str, float]]:
    """Extract N x N directed internal follow rates from ``axis_table``.

    Returns ``(matrix, cohesion_scores, cohesion_hub, internal_connectivity)``:
    * ``matrix[i][j]`` = fraction of valid members in forum ``i`` following ``j``
      (``None`` on the diagonal ``i == j``).
    * ``cohesion_scores[j]`` = mean inward follow rate from all other forums.
    * ``cohesion_hub`` = forum with highest inward cohesion (``""`` if all 0).
    * ``internal_connectivity[i]`` = max average bidirectional follow rate of
      forum ``i`` with any other circle member (used for outsider detection).
    """
    forums = axis_table.forums
    n = len(forums)
    index = {name: j for j, name in enumerate(axis_table.contexts)}
    valid = np.asarray(axis_table.valid_members, dtype=float)

    matrix: list[list[float | None]] = []
    numeric = np.zeros((n, n), dtype=float)
    for i, src in enumerate(forums):
        denom = float(valid[i]) if i < len(valid) else 0.0
        row: list[float | None] = []
        for j, dst in enumerate(forums):
            if i == j:
                row.append(None)
                continue
            val = (
                float(axis_table.counts[i, index[dst]] / denom)
                if dst in index and denom > 0.0
                else 0.0
            )
            val = max(0.0, min(1.0, val))
            numeric[i, j] = val
            row.append(round(val, 5))
        matrix.append(row)

    cohesion_scores: dict[str, float] = {}
    if n >= 2:
        for j, dst in enumerate(forums):
            inward = sum(float(numeric[i, j]) for i in range(n) if i != j) / float(n - 1)
            cohesion_scores[dst] = round(inward, 5)
    else:
        for dst in forums:
            cohesion_scores[dst] = 0.0

    best_hub = ""
    if cohesion_scores:
        top_forum, top_val = max(cohesion_scores.items(), key=lambda kv: (kv[1], kv[0]))
        if top_val > 0.0:
            best_hub = top_forum

    internal_connectivity: dict[str, float] = {}
    for i, src in enumerate(forums):
        if n < 2:
            internal_connectivity[src] = 0.0
            continue
        best_conn = max(
            0.5 * (float(numeric[i, j]) + float(numeric[j, i]))
            for j in range(n)
            if j != i
        )
        internal_connectivity[src] = round(best_conn, 5)

    return matrix, cohesion_scores, best_hub, internal_connectivity


def analyze_internal_relations(
    forums: Sequence[str],
    internal_matrix: Sequence[Sequence[float | None]],
    pairwise: Sequence[PairwiseScore],
) -> list[InternalRelationRow]:
    """Detect internal rivalry, one-way dependency, and alliances across pairs."""
    n = len(forums)
    ext_map: dict[tuple[str, str], float] = {}
    for p in pairwise:
        sim = 0.5 * (p.cosine + p.jsd_similarity)
        ext_map[(p.a, p.b)] = sim
        ext_map[(p.b, p.a)] = sim

    def _m(i: int, j: int) -> float:
        val = internal_matrix[i][j]
        return 0.0 if val is None else float(val)

    rows: list[InternalRelationRow] = []
    for i in range(n):
        for j in range(i + 1, n):
            a, b = forums[i], forums[j]
            a2b = _m(i, j)
            b2a = _m(j, i)
            mutual = math.sqrt(max(0.0, a2b * b2a))
            asym = abs(a2b - b2a)
            ext_sim = ext_map.get((a, b), 0.0)
            shared_hub_pull = 0.0
            for h in range(n):
                if h == i or h == j:
                    continue
                shared_hub_pull = max(shared_hub_pull, min(_m(i, h), _m(j, h)))
            expected = max(ext_sim, shared_hub_pull)
            rivalry_score = max(0.0, expected * (1.0 - min(1.0, mutual / 0.15)))

            if expected >= 0.35 and mutual <= 0.05:
                relation = "rivalry"
            elif asym >= 0.20 and max(a2b, b2a) >= 0.25:
                relation = "dependency"
            elif mutual >= 0.15:
                relation = "ally"
            else:
                relation = "neutral"

            rows.append(
                InternalRelationRow(
                    a=a,
                    b=b,
                    a_to_b=a2b,
                    b_to_a=b2a,
                    mutual=mutual,
                    asymmetry=asym,
                    external_similarity=ext_sim,
                    rivalry_score=rivalry_score,
                    relation=relation,
                )
            )
    rows.sort(key=lambda r: (r.rivalry_score, r.mutual), reverse=True)
    return rows


# --------------------------------------------------------------------------- #
# Axis projection, self-axis stance & centrifugality
# --------------------------------------------------------------------------- #
def _compute_self_qualification_rates(
    samples_by_forum: dict[str, Sequence[ForumMemberSample]],
    level_to_valid: int,
) -> dict[str, float]:
    """Fraction of non-hidden members in each forum meeting ``level_to_valid``.

    Used on the self-axis diagonal (``forum == axis``) when a forum is chosen
    as an axis: reflects how committed/qualified the forum's own members are
    without modifying ``axis_table.valid_members`` or any off-diagonal rates.
    """
    rates: dict[str, float] = {}
    for forum, samples in samples_by_forum.items():
        total_w = 0.0
        qual_w = 0.0
        any_level_recorded = False
        for sample in samples:
            if getattr(sample, "privacy_hidden", False):
                continue
            raw_w = getattr(sample, "weight", 1.0)
            w = 1.0 if raw_w is None else float(raw_w)
            if not math.isfinite(w) or w <= 0:
                continue
            total_w += w
            lvl = int(getattr(sample, "target_forum_level", 0) or 0)
            if lvl > 0:
                any_level_recorded = True
            if lvl >= level_to_valid:
                qual_w += w
        if total_w <= 0.0:
            rates[forum] = 0.0
        elif not any_level_recorded:
            rates[forum] = 1.0
        else:
            rates[forum] = round(max(0.0, min(1.0, qual_w / total_w)), 5)
    return rates


def axis_projection(
    table: CompositionTable,
    axes: Sequence[str],
    *,
    self_rates: dict[str, float] | None = None,
) -> dict[str, list[float]]:
    """Project each forum onto user-chosen axes using member coverage.

    Denominator is ``valid_members`` (not the truncated follow-share), so an axis
    followed by every valid member reads 1.0 even after column filtering.
    When ``self_rates`` is supplied and a forum is projected onto itself
    (``ax == forum``) with a zero self-follow count, its self-qualification rate
    is used as the anchor so opposing forums do not collapse to the origin,
    without altering any off-diagonal value.
    """
    index = {name: j for j, name in enumerate(table.contexts)}
    valid = np.asarray(table.valid_members, dtype=float)
    coords: dict[str, list[float]] = {}
    for i, forum in enumerate(table.forums):
        denom = float(valid[i]) if i < len(valid) else 0.0
        row: list[float] = []
        for ax in axes:
            val = (
                float(table.counts[i, index[ax]] / denom)
                if ax in index and denom > 0.0
                else 0.0
            )
            if ax == forum and val <= 0.0 and self_rates is not None:
                val = float(self_rates.get(forum, 0.0))
            row.append(round(max(0.0, min(1.0, val)), 5))
        coords[forum] = row
    return coords


def compute_axis_polarity(
    axes: Sequence[str],
    axis_coordinates: dict[str, list[float]],
) -> dict[str, dict[str, Any]]:
    """When exactly 2 axes are chosen, compute net stance polarity & participation."""
    if len(axes) != 2:
        return {}
    ax0, ax1 = axes[0], axes[1]
    result: dict[str, dict[str, Any]] = {}
    for forum, vals in axis_coordinates.items():
        x = float(vals[0]) if len(vals) > 0 else 0.0
        y = float(vals[1]) if len(vals) > 1 else 0.0
        participation = x + y
        if participation <= 1e-6:
            polarity = 0.0
            stance = "uninvolved"
        else:
            polarity = (x - y) / participation
            if participation < 0.05:
                stance = "uninvolved"
            elif polarity > 0.2:
                stance = f"lean:{ax0}"
            elif polarity < -0.2:
                stance = f"lean:{ax1}"
            else:
                stance = "balanced"
        result[forum] = {
            "polarity": round(polarity, 4),
            "participation": round(participation, 4),
            "stance": stance,
        }
    return result


@dataclass(slots=True)
class CentrifugalityRow:
    forum: str
    distance: float
    score: float
    is_outlier: bool
    belongingness: float = 1.0
    valid_members: float = 0.0
    sampling_noise_floor: float = 0.0
    low_sample_warning: bool = False
    status: str = "core"  # "core" | "peripheral" | "outsider"

    def to_dict(self) -> dict[str, Any]:
        return {
            "forum": self.forum,
            "distance_to_centroid": round(self.distance, 5),
            "score": round(self.score, 3),
            "is_outlier": self.is_outlier,
            "belongingness": round(self.belongingness, 4),
            "valid_members": round(self.valid_members, 2),
            "sampling_noise_floor": round(self.sampling_noise_floor, 5),
            "low_sample_warning": self.low_sample_warning,
            "status": self.status,
        }


def _clr_rows(values: np.ndarray, delta: float = 1e-5) -> np.ndarray:
    arr = np.asarray(values, dtype=float)
    if arr.ndim == 1:
        arr = arr[None, :]
    if arr.size == 0 or arr.shape[-1] == 0:
        return arr
    scale = np.max(np.abs(arr), axis=1, keepdims=True)
    scale = np.where(scale > 0, scale, 1.0)
    scaled = arr / scale
    sums = scaled.sum(axis=1, keepdims=True)
    safe = np.divide(scaled, sums, out=np.zeros_like(arr), where=sums > 0)
    safe = np.where(safe <= 0, delta, safe)
    safe = safe / safe.sum(axis=1, keepdims=True)
    logv = np.log(safe)
    centered = logv - logv.mean(axis=1, keepdims=True)
    centered[sums.ravel() <= 0] = 0.0
    return centered


def centrifugality(
    table: CompositionTable,
    *,
    metric: str = "hellinger",
    k: float = 3.0,
    internal_connectivity: dict[str, float] | None = None,
) -> tuple[list[CentrifugalityRow], float]:
    """Distance of each forum from the leave-one-out group centroid.

    Uses a Leave-One-Out (LOO) centroid when ``n_active >= 3`` so an outsider
    cannot pull the centroid toward itself in small circles. Reports both
    relative robust z-score ``(d - median) / (1.4826 * MAD)`` and absolute
    ``belongingness`` in ``[0, 1]``, plus small-sample noise awareness.
    """
    n = len(table.forums)
    if n == 0:
        return [], 0.0
    k_f = float(k)
    if not math.isfinite(k_f) or k_f < 0:
        raise ValueError("centrifugality_k 必须是非负有限数值")
    k_f = min(k_f, 1e6)
    allowed = {"hellinger", "jsd", "aitchison", "cosine"}
    if metric not in allowed:
        raise ValueError(f"unsupported distance metric: {metric!r}")
    active = np.asarray(table.counts.sum(axis=1) > 0)
    if not active.any() or table.counts.shape[1] == 0:
        return [], 0.0

    props = table.proportions()[active]
    m = len(props)
    use_loo = m >= 3
    dists = np.zeros(n, dtype=float)

    if metric == "hellinger":
        x = np.sqrt(props)
        total_x = x.sum(axis=0)
        d_active = np.zeros(m, dtype=float)
        for idx in range(m):
            centroid = (total_x - x[idx]) / (m - 1) if use_loo else total_x / m
            d_active[idx] = float(np.linalg.norm(x[idx] - centroid) / math.sqrt(2.0))
    elif metric == "jsd":
        total_p = props.sum(axis=0)
        d_active = np.zeros(m, dtype=float)
        for idx in range(m):
            centroid = (total_p - props[idx]) / (m - 1) if use_loo else total_p / m
            d_active[idx] = math.sqrt(_jsd(props[idx], centroid))
    elif metric == "cosine":
        total_p = props.sum(axis=0)
        d_active = np.zeros(m, dtype=float)
        for idx in range(m):
            centroid = (total_p - props[idx]) / (m - 1) if use_loo else total_p / m
            d_active[idx] = 1.0 - max(0.0, _cosine(props[idx], centroid))
    else:  # aitchison
        x = _clr_rows(table.counts[active])
        total_x = x.sum(axis=0)
        d_active = np.zeros(m, dtype=float)
        for idx in range(m):
            centroid = (total_x - x[idx]) / (m - 1) if use_loo else total_x / m
            d_active[idx] = float(np.linalg.norm(x[idx] - centroid))
    dists[active] = d_active

    active_dists = dists[active]
    median = float(np.median(active_dists))
    mad = float(np.median(np.abs(active_dists - median)))
    scale = 1.4826 * mad
    if scale <= 1e-12:
        std = float(np.std(active_dists))
        scale = std if std > 1e-12 else 1.0
    scores = (dists - median) / scale
    threshold = median + k_f * scale

    k_eff = max(1, int((table.counts.sum(axis=0) > 0).sum()))
    rows: list[CentrifugalityRow] = []
    for i in range(n):
        if not active[i]:
            continue
        forum = table.forums[i]
        d_val = float(dists[i])
        s_val = float(scores[i])
        n_valid = float(table.valid_members[i]) if i < len(table.valid_members) else 0.0
        noise_floor = (
            min(0.5, math.sqrt(max(0, k_eff - 1) / (4.0 * n_valid)))
            if metric == "hellinger" and n_valid > 0.0
            else 0.0
        )
        low_sample = bool(n_valid < 100.0)
        if metric == "aitchison":
            ext_belonging = 1.0 / (1.0 + max(0.0, d_val))
        else:
            ext_belonging = max(0.0, min(1.0, 1.0 - d_val))
        int_conn = (
            float(internal_connectivity.get(forum, 0.0))
            if internal_connectivity is not None
            else 0.0
        )
        # Blend external cohesion with internal connectivity when available.
        belongingness = (
            min(1.0, 0.75 * ext_belonging + 0.25 * min(1.0, int_conn / 0.25))
            if internal_connectivity is not None and any(v > 0 for v in internal_connectivity.values())
            else ext_belonging
        )
        stat_outlier = bool(d_val > threshold)
        abs_outsider = bool(
            metric != "aitchison" and ext_belonging < 0.35 and int_conn < 0.05
        )
        has_strong_internal_tie = bool(
            internal_connectivity is not None and int_conn >= 0.20
        )
        is_outlier = (not has_strong_internal_tie) and (
            stat_outlier or (abs_outsider and s_val > 0.5)
        )
        if is_outlier:
            status = "outsider"
        elif stat_outlier or ext_belonging < 0.55 or s_val > 1.5:
            status = "peripheral"
        else:
            status = "core"
        rows.append(
            CentrifugalityRow(
                forum=forum,
                distance=d_val,
                score=s_val,
                is_outlier=is_outlier,
                belongingness=belongingness,
                valid_members=n_valid,
                sampling_noise_floor=noise_floor,
                low_sample_warning=low_sample,
                status=status,
            )
        )
    rows.sort(key=lambda r: r.distance, reverse=True)
    return rows, float(threshold)


# --------------------------------------------------------------------------- #
# Aggregate report
# --------------------------------------------------------------------------- #
@dataclass(slots=True)
class AffinityReport:
    forums: list[str]
    pairwise: list[PairwiseScore]
    distances: dict[str, list[list[float]]]
    distance_metric: str
    embedding: Embedding
    embedding_method: str
    clusters: dict[str, int]
    centrality: list[CentralityRow]
    center: str
    center_method: str = "medoid"
    center_margin: float = 0.0
    cohesion_hub: str = ""
    cohesion_scores: dict[str, float] = field(default_factory=dict)
    distance_to_center: dict[str, float] = field(default_factory=dict)
    axes: list[str] = field(default_factory=list)
    axis_coordinates: dict[str, list[float]] = field(default_factory=dict)
    center_axis: list[float] = field(default_factory=list)
    axis_delta_from_center: dict[str, list[float]] = field(default_factory=dict)
    axis_polarity: dict[str, dict[str, Any]] = field(default_factory=dict)
    internal_follow_matrix: list[list[float | None]] = field(default_factory=list)
    internal_relations: list[InternalRelationRow] = field(default_factory=list)
    centrifugality: list[CentrifugalityRow] = field(default_factory=list)
    centrifugality_threshold: float = 0.0
    selected_dimensions: int = 0
    excluded_stopwords: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "forums": self.forums,
            "pairwise_affinity": [p.to_dict() for p in self.pairwise],
            "distance_metric": self.distance_metric,
            "distance_matrices": self.distances,
            "embedding": {"method": self.embedding_method, **self.embedding.to_dict()},
            "clusters": self.clusters,
            "centrality": [c.to_dict() for c in self.centrality],
            "center": self.center,
            "center_method": self.center_method,
            "center_margin": round(self.center_margin, 5),
            "cohesion_hub": self.cohesion_hub,
            "cohesion_scores": self.cohesion_scores,
            "distance_to_center": self.distance_to_center,
            "axes": self.axes,
            "axis_coordinates": self.axis_coordinates,
            "center_axis": self.center_axis,
            "axis_delta_from_center": self.axis_delta_from_center,
            "axis_polarity": self.axis_polarity,
            "internal_follow_matrix": self.internal_follow_matrix,
            "internal_relations": [r.to_dict() for r in self.internal_relations],
            "centrifugality": [c.to_dict() for c in self.centrifugality],
            "centrifugality_threshold": round(self.centrifugality_threshold, 5),
            "selected_dimensions": self.selected_dimensions,
            "excluded_stopwords": self.excluded_stopwords,
        }


def analyze_affinity(
    samples_by_forum: dict[str, Sequence[ForumMemberSample]],
    *,
    level_to_valid: int = 1,
    weight: str = "tfidf",
    distance_metric: str = "hellinger",
    embedding_method: str = "mds",
    cluster_threshold: float = 0.25,
    center_forum: str | None = None,
    axes: Sequence[str] | None = None,
    top_k_components: int | None = None,
    min_component_share: float = 0.02,
    min_component_count: int = 0,
    centrifugality_k: float = 3.0,
    exclude_stopwords: bool = True,
    extra_stopwords: Sequence[str] | None = None,
    max_samples_per_forum: int = 0,
) -> AffinityReport:
    """Full affinity + distance + family-structure + internal-relations + axis + centrifugality analysis."""
    if embedding_method not in {"ca", "mds"}:
        raise ValueError(f"unsupported embedding method: {embedding_method!r}")
    # 每吧均匀抽样到上限，成分表按比例归一化与样本绝对量无关；
    # 1000 样本的分布估计误差约 ±3%，重心与离心度判定已足够稳定。
    samples_by_forum = subsample_forums(samples_by_forum, max_samples_per_forum)
    requested_axes = list(axes) if axes else []
    forums_list = list(samples_by_forum.keys())
    targets = set(forums_list)
    raw_stopwords: set[str] = set()
    if exclude_stopwords:
        raw_stopwords |= set(DEFAULT_STOPWORD_FORUMS)
    if extra_stopwords:
        raw_stopwords |= {str(x).strip() for x in extra_stopwords if str(x).strip()}
    # Exempt target forums and explicitly requested axes from stopword removal.
    effective_stopwords = raw_stopwords - targets - set(requested_axes)
    ext_exclude = targets | effective_stopwords

    # Single fused pass computes external table, axis table, hit_stopwords, and self_rates together!
    hit_stopwords: set[str] = set()
    ext_counters: dict[str, dict[str, float]] = {}
    ext_valid_members: list[float] = []
    axis_counters: dict[str, dict[str, float]] = {}
    axis_valid_members: list[float] = []
    self_rates: dict[str, float] = {}

    for forum in forums_list:
        ext_c: dict[str, float] = {}
        axis_c: dict[str, float] = {}
        ext_vw = 0.0
        axis_vw = 0.0
        self_total_w = 0.0
        self_qual_w = 0.0
        any_level_recorded = False

        for sample in samples_by_forum[forum]:
            if getattr(sample, "privacy_hidden", False):
                continue
            raw_w = getattr(sample, "weight", 1.0)
            s_weight = 1.0 if raw_w is None else float(raw_w)
            if not math.isfinite(s_weight) or s_weight <= 0:
                continue
            self_total_w += s_weight
            lvl = int(getattr(sample, "target_forum_level", 0) or 0)
            if lvl > 0:
                any_level_recorded = True
            if lvl >= level_to_valid:
                self_qual_w += s_weight

            seen_axis: set[str] = set()
            seen_ext: set[str] = set()
            for ff in sample.followed_forums:
                if ff.level < level_to_valid:
                    continue
                fname = ff.fname
                if not fname:
                    continue
                seen_axis.add(fname)
                if effective_stopwords and fname in effective_stopwords:
                    hit_stopwords.add(fname)
                if fname not in ext_exclude:
                    seen_ext.add(fname)

            if seen_axis:
                axis_vw += s_weight
                if s_weight == 1.0:
                    for fname in seen_axis:
                        axis_c[fname] = axis_c.get(fname, 0.0) + 1.0
                else:
                    for fname in seen_axis:
                        axis_c[fname] = axis_c.get(fname, 0.0) + s_weight
            if seen_ext:
                ext_vw += s_weight
                if s_weight == 1.0:
                    for fname in seen_ext:
                        ext_c[fname] = ext_c.get(fname, 0.0) + 1.0
                else:
                    for fname in seen_ext:
                        ext_c[fname] = ext_c.get(fname, 0.0) + s_weight

        ext_counters[forum] = ext_c
        ext_valid_members.append(ext_vw)
        axis_counters[forum] = axis_c
        axis_valid_members.append(axis_vw)
        if self_total_w <= 0.0:
            self_rates[forum] = 0.0
        elif not any_level_recorded:
            self_rates[forum] = 1.0
        else:
            self_rates[forum] = round(max(0.0, min(1.0, self_qual_w / self_total_w)), 5)

    return _analyze_affinity_from_tables(
        forums_list=forums_list,
        ext_counters=ext_counters,
        ext_valid_members=ext_valid_members,
        axis_counters=axis_counters,
        axis_valid_members=axis_valid_members,
        self_rates=self_rates,
        hit_stopwords=hit_stopwords,
        weight=weight,
        distance_metric=distance_metric,
        embedding_method=embedding_method,
        cluster_threshold=cluster_threshold,
        center_forum=center_forum,
        requested_axes=requested_axes,
        top_k_components=top_k_components,
        min_component_share=min_component_share,
        min_component_count=min_component_count,
        centrifugality_k=centrifugality_k,
    )


def _analyze_affinity_from_tables(
    *,
    forums_list: list[str],
    ext_counters: dict[str, dict[str, float]],
    ext_valid_members: list[float],
    axis_counters: dict[str, dict[str, float]],
    axis_valid_members: list[float],
    self_rates: dict[str, float],
    hit_stopwords: set[str],
    weight: str = "tfidf",
    distance_metric: str = "hellinger",
    embedding_method: str = "mds",
    cluster_threshold: float = 0.25,
    center_forum: str | None = None,
    requested_axes: list[str] | None = None,
    top_k_components: int | None = None,
    min_component_share: float = 0.02,
    min_component_count: int = 0,
    centrifugality_k: float = 3.0,
) -> AffinityReport:
    requested_axes = list(requested_axes or [])
    targets = set(forums_list)
    table = _build_table_from_counters(
        forums_list,
        ext_counters,
        ext_valid_members,
        min_component_share=min_component_share,
        min_component_count=min_component_count,
        protected_forums=set(requested_axes),
    )
    axis_table = _build_table_from_counters(
        forums_list,
        axis_counters,
        axis_valid_members,
        min_component_share=min_component_share,
        min_component_count=min_component_count,
        protected_forums=set(requested_axes) | targets,
    )
    if len(table.forums) < 2:
        raise ValueError("至少需要两个贴吧才能计算亲和度")

    if top_k_components is None or int(top_k_components) <= 0:
        top_k_components = auto_dimension_count(len(table.forums), len(table.contexts))
    table = filter_top_components(
        table, int(top_k_components), must_keep=requested_axes
    )

    pairwise = pairwise_affinity(table, weight=weight)
    aff = affinity_matrix(table, weight=weight)
    dist = distance_matrix(table, metric=distance_metric)

    if embedding_method == "mds":
        embedding = classical_mds(dist, table.forums, dims=2)
    else:
        embedding = correspondence_analysis(table, dims=2, equal_row_weight=True)

    community = detect_communities(aff, threshold=cluster_threshold)
    clusters = {forum: community[i] for i, forum in enumerate(table.forums)}
    cent = centrality(aff, table.forums)

    valid_forums = {
        table.forums[i]
        for i in range(len(table.forums))
        if float(table.valid_members[i]) > 0 and float(table.counts[i].sum()) > 0
    }
    auto_center, center_margin = medoid_center(dist, table.forums, valid_forums)
    if center_forum and center_forum in table.forums:
        center = center_forum
        center_method = "manual"
    else:
        center = auto_center or (cent[0].forum if cent else table.forums[0])
        center_method = "medoid"

    center_idx = table.forums.index(center)
    distance_to_center = {
        forum: round(float(dist[i, center_idx]), 5)
        for i, forum in enumerate(table.forums)
    }

    internal_matrix, cohesion_scores, cohesion_hub, internal_conn = build_internal_follow_matrix(
        axis_table
    )
    if not cohesion_hub:
        cohesion_hub = center
    internal_relations = analyze_internal_relations(table.forums, internal_matrix, pairwise)

    axis_list = requested_axes
    axis_coords = (
        axis_projection(axis_table, axis_list, self_rates=self_rates)
        if axis_list
        else {}
    )
    center_axis = axis_coords.get(center, []) if axis_list else []
    axis_delta_from_center = (
        {
            forum: [
                round(
                    (vals[j] if j < len(vals) else 0.0)
                    - (center_axis[j] if j < len(center_axis) else 0.0),
                    5,
                )
                for j in range(len(axis_list))
            ]
            for forum, vals in axis_coords.items()
        }
        if axis_list
        else {}
    )
    axis_polarity = compute_axis_polarity(axis_list, axis_coords) if axis_list else {}

    cent_rows, cent_threshold = centrifugality(
        table,
        metric=distance_metric,
        k=centrifugality_k,
        internal_connectivity=internal_conn,
    )

    distances: dict[str, list[list[float]]] = {
        distance_metric: np.round(dist, 4).tolist()
    }
    for extra in ("hellinger", "jsd"):
        if extra != distance_metric:
            distances[extra] = np.round(distance_matrix(table, metric=extra), 4).tolist()

    return AffinityReport(
        forums=table.forums,
        pairwise=pairwise,
        distances=distances,
        distance_metric=distance_metric,
        embedding=embedding,
        embedding_method=embedding_method,
        clusters=clusters,
        centrality=cent,
        center=center,
        center_method=center_method,
        center_margin=center_margin,
        cohesion_hub=cohesion_hub,
        cohesion_scores=cohesion_scores,
        distance_to_center=distance_to_center,
        axes=axis_list,
        axis_coordinates=axis_coords,
        center_axis=center_axis,
        axis_delta_from_center=axis_delta_from_center,
        axis_polarity=axis_polarity,
        internal_follow_matrix=internal_matrix,
        internal_relations=internal_relations,
        centrifugality=cent_rows,
        centrifugality_threshold=cent_threshold,
        selected_dimensions=len(table.contexts),
        excluded_stopwords=sorted(hit_stopwords),
    )


def analyze_affinity_from_snapshots(
    db: Any,
    snapshot_ids_by_forum: dict[str, str],
    *,
    level_to_valid: int = 1,
    weight: str = "tfidf",
    distance_metric: str = "hellinger",
    embedding_method: str = "mds",
    cluster_threshold: float = 0.25,
    center_forum: str | None = None,
    axes: Sequence[str] | None = None,
    top_k_components: int | None = None,
    min_component_share: float = 0.02,
    min_component_count: int = 0,
    centrifugality_k: float = 3.0,
    exclude_stopwords: bool = True,
    extra_stopwords: Sequence[str] | None = None,
    max_samples_per_forum: int = 0,
) -> AffinityReport:
    """Run full circle affinity analysis directly from SQLite snapshots in C.

    Avoids materializing tens of millions of Python FollowForumRecord objects
    into RAM when analyzing large circles (e.g. 42 forums x 12,000 members).
    Produces mathematically identical results to ``analyze_affinity``.
    """
    if embedding_method not in {"ca", "mds"}:
        raise ValueError(f"unsupported embedding method: {embedding_method!r}")
    requested_axes = list(axes) if axes else []
    forums_list = list(snapshot_ids_by_forum.keys())
    targets = set(forums_list)
    raw_stopwords: set[str] = set()
    if exclude_stopwords:
        raw_stopwords |= set(DEFAULT_STOPWORD_FORUMS)
    if extra_stopwords:
        raw_stopwords |= {str(x).strip() for x in extra_stopwords if str(x).strip()}
    effective_stopwords = raw_stopwords - targets - set(requested_axes)
    ext_exclude = targets | effective_stopwords

    ext_counters: dict[str, dict[str, float]] = {}
    ext_valid_members: list[float] = []
    axis_counters: dict[str, dict[str, float]] = {}
    axis_valid_members: list[float] = []
    self_rates: dict[str, float] = {}
    hit_stopwords: set[str] = set()

    def _agg_one(forum: str) -> tuple[str, dict[str, Any]]:
        return forum, db.aggregate_snapshot_for_affinity(
            snapshot_ids_by_forum[forum],
            level_to_valid=level_to_valid,
            ext_exclude=ext_exclude,
            stopwords=effective_stopwords,
            max_samples=max_samples_per_forum,
        )

    if len(forums_list) >= 4:
        import os
        from concurrent.futures import ThreadPoolExecutor

        workers = min(8, len(forums_list), max(2, os.cpu_count() or 4))
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="affinity-sql") as pool:
            agg_by_forum = dict(pool.map(_agg_one, forums_list))
    else:
        agg_by_forum = dict(_agg_one(f) for f in forums_list)

    for forum in forums_list:
        agg = agg_by_forum[forum]
        ext_counters[forum] = agg["ext_counts"]
        ext_valid_members.append(agg["ext_valid_weight"])
        axis_counters[forum] = agg["axis_counts"]
        axis_valid_members.append(agg["axis_valid_weight"])
        self_rates[forum] = agg["self_qual_rate"]
        hit_stopwords.update(agg["hit_stopwords"])

    return _analyze_affinity_from_tables(
        forums_list=forums_list,
        ext_counters=ext_counters,
        ext_valid_members=ext_valid_members,
        axis_counters=axis_counters,
        axis_valid_members=axis_valid_members,
        self_rates=self_rates,
        hit_stopwords=hit_stopwords,
        weight=weight,
        distance_metric=distance_metric,
        embedding_method=embedding_method,
        cluster_threshold=cluster_threshold,
        center_forum=center_forum,
        requested_axes=requested_axes,
        top_k_components=top_k_components,
        min_component_share=min_component_share,
        min_component_count=min_component_count,
        centrifugality_k=centrifugality_k,
    )
