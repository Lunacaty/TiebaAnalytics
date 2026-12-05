"""Regression tests for the collector/cache audit (BUG-01/02/03/10/11/18)."""

from __future__ import annotations

import asyncio
import unittest
from dataclasses import dataclass, field

from tieba_analytics.collector.activity_history import (
    ActivityPeriod,
    ForumActivityHistoryCollector,
    temporal_activity_weight,
)
from tieba_analytics.collector.cache import _lock_key
from tieba_analytics.collector.cache import CollectionService
from tieba_analytics.collector.concurrency import fetch_pages, has_page_error
from tieba_analytics.collector.forum_collector import ForumCollector
from tieba_analytics.collector.gateway import TiebaGateway, UpstreamCollectionError
from tieba_analytics.config import TiebaConfig

from tests.test_activity_history import T0, FakeActivityClient


@dataclass
class _User:
    portrait: str = ""
    user_id: int = 0
    user_name: str = ""


class TestIdentityMultiHop(unittest.TestCase):
    """BUG-03(a): un:alice -> (uid:100, un:alice) -> (tb.1.aaa, uid:100)."""

    def test_multi_hop_collapses_to_one_entity(self) -> None:
        collector = ForumActivityHistoryCollector(gateway=None)  # type: ignore[arg-type]
        store: dict[str, dict] = {}
        events: list[dict] = []
        steps = [
            _User(user_name="alice"),
            _User(user_id=100, user_name="alice"),
            _User(portrait="tb.1.aaa", user_id=100),
        ]
        for i, user in enumerate(steps):
            collector._record(store, events, user, T0 + i, "post")

        self.assertEqual(list(store), ["tb.1.aaa"])
        # Older events keep their original key in the list but every one of
        # them resolves to the single canonical entity.
        self.assertEqual(
            {collector._resolve_identity(e["user_key"]) for e in events},
            {"tb.1.aaa"},
        )
        self.assertEqual(collector._resolve_identity("un:alice"), "tb.1.aaa")
        self.assertEqual(collector._resolve_identity("uid:100"), "tb.1.aaa")

    def test_alias_upgrade_recorded_across_periods(self) -> None:
        """BUG-03(b): an upgrade must be recorded even when the old key was in
        another period's bucket (here: not in the current store at all).
        """
        collector = ForumActivityHistoryCollector(gateway=None)  # type: ignore[arg-type]
        collector._record({}, [], _User(user_id=100, user_name="alice"), T0, "post")
        period2: dict[str, dict] = {}
        collector._record(period2, [], _User(portrait="tb.1.aaa", user_id=100), T0 + 10, "post")

        self.assertEqual(collector._alias_upgrades.get("uid:100"), "tb.1.aaa")
        self.assertEqual(collector._alias_upgrades.get("un:alice"), "tb.1.aaa")
        self.assertEqual(list(period2), ["tb.1.aaa"])


class TestPriorEventsNormalized(unittest.TestCase):
    """BUG-03(c): prior_events must be re-resolved after the alias table is fed."""

    def _collect(self, prior_events, client=None):
        cfg = TiebaConfig(max_concurrency=8, rate_limit_per_sec=500.0)
        periods = [
            ActivityPeriod("P1", T0, T0 + 1000),
            ActivityPeriod("P2", T0 + 1001, T0 + 2000),
        ]

        async def _run():
            factory = client or FakeActivityClient
            async with TiebaGateway(cfg, client_factory=factory) as gw:
                return await ForumActivityHistoryCollector(
                    gw
                ).collect_forum_activity_history(
                    "测试吧",
                    periods,
                    sort="create",
                    max_pages=10,
                    max_threads=100,
                    with_comments=True,
                    comment_limit=5,
                    max_users_per_period=50,
                    prior_events=prior_events,
                )

        return asyncio.run(_run())

    def test_prior_events_user_key_resolved_twice(self) -> None:
        # A restored event keyed by un:alice, whose uid/portrait upgrade is
        # discovered by a later event in the same restore pass.
        prior = [
            {
                "user_key": "un:alice", "user_id": 0, "portrait": "",
                "user_name": "alice", "ts": T0 + 1100, "kind": "post",
            },
            {
                "user_key": "uid:100", "user_id": 100, "portrait": "tb.1.aaa",
                "user_name": "alice", "ts": T0 + 1200, "kind": "post",
            },
        ]
        ds = self._collect(prior)
        keys = {e["user_key"] for e in ds.events if e["ts"] >= T0 + 1100 and e["ts"] <= T0 + 1200}
        self.assertEqual(keys, {"tb.1.aaa"})


