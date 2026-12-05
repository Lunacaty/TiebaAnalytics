"""Tests for the collection service archive/cache reuse."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
import sys

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from tieba_analytics.collector.activity_history import ActivityPeriod, ForumActivityHistoryCollector
from tieba_analytics.collector.cache import CollectionService
from tieba_analytics.collector.gateway import TiebaGateway
from tieba_analytics.config import TiebaConfig
from tieba_analytics.storage.database import AnalyticsDatabase

from tests.test_activity_history import T0, FakeActivityClient
from tests.test_history import FakePagedClient


class CountingPagedClient(FakePagedClient):
    def __init__(self) -> None:
        super().__init__(total_pages=3, per_page=5)
        self.member_calls = 0

    async def get_member_users(self, fname, pn=1):
        self.member_calls += 1
        return await super().get_member_users(fname, pn=pn)


class CountingActivityClient(FakeActivityClient):
    def __init__(self) -> None:
        super().__init__()
        self.thread_calls = 0

    async def get_threads(self, fname, pn=1, rn=30, sort=6, is_good=False):
        self.thread_calls += 1
        return await super().get_threads(fname, pn=pn, rn=rn, sort=sort, is_good=is_good)


class TestCollectionCache(unittest.TestCase):
    def test_forum_composition_reuse(self) -> None:
        cfg = TiebaConfig(max_concurrency=8, rate_limit_per_sec=500.0)
        with tempfile.TemporaryDirectory() as tmp:
            db = AnalyticsDatabase(Path(tmp) / "cache.db")
            client = CountingPagedClient()

            async def _run():
                async with TiebaGateway(cfg, client_factory=lambda: client) as gw:
                    service = CollectionService(db, gw)
                    meta1, _ = await service.forum_composition(
                        "历史吧", strategy="member_list", pages=1, level_to_out=1,
                        level_to_valid=1, max_members=10,
                    )
                    first_calls = client.member_calls
                    meta2, _ = await service.forum_composition(
                        "历史吧", strategy="member_list", pages=1, level_to_out=1,
                        level_to_valid=1, max_members=10,
                    )
                    return meta1, meta2, first_calls, client.member_calls

            meta1, meta2, first_calls, after_calls = asyncio.run(_run())
            self.assertGreater(first_calls, 0)
            self.assertEqual(meta1.snapshot_id, meta2.snapshot_id)  # reused
            self.assertEqual(first_calls, after_calls)  # no new requests

    def test_forum_refresh_forces_recollect(self) -> None:
        cfg = TiebaConfig(max_concurrency=8, rate_limit_per_sec=500.0)
        with tempfile.TemporaryDirectory() as tmp:
            db = AnalyticsDatabase(Path(tmp) / "cache.db")
            client = CountingPagedClient()

            async def _run():
                async with TiebaGateway(cfg, client_factory=lambda: client) as gw:
                    service = CollectionService(db, gw)
                    await service.forum_composition("历史吧", pages=1, level_to_out=1, level_to_valid=1, max_members=5)
                    first = client.member_calls
                    await service.forum_composition(
                        "历史吧", pages=1, level_to_out=1, level_to_valid=1, max_members=5, refresh=True
                    )
                    return first, client.member_calls

            first, second = asyncio.run(_run())
            self.assertGreater(second, first)  # refresh triggered new crawl

    def test_activity_archive_reuse(self) -> None:
        cfg = TiebaConfig(max_concurrency=8, rate_limit_per_sec=500.0)
        with tempfile.TemporaryDirectory() as tmp:
            db = AnalyticsDatabase(Path(tmp) / "cache.db")
            client = CountingActivityClient()
            periods = [
                ActivityPeriod("P1", T0, T0 + 1000),
                ActivityPeriod("P2", T0 + 1001, T0 + 2000),
            ]

            async def _run():
                async with TiebaGateway(cfg, client_factory=lambda: client) as gw:
                    service = CollectionService(db, gw)
                    ds1 = await service.activity_history(
                        "测试吧", periods, sort="create", max_pages=10, max_threads=100,
                        with_comments=True, comment_limit=5, max_users_per_period=50,
                    )
                    first_calls = client.thread_calls
                    ds2 = await service.activity_history(
                        "测试吧", periods, sort="create", max_pages=10, max_threads=100,
                        with_comments=True, comment_limit=5, max_users_per_period=50,
                    )
                    return ds1, ds2, first_calls, client.thread_calls

            ds1, ds2, first_calls, after_calls = asyncio.run(_run())
            self.assertGreater(first_calls, 0)
            self.assertEqual(first_calls, after_calls)  # second call served from archive
            self.assertEqual([c.member_count for c in ds1.cohorts], [c.member_count for c in ds2.cohorts])
            self.assertIn("复用已归档", ds2.note)
            coverage = db.get_activity_coverage("测试吧")
            self.assertIsNotNone(coverage)
            self.assertEqual(coverage["coverage_start_ts"], T0)
            self.assertEqual(coverage["coverage_end_ts"], T0 + 2000)

    def test_non_contiguous_periods_not_cached_as_continuous(self) -> None:
        cfg = TiebaConfig(max_concurrency=8, rate_limit_per_sec=500.0)
        with tempfile.TemporaryDirectory() as tmp:
            db = AnalyticsDatabase(Path(tmp) / "cache.db")
            client = CountingActivityClient()
            periods = [
                ActivityPeriod("P1", T0, T0 + 1000),
                ActivityPeriod("P3", T0 + 3000, T0 + 4000),
            ]

            async def _run():
                async with TiebaGateway(cfg, client_factory=lambda: client) as gw:
                    service = CollectionService(db, gw)
                    return await service.activity_history(
                        "断续吧", periods, sort="create", max_pages=10, max_threads=100,
                        with_comments=False, max_users_per_period=50,
                    )

            asyncio.run(_run())
            # Disjoint windows must NOT be recorded as one continuous coverage.
            self.assertIsNone(db.get_activity_coverage("断续吧"))


class FailingFollowClient(FakePagedClient):
    """Fails follow-lookups for chosen uids, then aborts mid-run on demand."""

    def __init__(self, total_pages: int = 3, per_page: int = 5) -> None:
        super().__init__(total_pages=total_pages, per_page=per_page)
        self.fail_ids: set[int] = set()
        self.abort_on: int | None = None

    async def get_follow_forums(self, id_, pn=1, rn=50):
        if self.abort_on is not None and str(id_) == str(self.abort_on):
            raise asyncio.CancelledError()
        if int(id_) in self.fail_ids:
            raise RuntimeError("boom")
        return await super().get_follow_forums(id_, pn=pn, rn=rn)


class TestMemberHistoryResume(unittest.TestCase):
    """BUG-02: a partial failure in an early batch must survive the resume."""

    def test_resume_keeps_truncated_and_skips_cache(self) -> None:
        cfg = TiebaConfig(max_concurrency=4, rate_limit_per_sec=500.0)
        with tempfile.TemporaryDirectory() as tmp:
            db = AnalyticsDatabase(Path(tmp) / "cache.db")
            client = FailingFollowClient()

            # Cohort 1 = oldest five = hist010..hist014 (uids 70010..70014).
            # BUG-02 trigger: it loses 3 of 5 members (sampled=2 > 0), so the old
            # `sampled == 0` heuristic alone would not have flagged it.
            client.fail_ids = {70012, 70013, 70014}
            client.abort_on = 70007  # then the run dies inside cohort 2

            async def _first():
                async with TiebaGateway(cfg, client_factory=lambda: client) as gw:
                    service = CollectionService(db, gw)
                    with self.assertRaises(asyncio.CancelledError):
                        await service.member_history(
                            "断层吧", cohorts=3, sample_per_cohort=5, max_pages=500,
                        )
                    # Batch 1 finished with 5/5 failures; the run is still resumable.
                    return service

            service = asyncio.run(_first())
            key = "member_history:断层吧|c3|s5|p500|f5"
            run = db.get_run(f"run:{key}")
            self.assertIsNotNone(run)
            self.assertEqual(run["status"], "running")
            cursor = json.loads(run["cursor_json"])
            self.assertTrue(cursor["truncated"])  # BUG-02: failure is persisted

            client.fail_ids = set()
            client.abort_on = None

            async def _resume():
                async with TiebaGateway(cfg, client_factory=lambda: client) as gw:
                    return await CollectionService(db, gw).member_history(
                        "断层吧", cohorts=3, sample_per_cohort=5, max_pages=500,
                    )

            ds = asyncio.run(_resume())
            # C-01 修复：断点续采重跑失败的批次（本轮已全部成功）后必须完结
            # 并写入长期缓存——truncated 不再从历史游标粘滞，否则任务永远
            # 卡在 running 且每次续采都白拉全量成员页。
            self.assertFalse(ds.truncated)
            self.assertIsNotNone(db.get_cache(key))
            self.assertEqual(db.get_run(f"run:{key}")["status"], "done")

    def test_page_capped_run_is_cached(self) -> None:
        """BUG-10: a max_pages cut-off is normal coverage, so caching is allowed."""
        cfg = TiebaConfig(max_concurrency=4, rate_limit_per_sec=500.0)
        with tempfile.TemporaryDirectory() as tmp:
            db = AnalyticsDatabase(Path(tmp) / "cache.db")

            async def _run():
                client = FakePagedClient(total_pages=600, per_page=5)
                async with TiebaGateway(cfg, client_factory=lambda: client) as gw:
                    return await CollectionService(db, gw).member_history(
                        "大吧", cohorts=2, sample_per_cohort=3, max_pages=2,
                    )

            ds = asyncio.run(_run())
            self.assertTrue(ds.page_capped)
            self.assertFalse(ds.truncated)
            key = "member_history:大吧|c2|s3|p2|f5"
            entry = db.get_cache(key)
            self.assertIsNotNone(entry)
            payload = json.loads(entry["payload_json"])
            self.assertTrue(payload["page_capped"])
            self.assertFalse(payload["truncated"])

class TestGeometricCenter(unittest.TestCase):
    def test_center_is_nearest_to_centroid(self) -> None:
        from tieba_analytics.analytics.affinity import geometric_center

        coords = {"A": [0.0, 0.0], "B": [1.0, 0.0], "C": [10.0, 10.0]}
        # centroid ≈ (3.67, 3.33); B is nearest among A/B/C
        self.assertIn(geometric_center(coords), ("A", "B"))


if __name__ == "__main__":
    unittest.main()
