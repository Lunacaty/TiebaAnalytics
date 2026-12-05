"""Regression tests for the second audit round (cache/snapshot/coverage)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
import sys

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from tieba_analytics.ai.llm_client import _extract_json_block
from tieba_analytics.analytics.history_stats import CohortData, analyze_history
from tieba_analytics.collector.activity_history import ActivityPeriod
from tieba_analytics.collector.cache import CollectionService
from tieba_analytics.config import AppConfig
from tieba_analytics.models import (
    FollowForumRecord,
    ForumMemberSample,
    ForumSnapshotMeta,
    UserProfile,
)
from tieba_analytics.storage.database import AnalyticsDatabase


def _profile(key: str, *, hidden: bool = False) -> UserProfile:
    return UserProfile(
        user_id=int(key.split("u")[-1]) if key.split("u")[-1].isdigit() else 1,
        portrait=key,
        user_name=key,
        follow_forums_hidden=hidden,
    )


class TestDatabaseAudit2(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db = AnalyticsDatabase(Path(self._tmp.name) / "a.db")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_hidden_state_not_sticky(self) -> None:
        p = _profile("tb.1.u7", hidden=True)
        self.db.save_profile_and_follows(p, [])
        p.follow_forums_hidden = False
        p.follow_forums_fetched = True
        self.db.save_profile_and_follows(p, [FollowForumRecord(user_key=p.canonical_key, fname="X", level=5)])
        loaded = self.db.load_profile_and_follows(p.canonical_key)
        self.assertIsNotNone(loaded)
        _, follows = loaded
        self.assertFalse(loaded[0].follow_forums_hidden)
        self.assertEqual(len(follows), 1)

    def test_coverage_ranges_disjoint_preserved(self) -> None:
        self.db.set_activity_coverage("F", "create", 1000, 2000, 50)
        self.db.set_activity_coverage("F", "create", 3000, 4000, 50)
        ranges = self.db.get_activity_ranges("F", "create")
        self.assertEqual(len(ranges), 2)  # disjoint retained

        # Adjacent (2001..2999) should merge all three into one interval.
        self.db.set_activity_coverage("F", "create", 2001, 2999, 50)
        ranges = self.db.get_activity_ranges("F", "create")
        self.assertEqual(len(ranges), 1)
        self.assertEqual((ranges[0]["start_ts"], ranges[0]["end_ts"]), (1000, 4000))

    def test_snapshot_follows_are_immutable(self) -> None:
        p = _profile("tb.1.u9")
        meta = ForumSnapshotMeta(
            snapshot_id="snap_imm", forum_name="A", sampling_strategy="member_list",
            level_to_valid=4, total_sampled_users=1, valid_users=1,
        )
        sample = ForumMemberSample(
            profile=p, target_forum_level=6,
            followed_forums=[FollowForumRecord(user_key=p.canonical_key, fname="X", level=6)],
        )
        self.db.save_forum_snapshot(meta, [sample])
        # Later a new collection adds Y for the same user.
        self.db.save_profile_and_follows(p, [FollowForumRecord(user_key=p.canonical_key, fname="Y", level=7)])
        _, loaded = self.db.load_forum_snapshot("snap_imm")
        names = {f.fname for f in loaded[0].followed_forums}
        self.assertEqual(names, {"X"})  # snapshot stays immutable

    def test_snapshot_detail_filters_privacy_and_level(self) -> None:
        p_hidden = _profile("tb.1.u11", hidden=True)
        p_low = _profile("tb.1.u12")
        meta = ForumSnapshotMeta(
            snapshot_id="snap_f", forum_name="A", sampling_strategy="member_list",
            level_to_valid=5, total_sampled_users=2, valid_users=2,
        )
        samples = [
            ForumMemberSample(profile=p_hidden, target_forum_level=6, privacy_hidden=True,
                              followed_forums=[FollowForumRecord(user_key=p_hidden.canonical_key, fname="Hidden", level=9)]),
            ForumMemberSample(profile=p_low, target_forum_level=6, privacy_hidden=False,
                              followed_forums=[FollowForumRecord(user_key=p_low.canonical_key, fname="Low", level=2)]),
        ]
        self.db.save_forum_snapshot(meta, samples)
        detail = self.db.get_snapshot_detail("snap_f")
        names = {r["fname"] for r in detail["top_followed_forums"]}
        self.assertNotIn("Hidden", names)
        self.assertNotIn("Low", names)


class TestEventRemap(unittest.TestCase):
    def test_event_with_resolved_key_loads_profile(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = AnalyticsDatabase(Path(tmp) / "e.db")
            p = _profile("tb.1.resolved")
            db.save_profile_and_follows(p, [FollowForumRecord(user_key=p.canonical_key, fname="X", level=6)])
            # Event carries the resolved user_key but an empty portrait.
            db.add_activity_events(
                "F",
                [{"user_key": "tb.1.resolved", "user_id": 42, "portrait": "", "user_name": "", "ts": 1700000000, "kind": "post"}],
            )
            service = CollectionService(db, gateway=None)  # type: ignore[arg-type]
            ds = service._dataset_from_events("F", [ActivityPeriod("P", 1600000000, 1800000000)], "create", 50)
            samples = ds.cohorts[0].samples
            self.assertEqual(len(samples), 1)
            self.assertFalse(samples[0].privacy_hidden)
            self.assertEqual({f.fname for f in samples[0].followed_forums}, {"X"})


class TestHistoryZeroAndJson(unittest.TestCase):
    def test_empty_cohort_similarity_zero(self) -> None:
        normal = CohortData(
            label="正常", member_count=2,
            samples=[
                ForumMemberSample(profile=_profile("tb.1.u1"), target_forum_level=5,
                                  followed_forums=[FollowForumRecord(user_key="tb.1.u1", fname="X", level=5)]),
                ForumMemberSample(profile=_profile("tb.1.u2"), target_forum_level=5,
                                  followed_forums=[FollowForumRecord(user_key="tb.1.u2", fname="X", level=5)]),
            ],
        )
        empty = CohortData(label="空", member_count=0, samples=[])
        report = analyze_history([normal, empty], forum_name="F", level_to_valid=1)
        self.assertEqual(report.similarity_to_overall[1], 0.0)

    def test_extract_json_multiple_fences(self) -> None:
        text = '```json\n{bad json}\n```\n```json\n{"ok": 1}\n```'
        self.assertEqual(_extract_json_block(text), {"ok": 1})


class TestOllamaDefault(unittest.TestCase):
    def test_ollama_local_base(self) -> None:
        import os
        old = {k: os.environ.get(k) for k in ("LLM_PROVIDER", "LLM_BASE_URL")}
        try:
            os.environ["LLM_PROVIDER"] = "ollama"
            os.environ.pop("LLM_BASE_URL", None)
            cfg = AppConfig.from_env(dotenv_path="__none__")
            self.assertIn("localhost", cfg.llm.base_url)
            self.assertTrue(cfg.llm.is_configured)
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


class TestTemporalWeight(unittest.TestCase):
    def test_burst_damped_vs_spread(self) -> None:
        from tieba_analytics.collector.activity_history import temporal_activity_weight

        base = 1_700_000_000
        window = 8 * 3600
        aligned = (base // window) * window + 100  # safely inside one window
        burst = [aligned + i for i in range(100)]  # 100 posts in seconds
        spread = [aligned + i * window for i in range(100)]  # one per 8h window
        w_burst = temporal_activity_weight(burst, window_hours=8)
        w_spread = temporal_activity_weight(spread, window_hours=8)
        self.assertLess(w_burst, 10.0)          # logarithmically damped
        self.assertGreater(w_spread, w_burst)   # sustained activity weighs more
        self.assertAlmostEqual(w_burst, 1 + 6.643856, places=3)


class TestSampleCaps(unittest.TestCase):
    def test_defaults_are_7000_and_member_cap_12000(self) -> None:
        import inspect

        from tieba_analytics.collector.activity_history import ForumActivityHistoryCollector
        from tieba_analytics.collector.forum_collector import ForumCollector
        from tieba_analytics.collector.history_collector import ForumHistoryCollector
        from tieba_analytics.config import DEFAULT_SAMPLE_CAP, MAX_MEMBER_SAMPLES

        self.assertEqual(DEFAULT_SAMPLE_CAP, 7000)
        self.assertEqual(MAX_MEMBER_SAMPLES, 12000)
        self.assertEqual(
            inspect.signature(ForumActivityHistoryCollector.collect_forum_activity_history)
            .parameters["max_users_per_period"].default,
            7000,
        )
        self.assertEqual(
            inspect.signature(ForumCollector.collect_forum_composition)
            .parameters["max_members"].default,
            7000,
        )
        self.assertIsNone(
            inspect.signature(ForumHistoryCollector.collect_forum_history)
            .parameters["sample_per_cohort"].default
        )

    def test_member_cap_samples_uniformly(self) -> None:
        import asyncio

        from tieba_analytics.collector.forum_collector import ForumCollector
        from tieba_analytics.collector.gateway import TiebaGateway
        from tieba_analytics.config import TiebaConfig
        from tests.mock_aiotieba import MockAioTiebaClient

        cfg = TiebaConfig(max_concurrency=8, rate_limit_per_sec=500.0)

        async def _run():
            async with TiebaGateway(cfg, client_factory=MockAioTiebaClient) as gw:
                return await ForumCollector(gw).collect_forum_composition(
                    "显卡", strategy="member_list", pages=1, level_to_out=4,
                    level_to_valid=4, max_members=10,
                )

        meta, samples = asyncio.run(_run())
        self.assertEqual(len(samples), 10)          # uniformly sampled down to cap
        self.assertEqual(meta.total_sampled_users, 10)


class TestResumeCheckpoints(unittest.TestCase):
    def test_run_and_partial_samples(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = AnalyticsDatabase(Path(tmp) / "r.db")
            db.start_run("run:test", "forum_composition", {"a": 1})
            p = _profile("tb.1.u1")
            sample = ForumMemberSample(
                profile=p, target_forum_level=5,
                followed_forums=[FollowForumRecord(user_key=p.canonical_key, fname="X", level=5)],
                weight=2.0,
            )
            db.add_partial_samples("run:test", [sample])
            loaded = db.load_partial_samples("run:test")
            self.assertEqual(len(loaded), 1)
            self.assertEqual(loaded[0].profile.canonical_key, "tb.1.u1")
            self.assertEqual({f.fname for f in loaded[0].followed_forums}, {"X"})
            self.assertEqual(loaded[0].weight, 2.0)
            db.finish_run("run:test")
            self.assertEqual(db.load_partial_samples("run:test"), [])
            self.assertEqual(db.get_run("run:test")["status"], "done")
            # Re-opening a finished run marks it running again.
            reopened = db.start_run("run:test", "forum_composition", {"a": 1})
            self.assertEqual(reopened["status"], "running")
            db.clear_run("run:test")

    def test_forum_collector_resumes_and_skips_existing(self) -> None:
        import asyncio

        from tieba_analytics.collector.forum_collector import ForumCollector
        from tieba_analytics.collector.gateway import TiebaGateway
        from tieba_analytics.config import TiebaConfig
        from tests.mock_aiotieba import MockAioTiebaClient

        cfg = TiebaConfig(max_concurrency=8, rate_limit_per_sec=500.0)
        existing_profile = UserProfile(portrait="tb.1.mock002", user_name="user_2", nick_name="学者样本2")
        existing = [
            ForumMemberSample(
                profile=existing_profile, target_forum_level=6,
                followed_forums=[FollowForumRecord(user_key="tb.1.mock002", fname="图拉丁", level=5)],
            )
        ]
        new_samples: list[ForumMemberSample] = []

        async def _run():
            async with TiebaGateway(cfg, client_factory=MockAioTiebaClient) as gw:
                return await ForumCollector(gw).collect_forum_composition(
                    "显卡", strategy="member_list", pages=1, level_to_out=4,
                    level_to_valid=4, max_members=7000,
                    existing_samples=existing, on_sample=new_samples.append,
                )

        meta, samples = asyncio.run(_run())
        keys = {s.profile.canonical_key for s in samples}
        self.assertIn("tb.1.mock002", keys)          # existing kept
        self.assertGreater(len(samples), 1)
        self.assertNotIn("tb.1.mock002", {s.profile.canonical_key for s in new_samples})
        self.assertEqual(meta.total_sampled_users, len(samples))


if __name__ == "__main__":
    unittest.main()
