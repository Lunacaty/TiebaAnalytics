"""Regression tests for the audit batch: API threading, bounds, CLI validation."""

from __future__ import annotations

import asyncio
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from click.testing import CliRunner
from fastapi.testclient import TestClient

from tieba_analytics.api import app as app_module
from tieba_analytics.api.app import create_app
from tieba_analytics.cli import main as cli_main
from tieba_analytics.collector.cache import CollectionService
from tieba_analytics.config import AppConfig, LLMConfig, TiebaConfig
from tieba_analytics.storage.database import AnalyticsDatabase

from tests.mock_aiotieba import MockAioTiebaClient


def _cfg(tmp: Path) -> AppConfig:
    return AppConfig(
        tieba=TiebaConfig(max_concurrency=8, rate_limit_per_sec=500.0),
        llm=LLMConfig(provider="offline"),
        db_path=tmp / "audit8.db",
        output_dir=tmp / "out",
    )


class TestCollectionRunsOffTheEventLoop(unittest.TestCase):
    """BUG-05: the synchronous SQLite work must not run on the FastAPI loop."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.cfg = _cfg(self.tmp)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_service_runs_on_a_worker_thread(self) -> None:
        app = create_app(self.cfg, client_factory=MockAioTiebaClient)
        seen: list[int] = []
        original = CollectionService.forum_composition

        async def _spy(service, *args, **kwargs):
            seen.append(threading.get_ident())
            return await original(service, *args, **kwargs)

        CollectionService.forum_composition = _spy
        try:
            with TestClient(app) as client:
                res = client.post(
                    "/api/v1/collect/forum",
                    json={"forum_name": "显卡", "pages": 1, "with_ai": False},
                )
        finally:
            CollectionService.forum_composition = original

        self.assertEqual(res.status_code, 200)
        self.assertEqual(len(seen), 1)
        # The collection must not execute on the caller (main) thread.
        self.assertNotEqual(seen[0], threading.get_ident())

    def test_health_stays_responsive_during_blocking_collection(self) -> None:
        """A blocking collection body must not stall the FastAPI event loop."""
        app = create_app(self.cfg, client_factory=MockAioTiebaClient)
        release = threading.Event()
        entered = threading.Event()
        original = CollectionService.forum_composition
        block_seconds = 3.0

        async def _blocking(service, *args, **kwargs):
            entered.set()
            # A real blocking call stands in for the synchronous SQLite writes.
            time.sleep(block_seconds)
            return await original(service, *args, **kwargs)

        CollectionService.forum_composition = _blocking
        results: dict[str, object] = {}
        try:
            with TestClient(app) as client:

                def _collect(tag: str) -> None:
                    results[tag] = client.post(
                        "/api/v1/collect/forum",
                        json={"forum_name": "显卡", "pages": 1, "with_ai": False},
                    )

                threads = [threading.Thread(target=_collect, args=(n,)) for n in ("a", "b")]
                for thread in threads:
                    thread.start()
                self.assertTrue(entered.wait(10.0))
                started = time.monotonic()
                health = client.get("/health")
                elapsed = time.monotonic() - started
                # Blocked loop => this waits for the collection to finish.
                self.assertLess(elapsed, block_seconds / 2)
                self.assertEqual(health.status_code, 200)
                self.assertEqual(health.json()["status"], "ok")
                for thread in threads:
                    thread.join(60.0)
        finally:
            CollectionService.forum_composition = original
            release.set()

        self.assertEqual({k: v.status_code for k, v in results.items()}, {"a": 200, "b": 200})

    def test_runtime_reuses_one_singleton_per_app(self) -> None:
        app = create_app(self.cfg, client_factory=MockAioTiebaClient)
        with TestClient(app) as client:
            first = app.state.service
            self.assertIsNotNone(first)
            self.assertEqual(client.get("/health").status_code, 200)
            self.assertEqual(
                client.post(
                    "/api/v1/collect/forum",
                    json={"forum_name": "显卡", "pages": 1, "with_ai": False},
                ).status_code,
                200,
            )
            # Single-flight locks and the gateway must survive across requests.
            self.assertIs(app.state.service, first)
        # BUG-14: shutdown must drop the singleton instead of leaving it dangling.
        self.assertIsNone(app.state.service)
        self.assertIsNone(app.state.gateway)
        self.assertIsNone(app.state.runtime)


class TestRuntimeWithoutLifespan(unittest.TestCase):
    """BUG-14: a runtime created lazily (no ASGI lifespan) must not leak."""

    def test_lazy_runtime_is_closed_when_idle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app = create_app(_cfg(Path(tmp)), client_factory=MockAioTiebaClient)
            # Deliberately NOT entering the lifespan: this is the leak path.
            client = TestClient(app)
            self.assertIsNone(getattr(app.state, "runtime", None))
            res = client.post(
                "/api/v1/collect/forum",
                json={"forum_name": "显卡", "pages": 1, "with_ai": False},
            )
            self.assertEqual(res.status_code, 200)
            # Nothing stays open once the request finished.
            self.assertIsNone(getattr(app.state, "runtime", None))
            self.assertIsNone(getattr(app.state, "gateway", None))
            self.assertIsNone(getattr(app.state, "service", None))


class TestUpstreamErrors(unittest.TestCase):
    """BUG-06: upstream failures are 502s, never an uncaught 500."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_upstream_collection_error_is_runtime_error_subclass(self) -> None:
        from tieba_analytics.collector.gateway import UpstreamCollectionError

        self.assertTrue(issubclass(UpstreamCollectionError, RuntimeError))

    def test_raising_client_yields_502(self) -> None:
        class BoomClient(MockAioTiebaClient):
            async def get_member_users(self, fname: str, pn: int = 1):
                raise RuntimeError("上游风控")

        app = create_app(_cfg(self.tmp), client_factory=BoomClient)
        with TestClient(app) as client:
            res = client.post(
                "/api/v1/collect/forum",
                json={"forum_name": "显卡", "pages": 1, "with_ai": False},
            )
        self.assertEqual(res.status_code, 502)
        self.assertIn("上游采集失败", res.json()["detail"])

    def test_cli_turns_upstream_error_into_click_exception(self) -> None:
        from tieba_analytics.collector.gateway import UpstreamCollectionError
        from tieba_analytics.cli import _run_async

        async def _boom() -> None:
            raise UpstreamCollectionError("上游接口返回错误: 风控")

        @cli_main.command(name="_audit8boom")
        def _cmd() -> None:
            _run_async(_boom)

        try:
            result = CliRunner().invoke(cli_main, ["_audit8boom"])
        finally:
            cli_main.commands.pop("_audit8boom", None)
        self.assertEqual(result.exit_code, 1)
        self.assertIn("上游接口返回错误", result.output)
        self.assertNotIn("Traceback", result.output)


