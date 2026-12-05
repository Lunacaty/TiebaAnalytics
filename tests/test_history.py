"""Tests for the approximate forum-composition history collector and analytics."""

from __future__ import annotations

import asyncio
import unittest
from dataclasses import dataclass, field

from tieba_analytics.analytics.history_stats import CohortData, analyze_history
from tieba_analytics.collector.gateway import TiebaGateway
from tieba_analytics.collector.history_collector import ForumHistoryCollector
from tieba_analytics.config import TiebaConfig
from tieba_analytics.models import FollowForumRecord, ForumMemberSample, UserProfile


# --------------------------------------------------------------------------- #
# Fake aiotieba client with a paginated member list
# --------------------------------------------------------------------------- #
@dataclass
class FakePage:
    total_page: int = 1
    has_more: bool = False


@dataclass
class FakeMember:
    portrait: str
    user_name: str
    level: int = 6


@dataclass
class FakeMemberUsers:
    objs: list[FakeMember]
    page: FakePage = field(default_factory=FakePage)


@dataclass
class FakeUser:
    user_id: int
    portrait: str
    user_name: str
    nick_name_new: str = ""
    tieba_uid: int = 0
    gender: str = "male"
    age: float = 3.0
    ip: str = "上海"
    sign: str = ""
    post_num: int = 10
    thread_num: int = 2
    fan_num: int = 5
    follow_num: int = 8
    forum_num: int = 5
    is_vip: bool = False


@dataclass
class FakeHomepage:
    user: FakeUser


@dataclass
class FakeFollowForum:
    fid: int
    fname: str
    level: int
    exp: int


@dataclass
class FakeFollowForums:
    objs: list[FakeFollowForum]
    has_more: bool = False
    err: Exception | None = None


class _SoftErr(Exception):
    """Stands in for an aiotieba soft error object (e.g. "权限不足")."""


class FakePagedClient:
    """15 members across 3 pages; composition drifts from X (old) to Y (new)."""

    def __init__(self, total_pages: int = 3, per_page: int = 5) -> None:
        self.total_pages = total_pages
        self.per_page = per_page
        self._follows: dict[str, list[FakeFollowForum]] = {}
        total = total_pages * per_page
        for i in range(total):
            portrait = f"tb.1.hist{i:03d}"
            if i < per_page:  # page 1 = newest -> Y
                follows = [FakeFollowForum(1, "Y", 8, 100)]
            elif i < 2 * per_page:  # middle -> X and Y
                follows = [FakeFollowForum(2, "X", 8, 100), FakeFollowForum(1, "Y", 7, 80)]
            else:  # oldest -> X
                follows = [FakeFollowForum(2, "X", 9, 120)]
            self._follows[portrait] = follows

    async def __aenter__(self) -> "FakePagedClient":
        return self

    async def __aexit__(self, *args) -> None:
        return None

    def _member(self, i: int) -> FakeMember:
        return FakeMember(portrait=f"tb.1.hist{i:03d}", user_name=f"hist{i}", level=6)

    async def get_member_users(self, fname: str, pn: int = 1) -> FakeMemberUsers:
        start = (pn - 1) * self.per_page
        total = self.total_pages * self.per_page
        end = min(start + self.per_page, total)
        objs = [self._member(i) for i in range(start, end)]
        return FakeMemberUsers(objs=objs, page=FakePage(total_page=self.total_pages, has_more=pn < self.total_pages))

    async def get_homepage(self, id_: str | int, pn: int = 1) -> FakeHomepage:
        portrait = str(id_)
        idx = int(portrait.rsplit("hist", 1)[-1]) if "hist" in portrait else 0
        return FakeHomepage(
            user=FakeUser(user_id=70000 + idx, portrait=portrait, user_name=f"hist{idx}", nick_name_new=f"样本{idx}")
        )

    async def get_follow_forums(self, id_: str | int, pn: int = 1, rn: int = 50) -> FakeFollowForums:
        if isinstance(id_, int):
            portrait = f"tb.1.hist{id_ - 70000:03d}"
        else:
            portrait = str(id_)
        return FakeFollowForums(objs=self._follows.get(portrait, []), has_more=False)


# --------------------------------------------------------------------------- #
# Tests
# --------------------------------------------------------------------------- #
class TestHistoryAnalytics(unittest.TestCase):
    def _cohort(self, label: str, follows: dict[str, int], n: int = 5) -> CohortData:
        samples = []
        for i in range(n):
            profile = UserProfile(portrait=f"tb.1.{label}{i}", user_name=f"{label}{i}")
            samples.append(
                ForumMemberSample(
                    profile=profile,
                    target_forum_level=6,
                    followed_forums=[
                        FollowForumRecord(user_key=profile.canonical_key, fname=k, level=v, exp=v * 10)
                        for k, v in follows.items()
                    ],
                    privacy_hidden=False,
                )
            )
        return CohortData(label=label, member_count=n, samples=samples, sampled=n)

    def test_drift_and_rising_declining(self) -> None:
        cohorts = [
            self._cohort("第1批", {"X": 8}),
            self._cohort("第2批", {"X": 8, "Y": 8}),
            self._cohort("第3批", {"Y": 8}),
        ]
        report = analyze_history(cohorts, forum_name="测试吧", level_to_valid=1)
        self.assertEqual(report.cohort_labels, ["第1批", "第2批", "第3批"])
        self.assertEqual(len(report.drift), 2)
        self.assertIn("X", report.contexts)
        self.assertIn("Y", report.contexts)
        # Y should rise from oldest to newest
        rising = {item["forum"]: item["delta"] for item in report.rising}
        self.assertGreater(rising.get("Y", -1), 0.5)
        declining = {item["forum"]: item["delta"] for item in report.declining}
        self.assertLess(declining.get("X", 1), -0.5)

    def test_cohort_metadata(self) -> None:
        report = analyze_history([self._cohort("A", {"X": 5})], level_to_valid=1)
        self.assertEqual(report.cohort_member_counts, [5])
        self.assertEqual(report.cohort_sampled, [5])


