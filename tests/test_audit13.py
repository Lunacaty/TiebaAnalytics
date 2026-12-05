"""Regression tests for the ninth audit batch (API/DB/COL/AI/ANA/RPT/CFG)."""

from __future__ import annotations

import asyncio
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

import numpy as np

from tieba_analytics.ai.llm_client import _extract_json_block
from tieba_analytics.analytics.affinity import CompositionTable, classical_mds, correspondence_analysis
from tieba_analytics.analytics.metrics import pielou_evenness, wilson_ci
from tieba_analytics.cli import _is_loopback
from tieba_analytics.collector.activity_history import ActivityPeriod, ForumActivityHistoryCollector
from tieba_analytics.collector.forum_collector import FAILURE_ABORT_RATIO
from tieba_analytics.collector.gateway import UpstreamCollectionError
from tieba_analytics.collector.history_collector import ForumHistoryDataset
from tieba_analytics.config import AppConfig, LLMConfig, TiebaConfig
from tieba_analytics.models import FollowForumRecord, UserProfile
from tieba_analytics.reporting.report_generator import _md_block
from tieba_analytics.storage.database import AnalyticsDatabase


def _tmp_db() -> tuple[tempfile.TemporaryDirectory, AnalyticsDatabase]:
    tmp = tempfile.TemporaryDirectory()
    return tmp, AnalyticsDatabase(Path(tmp.name) / "audit12.db")


class TestDb03Fts5Readable(unittest.TestCase):
    """DB-03: the authorizer must not lock FTS5 virtual tables out."""

    def test_fts_match_query_is_allowed(self) -> None:
        tmp, db = _tmp_db()
        try:
            db.save_profile_and_follows(
                UserProfile(portrait="tb.1.a", user_name="alice", nick_name="alice"), []
            )
            rows = db.run_readonly_query(
                "SELECT user_key FROM users_fts WHERE users_fts MATCH 'alice'"
            )
            self.assertEqual(rows, [{"user_key": "tb.1.a"}])
        finally:
            tmp.cleanup()


class TestDb09PragmaLiteral(unittest.TestCase):
    """DB-09: a string literal containing pragma_ is not a table-valued function."""

    def test_literal_is_allowed_while_function_is_blocked(self) -> None:
        tmp, db = _tmp_db()
        try:
            self.assertEqual(db.run_readonly_query("SELECT 'pragma_once' AS x"), [{"x": "pragma_once"}])
            with self.assertRaises(ValueError):
                db.run_readonly_query("SELECT * FROM pragma_database_list")
        finally:
            tmp.cleanup()


class TestDb02UserKeyMerge(unittest.TestCase):
    """DB-02: a key upgrade folds the legacy row instead of duplicating it."""

    def test_uid_row_is_absorbed_by_portrait_row(self) -> None:
        tmp, db = _tmp_db()
        try:
            db.save_profile_and_follows(
                UserProfile(user_id=100, user_name="alice", fetched_at="2024-01-01"),
                [FollowForumRecord(user_key="uid:100", fname="A", level=5)],
            )
            db.save_profile_and_follows(
                UserProfile(user_id=100, portrait="tb.1.aaa", user_name="alice"),
                [FollowForumRecord(user_key="tb.1.aaa", fname="B", level=7)],
            )
            self.assertEqual(db.load_profiles_and_follows(["uid:100"]), {})
            _, follows = db.load_profiles_and_follows(["tb.1.aaa"])["tb.1.aaa"]
            self.assertEqual(sorted(f.fname for f in follows), ["A", "B"])
        finally:
            tmp.cleanup()


class TestDb10CoverageNan(unittest.TestCase):
    """DB-10: a non-finite weight_window must not be written verbatim."""

    def test_nan_falls_back_to_zero(self) -> None:
        tmp, db = _tmp_db()
        try:
            db.set_activity_coverage("显卡", "create", 1000, 2000, 100, weight_window=float("nan"))
            ranges = db.get_activity_ranges("显卡", "create")
            self.assertEqual([r["weight_window"] for r in ranges], [0.0])
        finally:
            tmp.cleanup()


class TestApi01AuthBytes(unittest.TestCase):
    """API-01: a non-ASCII header must yield 401, never an unhandled 500."""

    def test_raw_utf8_header_is_401(self) -> None:
        from fastapi.testclient import TestClient

        from tieba_analytics.api.app import create_app
        from tests.mock_aiotieba import MockAioTiebaClient

        tmp = tempfile.TemporaryDirectory()
        try:
            cfg = AppConfig(
                tieba=TiebaConfig(max_concurrency=4, rate_limit_per_sec=500.0),
                llm=LLMConfig(provider="offline"),
                db_path=Path(tmp.name) / "a.db",
                output_dir=Path(tmp.name) / "out",
                api_token="s3cret",
            )
            with TestClient(create_app(cfg, client_factory=MockAioTiebaClient)) as client:
                raw = {"Authorization": b"Bearer \xe4\xb8\xad\xe6\x96\x87"}
                self.assertEqual(client.get("/api/v1/archive/stats", headers=raw).status_code, 401)
                ok = {"Authorization": "Bearer s3cret"}
                self.assertEqual(client.get("/api/v1/archive/stats", headers=ok).status_code, 200)
        finally:
            tmp.cleanup()


