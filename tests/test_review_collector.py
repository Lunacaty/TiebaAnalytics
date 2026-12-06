"""Regression tests for code-review findings in the collector package.

BUG-02: JSONDecodeError (a ValueError subclass) skipped retries.
BUG-05: _extract_profile left blank portrait / negative user_id unnormalized.
BUG-06: _merge_identity did not strip portrait before picking the canonical key.
"""
from __future__ import annotations

import asyncio
import json
import unittest
from types import SimpleNamespace

from tieba_analytics.collector.gateway import TiebaGateway, UpstreamCollectionError
from tieba_analytics.collector.user_collector import UserCollector, _extract_profile
from tieba_analytics.models import UserDataset, UserProfile
from tieba_analytics.collector.activity_history import (
    ActivityPeriod,
    ForumActivityHistoryCollector,
)
from tieba_analytics.collector.cache import CollectionService, _lock_key
from tieba_analytics.collector.forum_collector import ForumCollector
from tieba_analytics.config import TiebaConfig
from tieba_analytics.models import FollowForumRecord, ForumMemberSample


def _run(coro):
    return asyncio.run(coro)


class TestBug02JsonDecodeRetried(unittest.TestCase):
    def test_transient_json_decode_error_is_retried(self) -> None:
        cfg = TiebaConfig(max_retries=1, rate_limit_per_sec=10000.0, request_timeout=5.0)
        calls = {"n": 0}

        async def flaky():
            calls["n"] += 1
            if calls["n"] == 1:
                raise json.JSONDecodeError("truncated upstream body", "", 0)
            return SimpleNamespace(err=None, ok="ok")

        async def run():
            async with TiebaGateway(cfg, client_factory=lambda: SimpleNamespace()) as gw:
                return await gw.call(flaky)

        res = _run(run())
        self.assertEqual(calls["n"], 2)
        self.assertEqual(res.ok, "ok")

    def test_exhausted_json_error_wrapped_as_upstream(self) -> None:
        cfg = TiebaConfig(max_retries=0, rate_limit_per_sec=10000.0, request_timeout=5.0)

        async def always_bad():
            raise json.JSONDecodeError("still truncated", "", 0)

        async def run():
            async with TiebaGateway(cfg, client_factory=lambda: SimpleNamespace()) as gw:
                return await gw.call(always_bad)

        with self.assertRaises(UpstreamCollectionError):
            _run(run())


class TestBug05ProfileNormalization(unittest.TestCase):
    def test_extract_profile_strips_and_clamps(self) -> None:
        p = _extract_profile(SimpleNamespace(user_id=-1, portrait="   ", user_name=" alice "))
        self.assertEqual(p.user_id, 0)
        self.assertEqual(p.portrait, "")
        self.assertEqual(p.user_name, "alice")

    def test_blank_homepage_triggers_fallback(self) -> None:
        class FakeClient:
            async def get_homepage(self, identifier, pn=1, allow_soft_errors=False):
                return SimpleNamespace(user=SimpleNamespace(portrait="   ", user_id=-1, user_name=""))

            async def get_user_info(self, identifier, allow_soft_errors=False):
                return SimpleNamespace(portrait="tb.1.real", user_id=12345, user_name="real")

            async def tieba_uid2user_info(self, uid, allow_soft_errors=False):
                return SimpleNamespace(portrait="should-not-be-used", user_id=9, user_name="x")

        class FakeGw:
            def __init__(self) -> None:
                self.client = FakeClient()

            async def call(self, fn, *a, **k):
                return await fn(*a, **k)

        profile = _run(UserCollector(FakeGw()).resolve_profile("12345"))
        self.assertEqual(profile.portrait, "tb.1.real")
        self.assertEqual(profile.user_id, 12345)
        self.assertTrue(profile.has_identity)


