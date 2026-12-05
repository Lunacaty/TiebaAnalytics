"""Regression tests for the fifth audit (00f08aa)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from tieba_analytics.analytics.affinity import analyze_affinity
from tieba_analytics.api.app import create_app
from tieba_analytics.collector.activity_history import ForumActivityHistoryCollector
from tieba_analytics.config import AppConfig, LLMConfig, TiebaConfig
from tieba_analytics.models import (
    FollowForumRecord,
    ForumMemberSample,
    ForumSnapshotMeta,
    UserProfile,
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


class TestAffinityTargetExclusion(unittest.TestCase):
    def test_fully_overlapping_forums_are_similar(self) -> None:
        samples = {
            "A": [_sample(1, {"X": 8}), _sample(2, {"X": 8})],
            "B": [_sample(3, {"X": 8}), _sample(4, {"X": 8})],
        }
        report = analyze_affinity(samples, level_to_valid=1)
        pair = report.pairwise[0]
        self.assertGreater(pair.cosine, 0.99)
        self.assertGreater(pair.jsd_similarity, 0.99)
        self.assertGreater(pair.bhattacharyya, 0.99)

    def test_empty_forum_not_selected_as_center(self) -> None:
        samples = {
            "A": [_sample(1, {"X": 8}), _sample(2, {"X": 8})],
            "B": [_sample(3, {"X": 8})],
            "C": [_sample(4, {"X": 8})],
            "Empty": [],
        }
        report = analyze_affinity(samples, level_to_valid=1)
        self.assertNotEqual(report.center, "Empty")


class TestIdentityFold(unittest.TestCase):
    def test_uid_alias_merged_and_remap_recorded(self) -> None:
        collector = ForumActivityHistoryCollector(gateway=None)  # type: ignore[arg-type]
        store: dict = {}
        events: list[dict] = []
        user_a = SimpleNamespace(portrait="", user_id=100, user_name="")
        user_b = SimpleNamespace(portrait="tb.1.abc", user_id=100, user_name="alice")
        collector._record(store, events, user_a, 1000, "post")
        collector._record(store, events, user_b, 1001, "post")
        self.assertEqual(len(store), 1)
        self.assertIn("tb.1.abc", store)
        self.assertEqual(collector._alias_upgrades.get("uid:100"), "tb.1.abc")


class TestApiFixes(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        self.cfg = AppConfig(
            tieba=TiebaConfig(max_concurrency=4, rate_limit_per_sec=500.0),
            llm=LLMConfig(provider="offline"),
            db_path=tmp / "a.db",
            output_dir=tmp / "out",
        )
        self.db = AnalyticsDatabase(self.cfg.db_path)
        self.client = TestClient(create_app(self.cfg))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_chinese_snapshot_export_header_is_ascii_safe(self) -> None:
        meta = ForumSnapshotMeta(
            snapshot_id="snap_显卡_01", forum_name="显卡", sampling_strategy="member_list",
            level_to_valid=1, total_sampled_users=1, valid_users=1,
        )
        self.db.save_forum_snapshot(meta, [_sample(1, {"X": 8})])
        res = self.client.get("/api/v1/snapshots/snap_显卡_01/export", params={"format": "json"})
        self.assertEqual(res.status_code, 200)
        header = res.headers["content-disposition"]
        header.encode("latin-1")  # must not raise
        self.assertIn("filename*=UTF-8''", header)

    def test_int_overflow_returns_422(self) -> None:
        huge = str((1 << 63) + 5)
        self.assertEqual(
            self.client.get("/api/v1/archive/events", params={"start_ts": huge}).status_code,
            422,
        )
        self.assertEqual(
            self.client.get("/api/v1/archive/users", params={"offset": huge}).status_code,
            422,
        )

    def test_slash_forum_delete_and_cache_only_counts(self) -> None:
        self.db.put_cache(
            "forum:fate/go|x", "forum", {"forum": "fate/go"}, ref_id=None
        )
        self.db.start_run("run:forum:forum:fate/go", "forum_composition", {"forum": "fate/go"})
        res = self.client.delete("/api/v1/maintenance/forums/fate/go")
        self.assertEqual(res.status_code, 200)
        counts = res.json()["counts"]
        self.assertGreater(counts.get("cache_entries", 0), 0)
        self.assertGreater(counts.get("runs", 0), 0)

    def test_missing_forum_delete_is_404(self) -> None:
        self.assertEqual(
            self.client.delete("/api/v1/maintenance/forums/never-existed").status_code, 404
        )


if __name__ == "__main__":
    unittest.main()