"""Multi-dimensional forum composition, demographic, and co-occurrence network analysis."""

from __future__ import annotations

import itertools
import math
import re
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from ..models import ForumMemberSample, ForumSnapshotMeta, expand_target_forums
from .metrics import (
    benjamini_hochberg_fdr,
    chi2_two_proportions,
    descriptive_stats,
    gini_coefficient,
    herfindahl_index,
    pielou_evenness,
    pmi_and_lift,
    shannon_entropy,
    wilson_ci,
)


@dataclass(slots=True)
class RelatedForumStat:
    fname: str
    user_count: int
    coverage: float  # proportion among valid_users
    ci_low: float
    ci_high: float
    total_exp: int
    mean_exp: float
    mean_level: float
    median_level: float
    exp_weighted_affinity: float  # share of total cross-forum exp

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class CooccurrenceEdge:
    source: str
    target: str
    co_users: int
    jaccard: float
    pmi: float
    lift: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ForumAnalyticsReport:
    meta: ForumSnapshotMeta
    valid_user_count: int
    privacy_hidden_rate: float
    shannon_entropy_bits: float
    pielou_evenness: float
    hhi_concentration: float
    target_level_gini: float
    exp_gini: float
    target_level_stats: dict[str, float]
    age_stats: dict[str, float]
    followed_forum_count_stats: dict[str, float]
    level_distribution: dict[int, int]
    gender_distribution: dict[str, int]
    ip_distribution: list[tuple[str, int]]
    ip_entropy_bits: float
    user_tiers: dict[str, int]
    related_forums: list[RelatedForumStat] = field(default_factory=list)
    cooccurrence_edges: list[CooccurrenceEdge] = field(default_factory=list)
    network_centrality: list[dict[str, Any]] = field(default_factory=list)
    # Full (untruncated) forum -> co-member count; used for exact comparison,
    # intentionally not serialized in to_dict() to keep payloads small.
    all_forum_counts: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "meta": self.meta.to_dict(),
            "summary": {
                "valid_user_count": self.valid_user_count,
                "privacy_hidden_rate": round(self.privacy_hidden_rate, 4),
                "shannon_entropy_bits": round(self.shannon_entropy_bits, 4),
                "pielou_evenness": round(self.pielou_evenness, 4),
                "hhi_concentration": round(self.hhi_concentration, 4),
                "target_level_gini": round(self.target_level_gini, 4),
                "exp_gini": round(self.exp_gini, 4),
                "ip_entropy_bits": round(self.ip_entropy_bits, 4),
            },
            "distributions": {
                "target_level_stats": self.target_level_stats,
                "age_stats": self.age_stats,
                "followed_forum_count_stats": self.followed_forum_count_stats,
                "level_distribution": self.level_distribution,
                "gender_distribution": self.gender_distribution,
                "ip_distribution": self.ip_distribution,
                "user_tiers": self.user_tiers,
            },
            "related_forums": [r.to_dict() for r in self.related_forums],
            "cooccurrence_edges": [e.to_dict() for e in self.cooccurrence_edges],
            "network_centrality": self.network_centrality,
        }


@dataclass(slots=True)
class ForumComparisonItem:
    fname: str
    count_a: int
    rate_a: float
    count_b: int
    rate_b: float
    diff_pp: float  # percentage points (A - B) * 100
    log2_odds_ratio: float
    chi2_stat: float | None
    p_value: float
    q_value_fdr: float
    significant: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ForumComparisonReport:
    forum_a: str
    forum_b: str
    n_a: int
    n_b: int
    cosine_similarity: float
    jensen_shannon_divergence: float
    items: list[ForumComparisonItem] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "forum_a": self.forum_a,
            "forum_b": self.forum_b,
            "n_a": self.n_a,
            "n_b": self.n_b,
            "cosine_similarity": round(self.cosine_similarity, 4),
            "jensen_shannon_divergence": round(self.jensen_shannon_divergence, 4),
            "items": [i.to_dict() for i in self.items],
        }


def _expand_target_forums(forum_name: str) -> set[str]:
    # BUG-02: 公共实现移至 models.expand_target_forums，供 storage/collector 复用。
    return expand_target_forums(forum_name)


def discover_related_candidates(
    samples: list[ForumMemberSample], center: str, level_valid: int
) -> list[str]:
    """BUG-08: 关联吧自动发现候选，按频次降序。

    同一用户的重复关注记录只计一次；空吧名剔除——与 forum_stats / affinity
    的口径一致，脏数据不得进入待采集队列。
    """
    counter: dict[str, int] = {}
    for s in samples:
        if s.privacy_hidden:
            continue
        seen: set[str] = set()
        for ff in s.followed_forums:
            # NEW-02: 等级/中心吧过滤必须先于 seen.add——同一吧的低等级记录
            # 在前时，不得遮蔽其后的达标记录（与 analyze/affinity 口径一致）。
            if not ff.fname or ff.fname in seen:
                continue
            if ff.level < level_valid or ff.fname == center:
                continue
            seen.add(ff.fname)
            counter[ff.fname] = counter.get(ff.fname, 0) + 1
    return [n for n, _ in sorted(counter.items(), key=lambda kv: kv[1], reverse=True)]