class TestNew02MemberListNormalized(unittest.TestCase):
    """NEW-02: member_list/rank_list 构造的 profile 必须与 _extract_profile 同样归一化。"""

    class _MemberClient:
        async def get_member_users(self, fname, pn=1):
            return SimpleNamespace(
                objs=[SimpleNamespace(portrait="   ", user_name="alice", nick_name="Alice", level=8)],
                err=None, has_more=False,
            )

        async def get_rank_users(self, fname, pn=1):
            return SimpleNamespace(
                objs=[SimpleNamespace(user_id=-5, portrait="  ", user_name="bob", nick_name="Bob", level=9)],
                err=None, has_more=False,
            )

    class _FakeGw:
        def __init__(self, client) -> None:
            self.client = client
            self.config = SimpleNamespace(max_concurrency=8)

        async def call(self, fn, *a, **k):
            return await fn(*a, **k)

    def test_member_list_blank_portrait_uses_user_name(self) -> None:
        collector = ForumCollector(self._FakeGw(self._MemberClient()))
        qualified, _ = _run(collector.sample_members("X", strategy="member_list", pages=1, level_to_out=1))
        self.assertEqual(len(qualified), 1)
        prof, lvl = qualified[0]
        self.assertEqual(prof.portrait, "")
        self.assertEqual(prof.user_name, "alice")
        self.assertEqual(prof.canonical_key, "un:alice")
        # _process_member 的 id_arg 选择必须拿到 "alice" 而不是 "   "。
        self.assertEqual(prof.portrait or prof.user_id or prof.user_name, "alice")

    def test_rank_list_negative_id_clamped(self) -> None:
        collector = ForumCollector(self._FakeGw(self._MemberClient()))
        qualified, _ = _run(collector.sample_members("X", strategy="rank_list", pages=1, level_to_out=1))
        self.assertEqual(len(qualified), 1)
        prof, _ = qualified[0]
        self.assertEqual(prof.user_id, 0)
        self.assertEqual(prof.portrait, "")
        self.assertEqual(prof.canonical_key, "un:bob")


class TestBug06MergeIdentityStrip(unittest.TestCase):
    def test_blank_portrait_does_not_become_key(self) -> None:
        collector = ForumActivityHistoryCollector(SimpleNamespace(max_concurrency=2))
        canonical, _ = collector._merge_identity(
            {"portrait": "   ", "user_id": 100, "user_name": "alice"}
        )
        self.assertEqual(canonical, "uid:100")


class TestBug03SampleFailuresNotSticky(unittest.TestCase):
    """BUG-03: 游标里的 sample_failures 不得粘滞——续采全部成功后必须 truncated=False。"""

    def test_resume_with_success_clears_truncation(self) -> None:
        from tests.test_activity_history import T0, FakeActivityClient

        cfg = TiebaConfig(max_concurrency=8, rate_limit_per_sec=500.0)

        async def run() -> Any:
            async with TiebaGateway(cfg, client_factory=FakeActivityClient) as gw:
                col = ForumActivityHistoryCollector(gw)
                periods = [ActivityPeriod("p1", T0, T0 + 3000)]
                ds1 = await col.collect_forum_activity_history("A", periods, max_pages=5)
                cursor = {
                    "stopped_by_time": True, "last_page_done": 1, "total_page": 1,
                    "start_page": 1, "sample_failures": 2,
                }
                return await col.collect_forum_activity_history(
                    "A", periods, max_pages=5,
                    prior_events=ds1.events, resume_cursor=cursor,
                )

        ds2 = _run(run())
        self.assertFalse(ds2.truncated)
        self.assertNotIn("抓取失败", ds2.note)


class TestPatchAuditWindowNan(unittest.TestCase):
    """补丁审计: NaN 穿透 activity_window_hours 钳制，需与 temporal 兜底一致。"""

    def test_lock_key_nan_matches_one_hour(self) -> None:
        args = ("X", [ActivityPeriod("p", 1, 2)])
        a = _lock_key(CollectionService.activity_history, args, {"activity_window_hours": float("nan")})
        b = _lock_key(CollectionService.activity_history, args, {"activity_window_hours": 1.0})
        self.assertEqual(a, b)

    def test_temporal_weight_nan_is_explicit_fallback(self) -> None:
        from tieba_analytics.collector.activity_history import temporal_activity_weight
        self.assertEqual(
            temporal_activity_weight([1700000000, 1700003600], float("nan")),
            temporal_activity_weight([1700000000, 1700003600], 1.0),
        )


