"""Regression tests for the twelfth audit batch (23 items, H-01..L-06)."""

from __future__ import annotations

import asyncio
import json
import math
import sqlite3
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from tieba_analytics.ai.llm_client import _extract_json_block
from tieba_analytics.analytics.affinity import _cosine
from tieba_analytics.analytics.forum_stats import analyze_forum_snapshot, export_cooccurrence_gexf
from tieba_analytics.analytics.metrics import burstiness_index, descriptive_stats
from tieba_analytics.analytics.user_stats import analyze_user_dataset
from tieba_analytics.collector.activity_history import ActivityPeriod, ForumActivityHistoryCollector
from tieba_analytics.collector.cache import CollectionService
from tieba_analytics.collector.concurrency import fetch_pages
from tieba_analytics.collector.gateway import TiebaGateway, _PermanentUpstreamError
from tieba_analytics.config import AppConfig, LLMConfig, TiebaConfig
from tieba_analytics.models import (
    FollowForumRecord,
    ForumMemberSample,
    ForumSnapshotMeta,
    UserDataset,
    UserProfile,
    UserRelationRecord,
    UserThreadRecord,
)
from tieba_analytics.storage.database import AnalyticsDatabase

FENCE = chr(96) * 3


def _tmp_db():
    tmp = tempfile.TemporaryDirectory()
    return tmp, AnalyticsDatabase(Path(tmp.name) / "audit16.db")


def _sample(uid: int) -> ForumMemberSample:
    profile = UserProfile(portrait="tb.1.s" + str(uid), user_name="s" + str(uid))
    return ForumMemberSample(
        profile=profile,
        target_forum_level=6,
        followed_forums=[FollowForumRecord(user_key=profile.canonical_key, fname="X", level=8, exp=80)],
    )


class TestH01SnapshotResolvedKey(unittest.TestCase):
    """H-01: 快照落库必须复用解析后的强键，否则外键失败回滚整次保存。"""

    def test_weak_sample_of_known_user_saves(self) -> None:
        tmp, db = _tmp_db()
        try:
            db.upsert_user(UserProfile(user_id=1001, portrait="tb.1.strong_abc", user_name="zhangsan"))
            weak = UserProfile(user_id=1001, portrait="", user_name="zhangsan")
            meta = ForumSnapshotMeta("s1", "bar", sampling_strategy="member_list", level_to_valid=4)
            db.save_forum_snapshot(meta, [ForumMemberSample(
                profile=weak,
                target_forum_level=5,
                followed_forums=[FollowForumRecord(user_key="uid:1001", fname="X", level=3)],
            )])
            rows = db.run_readonly_query("SELECT user_key FROM snapshot_members")
            self.assertEqual([r["user_key"] for r in rows], ["tb.1.strong_abc"])
            follows = db.run_readonly_query("SELECT user_key FROM snapshot_member_follows")
            self.assertEqual([r["user_key"] for r in follows], ["tb.1.strong_abc"])
        finally:
            tmp.cleanup()


class TestH02BatchResolvedKey(unittest.TestCase):
    """H-02: 批量落库同样复用解析后的键，并真正刷新 FTS。"""

    def test_batch_refreshes_fts(self) -> None:
        tmp, db = _tmp_db()
        try:
            saved = db.save_profiles_and_follows_batch([
                (
                    UserProfile(user_id=2002, portrait="", user_name="lisi", nick_name="NewNickXYZ"),
                    [FollowForumRecord(user_key="uid:2002", fname="Y", level=2)],
                )
            ])
            # BUG-01: 返回值由保存条数改为身份重映射字典；此处无反向碰撞，应为空。
            self.assertEqual(saved, {})
            self.assertEqual(len(db.search_content("users", "NewNickXYZ")), 1)
        finally:
            tmp.cleanup()


class _ReplyClient:
    """Page-1 reply fetch fails while failing is set; probe calls always succeed."""

    def __init__(self) -> None:
        self.fail = True

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args) -> None:
        return None

    async def get_threads(self, fname, pn=1, rn=30, sort=1):
        return SimpleNamespace(
            objs=[SimpleNamespace(
                tid=901,
                reply_num=2,
                last_time=_NOW - 3600,
                create_time=_NOW - 3600,
                is_top=False,
                user=SimpleNamespace(portrait="tb.1.op", user_id=1, user_name="op"),
            )],
            page=SimpleNamespace(total_page=1),
            err=None,
            has_more=False,
        )

    async def get_posts(self, tid, pn=1, rn=30, sort=1, with_comments=False, comment_rn=1):
        if self.fail and with_comments:
            raise RuntimeError("transient")
        return SimpleNamespace(
            objs=[SimpleNamespace(
                floor=2,
                create_time=_NOW - 3600,
                user=SimpleNamespace(portrait="tb.1.p2", user_id=2, user_name="p2"),
                comments=[],
            )],
            has_more=False,
            err=None,
            page=SimpleNamespace(total_page=1),
        )

    async def get_homepage(self, id_, pn=1):
        return SimpleNamespace(user=SimpleNamespace(
            user_id=1, portrait="tb.1.op", user_name="op", gender="male", age=3.0,
            ip="x", sign="", post_num=1, thread_num=1, fan_num=1, follow_num=1,
            forum_num=1, is_vip=False,
        ))

    async def get_follow_forums(self, id_, pn=1, rn=50):
        return SimpleNamespace(objs=[], has_more=False, err=None)


_NOW = int(time.time())
_PERIODS = [ActivityPeriod("P", _NOW - 7 * 86400, _NOW)]


