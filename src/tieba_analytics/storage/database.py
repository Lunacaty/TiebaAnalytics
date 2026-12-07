"""SQLite WAL persistence layer for datasets and snapshots."""

from __future__ import annotations

import csv
import json
import logging
import math
import os
import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from dataclasses import replace
from pathlib import Path
from typing import Any, Iterator

from ..models import (
    FollowForumRecord,
    ForumMemberSample,
    ForumSnapshotMeta,
    UserDataset,
    expand_target_forums,
    UserPostRecord,
    UserProfile,
    UserRelationRecord,
    UserThreadRecord,
    utc_now_iso,
)

# PRAGMA 白名单：既用于语句级正则校验，也用于只读连接的 sqlite3 authorizer。
# database_list 等会泄露宿主机文件路径的 PRAGMA 一律不在名单内。
ALLOWED_READONLY_PRAGMAS = frozenset(
    {
        "table_info",
        "table_xinfo",
        "index_info",
        "index_list",
        "page_count",
        "page_size",
        "user_version",
        "schema_version",
    }
)

# authorizer 放行的动作：只读查询本身，以及 SQLite 在执行 SELECT/WITH 时
# 隐式发出的这些记账动作。除此之外一律 SQLITE_DENY（默认拒绝）。
_AUTHORIZER_ALLOWED_ACTIONS = frozenset(
    getattr(sqlite3, name)
    for name in (
        "SQLITE_SELECT",
        "SQLITE_READ",
        "SQLITE_FUNCTION",
        "SQLITE_TRANSACTION",
        "SQLITE_SAVEPOINT",
        "SQLITE_RECURSIVE",
    )
    if hasattr(sqlite3, name)
)

# 只读查询会被 SQLite 自身反复查询、且不泄露任何信息的 PRAGMA：
# - query_only：连接自身的只读开关；
# - data_version：FTS5 MATCH 编译期会读它，拦下会让所有 FTS5 虚表查询失败。
_AUTHORIZER_SAFE_PRAGMAS = frozenset({"query_only", "data_version"})


def _readonly_authorizer(
    action: int, arg1: str | None, arg2: str | None, dbname: str | None, source: str | None
) -> int:
    """Compile-time gate for the read-only connection.

    The statement-text regex only inspects the leading keyword, so a SELECT
    over pragma_database_list would slip through it. SQLite 3.16+ exposes
    every side-effect-free PRAGMA as a table-valued function, so the
    authorizer is the only place that can decide by what a statement does.
    """
    if action == getattr(sqlite3, "SQLITE_PRAGMA", -1):
        name = (arg1 or "").lower()
        if name in ALLOWED_READONLY_PRAGMAS or name in _AUTHORIZER_SAFE_PRAGMAS:
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY
    if action == getattr(sqlite3, "SQLITE_READ", -1):
        # pragma_xxx table-valued functions surface as a read of that table.
        if (arg1 or "").lower().startswith("pragma_"):
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_OK if action in _AUTHORIZER_ALLOWED_ACTIONS else sqlite3.SQLITE_DENY


SCHEMA_SQL = """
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
    failed_users INTEGER DEFAULT 0,
    parent_snapshot_id TEXT,
    scoped_follows INTEGER DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS snapshot_members (
    snapshot_id TEXT NOT NULL,
    user_key TEXT NOT NULL,
    target_forum_level INTEGER DEFAULT 1,
    privacy_hidden INTEGER DEFAULT 0,
    weight REAL DEFAULT 1.0,
    PRIMARY KEY (snapshot_id, user_key),
    FOREIGN KEY (snapshot_id) REFERENCES forum_snapshots(snapshot_id) ON DELETE CASCADE,
    FOREIGN KEY (user_key) REFERENCES users(user_key) ON DELETE CASCADE
);

-- Snapshot-scoped follow records so historical snapshots stay immutable even
-- when the same user is re-collected later.
CREATE TABLE IF NOT EXISTS snapshot_member_follows (
    snapshot_id TEXT NOT NULL,
    user_key TEXT NOT NULL,
    fname TEXT NOT NULL,
    fid INTEGER DEFAULT 0,
    level INTEGER DEFAULT 1,
    exp INTEGER DEFAULT 0,
    source TEXT DEFAULT 'follow_forums',
    PRIMARY KEY (snapshot_id, user_key, fname),
    FOREIGN KEY (snapshot_id) REFERENCES forum_snapshots(snapshot_id) ON DELETE CASCADE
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
CREATE INDEX IF NOT EXISTS idx_users_name ON users(user_name);
CREATE INDEX IF NOT EXISTS idx_users_user_id ON users(user_id);
CREATE INDEX IF NOT EXISTS idx_users_nick ON users(nick_name);
CREATE INDEX IF NOT EXISTS idx_users_ip ON users(ip_location);
CREATE INDEX IF NOT EXISTS idx_users_gender ON users(gender);
CREATE INDEX IF NOT EXISTS idx_users_fetched ON users(fetched_at);
CREATE INDEX IF NOT EXISTS idx_snapshots_forum ON forum_snapshots(forum_name);
CREATE INDEX IF NOT EXISTS idx_snapshot_members_user ON snapshot_members(user_key);

-- Generic "already collected" cache: forum compositions, user datasets, history payloads
CREATE TABLE IF NOT EXISTS collection_cache (
    cache_key TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    params_json TEXT NOT NULL,
    ref_id TEXT,
    coverage_start_ts INTEGER,
    coverage_end_ts INTEGER,
    payload_json TEXT,
    fetched_at TEXT NOT NULL
);

-- Raw activity events (archived so any future statistic can reuse them)
CREATE TABLE IF NOT EXISTS activity_events (
    forum_name TEXT NOT NULL,
    user_key TEXT NOT NULL,
    user_id INTEGER DEFAULT 0,
    portrait TEXT DEFAULT '',
    user_name TEXT DEFAULT '',
    ts INTEGER NOT NULL,
    kind TEXT NOT NULL,
    PRIMARY KEY (forum_name, user_key, ts, kind)
);
CREATE INDEX IF NOT EXISTS idx_activity_events_ts ON activity_events(forum_name, ts);
CREATE INDEX IF NOT EXISTS idx_activity_events_user ON activity_events(user_key);
CREATE INDEX IF NOT EXISTS idx_snapshot_follows_user ON snapshot_member_follows(user_key);
CREATE INDEX IF NOT EXISTS idx_ai_analyses_target ON ai_analyses(target_type, target_key, analysis_id DESC);

-- Covered calendar window per forum for activity-mode archives
CREATE TABLE IF NOT EXISTS activity_coverage (
    forum_name TEXT PRIMARY KEY,
    sort TEXT NOT NULL,
    coverage_start_ts INTEGER NOT NULL,
    coverage_end_ts INTEGER NOT NULL,
    max_users INTEGER DEFAULT 0,
    with_comments INTEGER DEFAULT 0,
    comment_limit INTEGER DEFAULT 0,
    max_reply_pages INTEGER DEFAULT 0,
    follow_forum_pages INTEGER DEFAULT 0,
    weight_window REAL DEFAULT 0,
    fetched_at TEXT NOT NULL
);

-- Multi-interval coverage (a forum can have disjoint archived windows).
CREATE TABLE IF NOT EXISTS activity_coverage_ranges (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    forum_name TEXT NOT NULL,
    sort TEXT NOT NULL,
    start_ts INTEGER NOT NULL,
    end_ts INTEGER NOT NULL,
    max_users INTEGER DEFAULT 0,
    with_comments INTEGER DEFAULT 0,
    comment_limit INTEGER DEFAULT 0,
    max_reply_pages INTEGER DEFAULT 0,
    follow_forum_pages INTEGER DEFAULT 0,
    weight_window REAL DEFAULT 0,
    fetched_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_coverage_ranges ON activity_coverage_ranges(forum_name, sort, start_ts, end_ts);

-- Resumable collection runs: cursor + partial samples survive interruptions.
CREATE TABLE IF NOT EXISTS collection_runs (
    run_key TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    params_json TEXT NOT NULL,
    stage TEXT NOT NULL DEFAULT 'running',
    cursor_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'running',   -- running | done | failed
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS collection_partial_samples (
    run_key TEXT NOT NULL,
    period_index INTEGER NOT NULL DEFAULT -1,
    user_key TEXT NOT NULL,
    target_forum_level INTEGER DEFAULT 0,
    privacy_hidden INTEGER DEFAULT 0,
    weight REAL DEFAULT 1.0,
    profile_json TEXT NOT NULL,
    follows_json TEXT NOT NULL,
    PRIMARY KEY (run_key, period_index, user_key)
);
CREATE INDEX IF NOT EXISTS idx_partial_samples_user ON collection_partial_samples(user_key);
"""


# FTS5 full-text indexes (kept separate so the core schema still works on
# SQLite builds without FTS5). Trigram tokenizer gives CJK-friendly substring
# matching (queries of >= 3 characters).
#: Column list appended after rowid when re-inserting a refreshed FTS row.
_FTS_COLUMNS = {
    "users_fts": ", user_key, nick_name, user_name, sign",
    "user_threads_fts": ", user_key, tid, fname, title, text",
    "user_posts_fts": ", user_key, pid, fname, thread_title, text",
}

#: SQLite integers are signed 64-bit; anything outside raises OverflowError.
MAX_SQLITE_INT = (1 << 63) - 1
MIN_SQLITE_INT = -(1 << 63)

FTS_SCHEMA_STATEMENTS = (
    "CREATE VIRTUAL TABLE IF NOT EXISTS users_fts USING fts5("
    "user_key UNINDEXED, nick_name, user_name, sign, tokenize='trigram')",
    "CREATE VIRTUAL TABLE IF NOT EXISTS user_threads_fts USING fts5("
    "user_key UNINDEXED, tid UNINDEXED, fname UNINDEXED, title, text, tokenize='trigram')",
    "CREATE VIRTUAL TABLE IF NOT EXISTS user_posts_fts USING fts5("
    "user_key UNINDEXED, pid UNINDEXED, fname UNINDEXED, thread_title, text, tokenize='trigram')",
)

# Avoid re-scanning all FTS tables on every AnalyticsDatabase() within a process.
_FTS_CHECKED: set[tuple[str, int, int]] = set()
_FTS_LOCK = threading.Lock()
logger = logging.getLogger(__name__)