class TestClearRunDropsPartialCache(unittest.TestCase):
    """BUG-12: clearing a checkpoint must also drop the partial member-history cache."""

    def test_partial_cache_entry_is_removed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = AnalyticsDatabase(Path(tmp) / "c.db")
            run_key = "run:member_history:显卡|c8"
            partial_key = "partial:" + run_key
            db.start_run(run_key, "member_history", {"forum": "显卡"})
            db.put_cache(partial_key, "member_history", params={"partial": True})
            self.assertIsNotNone(db.get_cache(partial_key))

            db.clear_run(run_key)

            self.assertIsNone(db.get_cache(partial_key))
            self.assertIsNone(db.get_run(run_key))


class TestSqliteIntegerBounds(unittest.TestCase):
    """BUG-13: out-of-range pagination is a 4xx response, never an OverflowError 500."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.client = TestClient(create_app(_cfg(self.tmp), client_factory=MockAioTiebaClient))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_list_snapshots_offset_overflow_rejected(self) -> None:
        huge = str((1 << 63) + 5)
        res = self.client.get("/api/v1/snapshots", params={"offset": huge})
        self.assertEqual(res.status_code, 422)
        self.assertNotEqual(res.status_code, 500)

    def test_archive_forums_offset_overflow_rejected(self) -> None:
        huge = str(10**20)
        res = self.client.get("/api/v1/archive/forums", params={"offset": huge})
        self.assertEqual(res.status_code, 422)
        self.assertNotEqual(res.status_code, 500)

    def test_page_clamps_offset_to_sqlite_range(self) -> None:
        db = AnalyticsDatabase(self.tmp / "page.db")
        self.assertEqual(db._page(10, 10**20), (10, (1 << 63) - 1))
        self.assertEqual(db._page(10, -5), (10, 0))

    def test_cli_rejects_out_of_range_offset(self) -> None:
        res = CliRunner().invoke(
            cli_main, ["--db", str(self.tmp / "cli.db"), "db", "forums", "--offset", str(10**20)]
        )
        self.assertNotEqual(res.exit_code, 0)
        self.assertIn("Invalid value", res.output)


class TestFamilyPrecheckBeforeNetwork(unittest.TestCase):
    """BUG-15: a body that dedups to one forum is rejected before any upstream crawl."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_duplicate_member_forum_is_400_without_collecting(self) -> None:
        calls: list[str] = []

        class CountingClient(MockAioTiebaClient):
            async def get_member_users(self, fname: str, pn: int = 1):
                calls.append(fname)
                return await super().get_member_users(fname, pn)

        app = create_app(_cfg(self.tmp), client_factory=CountingClient)
        with TestClient(app) as client:
            res = client.post(
                "/api/v1/collect/family",
                json={"center_forum": "显卡", "forums": ["显卡"], "pages": 1},
            )
            self.assertEqual(res.status_code, 400)
            res_blank = client.post(
                "/api/v1/collect/family",
                json={"center_forum": "显卡", "forums": ["   "], "pages": 1},
            )
            self.assertEqual(res_blank.status_code, 400)
        self.assertEqual(calls, [])