class TestH03ReplyFailureRetry(unittest.TestCase):
    """H-03: 回复抓取失败可重试；不再永久驻留 running 断点。"""

    def test_failed_thread_is_retried_and_run_completes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = AnalyticsDatabase(Path(tmp) / "h03.db")
            client = _ReplyClient()

            async def _run() -> tuple[object, object]:
                async with TiebaGateway(
                    TiebaConfig(max_concurrency=4, rate_limit_per_sec=500.0, max_retries=1),
                    client_factory=lambda: client,
                ) as gw:
                    svc = CollectionService(db, gw)
                    first = await svc.activity_history(
                        "bar", _PERIODS, max_pages=1, max_threads=5, follow_forum_pages=1
                    )
                    run_key = db.list_runs(include_done=True)[0]["run_key"]
                    cursor = json.loads(db.get_run(run_key)["cursor_json"])
                    status_after_first = db.get_run(run_key)["status"]
                    client.fail = False
                    second = await svc.activity_history(
                        "bar", _PERIODS, max_pages=1, max_threads=5, follow_forum_pages=1
                    )
                    return first, second, run_key, cursor, status_after_first

            (first, second, run_key, cursor, status_after_first) = asyncio.run(_run())
            self.assertTrue(first.truncated)
            self.assertEqual(status_after_first, "running")
            self.assertEqual([item["tid"] for item in cursor["failed_threads"]], [901])
            self.assertFalse(second.truncated)
            self.assertEqual(db.get_run(run_key)["status"], "done")
            coverage = db.run_readonly_query("SELECT COUNT(*) AS n FROM activity_coverage_ranges")
            self.assertEqual(coverage[0]["n"], 1)


class _NoPageOneClient(_ReplyClient):
    """任何 get_threads 调用都失败——续采已完成扫描时不得再拉第 1 页。"""

    async def get_threads(self, fname, pn=1, rn=30, sort=1):
        raise AssertionError("stopped resume must not fetch thread pages")


class TestH04StoppedResumeKeepsProgress(unittest.TestCase):
    """H-04: 扫描已完成时跳过首页定位，保留已采事件。"""

    def test_stopped_resume_does_not_refetch_page_one(self) -> None:
        prior = [{
            "user_key": "tb.1.op", "user_id": 1, "portrait": "tb.1.op",
            "user_name": "op", "ts": _NOW - 3600, "kind": "thread",
        }]

        async def _run():
            async with TiebaGateway(
                TiebaConfig(max_concurrency=4, rate_limit_per_sec=500.0),
                client_factory=_NoPageOneClient,
            ) as gw:
                col = ForumActivityHistoryCollector(gw)
                return await col.collect_forum_activity_history(
                    "bar",
                    _PERIODS,
                    max_pages=1,
                    max_threads=5,
                    follow_forum_pages=1,
                    prior_events=prior,
                    resume_cursor={
                        "stopped_by_time": True,
                        "last_page_done": 1,
                        "start_page": 1,
                        "total_page": 1,
                    },
                )

        dataset = asyncio.run(_run())
        self.assertEqual(len(dataset.events), 1)
        self.assertEqual(dataset.cohorts[0].member_count, 1)
class _CompClient:
    """30 members, two of which are banned upstream (permanent errors)."""

    def __init__(self, total: int = 30, banned: tuple[int, ...] = (2,)) -> None:
        self.total = total
        self.banned = set(banned)
        self.junk = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args) -> None:
        return None

    async def get_member_users(self, fname, pn=1, rn=30):
        if pn > 1:
            return SimpleNamespace(objs=[], page=SimpleNamespace(total_page=1), err=None)
        objs = [
            SimpleNamespace(portrait="tb.1.m" + str(i), user_name="m" + str(i), level=6)
            for i in range(self.total)
        ]
        if self.junk:
            objs.append(SimpleNamespace(portrait="   ", user_name="", level=6))
        return SimpleNamespace(objs=objs, page=SimpleNamespace(total_page=1), err=None)

    async def get_homepage(self, id_, pn=1):
        idx = int(str(id_).rsplit("m", 1)[-1]) if "m" in str(id_) else 0
        if idx in self.banned:
            return SimpleNamespace(user=None, err=RuntimeError("该用户已被封禁"))
        return SimpleNamespace(user=SimpleNamespace(
            user_id=idx + 1, portrait="tb.1.m" + str(idx), user_name="m" + str(idx),
            gender="male", age=3.0, ip="x", sign="", post_num=1, thread_num=1,
            fan_num=1, follow_num=1, forum_num=1, is_vip=False,
        ), err=None)

    async def get_follow_forums(self, id_, pn=1, rn=50):
        idx = int(str(id_).rsplit("m", 1)[-1]) if "m" in str(id_) else 0
        if idx in self.banned:
            return SimpleNamespace(objs=[], has_more=False, err=RuntimeError("该用户已被封禁"))
        return SimpleNamespace(
            objs=[SimpleNamespace(fname="X", fid=1, level=5, exp=50)],
            has_more=False,
            err=None,
        )


class TestH05BannedMemberIsolated(unittest.TestCase):
    """H-05: 单个被封禁成员不再打崩整吧采集并作废断点。"""

    def test_banned_member_does_not_fail_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = AnalyticsDatabase(Path(tmp) / "h05.db")

            async def _run():
                async with TiebaGateway(
                    TiebaConfig(max_concurrency=4, rate_limit_per_sec=500.0),
                    client_factory=lambda: _CompClient(30, (2,)),
                ) as gw:
                    return await CollectionService(db, gw).forum_composition(
                        "bar", pages=1, max_members=30
                    )

            meta, samples = asyncio.run(_run())
            self.assertGreater(len(samples), 0)
            run = db.list_runs(include_done=True)[0]
            self.assertEqual(run["status"], "done")


class _ShrinkClient(_CompClient):
    """Member list can shrink between runs; abort simulates an interruption."""

    def __init__(self, total: int = 4) -> None:
        super().__init__(total=total, banned=())
        self.abort_on: str | None = None

    async def get_homepage(self, id_, pn=1):
        if self.abort_on is not None and str(id_) == self.abort_on:
            raise asyncio.CancelledError()
        return await super().get_homepage(id_, pn)


