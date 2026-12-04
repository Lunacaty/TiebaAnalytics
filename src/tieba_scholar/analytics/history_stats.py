"""Analytics for a forum's composition over approximate time cohorts.

Because Tieba exposes no time-filtered member API, the collector reconstructs a
proxy timeline from the member list order (newest follower first, oldest last).
``CohortData`` objects are therefore *ordinal* cohorts, not calendar dates.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Sequence

import numpy as np

from ..models import ForumMemberSample
from .affinity import build_composition_table


@dataclass(slots=True)
class CohortData:
    """One ordered cohort of members (oldest -> newest when passed to analysis)."""

    label: str
    member_count: int
    samples: list[ForumMemberSample] = field(default_factory=list)
    start_rank: int = 0
    end_rank: int = 0
    sampled: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "member_count": self.member_count,
            "sampled": self.sampled,
            "start_rank": self.start_rank,
            "end_rank": self.end_rank,
        }


def _jsd(p: np.ndarray, q: np.ndarray, eps: float = 1e-12) -> float:
    p = np.asarray(p, dtype=float)
    q = np.asarray(q, dtype=float)
    ps, qs = float(p.sum()), float(q.sum())
    if ps <= 0.0 and qs <= 0.0:
        return 0.0
    if ps <= 0.0 or qs <= 0.0:
        return 1.0  # one side empty -> maximal divergence (not 0.5)
    p, q = p / ps, q / qs
    m = 0.5 * (p + q)
    total = 0.0
    for pi, qi, mi in zip(p, q, m):
        if pi > eps and mi > eps:
            total += 0.5 * pi * math.log2(pi / mi)
        if qi > eps and mi > eps:
            total += 0.5 * qi * math.log2(qi / mi)
    return max(0.0, min(1.0, float(total)))


@dataclass(slots=True)
class HistoryReport:
    forum_name: str
    cohort_labels: list[str]
    cohort_member_counts: list[int]
    cohort_sampled: list[int]
    contexts: list[str]
    timeline: list[list[float]]
    drift: list[float]
    similarity_to_overall: list[float]
    rising: list[dict[str, Any]]
    declining: list[dict[str, Any]]
    overall_top: list[dict[str, Any]]
    note: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "forum_name": self.forum_name,
            "cohorts": self.cohort_labels,
            "cohort_member_counts": self.cohort_member_counts,
            "cohort_sampled": self.cohort_sampled,
            "contexts": self.contexts,
            "timeline": self.timeline,
            "drift": self.drift,
            "similarity_to_overall": self.similarity_to_overall,
            "rising": self.rising,
            "declining": self.declining,
            "overall_top": self.overall_top,
            "note": self.note,
        }


def analyze_history(
    cohorts: Sequence[CohortData],
    *,
    forum_name: str = "",
    level_to_valid: int = 1,
    top_k: int = 20,
    note: str = "",
) -> HistoryReport:
    """Turn ordered cohorts into a composition-over-time report."""
    labels = [c.label for c in cohorts]
    # Unique internal keys avoid duplicate-label collision; exclude the target
    # forum explicitly (row keys here are cohort labels, not forum names).
    samples_by_cohort = {f"__cohort_{i}": c.samples for i, c in enumerate(cohorts)}
    table = build_composition_table(
        samples_by_cohort,
        level_to_valid=level_to_valid,
        exclude_self=False,
        exclude_forums={forum_name} if forum_name else None,
    )
    table.forums = labels

    counts = table.counts
    total = counts.sum(axis=0)
    overall = total / total.sum() if total.sum() > 0 else np.zeros_like(total)

    # Keep the top-K contexts by overall coverage so the timeline stays readable.
    order = np.argsort(overall)[::-1][:top_k]
    keep = [int(i) for i in order if overall[i] > 0]
    contexts = [table.contexts[i] for i in keep]

    props = table.proportions()
    valid = np.asarray(table.valid_members, dtype=float)
    safe_valid = np.where(valid > 0, valid, np.nan)
    coverage = np.divide(counts, safe_valid[:, None], out=np.zeros_like(counts), where=valid[:, None] > 0)
    # "覆盖率" must be member coverage (denominator = valid members), not the
    # normalized follow-share used for drift/similarity.
    timeline = [[round(float(coverage[r, i]), 4) for i in keep] for r in range(len(labels))]

    drift: list[float] = []
    for r in range(1, len(labels)):
        drift.append(round(_jsd(props[r - 1], props[r]), 4))

    similarity = [round(1.0 - _jsd(props[r], overall), 4) for r in range(len(labels))]

    valid_idx = [i for i, v in enumerate(valid) if v > 0]
    fi = valid_idx[0] if valid_idx else 0
    li = valid_idx[-1] if valid_idx else max(0, len(coverage) - 1)
    first = coverage[fi] if len(coverage) else np.zeros(len(table.contexts))
    last = coverage[li] if len(coverage) else np.zeros(len(table.contexts))
    first_share = props[fi] if len(props) else np.zeros(len(table.contexts))
    last_share = props[li] if len(props) else np.zeros(len(table.contexts))
    deltas = []
    for i, name in enumerate(table.contexts):
        if overall[i] <= 0:
            continue
        deltas.append(
            {
                "forum": name,
                "first_coverage": round(float(first[i]), 4),
                "last_coverage": round(float(last[i]), 4),
                "delta": round(float(last[i] - first[i]), 4),
                "first_share": round(float(first_share[i]), 4),
                "last_share": round(float(last_share[i]), 4),
                "share_delta": round(float(last_share[i] - first_share[i]), 4),
            }
        )
    rising = sorted((d for d in deltas if d["delta"] > 0), key=lambda d: d["delta"], reverse=True)[:15]
    declining = sorted((d for d in deltas if d["delta"] < 0), key=lambda d: d["delta"])[:15]

    total_valid = float(valid.sum())
    overall_top = [
        {
            "forum": table.contexts[i],
            "coverage": round(float(total[i] / total_valid), 4) if total_valid > 0 else 0.0,
        }
        for i in sorted(keep, key=lambda j: overall[j], reverse=True)[:15]
    ]

    return HistoryReport(
        forum_name=forum_name,
        cohort_labels=labels,
        cohort_member_counts=[c.member_count for c in cohorts],
        cohort_sampled=[c.sampled for c in cohorts],
        contexts=contexts,
        timeline=timeline,
        drift=drift,
        similarity_to_overall=similarity,
        rising=rising,
        declining=declining,
        overall_top=overall_top,
        note=note,
    )
