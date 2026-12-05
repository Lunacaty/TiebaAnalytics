"""Regression tests for the third audit round (bb9e55d)."""

from __future__ import annotations

import asyncio
import math
import tempfile
import unittest
from pathlib import Path

from tieba_analytics.analytics.affinity import analyze_affinity, build_composition_table
from tieba_analytics.analytics.history_stats import analyze_history
from tieba_analytics.analytics.metrics import benjamini_hochberg_fdr, chi2_two_proportions
from tieba_analytics.analytics.history_stats import CohortData
from tieba_analytics.collector.activity_history import (
    ActivityPeriod,
    ForumActivityHistoryCollector,
    build_periods,
)
from tieba_analytics.collector.cache import CollectionService
from tieba_analytics.collector.concurrency import run_bounded
from tieba_analytics.config import AppConfig, LLMConfig
from tieba_analytics.models import (
    FollowForumRecord,
    ForumMemberSample,
    ForumSnapshotMeta,
    UserProfile,
)
from tieba_analytics.storage.database import AnalyticsDatabase


def _sample(idx: int, forums: dict[str, int], *, weight: float = 1.0) -> ForumMemberSample:
    profile = UserProfile(user_id=idx, portrait=f"tb.1.u{idx}", user_name=f"u{idx}")
    return ForumMemberSample(
        profile=profile,
        target_forum_level=8,
        followed_forums=[
            FollowForumRecord(user_key=profile.canonical_key, fname=n, level=lv)
            for n, lv in forums.items()
        ],
        weight=weight,
    )


class TestSortReplyRemoved(unittest.TestCase):
    def test_reply_sort_rejected(self) -> None:
        async def _run():
            return await ForumActivityHistoryCollector(gateway=None).collect_forum_activity_history(  # type: ignore[arg-type]
                "F", [ActivityPeriod("P", 1, 2)], sort="reply"
            )

        with self.assertRaises(ValueError):
            asyncio.run(_run())


class TestPeriodsEdge(unittest.TestCase):
    def test_tiny_span_no_inverted_period(self) -> None:
        periods = build_periods("2024-01-01", "2024-01-01", 8)
        self.assertTrue(periods)
        for p in periods:
            self.assertLessEqual(p.start_ts, p.end_ts)


class TestWeightZero(unittest.TestCase):
    def test_zero_weight_excluded(self) -> None:
        heavy = _sample(1, {"X": 8}, weight=0.0)
        normal = _sample(2, {"X": 8})
        table = build_composition_table({"A": [heavy, normal]}, level_to_valid=1)
        self.assertEqual(float(table.valid_members[0]), 1.0)

    def test_duplicate_follow_not_double_counted(self) -> None:
        profile = UserProfile(user_id=9, portrait="tb.1.u9", user_name="u9")
        dup = ForumMemberSample(
            profile=profile,
            target_forum_level=8,
            followed_forums=[
                FollowForumRecord(user_key="tb.1.u9", fname="X", level=8),
                FollowForumRecord(user_key="tb.1.u9", fname="X", level=3),
            ],
        )
        table = build_composition_table({"A": [dup]}, level_to_valid=1)
        jx = table.contexts.index("X")
        self.assertEqual(float(table.counts[0, jx]), 1.0)
        self.assertLessEqual(float(table.counts[0, jx]), float(table.valid_members[0]))


class TestAxisSurvivesThreshold(unittest.TestCase):
    def test_tiny_axis_kept(self) -> None:
        samples = {f"F{i}": [_sample(i, {"Big": 8, "Tiny": 8})] for i in range(4)}
        report = analyze_affinity(
            samples, level_to_valid=1, axes=["Tiny"], min_component_share=0.9
        )
        self.assertIn("Tiny", report.axes)


class TestJsdAndFdr(unittest.TestCase):
    def test_chi2_none_for_fisher(self) -> None:
        chi2, p = chi2_two_proportions(1, 5, 0, 5)
        self.assertIsNone(chi2)
        self.assertGreaterEqual(p, 0.0)

    def test_fdr_nan_preserved(self) -> None:
        q = benjamini_hochberg_fdr([0.01, float("nan"), 0.2])
        self.assertTrue(math.isnan(q[1]))
        self.assertFalse(math.isnan(q[0]))

    def test_bhattacharyya_empty_pair(self) -> None:
        samples = {"A": [_sample(1, {})], "B": [_sample(2, {})]}
        report = analyze_affinity(samples, level_to_valid=1)
        pair = report.pairwise[0]
        self.assertEqual(pair.bhattacharyya, 0.0)


class TestHistoryCoverage(unittest.TestCase):
    def test_coverage_is_member_coverage(self) -> None:
        # 2 of 4 sampled members follow X -> 50% member coverage (not 100% share).
        cohort_a = [_sample(i, {"X": 8}) for i in range(2)] + [_sample(i, {"Y": 8}) for i in range(2, 4)]
        cohort_b = [_sample(i, {"X": 8}) for i in range(4)]
        report = analyze_history(
            [
                CohortData(label="A", member_count=4, samples=cohort_a),
                CohortData(label="B", member_count=4, samples=cohort_b),
            ],
            forum_name="F",
            level_to_valid=1,
        )
        ix = report.contexts.index("X")
        self.assertAlmostEqual(report.timeline[0][ix], 0.5, places=4)
        self.assertAlmostEqual(report.timeline[1][ix], 1.0, places=4)
        # Share-based metrics stay separate from coverage.
        item = next(d for d in report.rising + report.declining if d["forum"] == "X")
        self.assertIn("first_share", item)

    def test_trend_skips_empty_cohorts(self) -> None:
        cohorts = [
            CohortData(label="A", member_count=2, samples=[_sample(i, {"X": 8}) for i in range(2)]),
            CohortData(label="B", member_count=0, samples=[]),
            CohortData(label="C", member_count=2, samples=[_sample(i, {"Y": 8}) for i in range(2)]),
        ]
        report = analyze_history(cohorts, forum_name="F", level_to_valid=1)
        rising = {d["forum"]: d["delta"] for d in report.rising}
        self.assertGreater(rising.get("Y", -1), 0)


