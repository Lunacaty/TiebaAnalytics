"""Tests for forum-composition affinity, distance and family structure."""

from __future__ import annotations

import unittest

from tieba_scholar.analytics.affinity import (
    analyze_affinity,
    build_composition_table,
    correspondence_analysis,
    detect_communities,
    distance_matrix,
    pairwise_affinity,
)
from tieba_scholar.models import FollowForumRecord, ForumMemberSample, UserProfile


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
        from tieba_scholar.analytics.affinity import affinity_matrix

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


if __name__ == "__main__":
    unittest.main()