class TestH06ShrunkenCohortRetry(unittest.TestCase):
    """H-06: 缩水批次必须可重跑，成员恢复后任务能完结。"""

    def test_shrunken_cohort_is_retried(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = AnalyticsDatabase(Path(tmp) / "h06.db")
            client = _ShrinkClient(total=4)

            async def _run(abort_on: str | None, total: int):
                client.abort_on = abort_on
                client.total = total
                async with TiebaGateway(
                    TiebaConfig(max_concurrency=2, rate_limit_per_sec=500.0),
                    client_factory=lambda: client,
                ) as gw:
                    return await CollectionService(db, gw).member_history(
                        "bar", cohorts=2, sample_per_cohort=2, max_pages=10, follow_forum_pages=1
                    )

            with self.assertRaises(asyncio.CancelledError):
                asyncio.run(_run("tb.1.m2", 4))
            run_key = db.list_runs(include_done=True)[0]["run_key"]
            self.assertEqual(db.get_run(run_key)["status"], "running")

            shrunk = asyncio.run(_run(None, 2))
            cursor = json.loads(db.get_run(run_key)["cursor_json"])
            self.assertEqual([c.sampled for c in shrunk.cohorts], [2, 0])
            self.assertEqual(cursor["failed_cohorts"], [1])

            recovered = asyncio.run(_run(None, 4))
            self.assertEqual([c.sampled for c in recovered.cohorts], [2, 2])
            self.assertFalse(recovered.truncated)
            self.assertEqual(db.get_run(run_key)["status"], "done")


class TestH07FenceClosingNotReopened(unittest.TestCase):
    """H-07: 闭围栏不得被当成开围栏，正文散落对象不能覆盖真实答案。"""

    def test_trailing_note_and_second_block(self) -> None:
        payload = {"answer": FENCE + "x" + FENCE, "score": 1}
        text = (
            FENCE + "json\n" + json.dumps(payload, ensure_ascii=False) + "\n" + FENCE
            + "\n补充说明：{\"not_fenced\": true}\n"
            + FENCE + "text\nplain\n" + FENCE
        )
        self.assertEqual(_extract_json_block(text), payload)


class TestH08ConcurrentRequests(unittest.TestCase):
    """H-08: 无 lifespan 模式下并发请求不再出现 Use-After-Close 502。"""

    def test_concurrent_collect_requests_all_succeed(self) -> None:
        import httpx

        from tests.mock_aiotieba import MockAioTiebaClient
        from tieba_analytics.api.app import create_app

        with tempfile.TemporaryDirectory() as tmp:
            cfg = AppConfig(
                tieba=TiebaConfig(max_concurrency=8, rate_limit_per_sec=500.0),
                llm=LLMConfig(provider="offline"),
                db_path=Path(tmp) / "h08.db",
                output_dir=Path(tmp),
            )
            app = create_app(cfg, client_factory=MockAioTiebaClient)

            async def _run():
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
                    body = {"forum_name": "显卡", "pages": 1, "max_members": 50}
                    results = await asyncio.gather(
                        *[client.post("/api/v1/collect/forum", json=body) for _ in range(4)],
                        return_exceptions=True,
                    )
                    return results

            results = asyncio.run(_run())
            codes = [getattr(r, "status_code", repr(r)) for r in results]
            self.assertEqual(codes, [200, 200, 200, 200])
class TestM01RelationDedup(unittest.TestCase):
    """M-01: 同一关注对象的弱/强形态只能存在一条边。"""

    def test_portrait_only_then_completed_is_deduped(self) -> None:
        tmp, db = _tmp_db()
        try:
            profile = UserProfile(portrait="tb.1.rel", user_name="rel")
            db.save_user_dataset(UserDataset(profile=profile, followings=[UserRelationRecord(
                user_key=profile.canonical_key, target_user_id=0,
                target_portrait="tb.1.target", target_name="t", relation_type="following",
            )]))
            db.save_user_dataset(UserDataset(profile=profile, followings=[UserRelationRecord(
                user_key=profile.canonical_key, target_user_id=100,
                target_portrait="tb.1.target", target_name="t", relation_type="following",
            )]))
            rows = db.run_readonly_query(
                "SELECT target_portrait, target_user_id FROM user_relations WHERE target_user_id IN (0, 100)"
            )
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["target_user_id"], 100)
        finally:
            tmp.cleanup()

    def test_weak_write_after_strong_is_skipped(self) -> None:
        tmp, db = _tmp_db()
        try:
            profile = UserProfile(portrait="tb.1.rel2", user_name="rel2")
            db.save_user_dataset(UserDataset(profile=profile, followings=[UserRelationRecord(
                user_key=profile.canonical_key, target_user_id=200,
                target_portrait="tb.1.t2", target_name="t2", relation_type="following",
            )]))
            db.save_user_dataset(UserDataset(profile=profile, followings=[UserRelationRecord(
                user_key=profile.canonical_key, target_user_id=200,
                target_portrait="", target_name="t2", relation_type="following",
            )]))
            dataset = db.load_user_dataset(profile.canonical_key)
            self.assertEqual(len(dataset.followings), 1)
        finally:
            tmp.cleanup()


class TestM02IdentityNormalization(unittest.TestCase):
    """M-02: 空白 portrait 归一化；弱键对弱键冲突合并。"""

    def test_whitespace_portrait_does_not_split(self) -> None:
        tmp, db = _tmp_db()
        try:
            db.upsert_user(UserProfile(user_id=3003, portrait="   ", user_name="ws"))
            db.upsert_user(UserProfile(user_id=3003, portrait="tb.1.ws", user_name="ws"))
            rows = db.run_readonly_query(
                "SELECT user_key, portrait FROM users WHERE user_id = 3003"
            )
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["portrait"], "tb.1.ws")
        finally:
            tmp.cleanup()

    def test_weak_key_against_weak_key_merges(self) -> None:
        tmp, db = _tmp_db()
        try:
            db.upsert_user(UserProfile(user_id=200, portrait="", user_name="bob200"))
            db.upsert_user(UserProfile(user_id=0, portrait="", user_name="bob200"))
            rows = db.run_readonly_query("SELECT user_key FROM users")
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["user_key"], "uid:200")
        finally:
            tmp.cleanup()


class TestM03ForeignIdsPreserved(unittest.TestCase):
    """M-03: 零值字段重入不得清空已归档的 pid/fid/tid。"""

    def test_zero_ids_do_not_clear(self) -> None:
        tmp, db = _tmp_db()
        try:
            profile = UserProfile(portrait="tb.1.pt", user_name="pt")
            db.save_user_dataset(UserDataset(profile=profile, threads=[UserThreadRecord(
                user_key="tb.1.pt", tid=10, pid=555, fid=888, title="t", text="body",
            )]))
            db.save_user_dataset(UserDataset(profile=profile, threads=[UserThreadRecord(
                user_key="tb.1.pt", tid=10, pid=0, fid=0,
            )]))
            rows = db.run_readonly_query("SELECT pid, fid FROM user_threads WHERE tid = 10")
            self.assertEqual(rows[0]["pid"], 555)
            self.assertEqual(rows[0]["fid"], 888)
        finally:
            tmp.cleanup()