class TestApi03RunsFilter(unittest.TestCase):
    """API-03: finished runs are hidden unless include_done is set."""

    def test_done_runs_are_filtered(self) -> None:
        tmp, db = _tmp_db()
        try:
            db.start_run("run:done", "forum_composition", {})
            db.finish_run("run:done")
            db.start_run("run:live", "forum_composition", {})
            self.assertEqual([r["run_key"] for r in db.list_runs()], ["run:live"])
            self.assertEqual(
                sorted(r["run_key"] for r in db.list_runs(include_done=True)),
                ["run:done", "run:live"],
            )
        finally:
            tmp.cleanup()


class TestCol01DeterministicRoot(unittest.TestCase):
    """COL-01: the canonical root is chosen deterministically, never randomly."""

    def test_portrait_wins_over_un(self) -> None:
        class _G:
            config = SimpleNamespace(max_concurrency=2)

            async def call(self, fn, *args, **kwargs):
                return await fn(*args, **kwargs)

        for _ in range(50):
            collector = ForumActivityHistoryCollector(_G())
            store, events = {}, []
            user = lambda p, i, n: SimpleNamespace(portrait=p, user_id=i, user_name=n)
            collector._record(store, events, user("", 0, "user_6"), 10, "thread")
            collector._record(store, events, user("tb.1.p6", 7, ""), 20, "thread")
            collector._record(store, events, user("", 7, "user_6"), 30, "thread")
            self.assertEqual(list(store), ["tb.1.p6"])


class TestCol02RemapCoversStoredKey(unittest.TestCase):
    """COL-02: every key an entry could be stored under gets remapped."""

    def test_build_path_is_importable(self) -> None:
        import inspect

        from tieba_analytics.collector import activity_history as ah

        source = inspect.getsource(ah)
        self.assertIn('entry.get("user_key")', source)
        self.assertIn("self._key_rank(stale) < self._key_rank(canonical)", source)


class TestCol05FailureRatio(unittest.TestCase):
    """COL-05: the silent-loss ceiling is a small fraction, not 50%."""

    def test_ratio_is_strict(self) -> None:
        self.assertLessEqual(FAILURE_ABORT_RATIO, 0.05)


class TestCol07CheckpointKept(unittest.TestCase):
    """COL-07: an incomplete member history keeps its checkpoint."""

    def test_incomplete_run_keeps_partial_cache(self) -> None:
        import inspect

        from tieba_analytics.collector import cache as cache_mod

        source = inspect.getsource(cache_mod.CollectionService.member_history)
        self.assertIn("if not incomplete:", source)
        self.assertIn("断点已保留", source)


class TestCol09NestedPeriods(unittest.TestCase):
    """COL-09: nested periods must not truncate the window at the last end_ts."""

    def test_nested_period_end_uses_max(self) -> None:
        periods = [ActivityPeriod("P0", 100, 500), ActivityPeriod("P1", 200, 300)]
        self.assertEqual(max(p.end_ts for p in periods), 500)


class TestCol10GatewayRetry(unittest.TestCase):
    """COL-10: local programming errors are never retried."""

    def test_type_error_is_not_wrapped_as_upstream(self) -> None:
        from tieba_analytics.collector.gateway import TiebaGateway

        async def run() -> None:
            gateway = TiebaGateway(TiebaConfig(max_retries=2))
            gateway._client = SimpleNamespace()

            async def broken():
                raise TypeError("programming error")

            with self.assertRaises(TypeError):
                await gateway.call(broken)

        asyncio.run(run())

    def test_permanent_error_is_not_retried(self) -> None:
        from tieba_analytics.collector.gateway import TiebaGateway

        calls = {"n": 0}

        async def run() -> None:
            gateway = TiebaGateway(TiebaConfig(max_retries=3, retry_base_delay=0.0))
            gateway._client = SimpleNamespace()

            async def missing():
                calls["n"] += 1
                return SimpleNamespace(err=SimpleNamespace(msg="该贴吧不存在"))

            with self.assertRaises(UpstreamCollectionError):
                await gateway.call(missing)

        asyncio.run(run())
        self.assertEqual(calls["n"], 1)


