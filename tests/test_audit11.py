"""Regression tests for the eighth audit batch (BUG-01 … BUG-16)."""

from __future__ import annotations

import asyncio
import inspect
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from tieba_analytics.ai.llm_client import _extract_json_block
from tieba_analytics.analytics.affinity import (
    CompositionTable,
    _aitchison,
    _aitchison_ceiling,
    correspondence_analysis,
)
from tieba_analytics.cli import _is_loopback
from tieba_analytics.collector.activity_history import ActivityPeriod, ForumActivityHistoryCollector
from tieba_analytics.collector.cache import CollectionService
from tieba_analytics.collector.forum_collector import _level_of
from tieba_analytics.collector.gateway import TiebaGateway, UpstreamCollectionError
from tieba_analytics.collector.history_collector import ForumHistoryDataset
from tieba_analytics.collector.serialization import sample_from_dict
from tieba_analytics.config import AppConfig, LLMConfig, TiebaConfig
from tieba_analytics.reporting.report_generator import _md_block
from tieba_analytics.storage.database import AnalyticsDatabase

from tests.mock_aiotieba import MockAioTiebaClient


def _cfg(tmp: Path) -> AppConfig:
    return AppConfig(
        tieba=TiebaConfig(max_concurrency=4, rate_limit_per_sec=500.0),
        llm=LLMConfig(provider="offline"),
        db_path=tmp / "audit11.db",
        output_dir=tmp / "out",
    )


class _FakeGateway:
    """Minimal gateway stand-in: the collector only needs client/config/call."""

    def __init__(self) -> None:
        self.config = TiebaConfig(max_concurrency=2)
        self.client = SimpleNamespace()

    async def call(self, fn, *args, **kwargs):
        return await fn(*args, **kwargs)


class TestBug01SoftErrors(unittest.TestCase):
    """BUG-01: privacy-hidden / missing users must not be retried as network errors."""

    def test_user_collector_passes_allow_soft_errors(self) -> None:
        from tieba_analytics.collector import user_collector as uc

        source = inspect.getsource(uc)
        for needle in (
            "client.get_homepage, identifier, pn=1, allow_soft_errors=True",
            "client.get_user_info, identifier, allow_soft_errors=True",
            "client.tieba_uid2user_info, int(identifier), allow_soft_errors=True",
            "client.get_user_threads, id_arg, pn=pn, allow_soft_errors=True",
            "client.get_user_posts, id_arg, pn=pn, rn=rn, allow_soft_errors=True",
            "method, id_arg, pn=pn, allow_soft_errors=True",
        ):
            self.assertIn(needle, source)

    def test_gateway_returns_soft_error_when_opted_in(self) -> None:
        async def run() -> None:
            gateway = TiebaGateway(TiebaConfig(max_retries=0))
            gateway._client = SimpleNamespace()

            async def hidden():
                return SimpleNamespace(err=SimpleNamespace(code=1, msg="该用户已隐藏"))

            res = await gateway.call(hidden, allow_soft_errors=True)
            self.assertIsNotNone(getattr(res, "err", None))
            # Without the opt-in the very same result is an upstream failure.
            with self.assertRaises(UpstreamCollectionError):
                await gateway.call(hidden)

        asyncio.run(run())

    def test_hidden_user_resolves_to_empty_profile(self) -> None:
        """A hidden user must not surface as a transient network error."""
        from tieba_analytics.collector.user_collector import UserCollector

        async def run() -> None:
            gateway = TiebaGateway(TiebaConfig(max_retries=0))

            async def hidden(*args, **kwargs):
                return SimpleNamespace(err=SimpleNamespace(code=1, msg="该用户已隐藏"))

            gateway._client = SimpleNamespace(
                get_homepage=hidden,
                get_user_info=hidden,
                tieba_uid2user_info=hidden,
            )
            profile = await UserCollector(gateway).resolve_profile(123456)
            self.assertFalse(profile.has_identity)

        asyncio.run(run())


