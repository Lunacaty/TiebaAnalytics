"""Tests for the precise activity-based (calendar time) composition history."""

from __future__ import annotations

import asyncio
import unittest
from dataclasses import dataclass, field

from tieba_analytics.analytics.history_stats import analyze_history
from tieba_analytics.collector.activity_history import (
    ActivityPeriod,
    ForumActivityHistoryCollector,
    build_periods,
)
from tieba_analytics.collector.gateway import TiebaGateway
from tieba_analytics.config import TiebaConfig


T0 = 1700000000


# --------------------------------------------------------------------------- #
# Fake client: 3 threads across 2 periods, with replies and one comment
# --------------------------------------------------------------------------- #
@dataclass
class FPage:
    total_page: int = 1
    has_more: bool = False


@dataclass
class FUser:
    user_id: int
    portrait: str
    user_name: str
    nick_name_new: str = ""
    tieba_uid: int = 0
    gender: str = "male"
    age: float = 3.0
    ip: str = "北京"
    sign: str = ""
    post_num: int = 10
    thread_num: int = 2
    fan_num: int = 5
    follow_num: int = 8
    forum_num: int = 5
    is_vip: bool = False


@dataclass
class FThread:
    tid: int
    create_time: int
    last_time: int
    user: FUser
    reply_num: int = 0


@dataclass
class FThreads:
    objs: list[FThread]
    page: FPage = field(default_factory=FPage)
    has_more: bool = False


@dataclass
class FComment:
    create_time: int
    user: FUser


@dataclass
class FPost:
    create_time: int
    user: FUser
    comments: list[FComment] = field(default_factory=list)


@dataclass
class FPosts:
    objs: list[FPost]
    page: FPage = field(default_factory=FPage)
    has_more: bool = False


@dataclass
class FFollow:
    fid: int
    fname: str
    level: int
    exp: int


@dataclass
class FFollowForums:
    objs: list[FFollow]
    has_more: bool = False
    err: Exception | None = None


def _user(i: int) -> FUser:
    return FUser(user_id=80000 + i, portrait=f"tb.1.act{i}", user_name=f"act{i}", nick_name_new=f"用户{i}")


class FakeActivityClient:
    def __init__(self) -> None:
        u1, u2, u3, u4, u5, u6 = (_user(i) for i in range(1, 7))
        self.threads = [
            # P2 thread: author u1, reply by u2, comment by u3
            FThread(tid=1, create_time=T0 + 1500, last_time=T0 + 1600, user=u1, reply_num=1),
            # P1 thread: author u4, reply by u5
            FThread(tid=2, create_time=T0 + 200, last_time=T0 + 900, user=u4, reply_num=1),
            # P1 thread: author u6, no replies
            FThread(tid=3, create_time=T0 + 100, last_time=T0 + 100, user=u6, reply_num=0),
        ]
        self.posts = {
            1: [FPost(create_time=T0 + 1550, user=u2, comments=[FComment(T0 + 1555, u3)])],
            2: [FPost(create_time=T0 + 500, user=u5)],
        }
        self._users = {u.user_id: u for u in (u1, u2, u3, u4, u5, u6)}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    async def get_threads(self, fname, pn=1, rn=30, sort=6, is_good=False):
        if pn > 1:
            return FThreads(objs=[], page=FPage(total_page=1, has_more=False))
        ordered = sorted(self.threads, key=lambda t: (t.last_time if sort == 6 else t.create_time), reverse=True)
        return FThreads(objs=ordered, page=FPage(total_page=1, has_more=False))

    async def get_posts(self, tid, pn=1, rn=30, sort=1, only_thread_author=False, with_comments=False, comment_sort_by_agree=True, comment_rn=4):
        if pn > 1:
            return FPosts(objs=[], page=FPage(total_page=1, has_more=False))
        return FPosts(objs=list(self.posts.get(tid, [])), page=FPage(total_page=1, has_more=False))

    async def get_homepage(self, id_, pn=1):
        idx = int(id_) - 80000 if isinstance(id_, int) else int(str(id_).rsplit("act", 1)[-1])
        return type("H", (), {"user": self._users[80000 + idx]})()

    async def get_follow_forums(self, id_, pn=1, rn=50):
        uid = int(id_) if isinstance(id_, int) else 80000 + int(str(id_).rsplit("act", 1)[-1])
        # users 4,5,6 (P1) follow X; users 1,2,3 (P2) follow Y
        name = "X" if uid >= 80004 else "Y"
        return FFollowForums(objs=[FFollow(1, name, 8, 100)], has_more=False)


class TestBuildPeriods(unittest.TestCase):
    def test_split(self) -> None:
        periods = build_periods("2024-01-01", "2024-03-31", 3)
        self.assertEqual(len(periods), 3)
        self.assertLess(periods[0].start_ts, periods[0].end_ts)
        self.assertLess(periods[0].end_ts, periods[1].start_ts)
        self.assertIn("2024-01", periods[0].label)

    def test_bad_range(self) -> None:
        with self.assertRaises(ValueError):
            build_periods("2024-03-01", "2024-01-01", 2)


