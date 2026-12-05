"""Regression tests for the tenth audit batch (39 items, H-01..L-12)."""

from __future__ import annotations

import asyncio
import json
import math
import sqlite3
import tempfile
import unittest
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from tieba_analytics.analytics.affinity import CompositionTable, centrifugality
from tieba_analytics.analytics.forum_stats import analyze_forum_snapshot, compare_forum_snapshots
from tieba_analytics.analytics.metrics import gini_coefficient, herfindahl_index, shannon_entropy
from tieba_analytics.analytics.user_stats import analyze_user_dataset
from tieba_analytics.collector.activity_history import ActivityPeriod, ForumActivityHistoryCollector
from tieba_analytics.collector.cache import CollectionService
from tieba_analytics.collector.gateway import TiebaGateway, UpstreamCollectionError, _PermanentUpstreamError
from tieba_analytics.collector.history_collector import ForumHistoryCollector
from tieba_analytics.collector.user_collector import UserCollector
from tieba_analytics.ai.llm_client import _extract_json_block
from tieba_analytics.ai.profiler import _validate_forum_result
from tieba_analytics.config import AppConfig, LLMConfig, TiebaConfig
from tieba_analytics.models import (
    FollowForumRecord,
    ForumMemberSample,
    ForumSnapshotMeta,
    UserDataset,
    UserProfile,
    UserThreadRecord,
)
from tieba_analytics.reporting.report_generator import _md_block, generate_forum_html_report
from tieba_analytics.storage.database import AnalyticsDatabase


def _tmp_db() -> tuple[tempfile.TemporaryDirectory, AnalyticsDatabase]:
    tmp = tempfile.TemporaryDirectory()
    return tmp, AnalyticsDatabase(Path(tmp.name) / "audit14.db")


def _profile(uid: int = 1) -> UserProfile:
    return UserProfile(user_id=uid, portrait="tb.1.u", user_name="u", nick_name="u")


def _sample(uid: int, follows: dict | None = None) -> ForumMemberSample:
    profile = UserProfile(portrait="tb.1.m", user_name="m", nick_name="m")
    records = [
        FollowForumRecord(user_key=profile.canonical_key, fname=name, level=lvl, exp=lvl * 10)
        for name, lvl in (follows or {}).items()
    ]
    return ForumMemberSample(profile=profile, target_forum_level=6, followed_forums=records)


class TestH01FtsGhostRows(unittest.TestCase):
    """H-01: repeated save_user_dataset must not leave ghost FTS rows."""

    def test_repeated_save_keeps_single_fts_row(self) -> None:
        tmp, db = _tmp_db()
        try:
            ds1 = UserDataset(profile=_profile(), threads=[UserThreadRecord(user_key="tb.1.u1", tid=1, title="旧标题", text="旧正文")])
            ds2 = UserDataset(profile=_profile(), threads=[UserThreadRecord(user_key="tb.1.u1", tid=1, title="新标题", text="新正文")])
            db.save_user_dataset(ds1)
            db.save_user_dataset(ds2)
            rows = db.run_readonly_query("SELECT rowid, title, text FROM user_threads_fts")
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["text"], "新正文")
            self.assertEqual(db.count_content("threads", "新正文"), 1)
            self.assertEqual(db.count_content("threads", "旧正文"), 0)
        finally:
            tmp.cleanup()