class AnalyticsDatabase:
    """Thread-safe SQLite repository for snapshots, user histories, and AI analysis outputs."""

    @staticmethod
    def _like(keyword: str) -> str:
        """Build a LIKE pattern with escaped wildcards (use with ESCAPE '!').

        ``str(keyword)`` turned a ``None`` filter into the literal pattern
        ``"%None%"``, which matched rows containing the text "None".
        """
        escaped = str(keyword or "").replace("!", "!!").replace("%", "!%").replace("_", "!_")
        return f"%{escaped}%"

    @staticmethod
    def _int64(value: Any, default: int = 0) -> int:
        """Clamp an integer query parameter to SQLite's signed 64-bit range.

        Values beyond it raise OverflowError inside sqlite3 instead of being
        rejected at the boundary.
        """
        try:
            out = int(value)
        except (TypeError, ValueError, OverflowError):
            return default
        return max(MIN_SQLITE_INT, min(out, MAX_SQLITE_INT))

    @staticmethod
    def _page(limit: int, offset: int) -> tuple[int, int]:
        try:
            limit_i = int(limit)
        except (TypeError, ValueError, OverflowError):
            limit_i = 50
        try:
            offset_i = int(offset)
        except (TypeError, ValueError, OverflowError):
            offset_i = 0
        # SQLite binds integers as signed 64-bit; a larger offset raises OverflowError.
        return max(1, min(limit_i, 10000)), max(0, min(offset_i, (1 << 63) - 1))

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._fts_enabled = False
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
        try:
            conn.execute("PRAGMA foreign_keys=ON")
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
            # WAL is switched separately: concurrent open of a fresh DB can
            # transiently return "database is locked" during the mode change.
            for attempt in range(5):
                try:
                    conn.execute("PRAGMA journal_mode=WAL")
                    break
                except sqlite3.OperationalError as exc:
                    if "locked" not in str(exc).lower() or attempt == 4:
                        raise
                    time.sleep(0.05 * (attempt + 1))
            # Serialize migration checks so two processes cannot both ALTER.
            conn.execute("BEGIN IMMEDIATE")
            # Lightweight migration for databases created before later columns existed.
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(activity_coverage)").fetchall()}
            for column, ddl in (
                ("max_users", "ALTER TABLE activity_coverage ADD COLUMN max_users INTEGER DEFAULT 0"),
                ("with_comments", "ALTER TABLE activity_coverage ADD COLUMN with_comments INTEGER DEFAULT 0"),
                ("comment_limit", "ALTER TABLE activity_coverage ADD COLUMN comment_limit INTEGER DEFAULT 0"),
                ("max_reply_pages", "ALTER TABLE activity_coverage ADD COLUMN max_reply_pages INTEGER DEFAULT 0"),
                ("follow_forum_pages", "ALTER TABLE activity_coverage ADD COLUMN follow_forum_pages INTEGER DEFAULT 0"),
                ("weight_window", "ALTER TABLE activity_coverage ADD COLUMN weight_window REAL DEFAULT 0"),
            ):
                if column not in columns:
                    try:
                        conn.execute(ddl)
                    except sqlite3.OperationalError as exc:
                        if "duplicate column" not in str(exc).lower():
                            raise
            # activity_coverage_ranges 与 activity_coverage 同期演进，旧库同样需要补列，
            # 否则 set_activity_coverage 首次写入即抛 "no column named weight_window"。
            range_columns = {row["name"] for row in conn.execute("PRAGMA table_info(activity_coverage_ranges)").fetchall()}
            for column, ddl in (
                ("max_users", "ALTER TABLE activity_coverage_ranges ADD COLUMN max_users INTEGER DEFAULT 0"),
                ("with_comments", "ALTER TABLE activity_coverage_ranges ADD COLUMN with_comments INTEGER DEFAULT 0"),
                ("comment_limit", "ALTER TABLE activity_coverage_ranges ADD COLUMN comment_limit INTEGER DEFAULT 0"),
                ("max_reply_pages", "ALTER TABLE activity_coverage_ranges ADD COLUMN max_reply_pages INTEGER DEFAULT 0"),
                ("follow_forum_pages", "ALTER TABLE activity_coverage_ranges ADD COLUMN follow_forum_pages INTEGER DEFAULT 0"),
                ("weight_window", "ALTER TABLE activity_coverage_ranges ADD COLUMN weight_window REAL DEFAULT 0"),
            ):
                if column not in range_columns:
                    try:
                        conn.execute(ddl)
                    except sqlite3.OperationalError as exc:
                        if "duplicate column" not in str(exc).lower():
                            raise
            snap_cols = {row["name"] for row in conn.execute("PRAGMA table_info(forum_snapshots)").fetchall()}
            if "scoped_follows" not in snap_cols:
                try:
                    conn.execute("ALTER TABLE forum_snapshots ADD COLUMN scoped_follows INTEGER DEFAULT 0")
                except sqlite3.OperationalError as exc:
                    if "duplicate column" not in str(exc).lower():
                        raise
            if "failed_users" not in snap_cols:
                try:
                    conn.execute("ALTER TABLE forum_snapshots ADD COLUMN failed_users INTEGER DEFAULT 0")
                except sqlite3.OperationalError as exc:
                    if "duplicate column" not in str(exc).lower():
                        raise
            sm_cols = {row["name"] for row in conn.execute("PRAGMA table_info(snapshot_members)").fetchall()}
            if "weight" not in sm_cols:
                try:
                    conn.execute("ALTER TABLE snapshot_members ADD COLUMN weight REAL DEFAULT 1.0")
                except sqlite3.OperationalError as exc:
                    if "duplicate column" not in str(exc).lower():
                        raise
            try:
                # executescript() implicitly commits the pending transaction, so
                # running it here would end the BEGIN IMMEDIATE above and leave
                # FTS5 creation outside the write lock. One execute() per
                # statement keeps everything in the same transaction.
                for statement in FTS_SCHEMA_STATEMENTS:
                    conn.execute(statement)
                self._fts_enabled = True
            except sqlite3.OperationalError as exc:
                message = str(exc).lower()
                if "no such module" in message or "tokenizer" in message:
                    # SQLite build without FTS5/trigram -> degrade to LIKE search.
                    self._fts_enabled = False
                else:
                    raise
            if self._fts_enabled:
                try:
                    stat = os.stat(self.db_path)
                    path_key = (str(self.db_path.resolve()).lower(), int(stat.st_dev), int(stat.st_ino))
                except OSError:
                    path_key = (str(self.db_path.resolve()).lower(), 0, 0)
                with _FTS_LOCK:
                    checked = path_key in _FTS_CHECKED
                if not checked:
                    # Commit migrations first, then rebuild under BEGIN IMMEDIATE so
                    # the read->write upgrade cannot hit SQLITE_BUSY.
                    conn.commit()
                    if self._maybe_rebuild_fts(conn):
                        with _FTS_LOCK:
                            _FTS_CHECKED.add(path_key)

    def _maybe_rebuild_fts(self, conn: sqlite3.Connection) -> bool:
        """Rebuild FTS indexes when row counts OR text content signatures drift.

        Returns ``True`` when the index is known to be in sync (or was rebuilt).
        """
        try:
            conn.execute("BEGIN IMMEDIATE")

            def sig(base_sql: str, fts_sql: str) -> tuple[int, int]:
                base = conn.execute(base_sql).fetchone()
                fts = conn.execute(fts_sql).fetchone()
                return (
                    (int(base[0]) if base else 0, int(base[1] or 0) if base else 0),
                    (int(fts[0]) if fts else 0, int(fts[1] or 0) if fts else 0),
                )

            user_sig = sig(
                "SELECT COUNT(*), COALESCE(SUM(LENGTH(COALESCE(nick_name,''))+LENGTH(COALESCE(user_name,''))+LENGTH(COALESCE(sign,''))),0) FROM users",
                "SELECT COUNT(*), COALESCE(SUM(LENGTH(COALESCE(nick_name,''))+LENGTH(COALESCE(user_name,''))+LENGTH(COALESCE(sign,''))),0) FROM users_fts",
            )
            thread_sig = sig(
                "SELECT COUNT(*), COALESCE(SUM(LENGTH(COALESCE(title,''))+LENGTH(COALESCE(text,''))),0) FROM user_threads",
                "SELECT COUNT(*), COALESCE(SUM(LENGTH(COALESCE(title,''))+LENGTH(COALESCE(text,''))),0) FROM user_threads_fts",
            )
            post_sig = sig(
                "SELECT COUNT(*), COALESCE(SUM(LENGTH(COALESCE(thread_title,''))+LENGTH(COALESCE(text,''))),0) FROM user_posts",
                "SELECT COUNT(*), COALESCE(SUM(LENGTH(COALESCE(thread_title,''))+LENGTH(COALESCE(text,''))),0) FROM user_posts_fts",
            )
            if user_sig[0] != user_sig[1] or thread_sig[0] != thread_sig[1] or post_sig[0] != post_sig[1]:
                self._rebuild_fts_conn(conn)
            else:
                # M-10: 等长文本漂移（如 nick_name "AAA" -> "BBB"）不会改变
                # COUNT/SUM(LENGTH) 签名；逐行比对基表与 FTS 的实际内容。
                drift = False
                for sql in (
                    "SELECT EXISTS(SELECT 1 FROM users u LEFT JOIN users_fts f ON f.rowid = u.rowid "
                    "WHERE f.rowid IS NULL OR f.user_key != u.user_key "
                    "OR COALESCE(f.nick_name,'') != COALESCE(u.nick_name,'') "
                    "OR COALESCE(f.user_name,'') != COALESCE(u.user_name,'') "
                    "OR COALESCE(f.sign,'') != COALESCE(u.sign,''))",
                    "SELECT EXISTS(SELECT 1 FROM user_threads t LEFT JOIN user_threads_fts f ON f.rowid = t.rowid "
                    "WHERE f.rowid IS NULL OR f.user_key != t.user_key OR f.tid != t.tid "
                    "OR COALESCE(f.fname,'') != COALESCE(t.fname,'') "
                    "OR COALESCE(f.title,'') != COALESCE(t.title,'') "
                    "OR COALESCE(f.text,'') != COALESCE(t.text,''))",
                    "SELECT EXISTS(SELECT 1 FROM user_posts p LEFT JOIN user_posts_fts f ON f.rowid = p.rowid "
                    "WHERE f.rowid IS NULL OR f.user_key != p.user_key OR f.pid != p.pid "
                    "OR COALESCE(f.fname,'') != COALESCE(p.fname,'') "
                    "OR COALESCE(f.thread_title,'') != COALESCE(p.thread_title,'') "
                    "OR COALESCE(f.text,'') != COALESCE(p.text,''))",
                ):
                    if conn.execute(sql).fetchone()[0]:
                        drift = True
                        break
                if drift:
                    self._rebuild_fts_conn(conn)
            conn.commit()
            return True
        except sqlite3.OperationalError as exc:
            conn.rollback()
            logger.warning("FTS rebuild skipped (will retry next process): %s", exc)
            return False

    def _rebuild_fts_conn(self, conn: sqlite3.Connection) -> None:
        for table in ("users_fts", "user_threads_fts", "user_posts_fts"):
            conn.execute(f"DELETE FROM {table}")
        conn.executemany(
            "INSERT INTO users_fts(rowid, user_key, nick_name, user_name, sign) VALUES (?, ?, ?, ?, ?)",
            [
                (r["rowid"], r["user_key"], r["nick_name"], r["user_name"], r["sign"])
                for r in conn.execute("SELECT rowid, user_key, nick_name, user_name, sign FROM users").fetchall()
            ],
        )
        conn.executemany(
            "INSERT INTO user_threads_fts(rowid, user_key, tid, fname, title, text) VALUES (?, ?, ?, ?, ?, ?)",
            [
                (r["rowid"], r["user_key"], r["tid"], r["fname"], r["title"], r["text"])
                for r in conn.execute("SELECT rowid, user_key, tid, fname, title, text FROM user_threads").fetchall()
            ],
        )
        conn.executemany(
            "INSERT INTO user_posts_fts(rowid, user_key, pid, fname, thread_title, text) VALUES (?, ?, ?, ?, ?, ?)",
            [
                (r["rowid"], r["user_key"], r["pid"], r["fname"], r["thread_title"], r["text"])
                for r in conn.execute("SELECT rowid, user_key, pid, fname, thread_title, text FROM user_posts").fetchall()
            ],
        )

    def rebuild_fts(self) -> None:
        if not self._fts_enabled:
            return
        with self._connect() as conn:
            self._rebuild_fts_conn(conn)

    def _fts_refresh_user(self, conn: sqlite3.Connection, user_key: str) -> None:
        if not self._fts_enabled:
            return
        row = conn.execute(
            "SELECT rowid, nick_name, user_name, sign FROM users WHERE user_key = ?", (user_key,)
        ).fetchone()
        if row is not None:
            # Delete by rowid (user_key is UNINDEXED and would scan the FTS table).
            conn.execute("DELETE FROM users_fts WHERE rowid = ?", (row["rowid"],))
            conn.execute(
                "INSERT INTO users_fts(rowid, user_key, nick_name, user_name, sign) VALUES (?, ?, ?, ?, ?)",
                (row["rowid"], user_key, row["nick_name"], row["user_name"], row["sign"]),
            )
        else:
            conn.execute("DELETE FROM users_fts WHERE user_key = ?", (user_key,))

    def _fts_refresh_users(self, conn: sqlite3.Connection, user_keys: list[str]) -> None:
        """Batch refresh for many users (used by snapshot writes)."""
        if not self._fts_enabled or not user_keys:
            return
        keys = list(dict.fromkeys(user_keys))
        for start in range(0, len(keys), 500):
            chunk = keys[start : start + 500]
            placeholders = ",".join("?" * len(chunk))
            rows = conn.execute(
                f"SELECT rowid, user_key, nick_name, user_name, sign FROM users "
                f"WHERE user_key IN ({placeholders})",
                chunk,
            ).fetchall()
            for r in rows:
                conn.execute("DELETE FROM users_fts WHERE rowid = ?", (r["rowid"],))
            conn.executemany(
                "INSERT INTO users_fts(rowid, user_key, nick_name, user_name, sign) VALUES (?, ?, ?, ?, ?)",
                [(r["rowid"], r["user_key"], r["nick_name"], r["user_name"], r["sign"]) for r in rows],
            )

    def _fts_refresh_contents(self, conn: sqlite3.Connection, user_key: str) -> None:
        """Re-index one user's threads and posts.

        Rowids come from the indexed base tables and drive a rowid-keyed delete:
        filtering the FTS tables by ``user_key`` (an UNINDEXED column) forced a
        full virtual-table scan on every write.
        """
        if not self._fts_enabled:
            return
        threads = conn.execute(
            "SELECT rowid, tid, fname, title, text FROM user_threads WHERE user_key = ?", (user_key,)
        ).fetchall()
        self._fts_replace(conn, "user_threads_fts", [
            (r["rowid"], user_key, r["tid"], r["fname"], r["title"], r["text"]) for r in threads
        ])
        posts = conn.execute(
            "SELECT rowid, pid, fname, thread_title, text FROM user_posts WHERE user_key = ?", (user_key,)
        ).fetchall()
        self._fts_replace(conn, "user_posts_fts", [
            (r["rowid"], user_key, r["pid"], r["fname"], r["thread_title"], r["text"]) for r in posts
        ])

    @staticmethod
    def _fts_replace(conn: sqlite3.Connection, table: str, rows: list[tuple[Any, ...]]) -> None:
        """Batch-replace FTS rows keyed by rowid: one executemany each way."""
        if not rows:
            return
        conn.executemany(f"DELETE FROM {table} WHERE rowid = ?", [(r[0],) for r in rows])
        placeholders = ",".join("?" * len(rows[0]))
        # FTS5 maps positional VALUES to its declared columns, so the rowid column
        # has to be named explicitly.
        conn.executemany(
            f"INSERT INTO {table}(rowid{_FTS_COLUMNS[table]}) VALUES ({placeholders})",
            [tuple(r) for r in rows],
        )

    def upsert_user(self, profile: UserProfile) -> None:
        with self._connect() as conn:
            # 先读后写（_upsert_user_cur 内含 SELECT + 合并），锁库串行化，
            # 避免并发写同一旧身份键时的 TOCTOU 竞态。
            conn.execute("BEGIN IMMEDIATE")
            ukey = self._upsert_user_cur(conn, profile)
            self._fts_refresh_user(conn, ukey)

    #: Every table keyed by ``user_key`` that must follow a key upgrade.
    _USER_KEY_TABLES = (
        "user_follow_forums",
        "user_threads",
        "user_posts",
        "user_relations",
        "snapshot_members",
        "snapshot_member_follows",
        "activity_events",
        "collection_partial_samples",
    )

    @staticmethod
    def _legacy_user_keys(conn: sqlite3.Connection, p: UserProfile) -> list[str]:
        """Rows keyed by a weaker identity (uid:<id> / un:<name>) for this user."""
        try:
            key = p.canonical_key
        except ValueError:
            return []
        candidates: list[str] = []
        if p.user_id:
            candidates.append(f"uid:{p.user_id}")
        if p.user_name:
            candidates.append(f"un:{p.user_name}")
        candidates = [c for c in dict.fromkeys(candidates) if c != key]
        if not candidates:
            return []
        placeholders = ",".join("?" * len(candidates))
        rows = conn.execute(
            f"SELECT user_key FROM users WHERE user_key IN ({placeholders})", candidates
        ).fetchall()
        return [r["user_key"] for r in rows]

    @staticmethod
    def _merge_user_fields(p: UserProfile, row: sqlite3.Row) -> UserProfile:
        """Fill a profile from a legacy row without ever weakening a known field."""
        overrides: dict[str, Any] = {}
        for name in ("portrait", "user_name", "nick_name", "ip_location", "sign"):
            if not getattr(p, name) and row[name]:
                overrides[name] = row[name]
        if not p.user_id and row["user_id"]:
            overrides["user_id"] = int(row["user_id"])
        if not p.tieba_uid and row["tieba_uid"]:
            overrides["tieba_uid"] = int(row["tieba_uid"])
        if p.gender in ("", "unknown") and row["gender"] not in ("", "unknown", None):
            overrides["gender"] = row["gender"]
        if not p.age and row["age"]:
            overrides["age"] = float(row["age"])
        for name in ("post_num", "thread_num", "fan_num", "follow_num", "forum_num"):
            if int(row[name] or 0) > int(getattr(p, name) or 0):
                overrides[name] = int(row[name])
        if row["is_vip"] and not p.is_vip:
            overrides["is_vip"] = True
        if row["follow_forums_hidden"] and not p.follow_forums_hidden and not getattr(p, "follow_forums_fetched", False):
            overrides["follow_forums_hidden"] = True
        if row["fetched_at"] and row["fetched_at"] > (p.fetched_at or ""):
            overrides["fetched_at"] = row["fetched_at"]
        return replace(p, **overrides) if overrides else p

    def _recount_snapshot_stats(self, conn: sqlite3.Connection, snapshot_id: str) -> None:
        """Recompute a snapshot's aggregate counters from its current member rows.

        Kept in one place so delete_user and _absorb_legacy_users cannot drift:
        folding two member rows into one, or deleting a user, both change the
        same three counters.
        """
        snap_meta = conn.execute(
            "SELECT forum_name, level_to_valid, scoped_follows FROM forum_snapshots WHERE snapshot_id = ?",
            (snapshot_id,),
        ).fetchone()
        if snap_meta is None:
            return
        # L-01: level_to_valid 允许 NULL，直接 int() 会抛 TypeError 并回滚整个事务；
        # scoped 判定需兼容旧库标志位为 0 但 snapshot_member_follows 已有数据的情况。
        ltv = snap_meta["level_to_valid"] if snap_meta["level_to_valid"] is not None else 1
        scoped = bool(snap_meta["scoped_follows"]) or conn.execute(
            "SELECT 1 FROM snapshot_member_follows WHERE snapshot_id = ? LIMIT 1",
            (snapshot_id,),
        ).fetchone() is not None
        follow_table = "snapshot_member_follows" if scoped else "user_follow_forums"
        scope_clause = "AND f.snapshot_id = sm.snapshot_id" if scoped else ""
        # BUG-02: 下钻快照名 "A ∩ B" 必须展开，A、B 自身不得计入有效跨吧关注。
        targets = sorted(expand_target_forums(snap_meta["forum_name"]))
        target_ph = ",".join("?" * len(targets))
        valid_sql = (
            "SELECT COUNT(*) FROM snapshot_members sm "
            "WHERE sm.snapshot_id = ? AND sm.privacy_hidden = 0 AND EXISTS ("
            f"SELECT 1 FROM {follow_table} f WHERE f.user_key = sm.user_key "
            f"AND f.fname NOT IN ({target_ph}) AND f.level >= ? {scope_clause})"
        )
        valid = conn.execute(valid_sql, (snapshot_id, *targets, int(ltv))).fetchone()[0]
        conn.execute(
            "UPDATE forum_snapshots SET "
            "total_sampled_users = (SELECT COUNT(*) FROM snapshot_members WHERE snapshot_id = ?), "
            "hidden_users = (SELECT COUNT(*) FROM snapshot_members WHERE snapshot_id = ? AND privacy_hidden = 1), "
            "valid_users = ? WHERE snapshot_id = ?",
            (snapshot_id, snapshot_id, int(valid), snapshot_id),
        )

    @staticmethod
    def _fts_delete_by_rowids(conn: sqlite3.Connection, fts_table: str, ids: list[int]) -> None:
        """NEW-03: rowid IN 批删按 500 分块，避免触发 SQLITE_MAX_VARIABLE_NUMBER。"""
        if not ids:
            return
        for start in range(0, len(ids), 500):
            chunk = ids[start:start + 500]
            placeholders = ",".join("?" * len(chunk))
            conn.execute(f"DELETE FROM {fts_table} WHERE rowid IN ({placeholders})", chunk)

    def _absorb_legacy_users(
        self, conn: sqlite3.Connection, key: str, legacy_keys: list[str]
    ) -> None:
        """Move every child row of a legacy key onto ``key``, then drop the old row.

        ``UPDATE OR IGNORE`` keeps a row that already exists under the target key
        (a duplicate); the follow-up DELETE clears exactly those stragglers before
        the parent row is removed, so the CASCADE never orphans anything. FTS
        rows are keyed by rowid, so every FTS-indexed base row is de-indexed
        before it is deleted or re-keyed; the historical AI analyses and
        collection caches follow the identity upgrade as well.
        """
        # BUG-04: folding two snapshot_members rows (weak + strong key) into one
        # changes the snapshot headline counters; record every affected snapshot
        # before the rows move so they can be recomputed at the end.
        affected_snapshots = {
            r["snapshot_id"]
            for r in conn.execute(
                "SELECT DISTINCT snapshot_id FROM snapshot_members WHERE user_key IN ("
                + ",".join("?" * (1 + len(legacy_keys))) + ")",
                (key, *legacy_keys),
            ).fetchall()
        }
        for old in legacy_keys:
            if self._fts_enabled:
                for table, fts_table in (
                    ("users", "users_fts"),
                    ("user_threads", "user_threads_fts"),
                    ("user_posts", "user_posts_fts"),
                ):
                    ids = [
                        r["rowid"]
                        for r in conn.execute(
                            f"SELECT rowid FROM {table} WHERE user_key = ?", (old,)
                        ).fetchall()
                    ]
                    self._fts_delete_by_rowids(conn, fts_table, ids)
            # H-04: 主键冲突时先把旧键的可合并指标并入目标行，再清理旧键残留，
            # 避免 UPDATE OR IGNORE + DELETE 永久丢弃旧键下更高的等级/经验/正文。
            conn.execute(
                """
                INSERT INTO user_follow_forums (user_key, fname, fid, level, exp, source)
                SELECT ?, fname, fid, level, exp, source FROM user_follow_forums WHERE user_key = ?
                ON CONFLICT(user_key, fname) DO UPDATE SET
                    fid = CASE WHEN user_follow_forums.fid > 0 THEN user_follow_forums.fid ELSE excluded.fid END,
                    level = MAX(user_follow_forums.level, excluded.level),
                    exp = MAX(user_follow_forums.exp, excluded.exp),
                    source = CASE WHEN user_follow_forums.source != '' THEN user_follow_forums.source ELSE excluded.source END
                """,
                (key, old),
            )
            conn.execute(
                """
                INSERT INTO snapshot_member_follows (snapshot_id, user_key, fname, fid, level, exp, source)
                SELECT snapshot_id, ?, fname, fid, level, exp, source FROM snapshot_member_follows WHERE user_key = ?
                ON CONFLICT(snapshot_id, user_key, fname) DO UPDATE SET
                    fid = CASE WHEN snapshot_member_follows.fid > 0 THEN snapshot_member_follows.fid ELSE excluded.fid END,
                    level = MAX(snapshot_member_follows.level, excluded.level),
                    exp = MAX(snapshot_member_follows.exp, excluded.exp),
                    source = CASE WHEN snapshot_member_follows.source != '' THEN snapshot_member_follows.source ELSE excluded.source END
                """,
                (key, old),
            )
            conn.execute(
                """
                INSERT INTO user_threads (user_key, tid, pid, fid, fname, title, text,
                    view_num, reply_num, share_num, agree, disagree,
                    image_count, emoji_count, at_count, create_time)
                SELECT ?, tid, pid, fid, fname, title, text,
                    view_num, reply_num, share_num, agree, disagree,
                    image_count, emoji_count, at_count, create_time FROM user_threads WHERE user_key = ?
                ON CONFLICT(user_key, tid) DO UPDATE SET
                    pid = CASE WHEN user_threads.pid > 0 THEN user_threads.pid ELSE excluded.pid END,
                    fid = CASE WHEN user_threads.fid > 0 THEN user_threads.fid ELSE excluded.fid END,
                    fname = CASE WHEN user_threads.fname != '' THEN user_threads.fname ELSE excluded.fname END,
                    title = CASE WHEN user_threads.title != '' THEN user_threads.title ELSE excluded.title END,
                    text = CASE WHEN user_threads.text != '' THEN user_threads.text ELSE excluded.text END,
                    view_num = MAX(user_threads.view_num, excluded.view_num),
                    reply_num = MAX(user_threads.reply_num, excluded.reply_num),
                    share_num = MAX(user_threads.share_num, excluded.share_num),
                    agree = MAX(user_threads.agree, excluded.agree),
                    disagree = MAX(user_threads.disagree, excluded.disagree),
                    image_count = MAX(user_threads.image_count, excluded.image_count),
                    emoji_count = MAX(user_threads.emoji_count, excluded.emoji_count),
                    at_count = MAX(user_threads.at_count, excluded.at_count),
                    create_time = CASE WHEN user_threads.create_time > 0 THEN user_threads.create_time ELSE excluded.create_time END
                """,
                (key, old),
            )
            # M-02: 与 save_user_dataset 一致——旧弱键里的 0 值不得覆盖强键行
            # 已有的合法 tid/fid。
            conn.execute(
                """
                INSERT INTO user_posts (user_key, pid, tid, fid, fname, thread_title, text,
                    is_comment, image_count, at_count, create_time)
                SELECT ?, pid, tid, fid, fname, thread_title, text,
                    is_comment, image_count, at_count, create_time FROM user_posts WHERE user_key = ?
                ON CONFLICT(user_key, pid) DO UPDATE SET
                    tid = CASE WHEN user_posts.tid > 0 THEN user_posts.tid ELSE excluded.tid END,
                    fid = CASE WHEN user_posts.fid > 0 THEN user_posts.fid ELSE excluded.fid END,
                    fname = CASE WHEN user_posts.fname != '' THEN user_posts.fname ELSE excluded.fname END,
                    thread_title = CASE WHEN user_posts.thread_title != '' THEN user_posts.thread_title ELSE excluded.thread_title END,
                    text = CASE WHEN user_posts.text != '' THEN user_posts.text ELSE excluded.text END,
                    is_comment = MAX(user_posts.is_comment, excluded.is_comment),
                    image_count = MAX(user_posts.image_count, excluded.image_count),
                    at_count = MAX(user_posts.at_count, excluded.at_count),
                    create_time = CASE WHEN user_posts.create_time > 0 THEN user_posts.create_time ELSE excluded.create_time END
                """,
                (key, old),
            )
            conn.execute(
                """
                INSERT INTO snapshot_members (snapshot_id, user_key, target_forum_level, privacy_hidden, weight)
                SELECT snapshot_id, ?, target_forum_level, privacy_hidden, weight FROM snapshot_members WHERE user_key = ?
                ON CONFLICT(snapshot_id, user_key) DO UPDATE SET
                    target_forum_level = MAX(snapshot_members.target_forum_level, excluded.target_forum_level),
                    privacy_hidden = MIN(snapshot_members.privacy_hidden, excluded.privacy_hidden),
                    weight = MAX(snapshot_members.weight, excluded.weight)
                """,
                (key, old),
            )
            # BUG-01: activity_events 的迁移必须逐字段合并（同 remap_activity_user_keys）：
            # UPDATE OR IGNORE 遇主键冲突会跳过，随后的 DELETE 把旧行的 user_id/
            # user_name 一起删掉；非冲突行 user_key 改强键后 portrait 仍是空串，
            # 续采恢复 prior_events 时会被重新降级回弱键、同一用户分裂成两个实体。
            # 身份取合并后的 users 行（当前已知最强身份）。
            identity = conn.execute(
                "SELECT portrait, user_id, user_name FROM users WHERE user_key = ?", (key,)
            ).fetchone()
            strong_portrait = str(identity["portrait"] or "") if identity is not None else ""
            strong_uid = int(identity["user_id"] or 0) if identity is not None else 0
            strong_name = str(identity["user_name"] or "") if identity is not None else ""
            ev_rows = conn.execute(
                "SELECT forum_name, user_id, portrait, user_name, ts, kind FROM activity_events WHERE user_key = ?",
                (old,),
            ).fetchall()
            for ev in ev_rows:
                conn.execute(
                    """
                    INSERT INTO activity_events
                        (forum_name, user_key, user_id, portrait, user_name, ts, kind)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(forum_name, user_key, ts, kind) DO UPDATE SET
                        user_id = CASE WHEN excluded.user_id > 0 THEN excluded.user_id ELSE activity_events.user_id END,
                        portrait = CASE WHEN excluded.portrait != '' THEN excluded.portrait ELSE activity_events.portrait END,
                        user_name = CASE WHEN excluded.user_name != '' THEN excluded.user_name ELSE activity_events.user_name END
                    """,
                    (
                        ev["forum_name"], key,
                        strong_uid or int(ev["user_id"] or 0),
                        strong_portrait or str(ev["portrait"] or ""),
                        strong_name or str(ev["user_name"] or ""),
                        int(ev["ts"]), str(ev["kind"]),
                    ),
                )
            # BUG-02: 断点样本迁移时同步重写 profile_json / follows_json 里的身份，
            # 否则 user_key 列已是强键而载荷仍是弱键，续采写库与主键脱节。
            ps_rows = conn.execute(
                "SELECT rowid, profile_json, follows_json FROM collection_partial_samples WHERE user_key = ?",
                (old,),
            ).fetchall()
            for ps in ps_rows:
                try:
                    pobj = json.loads(ps["profile_json"])
                    fobj = json.loads(ps["follows_json"])
                except ValueError:
                    continue
                if isinstance(pobj, dict):
                    # 补丁审计: 用户行可能缺某辅助字段，回填用兜底合并，不覆盖
                    # 载荷里已有的更完整值；user_key 对 UserProfile 是冗余键
                    # （profile_from_dict 会忽略未知字段），不再写入。
                    pobj["portrait"] = strong_portrait or pobj.get("portrait") or ""
                    pobj["user_id"] = strong_uid or int(pobj.get("user_id") or 0)
                    pobj["user_name"] = strong_name or pobj.get("user_name") or ""
                if isinstance(fobj, list):
                    for fitem in fobj:
                        if isinstance(fitem, dict):
                            fitem["user_key"] = key
                conn.execute(
                    "UPDATE OR IGNORE collection_partial_samples SET user_key = ?, profile_json = ?, follows_json = ? WHERE rowid = ?",
                    (key, json.dumps(pobj, ensure_ascii=False), json.dumps(fobj, ensure_ascii=False), ps["rowid"]),
                )
            for table in self._USER_KEY_TABLES:
                conn.execute(
                    f"UPDATE OR IGNORE {table} SET user_key = ? WHERE user_key = ?", (key, old)
                )
            for table in self._USER_KEY_TABLES:
                conn.execute(f"DELETE FROM {table} WHERE user_key = ?", (old,))
            # M-06: user_relations 的复合主键含 (target_portrait, target_user_id)，
            # 通用迁移不会合并强弱形态。补两次清理：只保留含正 uid 的强形态边。
            conn.execute(
                "DELETE FROM user_relations WHERE user_key = ? AND target_portrait = '' "
                "AND target_user_id > 0 AND EXISTS (SELECT 1 FROM user_relations s "
                "WHERE s.user_key = user_relations.user_key "
                "AND s.relation_type = user_relations.relation_type "
                "AND s.target_user_id = user_relations.target_user_id "
                "AND s.target_portrait != '')",
                (key,),
            )
            conn.execute(
                "DELETE FROM user_relations WHERE user_key = ? AND target_user_id = 0 "
                "AND target_portrait != '' AND EXISTS (SELECT 1 FROM user_relations s "
                "WHERE s.user_key = user_relations.user_key "
                "AND s.relation_type = user_relations.relation_type "
                "AND s.target_portrait = user_relations.target_portrait "
                "AND s.target_user_id > 0)",
                (key,),
            )
            conn.execute("DELETE FROM users WHERE user_key = ?", (old,))
            # 旧键的历史画像与采集缓存一并迁移，否则身份升级后历史 AI 画像失联，
            # delete_user(new_key) 也会遗留孤儿记录。
            conn.execute(
                "UPDATE ai_analyses SET target_key = ? WHERE target_type = 'user' AND target_key = ?",
                (key, old),
            )
            conn.execute(
                "UPDATE collection_cache SET ref_id = ? WHERE kind = 'user' AND ref_id = ?",
                (key, old),
            )
        for sid in affected_snapshots:
            self._recount_snapshot_stats(conn, sid)

    def _upsert_user_cur(self, conn: sqlite3.Connection, p: UserProfile) -> str:
        # A user first stored without a portrait lands under "uid:<id>"; once the
        # portrait is known the canonical key changes and ON CONFLICT(user_key)
        # no longer matches, leaving a second row for the same person. Fold the
        # legacy rows in first so one user is always one row.
        # H-03（反向身份冲突）：已以强键入库的用户，后续入口可能只携带弱身份
        # （portrait 为空）再次写入，canonical_key 会落在 uid:/un: 上，与已有
        # 强键行不命中 ON CONFLICT(user_key)，users 表分裂为多行。先按
        # user_id / user_name 反查已存在的强键行并复用其 portrait。
        # M-02: 身份字段先归一化——UserProfile.canonical_key 会 strip，但直接写入
        # 的列值不会，"   " 会作为脏 portrait 落库并绕过下面的强键反查。
        stripped_portrait = (p.portrait or "").strip()
        stripped_name = (p.user_name or "").strip()
        # R16-L01: 非正 user_id 归一为 0，否则会写出 uid:-5 并在弱键反查时
        # 被 not p.user_id 判为「有 id」而跳过合并。
        norm_uid = int(p.user_id) if int(p.user_id or 0) > 0 else 0
        if (
            stripped_portrait != (p.portrait or "")
            or stripped_name != (p.user_name or "")
            or norm_uid != (p.user_id or 0)
        ):
            p = replace(p, portrait=stripped_portrait, user_name=stripped_name, user_id=norm_uid)
        if not p.portrait:
            row = conn.execute(
                "SELECT * FROM users WHERE portrait != '' AND ("
                "(? > 0 AND user_id = ?) OR (? != '' AND user_name = ?)) "
                "ORDER BY fetched_at DESC LIMIT 1",
                (p.user_id, p.user_id, p.user_name, p.user_name),
            ).fetchone()
            if row is None and p.user_id <= 0 and p.user_name:
                # 弱键对弱键：库中已有 uid:<id> 行且 user_name 相同（先以
                # uid:200 入库、后仅带 user_name 再来），否则会分裂出 un:<name>。
                row = conn.execute(
                    "SELECT * FROM users WHERE portrait = '' AND user_id > 0 AND user_name = ? "
                    "ORDER BY fetched_at DESC LIMIT 1",
                    (p.user_name,),
                ).fetchone()
            if row is not None:
                p = self._merge_user_fields(p, row)
        legacy_keys = self._legacy_user_keys(conn, p)
        for old in legacy_keys:
            row = conn.execute("SELECT * FROM users WHERE user_key = ?", (old,)).fetchone()
            if row is not None:
                p = self._merge_user_fields(p, row)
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
                follow_forums_hidden = CASE WHEN ? THEN excluded.follow_forums_hidden ELSE MAX(users.follow_forums_hidden, excluded.follow_forums_hidden) END,
                is_vip = MAX(users.is_vip, excluded.is_vip),
                fetched_at = MAX(users.fetched_at, excluded.fetched_at)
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
                int(getattr(p, "follow_forums_fetched", False)),
            ),
        )
        if legacy_keys:
            self._absorb_legacy_users(conn, p.canonical_key, legacy_keys)
            # The moved thread/post rows still carry the old key in the UNINDEXED
            # FTS column, which is what `db search` reports back.
            self._fts_refresh_contents(conn, p.canonical_key)
        # 调用方的子表写入与 FTS 刷新必须使用最终解析出的 user_key（H-03）。
        return p.canonical_key

    def save_forum_snapshot(
        self,
        meta: ForumSnapshotMeta,
        samples: list[ForumMemberSample],
    ) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM snapshot_member_follows WHERE snapshot_id = ?", (meta.snapshot_id,))
            conn.execute(
                """
                INSERT OR REPLACE INTO forum_snapshots (
                    snapshot_id, forum_name, fid, sampling_strategy, pages_requested,
                    level_to_out, level_to_valid, total_sampled_users, valid_users,
                    hidden_users, filtered_low_level_users, failed_users,
                    parent_snapshot_id, scoped_follows, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    meta.failed_users,
                    meta.parent_snapshot_id,
                    1,
                    meta.created_at,
                ),
            )
            # H-01: 反向身份冲突时 _upsert_user_cur 会把弱身份解析到库内已有强键行，
            # 丢弃返回值会让 snapshot_members / user_follow_forums 引用不存在的
            # users.user_key，在 foreign_keys=ON 下整次快照事务回滚。
            resolved_keys: list[str] = []
            for sample in samples:
                ukey = self._upsert_user_cur(conn, sample.profile)
                resolved_keys.append(ukey)
                conn.execute(
                    """
                    INSERT INTO snapshot_members (
                        snapshot_id, user_key, target_forum_level, privacy_hidden, weight
                    ) VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(snapshot_id, user_key) DO UPDATE SET
                        target_forum_level = MAX(snapshot_members.target_forum_level, excluded.target_forum_level),
                        privacy_hidden = MIN(snapshot_members.privacy_hidden, excluded.privacy_hidden),
                        weight = MAX(snapshot_members.weight, excluded.weight)
                    """,
                    (meta.snapshot_id, ukey, sample.target_forum_level, int(sample.privacy_hidden), float(sample.weight)),
                )
                for ff in sample.followed_forums:
                    conn.execute(
                        """
                        INSERT INTO user_follow_forums (
                            user_key, fname, fid, level, exp, source
                        ) VALUES (?, ?, ?, ?, ?, ?)
                        ON CONFLICT(user_key, fname) DO UPDATE SET
                            fid = CASE WHEN excluded.fid > 0 THEN excluded.fid ELSE user_follow_forums.fid END,
                            level = MAX(user_follow_forums.level, excluded.level),
                            exp = MAX(user_follow_forums.exp, excluded.exp),
                            source = CASE WHEN excluded.source != '' THEN excluded.source ELSE user_follow_forums.source END
                        """,
                        (ukey, ff.fname, ff.fid, ff.level, ff.exp, ff.source),
                    )
                    conn.execute(
                        """
                        INSERT INTO snapshot_member_follows
                            (snapshot_id, user_key, fname, fid, level, exp, source)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(snapshot_id, user_key, fname) DO UPDATE SET
                            fid = CASE WHEN excluded.fid > 0 THEN excluded.fid ELSE snapshot_member_follows.fid END,
                            level = MAX(snapshot_member_follows.level, excluded.level),
                            exp = MAX(snapshot_member_follows.exp, excluded.exp),
                            source = CASE WHEN excluded.source != '' THEN excluded.source ELSE snapshot_member_follows.source END
                        """,
                        (meta.snapshot_id, ukey, ff.fname, ff.fid, ff.level, ff.exp, ff.source),
                    )
            # NEW-03: 反向身份碰撞把多条样本解析到同一个 user_key 时，snapshot_members
            # 行数少于 meta 计数，按行重算三项统计，避免与实际成员脱节。
            if len(set(resolved_keys)) < len(resolved_keys):
                self._recount_snapshot_stats(conn, meta.snapshot_id)
            self._fts_refresh_users(conn, resolved_keys)

    def load_forum_snapshot_meta(self, snapshot_id: str) -> ForumSnapshotMeta:
        """Load only ForumSnapshotMeta (1 row) without materializing member/follow objects."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM forum_snapshots WHERE snapshot_id = ?", (snapshot_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Snapshot not found: {snapshot_id}")
            return ForumSnapshotMeta(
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
                failed_users=row["failed_users"],
                parent_snapshot_id=row["parent_snapshot_id"],
                created_at=row["created_at"],
            )

    def load_forum_snapshot(
        self, snapshot_id: str, *, max_samples: int = 0
    ) -> tuple[ForumSnapshotMeta, list[ForumMemberSample]]:
        with self._connect() as conn:
            conn.execute("BEGIN")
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
                failed_users=row["failed_users"],
                parent_snapshot_id=row["parent_snapshot_id"],
                created_at=row["created_at"],
            )
            member_rows = conn.execute(
                """
                SELECT u.*, sm.target_forum_level, sm.privacy_hidden, sm.weight
                FROM snapshot_members sm
                JOIN users u ON u.user_key = sm.user_key
                WHERE sm.snapshot_id = ?
                """,
                (snapshot_id,),
            ).fetchall()

            total_members = len(member_rows)
            subsampled = False
            if max_samples > 0 and total_members > max_samples:
                step = math.ceil(total_members / max_samples)
                member_rows = member_rows[::step][:max_samples]
                subsampled = True

            member_keys = [m["user_key"] for m in member_rows]
            follows_by_user: dict[str, list[FollowForumRecord]] = {key: [] for key in member_keys}
            has_scoped = bool(row["scoped_follows"] if "scoped_follows" in row.keys() else 0) or conn.execute(
                "SELECT 1 FROM snapshot_member_follows WHERE snapshot_id = ? LIMIT 1", (snapshot_id,)
            ).fetchone() is not None

            # Use a raw tuple cursor (no sqlite3.Row dict overhead) for the large follows scan.
            raw_cur = conn.cursor()
            raw_cur.row_factory = None
            if has_scoped and not subsampled:
                # Single contiguous B-Tree range scan on PRIMARY KEY (snapshot_id, user_key, fname)
                for ukey, fname, fid, level, exp, source in raw_cur.execute(
                    "SELECT user_key, fname, fid, level, exp, source "
                    "FROM snapshot_member_follows WHERE snapshot_id = ?",
                    (snapshot_id,),
                ):
                    bucket = follows_by_user.get(ukey)
                    if bucket is not None:
                        bucket.append(
                            FollowForumRecord(
                                user_key=ukey,
                                fname=fname,
                                fid=fid,
                                level=level,
                                exp=exp,
                                source=source,
                            )
                        )
            else:
                for start in range(0, len(member_keys), 500):
                    chunk = member_keys[start : start + 500]
                    if not chunk:
                        continue
                    placeholders = ",".join("?" * len(chunk))
                    if has_scoped:
                        q = (
                            f"SELECT user_key, fname, fid, level, exp, source "
                            f"FROM snapshot_member_follows "
                            f"WHERE snapshot_id = ? AND user_key IN ({placeholders})"
                        )
                        params: list[Any] = [snapshot_id, *chunk]
                    else:
                        q = (
                            f"SELECT user_key, fname, fid, level, exp, source "
                            f"FROM user_follow_forums WHERE user_key IN ({placeholders})"
                        )
                        params = chunk
                    for ukey, fname, fid, level, exp, source in raw_cur.execute(q, params):
                        follows_by_user[ukey].append(
                            FollowForumRecord(
                                user_key=ukey,
                                fname=fname,
                                fid=fid,
                                level=level,
                                exp=exp,
                                source=source,
                            )
                        )

            samples: list[ForumMemberSample] = []
            for m in member_rows:
                samples.append(
                    ForumMemberSample(
                        profile=self._row_to_user(m),
                        target_forum_level=m["target_forum_level"],
                        followed_forums=follows_by_user.get(m["user_key"], []),
                        privacy_hidden=bool(m["privacy_hidden"]),
                        weight=float(
                            m["weight"]
                            if "weight" in m.keys() and m["weight"] is not None
                            else 1.0
                        ),
                    )
                )
            return meta, samples

    def aggregate_snapshot_for_affinity(
        self,
        snapshot_id: str,
        *,
        level_to_valid: int = 1,
        ext_exclude: set[str] | frozenset[str] | None = None,
        stopwords: set[str] | frozenset[str] | None = None,
        max_samples: int = 0,
    ) -> dict[str, Any]:
        """Aggregate one forum snapshot for circle affinity analysis directly in SQLite (C).

        Avoids allocating millions of Python FollowForumRecord / UserProfile objects
        while producing mathematically identical counts and valid weights to
        ``analyze_affinity``.
        """
        excl = set(ext_exclude or ())
        sw = set(stopwords or ())
        with self._connect() as conn:
            conn.execute("BEGIN")
            raw_cur = conn.cursor()
            raw_cur.row_factory = None
            snap_row = raw_cur.execute(
                "SELECT scoped_follows FROM forum_snapshots WHERE snapshot_id = ?",
                (snapshot_id,),
            ).fetchone()
            if snap_row is None:
                raise KeyError(f"Snapshot not found: {snapshot_id}")
            has_scoped = bool(snap_row[0] or 0) or (
                raw_cur.execute(
                    "SELECT 1 FROM snapshot_member_follows WHERE snapshot_id = ? LIMIT 1",
                    (snapshot_id,),
                ).fetchone()
                is not None
            )

            members = raw_cur.execute(
                "SELECT user_key, target_forum_level, privacy_hidden, weight "
                "FROM snapshot_members WHERE snapshot_id = ?",
                (snapshot_id,),
            ).fetchall()

            total_members = len(members)
            subsampled = False
            if max_samples > 0 and total_members > max_samples:
                step = math.ceil(total_members / max_samples)
                members = members[::step][:max_samples]
                subsampled = True

            self_total_w = 0.0
            self_qual_w = 0.0
            any_level_recorded = False
            active_weights: dict[str, float] = {}
            for ukey, tgt_lvl, hidden, raw_w in members:
                if hidden:
                    continue
                w = 1.0 if raw_w is None else float(raw_w)
                if not math.isfinite(w) or w <= 0.0:
                    continue
                self_total_w += w
                lvl = int(tgt_lvl or 0)
                if lvl > 0:
                    any_level_recorded = True
                if lvl >= level_to_valid:
                    self_qual_w += w
                active_weights[ukey] = w

            if self_total_w <= 0.0:
                self_qual_rate = 0.0
            elif not any_level_recorded:
                self_qual_rate = 1.0
            else:
                self_qual_rate = round(max(0.0, min(1.0, self_qual_w / self_total_w)), 5)

            if not active_weights:
                return {
                    "ext_counts": {},
                    "ext_valid_weight": 0.0,
                    "axis_counts": {},
                    "axis_valid_weight": 0.0,
                    "self_qual_rate": self_qual_rate,
                    "hit_stopwords": set(),
                }

            # Fast path: scoped snapshot without subsampling -> pure SQLite C GROUP BY!
            axis_counts: dict[str, float] = {}
            ext_counts: dict[str, float] = {}
            hit_stopwords: set[str] = set()

            if has_scoped and not subsampled:
                for fname, total_w in raw_cur.execute(
                    """
                    SELECT f.fname, SUM(COALESCE(m.weight, 1.0))
                    FROM snapshot_members m
                    JOIN snapshot_member_follows f
                      ON f.snapshot_id = m.snapshot_id AND f.user_key = m.user_key
                    WHERE m.snapshot_id = ?
                      AND m.privacy_hidden = 0
                      AND COALESCE(m.weight, 1.0) > 0
                      AND f.level >= ?
                      AND f.fname != ''
                    GROUP BY f.fname
                    """,
                    (snapshot_id, level_to_valid),
                ):
                    tw = float(total_w)
                    axis_counts[fname] = tw
                    if sw and fname in sw:
                        hit_stopwords.add(fname)
                    if fname not in excl:
                        ext_counts[fname] = tw

                # Compute exact axis_valid_weight and ext_valid_weight via SQLite EXISTS
                row_av = raw_cur.execute(
                    """
                    SELECT COALESCE(SUM(COALESCE(m.weight, 1.0)), 0.0)
                    FROM snapshot_members m
                    WHERE m.snapshot_id = ?
                      AND m.privacy_hidden = 0
                      AND COALESCE(m.weight, 1.0) > 0
                      AND EXISTS (
                          SELECT 1 FROM snapshot_member_follows f
                          WHERE f.snapshot_id = m.snapshot_id
                            AND f.user_key = m.user_key
                            AND f.level >= ?
                            AND f.fname != ''
                      )
                    """,
                    (snapshot_id, level_to_valid),
                ).fetchone()
                axis_valid_weight = float(row_av[0] or 0.0) if row_av else 0.0

                if not excl:
                    ext_valid_weight = axis_valid_weight
                else:
                    excl_list = list(excl)
                    excl_ph = ",".join("?" * len(excl_list))
                    row_ev = raw_cur.execute(
                        f"""
                        SELECT COALESCE(SUM(COALESCE(m.weight, 1.0)), 0.0)
                        FROM snapshot_members m
                        WHERE m.snapshot_id = ?
                          AND m.privacy_hidden = 0
                          AND COALESCE(m.weight, 1.0) > 0
                          AND EXISTS (
                              SELECT 1 FROM snapshot_member_follows f
                              WHERE f.snapshot_id = m.snapshot_id
                                AND f.user_key = m.user_key
                                AND f.level >= ?
                                AND f.fname != ''
                                AND f.fname NOT IN ({excl_ph})
                          )
                        """,
                        [snapshot_id, level_to_valid, *excl_list],
                    ).fetchone()
                    ext_valid_weight = float(row_ev[0] or 0.0) if row_ev else 0.0
            else:
                # Subsampled or legacy unscoped snapshot: stream only active_weights keys in chunks
                active_keys = list(active_weights.keys())
                axis_seen_users: set[str] = set()
                ext_seen_users: set[str] = set()
                for start in range(0, len(active_keys), 500):
                    chunk = active_keys[start : start + 500]
                    placeholders = ",".join("?" * len(chunk))
                    if has_scoped:
                        q = (
                            f"SELECT user_key, fname FROM snapshot_member_follows "
                            f"WHERE snapshot_id = ? AND level >= ? AND fname != '' "
                            f"AND user_key IN ({placeholders})"
                        )
                        params: list[Any] = [snapshot_id, level_to_valid, *chunk]
                    else:
                        q = (
                            f"SELECT user_key, fname FROM user_follow_forums "
                            f"WHERE level >= ? AND fname != '' AND user_key IN ({placeholders})"
                        )
                        params = [level_to_valid, *chunk]
                    for ukey, fname in raw_cur.execute(q, params):
                        w = active_weights[ukey]
                        axis_seen_users.add(ukey)
                        axis_counts[fname] = axis_counts.get(fname, 0.0) + w
                        if sw and fname in sw:
                            hit_stopwords.add(fname)
                        if fname not in excl:
                            ext_seen_users.add(ukey)
                            ext_counts[fname] = ext_counts.get(fname, 0.0) + w
                axis_valid_weight = sum(active_weights[k] for k in axis_seen_users)
                ext_valid_weight = sum(active_weights[k] for k in ext_seen_users)

            return {
                "ext_counts": axis_counts if not excl else ext_counts,
                "ext_valid_weight": ext_valid_weight,
                "axis_counts": axis_counts,
                "axis_valid_weight": axis_valid_weight,
                "self_qual_rate": self_qual_rate,
                "hit_stopwords": hit_stopwords,
            }


    def latest_snapshot_for_forum(self, forum_name: str) -> dict[str, Any] | None:
        """Return the newest snapshot meta for one forum, or None."""
        with self._connect() as conn:
            conn.execute("BEGIN")
            row = conn.execute(
                "SELECT * FROM forum_snapshots WHERE forum_name = ? "
                "ORDER BY created_at DESC, snapshot_id DESC LIMIT 1",
                (forum_name,),
            ).fetchone()
        if row is None:
            return None
        return dict(row)
    def list_snapshots(self, limit: int = 50, offset: int = 0) -> list[ForumSnapshotMeta]:
        limit, offset = self._page(limit, offset)
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM forum_snapshots ORDER BY created_at DESC, snapshot_id DESC LIMIT ? OFFSET ?",
                (limit, offset),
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
                    failed_users=r["failed_users"],
                    parent_snapshot_id=r["parent_snapshot_id"],
                    created_at=r["created_at"],
                )
                for r in rows
            ]

    def save_user_dataset(self, dataset: UserDataset) -> str:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            ukey = self._upsert_user_cur(conn, dataset.profile)
            self._fts_refresh_user(conn, ukey)
            for ff in dataset.followed_forums:
                conn.execute(
                    """
                    INSERT INTO user_follow_forums (
                        user_key, fname, fid, level, exp, source
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(user_key, fname) DO UPDATE SET
                        fid = CASE WHEN excluded.fid > 0 THEN excluded.fid ELSE user_follow_forums.fid END,
                        level = MAX(user_follow_forums.level, excluded.level),
                        exp = MAX(user_follow_forums.exp, excluded.exp),
                        source = CASE WHEN excluded.source != '' THEN excluded.source ELSE user_follow_forums.source END
                    """,
                    (ukey, ff.fname, ff.fid, ff.level, ff.exp, ff.source),
                )
            for th in dataset.threads:
                conn.execute(
                    """
                    INSERT INTO user_threads (
                        user_key, tid, pid, fid, fname, title, text,
                        view_num, reply_num, share_num, agree, disagree,
                        image_count, emoji_count, at_count, create_time
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(user_key, tid) DO UPDATE SET
                        pid = CASE WHEN excluded.pid > 0 THEN excluded.pid ELSE user_threads.pid END,
                        fid = CASE WHEN excluded.fid > 0 THEN excluded.fid ELSE user_threads.fid END,
                        fname = CASE WHEN excluded.fname != '' THEN excluded.fname ELSE user_threads.fname END,
                        title = CASE WHEN excluded.title != '' THEN excluded.title ELSE user_threads.title END,
                        text = CASE WHEN excluded.text != '' THEN excluded.text ELSE user_threads.text END,
                        view_num = MAX(user_threads.view_num, excluded.view_num),
                        reply_num = MAX(user_threads.reply_num, excluded.reply_num),
                        share_num = MAX(user_threads.share_num, excluded.share_num),
                        agree = MAX(user_threads.agree, excluded.agree),
                        disagree = MAX(user_threads.disagree, excluded.disagree),
                        image_count = MAX(user_threads.image_count, excluded.image_count),
                        emoji_count = MAX(user_threads.emoji_count, excluded.emoji_count),
                        at_count = MAX(user_threads.at_count, excluded.at_count),
                        create_time = CASE WHEN excluded.create_time > 0 THEN excluded.create_time ELSE user_threads.create_time END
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
                    INSERT INTO user_posts (
                        user_key, pid, tid, fid, fname, thread_title, text,
                        is_comment, image_count, at_count, create_time
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(user_key, pid) DO UPDATE SET
                        tid = CASE WHEN excluded.tid > 0 THEN excluded.tid ELSE user_posts.tid END,
                        fid = CASE WHEN excluded.fid > 0 THEN excluded.fid ELSE user_posts.fid END,
                        fname = CASE WHEN excluded.fname != '' THEN excluded.fname ELSE user_posts.fname END,
                        thread_title = CASE WHEN excluded.thread_title != '' THEN excluded.thread_title ELSE user_posts.thread_title END,
                        text = CASE WHEN excluded.text != '' THEN excluded.text ELSE user_posts.text END,
                        is_comment = MAX(user_posts.is_comment, excluded.is_comment),
                        image_count = MAX(user_posts.image_count, excluded.image_count),
                        at_count = MAX(user_posts.at_count, excluded.at_count),
                        create_time = CASE WHEN excluded.create_time > 0 THEN excluded.create_time ELSE user_posts.create_time END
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
                # M-01: 同一关注/粉丝对象只能有一条边。复合主键含
                # (target_portrait, target_user_id)，弱形态与强形态会并存成两条：
                # 强形态写入前先清理同一对象的弱形态旧行；弱形态写入若已存在
                # 指向同一对象的强形态行则跳过（仅补全展示名交给下面的 UPSERT）。
                rel_portrait = (rel.target_portrait or "").strip()
                rel_uid = int(rel.target_user_id or 0)
                if rel_portrait and rel_uid > 0:
                    conn.execute(
                        "DELETE FROM user_relations WHERE user_key = ? AND relation_type = ? "
                        "AND ((target_portrait = '' AND target_user_id = ?) "
                        "OR (target_portrait = ? AND target_user_id = 0))",
                        (ukey, rel.relation_type, rel_uid, rel_portrait),
                    )
                else:
                    # R16-M04: 只有「含正 user_id」的行才算强形态。否则库中
                    # 仅 portrait 的行会被误判为已存在，静默丢弃名称更新。
                    strong = conn.execute(
                        "SELECT 1 FROM user_relations WHERE user_key = ? AND relation_type = ? "
                        "AND target_portrait != '' AND target_user_id > 0 AND ("
                        "(? > 0 AND target_user_id = ?) OR (? != '' AND target_portrait = ?)) LIMIT 1",
                        (ukey, rel.relation_type, rel_uid, rel_uid, rel_portrait, rel_portrait),
                    ).fetchone()
                    if strong is not None:
                        continue
                conn.execute(
                    """
                    INSERT OR REPLACE INTO user_relations (
                        user_key, target_user_id, target_portrait, target_name, relation_type
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        ukey,
                        # R16-M04: 必须写归一化后的值——落库 '   ' 这种脏 portrait
                        # 会让后续强形态的 DELETE ... target_portrait = '' 命不中，
                        # 关系边永久重复。
                        max(0, rel_uid),
                        rel_portrait,
                        rel.target_name,
                        rel.relation_type,
                    ),
                )
            self._fts_refresh_contents(conn, ukey)
        # 返回最终解析出的 user_key：反向身份冲突时它与
        # dataset.profile.canonical_key 不同，缓存层的 ref_id 必须跟随它。
        return ukey

    def get_profile(self, user_key: str) -> UserProfile | None:
        """Read only the users row as a UserProfile (no child tables)."""
        if not user_key:
            return None
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE user_key = ?", (user_key,)).fetchone()
            return self._row_to_user(row) if row is not None else None

    def load_user_dataset(self, user_key: str) -> UserDataset:
        with self._connect() as conn:
            conn.execute("BEGIN")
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

    def load_ai_analysis(self, target_type: str, target_key: str) -> dict[str, Any] | None:
        """Return the most recent stored AI analysis for a target, or ``None``."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT model_name, result_json, created_at FROM ai_analyses "
                "WHERE target_type = ? AND target_key = ? ORDER BY analysis_id DESC LIMIT 1",
                (target_type, target_key),
            ).fetchone()
            if row is None:
                return None
            try:
                payload = json.loads(row["result_json"])
            except (TypeError, ValueError):
                return None
            if not isinstance(payload, dict):
                return None
            payload.setdefault(
                "_meta",
                {"mode": "stored", "model": row["model_name"], "created_at": row["created_at"]},
            )
            return payload

    @staticmethod
    def _csv_safe(value: Any) -> Any:
        """Neutralize spreadsheet formula injection in text cells."""
        if isinstance(value, str) and value:
            if value.lstrip(" \t\r\n")[:1] in ("=", "+", "-", "@"):
                return "'" + value
        return value

    def export_snapshot_csv(self, snapshot_id: str, output_csv: str | Path, *, base_dir: str | Path | None = None) -> Path:
        """Export user-forum bipartite edge table for R/SPSS/Gephi/Python downstream research."""
        out = Path(output_csv)
        if base_dir is not None:
            root = Path(base_dir).resolve()
            if not out.resolve().is_relative_to(root):
                raise ValueError(f"输出路径越界: {output_csv}")
        _, samples = self.load_forum_snapshot(snapshot_id)
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(
                [
                    "canonical_key",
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
                            self._csv_safe(s.profile.canonical_key),
                            self._csv_safe(s.profile.display_name),
                            s.target_forum_level,
                            s.profile.gender,
                            s.profile.age,
                            self._csv_safe(s.profile.ip_location),
                            s.privacy_hidden,
                            "",
                            "",
                            "",
                        ]
                    )
                for ff in s.followed_forums:
                    writer.writerow(
                        [
                            self._csv_safe(s.profile.canonical_key),
                            self._csv_safe(s.profile.display_name),
                            s.target_forum_level,
                            s.profile.gender,
                            s.profile.age,
                            self._csv_safe(s.profile.ip_location),
                            s.privacy_hidden,
                            self._csv_safe(ff.fname),
                            ff.level,
                            ff.effective_exp(),
                        ]
                    )
        return out

    # ------------------------------------------------------------------ #
    # Archive / cache for collected data
    # ------------------------------------------------------------------ #
    def put_cache(
        self,
        cache_key: str,
        kind: str,
        params: dict[str, Any],
        *,
        ref_id: str | None = None,
        coverage_start_ts: int | None = None,
        coverage_end_ts: int | None = None,
        payload: dict[str, Any] | None = None,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO collection_cache
                    (cache_key, kind, params_json, ref_id, coverage_start_ts, coverage_end_ts, payload_json, fetched_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    kind = excluded.kind,
                    params_json = excluded.params_json,
                    ref_id = excluded.ref_id,
                    coverage_start_ts = excluded.coverage_start_ts,
                    coverage_end_ts = excluded.coverage_end_ts,
                    payload_json = excluded.payload_json,
                    fetched_at = excluded.fetched_at
                """,
                (
                    cache_key,
                    kind,
                    json.dumps(params, ensure_ascii=False),
                    ref_id,
                    coverage_start_ts,
                    coverage_end_ts,
                    json.dumps(payload, ensure_ascii=False) if payload is not None else None,
                    utc_now_iso(),
                ),
            )

    def get_cache(self, cache_key: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM collection_cache WHERE cache_key = ?", (cache_key,)
            ).fetchone()
            return dict(row) if row is not None else None

    def save_profile_and_follows(
        self, profile: UserProfile, followed_forums: list[FollowForumRecord]
    ) -> None:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            ukey = self._upsert_user_cur(conn, profile)
            self._fts_refresh_user(conn, ukey)
            for ff in followed_forums:
                conn.execute(
                    """
                    INSERT INTO user_follow_forums
                        (user_key, fname, fid, level, exp, source)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(user_key, fname) DO UPDATE SET
                        fid = CASE WHEN excluded.fid > 0 THEN excluded.fid ELSE user_follow_forums.fid END,
                        level = MAX(user_follow_forums.level, excluded.level),
                        exp = MAX(user_follow_forums.exp, excluded.exp),
                        source = CASE WHEN excluded.source != '' THEN excluded.source ELSE user_follow_forums.source END
                    """,
                    (ukey, ff.fname, ff.fid, ff.level, ff.exp, ff.source),
                )

    def save_profiles_and_follows_batch(
        self, items: list[tuple[UserProfile, list[FollowForumRecord]]]
    ) -> dict[str, dict[str, Any]]:
        """Save many (profile, follows) pairs in one connection/transaction.

        Returns ``{old_key: {"user_key": resolved_key, ...}}`` for every profile
        whose input canonical key was resolved to a different (stronger) key, so
        the caller can move child rows (e.g. activity_events) that were written
        under the weak key before this save.
        """
        remap: dict[str, dict[str, Any]] = {}
        if not items:
            return remap
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            for profile, followed_forums in items:
                if not profile.has_identity:
                    continue
                # H-02: 同 H-01，弱身份写入必须跟随解析后的强键，否则外键失败
                # 或按弱键查 users 返回 None 而静默漏刷 FTS5。
                ukey = self._upsert_user_cur(conn, profile)
                # BUG-01: 反向身份冲突时弱键下已写入的活动事件不会随 users 行
                # 合并（弱键从无 users 行，_legacy_user_keys 查不到），必须把
                # 「弱键 -> 强键」的解析结果交回调用方重映射。
                if ukey != profile.canonical_key:
                    # NEW-01: 身份字段从合并后的 users 行取全量——若只透传弱
                    # profile 的空 portrait，事件迁移后续采会重新降级回弱键。
                    row = conn.execute(
                        "SELECT portrait, user_id, user_name FROM users WHERE user_key = ?",
                        (ukey,),
                    ).fetchone()
                    remap[profile.canonical_key] = {
                        "user_key": ukey,
                        "portrait": str(row["portrait"] or "") if row is not None else "",
                        "user_id": int(row["user_id"] or 0) if row is not None else profile.user_id,
                        "user_name": str(row["user_name"] or "") if row is not None else profile.user_name,
                    }
                for ff in followed_forums:
                    conn.execute(
                        """
                        INSERT INTO user_follow_forums
                            (user_key, fname, fid, level, exp, source)
                        VALUES (?, ?, ?, ?, ?, ?)
                        ON CONFLICT(user_key, fname) DO UPDATE SET
                            fid = CASE WHEN excluded.fid > 0 THEN excluded.fid ELSE user_follow_forums.fid END,
                            level = MAX(user_follow_forums.level, excluded.level),
                            exp = MAX(user_follow_forums.exp, excluded.exp),
                            source = CASE WHEN excluded.source != '' THEN excluded.source ELSE user_follow_forums.source END
                        """,
                        (ukey, ff.fname, ff.fid, ff.level, ff.exp, ff.source),
                    )
                if self._fts_enabled:
                    row = conn.execute(
                        "SELECT rowid, nick_name, user_name, sign FROM users WHERE user_key = ?", (ukey,)
                    ).fetchone()
                    if row is not None:
                        conn.execute("DELETE FROM users_fts WHERE rowid = ?", (row["rowid"],))
                        conn.execute(
                            "INSERT INTO users_fts(rowid, user_key, nick_name, user_name, sign) VALUES (?, ?, ?, ?, ?)",
                            (row["rowid"], ukey, row["nick_name"], row["user_name"], row["sign"]),
                        )
            return remap

    def load_profiles_and_follows(
        self, user_keys: list[str]
    ) -> dict[str, tuple[UserProfile, list[FollowForumRecord]]]:
        """Batch-load profiles + follows in one transaction (avoids N+1 reads)."""
        keys = list(dict.fromkeys(k for k in user_keys if k))
        if not keys:
            return {}
        profiles: dict[str, UserProfile] = {}
        follows: dict[str, list[FollowForumRecord]] = {k: [] for k in keys}
        with self._connect() as conn:
            conn.execute("BEGIN")
            for start in range(0, len(keys), 500):
                chunk = keys[start : start + 500]
                placeholders = ",".join("?" * len(chunk))
                for row in conn.execute(
                    f"SELECT * FROM users WHERE user_key IN ({placeholders})", chunk
                ).fetchall():
                    profiles[row["user_key"]] = self._row_to_user(row)
                for row in conn.execute(
                    f"SELECT * FROM user_follow_forums WHERE user_key IN ({placeholders})", chunk
                ).fetchall():
                    follows[row["user_key"]].append(
                        FollowForumRecord(
                            user_key=row["user_key"], fname=row["fname"], fid=row["fid"],
                            level=row["level"], exp=row["exp"], source=row["source"],
                        )
                    )
        return {k: (profiles[k], follows[k]) for k in keys if k in profiles}

    def load_fresh_profiles_and_follows(
        self,
        user_keys: list[str],
        *,
        max_age_seconds: int = 7 * 24 * 3600,
    ) -> dict[str, tuple[UserProfile, list[FollowForumRecord]]]:
        """Batch-load recently fetched user profiles + follows for cross-forum reuse.

        Only returns users whose ``fetched_at`` is within ``max_age_seconds`` and
        whose follow list was actually fetched (either non-empty follows or
        explicitly marked ``follow_forums_hidden``).
        """
        keys = list(dict.fromkeys(k for k in user_keys if k))
        if not keys or max_age_seconds <= 0:
            return {}
        now = datetime.now(timezone.utc)
        profiles: dict[str, UserProfile] = {}
        follows: dict[str, list[FollowForumRecord]] = {}
        with self._connect() as conn:
            conn.execute("BEGIN")
            for start in range(0, len(keys), 500):
                chunk = keys[start : start + 500]
                placeholders = ",".join("?" * len(chunk))
                fresh_chunk: list[str] = []
                for row in conn.execute(
                    f"SELECT * FROM users WHERE user_key IN ({placeholders})", chunk
                ).fetchall():
                    raw_ts = row["fetched_at"]
                    try:
                        dt = datetime.fromisoformat(str(raw_ts))
                        if dt.tzinfo is None:
                            dt = dt.replace(tzinfo=timezone.utc)
                        age = (now - dt).total_seconds()
                    except (ValueError, TypeError):
                        continue
                    if age > max_age_seconds:
                        continue
                    ukey = row["user_key"]
                    prof = self._row_to_user(row)
                    profiles[ukey] = prof
                    follows[ukey] = []
                    fresh_chunk.append(ukey)
                if not fresh_chunk:
                    continue
                f_placeholders = ",".join("?" * len(fresh_chunk))
                for row in conn.execute(
                    f"SELECT * FROM user_follow_forums WHERE user_key IN ({f_placeholders})",
                    fresh_chunk,
                ).fetchall():
                    follows[row["user_key"]].append(
                        FollowForumRecord(
                            user_key=row["user_key"],
                            fname=row["fname"],
                            fid=row["fid"],
                            level=row["level"],
                            exp=row["exp"],
                            source=row["source"],
                        )
                    )
        out: dict[str, tuple[UserProfile, list[FollowForumRecord]]] = {}
        for k, prof in profiles.items():
            f_list = follows.get(k, [])
            if f_list or prof.follow_forums_hidden:
                prof.follow_forums_fetched = True
                out[k] = (prof, f_list)
        return out

    def load_profile_and_follows(
        self, user_key: str
    ) -> tuple[UserProfile, list[FollowForumRecord]] | None:
        with self._connect() as conn:
            conn.execute("BEGIN")
            row = conn.execute("SELECT * FROM users WHERE user_key = ?", (user_key,)).fetchone()
            if row is None:
                return None
            profile = self._row_to_user(row)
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
            return profile, follows

    def add_activity_events(self, forum_name: str, events: list[dict[str, Any]]) -> int:
        if not events:
            return 0
        rows = [
            (
                forum_name,
                str(e.get("user_key") or ""),
                int(e.get("user_id", 0) or 0),
                str(e.get("portrait") or ""),
                str(e.get("user_name") or ""),
                int(e.get("ts", 0) or 0),
                str(e.get("kind") or "post"),
            )
            for e in events
        ]
        with self._connect() as conn:
            before = conn.total_changes
            conn.executemany(
                """
                INSERT OR IGNORE INTO activity_events
                    (forum_name, user_key, user_id, portrait, user_name, ts, kind)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
            return conn.total_changes - before

    def remap_activity_user_keys(self, forum_name: str, mapping: dict[str, dict[str, Any]]) -> int:
        """Rewrite archived event keys after profile resolution (uid -> portrait)."""
        if not mapping:
            return 0
        changed = 0
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            for old_key, data in mapping.items():
                new_key = str(data.get("user_key") or old_key)
                if not new_key or new_key == old_key:
                    continue
                # M-05: 一并取回旧行的身份辅助字段。重映射数据在无完整 profile
                # 时只有 user_key（user_id=0、user_name=''），直接覆盖会把旧事件
                # 已采到的 user_id/user_name 抹掉。逐字段「新值优先，旧值兜底」。
                rows = conn.execute(
                    "SELECT user_id, portrait, user_name, ts, kind FROM activity_events "
                    "WHERE forum_name = ? AND user_key = ?",
                    (forum_name, old_key),
                ).fetchall()
                for row in rows:
                    merged_uid = int(data.get("user_id", 0) or 0) or int(row["user_id"] or 0)
                    merged_portrait = str(data.get("portrait") or "") or str(row["portrait"] or "")
                    merged_name = str(data.get("user_name") or "") or str(row["user_name"] or "")
                    # N-04: 目标主键已存在时不能 OR IGNORE 丢掉合并——否则紧接着
                    # 的 DELETE 会把旧行里有效的 user_id/user_name 一起抹掉。
                    conn.execute(
                        "INSERT INTO activity_events "
                        "(forum_name, user_key, user_id, portrait, user_name, ts, kind) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?) "
                        "ON CONFLICT(forum_name, user_key, ts, kind) DO UPDATE SET "
                        "user_id = CASE WHEN excluded.user_id > 0 THEN excluded.user_id "
                        "ELSE activity_events.user_id END, "
                        "portrait = CASE WHEN excluded.portrait != '' THEN excluded.portrait "
                        "ELSE activity_events.portrait END, "
                        "user_name = CASE WHEN excluded.user_name != '' THEN excluded.user_name "
                        "ELSE activity_events.user_name END",
                        (
                            forum_name, new_key, merged_uid,
                            merged_portrait, merged_name,
                            int(row["ts"]), str(row["kind"]),
                        ),
                    )
                conn.execute(
                    "DELETE FROM activity_events WHERE forum_name = ? AND user_key = ?",
                    (forum_name, old_key),
                )
                changed += len(rows)
        return changed

    def get_activity_events(
        self, forum_name: str, start_ts: int, end_ts: int
    ) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM activity_events
                WHERE forum_name = ? AND ts >= ? AND ts <= ?
                ORDER BY ts
                """,
                (forum_name, start_ts, end_ts),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_activity_coverage(self, forum_name: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM activity_coverage WHERE forum_name = ?", (forum_name,)
            ).fetchone()
            return dict(row) if row is not None else None

    @staticmethod
    def _coverage_depth(row: dict[str, Any]) -> tuple[int, int, int, int, int, float]:
        return (
            int(row.get("max_users", 0) or 0),
            int(row.get("with_comments", 0) or 0),
            int(row.get("comment_limit", 0) or 0),
            int(row.get("max_reply_pages", 0) or 0),
            int(row.get("follow_forum_pages", 0) or 0),
            round(float(row.get("weight_window", 0) or 0), 6),
        )

    def get_activity_ranges(self, forum_name: str, sort: str = "") -> list[dict[str, Any]]:
        with self._connect() as conn:
            if sort:
                rows = conn.execute(
                    "SELECT * FROM activity_coverage_ranges WHERE forum_name = ? AND sort = ? ORDER BY start_ts",
                    (forum_name, sort),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM activity_coverage_ranges WHERE forum_name = ? ORDER BY start_ts",
                    (forum_name,),
                ).fetchall()
            return [dict(r) for r in rows]

    def set_activity_coverage(
        self,
        forum_name: str,
        sort: str,
        start_ts: int,
        end_ts: int,
        max_users: int = 0,
        *,
        with_comments: int = 0,
        comment_limit: int = 0,
        max_reply_pages: int = 0,
        follow_forum_pages: int = 0,
        weight_window: float = 0.0,
    ) -> None:
        start_ts = int(start_ts)
        end_ts = int(end_ts)
        if start_ts > end_ts:
            raise ValueError("start_ts 必须 <= end_ts")
        # NaN survives `weight_window or 0` (nan is truthy) and then never compares
        # equal to itself, so the coverage row silently stopped matching its group.
        weight_window = float(weight_window or 0.0)
        if not math.isfinite(weight_window):
            logger.warning("weight_window 非有限值（%r），按 0.0 记录覆盖区间", weight_window)
            weight_window = 0.0
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            values = (
                forum_name, sort, start_ts, end_ts, int(max_users or 0),
                int(with_comments or 0), int(comment_limit or 0),
                int(max_reply_pages or 0), int(follow_forum_pages or 0),
                float(weight_window or 0), utc_now_iso(),
            )
            conn.execute(
                """
                INSERT INTO activity_coverage_ranges
                    (forum_name, sort, start_ts, end_ts, max_users, with_comments,
                     comment_limit, max_reply_pages, follow_forum_pages, weight_window, fetched_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                values,
            )
            rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM activity_coverage_ranges WHERE forum_name = ? AND sort = ? ORDER BY start_ts",
                    (forum_name, sort),
                ).fetchall()
            ]
            # Merge within each crawl-depth group first; otherwise an interval of
            # another depth sitting between two same-depth intervals prevents the
            # merge (and forces endless cache misses).
            target_depth = (
                int(max_users or 0), int(with_comments or 0), int(comment_limit or 0),
                int(max_reply_pages or 0), int(follow_forum_pages or 0),
                round(float(weight_window or 0), 6),
            )
            groups: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
            for row in rows:
                groups.setdefault(self._coverage_depth(row), []).append(row)
            merged: list[dict[str, Any]] = []
            for items in groups.values():
                items.sort(key=lambda r: int(r["start_ts"]))
                group_merged: list[dict[str, Any]] = []
                for row in items:
                    if (
                        group_merged
                        and int(row["start_ts"]) <= int(group_merged[-1]["end_ts"]) + 1
                    ):
                        group_merged[-1]["end_ts"] = max(
                            int(group_merged[-1]["end_ts"]), int(row["end_ts"])
                        )
                        group_merged[-1]["fetched_at"] = max(
                            str(group_merged[-1]["fetched_at"]), str(row["fetched_at"])
                        )
                    else:
                        group_merged.append(dict(row))
                merged.extend(group_merged)
            merged.sort(key=lambda r: int(r["start_ts"]))
            conn.execute(
                "DELETE FROM activity_coverage_ranges WHERE forum_name = ? AND sort = ?",
                (forum_name, sort),
            )
            for row in merged:
                conn.execute(
                    """
                    INSERT INTO activity_coverage_ranges
                        (forum_name, sort, start_ts, end_ts, max_users, with_comments,
                         comment_limit, max_reply_pages, follow_forum_pages, weight_window, fetched_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        forum_name, sort, row["start_ts"], row["end_ts"], row["max_users"],
                        row["with_comments"], row["comment_limit"], row["max_reply_pages"],
                        row["follow_forum_pages"], row.get("weight_window", 0), row["fetched_at"],
                    ),
                )
            # Keep the legacy single-row table as a convenience envelope for the
            # interval that contains the newly written window (same depth only).
            chosen = next(
                (
                    r for r in merged
                    if self._coverage_depth(r) == target_depth
                    and r["start_ts"] <= start_ts and r["end_ts"] >= end_ts
                ),
                None,
            )
            if chosen is not None:
                conn.execute(
                    """
                    INSERT INTO activity_coverage
                        (forum_name, sort, coverage_start_ts, coverage_end_ts, max_users,
                         with_comments, comment_limit, max_reply_pages, follow_forum_pages, weight_window, fetched_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(forum_name) DO UPDATE SET
                        sort = excluded.sort,
                        coverage_start_ts = excluded.coverage_start_ts,
                        coverage_end_ts = excluded.coverage_end_ts,
                        max_users = excluded.max_users,
                        with_comments = excluded.with_comments,
                        comment_limit = excluded.comment_limit,
                        max_reply_pages = excluded.max_reply_pages,
                        follow_forum_pages = excluded.follow_forum_pages,
                        weight_window = excluded.weight_window,
                        fetched_at = excluded.fetched_at
                    """,
                    (
                        forum_name, sort, chosen["start_ts"], chosen["end_ts"], chosen["max_users"],
                        chosen["with_comments"], chosen["comment_limit"], chosen["max_reply_pages"],
                        chosen["follow_forum_pages"], chosen.get("weight_window", 0), chosen["fetched_at"],
                    ),
                )

    # ------------------------------------------------------------------ #
    # Archive retrieval / management (database-like query layer)
    # ------------------------------------------------------------------ #
    def archive_stats(self) -> dict[str, Any]:
        with self._connect() as conn:
            conn.execute("BEGIN")
            def count(sql: str) -> int:
                row = conn.execute(sql).fetchone()
                return int(row[0]) if row is not None else 0

            distinct_forums = count(
                "SELECT COUNT(*) FROM ("
                "SELECT forum_name AS n FROM forum_snapshots "
                "UNION SELECT fname AS n FROM user_follow_forums "
                "UNION SELECT forum_name AS n FROM activity_events)"
            )
            stats = {
                "users": count("SELECT COUNT(*) FROM users"),
                "forum_snapshots": count("SELECT COUNT(*) FROM forum_snapshots"),
                "distinct_forums": distinct_forums,
                "follow_edges": count("SELECT COUNT(*) FROM user_follow_forums"),
                "user_threads": count("SELECT COUNT(*) FROM user_threads"),
                "user_posts": count("SELECT COUNT(*) FROM user_posts"),
                "user_relations": count("SELECT COUNT(*) FROM user_relations"),
                "ai_analyses": count("SELECT COUNT(*) FROM ai_analyses"),
                "activity_events": count("SELECT COUNT(*) FROM activity_events"),
                "activity_coverage": count("SELECT COUNT(*) FROM activity_coverage"),
                "cache_entries": count("SELECT COUNT(*) FROM collection_cache"),
            }
        stats["db_bytes"] = self.db_path.stat().st_size if self.db_path.exists() else 0
        return stats

    def search_forums(self, keyword: str = "", limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
        limit, offset = self._page(limit, offset)
        like = self._like(keyword)
        with self._connect() as conn:
            rows = conn.execute(
                """
                WITH names AS (
                    SELECT forum_name AS name FROM forum_snapshots
                    UNION SELECT fname AS name FROM user_follow_forums
                    UNION SELECT forum_name AS name FROM activity_events
                ),
                snap AS (
                    SELECT forum_name AS name, COUNT(*) AS snapshots, MAX(created_at) AS last_snapshot
                    FROM forum_snapshots GROUP BY forum_name
                ),
                follow AS (
                    SELECT fname AS name, COUNT(DISTINCT user_key) AS followed_by
                    FROM user_follow_forums GROUP BY fname
                ),
                ev AS (
                    SELECT forum_name AS name, COUNT(*) AS activity_events
                    FROM activity_events GROUP BY forum_name
                )
                SELECT n.name AS name,
                    COALESCE(snap.snapshots, 0) AS snapshots,
                    COALESCE(follow.followed_by, 0) AS followed_by,
                    COALESCE(ev.activity_events, 0) AS activity_events,
                    snap.last_snapshot AS last_snapshot
                FROM names n
                LEFT JOIN snap ON snap.name = n.name
                LEFT JOIN follow ON follow.name = n.name
                LEFT JOIN ev ON ev.name = n.name
                WHERE (:kw = '' OR n.name LIKE :like ESCAPE '!')
                ORDER BY (COALESCE(snap.snapshots, 0) * 10 + COALESCE(follow.followed_by, 0)) DESC, n.name
                LIMIT :limit OFFSET :offset
                """,
                {"kw": str(keyword or ""), "like": like, "limit": int(limit), "offset": int(offset)},
            ).fetchall()
            return [dict(r) for r in rows]

    def count_forums(self, keyword: str = "") -> int:
        with self._connect() as conn:
            row = conn.execute(
                """
                WITH names AS (
                    SELECT forum_name AS name FROM forum_snapshots
                    UNION SELECT fname AS name FROM user_follow_forums
                    UNION SELECT forum_name AS name FROM activity_events
                )
                SELECT COUNT(*) FROM names n WHERE (:kw = '' OR n.name LIKE :like ESCAPE '!')
                """,
                {"kw": str(keyword or ""), "like": self._like(keyword)},
            ).fetchone()
            return int(row[0]) if row is not None else 0

    def _user_where(self, keyword: str, gender: str, ip: str, min_post: int) -> tuple[str, dict[str, Any]]:
        norm = str(gender or "").strip().lower()
        gender = {"m": "male", "f": "female"}.get(norm, norm)
        return (
            "(:kw = '' OR u.user_key LIKE :like ESCAPE '!' OR u.user_name LIKE :like ESCAPE '!' OR u.nick_name LIKE :like ESCAPE '!' OR u.sign LIKE :like ESCAPE '!') "
            "AND (:gender = '' OR u.gender = :gender) "
            "AND (:ip = '' OR u.ip_location LIKE :iplike ESCAPE '!') "
            "AND u.post_num >= :min_post",
            {
                "kw": str(keyword or ""),
                "like": self._like(keyword),
                "gender": gender,
                "ip": str(ip or ""),
                "iplike": self._like(ip),
                "min_post": self._int64(min_post),
            },
        )

    _USER_ORDER = {
        "fetched_at": "u.fetched_at DESC, u.user_key ASC",
        "post_num": "u.post_num DESC, u.user_key ASC",
        "fan_num": "u.fan_num DESC, u.user_key ASC",
        "age": "u.age DESC, u.user_key ASC",
        "name": "u.nick_name ASC, u.user_key ASC",
    }

    def count_users(self, keyword: str = "", gender: str = "", ip: str = "", min_post: int = 0) -> int:
        where, params = self._user_where(keyword, gender, ip, min_post)
        with self._connect() as conn:
            row = conn.execute(f"SELECT COUNT(*) FROM users u WHERE {where}", params).fetchone()
            return int(row[0]) if row is not None else 0

    def search_users(
        self,
        keyword: str = "",
        *,
        gender: str = "",
        ip: str = "",
        min_post: int = 0,
        order: str = "fetched_at",
        limit: int = 50,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        limit, offset = self._page(limit, offset)
        where, params = self._user_where(keyword, gender, ip, min_post)
        order_sql = self._USER_ORDER.get(order, self._USER_ORDER["fetched_at"])
        params.update({"limit": int(limit), "offset": int(offset)})
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT u.*,
                    (SELECT COUNT(*) FROM user_threads t WHERE t.user_key = u.user_key) AS thread_rows,
                    (SELECT COUNT(*) FROM user_posts p WHERE p.user_key = u.user_key) AS post_rows,
                    (SELECT COUNT(*) FROM user_follow_forums f WHERE f.user_key = u.user_key) AS follow_rows
                FROM users u
                WHERE {where}
                ORDER BY {order_sql}
                LIMIT :limit OFFSET :offset
                """,
                params,
            ).fetchall()
            result = []
            for r in rows:
                item = dict(r)
                item["display_name"] = item["nick_name"] or item["user_name"] or item["portrait"] or str(item["user_id"])
                result.append(item)
            return result

    _CONTENT_KINDS = ("users", "threads", "posts")

    def _like_search(self, kind: str, keyword: str, limit: int, offset: int) -> list[dict[str, Any]]:
        like = self._like(keyword)
        with self._connect() as conn:
            if kind == "users":
                rows = conn.execute(
                    "SELECT user_key, nick_name, user_name, sign FROM users "
                    "WHERE nick_name LIKE ? ESCAPE '!' OR user_name LIKE ? ESCAPE '!' OR sign LIKE ? ESCAPE '!' "
                    "ORDER BY user_key LIMIT ? OFFSET ?",
                    (like, like, like, int(limit), int(offset)),
                ).fetchall()
            elif kind == "threads":
                rows = conn.execute(
                    "SELECT user_key, tid, fname, title, substr(text, 1, 120) AS snippet FROM user_threads "
                    "WHERE title LIKE ? ESCAPE '!' OR text LIKE ? ESCAPE '!' ORDER BY create_time DESC, tid DESC LIMIT ? OFFSET ?",
                    (like, like, int(limit), int(offset)),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT user_key, pid, fname, thread_title, substr(text, 1, 120) AS snippet FROM user_posts "
                    "WHERE text LIKE ? ESCAPE '!' OR thread_title LIKE ? ESCAPE '!' ORDER BY create_time DESC, pid DESC LIMIT ? OFFSET ?",
                    (like, like, int(limit), int(offset)),
                ).fetchall()
            return [dict(r) for r in rows]

    def _like_count(self, kind: str, keyword: str) -> int:
        like = self._like(keyword)
        with self._connect() as conn:
            if kind == "users":
                row = conn.execute(
                    "SELECT COUNT(*) FROM users WHERE nick_name LIKE ? ESCAPE '!' OR user_name LIKE ? ESCAPE '!' OR sign LIKE ? ESCAPE '!'",
                    (like, like, like),
                ).fetchone()
            elif kind == "threads":
                row = conn.execute(
                    "SELECT COUNT(*) FROM user_threads WHERE title LIKE ? ESCAPE '!' OR text LIKE ? ESCAPE '!'", (like, like)
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT COUNT(*) FROM user_posts WHERE text LIKE ? ESCAPE '!' OR thread_title LIKE ? ESCAPE '!'", (like, like)
                ).fetchone()
            return int(row[0]) if row is not None else 0

    def search_content(
        self, kind: str, keyword: str, limit: int = 50, offset: int = 0
    ) -> list[dict[str, Any]]:
        """Full-text search over users / threads / posts.

        Uses FTS5 trigram (CJK-friendly substring) when available and the query
        has >= 3 characters; otherwise falls back to LIKE.
        """
        if kind not in self._CONTENT_KINDS:
            raise ValueError(f"unsupported kind: {kind}")
        limit, offset = self._page(limit, offset)
        kw = (keyword or "").strip()
        if not kw:
            return []
        if self._fts_enabled and len(kw) >= 3:
            phrase = '"' + kw.replace('"', '""') + '"'
            try:
                with self._connect() as conn:
                    if kind == "users":
                        rows = conn.execute(
                            "SELECT user_key, nick_name, user_name, sign FROM users_fts "
                            "WHERE users_fts MATCH ? ORDER BY rank, rowid LIMIT ? OFFSET ?",
                            (phrase, int(limit), int(offset)),
                        ).fetchall()
                    elif kind == "threads":
                        rows = conn.execute(
                            "SELECT user_key, tid, fname, title, substr(text, 1, 120) AS snippet "
                            "FROM user_threads_fts WHERE user_threads_fts MATCH ? ORDER BY rank, rowid LIMIT ? OFFSET ?",
                            (phrase, int(limit), int(offset)),
                        ).fetchall()
                    else:
                        rows = conn.execute(
                            "SELECT user_key, pid, fname, thread_title, substr(text, 1, 120) AS snippet "
                            "FROM user_posts_fts WHERE user_posts_fts MATCH ? ORDER BY rank, rowid LIMIT ? OFFSET ?",
                            (phrase, int(limit), int(offset)),
                        ).fetchall()
                    return [dict(r) for r in rows]
            except sqlite3.OperationalError:
                pass
        return self._like_search(kind, kw, limit, offset)

    def count_content(self, kind: str, keyword: str) -> int:
        if kind not in self._CONTENT_KINDS:
            raise ValueError(f"unsupported kind: {kind}")
        kw = (keyword or "").strip()
        if not kw:
            return 0
        if self._fts_enabled and len(kw) >= 3:
            phrase = '"' + kw.replace('"', '""') + '"'
            table = {"users": "users_fts", "threads": "user_threads_fts", "posts": "user_posts_fts"}[kind]
            try:
                with self._connect() as conn:
                    row = conn.execute(
                        f"SELECT COUNT(*) FROM {table} WHERE {table} MATCH ?", (phrase,)
                    ).fetchone()
                    return int(row[0]) if row is not None else 0
            except sqlite3.OperationalError:
                pass
        return self._like_count(kind, kw)


    def list_user_activity(
        self,
        user_key: str,
        *,
        kind: str = "all",
        forum: str = "",
        keyword: str = "",
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        """合并主题帖与回复/楼中楼为一条按时间倒序的发言时间线（分页）。"""
        limit, offset = self._page(limit, offset)
        if kind not in {"all", "thread", "reply", "comment"}:
            raise ValueError(f"unsupported kind: {kind!r}")
        thread_sql = (
            "SELECT 'thread' AS kind, tid, pid, fname, title, text, "
            "reply_num, view_num, agree, 0 AS is_comment, create_time "
            "FROM user_threads WHERE user_key = :k"
        )
        post_sql = (
            "SELECT CASE WHEN is_comment = 1 THEN 'comment' ELSE 'reply' END AS kind, "
            "tid, pid, fname, thread_title AS title, text, 0 AS reply_num, "
            "0 AS view_num, 0 AS agree, is_comment, create_time "
            "FROM user_posts WHERE user_key = :k"
        )
        if kind == "thread":
            union = thread_sql
        elif kind in {"reply", "comment"}:
            flag = 1 if kind == "comment" else 0
            union = post_sql + f" AND is_comment = {flag}"
        else:
            union = thread_sql + " UNION ALL " + post_sql
        # 吧筛选与关键词搜索在外层套一层：合并后的行都用同样的列名，
        # 无需在两个子查询里各写一遍过滤条件。
        where: list[str] = []
        params: dict[str, Any] = {"k": user_key, "limit": limit, "offset": offset}
        if forum.strip():
            where.append("fname = :forum")
            params["forum"] = forum.strip()
        if keyword.strip():
            where.append("(title LIKE :kw ESCAPE '!' OR text LIKE :kw ESCAPE '!')")
            params["kw"] = "%" + keyword.strip().replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
        outer = f"SELECT * FROM ({union})"
        if where:
            outer += " WHERE " + " AND ".join(where)
        with self._connect() as conn:
            conn.execute("BEGIN")
            if conn.execute("SELECT 1 FROM users WHERE user_key = ?", (user_key,)).fetchone() is None:
                raise KeyError(f"User not found: {user_key}")
            total = conn.execute(
                f"SELECT COUNT(*) FROM ({outer})", params
            ).fetchone()[0]
            # 可用吧列表供前端做下拉筛选（全量，不受当前筛选影响）。
            forums_available = [
                r[0] for r in conn.execute(
                    "SELECT DISTINCT fname FROM ("
                    "  SELECT fname FROM user_threads WHERE user_key = :k "
                    "  UNION SELECT fname FROM user_posts WHERE user_key = :k"
                    ") WHERE fname <> '' ORDER BY fname",
                    {"k": user_key},
                ).fetchall()
            ]
            rows = conn.execute(
                f"{outer} ORDER BY create_time DESC, tid DESC, pid DESC "
                "LIMIT :limit OFFSET :offset",
                params,
            ).fetchall()
        items = [dict(r) for r in rows]
        for item in items:
            text = item.get("text") or ""
            item["snippet"] = text[:200]
        return {
            "user_key": user_key,
            "kind": kind,
            "forum": forum.strip(),
            "keyword": keyword.strip(),
            "forums_available": forums_available,
            "total": int(total),
            "limit": limit,
            "offset": offset,
            "items": items,
        }
    def get_user_detail(self, user_key: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            conn.execute("BEGIN")
            row = conn.execute("SELECT * FROM users WHERE user_key = ?", (user_key,)).fetchone()
            if row is None:
                return None
            profile = dict(row)
            profile["display_name"] = (
                profile["nick_name"] or profile["user_name"] or profile["portrait"] or str(profile["user_id"])
            )

            def count(sql: str) -> int:
                r = conn.execute(sql, (user_key,)).fetchone()
                return int(r[0]) if r is not None else 0

            thread_rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT tid, fname, title, reply_num, view_num, create_time FROM user_threads "
                    "WHERE user_key = ? ORDER BY create_time DESC, tid DESC LIMIT 10",
                    (user_key,),
                ).fetchall()
            ]
            post_rows = [
                dict(r)
                for r in conn.execute(
                    # is_comment 区分「楼中楼」与「主题帖回复」：前端要把两者合并成
                    # 一条发言时间线，必须带上这个标记才能标注来源。
                    "SELECT pid, tid, fname, thread_title, substr(text, 1, 200) AS snippet, "
                    "is_comment, create_time FROM user_posts "
                    "WHERE user_key = ? ORDER BY create_time DESC, pid DESC LIMIT 50",
                    (user_key,),
                ).fetchall()
            ]
            top_follows = [
                dict(r)
                for r in conn.execute(
                    "SELECT fname, level, exp FROM user_follow_forums WHERE user_key = ? "
                    "ORDER BY exp DESC, level DESC, fname ASC LIMIT 20",
                    (user_key,),
                ).fetchall()
            ]
            snapshots = [
                dict(r)
                for r in conn.execute(
                    "SELECT s.snapshot_id, s.forum_name, s.created_at, sm.target_forum_level "
                    "FROM snapshot_members sm JOIN forum_snapshots s ON s.snapshot_id = sm.snapshot_id "
                    "WHERE sm.user_key = ? ORDER BY s.created_at DESC, s.snapshot_id DESC",
                    (user_key,),
                ).fetchall()
            ]
            return {
                "profile": profile,
                "counts": {
                    "threads": count("SELECT COUNT(*) FROM user_threads WHERE user_key = ?"),
                    "posts": count("SELECT COUNT(*) FROM user_posts WHERE user_key = ?"),
                    "followed_forums": count("SELECT COUNT(*) FROM user_follow_forums WHERE user_key = ?"),
                    "followings": count(
                        "SELECT COUNT(*) FROM user_relations WHERE user_key = ? AND relation_type = 'following'"
                    ),
                    "followers": count(
                        "SELECT COUNT(*) FROM user_relations WHERE user_key = ? AND relation_type = 'follower'"
                    ),
                    "activity_events": count("SELECT COUNT(*) FROM activity_events WHERE user_key = ?"),
                    "snapshot_memberships": count("SELECT COUNT(*) FROM snapshot_members WHERE user_key = ?"),
                },
                "top_followed_forums": top_follows,
                "recent_threads": thread_rows,
                "recent_posts": post_rows,
                "snapshots": snapshots,
            }

    def search_snapshots(
        self, *, forum: str = "", strategy: str = "", limit: int = 50, offset: int = 0
    ) -> list[dict[str, Any]]:
        limit, offset = self._page(limit, offset)
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM forum_snapshots
                WHERE (:forum = '' OR forum_name LIKE :like ESCAPE '!')
                  AND (:strategy = '' OR sampling_strategy = :strategy)
                ORDER BY created_at DESC, snapshot_id DESC
                LIMIT :limit OFFSET :offset
                """,
                {
                    "forum": str(forum or ""),
                    "like": self._like(str(forum or "")),
                    "strategy": str(strategy or ""),
                    "limit": int(limit),
                    "offset": int(offset),
                },
            ).fetchall()
            return [dict(r) for r in rows]

    def count_snapshots(self, *, forum: str = "", strategy: str = "") -> int:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM forum_snapshots "
                "WHERE (:forum = '' OR forum_name LIKE :like ESCAPE '!') AND (:strategy = '' OR sampling_strategy = :strategy)",
                {"forum": str(forum or ""), "like": self._like(str(forum or "")), "strategy": str(strategy or "")},
            ).fetchone()
            return int(row[0]) if row is not None else 0

    def get_snapshot_detail(self, snapshot_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            conn.execute("BEGIN")
            row = conn.execute("SELECT * FROM forum_snapshots WHERE snapshot_id = ?", (snapshot_id,)).fetchone()
            if row is None:
                return None
            meta = dict(row)
            counts = conn.execute(
                "SELECT COUNT(*) AS members, COALESCE(SUM(privacy_hidden), 0) AS hidden "
                "FROM snapshot_members WHERE snapshot_id = ?",
                (snapshot_id,),
            ).fetchone()
            level_valid = int(meta["level_to_valid"] if meta["level_to_valid"] is not None else 1)
            has_scoped = bool(meta.get("scoped_follows", 0)) or conn.execute(
                "SELECT 1 FROM snapshot_member_follows WHERE snapshot_id = ? LIMIT 1", (snapshot_id,)
            ).fetchone() is not None
            # BUG-02: 下钻快照排除全部交集构成吧，Top 列表不再被 A/B 自身霸占。
            targets = sorted(expand_target_forums(meta["forum_name"]))
            target_ph = ",".join("?" * len(targets))
            if has_scoped:
                top_sql = (
                    "SELECT f.fname, COUNT(DISTINCT f.user_key) AS users, MAX(f.level) AS max_level "
                    "FROM snapshot_member_follows f "
                    "JOIN snapshot_members sm ON sm.snapshot_id = f.snapshot_id AND sm.user_key = f.user_key "
                    f"WHERE f.snapshot_id = ? AND sm.privacy_hidden = 0 AND f.fname NOT IN ({target_ph}) AND f.level >= ? "
                    "GROUP BY f.fname ORDER BY users DESC LIMIT 20"
                )
            else:
                top_sql = (
                    "SELECT f.fname, COUNT(DISTINCT f.user_key) AS users, MAX(f.level) AS max_level "
                    "FROM user_follow_forums f JOIN snapshot_members sm ON sm.user_key = f.user_key "
                    f"WHERE sm.snapshot_id = ? AND sm.privacy_hidden = 0 AND f.fname NOT IN ({target_ph}) AND f.level >= ? "
                    "GROUP BY f.fname ORDER BY users DESC LIMIT 20"
                )
            top_forums = [
                dict(r)
                for r in conn.execute(
                    top_sql, (snapshot_id, *targets, level_valid)
                ).fetchall()
            ]
            return {
                "snapshot": meta,
                "member_count": int(counts["members"] or 0),
                "hidden_members": int(counts["hidden"] or 0),
                "top_followed_forums": top_forums,
            }

    def count_activity_events(
        self, *, forum: str = "", user_key: str = "", start_ts: int = 0, end_ts: int = 0
    ) -> int:
        clauses = ["1=1"]
        params: dict[str, Any] = {}
        if forum:
            clauses.append("forum_name = :forum")
            params["forum"] = forum
        if user_key:
            clauses.append("user_key = :user_key")
            params["user_key"] = user_key
        if start_ts:
            clauses.append("ts >= :start_ts")
            params["start_ts"] = self._int64(start_ts)
        if end_ts:
            clauses.append("ts <= :end_ts")
            params["end_ts"] = self._int64(end_ts)
        with self._connect() as conn:
            row = conn.execute(
                f"SELECT COUNT(*) FROM activity_events WHERE {' AND '.join(clauses)}", params
            ).fetchone()
            return int(row[0]) if row is not None else 0

    def query_activity_events(
        self,
        *,
        forum: str = "",
        user_key: str = "",
        start_ts: int = 0,
        end_ts: int = 0,
        limit: int = 200,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        limit, offset = self._page(limit, offset)
        clauses = ["1=1"]
        params: dict[str, Any] = {"limit": limit, "offset": offset}
        if forum:
            clauses.append("forum_name = :forum")
            params["forum"] = forum
        if user_key:
            clauses.append("user_key = :user_key")
            params["user_key"] = user_key
        if start_ts:
            clauses.append("ts >= :start_ts")
            params["start_ts"] = self._int64(start_ts)
        if end_ts:
            clauses.append("ts <= :end_ts")
            params["end_ts"] = self._int64(end_ts)
        where = " AND ".join(clauses)
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM activity_events WHERE {where} ORDER BY ts DESC, forum_name ASC, user_key ASC, kind ASC LIMIT :limit OFFSET :offset",
                params,
            ).fetchall()
            return [dict(r) for r in rows]

    def list_cache_entries(self, kind: str = "", limit: int = 200) -> list[dict[str, Any]]:
        limit_i, _ = self._page(limit, 0)
        kind_norm = str(kind or "")
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT cache_key, kind, ref_id, coverage_start_ts, coverage_end_ts, fetched_at,
                       LENGTH(CAST(payload_json AS BLOB)) AS payload_bytes
                FROM collection_cache
                WHERE (:kind = '' OR kind = :kind)
                ORDER BY fetched_at DESC, cache_key ASC LIMIT :limit
                """,
                {"kind": kind_norm, "limit": limit_i},
            ).fetchall()
            return [dict(r) for r in rows]

    def delete_cache_entry(self, cache_key: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM collection_cache WHERE cache_key = ?", (cache_key,))
            return cur.rowcount > 0

    def clear_cache(self, kind: str = "") -> int:
        with self._connect() as conn:
            if kind:
                cur = conn.execute("DELETE FROM collection_cache WHERE kind = ?", (kind,))
            else:
                cur = conn.execute("DELETE FROM collection_cache")
            return int(cur.rowcount or 0)

    # ------------------------------------------------------------------ #
    # Resumable collection runs
    # ------------------------------------------------------------------ #
    def start_run(self, run_key: str, kind: str, params: dict[str, Any], cursor: dict[str, Any] | None = None) -> dict[str, Any]:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM collection_runs WHERE run_key = ?", (run_key,)).fetchone()
            if row is not None:
                if row["status"] != "running":
                    now = utc_now_iso()
                    conn.execute(
                        "DELETE FROM collection_partial_samples WHERE run_key = ?", (run_key,)
                    )
                    # member_history 的分期数据缓存在 partial:{run_key} 下，重启时
                    # 一并清除，否则续采可能恢复旧任务的过期分期数据。
                    conn.execute(
                        "DELETE FROM collection_cache WHERE cache_key = ?", (f"partial:{run_key}",)
                    )
                    conn.execute(
                        "UPDATE collection_runs SET kind = ?, params_json = ?, stage = 'running', "
                        "cursor_json = ?, status = 'running', updated_at = ? WHERE run_key = ?",
                        (kind, json.dumps(params, ensure_ascii=False),
                         json.dumps(cursor or {}, ensure_ascii=False), now, run_key),
                    )
                    merged = dict(row)
                    merged.update({
                        "kind": kind, "params_json": json.dumps(params, ensure_ascii=False),
                        "stage": "running", "cursor_json": json.dumps(cursor or {}, ensure_ascii=False),
                        "status": "running", "updated_at": now,
                    })
                    return merged
                # Already running (e.g. resumed after interruption): reset the
                # visible stage/time so list_runs does not keep showing "interrupted".
                now = utc_now_iso()
                conn.execute(
                    "UPDATE collection_runs SET stage = 'running', updated_at = ? WHERE run_key = ?",
                    (now, run_key),
                )
                merged = dict(row)
                merged["stage"] = "running"
                merged["updated_at"] = now
                return merged
            now = utc_now_iso()
            conn.execute(
                "INSERT INTO collection_runs (run_key, kind, params_json, stage, cursor_json, status, created_at, updated_at) "
                "VALUES (?, ?, ?, 'running', ?, 'running', ?, ?)",
                (run_key, kind, json.dumps(params, ensure_ascii=False),
                 json.dumps(cursor or {}, ensure_ascii=False), now, now),
            )
            return {
                "run_key": run_key, "kind": kind, "params_json": json.dumps(params, ensure_ascii=False),
                "stage": "running", "cursor_json": json.dumps(cursor or {}, ensure_ascii=False),
                "status": "running", "created_at": now, "updated_at": now,
            }

    def get_run(self, run_key: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM collection_runs WHERE run_key = ?", (run_key,)).fetchone()
            return dict(row) if row is not None else None

    def update_run(
        self,
        run_key: str,
        *,
        stage: str | None = None,
        cursor: dict[str, Any] | None = None,
        status: str | None = None,
    ) -> None:
        sets = ["updated_at = ?"]
        params: list[Any] = [utc_now_iso()]
        if stage is not None:
            sets.append("stage = ?"); params.append(stage)
        if status is not None:
            sets.append("status = ?"); params.append(status)
        if cursor is not None:
            sets.append("cursor_json = ?"); params.append(json.dumps(cursor, ensure_ascii=False))
        params.append(run_key)
        with self._connect() as conn:
            conn.execute(f"UPDATE collection_runs SET {', '.join(sets)} WHERE run_key = ?", params)

    def finish_run(self, run_key: str) -> None:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "UPDATE collection_runs SET stage = 'done', status = 'done', updated_at = ? WHERE run_key = ?",
                (utc_now_iso(), run_key),
            )
            conn.execute("DELETE FROM collection_partial_samples WHERE run_key = ?", (run_key,))
            # M-06: 与 start_run / clear_run 对齐，完结时清理 member_history 的
            # partial:{run_key} 分期缓存，否则大体积分期 JSON 永久滞留。
            conn.execute("DELETE FROM collection_cache WHERE cache_key = ?", (f"partial:{run_key}",))

    def clear_run(self, run_key: str) -> None:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DELETE FROM collection_partial_samples WHERE run_key = ?", (run_key,))
            conn.execute("DELETE FROM collection_runs WHERE run_key = ?", (run_key,))
            # member_history buffers finished cohorts under `partial:{run_key}`;
            # leaving it behind would resume from data the user asked to discard.
            conn.execute(
                "DELETE FROM collection_cache WHERE cache_key = ?", (f"partial:{run_key}",)
            )

    def list_runs(
        self, kind: str = "", limit: int = 100, *, include_done: bool = False
    ) -> list[dict[str, Any]]:
        """List collection runs; finished ones are hidden unless asked for.

        This view exists to find *unfinished* checkpoints. Without the filter a
        long-lived install fills the default 100 rows with done runs and the
        actual interrupted tasks become unreachable.
        """
        limit, _ = self._page(limit, 0)
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT run_key, kind, stage, status, created_at, updated_at FROM collection_runs "
                "WHERE (:kind = '' OR kind = :kind) "
                "AND (:include_done = 1 OR status != 'done') "
                "ORDER BY updated_at DESC, run_key ASC LIMIT :limit",
                {"kind": str(kind or ""), "limit": int(limit), "include_done": int(bool(include_done))},
            ).fetchall()
            return [dict(r) for r in rows]

    def add_partial_samples(self, run_key: str, samples: list[ForumMemberSample], period_index: int = -1) -> int:
        rows = []
        for s in samples:
            try:
                key = s.profile.canonical_key
            except ValueError:
                continue
            rows.append((
                run_key, int(period_index), key, int(s.target_forum_level),
                int(bool(s.privacy_hidden)),
                float(s.weight if getattr(s, "weight", None) is not None else 1.0),
                json.dumps(s.profile.to_dict(), ensure_ascii=False),
                json.dumps([f.to_dict() for f in s.followed_forums], ensure_ascii=False),
            ))
        if not rows:
            return 0
        with self._connect() as conn:
            conn.executemany(
                "INSERT OR REPLACE INTO collection_partial_samples "
                "(run_key, period_index, user_key, target_forum_level, privacy_hidden, weight, profile_json, follows_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
            # 断点样本同时写入 users / user_follow_forums：这两个表才是
            # load_fresh_profiles_and_follows 的读取来源。只写 partial 表的话，
            # 中断后再跑仍然要把同一批用户重新抓一遍。
            for sample in samples:
                try:
                    sample.profile.canonical_key
                except ValueError:
                    continue
                ukey = self._upsert_user_cur(conn, sample.profile)
                for ff in sample.followed_forums:
                    conn.execute(
                        """
                        INSERT INTO user_follow_forums (
                            user_key, fname, fid, level, exp, source
                        ) VALUES (?, ?, ?, ?, ?, ?)
                        ON CONFLICT(user_key, fname) DO UPDATE SET
                            fid = CASE WHEN excluded.fid > 0 THEN excluded.fid ELSE user_follow_forums.fid END,
                            level = MAX(user_follow_forums.level, excluded.level),
                            exp = MAX(user_follow_forums.exp, excluded.exp),
                            source = CASE WHEN excluded.source != '' THEN excluded.source ELSE user_follow_forums.source END
                        """,
                        (ukey, ff.fname, ff.fid, ff.level, ff.exp, ff.source),
                    )
        return len(rows)

    def load_partial_samples(self, run_key: str, period_index: int | None = None) -> list[ForumMemberSample]:
        # Deferred import: collector.cache imports this module, so a module-level
        # import here would close the cycle.
        from ..collector.serialization import _require_dict, follow_from_dict, profile_from_dict

        with self._connect() as conn:
            if period_index is None:
                rows = conn.execute(
                    "SELECT * FROM collection_partial_samples WHERE run_key = ? ORDER BY period_index, user_key",
                    (run_key,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM collection_partial_samples WHERE run_key = ? AND period_index = ? ORDER BY user_key",
                    (run_key, int(period_index)),
                ).fetchall()
        result: list[ForumMemberSample] = []
        for r in rows:
            try:
                # Filter unknown keys instead of unpacking blindly: a field added
                # to UserProfile used to make every stored sample un-restorable,
                # silently discarding the whole checkpoint after an upgrade.
                profile = profile_from_dict(_require_dict(json.loads(r["profile_json"]), "profile"))
                raw_follows = json.loads(r["follows_json"])
                if not isinstance(raw_follows, list):
                    raise TypeError("follows_json 必须是数组")
                follows = [follow_from_dict(_require_dict(d, "follow")) for d in raw_follows]
            except (TypeError, ValueError, KeyError, AttributeError) as exc:
                logger.warning("跳过损坏的断点样本 (run=%s): %s", run_key, exc)
                continue
            result.append(
                ForumMemberSample(
                    profile=profile,
                    target_forum_level=int(r["target_forum_level"]),
                    followed_forums=follows,
                    privacy_hidden=bool(r["privacy_hidden"]),
                    weight=float(r["weight"] if r["weight"] is not None else 1.0),
                )
            )
        return result

    def count_partial_samples(self, run_key: str) -> int:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM collection_partial_samples WHERE run_key = ?", (run_key,)
            ).fetchone()
            return int(row[0]) if row is not None else 0

    def delete_partial_samples(self, run_key: str) -> int:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM collection_partial_samples WHERE run_key = ?", (run_key,))
            return int(cur.rowcount or 0)

    def delete_user(self, user_key: str) -> bool:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            user_row = conn.execute("SELECT * FROM users WHERE user_key = ?", (user_key,)).fetchone()
            identifiers = {user_key}
            if user_row is not None:
                for field in ("user_id", "portrait", "user_name", "tieba_uid"):
                    value = user_row[field] if field in user_row.keys() else None
                    if value:
                        identifiers.add(str(value))
            snap_ids = [
                r["snapshot_id"]
                for r in conn.execute(
                    "SELECT snapshot_id FROM snapshot_members WHERE user_key = ?", (user_key,)
                ).fetchall()
            ]
            if self._fts_enabled:
                # 建议1: FTS 虚表按 UNINDEXED 列删除会全表扫描；先从基表取 rowid
                # 再按 rowid IN 删除（与 _absorb_legacy_users 同一口径）。
                for table, fts_table in (
                    ("users", "users_fts"),
                    ("user_threads", "user_threads_fts"),
                    ("user_posts", "user_posts_fts"),
                ):
                    ids = [
                        r["rowid"]
                        for r in conn.execute(
                            f"SELECT rowid FROM {table} WHERE user_key = ?", (user_key,)
                        ).fetchall()
                    ]
                    self._fts_delete_by_rowids(conn, fts_table, ids)
            conn.execute("DELETE FROM activity_events WHERE user_key = ?", (user_key,))
            conn.execute("DELETE FROM snapshot_member_follows WHERE user_key = ?", (user_key,))
            conn.execute("DELETE FROM collection_partial_samples WHERE user_key = ?", (user_key,))
            conn.execute(
                "DELETE FROM collection_runs WHERE json_extract(cursor_json, '$.user_key') = ? "
                "OR CAST(json_extract(params_json, '$.identifier') AS TEXT) IN ("
                + ",".join("?" * len(identifiers)) + ")",
                (user_key, *sorted(identifiers)),
            )
            conn.execute("DELETE FROM ai_analyses WHERE target_type = 'user' AND target_key = ?", (user_key,))
            conn.execute("DELETE FROM collection_cache WHERE kind = 'user' AND ref_id = ?", (user_key,))
            cur = conn.execute("DELETE FROM users WHERE user_key = ?", (user_key,))
            # Keep snapshot counters consistent with the remaining member rows.
            for sid in snap_ids:
                self._recount_snapshot_stats(conn, sid)
            return cur.rowcount > 0

    def delete_forum(self, forum_name: str) -> dict[str, int]:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            snap_ids = [
                r[0]
                for r in conn.execute(
                    "SELECT snapshot_id FROM forum_snapshots WHERE forum_name = ?", (forum_name,)
                ).fetchall()
            ]
            for sid in snap_ids:
                conn.execute("DELETE FROM ai_analyses WHERE target_type = 'forum' AND target_key = ?", (sid,))
            conn.execute("DELETE FROM forum_snapshots WHERE forum_name = ?", (forum_name,))
            events = conn.execute("DELETE FROM activity_events WHERE forum_name = ?", (forum_name,)).rowcount
            coverage = conn.execute("DELETE FROM activity_coverage WHERE forum_name = ?", (forum_name,)).rowcount
            cache_entries = conn.execute(
                "DELETE FROM collection_cache WHERE json_extract(params_json, '$.forum') = ?", (forum_name,)
            ).rowcount
            cache_entries += conn.execute(
                "DELETE FROM collection_cache WHERE json_extract(params_json, '$.run') IN ("
                "SELECT run_key FROM collection_runs WHERE json_extract(params_json, '$.forum') = ?)",
                (forum_name,),
            ).rowcount
            partials = conn.execute(
                "DELETE FROM collection_partial_samples WHERE run_key IN ("
                "SELECT run_key FROM collection_runs WHERE json_extract(params_json, '$.forum') = ?)",
                (forum_name,),
            ).rowcount
            runs = conn.execute(
                "DELETE FROM collection_runs WHERE json_extract(params_json, '$.forum') = ?",
                (forum_name,),
            ).rowcount
            coverage += conn.execute(
                "DELETE FROM activity_coverage_ranges WHERE forum_name = ?", (forum_name,)
            ).rowcount
            return {
                "snapshots": len(snap_ids),
                "activity_events": int(events or 0),
                "cache_entries": int(cache_entries or 0),
                "runs": int(runs or 0),
                "partial_samples": int(partials or 0),
                "coverage_ranges": int(coverage or 0),
            }

    def run_readonly_query(self, sql: str, params: dict[str, Any] | None = None, limit: int = 500) -> list[dict[str, Any]]:
        text = (sql or "").strip()
        if not text:
            raise ValueError("空查询")
        try:
            limit_i = int(limit)
        except (TypeError, ValueError, OverflowError):
            limit_i = 500
        if limit_i < 1:
            raise ValueError("limit 必须 >= 1")
        limit_i = min(limit_i, 10000)
        lowered = text.lower().lstrip()
        if not (lowered.startswith("select") or lowered.startswith("with") or lowered.startswith("pragma")):
            raise ValueError("只允许 SELECT / WITH / PRAGMA 只读查询")
        if lowered.startswith("pragma"):
            pattern = (
                r"^pragma\s+(table_info|table_xinfo|index_info|index_list|"
                r"page_count|page_size|user_version|schema_version)\s*(\([^)]*\))?\s*;?$"
            )
            if not re.match(pattern, lowered):
                # database_list is excluded on purpose: it leaks the host path of the file.
                raise ValueError("仅允许只读 PRAGMA（table_info / index_list / page_count 等）")

        # A真正只读的连接：URI mode=ro + query_only，配合 fetchmany 限制行数，
        # 避免括号式 PRAGMA 写入、外层 LIMIT 注释逃逸等问题。
        try:
            conn = sqlite3.connect(f"{self.db_path.resolve().as_uri()}?mode=ro", uri=True, timeout=30.0)
        except sqlite3.Error as exc:  # pragma: no cover - defensive
            raise ValueError(f"无法打开只读连接: {exc}") from exc
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA query_only = ON")
            # H-04: 限制单值/单语句规模。SELECT zeroblob(10^9) 会在单条虚拟机
            # 指令内分配 GB 级内存，进度回调打断不了单次分配——先把它变成
            # 可预期的「string or blob too big」错误。32MB 的额度既能拦住 DoS，
            # 又允许 collection_cache 里数 MB 的 payload 被正常检索。
            if hasattr(conn, "setlimit"):  # pragma: no branch - Python 3.11+
                conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 32 * 1024 * 1024)
                conn.setlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH, 100_000)
                conn.setlimit(sqlite3.SQLITE_LIMIT_EXPR_DEPTH, 200)
            # FTS5 虚表在新连接上首次访问时，xConnect 会触发一次对 sqlite_master
            # 的 SQLITE_UPDATE；authorizer 会拒绝它，导致所有 FTS5 查询直接失败。
            # 在注册 authorizer 之前预热三张虚表，让 xConnect 先行完成。
            for fts_table in _FTS_COLUMNS:
                try:
                    conn.execute(f"SELECT 1 FROM {fts_table} LIMIT 0")
                except sqlite3.Error:
                    # FTS5 扩展不可用或虚表尚未创建：与主连接的 _fts_enabled 语义一致。
                    pass
            # 语句级正则只是第一道闸；authorizer 在编译期逐条裁决，任何
            # 非白名单 PRAGMA / pragma_ 表值函数都会被拒（SQLITE_DENY）。
            conn.set_authorizer(_readonly_authorizer)
            deadline = time.monotonic() + 5.0

            def _timeout() -> int:
                return 1 if time.monotonic() > deadline else 0

            conn.set_progress_handler(_timeout, 1000)
            cursor = conn.execute(text, params or {})
            rows = cursor.fetchmany(limit_i)
            return [dict(r) for r in rows]
        except sqlite3.Error as exc:
            raise ValueError(f"只读查询失败: {exc}") from exc
        finally:
            conn.close()

    def vacuum(self) -> None:
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        try:
            conn.execute("VACUUM")
        finally:
            conn.close()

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
