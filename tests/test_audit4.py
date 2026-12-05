"""Regression tests for the fourth audit (86dfcc0)."""

from __future__ import annotations

import math
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from tieba_analytics.analytics.affinity import analyze_affinity, axis_projection, build_composition_table
from tieba_analytics.analytics.forum_stats import analyze_forum_snapshot, compare_forum_snapshots
from tieba_analytics.analytics.metrics import (
    descriptive_stats,
    gini_coefficient,
    herfindahl_index,
    pielou_evenness,
)
from tieba_analytics.analytics.user_stats import analyze_user_dataset
from tieba_analytics.api.app import create_app
from tieba_analytics.config import AppConfig, LLMConfig, TiebaConfig
from tieba_analytics.models import (
    FollowForumRecord,
    ForumMemberSample,
    ForumSnapshotMeta,
    UserDataset,
    UserProfile,
    UserRelationRecord,
)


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


class TestAxisCoverage(unittest.TestCase):
    def test_axis_uses_member_coverage(self) -> None:
        samples = {
            "A": [_sample(1, {"X": 8, "Y": 8}), _sample(2, {"X": 8})],
            "B": [_sample(3, {"Y": 8})],
        }
        table = build_composition_table(samples, level_to_valid=1)
        coords = axis_projection(table, ["X", "Y"])
        # 2/2 A members follow X, 1/1 B members follow Y.
        self.assertAlmostEqual(coords["A"][0], 1.0)
        self.assertAlmostEqual(coords["B"][1], 1.0)


class TestSocialCounts(unittest.TestCase):
    def test_relations_are_deduplicated(self) -> None:
        profile = UserProfile(user_id=1, portrait="tb.1.u1", user_name="u1")
        followings = [
            UserRelationRecord("tb.1.u1", 100 + i, f"tb.1.f{i}", f"f{i}", "following")
            for i in range(5)
        ]
        followers = [
            UserRelationRecord("tb.1.u1", 100 + i, f"tb.1.f{i}", f"f{i}", "follower")
            for i in range(5)
        ]
        report = analyze_user_dataset(
            UserDataset(profile=profile, followings=followings, followers=followers)
        )
        self.assertEqual(report.following_count, 5)
        self.assertEqual(report.follower_count, 5)
        self.assertAlmostEqual(report.reciprocity_rate, 1.0)


class TestCompareEmptySide(unittest.TestCase):
    def test_one_side_empty_jsd_is_one(self) -> None:
        meta_a = ForumSnapshotMeta("a", "A", sampling_strategy="member_list", level_to_valid=1,
                                   total_sampled_users=0, valid_users=0)
        meta_b = ForumSnapshotMeta("b", "B", sampling_strategy="member_list", level_to_valid=1,
                                   total_sampled_users=1, valid_users=1)
        rep_a = analyze_forum_snapshot(meta_a, [])
        rep_b = analyze_forum_snapshot(meta_b, [_sample(1, {"X": 8})])
        comp = compare_forum_snapshots(rep_a, rep_b)
        self.assertAlmostEqual(comp.jensen_shannon_divergence, 1.0)


class TestMetricsNonFinite(unittest.TestCase):
    def test_non_finite_inputs_are_filtered(self) -> None:
        values = [1.0, float("inf"), float("nan"), -1.0]
        self.assertTrue(math.isfinite(pielou_evenness(values)))
        self.assertTrue(math.isfinite(herfindahl_index(values)))
        self.assertTrue(math.isfinite(gini_coefficient(values)))
        stats = descriptive_stats(values)
        self.assertTrue(all(math.isfinite(v) for v in stats.values()))


class TestApiHardening(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        cfg = AppConfig(
            tieba=TiebaConfig(max_concurrency=4, rate_limit_per_sec=500.0),
            llm=LLMConfig(provider="offline"),
            db_path=tmp / "a.db",
            output_dir=tmp / "out",
        )
        self.client = TestClient(create_app(cfg))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_sql_binary_and_non_finite_are_json_safe(self) -> None:
        res = self.client.post(
            "/api/v1/maintenance/sql", json={"sql": "SELECT X'deadbeef' AS b, 1e999 AS f"}
        )
        self.assertEqual(res.status_code, 200)
        row = res.json()["rows"][0]
        self.assertEqual(row["b"], "deadbeef")
        self.assertIsNone(row["f"])

    def test_user_id_overflow_returns_400(self) -> None:
        res = self.client.post("/api/v1/collect/user", json={"identifier": "9999999999999999999"})
        self.assertEqual(res.status_code, 400)
        self.assertEqual(
            self.client.post("/api/v1/collect/user", json={"identifier": "0"}).status_code, 400
        )

    def test_family_precheck_before_network(self) -> None:
        res = self.client.post("/api/v1/collect/family", json={"center_forum": "显卡"})
        self.assertEqual(res.status_code, 400)

    def test_openapi_contains_bearer_scheme_when_enabled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AppConfig(
                tieba=TiebaConfig(), llm=LLMConfig(provider="offline"),
                db_path=Path(tmp) / "b.db", output_dir=Path(tmp), api_token="t",
            )
            app = create_app(cfg)
            client = TestClient(app)
            spec = client.get("/openapi.json").json()
            self.assertIn("bearerAuth", spec["components"]["securitySchemes"])
            self.assertIn({"bearerAuth": []}, spec["paths"]["/api/v1/archive/stats"]["get"]["security"])


class TestReplyTruncation(unittest.TestCase):
    def test_natural_last_page_is_not_truncated(self) -> None:
        import asyncio
        from types import SimpleNamespace

        from tieba_analytics.collector.activity_history import (
            ActivityPeriod,
            ForumActivityHistoryCollector,
        )

        class FakeClient:
            async def get_posts(self, tid, pn=1, rn=30, sort=1, with_comments=False,
                                comment_rn=4, only_thread_author=False):
                return SimpleNamespace(
                    objs=[SimpleNamespace(create_time=2_000_000_000 + pn, user=None, comments=[])],
                    has_more=pn < 3,
                    page=SimpleNamespace(total_page=3),
                )

        class FakeGateway:
            client = FakeClient()

            async def call(self, fn, *args, **kwargs):
                return await fn(*args, **kwargs)

        collector = ForumActivityHistoryCollector(FakeGateway())  # type: ignore[arg-type]
        thread = SimpleNamespace(tid=1, reply_num=3, last_time=2_000_000_003)
        counted, truncated = asyncio.run(
            collector._collect_thread_replies(
                thread,
                [ActivityPeriod("P", 1_999_000_000, 2_100_000_000)],
                [dict()],
                [],
                with_comments=False,
                comment_limit=1,
                max_reply_pages=3,
                rn=30,
            )
        )
        self.assertEqual(counted, 3)
        self.assertFalse(truncated)


if __name__ == "__main__":
    unittest.main()