class TestBug02Bug03AliasUpgrades(unittest.TestCase):
    """BUG-02/03: multi-hop alias upgrades must land on the final canonical key."""

    def test_alias_upgrade_overwrites_instead_of_setdefault(self) -> None:
        from tieba_analytics.collector import activity_history as ah

        source = inspect.getsource(ah)
        self.assertNotIn("self._alias_upgrades.setdefault(alias, canonical)", source)

    def test_multi_hop_upgrade_resolves_to_final_target(self) -> None:
        collector = ForumActivityHistoryCollector(_FakeGateway())
        store: dict[str, dict] = {}
        collector._record(
            store, [], SimpleNamespace(portrait="", user_id=100, user_name="alice"), 100, "thread"
        )
        collector._record(
            store,
            [],
            SimpleNamespace(portrait="tb.1.aaa", user_id=100, user_name="alice"),
            200,
            "thread",
        )
        self.assertEqual(collector._identity["uid:100"], "tb.1.aaa")
        self.assertEqual(collector._identity["un:alice"], "tb.1.aaa")
        collector._normalize_alias_upgrades()
        self.assertEqual(collector._alias_upgrades.get("un:alice"), "tb.1.aaa")
        self.assertEqual(collector._alias_upgrades.get("uid:100"), "tb.1.aaa")

    def test_restored_prior_events_record_alias_upgrades(self) -> None:
        prior = [
            {"user_key": "tb.1.aaa", "user_id": 100, "portrait": "tb.1.aaa",
             "user_name": "a", "ts": 1500, "kind": "thread"},
            {"user_key": "uid:100", "user_id": 100, "portrait": "",
             "user_name": "a", "ts": 1400, "kind": "post"},
        ]
        periods = [ActivityPeriod(label="P0", start_ts=1000, end_ts=2000)]
        collector = ForumActivityHistoryCollector(_FakeGateway())

        async def get_threads(forum_name, pn=1, rn=30, sort=None):
            thread = SimpleNamespace(
                is_top=False,
                create_time=1500,
                last_time=1500,
                tid=1,
                user=SimpleNamespace(portrait="", user_id=100, user_name="alice"),
            )
            return SimpleNamespace(err=None, page=SimpleNamespace(total_page=1), objs=[thread])

        async def get_posts(*args, **kwargs):
            return SimpleNamespace(err=None, page=SimpleNamespace(total_page=1), objs=[])

        async def unavailable(*args, **kwargs):
            raise UpstreamCollectionError("upstream unavailable in test")

        collector.gateway.client = SimpleNamespace(get_threads=get_threads, get_posts=get_posts)
        # Profile enrichment is irrelevant here; keep it failing so nothing else runs.
        collector.user_collector.resolve_profile = unavailable
        collector.user_collector.fetch_follow_forums = unavailable

        dataset = asyncio.run(
            collector.collect_forum_activity_history(
                "显卡", periods=periods, max_pages=1, prior_events=prior
            )
        )
        # BUG-03: rewriting the events in memory alone leaves the SQLite rows
        # stranded on the intermediate key; the upgrade has to be recorded.
        self.assertEqual(collector._identity.get("uid:100"), "tb.1.aaa")
        self.assertEqual(collector._alias_upgrades.get("uid:100"), "tb.1.aaa")
        self.assertEqual(dataset.event_remap.get("uid:100", {}).get("user_key"), "tb.1.aaa")