def analyze_forum_snapshot(
    meta: ForumSnapshotMeta,
    samples: list[ForumMemberSample],
    *,
    top_k_forums: int = 50,
    network_top_n: int = 25,
    exclude_target_forum: bool = True,
) -> ForumAnalyticsReport:
    """Compute multi-dimensional statistics for a forum snapshot.

Note: single-forum composition statistics are intentionally **equal-weight**
(one member = one unit). Temporal weights (``ForumMemberSample.weight``) are
applied by the cross-forum affinity and history analyses; applying them here
would make coverage numerators and the valid-member denominator disagree.
"""
    # 负值会触发 Python 倒数切片，把“Top-N”变成“去掉末 N”。
    top_k_forums = max(0, int(top_k_forums))
    network_top_n = max(0, int(network_top_n))
    total_sampled = len(samples)
    hidden_count = sum(1 for s in samples if s.privacy_hidden)
    privacy_hidden_rate = hidden_count / total_sampled if total_sampled > 0 else 0.0

    # Target forum demographics (computed over all sampled members)
    all_levels = [s.target_forum_level for s in samples]
    # Unknown / not-yet-ranked members must not distort level statistics.
    target_levels = [lv for lv in all_levels if lv > 0]
    level_dist = dict(sorted(Counter(target_levels).items()))
    ages = [s.profile.age for s in samples if s.profile.age > 0]
    gender_dist = dict(Counter(s.profile.gender for s in samples))
    ip_counts = Counter(s.profile.ip_location for s in samples if s.profile.ip_location)
    ip_top = ip_counts.most_common(20)
    ip_entropy = shannon_entropy(list(ip_counts.values()))

    # User stratification tiers based on target forum level
    tiers = {
        "core_lv12_plus": 0, "active_lv8_11": 0, "regular_lv4_7": 0,
        "newcomer_lv1_3": 0, "unranked_or_unknown": 0,
    }
    for lv in all_levels:
        if lv <= 0:
            tiers["unranked_or_unknown"] += 1
        elif lv >= 12:
            tiers["core_lv12_plus"] += 1
        elif lv >= 8:
            tiers["active_lv8_11"] += 1
        elif lv >= 4:
            tiers["regular_lv4_7"] += 1
        else:
            tiers["newcomer_lv1_3"] += 1

    # Cross-forum composition over non-hidden users
    forum_levels: dict[str, list[int]] = defaultdict(list)
    forum_exps: dict[str, list[int]] = defaultdict(list)
    user_forum_sets: list[set[str]] = []
    followed_counts: list[int] = []
    valid_user_count = 0

    target_forums = _expand_target_forums(meta.forum_name)

    for s in samples:
        if s.privacy_hidden:
            continue
        by_name: dict[str, Any] = {}
        for ff in s.followed_forums:
            if not ff.fname or ff.level < meta.level_to_valid:
                continue
            if exclude_target_forum and ff.fname in target_forums:
                continue
            prev = by_name.get(ff.fname)
            # Duplicate follow records: keep the highest level (and exp as tie-break).
            if prev is None or (ff.level, ff.effective_exp()) > (prev.level, prev.effective_exp()):
                by_name[ff.fname] = ff
        if not by_name:
            continue
        valid_user_count += 1
        followed_counts.append(len(by_name))
        fset: set[str] = set()
        for fname, ff in by_name.items():
            fset.add(fname)
            forum_levels[fname].append(ff.level)
            forum_exps[fname].append(ff.effective_exp())
        user_forum_sets.append(fset)

    total_cross_exp = sum(sum(v) for v in forum_exps.values()) or 1
    related_stats: list[RelatedForumStat] = []
    for fname, lvls in forum_levels.items():
        cnt = len(lvls)
        exps = forum_exps[fname]
        tot_exp = int(sum(exps))
        cov, ci_lo, ci_hi = wilson_ci(cnt, valid_user_count)
        related_stats.append(
            RelatedForumStat(
                fname=fname,
                user_count=cnt,
                coverage=round(cov, 4),
                ci_low=round(ci_lo, 4),
                ci_high=round(ci_hi, 4),
                total_exp=tot_exp,
                mean_exp=round(tot_exp / cnt, 2),
                mean_level=round(float(np.mean(lvls)), 2),
                median_level=round(float(np.median(lvls)), 2),
                exp_weighted_affinity=round(tot_exp / total_cross_exp, 5),
            )
        )
    related_stats.sort(key=lambda x: (x.user_count, x.total_exp), reverse=True)

    all_counts = [r.user_count for r in related_stats]
    all_exps = [r.total_exp for r in related_stats]

    # Build Top-N co-occurrence network
    top_names = [r.fname for r in related_stats[:network_top_n]]
    top_set = set(top_names)
    count_map = {r.fname: r.user_count for r in related_stats[:network_top_n]}
    pair_counts: Counter[tuple[str, str]] = Counter()
    for fset in user_forum_sets:
        sub = sorted(fset & top_set)
        for a, b in itertools.combinations(sub, 2):
            pair_counts[(a, b)] += 1

    weighted_deg: dict[str, float] = defaultdict(float)
    degree_cnt: dict[str, int] = defaultdict(int)
    edge_rows: list[tuple[str, str, int, float]] = []
    for (a, b), co_cnt in pair_counts.items():
        if co_cnt < 2:
            continue
        ca, cb = count_map[a], count_map[b]
        union = ca + cb - co_cnt
        jaccard = co_cnt / union if union > 0 else 0.0
        edge_rows.append((a, b, co_cnt, jaccard))

    edges: list[CooccurrenceEdge] = []
    for a, b, co_cnt, jaccard in sorted(edge_rows, key=lambda x: x[2], reverse=True)[:120]:
        ca, cb = count_map[a], count_map[b]
        pmi, lift = pmi_and_lift(co_cnt, ca, cb, valid_user_count)
        edges.append(
            CooccurrenceEdge(
                source=a,
                target=b,
                co_users=co_cnt,
                jaccard=round(jaccard, 4),
                pmi=pmi,
                lift=lift,
            )
        )
        # Degrees must describe the exported edge set, not all truncated pairs.
        weighted_deg[a] += jaccard
        weighted_deg[b] += jaccard
        degree_cnt[a] += 1
        degree_cnt[b] += 1

    centrality = sorted(
        [
            {
                "fname": name,
                "user_count": count_map[name],
                "degree": degree_cnt[name],
                "weighted_degree": round(weighted_deg[name], 4),
            }
            for name in top_names
        ],
        key=lambda x: x["weighted_degree"],
        reverse=True,
    )

    return ForumAnalyticsReport(
        meta=meta,
        valid_user_count=valid_user_count,
        privacy_hidden_rate=privacy_hidden_rate,
        shannon_entropy_bits=shannon_entropy(all_counts),
        pielou_evenness=pielou_evenness(all_counts),
        hhi_concentration=herfindahl_index(all_counts),
        target_level_gini=gini_coefficient(target_levels),
        exp_gini=gini_coefficient(all_exps),
        target_level_stats=descriptive_stats(target_levels),
        age_stats=descriptive_stats(ages),
        followed_forum_count_stats=descriptive_stats(followed_counts),
        level_distribution=level_dist,
        gender_distribution=gender_dist,
        ip_distribution=ip_top,
        ip_entropy_bits=ip_entropy,
        user_tiers=tiers,
        related_forums=related_stats[:top_k_forums],
        cooccurrence_edges=edges,
        network_centrality=centrality,
        all_forum_counts={r.fname: r.user_count for r in related_stats},
    )


