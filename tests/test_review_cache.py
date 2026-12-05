"""Regression tests for BUG-10 (cache.py consistency fixes)."""
from __future__ import annotations

import unittest

from tieba_scholar.collector.cache import (
    CollectionService,
    _lock_key,
    _rekey_dataset_items,
)
from tieba_scholar.collector.activity_history import ActivityPeriod
from tieba_scholar.models import (
    FollowForumRecord,
    UserDataset,
    UserPostRecord,
    UserProfile,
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