class TestActivitySampleCap(unittest.TestCase):
    """BUG-23: the API must accept sample_per_period > 12000 like the CLI does."""

    def test_large_sample_per_period_is_accepted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app = create_app(_cfg(Path(tmp)), client_factory=MockAioTiebaClient)
            with TestClient(app) as client:
                res = client.post(
                    "/api/v1/collect/history/activity",
                    json={
                        "forum_name": "显卡",
                        "start": "2023-01-01",
                        "end": "2023-12-31",
                        "segments": 2,
                        "max_pages": 2,
                        "max_threads": 20,
                        "sample_per_period": 20000,
                    },
                )
            self.assertEqual(res.status_code, 200)

    def test_schema_has_no_12000_ceiling(self) -> None:
        schema = app_module.ActivityHistoryRequest.model_json_schema()
        sample = schema["properties"]["sample_per_period"]
        # No product cap (the old 12000 was removed on purpose) — only the
        # SQLite int64 bound, which every other persisted integer field uses.
        self.assertEqual(sample["maximum"], app_module.MAX_SQLITE_INT)
        self.assertEqual(sample["minimum"], 0)


class TestCsvExportKeepsBom(unittest.TestCase):
    """BUG-24: CSV export streams raw bytes and keeps the UTF-8 BOM."""

    def test_csv_body_starts_with_bom(self) -> None:
        from tests.test_audit5 import _sample
        from tieba_analytics.models import ForumSnapshotMeta

        with tempfile.TemporaryDirectory() as tmp:
            cfg = _cfg(Path(tmp))
            db = AnalyticsDatabase(cfg.db_path)
            meta = ForumSnapshotMeta(
                snapshot_id="snap_bom",
                forum_name="显卡",
                sampling_strategy="member_list",
                level_to_valid=1,
                total_sampled_users=1,
                valid_users=1,
            )
            db.save_forum_snapshot(meta, [_sample(1, {"图拉丁": 6})])
            app = create_app(cfg, client_factory=MockAioTiebaClient)
            with TestClient(app) as client:
                res = client.get("/api/v1/snapshots/snap_bom/export", params={"format": "csv"})
            self.assertEqual(res.status_code, 200)
            self.assertTrue(res.content.startswith(b"\xef\xbb\xbf"))
            self.assertIn("text/csv", res.headers["content-type"])
            self.assertIn(b"canonical_key", res.content)

    def test_missing_snapshot_still_404s_for_csv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app = create_app(_cfg(Path(tmp)), client_factory=MockAioTiebaClient)
            with TestClient(app) as client:
                res = client.get("/api/v1/snapshots/nope/export", params={"format": "csv"})
            self.assertEqual(res.status_code, 404)