class TestHistoryCollector(unittest.TestCase):
    def test_collect_and_order(self) -> None:
        cfg = TiebaConfig(max_concurrency=8, rate_limit_per_sec=500.0)

        async def _run():
            async with TiebaGateway(cfg, client_factory=FakePagedClient) as gw:
                collector = ForumHistoryCollector(gw)
                return await collector.collect_forum_history(
                    "历史吧", cohorts=3, sample_per_cohort=10, max_pages=500
                )

        ds = asyncio.run(_run())
        self.assertEqual(ds.total_pages, 3)
        self.assertEqual(ds.total_members_listed, 15)
        self.assertFalse(ds.truncated)
        self.assertEqual(len(ds.cohorts), 3)
        # each cohort sampled (per_page=5, cohorts=3 -> 5 members each)
        self.assertEqual(sum(c.sampled for c in ds.cohorts), 15)
        self.assertIn("未提供按时间查询成员", ds.note)
        # oldest cohort should be dominated by X, newest by Y
        oldest = ds.cohorts[0].samples
        newest = ds.cohorts[-1].samples
        oldest_names = {f.fname for s in oldest for f in s.followed_forums}
        newest_names = {f.fname for s in newest for f in s.followed_forums}
        self.assertIn("X", oldest_names)
        self.assertIn("Y", newest_names)

    def test_truncation_flag(self) -> None:
        cfg = TiebaConfig(max_concurrency=8, rate_limit_per_sec=500.0)

        async def _run():
            async with TiebaGateway(cfg, client_factory=lambda: FakePagedClient(total_pages=600, per_page=5)) as gw:
                collector = ForumHistoryCollector(gw)
                return await collector.collect_forum_history(
                    "大吧", cohorts=2, sample_per_cohort=3, max_pages=2
                )

        ds = asyncio.run(_run())
        # BUG-10: hitting max_pages is a normal coverage cap, NOT a failure.
        self.assertTrue(ds.page_capped)
        self.assertFalse(ds.truncated)
        self.assertEqual(ds.max_pages, 2)
        self.assertEqual(ds.total_pages, 600)
        self.assertIn("超过 2 页上限", ds.note)
        self.assertNotIn("页成员抓取失败", ds.note)

    def test_page_failure_sets_truncated_but_not_page_capped(self) -> None:
        """BUG-10/BUG-01: a failed member page is incomplete, not merely capped."""
        cfg = TiebaConfig(max_concurrency=8, rate_limit_per_sec=500.0)

        class _FlakyClient(FakePagedClient):
            def __init__(self) -> None:
                super().__init__(total_pages=3, per_page=5)

            async def get_member_users(self, fname: str, pn: int = 1):
                if pn == 2:
                    raise RuntimeError("boom")
                return await super().get_member_users(fname, pn=pn)

        async def _run():
            async with TiebaGateway(cfg, client_factory=_FlakyClient) as gw:
                return await ForumHistoryCollector(gw).collect_forum_history(
                    "抖动吧", cohorts=2, sample_per_cohort=2, max_pages=500
                )

        ds = asyncio.run(_run())
        self.assertTrue(ds.truncated)
        self.assertFalse(ds.page_capped)
        self.assertIn("抓取失败", ds.note)

    def test_soft_error_page_is_not_an_empty_page(self) -> None:
        """BUG-01: a res.err member page must never pass as a normal empty page."""
        cfg = TiebaConfig(max_concurrency=8, rate_limit_per_sec=500.0)

        class _ErrClient(FakePagedClient):
            def __init__(self) -> None:
                super().__init__(total_pages=2, per_page=5)
                self.err: Exception | None = None

            async def get_member_users(self, fname: str, pn: int = 1):
                res = await super().get_member_users(fname, pn=pn)
                res.err = self.err
                return res

        async def _passthrough(fn, *args, **kwargs):
            # Simulate a caller that opted into soft errors: the err-bearing
            # result reaches the collector instead of being raised by gateway.
            # TiebaGateway.call consumes this flag, so it must not reach the client.
            kwargs.pop("allow_soft_errors", None)
            return await fn(*args, **kwargs)

        async def _run():
            client = _ErrClient()
            client.err = _SoftErr("权限不足")
            async with TiebaGateway(cfg, client_factory=lambda: client) as gw:
                gw.call = _passthrough
                return await ForumHistoryCollector(gw).collect_forum_history(
                    "受限吧", cohorts=2, sample_per_cohort=2, max_pages=500
                )

        ds = asyncio.run(_run())
        self.assertTrue(ds.truncated)  # soft errors count as failures
        self.assertEqual(ds.total_members_listed, 0)
        self.assertIn("抓取失败", ds.note)


if __name__ == "__main__":
    unittest.main()
