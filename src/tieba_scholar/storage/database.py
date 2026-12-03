"""SQLite WAL persistence layer for reproducible academic datasets and snapshots."""

from __future__ import annotations

import csv
import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from ..models import (
    FollowForumRecord,
    ForumMemberSample,
    ForumSnapshotMeta,
    UserDataset,
    UserPostRecord,
    UserProfile,
    UserRelationRecord,
    UserThreadRecord,
    utc_now_iso,
)

SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS users (
    user_key TEXT PRIMARY KEY,
    user_id INTEGER DEFAULT 0,
    portrait TEXT DEFAULT '',
    user_name TEXT DEFAULT '',
    nick_name TEXT DEFAULT '',
    tieba_uid INTEGER DEFAULT 0,
    gender TEXT DEFAULT 'unknown',
    age REAL DEFAULT 0.0,
    ip_location TEXT DEFAULT '',
    sign TEXT DEFAULT '',
    post_num INTEGER DEFAULT 0,
    thread_num INTEGER DEFAULT 0,
    fan_num INTEGER DEFAULT 0,
    follow_num INTEGER DEFAULT 0,
    forum_num INTEGER DEFAULT 0,
    is_vip INTEGER DEFAULT 0,
    follow_forums_hidden INTEGER DEFAULT 0,
    fetched_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS forum_snapshots (
    snapshot_id TEXT PRIMARY KEY,
    forum_name TEXT NOT NULL,
    fid INTEGER DEFAULT 0,
    sampling_strategy TEXT NOT NULL,
    pages_requested INTEGER DEFAULT 10,
    level_to_out INTEGER DEFAULT 4,
    level_to_valid INTEGER DEFAULT 4,
    total_sampled_users INTEGER DEFAULT 0,
    valid_users INTEGER DEFAULT 0,
    hidden_users INTEGER DEFAULT 0,
    filtered_low_level_users INTEGER DEFAULT 0,
    parent_snapshot_id TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS snapshot_members (
    snapshot_id TEXT NOT NULL,
    user_key TEXT NOT NULL,
    target_forum_level INTEGER DEFAULT 1,
    privacy_hidden INTEGER DEFAULT 0,
    PRIMARY KEY (snapshot_id, user_key),
    FOREIGN KEY (snapshot_id) REFERENCES forum_snapshots(snapshot_id) ON DELETE CASCADE,
    FOREIGN KEY (user_key) REFERENCES users(user_key) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS user_follow_forums (
    user_key TEXT NOT NULL,
    fname TEXT NOT NULL,
    fid INTEGER DEFAULT 0,
    level INTEGER DEFAULT 1,
    exp INTEGER DEFAULT 0,
    source TEXT DEFAULT 'follow_forums',
    PRIMARY KEY (user_key, fname),
    FOREIGN KEY (user_key) REFERENCES users(user_key) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS user_threads (
    user_key TEXT NOT NULL,
    tid INTEGER NOT NULL,
    pid INTEGER DEFAULT 0,
    fid INTEGER DEFAULT 0,
    fname TEXT DEFAULT '',
    title TEXT DEFAULT '',
    text TEXT DEFAULT '',
    view_num INTEGER DEFAULT 0,
    reply_num INTEGER DEFAULT 0,
    share_num INTEGER DEFAULT 0,
    agree INTEGER DEFAULT 0,
    disagree INTEGER DEFAULT 0,
    image_count INTEGER DEFAULT 0,
    emoji_count INTEGER DEFAULT 0,
    at_count INTEGER DEFAULT 0,
    create_time INTEGER DEFAULT 0,
    PRIMARY KEY (user_key, tid),
    FOREIGN KEY (user_key) REFERENCES users(user_key) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS user_posts (
    user_key TEXT NOT NULL,
    pid INTEGER NOT NULL,
    tid INTEGER NOT NULL,
    fid INTEGER DEFAULT 0,
    fname TEXT DEFAULT '',
    thread_title TEXT DEFAULT '',
    text TEXT DEFAULT '',
    is_comment INTEGER DEFAULT 0,
    image_count INTEGER DEFAULT 0,
    at_count INTEGER DEFAULT 0,
    create_time INTEGER DEFAULT 0,
    PRIMARY KEY (user_key, pid),
    FOREIGN KEY (user_key) REFERENCES users(user_key) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS user_relations (
    user_key TEXT NOT NULL,
    target_user_id INTEGER DEFAULT 0,
    target_portrait TEXT DEFAULT '',
    target_name TEXT DEFAULT '',
    relation_type TEXT NOT NULL,
    PRIMARY KEY (user_key, relation_type, target_portrait, target_user_id),
    FOREIGN KEY (user_key) REFERENCES users(user_key) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS ai_analyses (
    analysis_id INTEGER PRIMARY KEY AUTOINCREMENT,
    target_type TEXT NOT NULL,  -- 'user' | 'forum' | 'comparison'
    target_key TEXT NOT NULL,
    model_name TEXT NOT NULL,
    result_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_follow_forums_fname ON user_follow_forums(fname);
CREATE INDEX IF NOT EXISTS idx_user_posts_time ON user_posts(user_key, create_time);
CREATE INDEX IF NOT EXISTS idx_user_threads_time ON user_threads(user_key, create_time);
"""


class ScholarDatabase:
    """Thread-safe SQLite repository for snapshots, user histories, and AI analysis outputs."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        """Open a short-lived connection, commit on success, and always close it.

        ``sqlite3.Connection`` used directly as a context manager commits/rolls back
        but never closes the handle, which leaks file descriptors and (on Windows)
        keeps the database file locked so temporary directories cannot be removed.
        A fresh connection also needs ``PRAGMA foreign_keys=ON`` because that pragma
        is per-connection rather than persisted in the file.
        """
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)

    def upsert_user(self, profile: UserProfile) -> None:
        with self._connect() as conn:
            self._upsert_user_cur(conn, profile)

    @staticmethod
    def _upsert_user_cur(conn: sqlite3.Connection, p: UserProfile) -> None:
        conn.execute(
            """
            INSERT INTO users (
                user_key, user_id, portrait, user_name, nick_name, tieba_uid,
                gender, age, ip_location, sign, post_num, thread_num,
                fan_num, follow_num, forum_num, is_vip, follow_forums_hidden, fetched_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_key) DO UPDATE SET
                user_id = CASE WHEN excluded.user_id > 0 THEN excluded.user_id ELSE users.user_id END,
                portrait = CASE WHEN excluded.portrait != '' THEN excluded.portrait ELSE users.portrait END,
                user_name = CASE WHEN excluded.user_name != '' THEN excluded.user_name ELSE users.user_name END,
                nick_name = CASE WHEN excluded.nick_name != '' THEN excluded.nick_name ELSE users.nick_name END,
                tieba_uid = CASE WHEN excluded.tieba_uid > 0 THEN excluded.tieba_uid ELSE users.tieba_uid END,
                gender = CASE WHEN excluded.gender != 'unknown' THEN excluded.gender ELSE users.gender END,
                age = CASE WHEN excluded.age > 0 THEN excluded.age ELSE users.age END,
                ip_location = CASE WHEN excluded.ip_location != '' THEN excluded.ip_location ELSE users.ip_location END,
                sign = CASE WHEN excluded.sign != '' THEN excluded.sign ELSE users.sign END,
                post_num = MAX(users.post_num, excluded.post_num),
                thread_num = MAX(users.thread_num, excluded.thread_num),
                fan_num = MAX(users.fan_num, excluded.fan_num),
                follow_num = MAX(users.follow_num, excluded.follow_num),
                forum_num = MAX(users.forum_num, excluded.forum_num),
                is_vip = excluded.is_vip,
                follow_forums_hidden = excluded.follow_forums_hidden,
                fetched_at = excluded.fetched_at
            """,
            (
                p.canonical_key,
                p.user_id,
                p.portrait,
                p.user_name,
                p.nick_name,
                p.tieba_uid,
                p.gender,
                p.age,
                p.ip_location,
                p.sign,
                p.post_num,
                p.thread_num,
                p.fan_num,
                p.follow_num,
                p.forum_num,
                int(p.is_vip),
                int(p.follow_forums_hidden),
                p.fetched_at,
            ),
        )

    def save_forum_snapshot(
        self,
        meta: ForumSnapshotMeta,
        samples: list[ForumMemberSample],
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO forum_snapshots (
                    snapshot_id, forum_name, fid, sampling_strategy, pages_requested,
                    level_to_out, level_to_valid, total_sampled_users, valid_users,
                    hidden_users, filtered_low_level_users, parent_snapshot_id, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    meta.snapshot_id,
                    meta.forum_name,
                    meta.fid,
                    meta.sampling_strategy,
                    meta.pages_requested,
                    meta.level_to_out,
                    meta.level_to_valid,
                    meta.total_sampled_users,
                    meta.valid_users,
                    meta.hidden_users,
                    meta.filtered_low_level_users,
                    meta.parent_snapshot_id,
                    meta.created_at,
                ),
            )
            for sample in samples:
                self._upsert_user_cur(conn, sample.profile)
                ukey = sample.profile.canonical_key
                conn.execute(
                    """
                    INSERT OR REPLACE INTO snapshot_members (
                        snapshot_id, user_key, target_forum_level, privacy_hidden
                    ) VALUES (?, ?, ?, ?)
                    """,
                    (meta.snapshot_id, ukey, sample.target_forum_level, int(sample.privacy_hidden)),
                )
                for ff in sample.followed_forums:
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO user_follow_forums (
                            user_key, fname, fid, level, exp, source
                        ) VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (ukey, ff.fname, ff.fid, ff.level, ff.exp, ff.source),
                    )

    def load_forum_snapshot(
        self, snapshot_id: str
    ) -> tuple[ForumSnapshotMeta, list[ForumMemberSample]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM forum_snapshots WHERE snapshot_id = ?", (snapshot_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Snapshot not found: {snapshot_id}")
            meta = ForumSnapshotMeta(
                snapshot_id=row["snapshot_id"],
                forum_name=row["forum_name"],
                fid=row["fid"],
                sampling_strategy=row["sampling_strategy"],
                pages_requested=row["pages_requested"],
                level_to_out=row["level_to_out"],
                level_to_valid=row["level_to_valid"],
                total_sampled_users=row["total_sampled_users"],
                valid_users=row["valid_users"],
                hidden_users=row["hidden_users"],
                filtered_low_level_users=row["filtered_low_level_users"],
                parent_snapshot_id=row["parent_snapshot_id"],
                created_at=row["created_at"],
            )
            member_rows = conn.execute(
                """
                SELECT u.*, sm.target_forum_level, sm.privacy_hidden
                FROM snapshot_members sm
                JOIN users u ON u.user_key = sm.user_key
                WHERE sm.snapshot_id = ?
                """,
                (snapshot_id,),
            ).fetchall()

            samples: list[ForumMemberSample] = []
            for m in member_rows:
                profile = self._row_to_user(m)
                ff_rows = conn.execute(
                    "SELECT * FROM user_follow_forums WHERE user_key = ?",
                    (m["user_key"],),
                ).fetchall()
                follows = [
                    FollowForumRecord(
                        user_key=r["user_key"],
                        fname=r["fname"],
                        fid=r["fid"],
                        level=r["level"],
                        exp=r["exp"],
                        source=r["source"],
                    )
                    for r in ff_rows
                ]
                samples.append(
                    ForumMemberSample(
                        profile=profile,
                        target_forum_level=m["target_forum_level"],
                        followed_forums=follows,
                        privacy_hidden=bool(m["privacy_hidden"]),
                    )
                )
            return meta, samples

    def list_snapshots(self, limit: int = 50) -> list[ForumSnapshotMeta]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM forum_snapshots ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
            return [
                ForumSnapshotMeta(
                    snapshot_id=r["snapshot_id"],
                    forum_name=r["forum_name"],
                    fid=r["fid"],
                    sampling_strategy=r["sampling_strategy"],
                    pages_requested=r["pages_requested"],
                    level_to_out=r["level_to_out"],
                    level_to_valid=r["level_to_valid"],
                    total_sampled_users=r["total_sampled_users"],
                    valid_users=r["valid_users"],
                    hidden_users=r["hidden_users"],
                    filtered_low_level_users=r["filtered_low_level_users"],
                    parent_snapshot_id=r["parent_snapshot_id"],
                    created_at=r["created_at"],
                )
                for r in rows
            ]

    def save_user_dataset(self, dataset: UserDataset) -> None:
        with self._connect() as conn:
            self._upsert_user_cur(conn, dataset.profile)
            ukey = dataset.profile.canonical_key
            for ff in dataset.followed_forums:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO user_follow_forums (
                        user_key, fname, fid, level, exp, source
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (ukey, ff.fname, ff.fid, ff.level, ff.exp, ff.source),
                )
            for th in dataset.threads:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO user_threads (
                        user_key, tid, pid, fid, fname, title, text,
                        view_num, reply_num, share_num, agree, disagree,
                        image_count, emoji_count, at_count, create_time
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        ukey,
                        th.tid,
                        th.pid,
                        th.fid,
                        th.fname,
                        th.title,
                        th.text,
                        th.view_num,
                        th.reply_num,
                        th.share_num,
                        th.agree,
                        th.disagree,
                        th.image_count,
                        th.emoji_count,
                        th.at_count,
                        th.create_time,
                    ),
                )
            for post in dataset.posts:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO user_posts (
                        user_key, pid, tid, fid, fname, thread_title, text,
                        is_comment, image_count, at_count, create_time
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        ukey,
                        post.pid,
                        post.tid,
                        post.fid,
                        post.fname,
                        post.thread_title,
                        post.text,
                        int(post.is_comment),
                        post.image_count,
                        post.at_count,
                        post.create_time,
                    ),
                )
            for rel in (*dataset.followings, *dataset.followers):
                conn.execute(
                    """
                    INSERT OR REPLACE INTO user_relations (
                        user_key, target_user_id, target_portrait, target_name, relation_type
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        ukey,
                        rel.target_user_id,
                        rel.target_portrait,
                        rel.target_name,
                        rel.relation_type,
                    ),
                )

    def load_user_dataset(self, user_key: str) -> UserDataset:
        with self._connect() as conn:
            u_row = conn.execute("SELECT * FROM users WHERE user_key = ?", (user_key,)).fetchone()
            if u_row is None:
                raise KeyError(f"User not found: {user_key}")
            profile = self._row_to_user(u_row)
            follows = [
                FollowForumRecord(
                    user_key=r["user_key"],
                    fname=r["fname"],
                    fid=r["fid"],
                    level=r["level"],
                    exp=r["exp"],
                    source=r["source"],
                )
                for r in conn.execute(
                    "SELECT * FROM user_follow_forums WHERE user_key = ?", (user_key,)
                ).fetchall()
            ]
            threads = [
                UserThreadRecord(
                    user_key=r["user_key"],
                    tid=r["tid"],
                    pid=r["pid"],
                    fid=r["fid"],
                    fname=r["fname"],
                    title=r["title"],
                    text=r["text"],
                    view_num=r["view_num"],
                    reply_num=r["reply_num"],
                    share_num=r["share_num"],
                    agree=r["agree"],
                    disagree=r["disagree"],
                    image_count=r["image_count"],
                    emoji_count=r["emoji_count"],
                    at_count=r["at_count"],
                    create_time=r["create_time"],
                )
                for r in conn.execute(
                    "SELECT * FROM user_threads WHERE user_key = ? ORDER BY create_time DESC",
                    (user_key,),
                ).fetchall()
            ]
            posts = [
                UserPostRecord(
                    user_key=r["user_key"],
                    pid=r["pid"],
                    tid=r["tid"],
                    fid=r["fid"],
                    fname=r["fname"],
                    thread_title=r["thread_title"],
                    text=r["text"],
                    is_comment=bool(r["is_comment"]),
                    image_count=r["image_count"],
                    at_count=r["at_count"],
                    create_time=r["create_time"],
                )
                for r in conn.execute(
                    "SELECT * FROM user_posts WHERE user_key = ? ORDER BY create_time DESC",
                    (user_key,),
                ).fetchall()
            ]
            rels = conn.execute(
                "SELECT * FROM user_relations WHERE user_key = ?", (user_key,)
            ).fetchall()
            followings = [
                UserRelationRecord(
                    user_key=r["user_key"],
                    target_user_id=r["target_user_id"],
                    target_portrait=r["target_portrait"],
                    target_name=r["target_name"],
                    relation_type="following",
                )
                for r in rels
                if r["relation_type"] == "following"
            ]
            followers = [
                UserRelationRecord(
                    user_key=r["user_key"],
                    target_user_id=r["target_user_id"],
                    target_portrait=r["target_portrait"],
                    target_name=r["target_name"],
                    relation_type="follower",
                )
                for r in rels
                if r["relation_type"] == "follower"
            ]
            return UserDataset(
                profile=profile,
                followed_forums=follows,
                threads=threads,
                posts=posts,
                followings=followings,
                followers=followers,
            )

    def save_ai_analysis(
        self, target_type: str, target_key: str, model_name: str, result: dict[str, Any]
    ) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO ai_analyses (target_type, target_key, model_name, result_json, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    target_type,
                    target_key,
                    model_name,
                    json.dumps(result, ensure_ascii=False),
                    utc_now_iso(),
                ),
            )
            return int(cur.lastrowid or 0)

    def export_snapshot_csv(self, snapshot_id: str, output_csv: str | Path) -> Path:
        """Export user-forum bipartite edge table for R/SPSS/Gephi/Python downstream research."""
        _, samples = self.load_forum_snapshot(snapshot_id)
        out = Path(output_csv)
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(
                [
                    "user_key",
                    "display_name",
                    "target_forum_level",
                    "gender",
                    "age_years",
                    "ip_location",
                    "privacy_hidden",
                    "followed_fname",
                    "followed_level",
                    "followed_exp",
                ]
            )
            for s in samples:
                if not s.followed_forums:
                    writer.writerow(
                        [
                            s.profile.canonical_key,
                            s.profile.display_name,
                            s.target_forum_level,
                            s.profile.gender,
                            s.profile.age,
                            s.profile.ip_location,
                            s.privacy_hidden,
                            "",
                            "",
                            "",
                        ]
                    )
                for ff in s.followed_forums:
                    writer.writerow(
                        [
                            s.profile.canonical_key,
                            s.profile.display_name,
                            s.target_forum_level,
                            s.profile.gender,
                            s.profile.age,
                            s.profile.ip_location,
                            s.privacy_hidden,
                            ff.fname,
                            ff.level,
                            ff.effective_exp(),
                        ]
                    )
        return out

    @staticmethod
    def _row_to_user(row: sqlite3.Row) -> UserProfile:
        return UserProfile(
            user_id=row["user_id"],
            portrait=row["portrait"],
            user_name=row["user_name"],
            nick_name=row["nick_name"],
            tieba_uid=row["tieba_uid"],
            gender=row["gender"],
            age=row["age"],
            ip_location=row["ip_location"],
            sign=row["sign"],
            post_num=row["post_num"],
            thread_num=row["thread_num"],
            fan_num=row["fan_num"],
            follow_num=row["follow_num"],
            forum_num=row["forum_num"],
            is_vip=bool(row["is_vip"]),
            follow_forums_hidden=bool(row["follow_forums_hidden"]),
            fetched_at=row["fetched_at"],
        )