class TestCliValidation(unittest.TestCase):
    """BUG-16 / BUG-25 / BUG-26 CLI surface."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self._tmp.name) / "cli.db")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _invoke(self, *args: str):
        return CliRunner().invoke(cli_main, ["--db", self.db, *args])

    def test_non_finite_floats_are_rejected(self) -> None:
        # 第十一轮审计 M-14：--centrifugality-k 加了 0..1000 上界——inf 会被
        # FloatRange 直接拒绝（range 错误消息）；nan 的比较恒为 False 会穿过
        # Range，由 analyze_affinity 的有限值校验拒绝（消息含“有限数值”）。
        res = self._invoke(
            "family", "显卡", "--forums", "图拉丁", "--centrifugality-k", "inf"
        )
        self.assertNotEqual(res.exit_code, 0)
        self.assertIn("not in the range", res.output)
        res = self._invoke(
            "family", "显卡", "--forums", "图拉丁", "--centrifugality-k", "nan"
        )
        self.assertNotEqual(res.exit_code, 0)
        self.assertIn("有限数值", res.output)

        res = self._invoke(
            "activity", "显卡", "--start", "2023-01-01", "--end", "2023-02-01",
            "--activity-window-hours", "nan",
        )
        self.assertNotEqual(res.exit_code, 0)
        self.assertIn("有限数值", res.output)

    def test_blank_positional_arguments_are_rejected(self) -> None:
        for args in (
            ("forum", "   "),
            ("user", "  "),
            ("history", " "),
            ("drilldown", "snap_x", "  "),
        ):
            res = self._invoke(*args)
            self.assertNotEqual(res.exit_code, 0, args)
            self.assertIn("不能为空", res.output)

    def test_history_exposes_follow_forum_pages(self) -> None:
        res = self._invoke("history", "--help")
        self.assertEqual(res.exit_code, 0)
        self.assertIn("--follow-forum-pages", res.output)
        bad = self._invoke("history", "显卡", "--follow-forum-pages", "21")
        self.assertNotEqual(bad.exit_code, 0)

    def test_history_forwards_follow_forum_pages(self) -> None:
        """BUG-25: the option must reach CollectionService.member_history."""
        seen: dict[str, object] = {}
        original = CollectionService.member_history

        async def _spy(service, forum_name, **kwargs):
            seen.update(kwargs)
            raise RuntimeError("stop before any network call")

        CollectionService.member_history = _spy
        try:
            res = CliRunner().invoke(
                cli_main,
                ["--db", self.db, "history", "显卡", "--follow-forum-pages", "9"],
            )
        finally:
            CollectionService.member_history = original
        self.assertNotEqual(res.exit_code, 0)
        self.assertEqual(seen.get("follow_forum_pages"), 9)

    def test_min_count_rejects_negative(self) -> None:
        res = self._invoke("family", "显卡", "--forums", "图拉丁", "--min-count", "-1")
        self.assertNotEqual(res.exit_code, 0)

    def test_serve_loopback_detection(self) -> None:
        from tieba_analytics.cli import _is_loopback

        self.assertTrue(_is_loopback("127.0.0.1"))
        self.assertTrue(_is_loopback("localhost"))
        self.assertTrue(_is_loopback("::1"))
        self.assertFalse(_is_loopback("0.0.0.0"))
        self.assertFalse(_is_loopback("192.168.1.10"))


class TestPragmaWhitelist(unittest.TestCase):
    """BUG-26: PRAGMA database_list must not leak the host path."""

    def test_database_list_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = AnalyticsDatabase(Path(tmp) / "p.db")
            with self.assertRaises(ValueError) as ctx:
                db.run_readonly_query("PRAGMA database_list")
            self.assertIn("PRAGMA", str(ctx.exception))
            self.assertTrue(db.run_readonly_query("PRAGMA table_info(users)"))

    def test_api_returns_400_for_database_list(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app = create_app(_cfg(Path(tmp)), client_factory=MockAioTiebaClient)
            with TestClient(app) as client:
                res = client.post(
                    "/api/v1/maintenance/sql", json={"sql": "PRAGMA database_list"}
                )
            self.assertEqual(res.status_code, 400)


if __name__ == "__main__":
    unittest.main()
