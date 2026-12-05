"""Regression tests for the code-review findings in storage (BUG-01, BUG-04).

BUG-01: _absorb_legacy_users used to let the legacy (weak-key) row overwrite the
already-stored strong-key row, and flipped a public snapshot member to hidden via
MAX(privacy_hidden). BUG-04: folding two snapshot_members rows left
forum_snapshots.total_sampled_users stale.
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from tieba_analytics.collector.activity_history import ForumActivityHistoryCollector
from tieba_analytics.collector.forum_collector import ForumCollector
from tieba_analytics.models import (
    FollowForumRecord,
    ForumMemberSample,
    ForumSnapshotMeta,
    UserDataset,
    UserPostRecord,
    UserProfile,
    UserThreadRecord,
)
from tieba_analytics.storage.database import AnalyticsDatabase


def _tmp_db(name: str = "review_storage.db"):
    tmp = tempfile.TemporaryDirectory()
    return tmp, AnalyticsDatabase(Path(tmp.name) / name)


class TestBug01StrongRowWins(unittest.TestCase):
    def test_legacy_values_do_not_overwrite_strong_rows(self) -> None:
        tmp, db = _tmp_db()
        try:
            db.save_user_dataset(UserDataset(
                profile=UserProfile(portrait="tb.1.strong", user_name="strong"),
                threads=[UserThreadRecord(user_key="tb.1.strong", tid=500,
                                          title="NEW_TITLE", text="NEW_TEXT", create_time=2000)],
                posts=[UserPostRecord(user_key="tb.1.strong", pid=900, tid=500,
                                      thread_title="NEW_TT", text="NEW_BODY", create_time=2000)],
                followed_forums=[FollowForumRecord(user_key="tb.1.strong", fname="X",
                                                   fid=77, source="follow_forums")],
            ))
            # Weak identity row with older / different values under uid:10.
            db.save_user_dataset(UserDataset(
                profile=UserProfile(user_id=10, user_name="weak"),
                threads=[UserThreadRecord(user_key="uid:10", tid=500,
                                          title="OLD_TITLE", text="OLD_TEXT", create_time=1000)],
                posts=[UserPostRecord(user_key="uid:10", pid=900, tid=0,
                                      thread_title="OLD_TT", text="OLD_BODY", create_time=1000)],
                followed_forums=[FollowForumRecord(user_key="uid:10", fname="X",
                                                   fid=5, source="old_source")],
            ))
            # Identity upgrade folds uid:10 into tb.1.strong.
            db.upsert_user(UserProfile(portrait="tb.1.strong", user_id=10, user_name="strong"))

            thread = db.run_readonly_query(
                "SELECT title, text, create_time FROM user_threads WHERE tid = 500")[0]
            self.assertEqual(thread["title"], "NEW_TITLE")
            self.assertEqual(thread["text"], "NEW_TEXT")
            self.assertEqual(thread["create_time"], 2000)

            post = db.run_readonly_query(
                "SELECT thread_title, text, fid FROM user_posts WHERE pid = 900")[0]
            self.assertEqual(post["thread_title"], "NEW_TT")
            self.assertEqual(post["text"], "NEW_BODY")

            follow = db.run_readonly_query(
                "SELECT fid, source FROM user_follow_forums "
                "WHERE fname = 'X' AND user_key = 'tb.1.strong'")[0]
            self.assertEqual(follow["fid"], 77)
            self.assertEqual(follow["source"], "follow_forums")
        finally:
            tmp.cleanup()

    def test_public_snapshot_member_stays_public(self) -> None:
        tmp, db = _tmp_db("review_storage_priv.db")
        try:
            meta = ForumSnapshotMeta(snapshot_id="snap-p", forum_name="X",
                                     level_to_valid=1, total_sampled_users=2, valid_users=1)
            db.save_forum_snapshot(meta, [
                ForumMemberSample(profile=UserProfile(user_id=10),
                                  target_forum_level=6, privacy_hidden=True),
                ForumMemberSample(profile=UserProfile(portrait="tb.1.aaa"),
                                  target_forum_level=6, privacy_hidden=False),
            ])
            keys = {r["user_key"] for r in db.run_readonly_query(
                "SELECT user_key FROM snapshot_members WHERE snapshot_id = 'snap-p'")}
            self.assertEqual(keys, {"uid:10", "tb.1.aaa"})

            db.upsert_user(UserProfile(portrait="tb.1.aaa", user_id=10, user_name="a"))

            rows = db.run_readonly_query(
                "SELECT user_key, privacy_hidden FROM snapshot_members WHERE snapshot_id = 'snap-p'")
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["user_key"], "tb.1.aaa")
            self.assertEqual(rows[0]["privacy_hidden"], 0)
        finally:
            tmp.cleanup()


class TestBug04SnapshotCountsRecomputed(unittest.TestCase):
    def test_total_sampled_recomputed_after_fold(self) -> None:
        tmp, db = _tmp_db("review_storage_counts.db")
        try:
            meta = ForumSnapshotMeta(snapshot_id="snap-c", forum_name="X",
                                     level_to_valid=1, total_sampled_users=2, valid_users=1)
            db.save_forum_snapshot(meta, [
                ForumMemberSample(profile=UserProfile(user_id=10), target_forum_level=6,
                                  privacy_hidden=False,
                                  followed_forums=[FollowForumRecord(user_key="uid:10", fname="Y", level=8)]),
                ForumMemberSample(profile=UserProfile(portrait="tb.1.bbb"), target_forum_level=6,
                                  privacy_hidden=False,
                                  followed_forums=[FollowForumRecord(user_key="tb.1.bbb", fname="Y", level=8)]),
            ])
            before = db.run_readonly_query(
                "SELECT total_sampled_users FROM forum_snapshots WHERE snapshot_id = 'snap-c'")[0]
            self.assertEqual(before["total_sampled_users"], 2)

            db.upsert_user(UserProfile(portrait="tb.1.bbb", user_id=10, user_name="b"))

            snap_meta, samples = db.load_forum_snapshot("snap-c")
            self.assertEqual(len(samples), 1)
            self.assertEqual(snap_meta.total_sampled_users, 1)
            self.assertEqual(snap_meta.hidden_users, 0)
        finally:
            tmp.cleanup()


class TestNew03DuplicateResolvedKeys(unittest.TestCase):
    """NEW-03: 同一次 save_forum_snapshot 内两条样本反向碰撞到同一 user_key，
    弱样本不得整体覆盖强样本，meta 计数必须按行重算。"""

    def test_weak_sample_does_not_overwrite_strong(self) -> None:
        tmp, db = _tmp_db("review_storage_new03.db")
        try:
            db.upsert_user(UserProfile(portrait="tb.1.aaa", user_id=100, user_name="a"))
            meta = ForumSnapshotMeta(snapshot_id="snap-n3", forum_name="X",
                                     level_to_valid=1, total_sampled_users=2, valid_users=1)
            db.save_forum_snapshot(meta, [
                ForumMemberSample(
                    profile=UserProfile(portrait="tb.1.aaa", user_id=100, user_name="a"),
                    target_forum_level=8, privacy_hidden=False,
                    followed_forums=[FollowForumRecord(user_key="tb.1.aaa", fname="Y", level=8)],
                ),
                ForumMemberSample(
                    profile=UserProfile(user_id=100),  # 弱键，反向碰撞到 tb.1.aaa
                    target_forum_level=5, privacy_hidden=True,
                ),
            ])
            snap_meta, samples = db.load_forum_snapshot("snap-n3")
            self.assertEqual(len(samples), 1)
            self.assertEqual(snap_meta.total_sampled_users, 1)  # 按行重算，不再沿用 caller 的 2
            self.assertEqual(snap_meta.hidden_users, 0)
            self.assertEqual(samples[0].privacy_hidden, False)  # 公开样本优先
            self.assertEqual(samples[0].target_forum_level, 8)  # MAX 保留高等级
            self.assertEqual(samples[0].profile.canonical_key, "tb.1.aaa")
        finally:
            tmp.cleanup()


class TestBug01BatchSaveReturnsRemap(unittest.TestCase):
    """BUG-01: 反向身份合并后，弱键下已落盘的活动事件必须能被重映射到强键。"""

    def test_remap_and_event_migration(self) -> None:
        tmp, db = _tmp_db("review_storage_remap.db")
        try:
            db.upsert_user(UserProfile(portrait="tb.1.aaa", user_id=100, user_name="a"))
            db.add_activity_events("A", [{
                "user_key": "uid:100", "user_id": 100, "portrait": "",
                "user_name": "", "ts": 1500, "kind": "thread",
            }])
            remap = db.save_profiles_and_follows_batch(
                [(UserProfile(user_id=100, user_name="weak"), [])]
            )
            self.assertIn("uid:100", remap)
            self.assertEqual(remap["uid:100"]["user_key"], "tb.1.aaa")
            db.remap_activity_user_keys("A", remap)
            events = db.get_activity_events("A", 0, 99999)
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0]["user_key"], "tb.1.aaa")
            self.assertEqual(int(events[0]["user_id"]), 100)  # 身份字段不丢
        finally:
            tmp.cleanup()

    def test_migrated_event_not_downgraded_on_resume(self) -> None:
        # NEW-01: remap 必须携带 portrait，否则续采恢复 prior_events 时按
        # (portrait, user_id, user_name) 重新推导规范键会把事件降级回 uid:100。
        tmp, db = _tmp_db("review_storage_remap2.db")
        try:
            db.upsert_user(UserProfile(portrait="tb.1.aaa", user_id=100, user_name="a"))
            db.add_activity_events("A", [{
                "user_key": "uid:100", "user_id": 100, "portrait": "",
                "user_name": "", "ts": 1500, "kind": "thread",
            }])
            remap = db.save_profiles_and_follows_batch(
                [(UserProfile(user_id=100, user_name="weak"), [])]
            )
            self.assertEqual(remap["uid:100"]["portrait"], "tb.1.aaa")
            db.remap_activity_user_keys("A", remap)
            ev = db.get_activity_events("A", 0, 99999)[0]
            col = ForumActivityHistoryCollector(SimpleNamespace(max_concurrency=2))
            canonical, _ = col._merge_identity({
                "portrait": ev["portrait"],
                "user_id": int(ev["user_id"]),
                "user_name": ev["user_name"],
            })
            self.assertEqual(canonical, "tb.1.aaa")  # 不再降级回 uid:100
        finally:
            tmp.cleanup()


class TestNew03ChunkedFtsDelete(unittest.TestCase):
    """NEW-03: 大用户的 FTS rowid 批删必须分块，避免超过 SQLite 变量数上限。"""

    def test_large_user_delete_does_not_hit_variable_limit(self) -> None:
        tmp, db = _tmp_db("review_storage_bigdel.db")
        try:
            profile = UserProfile(portrait="tb.1.big", user_name="big")
            ukey = profile.canonical_key
            posts = [
                UserPostRecord(user_key=ukey, pid=i, tid=i, text="x")
                for i in range(32800)  # > SQLITE_MAX_VARIABLE_NUMBER 默认 32766
            ]
            db.save_user_dataset(UserDataset(profile=profile, posts=posts))
            self.assertTrue(db.delete_user(ukey))
            # users 级联清理 user_posts；FTS 与基表行数一致
            self.assertEqual(
                db.run_readonly_query("SELECT COUNT(*) AS c FROM user_posts")[0]["c"], 0,
            )
        finally:
            tmp.cleanup()


class TestBug02DrilldownTargets(unittest.TestCase):
    """BUG-02: 下钻快照名 "A ∩ B" 的统计口径必须排除 A 与 B 自身。"""

    def _samples(self) -> list[ForumMemberSample]:
        out = []
        for i, follow_c in enumerate((True, True, False), 1):
            follows = [
                FollowForumRecord(user_key=f"tb.1.u{i}", fname="A", level=8),
                FollowForumRecord(user_key=f"tb.1.u{i}", fname="B", level=8),
            ]
            if follow_c:
                follows.append(FollowForumRecord(user_key=f"tb.1.u{i}", fname="C", level=8))
            out.append(ForumMemberSample(
                profile=UserProfile(portrait=f"tb.1.u{i}", user_name=f"u{i}"),
                target_forum_level=8, followed_forums=follows,
            ))
        return out

    def test_drilldown_valid_users_excludes_targets(self) -> None:
        parent_meta = ForumSnapshotMeta(snapshot_id="p", forum_name="A", level_to_valid=4)
        meta, matched = ForumCollector.build_drilldown_snapshot(
            parent_meta, self._samples(), "B", level_to_valid=4)
        self.assertEqual(len(matched), 3)
        self.assertEqual(meta.valid_users, 2)  # 只有还关注 C 的两人有效

    def test_recount_and_detail_expand_targets(self) -> None:
        tmp, db = _tmp_db("review_storage_drill.db")
        try:
            parent_meta = ForumSnapshotMeta(snapshot_id="p", forum_name="A", level_to_valid=4)
            parent_samples = self._samples()
            drill_meta, drill_samples = ForumCollector.build_drilldown_snapshot(
                parent_meta, parent_samples, "B", level_to_valid=4)
            db.save_forum_snapshot(drill_meta, drill_samples)

            # 详情 Top 列表不得被 A/B 自身霸占
            detail = db.get_snapshot_detail("p") if False else db.get_snapshot_detail(drill_meta.snapshot_id)
            names = [r["fname"] for r in detail["top_followed_forums"]]
            self.assertNotIn("A", names)
            self.assertNotIn("B", names)
            self.assertIn("C", names)

            # 删掉一个关注 C 的用户后重算，valid_users 与 analyze 口径一致
            ukey = drill_samples[0].profile.canonical_key
            db.delete_user(ukey)
            snap_meta, samples = db.load_forum_snapshot(drill_meta.snapshot_id)
            self.assertEqual(len(samples), 2)
            self.assertEqual(snap_meta.valid_users, 1)  # 剩 1 人仅关注 A、B → 无效
        finally:
            tmp.cleanup()


class TestBug01AbsorbEventIdentity(unittest.TestCase):
    """BUG-01: 吸收迁移 activity_events 必须逐字段合并并回填 portrait。"""

    def test_absorb_merges_events_and_backfills_portrait(self) -> None:
        tmp, db = _tmp_db("review_storage_absorb_ev.db")
        try:
            # 弱键用户 + 两条事件；强键在同一 (forum, ts, kind) 已有一条
            # 缺身份字段的记录（冲突行）与一条不同 ts 的记录（非冲突）。
            db.upsert_user(UserProfile(user_id=100, user_name="alice"))
            db.add_activity_events("A", [
                {"user_key": "uid:100", "user_id": 100, "portrait": "",
                 "user_name": "alice", "ts": 1700000000, "kind": "thread"},
                {"user_key": "uid:100", "user_id": 100, "portrait": "",
                 "user_name": "alice", "ts": 1700000100, "kind": "thread"},
            ])
            db.upsert_user(UserProfile(portrait="tb.1.aaa", user_id=0, user_name=""))
            db.add_activity_events("A", [{
                "user_key": "tb.1.aaa", "user_id": 0, "portrait": "tb.1.aaa",
                "user_name": "", "ts": 1700000000, "kind": "thread"},
            ])

            db.upsert_user(UserProfile(portrait="tb.1.aaa", user_id=100, user_name="alice"))

            events = db.get_activity_events("A", 0, 9999999999)
            by_ts = {int(e["ts"]): e for e in events}
            self.assertEqual(len(events), 2)
            conflict = by_ts[1700000000]
            # 冲突行：UPDATE OR IGNORE + DELETE 不再丢 user_id/user_name
            self.assertEqual(conflict["user_key"], "tb.1.aaa")
            self.assertEqual(int(conflict["user_id"]), 100)
            self.assertEqual(conflict["user_name"], "alice")
            non_conflict = by_ts[1700000100]
            # 非冲突行：portrait 回填，续采不再降级回 uid:100
            self.assertEqual(non_conflict["user_key"], "tb.1.aaa")
            self.assertEqual(non_conflict["portrait"], "tb.1.aaa")
            col = ForumActivityHistoryCollector(SimpleNamespace(max_concurrency=2))
            canonical, _ = col._merge_identity({
                "portrait": non_conflict["portrait"],
                "user_id": int(non_conflict["user_id"]),
                "user_name": non_conflict["user_name"],
            })
            self.assertEqual(canonical, "tb.1.aaa")
        finally:
            tmp.cleanup()


class TestBug02PartialSamplePayload(unittest.TestCase):
    """BUG-02: 吸收迁移断点样本时 profile_json/follows_json 必须同步改写。"""

    def test_partial_sample_payload_follows_column_key(self) -> None:
        tmp, db = _tmp_db("review_storage_ps.db")
        try:
            weak = UserProfile(user_id=100, user_name="alice")
            # 弱键先落 users 表（此前采集已存档），断点样本随后写入
            db.upsert_user(weak)
            db.add_partial_samples("run-1", [ForumMemberSample(
                profile=weak, target_forum_level=6,
                followed_forums=[FollowForumRecord(user_key=weak.canonical_key, fname="Y", level=8)],
            )])
            db.upsert_user(UserProfile(portrait="tb.1.aaa", user_id=100, user_name="alice"))

            samples = db.load_partial_samples("run-1")
            self.assertEqual(len(samples), 1)
            self.assertEqual(samples[0].profile.canonical_key, "tb.1.aaa")
            self.assertEqual(samples[0].profile.portrait, "tb.1.aaa")
            self.assertEqual(samples[0].followed_forums[0].user_key, "tb.1.aaa")
        finally:
            tmp.cleanup()


class TestPatchAuditPartialPayloadMerge(unittest.TestCase):
    """补丁审计: users 行缺辅助字段时，断点载荷回填须兜底合并而非覆盖。"""

    def test_payload_values_survive_when_users_row_field_empty(self) -> None:
        tmp, db = _tmp_db("review_storage_ps2.db")
        orig = AnalyticsDatabase._absorb_legacy_users
        try:
            weak = UserProfile(user_id=100, user_name="alice")
            db.upsert_user(weak)
            db.add_partial_samples("run-2", [ForumMemberSample(
                profile=weak, target_forum_level=6,
                followed_forums=[FollowForumRecord(user_key=weak.canonical_key, fname="Y", level=8)],
            )])
            # 模拟 users 行辅助字段丢失（数据漂移）：身份升级的 absorb 在读取
            # users 身份前把 user_name 抹空，载荷里的 "alice" 必须兜底存活。
            def _drift(self, conn, key, legacy_keys):
                conn.execute("UPDATE users SET user_name = '' WHERE user_key = ?", (key,))
                return orig(self, conn, key, legacy_keys)
            AnalyticsDatabase._absorb_legacy_users = _drift
            db.upsert_user(UserProfile(portrait="tb.1.ddd", user_id=100, user_name="alice"))

            samples = db.load_partial_samples("run-2")
            self.assertEqual(len(samples), 1)
            self.assertEqual(samples[0].profile.canonical_key, "tb.1.ddd")
            # user_name 不被空值覆盖（无条件覆写实现会在此失败）
            self.assertEqual(samples[0].profile.user_name, "alice")
            self.assertEqual(samples[0].profile.portrait, "tb.1.ddd")
        finally:
            AnalyticsDatabase._absorb_legacy_users = orig
            tmp.cleanup()


class TestBug07DrilldownDuplicateLevels(unittest.TestCase):
    def test_duplicate_records_take_highest_level(self) -> None:
        parent_meta = ForumSnapshotMeta(snapshot_id="p", forum_name="A", level_to_valid=4)
        profile = UserProfile(portrait="tb.1.u1", user_name="u1")
        sample = ForumMemberSample(
            profile=profile, target_forum_level=1,
            followed_forums=[
                FollowForumRecord(user_key=profile.canonical_key, fname="B", level=1),
                FollowForumRecord(user_key=profile.canonical_key, fname="B", level=10, exp=1000),
            ],
        )
        meta, matched = ForumCollector.build_drilldown_snapshot(
            parent_meta, [sample], "B", level_to_valid=4)
        self.assertEqual(len(matched), 1)
        self.assertEqual(matched[0].target_forum_level, 10)  # 不再取首条 Lv.1


if __name__ == "__main__":
    unittest.main()