class TestPatchAuditWindowNan(unittest.TestCase):
    """补丁审计: NaN 穿透 activity_window_hours 钳制，需与 temporal 兜底一致。"""

    def test_lock_key_nan_matches_one_hour(self) -> None:
        args = ("X", [ActivityPeriod("p", 1, 2)])
        a = _lock_key(CollectionService.activity_history, args, {"activity_window_hours": float("nan")})
        b = _lock_key(CollectionService.activity_history, args, {"activity_window_hours": 1.0})
        self.assertEqual(a, b)

    def test_temporal_weight_nan_is_explicit_fallback(self) -> None:
        from tieba_analytics.collector.activity_history import temporal_activity_weight
        self.assertEqual(
            temporal_activity_weight([1700000000, 1700003600], float("nan")),
            temporal_activity_weight([1700000000, 1700003600], 1.0),
        )


class TestBug05ResumeKeepsFetchedFlag(unittest.TestCase):
    def test_skipped_follows_restores_fetched_flag(self) -> None:
        class FakeClient:
            async def get_homepage(self, identifier, pn=1, allow_soft_errors=False):
                return SimpleNamespace(
                    user=SimpleNamespace(portrait="tb.1.u1", user_id=1, user_name="u1"),
                )

        class FakeGw:
            def __init__(self) -> None:
                self.client = FakeClient()

            async def call(self, fn, *a, **k):
                return await fn(*a, **k)

        base = UserDataset(
            profile=UserProfile(portrait="tb.1.u1", user_id=1, user_name="u1",
                                follow_forums_hidden=True, follow_forums_fetched=True),
        )
        ds = _run(UserCollector(FakeGw()).collect_user(
            "tb.1.u1", skip_resources={"follows", "threads", "posts"}, base_dataset=base,
        ))
        self.assertTrue(ds.profile.follow_forums_fetched)
        self.assertTrue(ds.profile.follow_forums_hidden)


class TestBug03TailBatchAbortRatio(unittest.TestCase):
    """BUG-03: 断点续采尾批的熔断分母必须是含已有样本的全量口径。"""

    def test_one_failure_in_tail_batch_does_not_abort(self) -> None:
        cfg = TiebaConfig(max_retries=0, rate_limit_per_sec=10000.0, request_timeout=5.0)

        class _Client:
            def __init__(self) -> None:
                self.members = [
                    SimpleNamespace(portrait=f"tb.1.m{i}", user_name=f"m{i}",
                                    nick_name=f"m{i}", level=8)
                    for i in range(1, 101)
                ]

            async def get_member_users(self, fname, pn=1):
                return SimpleNamespace(objs=list(self.members), err=None, has_more=False)

            async def get_follow_forums(self, id_arg, pn=1, rn=50, allow_soft_errors=False):
                if id_arg == "tb.1.m97":
                    raise ConnectionError("transient boom")
                return SimpleNamespace(
                    objs=[SimpleNamespace(fname="X", fid=1, level=8, exp=800)],
                    err=None, has_more=False,
                )

        class _Gw:
            def __init__(self, client) -> None:
                self.client = client
                self.config = SimpleNamespace(max_concurrency=8)

            async def call(self, fn, *a, **k):
                return await fn(*a, **k)

        client = _Client()
        existing = [
            ForumMemberSample(
                profile=UserProfile(portrait=f"tb.1.m{i}", user_name=f"m{i}"),
                target_forum_level=8,
                followed_forums=[FollowForumRecord(user_key=f"tb.1.m{i}", fname="X", level=8)],
            )
            for i in range(1, 96)
        ]
        collector = ForumCollector(_Gw(client))
        meta, samples = _run(collector.collect_forum_composition(
            "X", strategy="member_list", pages=1, level_to_out=1,
            level_to_valid=1, max_members=None,
            existing_samples=existing, enrich_profile=False,
        ))
        # 总失败率 1/100 = 1% < 5%：不再被尾批 1/5=20% 误熔断；
        # 失败成员本就不产生样本（99 = 100 - 1），留给续采重试。
        self.assertEqual(len(samples), 99)


class TestBug04PcSoftErrorAfterTransient(unittest.TestCase):
    def test_transient_app_error_then_pc_privacy_returns_hidden(self) -> None:
        cfg = TiebaConfig(max_retries=0, rate_limit_per_sec=10000.0, request_timeout=5.0)

        class _Client:
            async def get_follow_forums(self, id_arg, pn=1, rn=50, allow_soft_errors=False):
                raise ConnectionError("transient boom")

            async def get_follow_forums_pc(self, id_arg, pn=1, allow_soft_errors=False):
                return SimpleNamespace(err="用户隐藏了关注列表 (privacy)")

        class _Gw:
            def __init__(self) -> None:
                self.client = _Client()

            async def call(self, fn, *a, **k):
                return await fn(*a, **k)

        records, hidden = _run(
            UserCollector(_Gw()).fetch_follow_forums("tb.1.u1", "tb.1.u1")
        )
        self.assertEqual(records, [])
        self.assertTrue(hidden)  # 而非抛 RuntimeError