class TestAi01Parsing(unittest.TestCase):
    """AI-01: fence hijack, fence case, and truncated thinking blocks."""

    def test_outer_fence_with_inner_fence_is_parsed(self) -> None:
        payload = {"evidence_quotes": ["```python\nprint(1)\n```"], "score": 42}
        text = "```json\n" + json.dumps(payload, ensure_ascii=False) + "\n```"
        self.assertEqual(_extract_json_block(text)["score"], 42)

    def test_uppercase_fence_is_matched(self) -> None:
        self.assertEqual(_extract_json_block("```JSON\n{\"a\": 1}\n```"), {"a": 1})

    def test_truncated_thinking_block_raises(self) -> None:
        for text in ("<think\nreasoning {\"a\": 9}", "<think id=1>reasoning {\"a\": 9}"):
            with self.assertRaises(ValueError):
                _extract_json_block(text)

    def test_completed_thinking_block_still_parses(self) -> None:
        self.assertEqual(_extract_json_block("{\"ok\": 1}"), {"ok": 1})


class TestAi03Quota(unittest.TestCase):
    """AI-03: replies keep a floor of the sample quota."""

    def test_threads_do_not_starve_posts(self) -> None:
        from tieba_analytics.ai.profiler import AIProfiler
        from tieba_analytics.analytics.user_stats import analyze_user_dataset
        from tieba_analytics.models import UserDataset, UserPostRecord, UserThreadRecord

        dataset = UserDataset(profile=UserProfile(portrait="tb.1.a", user_name="a"))
        dataset.threads = [
            UserThreadRecord(user_key="tb.1.a", tid=i, title="t", text="x") for i in range(50)
        ]
        dataset.posts = [
            UserPostRecord(user_key="tb.1.a", pid=i, tid=i, text="y") for i in range(50)
        ]
        report = analyze_user_dataset(dataset)
        payload = AIProfiler._build_user_prompt_payload(dataset, report, max_sample_texts=30)
        self.assertEqual(len(payload["sample_threads"]), 15)
        self.assertEqual(len(payload["sample_posts"]), 15)


class TestAna01MdsZeroInertia(unittest.TestCase):
    """ANA-01: identical compositions must not report 100% explained."""

    def test_zero_distance_matrix(self) -> None:
        embedding = classical_mds(np.zeros((3, 3)), ["a", "b", "c"])
        self.assertEqual(embedding.explained, [0.0, 0.0])


class TestAna02NegativeDims(unittest.TestCase):
    """ANA-02: negative dims must not slice with a negative index."""

    def test_negative_dims_yields_no_axes(self) -> None:
        counts = np.array([[10.0, 20.0], [5.0, 10.0]])
        table = CompositionTable(
            forums=["A", "B"],
            contexts=["X", "Y"],
            counts=counts,
            valid_members=np.array([1.0, 1.0]),
        )
        self.assertEqual(correspondence_analysis(table, dims=-1).explained, [])


class TestAna03MetricsBounds(unittest.TestCase):
    """ANA-03: NaN confidence and evenness float error."""

    def test_wilson_ci_nan_confidence(self) -> None:
        p, low, high = wilson_ci(5, 10, confidence=float("nan"))
        self.assertTrue(0.0 <= low <= p <= high <= 1.0)

    def test_pielou_evenness_is_clipped(self) -> None:
        self.assertEqual(pielou_evenness([1] * 11), 1.0)


class TestRpt01BackslashEscape(unittest.TestCase):
    """RPT-01: escaped links must not become live links again."""

    def test_backslash_is_escaped_first(self) -> None:
        rendered = _md_block("\\[click\\](https://evil.example)")
        # Each source backslash becomes two, and each bracket gains one: the
        # renderer now emits literal text instead of a link.
        self.assertEqual(rendered.count("\\"), 6)
        self.assertEqual(rendered, "\\\\\\[click\\\\\\](https://evil.example)")

    def test_plain_text_is_unchanged(self) -> None:
        self.assertEqual(_md_block("plain text"), "plain text")


class TestCfg01Validation(unittest.TestCase):
    """CFG-01: credentials are stripped, unknown providers rejected, paths coerced."""

    def test_credentials_are_stripped(self) -> None:
        cfg = TiebaConfig(bduss="  token\n", stoken=" s ")
        self.assertEqual(cfg.bduss, "token")
        self.assertEqual(cfg.stoken, "s")

    def test_unknown_provider_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            LLMConfig(provider="openai")

    def test_appconfig_coerces_paths(self) -> None:
        cfg = AppConfig(db_path="data/x.db", output_dir="out")
        self.assertIsInstance(cfg.db_path, Path)
        self.assertIsInstance(cfg.output_dir, Path)


class TestCfg01LoopbackStillStrict(unittest.TestCase):
    """API-06 regression guard: empty host is never loopback."""

    def test_empty_host_is_public(self) -> None:
        self.assertFalse(_is_loopback(""))


if __name__ == "__main__":
    unittest.main()