class TestResumeDedup(unittest.TestCase):
    """BUG-11: a resumed scan must not double-count already-archived events."""

    def _collect(self, prior_events):
        cfg = TiebaConfig(max_concurrency=8, rate_limit_per_sec=500.0)
        periods = [
            ActivityPeriod("P1", T0, T0 + 1000),
            ActivityPeriod("P2", T0 + 1001, T0 + 2000),
        ]

        async def _run():
            async with TiebaGateway(cfg, client_factory=FakeActivityClient) as gw:
                return await ForumActivityHistoryCollector(
                    gw
                ).collect_forum_activity_history(
                    "测试吧",
                    periods,
                    sort="create",
                    max_pages=10,
                    max_threads=100,
                    with_comments=True,
                    comment_limit=5,
                    max_users_per_period=50,
                    prior_events=prior_events,
                )

        return asyncio.run(_run())

    def test_duplicate_events_do_not_inflate_weight(self) -> None:
        clean = self._collect(None)
        # Exactly the events the scan is about to produce again.
        prior = [dict(e) for e in clean.events]
        resumed = self._collect(prior)

        tuples = [(e["user_key"], int(e["ts"]), e["kind"]) for e in resumed.events]
        self.assertEqual(len(tuples), len(set(tuples)))
        self.assertEqual(len(resumed.events), len(clean.events))

        def _weights(ds):
            return {
                s.profile.canonical_key: s.weight
                for c in ds.cohorts
                for s in c.samples
            }

        self.assertEqual(_weights(resumed), _weights(clean))
        # The duplicate would have made u2's weight 1 + log2(2) = 2.0.
        self.assertAlmostEqual(_weights(resumed)["tb.1.act2"], 1.0)


class SoftErrClient(FakeActivityClient):
    """Returns a soft err on every get_threads call."""

    async def get_threads(self, fname, pn=1, rn=30, sort=6, is_good=False):
        res = await super().get_threads(fname, pn=pn, rn=rn, sort=sort, is_good=is_good)
        res.err = PermissionError("权限不足")
        return res


class TestSoftErrorPages(unittest.TestCase):
    """BUG-01: err-bearing results must not pass as normal empty pages."""

    def test_activity_history_raises_on_thread_err(self) -> None:
        cfg = TiebaConfig(max_concurrency=8, rate_limit_per_sec=500.0)

        async def _passthrough(fn, *args, **kwargs):
            # Mirror TiebaGateway.call: it consumes allow_soft_errors itself and
            # never forwards it to the client method being paginated.
            kwargs.pop("allow_soft_errors", None)
            return await fn(*args, **kwargs)

        async def _run():
            async with TiebaGateway(cfg, client_factory=SoftErrClient) as gw:
                gw.call = _passthrough  # simulate caller opt-in to soft errors
                return await ForumActivityHistoryCollector(
                    gw
                ).collect_forum_activity_history(
                    "受限吧",
                    [ActivityPeriod("P1", T0, T0 + 1000)],
                    sort="create",
                    max_pages=10,
                    max_threads=100,
                    with_comments=False,
                    max_users_per_period=10,
                )

        with self.assertRaises(UpstreamCollectionError):
            asyncio.run(_run())

    def test_fetch_pages_counts_err_as_failure(self) -> None:
        @dataclass
        class _Res:
            objs: list = field(default_factory=list)
            err: Exception | None = None
            has_more: bool = False
            page: object | None = None

        @dataclass
        class _Page:
            total_page: int = 3

        async def _fetch(pn: int):
            if pn == 1:
                return _Res(objs=[1, 2], page=_Page())
            return _Res(err=PermissionError("权限不足"), page=_Page())

        pages, failed = asyncio.run(fetch_pages(_fetch, max_pages=3))
        self.assertEqual(failed, 2)  # pages 2 and 3 errored, none admitted
        self.assertEqual(len(pages), 1)

        async def _fetch_first_err(pn: int):
            return _Res(err=PermissionError("权限不足"), page=_Page())

        pages, failed = asyncio.run(fetch_pages(_fetch_first_err, max_pages=3))
        self.assertEqual((pages, failed), ([], 1))
        self.assertTrue(has_page_error(_Res(err=RuntimeError("x"))))
        self.assertFalse(has_page_error(_Res()))

    def test_activity_history_does_not_register_empty_coverage(self) -> None:
        """A soft-errored crawl must never be archived as a covered window."""
        import tempfile
        from pathlib import Path

        from tieba_analytics.storage.database import AnalyticsDatabase

        cfg = TiebaConfig(max_concurrency=8, rate_limit_per_sec=500.0)
        with tempfile.TemporaryDirectory() as tmp:
            db = AnalyticsDatabase(Path(tmp) / "a.db")

            async def _run():
                async with TiebaGateway(cfg, client_factory=SoftErrClient) as gw:
                    service = CollectionService(db, gw)
                    with self.assertRaises(UpstreamCollectionError):
                        await service.activity_history(
                            "受限吧",
                            [ActivityPeriod("P1", T0, T0 + 1000)],
                            sort="create",
                            max_pages=10,
                            max_threads=100,
                            with_comments=False,
                            max_users_per_period=10,
                        )

            asyncio.run(_run())
            self.assertIsNone(db.get_activity_coverage("受限吧"))

    def test_forum_composition_refuses_err_pages(self) -> None:
        cfg = TiebaConfig(max_concurrency=8, rate_limit_per_sec=500.0)

        class _ErrMembers:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return None

            async def get_fid(self, fname):
                return 101

            async def get_member_users(self, fname, pn=1):
                @dataclass
                class _M:
                    objs: list = field(default_factory=list)
                    err: Exception | None = None
                    has_more: bool = False

                return _M(err=PermissionError("权限不足"))

        async def _passthrough(fn, *args, **kwargs):
            kwargs.pop("allow_soft_errors", None)  # consumed by gateway.call, not the client
            return await fn(*args, **kwargs)

        async def _run():
            async with TiebaGateway(cfg, client_factory=_ErrMembers) as gw:
                gw.call = _passthrough
                return await ForumCollector(gw).collect_forum_composition(
                    "受限吧", strategy="member_list", pages=1
                )

        with self.assertRaises(RuntimeError):
            asyncio.run(_run())