class FakeTwoPageClient:
    """Page 1 = all P2 threads, page 2 = all P1 threads (tests page localization)."""

    def __init__(self) -> None:
        u1, u2, u3, u4 = (_user(i) for i in range(1, 5))
        self.pages = {
            1: [
                FThread(tid=1, create_time=T0 + 1200, last_time=T0 + 1200, user=u1),
                FThread(tid=2, create_time=T0 + 1300, last_time=T0 + 1300, user=u2),
            ],
            2: [
                FThread(tid=3, create_time=T0 + 200, last_time=T0 + 200, user=u3),
                FThread(tid=4, create_time=T0 + 300, last_time=T0 + 300, user=u4),
            ],
        }
        self._users = {u.user_id: u for u in (u1, u2, u3, u4)}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    async def get_threads(self, fname, pn=1, rn=30, sort=6, is_good=False):
        objs = sorted(
            self.pages.get(pn, []),
            key=lambda t: (t.last_time if sort == 6 else t.create_time),
            reverse=True,
        )
        return FThreads(objs=objs, page=FPage(total_page=2, has_more=pn < 2))

    async def get_posts(self, tid, pn=1, rn=30, sort=1, only_thread_author=False, with_comments=False, comment_sort_by_agree=True, comment_rn=4):
        return FPosts(objs=[], page=FPage(total_page=1, has_more=False))

    async def get_homepage(self, id_, pn=1):
        idx = int(id_) - 80000 if isinstance(id_, int) else int(str(id_).rsplit("act", 1)[-1])
        return type("H", (), {"user": self._users[80000 + idx]})()

    async def get_follow_forums(self, id_, pn=1, rn=50):
        return FFollowForums(objs=[FFollow(1, "X", 8, 100)], has_more=False)


class TestActivityHistory(unittest.TestCase):
    def test_default_sort_is_publish_time(self) -> None:
        import inspect

        sig = inspect.signature(ForumActivityHistoryCollector.collect_forum_activity_history)
        self.assertEqual(sig.parameters["sort"].default, "create")

    def _collect(self, periods, sort="create"):
        cfg = TiebaConfig(max_concurrency=8, rate_limit_per_sec=500.0)

        async def _run():
            async with TiebaGateway(cfg, client_factory=FakeActivityClient) as gw:
                collector = ForumActivityHistoryCollector(gw)
                return await collector.collect_forum_activity_history(
                    "测试吧",
                    periods,
                    sort=sort,
                    max_pages=10,
                    max_threads=100,
                    with_comments=True,
                    comment_limit=5,
                    max_users_per_period=50,
                )

        return asyncio.run(_run())

    def test_period_assignment(self) -> None:
        periods = [
            ActivityPeriod("P1", T0, T0 + 1000),
            ActivityPeriod("P2", T0 + 1001, T0 + 2000),
        ]
        ds = self._collect(periods, sort="create")
        self.assertEqual(ds.threads_scanned, 3)
        self.assertEqual(ds.posts_scanned, 2)
        self.assertFalse(ds.truncated)
        self.assertEqual([c.label for c in ds.cohorts], ["P1", "P2"])
        self.assertEqual(ds.cohorts[0].member_count, 3)  # u4, u5, u6
        self.assertEqual(ds.cohorts[1].member_count, 3)  # u1, u2, u3

        report = analyze_history(ds.cohorts, forum_name="测试吧", level_to_valid=1, note=ds.note)
        self.assertIn("X", report.contexts)
        self.assertIn("Y", report.contexts)
        rising = {i["forum"]: i["delta"] for i in report.rising}
        declining = {i["forum"]: i["delta"] for i in report.declining}
        self.assertGreater(rising.get("Y", -1), 0.5)
        self.assertLess(declining.get("X", 1), -0.5)

    def test_window_before_earliest_is_empty(self) -> None:
        periods = [ActivityPeriod("很早", T0 - 5000, T0 - 4000)]
        ds = self._collect(periods, sort="create")
        self.assertEqual(ds.threads_scanned, 0)
        self.assertEqual([c.member_count for c in ds.cohorts], [0])

    def test_historical_window_locates_older_pages(self) -> None:
        """A past window lies on page 2 while page 1 is entirely newer."""
        cfg = TiebaConfig(max_concurrency=8, rate_limit_per_sec=500.0)

        async def _run():
            async with TiebaGateway(cfg, client_factory=FakeTwoPageClient) as gw:
                collector = ForumActivityHistoryCollector(gw)
                return await collector.collect_forum_activity_history(
                    "老吧",
                    [ActivityPeriod("P1", T0, T0 + 1000)],
                    sort="create",
                    max_pages=10,
                    max_threads=100,
                    with_comments=False,
                    max_users_per_period=10,
                )

        ds = asyncio.run(_run())
        self.assertEqual(ds.threads_scanned, 2)  # only page 2 (P1 threads)
        self.assertEqual(ds.cohorts[0].member_count, 2)  # u3, u4
        self.assertFalse(ds.truncated)


if __name__ == "__main__":
    unittest.main()
