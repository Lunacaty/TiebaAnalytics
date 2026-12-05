"""Regression tests for BUG-04: concurrent schema migration and the WAL switch.

The audit reproduced two failures when several threads open the same database:

* `PRAGMA table_info(...)` followed by `ALTER TABLE ... ADD COLUMN` outside a
  write transaction, so two openers both read the old schema and the loser
  raised `sqlite3.OperationalError: duplicate column name`.
* `PRAGMA journal_mode=WAL` living inside `SCHEMA_SQL`, so concurrent
  `executescript` on a fresh file could raise `database is locked`.
"""

from __future__ import annotations

import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from tieba_analytics.storage.database import SCHEMA_SQL, AnalyticsDatabase

# The pre-migration shape of activity_coverage: the later audit columns
# (max_users / with_comments / comment_limit / ...) are deliberately absent so
# every opening connection has to run the ALTER statements.
_LEGACY_COVERAGE_SQL = """
CREATE TABLE IF NOT EXISTS activity_coverage (
    forum_name TEXT PRIMARY KEY,
    start_ts INTEGER NOT NULL DEFAULT 0,
    end_ts INTEGER NOT NULL DEFAULT 0,
    label TEXT NOT NULL DEFAULT ''
);
"""


def _make_legacy_db(path: Path) -> None:
    conn = sqlite3.connect(path)
    try:
        conn.executescript(_LEGACY_COVERAGE_SQL)
        conn.commit()
    finally:
        conn.close()


def _open_concurrently(path: Path, threads: int = 16) -> list[str]:
    errors: list[str] = []
    barrier = threading.Barrier(threads)

    def _open() -> None:
        # Line every thread up so the opens really overlap.
        try:
            barrier.wait(timeout=10)
        except threading.BrokenBarrierError:  # pragma: no cover - defensive
            pass
        try:
            AnalyticsDatabase(path)
        except BaseException as exc:  # noqa: BLE001 - the failure itself is the assertion
            errors.append(f"{type(exc).__name__}: {exc}")

    workers = [threading.Thread(target=_open) for _ in range(threads)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=30)
    return errors


class TestConcurrentMigration(unittest.TestCase):
    """BUG-04: a concurrent open of a database needing migration must not raise."""

    def test_wal_is_not_switched_inside_schema_sql(self) -> None:
        """The WAL switch must be serialized, not part of the shared script."""
        self.assertNotIn("journal_mode", SCHEMA_SQL.lower())

    def test_concurrent_open_migrates_once_without_duplicate_column(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "legacy.db"
            _make_legacy_db(db_path)
            errors = _open_concurrently(db_path)
            self.assertEqual(errors, [], f"concurrent migration failed: {errors[:3]}")

            # Exactly one migration result: every expected column exists once.
            conn = sqlite3.connect(db_path)
            try:
                columns = [row[1] for row in conn.execute("PRAGMA table_info(activity_coverage)")]
            finally:
                conn.close()
            for expected in ("max_users", "with_comments", "comment_limit", "max_reply_pages",
                             "follow_forum_pages", "weight_window"):
                self.assertEqual(columns.count(expected), 1, expected)

    def test_concurrent_open_of_a_fresh_database(self) -> None:
        """A brand-new file needs the WAL switch, which used to raise "locked"."""
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "fresh.db"
            errors = _open_concurrently(db_path)
            self.assertEqual(errors, [], f"concurrent create failed: {errors[:3]}")

            conn = sqlite3.connect(db_path)
            try:
                mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
            finally:
                conn.close()
            self.assertEqual(mode.lower(), "wal")

    def test_repeated_open_of_the_same_database(self) -> None:
        """Sequential re-opens must stay idempotent after the migration ran."""
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "repeat.db"
            first = AnalyticsDatabase(db_path)
            self.assertIsNotNone(first)
            for _ in range(5):
                AnalyticsDatabase(db_path)  # must not raise duplicate column


if __name__ == "__main__":
    unittest.main()