class _QuietClient(_ReplyClient):
    """One unrelated thread, so the resumed sample keeps its intermediate key."""

    async def get_threads(self, fname, pn=1, rn=30, sort=1):
        return SimpleNamespace(
            objs=[SimpleNamespace(
                tid=7,
                reply_num=0,
                create_time=_NOW - 100,
                last_time=_NOW - 100,
                is_top=False,
                user=SimpleNamespace(portrait="tb.1.other", user_id=900, user_name="other"),
            )],
            page=SimpleNamespace(total_page=1),
            err=None,
            has_more=False,
        )

    async def get_posts(self, tid, pn=1, rn=30, sort=1, with_comments=False, comment_rn=1):
        return SimpleNamespace(
            objs=[], has_more=False, err=None, page=SimpleNamespace(total_page=1)
        )


class TestM04RemapFinalized(unittest.TestCase):
    """M-04: 续采反馈的别名要登记，事件重映射须归一到最终键。"""

    def test_remap_targets_are_final(self) -> None:
        prior = [{
            "user_key": "un:alice", "user_id": 0, "portrait": "",
            "user_name": "alice", "ts": _NOW - 3600, "kind": "thread",
        }]
        existing = [[ForumMemberSample(profile=UserProfile(user_id=100, user_name="alice"), target_forum_level=0)]]

        async def _run():
            async with TiebaGateway(
                TiebaConfig(max_concurrency=4, rate_limit_per_sec=500.0),
                client_factory=_QuietClient,
            ) as gw:
                col = ForumActivityHistoryCollector(gw)
                dataset = await col.collect_forum_activity_history(
                    "bar",
                    _PERIODS,
                    max_pages=1,
                    max_threads=5,
                    follow_forum_pages=1,
                    prior_events=prior,
                    existing_samples_by_period=existing,
                )
                return col, dataset

        collector, dataset = asyncio.run(_run())
        # 反馈路径必须登记升级关系（否则最终规范化看不到这条别名）
        self.assertEqual(collector._alias_upgrades.get("un:alice"), "uid:100")
        # 所有重映射目标都必须是解析后的最终键（不再指向中间键）
        for entry in dataset.event_remap.values():
            target = str(entry.get("user_key") or "")
            self.assertEqual(collector._resolve_identity(target), target)


class TestM05InvalidIdentitySkipped(unittest.TestCase):
    """M-05: 空白 portrait / 负 user_id 视为无效身份，不打崩采集。"""

    def test_junk_identity_is_skipped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = AnalyticsDatabase(Path(tmp) / "m05.db")
            client = _CompClient(total=30, banned=())
            client.junk = True

            async def _run():
                async with TiebaGateway(
                    TiebaConfig(max_concurrency=4, rate_limit_per_sec=500.0),
                    client_factory=lambda: client,
                ) as gw:
                    return await CollectionService(db, gw).forum_composition(
                        "bar", pages=1, max_members=30
                    )

            meta, samples = asyncio.run(_run())
            keys = {s.profile.canonical_key for s in samples}
            self.assertNotIn("   ", keys)
            self.assertEqual(db.list_runs(include_done=True)[0]["status"], "done")
class TestM06TruncatedTopLevel(unittest.TestCase):
    """M-06: 顶层被截断时不得钻入内层对象冒充答案。"""

    def test_truncated_json_is_rejected(self) -> None:
        text = (
            '{"executive_summary": "s", "discourse_and_style": '
            '{"tone_profile": "客观", "interaction_pattern": "讨论", '
            '"evidence_quotes": ["原句1"]}, "confidence_'
        )
        with self.assertRaises(ValueError):
            _extract_json_block(text)


class TestM07ThinkSpanCheck(unittest.TestCase):
    """M-07: 首个完整对象之后再次开启的未闭合 think 同样判为截断。"""

    def test_second_unclosed_think_after_object(self) -> None:
        text = "\u003cthink\u003estep 1\u003c/think\u003e\n{\"draft\": 1}\n\u003cthink\u003estep 2 truncated"
        with self.assertRaises(ValueError):
            _extract_json_block(text)

    def test_quoted_tag_inside_object_survives(self) -> None:
        payload = {"evidence_quotes": ["正文提到 \u003cthink 但没有闭合"]}
        self.assertEqual(
            _extract_json_block(json.dumps(payload, ensure_ascii=False)), payload
        )


class TestM08MetricsOverflow(unittest.TestCase):
    """M-08: burstiness / descriptive_stats 在大有限浮点下不得产出 NaN/Inf。"""

    def test_burstiness_finite(self) -> None:
        value = burstiness_index([1.0, 1.0, 1e200])
        self.assertTrue(math.isfinite(value))

    def test_descriptive_stats_finite(self) -> None:
        stats = descriptive_stats([1.0, 1e200])
        self.assertTrue(math.isfinite(stats["mean"]))
        self.assertTrue(math.isfinite(stats["std"]))
        json.dumps(stats, allow_nan=False)


class TestM09AcloseDrainsPending(unittest.TestCase):
    """M-09: aclose 停循环前取消并排空挂起任务，调用方不永久挂起。"""

    def test_pending_task_is_drained(self) -> None:
        from tests.mock_aiotieba import MockAioTiebaClient
        from tieba_analytics.api.app import _CollectionRuntime

        with tempfile.TemporaryDirectory() as tmp:
            cfg = AppConfig(
                tieba=TiebaConfig(max_concurrency=2, rate_limit_per_sec=500.0),
                llm=LLMConfig(provider="offline"),
                db_path=Path(tmp) / "m09.db",
                output_dir=Path(tmp),
            )
            runtime = _CollectionRuntime(
                cfg, AnalyticsDatabase(cfg.db_path), client_factory=MockAioTiebaClient
            )

            async def _run():
                await runtime.start()
                pending = asyncio.run_coroutine_threadsafe(
                    asyncio.sleep(30), runtime._spawn()
                )
                await asyncio.wait_for(runtime.aclose(), timeout=10)
                return pending.done()

            self.assertTrue(asyncio.run(_run()))


