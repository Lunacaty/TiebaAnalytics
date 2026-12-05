"""Tests for forum-composition affinity, distance and family structure."""

from __future__ import annotations

import unittest

from tieba_analytics.analytics.affinity import (
    analyze_affinity,
    build_composition_table,
    correspondence_analysis,
    detect_communities,
    distance_matrix,
    pairwise_affinity,
)
from tieba_analytics.models import FollowForumRecord, ForumMemberSample, UserProfile


def _sample(uid: int, follows: dict[str, int], hidden: bool = False) -> ForumMemberSample:
    profile = UserProfile(portrait=f"tb.1.m{uid:04d}", user_name=f"u{uid}", nick_name=f"u{uid}")
    records = [
        FollowForumRecord(user_key=profile.canonical_key, fname=name, level=lvl, exp=lvl * 10)
        for name, lvl in follows.items()
    ]
    return ForumMemberSample(profile=profile, target_forum_level=6, followed_forums=records, privacy_hidden=hidden)


def _dataset() -> dict[str, list[ForumMemberSample]]:
    data: dict[str, list[ForumMemberSample]] = {"A": [], "B": [], "C": []}
    uid = 0
    # A and B share almost identical composition; C is unrelated.
    for _ in range(8):
        uid += 1
        data["A"].append(_sample(uid, {"X": 8, "Y": 8, "S": 6}))
        uid += 1
        data["B"].append(_sample(uid, {"X": 8, "Y": 8, "T": 6}))
    for _ in range(2):
        uid += 1
        data["A"].append(_sample(uid, {"X": 7, "Z": 5}))
        uid += 1
        data["B"].append(_sample(uid, {"X": 7, "Z": 5}))
    for _ in range(10):
        uid += 1
        data["C"].append(_sample(uid, {"W": 8, "V": 7}))
    return data


