"""Tests for the archive retrieval / management layer."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tieba_analytics.models import (
    FollowForumRecord,
    ForumMemberSample,
    ForumSnapshotMeta,
    UserDataset,
    UserPostRecord,
    UserProfile,
    UserRelationRecord,
    UserThreadRecord,
)
from tieba_analytics.storage.database import AnalyticsDatabase


def _user(uid: int, name: str, nick: str, gender: str, ip: str, post: int) -> UserProfile:
    return UserProfile(
        user_id=uid,
        portrait=f"tb.1.u{uid}",
        user_name=name,
        nick_name=nick,
        gender=gender,
        age=5.0,
        ip_location=ip,
        post_num=post,
        sign="计算社会科学研究",
    )


def _seed(db: AnalyticsDatabase) -> None:
    u1 = _user(1, "u1", "甲", "male", "广东", 100)
    u2 = _user(2, "u2", "乙", "female", "北京", 50)
    meta = ForumSnapshotMeta(
        snapshot_id="snap_test",
        forum_name="显卡",
        sampling_strategy="member_list",
        total_sampled_users=2,
        valid_users=2,
    )
    samples = [
        ForumMemberSample(
            profile=u1,
            target_forum_level=6,
            followed_forums=[
                FollowForumRecord(user_key=u1.canonical_key, fname="显卡", level=6, exp=1000),
                FollowForumRecord(user_key=u1.canonical_key, fname="图拉丁", level=5, exp=500),
            ],
        ),
        ForumMemberSample(
            profile=u2,
            target_forum_level=4,
            followed_forums=[
                FollowForumRecord(user_key=u2.canonical_key, fname="显卡", level=4, exp=300),
                FollowForumRecord(user_key=u2.canonical_key, fname="Steam", level=7, exp=800),
            ],
        ),
    ]
    db.save_forum_snapshot(meta, samples)

    dataset = UserDataset(
        profile=u1,
        followed_forums=[
            FollowForumRecord(user_key=u1.canonical_key, fname="图拉丁", level=5, exp=500),
        ],
        threads=[UserThreadRecord(user_key=u1.canonical_key, tid=1, fname="显卡", title="测试主题帖", create_time=1700000000)],
        posts=[
            UserPostRecord(
                user_key=u1.canonical_key, pid=10, tid=1, fname="显卡", thread_title="测试主题帖",
                text="这是一条回复测试内容", create_time=1700001000,
            )
        ],
        followings=[UserRelationRecord(user_key=u1.canonical_key, target_user_id=2, target_portrait="tb.1.u2", target_name="u2", relation_type="following")],
        followers=[UserRelationRecord(user_key=u1.canonical_key, target_user_id=2, target_portrait="tb.1.u2", target_name="u2", relation_type="follower")],
    )
    db.save_user_dataset(dataset)
    db.add_activity_events(
        "显卡",
        [{"user_key": u1.canonical_key, "user_id": 1, "portrait": "tb.1.u1", "user_name": "u1", "ts": 1700000000, "kind": "thread"}],
    )
    db.set_activity_coverage("显卡", "create", 1600000000, 1800000000, 50)
    db.put_cache(
        "forum:显卡|member_list|p1|o1|v1|mNone",
        "forum",
        {"forum": "显卡"},
        ref_id="snap_test",
        coverage_end_ts=1700000000,
    )


class TestArchive(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db = AnalyticsDatabase(Path(self._tmp.name) / "archive.db")
        _seed(self.db)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_stats(self) -> None:
        stats = self.db.archive_stats()
        self.assertGreaterEqual(stats["users"], 2)
        self.assertEqual(stats["forum_snapshots"], 1)
        self.assertEqual(stats["activity_events"], 1)
        self.assertEqual(stats["cache_entries"], 1)
        self.assertGreaterEqual(stats["distinct_forums"], 2)

    def test_search_forums(self) -> None:
        rows = self.db.search_forums("显卡")
        self.assertTrue(any(r["name"] == "显卡" for r in rows))
        target = next(r for r in rows if r["name"] == "显卡")
        self.assertEqual(target["snapshots"], 1)
        self.assertGreaterEqual(target["followed_by"], 2)

    def test_search_users(self) -> None:
        self.assertEqual(self.db.count_users("甲"), 1)
        rows = self.db.search_users("甲")
        self.assertEqual(rows[0]["user_key"], "tb.1.u1")
        self.assertEqual(rows[0]["display_name"], "甲")
        # filter by gender
        self.assertEqual(len(self.db.search_users("", gender="female")), 1)

    def test_user_detail(self) -> None:
        detail = self.db.get_user_detail("tb.1.u1")
        self.assertIsNotNone(detail)
        self.assertEqual(detail["counts"]["threads"], 1)
        self.assertEqual(detail["counts"]["posts"], 1)
        self.assertEqual(detail["counts"]["followed_forums"], 2)  # 显卡 + 图拉丁
        self.assertTrue(any(s["snapshot_id"] == "snap_test" for s in detail["snapshots"]))
        self.assertTrue(any(f["fname"] == "图拉丁" for f in detail["top_followed_forums"]))

    def test_snapshot_detail(self) -> None:
        detail = self.db.get_snapshot_detail("snap_test")
        self.assertEqual(detail["member_count"], 2)
        self.assertTrue(any(f["fname"] == "图拉丁" for f in detail["top_followed_forums"]))

    def test_events(self) -> None:
        events = self.db.query_activity_events(forum="显卡")
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["user_key"], "tb.1.u1")

    def test_cache_management(self) -> None:
        entries = self.db.list_cache_entries(kind="forum")
        self.assertEqual(len(entries), 1)
        key = entries[0]["cache_key"]
        self.assertTrue(self.db.delete_cache_entry(key))
        self.assertEqual(len(self.db.list_cache_entries()), 0)

    def test_readonly_sql(self) -> None:
        rows = self.db.run_readonly_query("SELECT forum_name FROM forum_snapshots")
        self.assertEqual(rows[0]["forum_name"], "显卡")
        self.assertTrue(self.db.run_readonly_query("PRAGMA table_info(users)"))
        with self.assertRaises(ValueError):
            self.db.run_readonly_query("DELETE FROM users")
        with self.assertRaises(ValueError):
            self.db.run_readonly_query("SELECT 1; DROP TABLE users")
        with self.assertRaises(ValueError):
            self.db.run_readonly_query("PRAGMA writable_schema=1")
        with self.assertRaises(ValueError):
            self.db.run_readonly_query("PRAGMA journal_mode=DELETE")

    def test_delete_user(self) -> None:
        self.assertTrue(self.db.delete_user("tb.1.u1"))
        self.assertIsNone(self.db.get_user_detail("tb.1.u1"))
        self.assertEqual(self.db.query_activity_events(user_key="tb.1.u1"), [])

    def test_delete_forum(self) -> None:
        counts = self.db.delete_forum("显卡")
        self.assertEqual(counts["snapshots"], 1)
        self.assertEqual(self.db.search_snapshots(forum="显卡"), [])
        self.assertEqual(self.db.query_activity_events(forum="显卡"), [])

    def test_fts_search(self) -> None:
        if not getattr(self.db, "_fts_enabled", False):
            self.skipTest("FTS5/trigram not available in this SQLite build")
        posts = self.db.search_content("posts", "回复测试")
        self.assertTrue(any(p["pid"] == 10 for p in posts))
        threads = self.db.search_content("threads", "测试主题")
        self.assertTrue(any(t["tid"] == 1 for t in threads))
        users = self.db.search_content("users", "计算社会")
        self.assertTrue(any(u["user_key"] == "tb.1.u1" for u in users))
        self.assertGreaterEqual(self.db.count_content("posts", "回复测试"), 1)

    def test_like_fallback_short_keyword(self) -> None:
        # 1-2 char query is below trigram minimum -> LIKE fallback still works.
        users = self.db.search_content("users", "甲")
        self.assertTrue(any(u["user_key"] == "tb.1.u1" for u in users))

    def test_fts_cleaned_on_delete_user(self) -> None:
        if not getattr(self.db, "_fts_enabled", False):
            self.skipTest("FTS5/trigram not available")
        self.db.delete_user("tb.1.u1")
        self.assertEqual(self.db.search_content("posts", "回复测试"), [])
        self.db.rebuild_fts()  # should not raise


if __name__ == "__main__":
    unittest.main()