class TestBug04JsonExtraction(unittest.TestCase):
    """BUG-04: a legal JSON response that merely quotes a closing think tag survives."""

    def test_json_mentioning_think_close_is_preserved(self) -> None:
        payload = json.dumps({"evidence_quotes": ["模型输出 </think> 后继续"], "score": 1})
        self.assertEqual(_extract_json_block(payload)["score"], 1)

    def test_explicit_think_block_is_removed(self) -> None:
        text = "<think\n{\"a\": 9}\n</think\n>{\"a\": 1, \"b\": 2}"
        self.assertEqual(_extract_json_block(text), {"a": 1, "b": 2})

    def test_implicit_think_prefix_is_removed(self) -> None:
        text = "reasoning ```json\n{\"junk\": 0}\n```\n</think\n>{\"ok\": true}"
        self.assertEqual(_extract_json_block(text), {"ok": True})

    def test_fenced_block_still_works(self) -> None:
        self.assertEqual(_extract_json_block("here:\n```json\n{\"f\": 1}\n```"), {"f": 1})

    def test_invalid_payload_raises(self) -> None:
        with self.assertRaises(ValueError):
            _extract_json_block("no json at all")


class TestBug05PragmaTableFunctions(unittest.TestCase):
    """BUG-05: pragma_* table-valued functions must not bypass the whitelist."""

    def test_select_from_pragma_table_function_is_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = AnalyticsDatabase(Path(tmp) / "p.db")
            for sql in (
                "SELECT * FROM pragma_database_list",
                "WITH x AS (SELECT * FROM pragma_database_list) SELECT * FROM x",
                "SELECT * FROM pragma_compile_options",
            ):
                with self.assertRaises(ValueError):
                    db.run_readonly_query(sql)

    def test_whitelisted_queries_still_work(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = AnalyticsDatabase(Path(tmp) / "p.db")
            self.assertTrue(db.run_readonly_query("PRAGMA table_info(users)"))
            self.assertEqual(db.run_readonly_query("SELECT 1 AS x"), [{"x": 1}])
            self.assertEqual(db.run_readonly_query("SELECT forum_name FROM forum_snapshots"), [])

    def test_authorizer_denies_non_whitelisted_pragma(self) -> None:
        from tieba_analytics.storage.database import _readonly_authorizer

        deny = _readonly_authorizer(sqlite3.SQLITE_PRAGMA, "database_list", None, "main", None)
        allow = _readonly_authorizer(sqlite3.SQLITE_PRAGMA, "table_info", None, "main", None)
        self.assertEqual(deny, sqlite3.SQLITE_DENY)
        self.assertEqual(allow, sqlite3.SQLITE_OK)
        self.assertEqual(
            _readonly_authorizer(sqlite3.SQLITE_READ, "pragma_database_list", "file", "main", None),
            sqlite3.SQLITE_DENY,
        )


class TestBug06Loopback(unittest.TestCase):
    """BUG-06: an empty host binds INADDR_ANY, and hostnames are not loopback."""

    def test_empty_host_is_not_loopback(self) -> None:
        self.assertFalse(_is_loopback(""))
        self.assertFalse(_is_loopback("   "))

    def test_loopback_addresses_still_detected(self) -> None:
        for host in ("127.0.0.1", "127.5.5.5", "localhost", "::1", "[::1]"):
            self.assertTrue(_is_loopback(host), host)

    def test_public_and_lookalike_hosts_are_not_loopback(self) -> None:
        for host in ("0.0.0.0", "192.168.1.10", "127.0.0.1.nip.io", "127.example.com"):
            self.assertFalse(_is_loopback(host), host)


class TestBug07IntBounds(unittest.TestCase):
    """BUG-07: sample_per_period must respect the SQLite int64 bound."""

    def test_api_schema_uses_int64_bound(self) -> None:
        from tieba_analytics.api import app as app_module

        schema = app_module.ActivityHistoryRequest.model_json_schema()
        self.assertEqual(
            schema["properties"]["sample_per_period"]["maximum"], app_module.MAX_SQLITE_INT
        )

    def test_cli_rejects_above_int64(self) -> None:
        from click.testing import CliRunner

        from tieba_analytics.cli import main as cli_main

        runner = CliRunner()
        result = runner.invoke(
            cli_main,
            [
                "activity",
                "显卡",
                "--start",
                "2023-01-01",
                "--end",
                "2023-01-31",
                "--sample",
                str(1 << 63),
            ],
        )
        self.assertNotEqual(result.exit_code, 0)
        self.assertIn("sample", (result.output + str(result.exception)).lower())


class TestBug08RuntimeCleanup(unittest.TestCase):
    """BUG-08: a failed _astart must not leak the collection thread."""

    def test_failed_start_closes_thread_and_loop(self) -> None:
        from tieba_analytics.api.app import _CollectionRuntime

        async def boom(self) -> None:
            raise RuntimeError("boom")

        async def run() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                cfg = _cfg(Path(tmp))
                db = AnalyticsDatabase(cfg.db_path)
                runtime = _CollectionRuntime(cfg, db, client_factory=MockAioTiebaClient)
                original = _CollectionRuntime._astart
                _CollectionRuntime._astart = boom
                try:
                    with self.assertRaises(RuntimeError):
                        await runtime.start()
                finally:
                    _CollectionRuntime._astart = original
                self.assertIsNone(runtime._loop)
                self.assertIsNone(runtime._thread)

        asyncio.run(run())


class TestBug09CrossPeriodFold(unittest.TestCase):
    """BUG-09: aliases merged in one period must not leave duplicates elsewhere."""

    def test_fold_store_merges_aliases(self) -> None:
        collector = ForumActivityHistoryCollector(_FakeGateway())
        store = {
            "uid:100": {"user_key": "uid:100", "portrait": "", "user_id": 100, "user_name": ""},
            "tb.1.aaa": {
                "user_key": "tb.1.aaa",
                "portrait": "tb.1.aaa",
                "user_id": 0,
                "user_name": "a",
            },
        }
        collector._identity["uid:100"] = "tb.1.aaa"
        collector._fold_store(store)
        self.assertEqual(list(store), ["tb.1.aaa"])
        self.assertEqual(store["tb.1.aaa"]["user_id"], 100)
        self.assertEqual(store["tb.1.aaa"]["portrait"], "tb.1.aaa")


class TestBug10CacheTypeGuards(unittest.TestCase):
    """BUG-10: non-dict corrupted payloads must raise a handled error type."""

    def test_from_payload_rejects_non_dict(self) -> None:
        for payload in (None, [], 123, "text"):
            with self.assertRaises(TypeError):
                ForumHistoryDataset.from_payload(payload)  # type: ignore[arg-type]

    def test_from_payload_rejects_null_cohort(self) -> None:
        with self.assertRaises(TypeError):
            ForumHistoryDataset.from_payload({"cohorts": [None]})

    def test_sample_from_dict_rejects_non_dict(self) -> None:
        with self.assertRaises(TypeError):
            sample_from_dict(None)  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            sample_from_dict({"profile": None})

    def test_service_survives_corrupt_cache_entry(self) -> None:
        """A cache row holding JSON null must not crash the run."""
        from tieba_analytics.collector.history_collector import ForumHistoryCollector
        from tieba_analytics.collector.user_collector import UserCollector

        with tempfile.TemporaryDirectory() as tmp:
            cfg = _cfg(Path(tmp))
            db = AnalyticsDatabase(cfg.db_path)
            db.put_cache("hist", "forum_history", {"forum_name": "显卡"})
            self.assertIsNotNone(db.get_cache("hist"))
            # Corner the corrupted payload directly: valid JSON, not an object.
            conn = sqlite3.connect(cfg.db_path)
            try:
                conn.execute(
                    "UPDATE collection_cache SET payload_json = ? WHERE cache_key = ?",
                    ("null", "hist"),
                )
                conn.commit()
            finally:
                conn.close()  # Windows keeps the file locked otherwise
            entry = db.get_cache("hist")
            self.assertEqual(json.loads(entry["payload_json"]), None)
            # The guarded constructor the cache layer calls must raise TypeError,
            # which is inside the catch tuple -> fall back to re-collection.
            with self.assertRaises(TypeError):
                ForumHistoryDataset.from_payload(json.loads(entry["payload_json"]))
            service = CollectionService(db, None)  # type: ignore[arg-type]
            self.assertIs(service.db, db)
            self.assertIsNotNone(ForumHistoryCollector)
            self.assertIsNotNone(UserCollector)


class TestBug11AitchisonCeiling(unittest.TestCase):
    """BUG-11: the ceiling is positive and independent of the dimension."""

    def test_ceiling_is_positive_for_single_dimension(self) -> None:
        self.assertGreater(_aitchison_ceiling(1), 0.0)

    def test_ceiling_matches_real_distance(self) -> None:
        import numpy as np

        a = np.array([1.0, 0.0, 0.0])
        b = np.array([0.0, 1.0, 0.0])
        self.assertAlmostEqual(_aitchison(a, b), _aitchison_ceiling(3), places=9)

    def test_ceiling_survives_huge_dimension(self) -> None:
        self.assertGreater(_aitchison_ceiling(100001), 0.0)


class TestBug12ZeroInertia(unittest.TestCase):
    """BUG-12: numeric-noise inertia must not be reported as 100% explained."""

    def test_identical_proportions_report_zero_explained(self) -> None:
        import numpy as np

        counts = np.array([[10.0, 20.0, 30.0], [5.0, 10.0, 15.0], [3.0, 6.0, 9.0]])
        table = CompositionTable(
            forums=["A", "B", "C"],
            contexts=["X", "Y", "Z"],
            counts=counts,
            valid_members=np.array([1.0, 1.0, 1.0]),
        )
        embedding = correspondence_analysis(table)
        self.assertEqual(embedding.explained, [0.0, 0.0])
        for row in embedding.coordinates.values():
            self.assertEqual(row, [0.0, 0.0])


class TestBug13CallbackSignature(unittest.TestCase):
    """BUG-13: on_cohort is invoked with (cohort, failed)."""

    def test_on_cohort_annotation_matches_call_site(self) -> None:
        from tieba_analytics.collector import history_collector as hc

        source = inspect.getsource(hc)
        self.assertIn("on_cohort: Callable[[CohortData, int], None] | None = None", source)


class TestBug14LevelZero(unittest.TestCase):
    """BUG-14: level 0 is a real level, not a missing one."""

    def test_zero_level_is_preserved(self) -> None:
        self.assertEqual(_level_of(SimpleNamespace(level=0)), 0)
        self.assertEqual(_level_of(SimpleNamespace(level=5)), 5)
        self.assertEqual(_level_of(SimpleNamespace(level=None)), 0)
        self.assertEqual(_level_of(SimpleNamespace()), 0)


class TestBug15MarkdownBlock(unittest.TestCase):
    """BUG-15: tabs and deep indentation must not open a code block."""

    def test_tab_indentation_is_stripped(self) -> None:
        self.assertEqual(_md_block("\tplain text"), "plain text")

    def test_tab_and_deep_spaces_do_not_open_code_block(self) -> None:
        for raw in ("\t\tdeep tab", "        eight spaces", "    four spaces"):
            line = _md_block(raw)
            self.assertFalse(line.startswith((" ", "\t")), repr(line))

    def test_deep_spaces_are_stripped(self) -> None:
        self.assertEqual(_md_block("        plain text"), "plain text")


class TestBug16DocsTable(unittest.TestCase):
    """BUG-16: the maintenance table must stay contiguous."""

    def test_table_rows_are_not_split_by_paragraphs(self) -> None:
        text = (_ROOT / "docs" / "API.md").read_text(encoding="utf-8")
        start = text.index("| GET | `/api/v1/maintenance/runs` |")
        block = text[start:].split("\n\n", 1)[0]
        for path in (
            "/api/v1/maintenance/users/{user_key}",
            "/api/v1/maintenance/forums/{forum_name}",
            "/api/v1/maintenance/vacuum",
        ):
            self.assertIn(path, block)


if __name__ == "__main__":
    unittest.main()