class TestH02AbsorbLegacyFts(unittest.TestCase):
    """H-02/M-02: key upgrade clears stale FTS rows and migrates ai_analyses."""

    def test_upgrade_clears_stale_fts_and_migrates_ai_rows(self) -> None:
        tmp, db = _tmp_db()
        try:
            db.save_profile_and_follows(
                UserProfile(user_id=100, user_name="alice", fetched_at="2024-01-01"), []
            )
            db.save_user_dataset(
                UserDataset(profile=UserProfile(user_id=100, user_name="alice"), threads=[UserThreadRecord(user_key="uid:100", tid=1, title="hello")])
            )
            raw = sqlite3.connect(db.db_path)
            try:
                raw.execute(
                    "INSERT INTO ai_analyses (target_type, target_key, model_name, result_json, created_at) VALUES ('user', 'uid:100', 'm', '{}', 't')"
                )
                raw.commit()
            finally:
                raw.close()
            db.upsert_user(UserProfile(user_id=100, portrait="tb.1.aaa", user_name="alice"))
            users = db.run_readonly_query("SELECT user_key FROM users_fts")
            self.assertEqual([r["user_key"] for r in users], ["tb.1.aaa"])
            threads = db.run_readonly_query("SELECT user_key, tid FROM user_threads_fts")
            self.assertEqual(threads, [{"user_key": "tb.1.aaa", "tid": 1}])
            raw = sqlite3.connect(db.db_path)
            try:
                keys = raw.execute("SELECT target_key FROM ai_analyses").fetchall()
            finally:
                raw.close()
            self.assertEqual(keys, [("tb.1.aaa",)])
        finally:
            tmp.cleanup()


class TestH03ReadonlyFtsTables(unittest.TestCase):
    """H-03: read-only SQL reaches every FTS5 virtual table."""

    def test_thread_and_post_fts_readable(self) -> None:
        tmp, db = _tmp_db()
        try:
            db.save_user_dataset(
                UserDataset(profile=UserProfile(user_id=2, portrait="tb.1.u2", user_name="u2"), threads=[UserThreadRecord(user_key="tb.1.u2", tid=5, title="t")])
            )
            rows = db.run_readonly_query("SELECT rowid FROM user_threads_fts LIMIT 1")
            self.assertEqual(len(rows), 1)
            db.run_readonly_query("SELECT rowid FROM user_posts_fts LIMIT 0")
        finally:
            tmp.cleanup()