class TestL01FetchPagesPermanentError(unittest.TestCase):
    """L-01: fetch_pages 的顺序 has_more 分支必须放行永久错误。"""

    def test_permanent_error_propagates(self) -> None:
        import inspect as _inspect

        async def _run():
            calls = []

            async def _fetch_page(pn: int):
                calls.append(pn)
                if pn >= 2:
                    raise _PermanentUpstreamError("贴吧不存在")
                return SimpleNamespace(
                    objs=[1], page=SimpleNamespace(total_page=0), err=None, has_more=True
                )

            return await fetch_pages(_fetch_page, max_pages=5)

        with self.assertRaises(_PermanentUpstreamError):
            asyncio.run(_run())


class TestL02CosineScaling(unittest.TestCase):
    """L-02: 极端权重下余弦相似度不得上溢成 NaN 再被折叠为 0。"""

    def test_huge_weights_still_similar(self) -> None:
        a = np.array([1e200, 0.0])
        b = np.array([1e200, 0.0])
        self.assertAlmostEqual(_cosine(a, b), 1.0, places=9)


class TestL03GexfSurrogates(unittest.TestCase):
    """L-03: U+FFFE/U+FFFF 与代理项也必须从 GEXF 中剥离。"""

    def test_illegal_chars_removed(self) -> None:
        meta = ForumSnapshotMeta(
            "s", "吧", sampling_strategy="member_list", level_to_valid=1,
            total_sampled_users=2, valid_users=2,
        )
        report = analyze_forum_snapshot(meta, [_sample(1), _sample(2)])
        report.network_centrality.append({"fname": "bad\ufffe吧"})
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "n.gexf"
            export_cooccurrence_gexf(report, out)
            ET.parse(out)
            self.assertNotIn("\ufffe", out.read_text(encoding="utf-8"))


class TestL04RelationIdsNormalized(unittest.TestCase):
    """L-04: 空白 portrait 与非正 uid 不计入社交关系。"""

    def test_junk_relations_are_ignored(self) -> None:
        profile = UserProfile(portrait="tb.1.u", user_name="u")
        dataset = UserDataset(
            profile=profile,
            followings=[
                UserRelationRecord(user_key=profile.canonical_key, target_user_id=-1,
                                   target_portrait="   ", target_name="", relation_type="following"),
                UserRelationRecord(user_key=profile.canonical_key, target_user_id=0,
                                   target_portrait="  ", target_name="", relation_type="following"),
            ],
            followers=[
                UserRelationRecord(user_key=profile.canonical_key, target_user_id=-1,
                                   target_portrait="   ", target_name="", relation_type="follower"),
            ],
        )
        report = analyze_user_dataset(dataset)
        self.assertEqual(report.following_count, 0)
        self.assertEqual(report.follower_count, 0)
        self.assertEqual(report.reciprocity_rate, 0.0)


class TestL05CacheCommandGuards(unittest.TestCase):
    """L-05: db cache 的 --clear 与 --delete 互斥。"""

    def test_mutually_exclusive_flags(self) -> None:
        from click.testing import CliRunner

        from tieba_analytics.cli import main as cli_main

        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "cli.db")
            db = AnalyticsDatabase(db_path)
            db.put_cache("k1", "user", {})
            result = CliRunner().invoke(
                cli_main, ["--db", db_path, "db", "cache", "--clear", "--delete", "k1"]
            )
            self.assertNotEqual(result.exit_code, 0)
            self.assertIsNotNone(db.get_cache("k1"))


class TestL06ExportWriteFailure(unittest.TestCase):
    """L-06: export 写盘失败时给出可读错误而非原始 traceback。"""

    def test_out_dir_is_a_file(self) -> None:
        from click.testing import CliRunner

        from tieba_analytics.cli import main as cli_main

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "cli.db"
            db = AnalyticsDatabase(db_path)
            meta = ForumSnapshotMeta(
                "snap1", "吧", sampling_strategy="member_list", level_to_valid=1,
                total_sampled_users=1, valid_users=1,
            )
            db.save_forum_snapshot(meta, [_sample(1)])
            blocker = Path(tmp) / "blocked"
            blocker.write_text("x", encoding="utf-8")
            result = CliRunner().invoke(
                cli_main, ["--db", str(db_path), "export", "snap1", "--out-dir", str(blocker)]
            )
            self.assertNotEqual(result.exit_code, 0)
            self.assertIn("导出失败", result.output)
            self.assertNotIsInstance(result.exception, OSError)


class TestUserDatasetReturnsResolvedKey(unittest.TestCase):
    """跨模块契约：save_user_dataset 必须返回合并后的最终 user_key。"""

    def test_resolved_key_is_returned(self) -> None:
        tmp, db = _tmp_db()
        try:
            db.upsert_user(UserProfile(user_id=1001, portrait="tb.1.strong_abc", user_name="zhangsan"))
            weak = UserProfile(user_id=1001, portrait="", user_name="zhangsan")
            resolved = db.save_user_dataset(UserDataset(profile=weak))
            self.assertEqual(resolved, "tb.1.strong_abc")
        finally:
            tmp.cleanup()

class _WeakProfileClient:
    """Homepage answers without a portrait: the collected key is uid:..."""

    def __init__(self, user_id: int) -> None:
        self.user_id = user_id

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args) -> None:
        return None

    async def get_homepage(self, id_, pn=1):
        return SimpleNamespace(user=SimpleNamespace(
            user_id=self.user_id, portrait="", user_name="zhangsan",
            gender="male", age=3.0, ip="x", sign="", post_num=1, thread_num=1,
            fan_num=1, follow_num=1, forum_num=1, is_vip=False,
        ), err=None)

    async def get_user_info(self, id_, pn=1):
        return SimpleNamespace(user=None, err=None)

    async def tieba_uid2user_info(self, uid, pn=1):
        return SimpleNamespace(user=None, err=None)

    async def get_follow_forums(self, id_, pn=1, rn=50):
        return SimpleNamespace(objs=[], has_more=False, err=None)

    async def get_user_threads(self, id_, pn=1, rn=30):
        return SimpleNamespace(objs=[], has_more=False, err=None)

    async def get_user_posts(self, id_, pn=1, rn=30):
        return SimpleNamespace(objs=[], has_more=False, err=None)

    async def get_follows(self, id_, pn=1, rn=30):
        return SimpleNamespace(objs=[], has_more=False, err=None)

    async def get_fans(self, id_, pn=1, rn=30):
        return SimpleNamespace(objs=[], has_more=False, err=None)