class TestFollowForumsPcPrivacyAndFallback(unittest.TestCase):
    """Regression tests for priv_sets.like==3 (KeyError('like')) and login-error fast fallback."""

    def test_pc_keyerror_like_treated_as_privacy_hidden_without_retries(self) -> None:
        cfg = TiebaConfig(max_retries=3, rate_limit_per_sec=10000.0, request_timeout=5.0)
        calls = {"app": 0, "pc": 0}

        class _Client:
            async def get_follow_forums(self, id_arg, pn=1, rn=50):
                calls["app"] += 1
                return SimpleNamespace(objs=[], has_more=False, err=None)

            async def get_follow_forums_pc(self, id_arg, pn=1, rn=50):
                calls["pc"] += 1
                return SimpleNamespace(objs=[], has_more=False, err=KeyError("like"))

        async def run():
            async with TiebaGateway(cfg, client_factory=_Client) as gw:
                return await UserCollector(gw).fetch_follow_forums("tb.1.u1", 2756194062)

        records, hidden = _run(run())
        self.assertEqual(records, [])
        self.assertTrue(hidden)
        self.assertEqual(calls["app"], 1)
        self.assertEqual(calls["pc"], 1)  # Must not retry 4 times on KeyError('like')

    def test_app_empty_success_survives_pc_transient_error(self) -> None:
        cfg = TiebaConfig(max_retries=0, rate_limit_per_sec=10000.0, request_timeout=5.0)

        class _Client:
            async def get_follow_forums(self, id_arg, pn=1, rn=50):
                return SimpleNamespace(objs=[], has_more=False, err=None)

            async def get_follow_forums_pc(self, id_arg, pn=1, rn=50):
                raise ConnectionError("pc endpoint hiccup")

        async def run():
            async with TiebaGateway(cfg, client_factory=_Client) as gw:
                return await UserCollector(gw).fetch_follow_forums("tb.1.u1", 2756194062)

        records, hidden = _run(run())
        self.assertEqual(records, [])
        self.assertTrue(hidden)

    def test_unauthenticated_app_error_falls_back_immediately_to_pc(self) -> None:
        cfg = TiebaConfig(max_retries=3, rate_limit_per_sec=10000.0, request_timeout=5.0)
        calls = {"app": 0, "pc": 0}

        class _Client:
            async def get_follow_forums(self, id_arg, pn=1, rn=50):
                calls["app"] += 1
                return SimpleNamespace(
                    objs=[], has_more=False,
                    err=RuntimeError("(1, '用户未登录或登录失败，请更换账号或重试')"),
                )

            async def get_follow_forums_pc(self, id_arg, pn=1, rn=50):
                calls["pc"] += 1
                if id_arg == 2756194062:
                    return SimpleNamespace(objs=[], has_more=False, err=KeyError("like"))
                return SimpleNamespace(
                    objs=[SimpleNamespace(fname="拉康", fid=815492, level=8, exp=625)],
                    has_more=False, err=None,
                )

        async def run():
            async with TiebaGateway(cfg, client_factory=_Client) as gw:
                uc = UserCollector(gw)
                r_hidden = await uc.fetch_follow_forums("tb.1.h", 2756194062)
                r_public = await uc.fetch_follow_forums("tb.1.p", 6683252405)
                return r_hidden, r_public

        (rec_h, hid_h), (rec_p, hid_p) = _run(run())
        self.assertEqual(rec_h, [])
        self.assertTrue(hid_h)
        self.assertEqual(len(rec_p), 1)
        self.assertEqual(rec_p[0].fname, "拉康")
        self.assertFalse(hid_p)
        # Must fail fast on attempt 1 (2 users -> 2 app calls, NOT 8!)
        self.assertEqual(calls["app"], 2)
        self.assertEqual(calls["pc"], 2)


if __name__ == "__main__":
    unittest.main()