class TestAffinity(unittest.TestCase):
    def test_table_and_valid_members(self) -> None:
        table = build_composition_table(_dataset(), level_to_valid=1)
        self.assertEqual(table.forums, ["A", "B", "C"])
        self.assertEqual(list(table.valid_members), [10, 10, 10])
        self.assertIn("X", table.contexts)

    def test_pairwise_similarity_orders_correctly(self) -> None:
        table = build_composition_table(_dataset(), level_to_valid=1)
        pairs = {(p.a, p.b): p for p in pairwise_affinity(table, weight="tfidf")}
        ab = pairs[("A", "B")]
        ac = pairs[("A", "C")]
        self.assertGreater(ab.cosine, 0.5)
        self.assertGreater(ab.cosine, ac.cosine + 0.2)
        self.assertGreater(ab.jsd_similarity, ac.jsd_similarity)

    def test_exclude_self_dimension(self) -> None:
        data = {
            "A": [_sample(1, {"A": 9, "X": 8}), _sample(2, {"A": 9, "X": 8})],
            "B": [_sample(3, {"B": 9, "X": 8}), _sample(4, {"B": 9, "X": 8})],
        }
        table = build_composition_table(data, level_to_valid=1, exclude_self=True)
        self.assertNotIn("A", table.contexts)
        self.assertNotIn("B", table.contexts)
        self.assertIn("X", table.contexts)

    def test_level_filter(self) -> None:
        data = {"A": [_sample(1, {"X": 2, "Y": 8})], "B": [_sample(2, {"X": 2, "Y": 8})]}
        table = build_composition_table(data, level_to_valid=4)
        self.assertNotIn("X", table.contexts)
        self.assertIn("Y", table.contexts)

    def test_distance_and_embedding(self) -> None:
        table = build_composition_table(_dataset(), level_to_valid=1)
        dist = distance_matrix(table, metric="hellinger")
        # A/B should be much closer than A/C
        self.assertLess(dist[0, 1], dist[0, 2])
        emb = correspondence_analysis(table, dims=2)
        self.assertEqual(len(emb.coordinates), 3)
        self.assertEqual(len(emb.coordinates["A"]), 2)

    def test_communities_and_center(self) -> None:
        table = build_composition_table(_dataset(), level_to_valid=1)
        from tieba_analytics.analytics.affinity import affinity_matrix

        aff = affinity_matrix(table)
        labels = detect_communities(aff, threshold=0.3)
        self.assertEqual(labels[0], labels[1])  # A, B same community
        self.assertNotEqual(labels[0], labels[2])  # C separate

        report = analyze_affinity(_dataset(), level_to_valid=1)
        self.assertIn(report.center, ("A", "B"))
        self.assertEqual(len(report.centrality), 3)
        self.assertEqual(len(report.distances["hellinger"]), 3)

    def test_requires_two_forums(self) -> None:
        with self.assertRaises(ValueError):
            analyze_affinity({"A": [_sample(1, {"X": 8})]})

    def test_distance_metric_is_recorded(self) -> None:
        report = analyze_affinity(_dataset(), level_to_valid=1, distance_metric="aitchison")
        self.assertEqual(report.distance_metric, "aitchison")
        self.assertIn("aitchison", report.distances)
        self.assertIn("hellinger", report.distances)
        self.assertIn("jsd", report.distances)

    def test_manual_center_override(self) -> None:
        report = analyze_affinity(_dataset(), level_to_valid=1, center_forum="C")
        self.assertEqual(report.center, "C")
        self.assertEqual(report.center_method, "manual")

    def test_axis_projection(self) -> None:
        report = analyze_affinity(_dataset(), level_to_valid=1, axes=["X", "Y"])
        self.assertEqual(report.axes, ["X", "Y"])
        self.assertIn("A", report.axis_coordinates)
        self.assertEqual(len(report.axis_coordinates["A"]), 2)
        self.assertEqual(len(report.center_axis), 2)

    def test_multi_axis_projection(self) -> None:
        report = analyze_affinity(_dataset(), level_to_valid=1, axes=["X", "Y", "Z"])
        self.assertEqual(report.axes, ["X", "Y", "Z"])
        self.assertEqual(len(report.axis_coordinates["A"]), 3)

    def test_requested_axis_survives_dimension_cap(self) -> None:
        # V is a low-coverage context; with a tiny dim cap it must still survive
        # because the user explicitly requested it as an axis.
        report = analyze_affinity(
            _dataset(), level_to_valid=1, axes=["V"], top_k_components=2
        )
        self.assertIn("V", report.axes)
        self.assertAlmostEqual(report.axis_coordinates["C"][0], 1.0)

    def test_default_dimension_filter_scales_with_circle(self) -> None:
        from tieba_analytics.analytics.affinity import filter_top_components

        table = build_composition_table(_dataset(), level_to_valid=1)
        filtered = filter_top_components(table, 3, priority_forums=table.forums)
        self.assertLessEqual(len(filtered.contexts), 3)

    def test_weighted_composition(self) -> None:
        heavy = _sample(1, {"X": 8, "Y": 8})
        heavy.weight = 5.0
        light = _sample(2, {"X": 8, "Y": 8})
        light.weight = 1.0
        table = build_composition_table({"A": [heavy, light]}, level_to_valid=1)
        jx = table.contexts.index("X")
        self.assertAlmostEqual(float(table.counts[0, jx]), 6.0)  # 5 + 1 weights
        self.assertAlmostEqual(float(table.valid_members[0]), 6.0)

    def test_centrifugality_flags_far_forum(self) -> None:
        report = analyze_affinity(_dataset(), level_to_valid=1, centrifugality_k=1.5)
        rows = {r.forum: r for r in report.centrifugality}
        self.assertGreater(rows["C"].distance, rows["A"].distance)
        self.assertTrue(rows["C"].is_outlier)

    def test_min_component_filter(self) -> None:
        data = {
            "A": [_sample(i, {"X": 8, "Z": 5}) for i in range(1, 101)],
            "B": [_sample(i + 200, {"X": 8, "Y": 5}) for i in range(1, 101)],
        }
        # Z appears in 100/100 members here; make one member only with a separate
        # tiny component to test filtering.
        data["A"] = [_sample(i, {"X": 8}) for i in range(1, 100)] + [_sample(1000, {"X": 8, "Z": 5})]
        table = build_composition_table(data, level_to_valid=1, min_component_count=2)
        self.assertNotIn("Z", table.contexts)
        table_keep = build_composition_table(data, level_to_valid=1, min_component_count=1)
        self.assertIn("Z", table_keep.contexts)


if __name__ == "__main__":
    unittest.main()