def compare_forum_snapshots(
    report_a: ForumAnalyticsReport,
    report_b: ForumAnalyticsReport,
    *,
    alpha: float = 0.05,
    top_k: int = 40,
) -> ForumComparisonReport:
    """Statistically compare two forums' composition via chi-square + Benjamini-Hochberg FDR."""
    top_k = max(0, int(top_k))
    if report_a.valid_user_count <= 0 or report_b.valid_user_count <= 0:
        return ForumComparisonReport(
            forum_a=report_a.meta.forum_name,
            forum_b=report_b.meta.forum_name,
            n_a=report_a.valid_user_count,
            n_b=report_b.valid_user_count,
            cosine_similarity=0.0,
            # 双空样本与“空 vs 非空”一样报告最大散度（与 affinity._jsd、
            # history_stats 的空分布约定统一），不再自相矛盾地表示“完全一致”。
            jensen_shannon_divergence=1.0,
            items=[],
        )
    # Prefer the full (untruncated) counts so forums ranked outside the display
    # top-50 are not silently treated as zero.
    map_a = dict(report_a.all_forum_counts) or {r.fname: r.user_count for r in report_a.related_forums}
    map_b = dict(report_b.all_forum_counts) or {r.fname: r.user_count for r in report_b.related_forums}
    targets = _expand_target_forums(report_a.meta.forum_name) | _expand_target_forums(report_b.meta.forum_name)
    vocab = sorted((set(map_a) | set(map_b)) - targets)

    n_a = report_a.valid_user_count
    n_b = report_b.valid_user_count

    vec_a = np.array([map_a.get(w, 0) / n_a for w in vocab], dtype=float)
    vec_b = np.array([map_b.get(w, 0) / n_b for w in vocab], dtype=float)
    norm_a = float(np.linalg.norm(vec_a))
    norm_b = float(np.linalg.norm(vec_b))
    cos_sim = float(np.dot(vec_a, vec_b) / (norm_a * norm_b)) if norm_a > 0 and norm_b > 0 else 0.0

    p_sum, q_sum = float(vec_a.sum()), float(vec_b.sum())
    if p_sum <= 0 or q_sum <= 0:
        # Two empty distributions carry no evidence of similarity either; report
        # maximal divergence exactly like affinity._jsd and history_stats do.
        jsd = 1.0
    else:
        p_dist = vec_a / p_sum
        q_dist = vec_b / q_sum
        m_dist = 0.5 * (p_dist + q_dist)
        jsd = 0.0
        for p_i, q_i, m_i in zip(p_dist, q_dist, m_dist):
            if p_i > 0 and m_i > 0:
                jsd += 0.5 * p_i * math.log2(p_i / m_i)
            if q_i > 0 and m_i > 0:
                jsd += 0.5 * q_i * math.log2(q_i / m_i)
        jsd = min(1.0, max(0.0, jsd))

    raw_rows: list[tuple[str, int, float, int, float, float, float, float | None]] = []
    p_vals: list[float] = []
    for fname in vocab:
        ka = min(map_a.get(fname, 0), n_a)
        kb = min(map_b.get(fname, 0), n_b)
        ra = ka / n_a
        rb = kb / n_b
        odds_a = (ka + 0.5) / (n_a - ka + 0.5)
        odds_b = (kb + 0.5) / (n_b - kb + 0.5)
        log2_or = math.log2(odds_a / odds_b)
        chi2_stat, p_val = chi2_two_proportions(ka, n_a, kb, n_b)
        raw_rows.append((fname, ka, ra, kb, rb, (ra - rb) * 100.0, log2_or, chi2_stat))
        p_vals.append(p_val)

    q_vals = benjamini_hochberg_fdr(p_vals)
    items = [
        ForumComparisonItem(
            fname=row[0],
            count_a=row[1],
            rate_a=round(row[2], 4),
            count_b=row[3],
            rate_b=round(row[4], 4),
            diff_pp=round(row[5], 2),
            log2_odds_ratio=round(row[6], 3),
            chi2_stat=row[7],
            p_value=round(p_val, 6),
            q_value_fdr=q_val,
            significant=(q_val < alpha),
        )
        for row, p_val, q_val in zip(raw_rows, p_vals, q_vals)
    ]
    items.sort(key=lambda x: (x.q_value_fdr, -abs(x.diff_pp)))
    for item in items:
        # Round only after ranking, otherwise all tiny q-values collapse to 0.0.
        item.q_value_fdr = round(item.q_value_fdr, 6)

    return ForumComparisonReport(
        forum_a=report_a.meta.forum_name,
        forum_b=report_b.meta.forum_name,
        n_a=report_a.valid_user_count,
        n_b=report_b.valid_user_count,
        cosine_similarity=cos_sim,
        jensen_shannon_divergence=jsd,
        items=items[:top_k],
    )


