"""Regression tests for the fourteenth audit batch (12 items, H-01..L-02)."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import httpx

from tieba_analytics.api.app import create_app
from tieba_analytics.analytics.user_stats import analyze_user_dataset
from tieba_analytics.collector.activity_history import ActivityPeriod, ForumActivityHistoryCollector
from tieba_analytics.collector.cache import CollectionService
from tieba_analytics.collector.gateway import TiebaGateway, _PermanentUpstreamError
from tieba_analytics.collector.history_collector import ForumHistoryCollector
from tieba_analytics.collector.user_collector import UserCollector
from tieba_analytics.config import AppConfig, LLMConfig, TiebaConfig
from tieba_analytics.models import (
    ForumMemberSample,
    UserDataset,
    UserPostRecord,
    UserProfile,
    UserRelationRecord,
)
from tieba_analytics.storage.database import AnalyticsDatabase

from tests.mock_aiotieba import MockAioTiebaClient

NOW = int(time.time())
PERIODS = [ActivityPeriod("P", NOW - 7 * 86400, NOW)]


def _tmp_db(name: str):
    tmp = tempfile.TemporaryDirectory()
    return tmp, AnalyticsDatabase(Path(tmp.name) / name)


class _BannedClient:
    """2 members, one of which is banned upstream (soft error object)."""

    def __init__(self, total: int = 2, banned: int = 1) -> None:
        self.total = total
        self.banned = banned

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
        if idx == self.banned:
            return SimpleNamespace(objs=[], has_more=False, err=RuntimeError("该用户已被封禁"))
        return SimpleNamespace(objs=[], has_more=False, err=None)


class TestH01PermanentErrorsDoNotStall(unittest.TestCase):
    """H-01: 封禁成员 / 已删帖子不得让历史采集卡在 running。"""

    def test_member_history_with_banned_member_completes(self) -> None:
        tmp, db = _tmp_db("h01a.db")
        try:
            async def _run():
                async with TiebaGateway(
                    TiebaConfig(max_concurrency=2, rate_limit_per_sec=500.0),
                    client_factory=lambda: _BannedClient(2, 1),
                ) as gw:
                    return await CollectionService(db, gw).member_history(
                        "bar", cohorts=2, sample_per_cohort=1, max_pages=10, follow_forum_pages=1
                    )

            dataset = asyncio.run(_run())
            self.assertFalse(dataset.truncated)
            run_key = db.list_runs(include_done=True)[0]["run_key"]
            self.assertEqual(db.get_run(run_key)["status"], "done")
            self.assertIsNotNone(db.get_cache("member_history:bar|c2|s1|p10|f1"))
            hidden = [s for c in dataset.cohorts for s in c.samples if s.privacy_hidden]
            self.assertTrue(hidden)
        finally:
            tmp.cleanup()


class _DeletedThreadClient:
    """One thread whose replies answer with a permanent soft error."""

    def __init__(self) -> None:
        self.banned = {"tb.1.banned"}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args) -> None:
        return None

    async def get_threads(self, fname, pn=1, rn=30, sort=1):
        t1 = SimpleNamespace(
            tid=901, reply_num=1, last_time=NOW - 3600, create_time=NOW - 3600,
            is_top=False,
            user=SimpleNamespace(portrait="tb.1.deleted", user_id=5, user_name="d"),
        )
        t2 = SimpleNamespace(
            tid=902, reply_num=0, last_time=NOW - 3600, create_time=NOW - 3600,
            is_top=False,
            user=SimpleNamespace(portrait="tb.1.banned", user_id=6, user_name="b"),
        )
        return SimpleNamespace(
            objs=[t1, t2], page=SimpleNamespace(total_page=1), err=None, has_more=False
        )

    async def get_posts(self, tid, pn=1, rn=30, sort=1, with_comments=False, comment_rn=1):
        return SimpleNamespace(
            objs=[], has_more=False, err=RuntimeError("帖子不存在"),
            page=SimpleNamespace(total_page=1),
        )

    async def get_homepage(self, id_, pn=1):
        return SimpleNamespace(user=SimpleNamespace(
            user_id=1, portrait=str(id_), user_name="x", gender="male", age=3.0,
            ip="y", sign="", post_num=1, thread_num=1, fan_num=1, follow_num=1,
            forum_num=1, is_vip=False,
        ))

    async def get_follow_forums(self, id_, pn=1, rn=50):
        if str(id_) in self.banned:
            return SimpleNamespace(objs=[], has_more=False, err=RuntimeError("该用户已被封禁"))
        return SimpleNamespace(objs=[], has_more=False, err=None)


class TestH01ActivityPermanentErrors(unittest.TestCase):
    """H-01: 已删帖子 + 封禁用户不得阻止覆盖区间登记。"""

    def test_activity_history_with_permanent_errors_completes(self) -> None:
        tmp, db = _tmp_db("h01b.db")
        try:
            async def _run():
                async with TiebaGateway(
                    TiebaConfig(max_concurrency=2, rate_limit_per_sec=500.0),
                    client_factory=_DeletedThreadClient,
                ) as gw:
                    return await CollectionService(db, gw).activity_history(
                        "bar", PERIODS, max_pages=2, max_threads=10, follow_forum_pages=1
                    )

            dataset = asyncio.run(_run())
            self.assertFalse(dataset.truncated)
            run_key = db.list_runs(include_done=True)[0]["run_key"]
            self.assertEqual(db.get_run(run_key)["status"], "done")
            cov = db.run_readonly_query("SELECT COUNT(*) AS n FROM activity_coverage_ranges")
            self.assertEqual(cov[0]["n"], 1)
        finally:
            tmp.cleanup()


class _PcFallbackClient:
    """App endpoint returns empty; PC fallback answers a permanent error."""

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args) -> None:
        return None

    async def get_follow_forums(self, id_, pn=1, rn=50):
        return SimpleNamespace(objs=[], has_more=False, err=None)

    async def get_follow_forums_pc(self, id_, pn=1, rn=50):
        return SimpleNamespace(objs=[], has_more=False, err=RuntimeError("该用户已被封禁"))


class TestH02PcFallbackPermanentError(unittest.TestCase):
    """H-02: PC 回退分支必须放行 _PermanentUpstreamError。"""

    def test_pc_fallback_propagates_permanent(self) -> None:
        async def _run():
            async with TiebaGateway(
                TiebaConfig(max_concurrency=2, rate_limit_per_sec=500.0),
                client_factory=_PcFallbackClient,
            ) as gw:
                return await UserCollector(gw).fetch_follow_forums(
                    "tb.1.x", "tb.1.x", max_pages=2
                )

        with self.assertRaises(_PermanentUpstreamError):
            asyncio.run(_run())
class TestH03CrossLoopDoesNotStealRuntime(unittest.TestCase):
    """H-03: 跨事件循环请求不得关闭仍在服务活跃请求的 runtime。"""

    def test_two_loops_concurrent_requests_both_succeed(self) -> None:
        class _SlowClient(MockAioTiebaClient):
            async def get_member_users(self, *args, **kwargs):
                await asyncio.sleep(0.25)
                return await super().get_member_users(*args, **kwargs)

        with tempfile.TemporaryDirectory() as tmp:
            cfg = AppConfig(
                tieba=TiebaConfig(max_concurrency=8, rate_limit_per_sec=500.0),
                llm=LLMConfig(provider="offline"),
                db_path=Path(tmp) / "h03.db",
                output_dir=Path(tmp),
            )
            app = create_app(cfg, client_factory=_SlowClient)
            results: dict[str, object] = {}

            def _call(key: str) -> None:
                async def _one() -> int:
                    transport = httpx.ASGITransport(app=app)
                    async with httpx.AsyncClient(
                        transport=transport, base_url="http://t", timeout=30
                    ) as client:
                        response = await client.post(
                            "/api/v1/collect/forum",
                            json={"forum_name": "显卡", "pages": 1, "max_members": 40},
                        )
                        return response.status_code

                try:
                    results[key] = asyncio.run(_one())
                except BaseException as exc:  # noqa: BLE001
                    results[key] = type(exc).__name__

            first = threading.Thread(target=_call, args=("A",))
            second = threading.Thread(target=_call, args=("B",))
            first.start()
            time.sleep(0.08)
            second.start()
            first.join()
            second.join()
            self.assertEqual(results, {"A": 200, "B": 200})


class TestH04ReadonlyAllocationLimit(unittest.TestCase):
    """H-04: 只读 SQL 必须限制单值规模，拦住 zeroblob DoS。"""

    def test_zeroblob_is_rejected_fast(self) -> None:
        tmp, db = _tmp_db("h04.db")
        try:
            started = time.monotonic()
            with self.assertRaises((ValueError, MemoryError)):
                db.run_readonly_query("SELECT zeroblob(1000000000) AS z")
            self.assertLess(time.monotonic() - started, 5.0)
            # 正常查询不受影响
            self.assertEqual(db.run_readonly_query("SELECT 1 AS x"), [{"x": 1}])
            db.upsert_user(UserProfile(user_id=1, portrait="tb.1.p", user_name="p"))
            rows = db.run_readonly_query("SELECT user_key FROM users LIMIT 1")
            self.assertEqual(rows, [{"user_key": "tb.1.p"}])
        finally:
            tmp.cleanup()


class _WeakIdentityClient(_DeletedThreadClient):
    """Homepage answers without a portrait; threads fail to interrupt the run."""

    async def get_homepage(self, id_, pn=1):
        return SimpleNamespace(user=SimpleNamespace(
            user_id=42, portrait="", user_name="zhangsan", gender="male", age=3.0,
            ip="y", sign="", post_num=1, thread_num=1, fan_num=1, follow_num=1,
            forum_num=1, is_vip=False,
        ))

    async def get_user_info(self, id_, pn=1):
        return SimpleNamespace(user=None, err=None)

    async def tieba_uid2user_info(self, uid, pn=1):
        return SimpleNamespace(user=None, err=None)

    async def get_user_threads(self, id_, pn=1, rn=30):
        raise RuntimeError("transient")

    async def get_user_posts(self, id_, pn=1, rn=30):
        return SimpleNamespace(objs=[], has_more=False, err=None)

    async def get_follows(self, id_, pn=1, rn=30):
        return SimpleNamespace(objs=[], has_more=False, err=None)

    async def get_fans(self, id_, pn=1, rn=30):
        return SimpleNamespace(objs=[], has_more=False, err=None)


class TestM01ResumeCursorResolvedKey(unittest.TestCase):
    """M-01: _on_update 游标必须记录解析后的强键，续采才能载入进度。"""

    def test_cursor_uses_resolved_key(self) -> None:
        tmp, db = _tmp_db("m01.db")
        try:
            db.upsert_user(UserProfile(user_id=42, portrait="tb.1.strong", user_name="zhangsan"))

            async def _run():
                async with TiebaGateway(
                    TiebaConfig(max_concurrency=2, rate_limit_per_sec=500.0, max_retries=1),
                    client_factory=_WeakIdentityClient,
                ) as gw:
                    try:
                        await CollectionService(db, gw).user_dataset(
                            42, thread_pages=1, post_pages=1, follow_forum_pages=1
                        )
                    except BaseException:  # noqa: BLE001 - 采集被中断即可
                        pass

            asyncio.run(_run())
            run_key = db.list_runs(include_done=True)[0]["run_key"]
            cursor = json.loads(db.get_run(run_key)["cursor_json"])
            self.assertEqual(cursor.get("user_key"), "tb.1.strong")
            # 游标键必须可直接载入，否则续采会 KeyError 丢弃进度
            self.assertIsNotNone(db.load_user_dataset("tb.1.strong"))
        finally:
            tmp.cleanup()


class TestM02AbsorbPreservesPostIds(unittest.TestCase):
    """M-02: 旧弱键的 0 值不得覆盖强键行已有的 tid/fid。"""

    def test_absorb_keeps_positive_ids(self) -> None:
        tmp, db = _tmp_db("m02.db")
        try:
            db.save_user_dataset(UserDataset(
                profile=UserProfile(portrait="tb.1.strong", user_name="s"),
                posts=[UserPostRecord(user_key="tb.1.strong", pid=100, tid=999, fid=888, text="body")],
            ))
            db.save_user_dataset(UserDataset(
                profile=UserProfile(user_id=10, portrait="", user_name="weak"),
                posts=[UserPostRecord(user_key="uid:10", pid=100, tid=0, fid=0)],
            ))
            db.upsert_user(UserProfile(portrait="tb.1.strong", user_id=10, user_name="s"))
            rows = db.run_readonly_query("SELECT tid, fid FROM user_posts WHERE pid = 100")
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["tid"], 999)
            self.assertEqual(rows[0]["fid"], 888)
        finally:
            tmp.cleanup()


class TestM03BlankPortraitNoCollision(unittest.TestCase):
    """M-03: 空白 target_portrait 不得把不同 uid 折叠成同一实体。"""

    def test_two_uids_stay_distinct(self) -> None:
        profile = UserProfile(portrait="tb.1.me", user_name="me")
        dataset = UserDataset(profile=profile, followings=[
            UserRelationRecord(user_key=profile.canonical_key, target_user_id=42,
                               target_portrait="   ", target_name="a", relation_type="following"),
            UserRelationRecord(user_key=profile.canonical_key, target_user_id=99,
                               target_portrait="   ", target_name="b", relation_type="following"),
        ])
        report = analyze_user_dataset(dataset)
        self.assertEqual(report.following_count, 2)


class _OneThreadClient(_DeletedThreadClient):
    """Single thread; reply page permanently unavailable."""

    async def get_threads(self, fname, pn=1, rn=30, sort=1):
        return SimpleNamespace(
            objs=[SimpleNamespace(
                tid=901, reply_num=1, last_time=NOW - 3600, create_time=NOW - 3600,
                is_top=False,
                user=SimpleNamespace(portrait="tb.1.op", user_id=1, user_name="op"),
            )],
            page=SimpleNamespace(total_page=1),
            err=None,
            has_more=False,
        )

    async def get_posts(self, tid, pn=1, rn=30, sort=1, with_comments=False, comment_rn=1):
        if with_comments:
            raise RuntimeError("transient")
        return SimpleNamespace(objs=[], has_more=False, err=None, page=SimpleNamespace(total_page=1))


class TestL02NoFalseThreadBudgetReason(unittest.TestCase):
    """L-02: 恰好用满线程预算时不得把截断原因误报为「线程预算」。"""

    def test_reason_omits_thread_budget(self) -> None:
        tmp, db = _tmp_db("l02.db")
        try:
            async def _run():
                async with TiebaGateway(
                    TiebaConfig(max_concurrency=2, rate_limit_per_sec=500.0, max_retries=1),
                    client_factory=_OneThreadClient,
                ) as gw:
                    return await CollectionService(db, gw).activity_history(
                        "bar", PERIODS, max_pages=2, max_threads=1, follow_forum_pages=1
                    )

            dataset = asyncio.run(_run())
            self.assertNotIn("线程预算", dataset.note)
            self.assertIn("回复抓取失败", dataset.note)
        finally:
            tmp.cleanup()


class _AliasClient:
    """线程作者是「他人」，uid:100 只在稍后由 homepage 解析成完整身份。

    这正是 N-02 的场景：弱键续采样本（un:alice）与本轮解析出的强键样本
    （tb.1.aaa）指向同一人，但 store 条目一开始不知道这个关联。
    """

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args) -> None:
        return None

    async def get_threads(self, fname, pn=1, rn=30, sort=1):
        return SimpleNamespace(
            objs=[SimpleNamespace(
                tid=901, reply_num=0, last_time=NOW - 3600, create_time=NOW - 3600,
                is_top=False,
                user=SimpleNamespace(portrait="tb.1.other", user_id=777, user_name="other"),
            )],
            page=SimpleNamespace(total_page=1),
            err=None,
            has_more=False,
        )

    async def get_posts(self, tid, pn=1, rn=30, sort=1, with_comments=False, comment_rn=1):
        return SimpleNamespace(
            objs=[], has_more=False, err=None, page=SimpleNamespace(total_page=1)
        )

    async def get_homepage(self, id_, pn=1):
        if str(id_) == "100":
            return SimpleNamespace(user=SimpleNamespace(
                user_id=100, portrait="tb.1.aaa", user_name="alice", gender="male",
                age=3.0, ip="y", sign="", post_num=1, thread_num=1, fan_num=1,
                follow_num=1, forum_num=1, is_vip=False,
            ))
        return SimpleNamespace(user=SimpleNamespace(
            user_id=777, portrait="tb.1.other", user_name="other", gender="male",
            age=3.0, ip="y", sign="", post_num=1, thread_num=1, fan_num=1,
            follow_num=1, forum_num=1, is_vip=False,
        ))

    async def get_follow_forums(self, id_, pn=1, rn=50):
        # 非空列表：空列表会被既有语义判为 privacy_hidden，掩盖 N-02 的择优场景。
        return SimpleNamespace(
            objs=[SimpleNamespace(fname="Python", fid=1, level=5, exp=50)],
            has_more=False,
            err=None,
        )


class TestM04CohortDedupedAfterNormalization(unittest.TestCase):
    """M-04: 别名归一后 cohort.samples 必须去重（sampled <= member_count）。"""

    def test_weak_and_strong_sample_collapse(self) -> None:
        prior = [{
            "user_key": "uid:100", "user_id": 100, "portrait": "", "user_name": "",
            "ts": NOW - 3600, "kind": "thread",
        }]
        existing = [[ForumMemberSample(
            profile=UserProfile(user_name="alice"), target_forum_level=0,
        )]]

        async def _run():
            async with TiebaGateway(
                TiebaConfig(max_concurrency=2, rate_limit_per_sec=500.0),
                client_factory=_AliasClient,
            ) as gw:
                collector = ForumActivityHistoryCollector(gw)
                return await collector.collect_forum_activity_history(
                    "bar",
                    PERIODS,
                    max_pages=2,
                    max_threads=10,
                    follow_forum_pages=1,
                    prior_events=prior,
                    existing_samples_by_period=existing,
                )

        dataset = asyncio.run(_run())
        cohort = dataset.cohorts[0]
        self.assertLessEqual(cohort.sampled, cohort.member_count)
        # N-02：同一人只保留一条样本，且必须是本轮解析出的强键样本（带关注列表），
        # 而不是续采遗留的弱键空样本。
        keys = [s.profile.canonical_key for s in cohort.samples]
        self.assertNotIn("un:alice", keys)
        alice = [s for s in cohort.samples if s.profile.canonical_key == "tb.1.aaa"]
        self.assertEqual(len(alice), 1)
        self.assertEqual(len(alice[0].followed_forums), 1)


class TestM05RemapKeepsIdentity(unittest.TestCase):
    """M-05: 事件重映射不得抹掉旧行已有的 user_id/user_name。"""

    def test_identity_fields_survive_remap(self) -> None:
        tmp, db = _tmp_db("m05.db")
        try:
            with db._connect() as conn:
                conn.execute(
                    "INSERT INTO activity_events "
                    "(forum_name, user_key, user_id, portrait, user_name, ts, kind) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    ("bar", "uid:100", 100, "", "alice", 1700000000, "post"),
                )
            db.remap_activity_user_keys(
                "bar",
                {"uid:100": {"user_key": "tb.1.aaa", "user_id": 0, "portrait": "", "user_name": ""}},
            )
            rows = db.run_readonly_query(
                "SELECT user_key, user_id, user_name FROM activity_events"
            )
            self.assertEqual(rows[0]["user_key"], "tb.1.aaa")
            self.assertEqual(rows[0]["user_id"], 100)
            self.assertEqual(rows[0]["user_name"], "alice")
        finally:
            tmp.cleanup()


class TestM06AbsorbDedupesRelations(unittest.TestCase):
    """M-06: 身份吸收后同一对象的强弱形态关系边必须只剩一条。"""

    def test_weak_edge_removed_after_absorb(self) -> None:
        tmp, db = _tmp_db("m06.db")
        try:
            db.save_user_dataset(UserDataset(
                profile=UserProfile(portrait="tb.1.s", user_id=7, user_name="s"),
                followings=[UserRelationRecord(
                    user_key="tb.1.s", target_user_id=500, target_portrait="tb.1.t500",
                    target_name="t", relation_type="following",
                )],
            ))
            db.save_user_dataset(UserDataset(
                profile=UserProfile(user_id=7, portrait="", user_name="s2"),
                followings=[UserRelationRecord(
                    user_key="uid:7", target_user_id=500, target_portrait="",
                    target_name="t", relation_type="following",
                )],
            ))
            rows = db.run_readonly_query(
                "SELECT target_portrait, target_user_id FROM user_relations"
            )
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["target_portrait"], "tb.1.t500")
        finally:
            tmp.cleanup()


class TestL01BlankPortraitMemberSkipped(unittest.TestCase):
    """L-01: 空白 portrait 成员必须在抽样池就被过滤，不计为失败。"""

    def test_blank_member_does_not_truncate(self) -> None:
        class _BlankClient(_BannedClient):
            async def get_member_users(self, fname, pn=1, rn=30):
                if pn > 1:
                    return SimpleNamespace(objs=[], page=SimpleNamespace(total_page=1), err=None)
                objs = [
                    SimpleNamespace(portrait="   ", user_name="  ", level=6),
                    SimpleNamespace(portrait="tb.1.m0", user_name="m0", level=6),
                ]
                return SimpleNamespace(objs=objs, page=SimpleNamespace(total_page=1), err=None)

        tmp, db = _tmp_db("l01.db")
        try:
            async def _run():
                async with TiebaGateway(
                    TiebaConfig(max_concurrency=2, rate_limit_per_sec=500.0),
                    client_factory=_BlankClient,
                ) as gw:
                    return await CollectionService(db, gw).member_history(
                        "bar", cohorts=1, sample_per_cohort=5, max_pages=10, follow_forum_pages=1
                    )

            dataset = asyncio.run(_run())
            self.assertFalse(dataset.truncated)
        finally:
            tmp.cleanup()


class TestN01SharedSoftErrorKeywords(unittest.TestCase):
    """N-01: 首页软错误关键词必须与网关一致，否则会记成「公开 0 关注」。"""

    def test_denied_and_missing_are_hidden(self) -> None:
        for message in ("无权查看该用户关注列表", "user not exist", "已开启隐私保护"):
            class _DenyClient:
                def __init__(self, msg: str) -> None:
                    self.msg = msg

                async def __aenter__(self):
                    return self

                async def __aexit__(self, *args) -> None:
                    return None

                async def get_follow_forums(self, id_, pn=1, rn=50):
                    return SimpleNamespace(objs=[], has_more=False, err=RuntimeError(self.msg))

            async def _run(msg: str = message):
                async with TiebaGateway(
                    TiebaConfig(max_concurrency=2, rate_limit_per_sec=500.0),
                    client_factory=lambda: _DenyClient(msg),
                ) as gw:
                    return await UserCollector(gw).fetch_follow_forums(
                        "tb.1.x", "tb.1.x", max_pages=2
                    )

            records, hidden = asyncio.run(_run())
            self.assertEqual(records, [], message)
            self.assertTrue(hidden, message)


class TestN03BlankPortraitKeepsName(unittest.TestCase):
    """N-03: 空白 portrait + 有效 user_name 的成员不得在抽样池被丢弃。"""

    def test_member_kept_by_user_name(self) -> None:
        members = [
            SimpleNamespace(portrait="   ", user_name="alice", level=6),
            SimpleNamespace(portrait="tb.1.bob", user_name="bob", level=6),
        ]

        async def _run():
            async with TiebaGateway(TiebaConfig(), client_factory=_BannedClient) as gw:
                collector = ForumHistoryCollector(gw)
                return collector._ordered_members({1: members}, 1)

        ordered = asyncio.run(_run())
        names = [getattr(member, "user_name", "") for member in ordered]
        self.assertIn("alice", names)
        self.assertIn("bob", names)


class TestN04RemapMergesOnConflict(unittest.TestCase):
    """N-04: 目标行已存在时也必须合并旧行的身份字段。"""

    def test_conflict_merges_identity(self) -> None:
        tmp, db = _tmp_db("n04.db")
        try:
            with db._connect() as conn:
                conn.execute(
                    "INSERT INTO activity_events "
                    "(forum_name, user_key, user_id, portrait, user_name, ts, kind) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    ("bar", "tb.1.aaa", 0, "", "", 1700000000, "post"),
                )
                conn.execute(
                    "INSERT INTO activity_events "
                    "(forum_name, user_key, user_id, portrait, user_name, ts, kind) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    ("bar", "uid:100", 100, "", "alice", 1700000000, "post"),
                )
            db.remap_activity_user_keys(
                "bar",
                {"uid:100": {"user_key": "tb.1.aaa", "user_id": 0, "portrait": "", "user_name": ""}},
            )
            rows = db.run_readonly_query(
                "SELECT user_key, user_id, user_name FROM activity_events"
            )
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["user_key"], "tb.1.aaa")
            self.assertEqual(rows[0]["user_id"], 100)
            self.assertEqual(rows[0]["user_name"], "alice")
        finally:
            tmp.cleanup()

class TestR301CloseQuietlyCancellation(unittest.TestCase):
    """R3-01: 清理必须做完，但 CancelledError 必须在结束后重新抛出。"""

    @staticmethod
    def _item(log: list[str], name: str, exc: BaseException | None = None):
        class _Runtime:
            async def aclose(self) -> None:
                log.append(name)
                if exc is not None:
                    raise exc

        return _Runtime()

    def test_cancel_is_reraised_after_all_closed(self) -> None:
        from tieba_analytics.api.app import _close_quietly

        log: list[str] = []
        first = self._item(log, "first", asyncio.CancelledError())
        second = self._item(log, "second")

        async def _run():
            await _close_quietly([first, second])

        with self.assertRaises(asyncio.CancelledError):
            asyncio.run(_run())
        # 取消不得跳过后续清理
        self.assertEqual(log, ["first", "second"])

    def test_plain_error_is_logged_not_raised(self) -> None:
        from tieba_analytics.api.app import _close_quietly

        log: list[str] = []
        first = self._item(log, "first", RuntimeError("boom"))
        second = self._item(log, "second")

        async def _run():
            await _close_quietly([first, second])

        asyncio.run(_run())  # 不得抛出
        self.assertEqual(log, ["first", "second"])

    def test_empty_list_is_noop(self) -> None:
        from tieba_analytics.api.app import _close_quietly

        async def _run():
            await _close_quietly([])

        asyncio.run(_run())

if __name__ == "__main__":
    unittest.main()