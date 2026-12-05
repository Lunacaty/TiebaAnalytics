"""Regression tests for BUG-10 (cache.py consistency fixes)."""
from __future__ import annotations

import unittest

from tieba_analytics.collector.cache import (
    CollectionService,
    _lock_key,
    _rekey_dataset_items,
)
from tieba_analytics.collector.activity_history import ActivityPeriod
from tieba_analytics.models import (
    UserProfile,
    FollowForumRecord,
    UserDataset,
    UserPostRecord,
    UserRelationRecord,
    UserThreadRecord,
)


class TestBug101LockKeyNormalization(unittest.TestCase):
    def test_zero_and_none_are_same_lock(self) -> None:
        a = _lock_key(CollectionService.forum_composition, ("X",), {"max_members": 0})
        b = _lock_key(CollectionService.forum_composition, ("X",), {"max_members": None})
        self.assertEqual(a, b)
        c = _lock_key(CollectionService.member_history, ("X",), {"sample_per_cohort": 0})
        d = _lock_key(CollectionService.member_history, ("X",), {"sample_per_cohort": None})
        self.assertEqual(c, d)

    def test_negative_and_none_are_same_lock(self) -> None:
        a = _lock_key(CollectionService.forum_composition, ("X",), {"max_members": -1})
        b = _lock_key(CollectionService.forum_composition, ("X",), {"max_members": None})
        self.assertEqual(a, b)
        c = _lock_key(CollectionService.member_history, ("X",), {"sample_per_cohort": -1})
        d = _lock_key(CollectionService.member_history, ("X",), {"sample_per_cohort": None})
        self.assertEqual(c, d)


class TestBug07SortKeyUserIdZero(unittest.TestCase):
    """BUG-07: portrait 空、user_id=0 的用户排序键必须回退到 user_name，而非恒等的 "0"。"""

    class _FakeDB:
        def __init__(self) -> None:
            self.profiles = {}

        def get_activity_events(self, *a, **k):
            # bob 先插入：修复前排序键同为 "0"，顺序取决于插入序。
            return [
                {"user_key": "un:bob", "ts": 1500, "kind": "thread",
                 "user_id": 0, "portrait": "", "user_name": "bob"},
                {"user_key": "un:alice", "ts": 1600, "kind": "thread",
                 "user_id": 0, "portrait": "", "user_name": "alice"},
            ]

        def load_profiles_and_follows(self, keys):
            return self.profiles

    def test_zero_id_falls_back_to_user_name(self) -> None:
        db = self._FakeDB()
        db.profiles = {
            "un:alice": (UserProfile(portrait="", user_id=0, user_name="alice"), []),
            "un:bob": (UserProfile(portrait="", user_id=0, user_name="bob"), []),
        }
        service = CollectionService(db, None)
        periods = [ActivityPeriod(label="P1", start_ts=1000, end_ts=2000)]
        ds = service._dataset_from_events("f", periods, "ts", 100)
        names = [s.profile.user_name for s in ds.cohorts[0].samples]
        self.assertEqual(names, ["alice", "bob"])


class TestBug09ActivityParamNormalization(unittest.TestCase):
    def test_zero_negative_and_none_share_lock(self) -> None:
        a = _lock_key(CollectionService.activity_history, ("X", [ActivityPeriod("p", 1, 2)]),
                      {"max_users_per_period": 0})
        b = _lock_key(CollectionService.activity_history, ("X", [ActivityPeriod("p", 1, 2)]),
                      {"max_users_per_period": None})
        c = _lock_key(CollectionService.activity_history, ("X", [ActivityPeriod("p", 1, 2)]),
                      {"max_users_per_period": -1})
        self.assertEqual(a, b)
        self.assertEqual(a, c)

    def test_window_hours_int_and_float_share_lock(self) -> None:
        a = _lock_key(CollectionService.activity_history, ("X", [ActivityPeriod("p", 1, 2)]),
                      {"activity_window_hours": 8})
        b = _lock_key(CollectionService.activity_history, ("X", [ActivityPeriod("p", 1, 2)]),
                      {"activity_window_hours": 8.0})
        self.assertEqual(a, b)

    def test_clamped_params_share_lock(self) -> None:
        # BUG-06: 超界参数与钳制后的等价调用共享同一把单飞锁。
        args = ("X", [ActivityPeriod("p", 1, 2)])
        a = _lock_key(CollectionService.activity_history, args, {"comment_limit": 100})
        b = _lock_key(CollectionService.activity_history, args, {"comment_limit": 50})
        self.assertEqual(a, b)
        a = _lock_key(CollectionService.activity_history, args, {"activity_window_hours": 100000.0})
        b = _lock_key(CollectionService.activity_history, args, {"activity_window_hours": 87600.0})
        self.assertEqual(a, b)
        a = _lock_key(CollectionService.activity_history, args, {"rn": 50})
        b = _lock_key(CollectionService.activity_history, args, {"rn": 30})
        self.assertEqual(a, b)
        a = _lock_key(CollectionService.activity_history, args, {"max_reply_pages": 0})
        b = _lock_key(CollectionService.activity_history, args, {"max_reply_pages": 1})
        self.assertEqual(a, b)


class TestBug102RekeySublists(unittest.TestCase):
    def test_all_sublists_point_at_resolved_key(self) -> None:
        ds = UserDataset(
            profile=UserProfile(portrait="tb.1.strong", user_name="s"),
            followed_forums=[FollowForumRecord(user_key="uid:10", fname="X")],
            threads=[UserThreadRecord(user_key="uid:10", tid=1)],
            posts=[UserPostRecord(user_key="uid:10", pid=1, tid=1)],
            followings=[UserRelationRecord(user_key="uid:10", target_user_id=2,
                                           target_portrait="", target_name="n",
                                           relation_type="following")],
            followers=[UserRelationRecord(user_key="uid:10", target_user_id=3,
                                          target_portrait="", target_name="m",
                                          relation_type="follower")],
        )
        _rekey_dataset_items(ds, "tb.1.strong")
        for coll in (ds.followed_forums, ds.threads, ds.posts, ds.followings, ds.followers):
            for item in coll:
                self.assertEqual(item.user_key, "tb.1.strong")


class TestBug103NoteWording(unittest.TestCase):
    def test_missing_users_note_matches_behaviour(self) -> None:
        class _FakeDB:
            def get_activity_events(self, *a, **k):
                return [{"user_key": "uid:777", "ts": 1500, "kind": "thread",
                         "user_id": 777, "portrait": "", "user_name": "n"}]

            def load_profiles_and_follows(self, keys):
                return {}

        service = CollectionService(_FakeDB(), None)
        periods = [ActivityPeriod(label="P1", start_ts=1000, end_ts=2000)]
        dataset = service._dataset_from_events("f", periods, "ts", 100)
        self.assertIn("已从样本中排除", dataset.note)
        self.assertNotIn("隐私隐藏", dataset.note)


if __name__ == "__main__":
    unittest.main()