class TestH04CoverageRangesMigration(unittest.TestCase):
    """H-04: legacy activity_coverage_ranges gains the new columns on open."""

    def test_old_ranges_table_gets_new_columns(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        db_path = Path(tmp.name) / "old.db"
        raw = sqlite3.connect(db_path)
        raw.execute(
            "CREATE TABLE activity_coverage_ranges ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, forum_name TEXT NOT NULL, sort TEXT NOT NULL, "
            "start_ts INTEGER NOT NULL, end_ts INTEGER NOT NULL, fetched_at TEXT NOT NULL)"
        )
        raw.commit()
        raw.close()
        try:
            db = AnalyticsDatabase(db_path)
            db.set_activity_coverage("foo", "reply", 0, 10, max_users=5, weight_window=2.0)
            raw = sqlite3.connect(db.db_path)
            try:
                cols = {r[1] for r in raw.execute("PRAGMA table_info(activity_coverage_ranges)")}
            finally:
                raw.close()
            self.assertIn("weight_window", cols)
        finally:
            tmp.cleanup()


class TestM01MergeKeepsFetchedFlag(unittest.TestCase):
    """M-01: a profile that already fetched follows is not re-hidden on upgrade."""

    @staticmethod
    def _row() -> dict:
        return {
            "portrait": "", "user_name": "", "nick_name": "", "ip_location": "", "sign": "",
            "user_id": 0, "tieba_uid": 0, "gender": "unknown", "age": 0.0,
            "post_num": 0, "thread_num": 0, "fan_num": 0, "follow_num": 0, "forum_num": 0,
            "is_vip": 0, "follow_forums_hidden": 1, "fetched_at": "2024-01-01",
        }

    def test_fetched_profile_not_rehidden(self) -> None:
        p = UserProfile(user_id=5, user_name="bob")
        p.follow_forums_fetched = True
        merged = AnalyticsDatabase._merge_user_fields(p, self._row())
        self.assertFalse(merged.follow_forums_hidden)

    def test_unfetched_profile_stays_hidden(self) -> None:
        p = UserProfile(user_id=5, user_name="bob")
        merged = AnalyticsDatabase._merge_user_fields(p, self._row())
        self.assertTrue(merged.follow_forums_hidden)


class TestM03StartRunClearsPartialCache(unittest.TestCase):
    """M-03: restarting a non-running run drops the stale partial cache."""

    def test_restart_drops_stale_partial(self) -> None:
        tmp, db = _tmp_db()
        try:
            db.start_run("r1", "member_history", {})
            db.put_cache("partial:r1", "member_history_partial", {"run": "r1"}, payload=json.dumps({"cohorts": []}))
            db.finish_run("r1")
            db.start_run("r1", "member_history", {})
            self.assertIsNone(db.get_cache("partial:r1"))
        finally:
            tmp.cleanup()


class TestM04EnvOverflowFallsBack(unittest.TestCase):
    """M-04: out-of-range LLM_TIMEOUT/LLM_TEMPERATURE fall back to defaults."""

    def test_timeout_zero_falls_back_to_60(self) -> None:
        env = {"LLM_TIMEOUT": "0", "LLM_TEMPERATURE": "-1", "LLM_PROVIDER": "openai_compatible"}
        with patch.dict("os.environ", env):
            cfg = AppConfig.from_env("/nonexistent/.env")
        self.assertEqual(cfg.llm.timeout, 60.0)
        self.assertEqual(cfg.llm.temperature, 0.2)


class TestL01CacheEntryNormalization(unittest.TestCase):
    """L-01: list_cache_entries / snapshot filters tolerate None and bad input."""

    def test_limit_and_none_kind(self) -> None:
        tmp, db = _tmp_db()
        try:
            db.put_cache("k1", "user", {}, payload={"a": 1})
            db.put_cache("k2", "forum", {}, payload={"b": 2})
            rows = db.list_cache_entries(kind=None, limit="abc")
            self.assertEqual(len(rows), 2)
            self.assertEqual(db.search_snapshots(forum=None, strategy=None), [])
            self.assertEqual(db.count_snapshots(forum=None, strategy=None), 0)
        finally:
            tmp.cleanup()


class TestL02SecretsNotInRepr(unittest.TestCase):
    """L-02: credentials stay out of repr; blank proxy normalizes to None."""

    def test_repr_redacted_and_proxy_blank(self) -> None:
        tc = TiebaConfig(bduss="SECRET-BDUSS", stoken="SECRET-STOKEN", proxy="   ")
        self.assertNotIn("SECRET", repr(tc))
        self.assertIsNone(tc.proxy)
        self.assertNotIn("KEY", repr(LLMConfig(api_key="KEY")))
        self.assertNotIn("TOKEN", repr(AppConfig(api_token="TOKEN")))


@dataclass
class _FakePage:
    total_page: int = 1
    has_more: bool = False


@dataclass
class _FakeMember:
    portrait: str
    user_name: str
    level: int = 6


@dataclass
class _FakeMemberUsers:
    objs: list
    page: _FakePage = field(default_factory=_FakePage)


class _HistClient:
    """15 members across 3 pages, all resolving cleanly."""

    def __init__(self, total_pages: int = 3, per_page: int = 5) -> None:
        self.total_pages = total_pages
        self.per_page = per_page

    async def __aenter__(self) -> "_HistClient":
        return self

    async def __aexit__(self, *args) -> None:
        return None

    async def get_member_users(self, fname: str, pn: int = 1) -> _FakeMemberUsers:
        start = (pn - 1) * self.per_page
        end = min(start + self.per_page, self.total_pages * self.per_page)
        objs = [_FakeMember(portrait="tb.1.hist" + str(i).zfill(3), user_name="hist" + str(i)) for i in range(start, end)]
        return _FakeMemberUsers(objs=objs, page=_FakePage(total_page=self.total_pages, has_more=pn < self.total_pages))

    async def get_homepage(self, id_, pn: int = 1) -> SimpleNamespace:
        portrait = str(id_)
        idx = int(portrait.rsplit("hist", 1)[-1]) if "hist" in portrait else 0
        return SimpleNamespace(user=SimpleNamespace(user_id=70000 + idx, portrait=portrait, user_name="h", gender="male", age=3.0, ip="上海", sign="", post_num=10, thread_num=2, fan_num=5, follow_num=8, forum_num=5, is_vip=False))

    async def get_follow_forums(self, id_, pn: int = 1, rn: int = 50) -> SimpleNamespace:
        return SimpleNamespace(objs=[], has_more=False, err=None)



class TestH05FailedCohortRetry(unittest.TestCase):
    """H-05: resume re-runs failed cohorts in place; done batches stay shared."""

    def _run(self):
        async def _inner():
            async with TiebaGateway(TiebaConfig(rate_limit_per_sec=100.0), client_factory=_HistClient) as gw:
                col = ForumHistoryCollector(gw)
                d1 = await col.collect_forum_history("hist", cohorts=3, sample_per_cohort=5, max_pages=10, follow_forum_pages=1)
                d2 = await col.collect_forum_history(
                    "hist", cohorts=3, sample_per_cohort=5, max_pages=10, follow_forum_pages=1,
                    resume_from=3, existing_cohorts=d1.cohorts, retry_cohorts={1},
                )
                return d1, d2
        return asyncio.run(_inner())

    def test_retry_replaces_failed_cohort_in_place(self) -> None:
        d1, d2 = self._run()
        self.assertEqual(len(d2.cohorts), 3)
        self.assertIs(d2.cohorts[0], d1.cohorts[0])
        self.assertIs(d2.cohorts[2], d1.cohorts[2])
        self.assertIsNot(d2.cohorts[1], d1.cohorts[1])
        self.assertEqual(d2.cohorts[1].sampled, 5)

    def test_without_retry_all_batches_are_skipped(self) -> None:
        async def _inner():
            async with TiebaGateway(TiebaConfig(rate_limit_per_sec=100.0), client_factory=_HistClient) as gw:
                col = ForumHistoryCollector(gw)
                d1 = await col.collect_forum_history("hist", cohorts=3, sample_per_cohort=5, max_pages=10, follow_forum_pages=1)
                d2 = await col.collect_forum_history(
                    "hist", cohorts=3, sample_per_cohort=5, max_pages=10, follow_forum_pages=1,
                    resume_from=3, existing_cohorts=d1.cohorts,
                )
                return d1, d2
        d1, d2 = asyncio.run(_inner())
        self.assertEqual([d2.cohorts[i] is d1.cohorts[i] for i in range(3)], [True, True, True])


class _SoftErrPageClient:
    """Page 1 succeeds; page 2 returns a privacy soft error."""

    async def __aenter__(self) -> "_SoftErrPageClient":
        return self

    async def __aexit__(self, *args) -> None:
        return None

    async def get_user_threads(self, id_, pn: int = 1):
        if pn == 1:
            return SimpleNamespace(objs=[SimpleNamespace(tid=1)], err=None)
        return SimpleNamespace(objs=[], err=RuntimeError("该内容已被隐私保护"))

    async def get_follow_forums(self, id_, pn: int = 1, rn: int = 50):
        if pn == 1:
            return SimpleNamespace(objs=[SimpleNamespace(fname="A", fid=1, level=3, exp=10)], has_more=True, err=None)
        return SimpleNamespace(objs=[], has_more=False, err=RuntimeError("用户隐私设置隐藏"))

    async def get_user_posts(self, id_, pn: int = 1, rn: int = 30):
        return SimpleNamespace(objs=[], err=None)


class TestH07SoftErrorTruncation(unittest.TestCase):
    """H-07: a soft error on pn>=2 aborts instead of returning truncated data."""

    def test_threads_page2_soft_error_raises(self) -> None:
        async def _inner():
            async with TiebaGateway(TiebaConfig(rate_limit_per_sec=100.0), client_factory=_SoftErrPageClient) as gw:
                return await UserCollector(gw).fetch_user_threads("tb.1.x", "tb.1.x", max_pages=3)
        with self.assertRaises(RuntimeError):
            asyncio.run(_inner())

    def test_follow_forums_page2_soft_error_raises(self) -> None:
        async def _inner():
            async with TiebaGateway(TiebaConfig(rate_limit_per_sec=100.0), client_factory=_SoftErrPageClient) as gw:
                return await UserCollector(gw).fetch_follow_forums("tb.1.x", "tb.1.x", max_pages=3)
        with self.assertRaises(RuntimeError):
            asyncio.run(_inner())


class TestM08PrivacyKeyword(unittest.TestCase):
    """M-08: the Chinese privacy hint passes through as a soft error."""

    def test_gateway_passes_privacy_soft_error(self) -> None:
        async def _inner():
            async with TiebaGateway(TiebaConfig(rate_limit_per_sec=100.0), client_factory=_SoftErrPageClient) as gw:
                return await gw.call(gw.client.get_follow_forums, "tb.1.x", pn=2, allow_soft_errors=True)
        res = asyncio.run(_inner())
        self.assertIsNotNone(getattr(res, "err", None))

    def test_follow_forums_privacy_marks_hidden(self) -> None:
        class _PrivacyP1Client(_SoftErrPageClient):
            async def get_follow_forums(self, id_, pn: int = 1, rn: int = 50):
                return SimpleNamespace(objs=[], err=RuntimeError("已开启隐私保护"))

        async def _inner():
            async with TiebaGateway(TiebaConfig(rate_limit_per_sec=100.0), client_factory=_PrivacyP1Client) as gw:
                return await UserCollector(gw).fetch_follow_forums("tb.1.x", "tb.1.x", max_pages=2)
        records, hidden = asyncio.run(_inner())
        self.assertTrue(hidden)


class TestL03PermanentErrorMarksFailed(unittest.TestCase):
    """L-03: _PermanentUpstreamError lands as failed, not a stale running run."""

    def test_mark_interrupted_failed(self) -> None:
        tmp, db = _tmp_db()
        try:
            svc = CollectionService(db, None)  # type: ignore[arg-type]
            db.start_run("rk", "member_history", {})
            svc._mark_interrupted("rk", _PermanentUpstreamError("吧不存在"))
            self.assertEqual(db.get_run("rk")["status"], "failed")
        finally:
            tmp.cleanup()


class TestM06FloorOneNotDuplicated(unittest.TestCase):
    """M-06: floor 1 (the OP) is not re-recorded as a post event."""

    def test_floor_one_skipped(self) -> None:
        now = 1700000000
        op = SimpleNamespace(floor=1, create_time=now, user=SimpleNamespace(portrait="tb.1.op", user_id=1, user_name="op"), comments=[])
        r2 = SimpleNamespace(floor=2, create_time=now, user=SimpleNamespace(portrait="tb.1.r2", user_id=2, user_name="r2"), comments=[])
        r3 = SimpleNamespace(floor=3, create_time=now, user=SimpleNamespace(portrait="tb.1.r3", user_id=3, user_name="r3"), comments=[])

        class _PostsClient:
            async def __aenter__(self) -> "_PostsClient":
                return self

            async def __aexit__(self, *args) -> None:
                return None

            async def get_posts(self, tid, pn=1, rn=30, sort=None, with_comments=False, comment_rn=1):
                return SimpleNamespace(objs=[op, r2, r3], has_more=False, err=None)

        async def _inner():
            async with TiebaGateway(TiebaConfig(rate_limit_per_sec=100.0), client_factory=_PostsClient) as gw:
                col = ForumActivityHistoryCollector(gw)
                thread = SimpleNamespace(tid=99, reply_num=2, last_time=now)
                periods = [ActivityPeriod("P", now - 100, now + 100)]
                stores = [{}]
                events = []
                return await col._collect_thread_replies(
                    thread, periods, stores, events,
                    with_comments=False, comment_limit=10, max_reply_pages=5, rn=30,
                )

        counted, truncated = asyncio.run(_inner())
        self.assertFalse(truncated)
        self.assertEqual(counted, 3)


class TestM17MdBlockEscapes(unittest.TestCase):
    """M-17: Setext underlines, spaced rules and ordered lists are neutralized."""

    def test_setext_and_spaced_hr_escaped(self) -> None:
        self.assertEqual(_md_block("==")[0], "\\")
        self.assertEqual(_md_block("_ _ _")[0], "\\")

    def test_ordered_list_escaped_without_stray_backslash(self) -> None:
        out = _md_block("1. item")
        self.assertEqual(out, "1\\. item")


class TestM10ThinkBlockBypass(unittest.TestCase):
    """M-10: all three unterminated-reasoning bypasses are rejected."""

    def test_truncated_tail_rejected(self) -> None:
        with self.assertRaises(ValueError):
            _extract_json_block('<think>' + '\n{"draft": 1')

    def test_second_segment_truncated_rejected(self) -> None:
        with self.assertRaises(ValueError):
            _extract_json_block('<think>a</think>中<think>{"x":')

    def test_not_at_start_rejected(self) -> None:
        with self.assertRaises(ValueError):
            _extract_json_block('说明<think>{"y":')

    def test_complete_block_then_answer_parses(self) -> None:
        self.assertEqual(_extract_json_block('<think>a</think>然后 {"ok": 1}'), {"ok": 1})

    def test_closed_tag_inside_json_string_survives(self) -> None:
        payload = json.dumps({"note": "</think>", "v": 1})
        self.assertEqual(_extract_json_block(payload), {"note": "</think>", "v": 1})


class TestH08ClusterFieldTypes(unittest.TestCase):
    """H-08: str/list field type mismatches fail validation (llm_fallback)."""

    @staticmethod
    def _base() -> dict:
        return {
            "executive_summary": "s",
            "structural_diversity_assessment": "a",
            "stratification_and_geography": "b",
            "methodological_caveats": ["c"],
            "research_hypotheses": ["d"],
        }

    def test_list_in_str_field_rejected(self) -> None:
        payload = self._base() | {"subculture_clusters": [
            {"cluster_name": ["圈层"], "representative_forums": ["A"], "statistical_basis": "x"}
        ]}
        with self.assertRaises(ValueError):
            _validate_forum_result(payload)

    def test_str_in_list_field_rejected(self) -> None:
        payload = self._base() | {"subculture_clusters": [
            {"cluster_name": "圈层", "representative_forums": "原神吧", "statistical_basis": "x"}
        ]}
        with self.assertRaises(ValueError):
            _validate_forum_result(payload)

    def test_valid_payload_passes(self) -> None:
        payload = self._base() | {"subculture_clusters": [
            {"cluster_name": "圈层", "representative_forums": ["原神吧"], "statistical_basis": "x"}
        ]}
        _validate_forum_result(payload)


class TestM11M14Centrifugality(unittest.TestCase):
    """M-11/M-14(affinity): zero noise on equidistant forums; k validated/bounded."""

    @staticmethod
    def _uniform_table() -> CompositionTable:
        return CompositionTable(
            forums=["A", "B", "C"],
            contexts=["X", "Y", "Z"],
            counts=np.array([[5, 5, 5], [5, 5, 5], [5, 5, 5]], dtype=float),
            valid_members=np.array([5.0, 5.0, 5.0]),
        )

    def test_equidistant_scores_are_zero(self) -> None:
        rows, threshold = centrifugality(self._uniform_table(), metric="hellinger", k=3.0)
        self.assertTrue(all(r.score == 0.0 for r in rows))
        self.assertFalse(any(r.is_outlier for r in rows))
        self.assertTrue(math.isfinite(threshold))

    def test_nonfinite_k_rejected(self) -> None:
        with self.assertRaises(ValueError):
            centrifugality(self._uniform_table(), metric="hellinger", k=float("nan"))

    def test_huge_k_threshold_stays_finite(self) -> None:
        _, threshold = centrifugality(self._uniform_table(), metric="hellinger", k=1.7e308)
        self.assertTrue(math.isfinite(threshold))


class TestM12BothEmptyJsd(unittest.TestCase):
    """M-12: two empty samples report maximal divergence, not perfect equality."""

    def test_both_empty_jsd_is_one(self) -> None:
        meta_a = ForumSnapshotMeta("a", "A", sampling_strategy="member_list", level_to_valid=1,
                                   total_sampled_users=0, valid_users=0)
        meta_b = ForumSnapshotMeta("b", "B", sampling_strategy="member_list", level_to_valid=1,
                                   total_sampled_users=0, valid_users=0)
        comp = compare_forum_snapshots(analyze_forum_snapshot(meta_a, []), analyze_forum_snapshot(meta_b, []))
        self.assertEqual(comp.jensen_shannon_divergence, 1.0)


class TestL05GexfControlChars(unittest.TestCase):
    """L-05: XML 1.0-illegal control chars are stripped; output stays parseable."""

    def test_forum_name_with_control_char(self) -> None:
        from tieba_analytics.analytics.forum_stats import export_cooccurrence_gexf

        meta = ForumSnapshotMeta("s1", "测试吧", sampling_strategy="member_list", level_to_valid=1,
                                 total_sampled_users=1, valid_users=1)
        report = analyze_forum_snapshot(meta, [_sample(1, {"坏\x01吧": 8, "Z": 8})])
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "n.gexf"
            export_cooccurrence_gexf(report, out)
            ET.parse(out)


class TestL07NegativeTopK(unittest.TestCase):
    """L-07: a negative top_k no longer turns Top-K into a reverse slice."""

    def test_negative_top_k_keeps_all(self) -> None:
        follows = {"甲": 8, "乙": 7, "丙": 6}
        profile = _profile(3)
        records = [
            FollowForumRecord(user_key=profile.canonical_key, fname=name, level=lvl, exp=lvl * 10)
            for name, lvl in follows.items()
        ]
        report = analyze_user_dataset(UserDataset(profile=profile, followed_forums=records), top_k_forums=-1)
        # 负值钳制为 0（合法的“不展示”），而不是倒数切片取末位。
        self.assertEqual(len(report.top_followed_forums), 0)
        self.assertEqual(len(analyze_user_dataset(
            UserDataset(profile=profile, followed_forums=records), top_k_forums=2
        ).top_followed_forums), 2)


class TestL08MetricOverflow(unittest.TestCase):
    """L-08: huge finite inputs must not overflow the sums to inf/nan."""

    def test_entropy_hhi_gini_finite(self) -> None:
        self.assertAlmostEqual(shannon_entropy([1e308, 1e308]), 1.0, places=9)
        self.assertAlmostEqual(herfindahl_index([1e308, 1e308]), 0.5, places=9)
        self.assertTrue(math.isfinite(gini_coefficient([1e308, 1e308])))
        self.assertAlmostEqual(gini_coefficient([1e308, 1e308]), 0.0, places=9)


class TestL11EmptyRelatedForumsTable(unittest.TestCase):
    """L-11: an empty related_forums list renders no orphan header-only table."""

    def test_no_orphan_table(self) -> None:
        meta = ForumSnapshotMeta("s", "空吧", sampling_strategy="member_list", level_to_valid=1,
                                 total_sampled_users=1, valid_users=1)
        report = analyze_forum_snapshot(meta, [_sample(1)])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "r.html"
            generate_forum_html_report(report, path)
            html = path.read_text(encoding="utf-8")
        self.assertNotIn("关联贴吧", html)
        self.assertNotIn("跨吧人员成分", html)


class TestL12WwwAuthenticate(unittest.TestCase):
    """L-12: 401 responses carry WWW-Authenticate: Bearer (RFC 7235)."""

    def test_401_header(self) -> None:
        from fastapi.testclient import TestClient
        from tieba_analytics.api.app import create_app

        tmp = tempfile.TemporaryDirectory()
        try:
            cfg = AppConfig(
                llm=LLMConfig(provider="offline"),
                db_path=Path(tmp.name) / "db.sqlite",
                output_dir=Path(tmp.name),
                api_token="s3cret",
            )
            client = TestClient(create_app(cfg))
            r = client.get("/api/v1/archive/stats")
            self.assertEqual(r.status_code, 401)
            self.assertEqual(r.headers.get("www-authenticate"), "Bearer")
        finally:
            tmp.cleanup()


class TestM14ApiKBound(unittest.TestCase):
    """M-14(api): centrifugality_k gains an upper bound; huge values are 422."""

    def test_huge_k_rejected(self) -> None:
        from pydantic import ValidationError

        from tieba_analytics.api.app import FamilyAnalyzeRequest

        with self.assertRaises(ValidationError):
            FamilyAnalyzeRequest(center_forum="A", centrifugality_k=1.7e308)
        req = FamilyAnalyzeRequest(center_forum="A", centrifugality_k=3.0)
        self.assertEqual(req.centrifugality_k, 3.0)


if __name__ == "__main__":
    unittest.main()