class TestConcurrency(unittest.IsolatedAsyncioTestCase):
    async def test_run_bounded_sliding_window(self) -> None:
        seen = 0
        peak = 0

        async def worker(item: int) -> int:
            nonlocal seen, peak
            seen += 1
            peak = max(peak, seen)
            await asyncio.sleep(0.01)
            seen -= 1
            return item

        out = await run_bounded(range(20), worker, limit=4)
        self.assertEqual(out, list(range(20)))
        self.assertLessEqual(peak, 4)

    async def test_run_bounded_isolates_failure(self) -> None:
        async def worker(item: int) -> int:
            if item == 2:
                raise RuntimeError("boom")
            return item

        out = await run_bounded(range(4), worker, limit=2)
        self.assertEqual(out, [0, 1, None, 3])


class TestConfigFixes(unittest.TestCase):
    def test_provider_case_insensitive(self) -> None:
        self.assertFalse(LLMConfig(provider="OFFLINE").is_configured)

    def test_loopback_hostname_exact(self) -> None:
        self.assertFalse(LLMConfig(provider="openai_compatible", base_url="https://evil-localhost.com/v1").is_configured)
        self.assertTrue(LLMConfig(provider="openai_compatible", base_url="http://[::1]:8000/v1").is_configured)

    def test_env_example_base_url_blank(self) -> None:
        text = (Path(__file__).resolve().parent.parent / ".env.example").read_text(encoding="utf-8")
        self.assertIn("LLM_BASE_URL=\n", text)


class TestSnapshotWeightRoundtrip(unittest.TestCase):
    def test_weight_persisted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = AnalyticsDatabase(Path(tmp) / "w.db")
            meta = ForumSnapshotMeta(
                snapshot_id="snap_w", forum_name="A", sampling_strategy="member_list",
                level_to_valid=4, total_sampled_users=1, valid_users=1,
            )
            db.save_forum_snapshot(meta, [_sample(1, {"X": 8}, weight=3.5)])
            _, samples = db.load_forum_snapshot("snap_w")
            self.assertAlmostEqual(samples[0].weight, 3.5)


class TestDeleteForumClearsCoverage(unittest.TestCase):
    def test_delete_forum_clears_ranges(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = AnalyticsDatabase(Path(tmp) / "d.db")
            db.set_activity_coverage("F", "create", 1000, 2000, 50)
            self.assertTrue(db.get_activity_ranges("F", "create"))
            db.delete_forum("F")
            self.assertEqual(db.get_activity_ranges("F", "create"), [])


class TestCoverageMergeByDepth(unittest.TestCase):
    def test_interleaved_depths_merge(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = AnalyticsDatabase(Path(tmp) / "c.db")
            db.set_activity_coverage("F", "create", 100, 300, 50, with_comments=1, comment_limit=10)
            db.set_activity_coverage("F", "create", 150, 200, 50, with_comments=0)
            db.set_activity_coverage("F", "create", 250, 400, 50, with_comments=1, comment_limit=10)
            ranges = [r for r in db.get_activity_ranges("F", "create") if int(r["with_comments"]) == 1]
            self.assertEqual(len(ranges), 1)
            self.assertEqual((ranges[0]["start_ts"], ranges[0]["end_ts"]), (100, 400))


class TestCsvSafety(unittest.TestCase):
    def test_leading_whitespace_formula(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = AnalyticsDatabase(Path(tmp) / "s.db")
            self.assertEqual(db._csv_safe(" =1+1"), "' =1+1")
            self.assertEqual(db._csv_safe("ok"), "ok")


class TestServiceSingleFlight(unittest.IsolatedAsyncioTestCase):
    async def test_concurrent_same_key_serialized(self) -> None:
        from tieba_analytics.collector.cache import _serialized

        order: list[str] = []

        class Dummy:
            def __init__(self) -> None:
                self._locks: dict = {}

            @_serialized
            async def work(self, name: str) -> str:
                order.append("start")
                await asyncio.sleep(0.05)
                order.append("end")
                return name

        dummy = Dummy()
        results = await asyncio.gather(dummy.work("A"), dummy.work("A"))
        self.assertEqual(results, ["A", "A"])
        self.assertEqual(order, ["start", "end", "start", "end"])

    async def test_different_keys_run_concurrently(self) -> None:
        from tieba_analytics.collector.cache import _serialized

        order: list[str] = []

        class Dummy:
            def __init__(self) -> None:
                self._locks: dict = {}

            @_serialized
            async def work(self, name: str) -> str:
                order.append("start")
                await asyncio.sleep(0.05)
                order.append("end")
                return name

        dummy = Dummy()
        await asyncio.gather(dummy.work("A"), dummy.work("B"))
        self.assertEqual(order[:2], ["start", "start"])


if __name__ == "__main__":
    unittest.main()
