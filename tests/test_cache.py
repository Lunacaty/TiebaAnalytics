"""Tests for the collection service archive/cache reuse."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
import sys

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from tieba_scholar.collector.activity_history import ActivityPeriod, ForumActivityHistoryCollector
from tieba_scholar.collector.cache import CollectionService
from tieba_scholar.collector.gateway import TiebaGateway
from tieba_scholar.config import TiebaConfig
from tieba_scholar.storage.database import ScholarDatabase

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
            db = ScholarDatabase(Path(tmp) / "cache.db")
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
            db = ScholarDatabase(Path(tmp) / "cache.db")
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
            db = ScholarDatabase(Path(tmp) / "cache.db")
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
            db = ScholarDatabase(Path(tmp) / "cache.db")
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


class TestGeometricCenter(unittest.TestCase):
    def test_center_is_nearest_to_centroid(self) -> None:
        from tieba_scholar.analytics.affinity import geometric_center

        coords = {"A": [0.0, 0.0], "B": [1.0, 0.0], "C": [10.0, 10.0]}
        # centroid ≈ (3.67, 3.33); B is nearest among A/B/C
        self.assertIn(geometric_center(coords), ("A", "B"))


if __name__ == "__main__":
    unittest.main()