class TestLockKeyPeriodOrder(unittest.TestCase):
    """BUG-18: equivalent period lists must share one single-flight key."""

    def test_unsorted_periods_share_lock_key(self) -> None:
        p1 = ActivityPeriod("P1", T0, T0 + 1000)
        p2 = ActivityPeriod("P2", T0 + 1001, T0 + 2000)

        def _key(periods):
            return _lock_key(
                CollectionService.activity_history,
                (),
                {"forum_name": "F", "periods": periods},
            )

        self.assertEqual(_key([p2, p1]), _key([p1, p2]))
        self.assertEqual(_key([p1, p2]), _key((p1, p2)))


class TestPartialSampleBuffer(unittest.TestCase):
    """BUG-05: per-sample writes are buffered into batched executemany calls."""

    def test_batches_match_individual_writes(self) -> None:
        import tempfile
        from pathlib import Path

        from tieba_analytics.collector.cache import _PartialSampleBuffer
        from tieba_analytics.models import FollowForumRecord, ForumMemberSample, UserProfile
        from tieba_analytics.storage.database import AnalyticsDatabase

        samples = []
        for i in range(5):
            profile = UserProfile(user_id=i + 1, portrait=f"tb.1.b{i}", user_name=f"b{i}")
            samples.append(
                ForumMemberSample(
                    profile=profile,
                    target_forum_level=7,
                    followed_forums=[
                        FollowForumRecord(
                            user_key=profile.canonical_key, fname="X", level=8, exp=100
                        )
                    ],
                )
            )

        with tempfile.TemporaryDirectory() as tmp:
            db = AnalyticsDatabase(Path(tmp) / "b.db")
            # Reference: one batch write.
            db.add_partial_samples("run:ref", samples)
            ref = db.load_partial_samples("run:ref")
            # Buffered: flushed in pairs.
            buf = _PartialSampleBuffer(db, "run:buf", batch_size=2)
            for sample in samples:
                buf.add(sample)
            buf.flush()
            got = db.load_partial_samples("run:buf")

        def _norm(items):
            return sorted(
                (s.profile.canonical_key, s.target_forum_level, len(s.followed_forums))
                for s in items
            )

        self.assertEqual(_norm(got), _norm(ref))
        self.assertEqual(len(got), 5)

    def test_period_index_is_kept_per_bucket(self) -> None:
        import tempfile
        from pathlib import Path

        from tieba_analytics.collector.cache import _PartialSampleBuffer
        from tieba_analytics.models import ForumMemberSample, UserProfile
        from tieba_analytics.storage.database import AnalyticsDatabase

        def _sample(i: int) -> ForumMemberSample:
            return ForumMemberSample(
                profile=UserProfile(portrait=f"tb.1.p{i}", user_name=f"p{i}"),
                target_forum_level=1,
            )

        with tempfile.TemporaryDirectory() as tmp:
            db = AnalyticsDatabase(Path(tmp) / "p.db")
            buf = _PartialSampleBuffer(db, "run:p", batch_size=2)
            buf.add(_sample(0), 0)
            buf.add(_sample(1), 1)
            buf.add(_sample(2), 0)
            buf.flush()
            self.assertEqual(len(db.load_partial_samples("run:p", 0)), 2)
            self.assertEqual(len(db.load_partial_samples("run:p", 1)), 1)


class TestTemporalWeightReference(unittest.TestCase):
    def test_duplicate_timestamp_would_double(self) -> None:
        self.assertAlmostEqual(temporal_activity_weight([T0]), 1.0)
        self.assertAlmostEqual(temporal_activity_weight([T0, T0]), 2.0)


if __name__ == "__main__":
    unittest.main()