#: XML 1.0 合法字符之外的 C0 控制字符（含 \x0b/\x0c）；ET 不会过滤它们，
#: 含异常字符的贴吧名会产出无法解析的 .gexf。
_XML_ILLEGAL = re.compile(
    "["
    "\x00-\x08"
    "\x0b\x0c"
    "\x0e-\x1f"
    "\ud800-\udfff"
    "\ufffe\uffff"
    "]"
)


def export_cooccurrence_gexf(report: ForumAnalyticsReport, output_path: str | Path) -> Path:
    """Export forum co-occurrence network to Gephi-compatible GEXF 1.2 XML."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    gexf = ET.Element("gexf", {"xmlns": "http://www.gexf.net/1.2draft", "version": "1.2"})
    graph = ET.SubElement(gexf, "graph", {"mode": "static", "defaultedgetype": "undirected"})
    nodes_el = ET.SubElement(graph, "nodes")
    edges_el = ET.SubElement(graph, "edges")

    for node in report.network_centrality:
        fname = _XML_ILLEGAL.sub("", str(node["fname"]))
        ET.SubElement(nodes_el, "node", {"id": fname, "label": fname})
    for idx, edge in enumerate(report.cooccurrence_edges):
        ET.SubElement(
            edges_el,
            "edge",
            {
                "id": str(idx),
                "source": _XML_ILLEGAL.sub("", str(edge.source)),
                "target": _XML_ILLEGAL.sub("", str(edge.target)),
                "weight": str(edge.jaccard),
            },
        )
    ET.ElementTree(gexf).write(out, encoding="utf-8", xml_declaration=True)
    return out