class TestUserDatasetIdentityConsistency(unittest.TestCase):
    """自审 D1：反向合并后，返回的数据集/AI 分析键必须与库内强键一致。"""

    def test_dataset_profile_and_ai_key_follow_resolved_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = AnalyticsDatabase(Path(tmp) / "d1.db")
            db.upsert_user(UserProfile(
                user_id=1001, portrait="tb.1.strong_abc", user_name="zhangsan"
            ))

            async def _run():
                async with TiebaGateway(
                    TiebaConfig(max_concurrency=2, rate_limit_per_sec=500.0),
                    client_factory=lambda: _WeakProfileClient(1001),
                ) as gw:
                    return await CollectionService(db, gw).user_dataset(
                        1001, thread_pages=1, post_pages=1, follow_forum_pages=1
                    )

            dataset = asyncio.run(_run())
            # 采集侧只拿到弱身份，落库后被合并到强键行
            self.assertEqual(dataset.profile.canonical_key, "tb.1.strong_abc")
            self.assertEqual(dataset.profile.portrait, "tb.1.strong_abc")

            # 下游按该键写 AI 分析，必须能按同一键读回
            db.save_ai_analysis("user", dataset.profile.canonical_key, "m", {"ok": True})
            loaded = db.load_ai_analysis("user", "tb.1.strong_abc")
            self.assertIsNotNone(loaded)
            # 断点游标也记录解析后的键，delete_user 才能清理到
            run = db.list_runs(include_done=True)[0]
            cursor = json.loads(db.get_run(run["run_key"])["cursor_json"])
            self.assertEqual(cursor.get("user_key"), "tb.1.strong_abc")

    def test_get_profile_reads_single_row(self) -> None:
        tmp, db = _tmp_db()
        try:
            db.upsert_user(UserProfile(user_id=7, portrait="tb.1.p7", user_name="p7"))
            profile = db.get_profile("tb.1.p7")
            self.assertIsNotNone(profile)
            self.assertEqual(profile.user_id, 7)
            self.assertIsNone(db.get_profile("missing"))
            self.assertIsNone(db.get_profile(""))
        finally:
            tmp.cleanup()

# --------------------------------------------------------------------------- #
# R16：上一轮（第十二轮）验收复审发现的 8 项残余/新引入缺陷
# --------------------------------------------------------------------------- #
class _BanClient:
    """2 名成员，其中 1 名被上游封禁（永久错误）。"""

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args) -> None:
        return None

    async def get_member_users(self, fname, pn=1, rn=30):
        if pn > 1:
            return SimpleNamespace(objs=[], page=SimpleNamespace(total_page=1), err=None)
        objs = [
            SimpleNamespace(portrait="tb.1.m0", user_name="m0", level=6),
            SimpleNamespace(portrait="tb.1.m1", user_name="m1", level=6),
        ]
        return SimpleNamespace(objs=objs, page=SimpleNamespace(total_page=1), err=None)

    async def get_homepage(self, id_, pn=1):
        idx = int(str(id_).rsplit("m", 1)[-1])
        return SimpleNamespace(user=SimpleNamespace(
            user_id=idx + 1, portrait="tb.1.m" + str(idx), user_name="m" + str(idx),
            gender="male", age=3.0, ip="x", sign="", post_num=1, thread_num=1,
            fan_num=1, follow_num=1, forum_num=1, is_vip=False,
        ), err=None)

    async def get_follow_forums(self, id_, pn=1, rn=50):
        idx = int(str(id_).rsplit("m", 1)[-1])
        if idx == 1:
            return SimpleNamespace(objs=[], has_more=False, err=RuntimeError("该用户已被封禁"))
        return SimpleNamespace(
            objs=[SimpleNamespace(fname="X", fid=1, level=5, exp=50)],
            has_more=False,
            err=None,
        )


class TestR16H01BannedMemberNotFailing(unittest.TestCase):
    """R16-H01：封禁成员按「关注列表不可见」落盘，不再把整吧采集卡死。"""

    def test_small_forum_with_banned_member_completes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = AnalyticsDatabase(Path(tmp) / "r16h01.db")

            async def _run():
                async with TiebaGateway(
                    TiebaConfig(max_concurrency=2, rate_limit_per_sec=500.0),
                    client_factory=_BanClient,
                ) as gw:
                    return await CollectionService(db, gw).forum_composition(
                        "bar", pages=1, max_members=10
                    )

            meta, samples = asyncio.run(_run())
            self.assertEqual(len(samples), 2)
            hidden = [s for s in samples if s.privacy_hidden]
            self.assertEqual(len(hidden), 1)
            self.assertEqual(hidden[0].followed_forums, [])
            self.assertEqual(db.list_runs(include_done=True)[0]["status"], "done")


class _ScanClient:
    """一页主题；可模拟「采样阶段取�消」与「回复瞬态失败」。"""

    def __init__(self, total_page: int = 1) -> None:
        self.total_page = total_page
        self.threads_calls = 0
        self.abort_homepage = False
        self.fail_reply = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args) -> None:
        return None

    async def get_threads(self, fname, pn=1, rn=30, sort=1):
        self.threads_calls += 1
        thread = SimpleNamespace(
            tid=900 + pn, reply_num=1, last_time=_NOW - 3600, create_time=_NOW - 3600,
            is_top=False,
            user=SimpleNamespace(portrait="tb.1.op", user_id=1, user_name="op"),
        )
        return SimpleNamespace(
            objs=[thread],
            page=SimpleNamespace(total_page=self.total_page),
            err=None,
            has_more=self.total_page > pn,
        )

    async def get_posts(self, tid, pn=1, rn=30, sort=1, with_comments=False, comment_rn=1):
        if self.fail_reply and with_comments:
            raise RuntimeError("transient")
        return SimpleNamespace(
            objs=[SimpleNamespace(
                floor=2,
                create_time=_NOW - 3600,
                user=SimpleNamespace(portrait="tb.1.p2", user_id=2, user_name="p2"),
                comments=[],
            )],
            has_more=False,
            err=None,
            page=SimpleNamespace(total_page=1),
        )

    async def get_homepage(self, id_, pn=1):
        if self.abort_homepage:
            raise asyncio.CancelledError()
        return SimpleNamespace(user=SimpleNamespace(
            user_id=1, portrait="tb.1.op", user_name="op", gender="male", age=3.0,
            ip="x", sign="", post_num=1, thread_num=1, fan_num=1, follow_num=1,
            forum_num=1, is_vip=False,
        ))

    async def get_follow_forums(self, id_, pn=1, rn=50):
        return SimpleNamespace(objs=[], has_more=False, err=None)


