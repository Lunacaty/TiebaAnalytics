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
def _jsd(p: np.ndarray, q: np.ndarray, eps: float = 1e-12) -> float:
    """Jensen-Shannon divergence in bits for two (non-negative) vectors."""
    p = np.asarray(p, dtype=float)
    q = np.asarray(q, dtype=float)
    ps, qs = float(p.sum()), float(q.sum())
    if ps <= 0.0 and qs <= 0.0:
        return 0.0
    if ps <= 0.0 or qs <= 0.0:
        return 1.0  # one distribution is empty -> maximal divergence
    p, q = p / ps, q / qs
    m = 0.5 * (p + q)
    jsd = 0.0
    for pi, qi, mi in zip(p, q, m):
        if pi > eps and mi > eps:
            jsd += 0.5 * pi * math.log2(pi / mi)
        if qi > eps and mi > eps:
            jsd += 0.5 * qi * math.log2(qi / mi)
    return max(0.0, min(1.0, float(jsd)))


def _cosine(a: np.ndarray, b: np.ndarray) -> float:
    na = float(np.linalg.norm(a))
    nb = float(np.linalg.norm(b))
    if na <= 0.0 or nb <= 0.0:
        return 0.0
    return float(np.dot(a, b) / (na * nb))


def _hellinger(p: np.ndarray, q: np.ndarray) -> float:
    p = np.asarray(p, dtype=float)
    q = np.asarray(q, dtype=float)
    ps, qs = float(p.sum()), float(q.sum())
    if ps <= 0.0 and qs <= 0.0:
        return 0.0
    if ps <= 0.0 or qs <= 0.0:
        return 1.0
    p, q = p / ps, q / qs
    return float(math.sqrt(max(0.0, min(1.0, 1.0 - float(np.sum(np.sqrt(p * q)))))))


@dataclass(slots=True)
class CompositionTable:
    """Rows = forums, columns = context forums, values = member counts."""

    forums: list[str]
    contexts: list[str]
    counts: np.ndarray  # shape (n_forums, n_contexts)
    valid_members: np.ndarray  # shape (n_forums,)

    def proportions(self) -> np.ndarray:
        denom = self.counts.sum(axis=1, keepdims=True)
        denom = np.where(denom <= 0, 1.0, denom)
        return self.counts / denom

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
) -> CompositionTable:
    """Aggregate per-forum member samples into a forum x context-forum count table."""
    forums = list(samples_by_forum.keys())
    counters: dict[str, Counter[str]] = {}
    valid_members: list[int] = []

    for forum in forums:
        counter: Counter[str] = Counter()
        valid = 0
        for sample in samples_by_forum[forum]:
            if getattr(sample, "privacy_hidden", False):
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
            valid += 1
            for ff in usable:
                counter[ff.fname] += 1
        counters[forum] = counter
        valid_members.append(valid)

    contexts = sorted({name for counter in counters.values() for name in counter})
    counts = np.zeros((len(forums), len(contexts)), dtype=float)
    index = {name: j for j, name in enumerate(contexts)}
    for i, forum in enumerate(forums):
        for name, value in counters[forum].items():
            counts[i, index[name]] = value

    return CompositionTable(
        forums=forums,
        contexts=contexts,
        counts=counts,
        valid_members=np.asarray(valid_members, dtype=int),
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
    if weight == "tfidf":
        vectors = table.tfidf()
    elif weight == "count":
        vectors = table.counts
    else:
        vectors = table.proportions()
    props = table.proportions()

    scores: list[PairwiseScore] = []
    n = len(table.forums)
    for i in range(n):
        for j in range(i + 1, n):
            cos = _cosine(vectors[i], vectors[j])
            jsd = _jsd(props[i], props[j])
            bha = float(np.sum(np.sqrt(props[i] * props[j])))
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
    if weight == "tfidf":
        vectors = table.tfidf()
    elif weight == "count":
        vectors = table.counts
    else:
        vectors = table.proportions()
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
    return dist


def _aitchison(p: np.ndarray, q: np.ndarray, delta: float = 0.5) -> float:
    def clr(vec: np.ndarray) -> np.ndarray:
        safe = vec + delta
        safe = safe / safe.sum()
        logv = np.log(safe)
        return logv - logv.mean()

    return float(np.linalg.norm(clr(p) - clr(q)))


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
    n = table.counts
    total = float(n.sum())
    if total <= 0 or len(table.forums) < 2:
        return Embedding({f: [0.0] * dims for f in table.forums}, [0.0] * dims)

    p = n / total
    r = p.sum(axis=1)
    c = p.sum(axis=0)
    r_safe = np.where(r <= 0, 1e-12, r)
    c_safe = np.where(c <= 0, 1e-12, c)
    expected = np.outer(r_safe, c_safe)
    standardized = (p - expected) / np.sqrt(expected)
    u, s, _ = np.linalg.svd(standardized, full_matrices=False)

    inertia = s**2
    total_inertia = float(inertia.sum()) or 1.0
    k = min(dims, len(s))
    coords = (u[:, :k] * s[:k]) / np.sqrt(r_safe)[:, None]
    explained = (inertia[:k] / total_inertia).tolist() + [0.0] * (dims - k)

    coordinates: dict[str, list[float]] = {}
    for i, forum in enumerate(table.forums):
        # A forum with no valid members has row mass 0; diving by the 1e-12
        # placeholder would explode its coordinate and distort the centroid.
        if r[i] <= 0:
            coordinates[forum] = [0.0] * dims
            continue
        row = coords[i].tolist() + [0.0] * (dims - k)
        coordinates[forum] = [round(v, 5) for v in row]
    return Embedding(coordinates, [round(v, 4) for v in explained])


def classical_mds(distance: np.ndarray, labels: Sequence[str], *, dims: int = 2) -> Embedding:
    """Classical multidimensional scaling from a distance matrix."""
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
    total = float(np.clip(eigvals, 0.0, None).sum()) or 1.0
    explained = (positive / total).tolist() + [0.0] * (dims - k)
    coordinates = {
        label: [round(v, 5) for v in coords[i].tolist() + [0.0] * (dims - k)]
        for i, label in enumerate(labels)
    }
    return Embedding(coordinates, [round(v, 4) for v in explained])


def geometric_center(coordinates: dict[str, Sequence[float]]) -> str:
    """Return the forum nearest the centroid of the embedding (the family hub).

    This matches the "center = forum closest to the centre of mass in the
    distance space" definition rather than a graph-centrality notion.
    """
    names = list(coordinates)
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
        _, eigvecs = np.linalg.eigh(weights)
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
        }


def analyze_affinity(
    samples_by_forum: dict[str, Sequence[ForumMemberSample]],
    *,
    level_to_valid: int = 1,
    weight: str = "tfidf",
    distance_metric: str = "hellinger",
    embedding_method: str = "ca",
    cluster_threshold: float = 0.25,
) -> AffinityReport:
    """Full affinity + distance + family-structure analysis."""
    table = build_composition_table(samples_by_forum, level_to_valid=level_to_valid)
    if len(table.forums) < 2:
        raise ValueError("至少需要两个贴吧才能计算亲和度")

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
    # The family hub is defined geometrically: the forum nearest the centroid
    # of the distance space, not the highest graph centrality.
    center = geometric_center(embedding.coordinates) or (cent[0].forum if cent else table.forums[0])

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
    )
