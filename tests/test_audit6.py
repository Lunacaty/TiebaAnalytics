"""Regression tests for the sixth audit (db5fb75)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tieba_analytics.analytics.affinity import (
    analyze_affinity,
    build_composition_table,
    centrifugality,
    pairwise_affinity,
)
from tieba_analytics.analytics.forum_stats import analyze_forum_snapshot
from tieba_analytics.collector.activity_history import ActivityPeriod
from tieba_analytics.collector.cache import CollectionService
from tieba_analytics.collector.forum_collector import ForumCollector
from tieba_analytics.models import (
    FollowForumRecord,
    ForumMemberSample,
    ForumSnapshotMeta,
    UserProfile,
)
from tieba_analytics.reporting.report_generator import (
    _normalize_forum_ai,
    generate_forum_markdown_report,
)
from tieba_analytics.storage.database import AnalyticsDatabase


def _sample(idx: int, follows: dict[str, int]) -> ForumMemberSample:
    profile = UserProfile(user_id=idx, portrait=f"tb.1.u{idx}", user_name=f"u{idx}")
    return ForumMemberSample(
        profile=profile,
        target_forum_level=8,
        followed_forums=[
            FollowForumRecord(user_key=profile.canonical_key, fname=name, level=level)
            for name, level in follows.items()
        ],
    )


class TestCacheMissingProfile(unittest.TestCase):
    def test_missing_user_does_not_crash(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = AnalyticsDatabase(Path(tmp) / "c.db")
            p = UserProfile(user_id=1, portrait="tb.1.u1", user_name="u1")
            db.save_profile_and_follows(p, [FollowForumRecord(user_key="tb.1.u1", fname="X", level=8)])
            db.add_activity_events(
                "F",
                [
                    {"user_key": "tb.1.u1", "user_id": 1, "portrait": "tb.1.u1", "user_name": "u1", "ts": 1000, "kind": "post"},
                    {"user_key": "u_missing", "user_id": 2, "portrait": "", "user_name": "missing", "ts": 1001, "kind": "post"},
                ],
            )
            service = CollectionService(db, gateway=None)  # type: ignore[arg-type]
            ds = service._dataset_from_events(
                "F", [ActivityPeriod("P", 900, 1100)], "create", 50
            )
            self.assertEqual(len(ds.cohorts), 1)
            self.assertEqual(ds.cohorts[0].sampled, 1)
            self.assertIn("缺少已归档资料", ds.note)


class TestWeightModes(unittest.TestCase):
    def test_binary_and_proportion_differ(self) -> None:
        samples = {
            "A": [_sample(1, {"X": 8, "Y": 8}), _sample(2, {"X": 8})],
            "B": [_sample(3, {"X": 8})],
        }
        table = build_composition_table(samples, level_to_valid=1, exclude_forums={"A", "B"})
        binary = pairwise_affinity(table, weight="binary")[0]
        prop = pairwise_affinity(table, weight="proportion")[0]
        self.assertNotAlmostEqual(binary.cosine, prop.cosine, places=6)
        with self.assertRaises(ValueError):
            pairwise_affinity(table, weight="nope")


class TestAxisTargetProjection(unittest.TestCase):
    def test_target_axis_is_not_zero(self) -> None:
        samples = {
            "A": [_sample(1, {"A": 8, "B": 8, "C": 8})],
            "B": [_sample(2, {"A": 8, "B": 8, "C": 8})],
        }
        report = analyze_affinity(samples, level_to_valid=1, axes=["A", "B"])
        self.assertGreater(report.axis_coordinates["A"][0], 0.9)
        self.assertGreater(report.axis_coordinates["B"][1], 0.9)


class TestNormalizeNestedAi(unittest.TestCase):
    def test_malformed_clusters_are_cleaned(self) -> None:
        clean = _normalize_forum_ai(
            {
                "executive_summary": "x",
                "structural_diversity_assessment": "y",
                "stratification_and_geography": "z",
                "subculture_clusters": [
                    {"cluster_name": None, "representative_forums": None},
                    "bad",
                ],
                "research_hypotheses": None,
            }
        )
        self.assertEqual(clean["subculture_clusters"][0]["representative_forums"], [])
        self.assertEqual(clean["research_hypotheses"], [])
        meta = ForumSnapshotMeta("s", "A", sampling_strategy="member_list", level_to_valid=1)
        report = analyze_forum_snapshot(meta, [_sample(1, {"X": 8})])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.md"
            generate_forum_markdown_report(report, path, clean)


class TestReportBaseDir(unittest.TestCase):
    def test_out_of_range_path_is_not_created(self) -> None:
        meta = ForumSnapshotMeta("s", "A", sampling_strategy="member_list", level_to_valid=1)
        report = analyze_forum_snapshot(meta, [_sample(1, {"X": 8})])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp, "safe")
            evil = Path(tmp, "evil", "deep")
            with self.assertRaises(ValueError):
                generate_forum_markdown_report(report, evil / "x.md", base_dir=root)
            self.assertFalse(evil.exists())


class TestEmptyCentrifugality(unittest.TestCase):
    def test_empty_forum_skipped(self) -> None:
        samples = {
            "A": [_sample(1, {"X": 8})],
            "B": [_sample(2, {"X": 8})],
            "Empty": [],
        }
        table = build_composition_table(samples, level_to_valid=1, exclude_forums={"A", "B", "Empty"})
        rows, _ = centrifugality(table)
        self.assertNotIn("Empty", {r.forum for r in rows})


class TestDrilldownExclusion(unittest.TestCase):
    def test_parent_and_sub_not_in_related(self) -> None:
        meta = ForumSnapshotMeta(
            "p", "Parent", sampling_strategy="member_list", level_to_valid=4,
            total_sampled_users=1, valid_users=1,
        )
        sample = _sample(1, {"Parent": 8, "Child": 8, "X": 8})
        dmeta, dsamples = ForumCollector.build_drilldown_snapshot(meta, [sample], "Child", 4)
        report = analyze_forum_snapshot(dmeta, dsamples)
        names = {r.fname for r in report.related_forums}
        self.assertNotIn("Parent", names)
        self.assertNotIn("Child", names)


if __name__ == "__main__":
    unittest.main()