class TestR16H02ScanExhaustedSkipsRescan(unittest.TestCase):
    """R16-H02：自然扫完计划页后，续采不得再拉首页并清空断点。"""

    def test_exhausted_scan_is_not_redone(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = AnalyticsDatabase(Path(tmp) / "r16h02.db")
            client = _ScanClient(total_page=1)

            async def _first():
                async with TiebaGateway(
                    TiebaConfig(max_concurrency=2, rate_limit_per_sec=500.0),
                    client_factory=lambda: client,
                ) as gw:
                    client.abort_homepage = True
                    try:
                        await CollectionService(db, gw).activity_history(
                            "bar", _PERIODS, max_pages=2, max_threads=10, follow_forum_pages=1
                        )
                    except asyncio.CancelledError:
                        pass
                return CollectionService

            asyncio.run(_first())
            run_key = db.list_runs(include_done=True)[0]["run_key"]
            cursor = json.loads(db.get_run(run_key)["cursor_json"])
            self.assertEqual(cursor.get("last_page_done"), 1)
            self.assertEqual(cursor.get("total_page"), 1)
            self.assertFalse(cursor.get("stopped_by_time"))

            client.abort_homepage = False
            client.total_page = 10  # 新帖把目标窗口推出 max_pages
            client.threads_calls = 0

            async def _resume():
                async with TiebaGateway(
                    TiebaConfig(max_concurrency=2, rate_limit_per_sec=500.0),
                    client_factory=lambda: client,
                ) as gw:
                    return await CollectionService(db, gw).activity_history(
                        "bar", _PERIODS, max_pages=2, max_threads=10, follow_forum_pages=1
                    )

            dataset = asyncio.run(_resume())
            self.assertEqual(client.threads_calls, 0)
            self.assertGreaterEqual(len(dataset.events), 1)
            self.assertGreaterEqual(dataset.cohorts[0].member_count, 1)


class TestR16M01JunkIdentityNotCounted(unittest.TestCase):
    """R16-M01：空白 portrait / 负 user_id 不得虚增 member_count。"""

    def test_junk_members_are_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = AnalyticsDatabase(Path(tmp) / "r16m01.db")

            class _JunkClient(_ScanClient):
                async def get_threads(self, fname, pn=1, rn=30, sort=1):
                    thread = SimpleNamespace(
                        tid=901, reply_num=1, last_time=_NOW - 3600, create_time=_NOW - 3600,
                        is_top=False,
                        user=SimpleNamespace(portrait="tb.1.op", user_id=1, user_name="op"),
                    )
                    return SimpleNamespace(
                        objs=[thread],
                        page=SimpleNamespace(total_page=1),
                        err=None,
                        has_more=False,
                    )

                async def get_posts(self, tid, pn=1, rn=30, sort=1, with_comments=False, comment_rn=1):
                    return SimpleNamespace(
                        objs=[SimpleNamespace(
                            floor=2,
                            create_time=_NOW - 3600,
                            user=SimpleNamespace(portrait="   ", user_id=-1, user_name="  "),
                            comments=[],
                        )],
                        has_more=False,
                        err=None,
                        page=SimpleNamespace(total_page=1),
                    )

            async def _run():
                async with TiebaGateway(
                    TiebaConfig(max_concurrency=2, rate_limit_per_sec=500.0),
                    client_factory=_JunkClient,
                ) as gw:
                    return await CollectionService(db, gw).activity_history(
                        "bar", _PERIODS, max_pages=2, max_threads=10, follow_forum_pages=1
                    )

            dataset = asyncio.run(_run())
            self.assertEqual(dataset.cohorts[0].member_count, 1)
            self.assertFalse(dataset.truncated)


class TestR16M02RetriedEventsPersisted(unittest.TestCase):
    """R16-M02：补抓成功的回复必须立即落盘并清空游标。"""

    def test_retry_flush_survives_sampling_cancel(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = AnalyticsDatabase(Path(tmp) / "r16m02.db")
            client = _ScanClient(total_page=1)
            client.fail_reply = True

            async def _run() -> None:
                async with TiebaGateway(
                    TiebaConfig(max_concurrency=2, rate_limit_per_sec=500.0, max_retries=1),
                    client_factory=lambda: client,
                ) as gw:
                    svc = CollectionService(db, gw)
                    await svc.activity_history(
                        "bar", _PERIODS, max_pages=2, max_threads=10, follow_forum_pages=1
                    )
                    run_key = db.list_runs(include_done=True)[0]["run_key"]
                    before = db.get_activity_events("bar", _PERIODS[0].start_ts, _PERIODS[0].end_ts)
                    client.fail_reply = False
                    client.abort_homepage = True
                    try:
                        await svc.activity_history(
                            "bar", _PERIODS, max_pages=2, max_threads=10, follow_forum_pages=1
                        )
                    except asyncio.CancelledError:
                        pass
                    after = db.get_activity_events("bar", _PERIODS[0].start_ts, _PERIODS[0].end_ts)
                    cursor = json.loads(db.get_run(run_key)["cursor_json"])
                    return len(before), len(after), cursor

            before_n, after_n, cursor = asyncio.run(_run())
            self.assertEqual(after_n, before_n + 1)
            self.assertEqual(cursor.get("failed_threads"), [])


class TestR16M03LiteralTruncation(unittest.TestCase):
    """R16-M03：在 true/false/null 字面量中途截断必须判为截断。"""

    def test_truncated_literals_raise(self) -> None:
        inner = chr(123) + chr(34) + "inner" + chr(34) + ": 1}"
        for tail in ("tru", "fals", "nul"):
            text = chr(123) + chr(34) + "outer" + chr(34) + ": " + inner + ", " + chr(34) + "flag" + chr(34) + ": " + tail
            with self.assertRaises(ValueError, msg=tail):
                _extract_json_block(text)


class TestR16M04RelationNormalization(unittest.TestCase):
    """R16-M04：关系边写入归一化值；仅 portrait 的行不得吞掉名称更新。"""

    def test_portrait_only_name_update_and_no_dup(self) -> None:
        tmp, db = _tmp_db()
        try:
            profile = UserProfile(portrait="tb.1.rel", user_name="rel")
            db.save_user_dataset(UserDataset(profile=profile, followings=[UserRelationRecord(
                user_key=profile.canonical_key, target_user_id=0,
                target_portrait="tb.1.t1", target_name="OldT1", relation_type="following",
            )]))
            db.save_user_dataset(UserDataset(profile=profile, followings=[UserRelationRecord(
                user_key=profile.canonical_key, target_user_id=0,
                target_portrait="tb.1.t1", target_name="NewT1", relation_type="following",
            )]))
            rows = db.run_readonly_query("SELECT target_name FROM user_relations")
            self.assertEqual([r["target_name"] for r in rows], ["NewT1"])

            db.save_user_dataset(UserDataset(profile=profile, followings=[UserRelationRecord(
                user_key=profile.canonical_key, target_user_id=300,
                target_portrait="   ", target_name="T300", relation_type="following",
            )]))
            db.save_user_dataset(UserDataset(profile=profile, followings=[UserRelationRecord(
                user_key=profile.canonical_key, target_user_id=300,
                target_portrait="tb.1.t300", target_name="T300", relation_type="following",
            )]))
            rows = db.run_readonly_query(
                "SELECT target_portrait FROM user_relations WHERE target_user_id = 300"
            )
            self.assertEqual([r["target_portrait"] for r in rows], ["tb.1.t300"])
        finally:
            tmp.cleanup()


class TestR16M05AcloseOrder(unittest.TestCase):
    """R16-M05：aclose 必须先排空在途任务，再关闭 gateway。"""

    def test_drain_runs_before_gateway_exit(self) -> None:
        from tests.mock_aiotieba import MockAioTiebaClient
        from tieba_analytics.api.app import _CollectionRuntime

        with tempfile.TemporaryDirectory() as tmp:
            cfg = AppConfig(
                tieba=TiebaConfig(max_concurrency=2, rate_limit_per_sec=500.0),
                llm=LLMConfig(provider="offline"),
                db_path=Path(tmp) / "r16m05.db",
                output_dir=Path(tmp),
            )
            runtime = _CollectionRuntime(
                cfg, AnalyticsDatabase(cfg.db_path), client_factory=MockAioTiebaClient
            )
            order: list[str] = []

            async def _run():
                await runtime.start()

                async def fake_drain(loop):
                    order.append("drain")

                async def fake_exit(*args):
                    order.append("gateway")

                runtime._drain_pending = fake_drain  # type: ignore[assignment]
                runtime.gateway = SimpleNamespace(__aexit__=fake_exit)  # type: ignore[assignment]
                await asyncio.wait_for(runtime.aclose(), timeout=10)

            asyncio.run(_run())
            self.assertEqual(order, ["drain", "gateway"])


class TestR16L01NegativeUserId(unittest.TestCase):
    """R16-L01：负 user_id 归一为 0，弱键反查不得被绕过。"""

    def test_negative_uid_merges_to_existing_row(self) -> None:
        tmp, db = _tmp_db()
        try:
            db.upsert_user(UserProfile(user_id=200, portrait="", user_name="bob200"))
            key = db.save_user_dataset(
                UserDataset(profile=UserProfile(user_id=-1, portrait="", user_name="bob200"))
            )
            self.assertEqual(key, "uid:200")
            rows = db.run_readonly_query("SELECT user_key, user_id FROM users")
            self.assertEqual(len(rows), 1)
            self.assertGreaterEqual(rows[0]["user_id"], 0)
        finally:
            tmp.cleanup()

class TestR16ZeroEventRetryClearsCursor(unittest.TestCase):
    """R16-低危①：补抓成功但区间内 0 条回复时也必须刷游标。"""

    def test_zero_event_retry_clears_failed_threads(self) -> None:
        old_ts = _NOW - 400 * 86400

        class _OldReplyClient(_ScanClient):
            async def get_posts(self, tid, pn=1, rn=30, sort=1, with_comments=False, comment_rn=1):
                if self.fail_reply and with_comments:
                    raise RuntimeError("transient")
                return SimpleNamespace(
                    objs=[SimpleNamespace(
                        floor=2,
                        create_time=old_ts,
                        user=SimpleNamespace(portrait="tb.1.old", user_id=9, user_name="old"),
                        comments=[],
                    )],
                    has_more=False,
                    err=None,
                    page=SimpleNamespace(total_page=1),
                )

        with tempfile.TemporaryDirectory() as tmp:
            db = AnalyticsDatabase(Path(tmp) / "zeroevent.db")
            client = _OldReplyClient(total_page=1)
            client.fail_reply = True

            async def _run():
                async with TiebaGateway(
                    TiebaConfig(max_concurrency=2, rate_limit_per_sec=500.0, max_retries=1),
                    client_factory=lambda: client,
                ) as gw:
                    svc = CollectionService(db, gw)
                    await svc.activity_history(
                        "bar", _PERIODS, max_pages=2, max_threads=10, follow_forum_pages=1
                    )
                    run_key = db.list_runs(include_done=True)[0]["run_key"]
                    first = json.loads(db.get_run(run_key)["cursor_json"])
                    client.fail_reply = False
                    client.abort_homepage = True
                    try:
                        await svc.activity_history(
                            "bar", _PERIODS, max_pages=2, max_threads=10, follow_forum_pages=1
                        )
                    except asyncio.CancelledError:
                        pass
                    second = json.loads(db.get_run(run_key)["cursor_json"])
                    return first, second

            first, second = asyncio.run(_run())
            self.assertEqual([item["tid"] for item in first["failed_threads"]], [901])
            self.assertEqual(second["failed_threads"], [])


class TestR16ExponentTruncation(unittest.TestCase):
    """R16-低危②：科学计数法在指数位截断必须判为截断。"""

    def test_exponent_tails_raise(self) -> None:
        inner = chr(123) + chr(34) + "inner" + chr(34) + ": 1}"
        for tail in ("1e", "1e+", "1e-", "1E+"):
            text = (
                chr(123) + chr(34) + "outer" + chr(34) + ": " + inner
                + ", " + chr(34) + "n" + chr(34) + ": " + tail
            )
            with self.assertRaises(ValueError, msg=tail):
                _extract_json_block(text)

if __name__ == "__main__":
    unittest.main()