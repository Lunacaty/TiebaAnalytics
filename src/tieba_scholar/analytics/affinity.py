"""Forum composition affinity, distance metrics and family structure analysis.

Each forum is described by the distribution of its members' *other* followed
forums ("composition"). Two forums are "close" when those distributions are
similar. This module turns a set of per-forum member samples into:

* an **affinity matrix** (cosine / JSD / Bhattacharyya) — "家族亲和度";
* a **distance matrix** (Hellinger / Aitchison / JSD distance) — "成分距离";
* **correspondence-analysis coordinates** so forums can be plotted in 2-D;
* **community labels** and **centrality** so a "中心吧 + 衍生吧" family can be
  detected automatically.
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Sequence

import numpy as np

from ..models import ForumMemberSample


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
    """Jensen-Shannon divergence in bits for two (non-negative) vectors."""
    p = np.asarray(p, dtype=float)
    q = np.asarray(q, dtype=float)
    ps, qs = _scaled_total(p), _scaled_total(q)
    if ps <= 0.0 or qs <= 0.0:
        return 1.0  # either distribution empty -> no similarity evidence
    p, q = _normalized(p), _normalized(q)
    m = 0.5 * (p + q)
    jsd = 0.0
    for pi, qi, mi in zip(p, q, m):
        if pi > eps and mi > eps:
            jsd += 0.5 * pi * math.log2(pi / mi)
        if qi > eps and mi > eps:
            jsd += 0.5 * qi * math.log2(qi / mi)
    return max(0.0, min(1.0, float(jsd)))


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
    counters: dict[str, Counter[str]] = {}
    valid_members: list[float] = []

    for forum in forums:
        counter: Counter[str] = Counter()
        valid_weight = 0.0
        for sample in samples_by_forum[forum]:
            if getattr(sample, "privacy_hidden", False):
                continue
            raw_weight = getattr(sample, "weight", 1.0)
            weight = 1.0 if raw_weight is None else float(raw_weight)
            if not math.isfinite(weight) or weight <= 0:
                continue
            qualified = [f for f in sample.followed_forums if f.level >= level_to_valid]
            usable = [
                f for f in qualified
                if f.fname
                and not (exclude_self and f.fname == forum)
                and not (exclude_forums and f.fname in exclude_forums)
            ]
            if not usable:
                continue
            valid_weight += weight
            seen: set[str] = set()
            for ff in usable:
                if ff.fname in seen:
                    continue
                seen.add(ff.fname)
                counter[ff.fname] += weight
        counters[forum] = counter
        valid_members.append(valid_weight)

    contexts = sorted({name for counter in counters.values() for name in counter})
    counts = np.zeros((len(forums), len(contexts)), dtype=float)
    index = {name: j for j, name in enumerate(contexts)}
    for i, forum in enumerate(forums):
        for name, value in counters[forum].items():
            counts[i, index[name]] = value

    if min_component_share > 0 or min_component_count > 0:
        filtered = np.zeros_like(counts)
        for i in range(len(forums)):
            threshold = max(float(min_component_count), float(min_component_share) * valid_members[i])
            for j in range(len(contexts)):
                if (
                    contexts[j] in (protected_forums or set())
                    or counts[i, j] >= threshold
                ):
                    filtered[i, j] = counts[i, j]
        keep = [j for j in range(len(contexts)) if filtered[:, j].sum() > 0]
        contexts = [contexts[j] for j in keep]
        counts = filtered[:, keep]

    return CompositionTable(
        forums=forums,
        contexts=contexts,
        counts=counts,
        valid_members=np.asarray(valid_members, dtype=float),
    )


def filter_top_components(
    table: CompositionTable,
    k: int,
    *,
    priority_forums: Sequence[str] | None = None,
    must_keep: Sequence[str] | None = None,
) -> CompositionTable:
    """Keep at most ``k`` context dimensions per analysis.

    Circle members and user-selected axes are prioritized, then the
    highest-coverage external forums, so requested views never read as zero
    merely because they fell outside the automatic dimension cap.
    """
    if k <= 0 or k >= len(table.contexts):
        return table
    overall = table.counts.sum(axis=0)
    index = {name: j for j, name in enumerate(table.contexts)}
    names = [*(must_keep or []), *(priority_forums or [])]
    priority = list(dict.fromkeys(index[name] for name in names if name in index))
    priority_set = set(priority)
    rest = sorted(
        [j for j in range(len(table.contexts)) if j not in priority_set],
        key=lambda j: (float(overall[j]), table.contexts[j]),
        reverse=True,
    )
    effective_k = max(k, len(priority))
    keep = sorted(set((priority + rest)[:effective_k]))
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


def pairwise_affinity(
    table: CompositionTable,
    *,
    weight: str = "tfidf",
) -> list[PairwiseScore]:
    """Compute pairwise affinity between every pair of forums.

    ``weight`` controls the vectors used for cosine:
    ``"tfidf"`` (recommended, down-weights ubiquitous forums), ``"proportion"``
    or ``"count"``.
    """
    vectors = _weighted_vectors(table, weight)
    props = table.proportions()

    scores: list[PairwiseScore] = []
    n = len(table.forums)
    for i in range(n):
        for j in range(i + 1, n):
            cos = _cosine(vectors[i], vectors[j])
            jsd = _jsd(props[i], props[j])
            if float(props[i].sum()) <= 0 or float(props[j].sum()) <= 0:
                bha = 0.0
            else:
                bha = max(0.0, min(1.0, float(np.sum(np.sqrt(props[i] * props[j])))))
            scores.append(
                PairwiseScore(
                    a=table.forums[i],
                    b=table.forums[j],
                    cosine=max(0.0, cos),
                    jsd_similarity=max(0.0, 1.0 - jsd),
                    bhattacharyya=bha,
                )
            )
    scores.sort(key=lambda s: (s.cosine + s.jsd_similarity) / 2.0, reverse=True)
    return scores


def affinity_matrix(table: CompositionTable, *, weight: str = "tfidf") -> np.ndarray:
    """Symmetric cosine-affinity matrix (diagonal = 1)."""
    vectors = _weighted_vectors(table, weight)
    n = len(table.forums)
    mat = np.eye(n)
    for i in range(n):
        for j in range(i + 1, n):
            value = max(0.0, _cosine(vectors[i], vectors[j]))
            mat[i, j] = mat[j, i] = value
    return mat


def distance_matrix(table: CompositionTable, *, metric: str = "hellinger") -> np.ndarray:
    """Symmetric distance matrix between forums.

    Metrics:
    * ``hellinger`` (default, true metric on probability vectors)
    * ``jsd`` (sqrt of Jensen-Shannon divergence, true metric)
    * ``aitchison`` (Euclidean distance of centred-log-ratio transforms, the
      statistically correct geometry for compositional data)
    * ``cosine`` (cosine distance; not a true metric)
    """
    props = table.proportions()
    n = len(table.forums)
    if metric not in {"hellinger", "jsd", "aitchison", "cosine"}:
        raise ValueError(f"unsupported distance metric: {metric!r}")
    dist = np.zeros((n, n))
    for i in range(n):
        for j in range(i + 1, n):
            if metric == "hellinger":
                d = _hellinger(props[i], props[j])
            elif metric == "jsd":
                d = math.sqrt(_jsd(props[i], props[j]))
            elif metric == "aitchison":
                # Aitchison geometry belongs on counts (only zero-free
                # multiplicative replacement on raw counts is meaningful; adding
                # 0.5 to already-normalised probabilities would swamp the signal).
                d = _aitchison(table.counts[i], table.counts[j])
            else:
                d = 1.0 - max(0.0, _cosine(props[i], props[j]))
            dist[i, j] = dist[j, i] = d
    if metric == "aitchison":
        sums = np.asarray(table.counts, dtype=float).sum(axis=1)
        empty = sums <= 0
        if empty.any():
            dist = _fill_empty_aitchison(dist, empty, table.counts.shape[1])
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
    """加性替换下 Aitchison 距离的解析上界（两个成分完全不重叠时取到）。

    ``_clr_rows`` 先做加性替换再归一化，两个不重叠的 one-hot 向量的真实距离
    恒为 ``sqrt(2) * ln(1/delta)``，与维度无关：原先按乘性替换写的
    ``1 - (dim-1) * delta`` 在高维系统性低估，且 ``dim >= 100001`` 时对数参数
    非正、直接抛 math domain error。上界必须为正——返回 0.0 会把空贴吧折叠到
    成分重心上（语义上等于"成分完全相同"）。
    """
    del dim  # 保留入参以兼容调用方：上界与维度无关
    return math.sqrt(2.0) * math.log(1.0 / delta)


def _fill_empty_aitchison(dist: np.ndarray, empty: np.ndarray, dim: int) -> np.ndarray:
    """零和行（空贴吧）不参与真实测距，取当前矩阵内最大有效距离。

    零和行的 CLR 为零向量，几何上等价于均匀分布，直接参与计算会得到 0 距离，
    把空贴吧放到成分重心上；这里统一抬到可观测的最大有限距离（无有效配对时
    退化为 delta 决定的解析上界），既保持有限又不与"完全均匀"混淆。
    """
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
# Dimensional reduction
# --------------------------------------------------------------------------- #
@dataclass(slots=True)
class Embedding:
    coordinates: dict[str, list[float]]
    explained: list[float]

    def to_dict(self) -> dict[str, Any]:
        return {"coordinates": self.coordinates, "explained": self.explained}


def correspondence_analysis(table: CompositionTable, *, dims: int = 2) -> Embedding:
    """Correspondence analysis of the forum x context table.

    Returns row (forum) principal coordinates plus the share of inertia each
    axis explains. Distance between two forums in this space equals their
    chi-square distance.
    """
    # Negative dims slipped through and produced u[:, :-1] slices.
    dims = max(0, int(dims))
    n = np.asarray(table.counts, dtype=float)
    # BUG-05 同源：极大有限权重下 n.sum() 上溢为 inf，p = n/total 全零，
    # CA 坐标与解释度退化为 [0, 0]。CA 只依赖比例，先按最大值缩放矩阵再求和，
    # 真值不变且绝不上溢。
    if n.size:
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
    # Drop zero rows/columns before SVD: they would otherwise inject artificial
    # residuals (r_safe/c_safe placeholders) into the inertia.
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
        # 全零残差矩阵时 SVD 仍会吐出 1e-16 级噪声，自除之后会宣称第一主轴
        # 解释了 100% 惯量；惯量实质为零时应直接返回零坐标与零解释度。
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
        # Identical compositions leave only IEEE-754 noise (~1e-17 positive
        # eigenvalues); dividing it by itself reported a bogus 100% explained.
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
    """Return the forum nearest the centroid of the embedding (the family hub).

    This matches the "center = forum closest to the centre of mass in the
    distance space" definition rather than a graph-centrality notion.
    """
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


# --------------------------------------------------------------------------- #
# Family structure: communities + hub detection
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

    # compact labels to 0..k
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
    """Weighted-degree and eigenvector centrality over the affinity graph.

    Uses a symmetric eigendecomposition (not unsupported power iteration) so
    star / bipartite graphs do not oscillate between parities.
    """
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
        # M-12: 不连通的同谱分量（最大特征值重根）会让末列特征向量只落在
        # 单个分量上，同构分量被失真为 1.0 vs 0.0；对重根特征空间内各列
        # 取模长合成，得到与分量归属无关的中心度。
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


# --------------------------------------------------------------------------- #
# Axis projection & centrifugality
# --------------------------------------------------------------------------- #
def axis_projection(table: CompositionTable, axes: Sequence[str]) -> dict[str, list[float]]:
    """Project each forum onto user-chosen axes using member coverage.

    Denominator is ``valid_members`` (not the truncated follow-share), so an axis
    followed by every valid member reads 1.0 even after column filtering.
    """
    index = {name: j for j, name in enumerate(table.contexts)}
    valid = np.asarray(table.valid_members, dtype=float)
    coords: dict[str, list[float]] = {}
    for i, forum in enumerate(table.forums):
        denom = float(valid[i]) if i < len(valid) else 0.0
        coords[forum] = [
            round(float(table.counts[i, index[ax]] / denom), 5)
            if ax in index and denom > 0 else 0.0
            for ax in axes
        ]
    return coords


@dataclass(slots=True)
class CentrifugalityRow:
    forum: str
    distance: float
    score: float
    is_outlier: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "forum": self.forum,
            "distance_to_centroid": round(self.distance, 5),
            "score": round(self.score, 3),
            "is_outlier": self.is_outlier,
        }


def _clr_rows(values: np.ndarray, delta: float = 1e-5) -> np.ndarray:
    arr = np.asarray(values, dtype=float)
    if arr.ndim == 1:
        arr = arr[None, :]
    # BUG-05: 行和在缩放域计算，比例（safe/sums）真值不变且绝不上溢。
    if arr.size == 0 or arr.shape[-1] == 0:
        return arr
    scale = np.max(np.abs(arr), axis=1, keepdims=True)
    scale = np.where(scale > 0, scale, 1.0)
    scaled = arr / scale
    sums = scaled.sum(axis=1, keepdims=True)
    safe = np.divide(scaled, sums, out=np.zeros_like(arr), where=sums > 0)
    # multiplicative replacement of structural zeros on the proportion scale,
    # so CLR is invariant to sample size / weight scale.
    safe = np.where(safe <= 0, delta, safe)
    safe = safe / safe.sum(axis=1, keepdims=True)
    logv = np.log(safe)
    centered = logv - logv.mean(axis=1, keepdims=True)
    centered[sums.ravel() <= 0] = 0.0
    return centered


def centrifugality(
    table: CompositionTable,
    *,
    metric: str = "aitchison",
    k: float = 3.0,
) -> tuple[list[CentrifugalityRow], float]:
    """Distance of each forum from the group centroid (beta dispersion / PERMDISP).

    Score is a robust z-like value ``(d - median) / (1.4826 * MAD)``; a forum is
    flagged as "leaving the circle" when its distance exceeds
    ``median + k * 1.4826 * MAD`` (k ~ 3, analogous to the common 3-sigma rule;
    Mahalanobis distance would use a chi-square quantile instead).
    """
    n = len(table.forums)
    if n == 0:
        return [], 0.0
    k_f = float(k)
    if not math.isfinite(k_f) or k_f < 0:
        raise ValueError("centrifugality_k 必须是非负有限数值")
    # 极大有限 k（如 1.7e308）会令 median + k * scale 溢出为 inf；距离有界，
    # 钳制到远超任何合理 sigma 倍数的上限即可保证阈值有限。
    k_f = min(k_f, 1e6)
    allowed = {"hellinger", "jsd", "aitchison", "cosine"}
    if metric not in allowed:
        raise ValueError(f"unsupported distance metric: {metric!r}")
    active = np.asarray(table.counts.sum(axis=1) > 0)
    if not active.any() or table.counts.shape[1] == 0:
        return [], 0.0
    props = table.proportions()[active]
    dists = np.zeros(n, dtype=float)
    if metric == "hellinger":
        x = np.sqrt(props)
        centroid = x.mean(axis=0)
        d_active = np.linalg.norm(x - centroid, axis=1) / math.sqrt(2.0)
    elif metric == "jsd":
        centroid = props.mean(axis=0)
        d_active = np.array([math.sqrt(_jsd(props[i], centroid)) for i in range(len(props))])
    elif metric == "cosine":
        centroid = props.mean(axis=0)
        d_active = np.array([1.0 - max(0.0, _cosine(props[i], centroid)) for i in range(len(props))])
    else:  # aitchison
        x = _clr_rows(table.counts[active])
        centroid = x.mean(axis=0)
        d_active = np.linalg.norm(x - centroid, axis=1)
    dists[active] = d_active

    active_dists = dists[active]
    median = float(np.median(active_dists))
    mad = float(np.median(np.abs(active_dists - median)))
    scale = 1.4826 * mad
    if scale <= 1e-12:
        # 等距分布（如对称矩阵）的 std 只有 ~1e-16 的浮点噪声，同样视为零：
        # 否则噪声被放大成虚假极端 z-score，误报离群点。
        std = float(np.std(active_dists))
        scale = std if std > 1e-12 else 1.0
    scores = (dists - median) / scale
    threshold = median + k_f * scale
    rows = [
        CentrifugalityRow(
            forum=table.forums[i],
            distance=float(dists[i]),
            score=float(scores[i]),
            is_outlier=bool(dists[i] > threshold),
        )
        for i in range(n)
        if active[i]
    ]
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
    center_method: str = "centroid"
    axes: list[str] = field(default_factory=list)
    axis_coordinates: dict[str, list[float]] = field(default_factory=dict)
    center_axis: list[float] = field(default_factory=list)
    centrifugality: list[CentrifugalityRow] = field(default_factory=list)
    centrifugality_threshold: float = 0.0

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
            "axes": self.axes,
            "axis_coordinates": self.axis_coordinates,
            "center_axis": self.center_axis,
            "centrifugality": [c.to_dict() for c in self.centrifugality],
            "centrifugality_threshold": round(self.centrifugality_threshold, 5),
        }


def analyze_affinity(
    samples_by_forum: dict[str, Sequence[ForumMemberSample]],
    *,
    level_to_valid: int = 1,
    weight: str = "tfidf",
    distance_metric: str = "hellinger",
    embedding_method: str = "ca",
    cluster_threshold: float = 0.25,
    center_forum: str | None = None,
    axes: Sequence[str] | None = None,
    top_k_components: int | None = None,
    min_component_share: float = 0.02,
    min_component_count: int = 0,
    centrifugality_k: float = 3.0,
) -> AffinityReport:
    """Full affinity + distance + family-structure + axis + centrifugality analysis."""
    if embedding_method not in {"ca", "mds"}:
        raise ValueError(f"unsupported embedding method: {embedding_method!r}")
    requested_axes = list(axes) if axes else []
    targets = set(samples_by_forum.keys())
    # Cross-forum metrics must exclude every target forum: keeping A's own
    # column in A's row (and vice versa) creates artificial orthogonality.
    table = build_composition_table(
        samples_by_forum,
        level_to_valid=level_to_valid,
        min_component_share=min_component_share,
        min_component_count=min_component_count,
        exclude_forums=targets,
        protected_forums=set(requested_axes),
    )
    # Separate feature space for user-requested axes (may themselves be targets).
    axis_table = build_composition_table(
        samples_by_forum,
        level_to_valid=level_to_valid,
        min_component_share=min_component_share,
        min_component_count=min_component_count,
        exclude_self=False,
        protected_forums=set(requested_axes) | targets,
    )
    if len(table.forums) < 2:
        raise ValueError("至少需要两个贴吧才能计算亲和度")
    # Default dimension count scales with circle size (2x forums, capped by data).
    if top_k_components is None or int(top_k_components) <= 0:
        top_k_components = max(2, min(len(table.contexts), 2 * len(table.forums)))
    table = filter_top_components(
        table, int(top_k_components), priority_forums=table.forums, must_keep=requested_axes
    )

    pairwise = pairwise_affinity(table, weight=weight)
    aff = affinity_matrix(table, weight=weight)
    dist = distance_matrix(table, metric=distance_metric)

    if embedding_method == "mds":
        embedding = classical_mds(dist, table.forums, dims=2)
    else:
        embedding = correspondence_analysis(table, dims=2)

    community = detect_communities(aff, threshold=cluster_threshold)
    clusters = {forum: community[i] for i, forum in enumerate(table.forums)}
    cent = centrality(aff, table.forums)
    if center_forum and center_forum in table.forums:
        center = center_forum
        center_method = "manual"
    else:
        valid_forums = {
            table.forums[i]
            for i in range(len(table.forums))
            if float(table.valid_members[i]) > 0 and float(table.counts[i].sum()) > 0
        }
        center = geometric_center(embedding.coordinates, valid_forums) or (
            cent[0].forum if cent else table.forums[0]
        )
        center_method = "centroid"

    axis_list = requested_axes
    axis_coords = axis_projection(axis_table, axis_list) if axis_list else {}
    center_axis = axis_coords.get(center, []) if axis_list else []
    cent_rows, cent_threshold = centrifugality(table, metric=distance_metric, k=centrifugality_k)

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
        axes=axis_list,
        axis_coordinates=axis_coords,
        center_axis=center_axis,
        centrifugality=cent_rows,
        centrifugality_threshold=cent_threshold,
    )
