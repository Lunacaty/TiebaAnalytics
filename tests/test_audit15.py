"""Regression tests for the eleventh audit batch (34 items, C-01..L-09)."""

from __future__ import annotations

import asyncio
import json
import math
import sqlite3
import tempfile
import unittest
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from tieba_analytics.ai.llm_client import _extract_json_block
from tieba_analytics.ai.profiler import _validate_forum_result, _validate_user_result, AIProfiler
from tieba_analytics.analytics.affinity import centrality
from tieba_analytics.analytics.forum_stats import analyze_forum_snapshot
from tieba_analytics.analytics.metrics import shannon_entropy
from tieba_analytics.analytics.user_stats import analyze_user_dataset
from tieba_analytics.collector.cache import CollectionService
from tieba_analytics.collector.concurrency import run_bounded
from tieba_analytics.collector.gateway import TiebaGateway, _PermanentUpstreamError
from tieba_analytics.collector.user_collector import UserCollector
from tieba_analytics.config import AppConfig, LLMConfig, TiebaConfig, load_dotenv
from tieba_analytics.models import (
    FollowForumRecord,
    ForumMemberSample,
    ForumSnapshotMeta,
    UserDataset,
    UserProfile,
    UserRelationRecord,
    UserThreadRecord,
)
from tieba_analytics.reporting.report_generator import _md_block
from tieba_analytics.reporting.charts import plot_forum_level_distribution
from tieba_analytics.cli import _safe_name
from tieba_analytics.reporting.report_generator import _md_block
from tieba_analytics.reporting.charts import plot_forum_level_distribution
from tieba_analytics.cli import _safe_name
from tieba_analytics.storage.database import AnalyticsDatabase

FENCE = chr(96) * 3


def _tmp_db() -> tuple[tempfile.TemporaryDirectory, AnalyticsDatabase]:
    tmp = tempfile.TemporaryDirectory()
    return tmp, AnalyticsDatabase(Path(tmp.name) / "audit15.db")


def _profile(uid: int = 1) -> UserProfile:
    return UserProfile(user_id=uid, portrait="tb.1.u" + str(uid), user_name="u" + str(uid), nick_name="u" + str(uid))


def _sample(uid: int, follows: dict | None = None) -> ForumMemberSample:
    profile = UserProfile(portrait="tb.1.m", user_name="m", nick_name="m")
    records = [
        FollowForumRecord(user_key=profile.canonical_key, fname=name, level=lvl, exp=lvl * 10)
        for name, lvl in (follows or {}).items()
    ]
    return ForumMemberSample(profile=profile, target_forum_level=6, followed_forums=records)


# --------------------------------------------------------------------------- #
# Critical：member_history 续采状态机
# --------------------------------------------------------------------------- #
class _FlakyHistoryClient:
    """15 members across 3 pages; injectable per-member failures and aborts."""

    def __init__(self) -> None:
        self.fail_ids: set[int] = set()
        self.abort_id: int | None = None

    async def __aenter__(self) -> "_FlakyHistoryClient":
        return self

    async def __aexit__(self, *args) -> None:
        return None

    async def get_member_users(self, fname: str, pn: int = 1) -> SimpleNamespace:
        start = (pn - 1) * 5
        end = min(start + 5, 15)
        objs = [SimpleNamespace(portrait="tb.1.hist" + str(i).zfill(3), user_name="hist" + str(i)) for i in range(start, end)]
        return SimpleNamespace(objs=objs, page=SimpleNamespace(total_page=3, has_more=pn < 3))

    async def get_homepage(self, id_, pn: int = 1) -> SimpleNamespace:
        idx = int(str(id_).rsplit("hist", 1)[-1]) if "hist" in str(id_) else int(id_) - 70000
        if self.abort_id is not None and 70000 + idx == self.abort_id:
            raise asyncio.CancelledError()
        return SimpleNamespace(user=SimpleNamespace(user_id=70000 + idx, portrait="tb.1.hist" + str(idx).zfill(3), user_name="hist" + str(idx), gender="male", age=3.0, ip="上海", sign="", post_num=10, thread_num=2, fan_num=5, follow_num=8, forum_num=5, is_vip=False))

    async def get_follow_forums(self, id_, pn: int = 1, rn: int = 50) -> SimpleNamespace:
        idx = int(str(id_).rsplit("hist", 1)[-1]) if "hist" in str(id_) else int(id_) - 70000
        if 70000 + idx in self.fail_ids:
            raise RuntimeError("boom")
        return SimpleNamespace(objs=[], has_more=False, err=None)


class TestC02RetryBatchReplacement(unittest.TestCase):
    """C-02: 续采重跑批次原位替换；多次中断后批次不重复、不丢失。"""

    def test_resume_replaces_and_never_skips(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = AnalyticsDatabase(Path(tmp) / "c02.db")
            client = _FlakyHistoryClient()
            key = "member_history:断层吧|c3|s5|p10|f1"
            partial_key = "partial:run:" + key

            async def _run(fail_ids: set[int], abort_id: int | None):
                client.fail_ids = fail_ids
                client.abort_id = abort_id
                async with TiebaGateway(TiebaConfig(max_concurrency=4, rate_limit_per_sec=200.0), client_factory=lambda: client) as gw:
                    return await CollectionService(db, gw).member_history(
                        "断层吧", cohorts=3, sample_per_cohort=5, max_pages=10, follow_forum_pages=1,
                    )

            # 第 1 次：批次 1 中断 → 断点 [c0]（成员列表倒序，70002 落在批次 2）
            with self.assertRaises(asyncio.CancelledError):
                asyncio.run(_run(set(), 70008))
            partial = db.get_cache(partial_key)
            self.assertEqual(len(json.loads(partial["payload_json"])["cohorts"]), 1)
            # 第 2 次：批次 0/1 完成，批次 2 再次中断 → 断点必须仍是 2 个批次
            #（旧实现会出问题；本用例锁"追加不越界、跳批不发生"）
            with self.assertRaises(asyncio.CancelledError):
                asyncio.run(_run(set(), 70002))
            partial = db.get_cache(partial_key)
            cohorts = json.loads(partial["payload_json"])["cohorts"]
            self.assertEqual(len(cohorts), 2)
            self.assertEqual(cohorts[0]["sampled"], 5)
            # 第 3 次：批次 2 正常续采完结
            ds = asyncio.run(_run(set(), None))
            self.assertEqual(len(ds.cohorts), 3)
            self.assertEqual([c.sampled for c in ds.cohorts], [5, 5, 5])
            self.assertFalse(ds.truncated)
            self.assertIsNotNone(db.get_cache(key))
            self.assertEqual(db.get_run("run:" + key)["status"], "done")


# --------------------------------------------------------------------------- #
# High
# --------------------------------------------------------------------------- #
class TestH02PermanentErrorPassthrough(unittest.TestCase):
    """H-02: 永久上游错误穿透 UserCollector / run_bounded，僵尸断点标记为 failed。"""

    def test_threads_permanent_error_propagates(self) -> None:
        class _BannedClient:
            async def __aenter__(self) -> "_BannedClient":
                return self

            async def __aexit__(self, *args) -> None:
                return None

            async def get_user_threads(self, id_, pn: int = 1):
                return SimpleNamespace(objs=[], err=RuntimeError("该用户已被封禁"))

        async def _inner():
            async with TiebaGateway(TiebaConfig(rate_limit_per_sec=100.0), client_factory=_BannedClient) as gw:
                return await UserCollector(gw).fetch_user_threads("tb.1.x", "tb.1.x", max_pages=2)
        with self.assertRaises(_PermanentUpstreamError):
            asyncio.run(_inner())

    def test_run_bounded_propagates_permanent(self) -> None:
        async def _worker(item):
            raise _PermanentUpstreamError("无权访问")

        async def _inner():
            return await run_bounded([1], _worker, limit=2)
        with self.assertRaises(_PermanentUpstreamError):
            asyncio.run(_inner())

    def test_mark_interrupted_follows_cause_chain(self) -> None:
        tmp, db = _tmp_db()
        try:
            svc = CollectionService(db, None)  # type: ignore[arg-type]
            db.start_run("rk", "member_history", {})
            try:
                raise RuntimeError("关注吧抓取失败（瞬态网络错误）")
            except RuntimeError as wrapped:
                wrapped.__cause__ = _PermanentUpstreamError("吧不存在")
                svc._mark_interrupted("rk", wrapped)
            self.assertEqual(db.get_run("rk")["status"], "failed")
        finally:
            tmp.cleanup()


class TestH03ReverseIdentitySplit(unittest.TestCase):
    """H-03: 强键用户以弱身份再次写入时不再分裂出第二行。"""

    def test_weak_write_folds_into_strong_row(self) -> None:
        tmp, db = _tmp_db()
        try:
            db.upsert_user(_profile(1001))
            db.upsert_user(UserProfile(user_id=1001, portrait="", user_name="u1001"))
            raw = sqlite3.connect(db.db_path)
            try:
                keys = raw.execute("SELECT user_key FROM users").fetchall()
            finally:
                raw.close()
            self.assertEqual(keys, [("tb.1.u1001",)])
            self.assertEqual(db.count_content("users", "u1001"), 1)
        finally:
            tmp.cleanup()


class TestH04AbsorbMergesMetrics(unittest.TestCase):
    """H-04: 主键冲突合并保留旧键下更高的等级与经验。"""

    def test_higher_level_survives_upgrade(self) -> None:
        tmp, db = _tmp_db()
        try:
            db.save_user_dataset(
                UserDataset(
                    profile=UserProfile(user_id=2001, user_name="u2001"),
                    followed_forums=[FollowForumRecord(user_key="uid:2001", fname="python", level=14, exp=35000)],
                )
            )
            db.upsert_user(_profile(2001))
            rows = db.run_readonly_query("SELECT level, exp FROM user_follow_forums WHERE fname = 'python'")
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["level"], 14)
            self.assertEqual(rows[0]["exp"], 35000)
        finally:
            tmp.cleanup()


class TestH05FencedJsonWithThinkClose(unittest.TestCase):
    """H-05: 围栏 JSON 引用闭合思考标签不再被截断劫持到内层子对象。"""

    def test_fenced_json_mentioning_think_close(self) -> None:
        payload = {
            "executive_summary": "讨论了 </think> 标签",
            "discourse_and_style": {"tone_profile": "t", "interaction_pattern": "p", "evidence_quotes": ["</think>"]},
            "score": 1,
        }
        text = FENCE + "json\n" + json.dumps(payload, ensure_ascii=False) + "\n" + FENCE
        self.assertEqual(_extract_json_block(text), payload)

    def test_prefixed_json_mentioning_think_close(self) -> None:
        payload = {"executive_summary": "提到 </think>", "score": 2}
        text = "说明文字提到 </think>\n" + json.dumps(payload, ensure_ascii=False)
        self.assertEqual(_extract_json_block(text), payload)


class TestH06PrefixedJsonWithThinkMention(unittest.TestCase):
    """H-06: JSON 字符串字段引用未闭合 think 文本不再误判为截断推理块。"""

    def test_prefixed_json_mentioning_unclosed_think(self) -> None:
        payload = {"evidence_quotes": ["帖子正文提到 <think 但没有闭合"], "score": 3}
        text = "说明前缀\n" + json.dumps(payload, ensure_ascii=False)
        self.assertEqual(_extract_json_block(text), payload)

    def test_truncated_leading_think_still_raises(self) -> None:
        for text in ("<think\nreasoning {\"a\": 9}", "<think id=1>reasoning {\"a\": 9}"):
            with self.assertRaises(ValueError):
                _extract_json_block(text)


class TestM13FenceAwareExtraction(unittest.TestCase):
    """M-13: 字符串内含围栏且尾注含对象时，返回主对象而非尾注。"""

    def test_inner_fence_and_trailing_note(self) -> None:
        payload = {"a": "code: " + FENCE + "x" + FENCE, "b": 2}
        text = (
            FENCE + "json\n" + json.dumps(payload, ensure_ascii=False)
            + "\n" + FENCE + "\n注：{\"schema\": \"v1\"}"
        )
        self.assertEqual(_extract_json_block(text), payload)


# --------------------------------------------------------------------------- #
# Medium
# --------------------------------------------------------------------------- #
class TestM04HiddenNotDropped(unittest.TestCase):
    """M-04: 未显式 fetched 时 hidden=True 不再被静默丢弃。"""

    def test_hidden_true_survives(self) -> None:
        tmp, db = _tmp_db()
        try:
            db.upsert_user(_profile(4))
            db.upsert_user(UserProfile(user_id=4, follow_forums_hidden=True))
            rows = db.run_readonly_query("SELECT follow_forums_hidden FROM users WHERE user_id = 4")
            self.assertEqual(rows[0]["follow_forums_hidden"], 1)
        finally:
            tmp.cleanup()


class TestM05DatasetUpsertProtective(unittest.TestCase):
    """M-05: 二次采集的空字段/零计数不再覆盖已归档正文与统计值。"""

    def test_blank_text_does_not_erase_archive(self) -> None:
        tmp, db = _tmp_db()
        try:
            ds1 = UserDataset(profile=_profile(1), threads=[UserThreadRecord(user_key="tb.1.u1", tid=1, title="原标题", text="原正文", view_num=10, create_time=1700000000)])
            db.save_user_dataset(ds1)
            ds2 = UserDataset(profile=_profile(1), threads=[UserThreadRecord(user_key="tb.1.u1", tid=1, title="", text="", view_num=0, create_time=0)])
            db.save_user_dataset(ds2)
            rows = db.run_readonly_query("SELECT title, text, view_num, create_time FROM user_threads")
            self.assertEqual(rows[0]["text"], "原正文")
            self.assertEqual(rows[0]["title"], "原标题")
            self.assertEqual(rows[0]["view_num"], 10)
            self.assertEqual(rows[0]["create_time"], 1700000000)
        finally:
            tmp.cleanup()


class TestM06FinishRunClearsPartialCache(unittest.TestCase):
    """M-06: finish_run 清理 partial:{run_key} 断点缓存。"""

    def test_finish_run_drops_partial(self) -> None:
        tmp, db = _tmp_db()
        try:
            db.start_run("r1", "member_history", {})
            db.put_cache("partial:r1", "member_history_partial", {"run": "r1"}, payload=json.dumps({"cohorts": []}))
            db.finish_run("r1")
            self.assertIsNone(db.get_cache("partial:r1"))
        finally:
            tmp.cleanup()


class TestM07RelationDedup(unittest.TestCase):
    """M-07: 同一对象弱形态旧行在强形态写入时被清理。"""

    def test_strong_write_replaces_weak_row(self) -> None:
        tmp, db = _tmp_db()
        try:
            p = _profile(9)
            ds2 = UserDataset(profile=p, followings=[
                UserRelationRecord(user_key=p.canonical_key, target_user_id=555, target_portrait="", target_name="bob", relation_type="following"),
            ])
            db.save_user_dataset(ds2)
            ds3 = UserDataset(profile=p, followings=[
                UserRelationRecord(user_key=p.canonical_key, target_user_id=555, target_portrait="tb.1.bob", target_name="bob", relation_type="following"),
            ])
            db.save_user_dataset(ds3)
            rows = db.run_readonly_query("SELECT target_portrait FROM user_relations WHERE target_user_id = 555")
            self.assertEqual([r["target_portrait"] for r in rows], ["tb.1.bob"])
        finally:
            tmp.cleanup()


class TestM08ConfigFallback(unittest.TestCase):
    """M-08: TiebaConfig 越界环境变量回退默认值而非截断。"""

    def test_zero_timeout_falls_back(self) -> None:
        self.assertEqual(TiebaConfig(request_timeout=0.0).request_timeout, 15.0)
        # 0 现在明确表示「不限速」（见 config.py 注释），不再回退到默认值；
        # 负值仍然回退，避免误传负数时变成另一种语义。
        self.assertEqual(TiebaConfig(rate_limit_per_sec=0.0).rate_limit_per_sec, 0.0)
        self.assertEqual(TiebaConfig(rate_limit_per_sec=-1.0).rate_limit_per_sec, 40.0)
        env = {"TIEBA_REQUEST_TIMEOUT": "0"}
        with patch.dict("os.environ", env):
            cfg = AppConfig.from_env("/nonexistent/.env")
        self.assertEqual(cfg.tieba.request_timeout, 15.0)


class TestM09SingleQuoteLiteral(unittest.TestCase):
    """M-09: 单引号字面量不做反斜杠转义。"""

    def test_backslashes_preserved(self) -> None:
        import os

        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text("TIEBA_DB_PATH='C:\\Users\\foo\\bar'\n", encoding="utf-8")
            os.environ.pop("TIEBA_DB_PATH", None)
            try:
                load_dotenv(env_path)
                self.assertEqual(os.environ["TIEBA_DB_PATH"], "C:\\Users\\foo\\bar")
            finally:
                os.environ.pop("TIEBA_DB_PATH", None)


class TestM10FtsEqualLengthDrift(unittest.TestCase):
    """M-10: 等长文本漂移触发 FTS 重建。"""

    def test_equal_length_drift_rebuilds(self) -> None:
        tmp, db = _tmp_db()
        try:
            db.save_user_dataset(UserDataset(profile=UserProfile(user_id=1, portrait="tb.1.a", user_name="a", nick_name="AAA"), threads=[]))
            raw = sqlite3.connect(db.db_path)
            try:
                raw.execute("UPDATE users SET nick_name = 'BBB'")
                raw.commit()
            finally:
                raw.close()
            # _FTS_CHECKED 是进程级缓存：清除以模拟新进程首次打开。
            from tieba_analytics.storage import database as _db_mod

            _db_mod._FTS_CHECKED.clear()
            db2 = AnalyticsDatabase(db.db_path)
            rows = db2.run_readonly_query("SELECT user_key FROM users_fts WHERE users_fts MATCH 'BBB'")
            self.assertEqual(len(rows), 1)
        finally:
            tmp.cleanup()


class TestM11EntropyUnderflow(unittest.TestCase):
    """M-11: 跨度极大的输入不再被 NaN 吞成 0。"""

    def test_extreme_span_entropy(self) -> None:
        self.assertAlmostEqual(shannon_entropy([1e-200, 1e200, 1e200]), 1.0, places=6)


class TestM12CentralityDegenerateEigenspace(unittest.TestCase):
    """M-12: 同谱不连通分量的特征向量中心度不再失真为 1.0 vs 0.0。"""

    def test_disjoint_equal_components(self) -> None:
        weights = np.array([
            [0.0, 0.8, 0.0, 0.0],
            [0.8, 0.0, 0.0, 0.0],
            [0.0, 0.0, 0.0, 0.8],
            [0.0, 0.0, 0.8, 0.0],
        ])
        rows = centrality(weights, ["A", "B", "C", "D"])
        by_name = {r.forum: r.eigenvector for r in rows}
        self.assertGreater(by_name["A"], 0.0)
        self.assertAlmostEqual(by_name["A"], by_name["C"], places=6)
        self.assertAlmostEqual(by_name["B"], by_name["D"], places=6)


class TestM15SafeNameByteBudget(unittest.TestCase):
    """M-15: 长中文名按 UTF-8 字节截断，不超 Linux NAME_MAX。"""

    def test_long_chinese_name_truncated_by_bytes(self) -> None:
        name = _safe_name("吧" * 120)
        self.assertLessEqual(len(name.encode("utf-8")), 180)
        self.assertTrue(name)


# --------------------------------------------------------------------------- #
# Low
# --------------------------------------------------------------------------- #
class TestL01DeleteUserNullLevel(unittest.TestCase):
    """L-01: level_to_valid 为 NULL 的快照不再让 delete_user 回滚。"""

    def test_delete_user_with_null_level_to_valid(self) -> None:
        tmp, db = _tmp_db()
        try:
            meta = ForumSnapshotMeta(snapshot_id="s1", forum_name="吧", sampling_strategy="member_list", level_to_valid=4)
            db.save_forum_snapshot(meta, [_sample(1, {"X": 8})])
            raw = sqlite3.connect(db.db_path)
            try:
                raw.execute("UPDATE forum_snapshots SET level_to_valid = NULL")
                raw.commit()
            finally:
                raw.close()
            self.assertTrue(db.delete_user("tb.1.m"))
        finally:
            tmp.cleanup()


class TestL02IdentityGuards(unittest.TestCase):
    """L-02: 空白 portrait / 非正 user_id 不构成身份。"""

    def test_blank_and_negative_rejected(self) -> None:
        p = UserProfile(portrait="   ", user_id=0, user_name="  ")
        self.assertFalse(p.has_identity)
        with self.assertRaises(ValueError):
            p.canonical_key
        p2 = UserProfile(user_id=-5)
        self.assertFalse(p2.has_identity)
        self.assertTrue(UserProfile(portrait=" tb.1.x ", user_id=0).has_identity)


class TestL03TemperatureUpperBound(unittest.TestCase):
    """L-03: temperature 超过 2.0 回退默认值。"""

    def test_temperature_999_falls_back(self) -> None:
        self.assertEqual(LLMConfig(temperature=999.0).temperature, 0.2)
        self.assertEqual(LLMConfig(temperature=1.5).temperature, 1.5)


class TestL04RequiredStringLists(unittest.TestCase):
    """L-04: 漏输出 evidence_quotes / research_hypotheses 触发校验失败。"""

    @staticmethod
    def _user_base() -> dict:
        return {
            "executive_summary": "s",
            "community_role": "r",
            "temporal_behavior_insight": "t",
            "social_capital_assessment": "c",
            "discourse_and_style": {"tone_profile": "a", "interaction_pattern": "b"},
            "interest_clusters": [{"cluster": "c", "intensity": "i", "interpretation": "x", "evidence_forums": ["A"]}],
            "methodological_limitations": ["m"],
            "confidence_score": 0.5,
        }

    def test_user_missing_evidence_quotes_rejected(self) -> None:
        with self.assertRaises(ValueError):
            _validate_user_result(self._user_base())

    def test_user_full_payload_passes(self) -> None:
        payload = self._user_base()
        payload["discourse_and_style"]["evidence_quotes"] = ["q"]
        _validate_user_result(payload)

    def test_forum_missing_hypotheses_rejected(self) -> None:
        payload = {
            "executive_summary": "s",
            "structural_diversity_assessment": "a",
            "stratification_and_geography": "b",
            "methodological_caveats": ["c"],
            "subculture_clusters": [{"cluster_name": "x", "representative_forums": ["A"], "statistical_basis": "s"}],
        }
        with self.assertRaises(ValueError):
            _validate_forum_result(payload)


class TestL05BaselineBurstinessSentinel(unittest.TestCase):
    """L-05: 样本不足时不再把哨兵值 B=0 解读为泊松分布。"""

    def test_empty_dataset_reports_insufficient(self) -> None:
        ds = UserDataset(profile=UserProfile(portrait="tb.1.x", user_name="x"))
        report = analyze_user_dataset(ds)
        out = AIProfiler._baseline_user_portrait(ds, report)
        self.assertIn("无法评估", out["temporal_behavior_insight"])
        self.assertNotIn("泊松", out["temporal_behavior_insight"])


class TestL07MdBlockBareMarkers(unittest.TestCase):
    """L-07: 无空格的 # / * / 1. 行被转义。"""

    def test_bare_markers_escaped(self) -> None:
        bs = chr(92)
        for marker in ("#", "###", "*", "+"):
            self.assertEqual(_md_block(marker), bs + marker, marker)
        self.assertEqual(_md_block("1."), "1" + bs + ".")


class TestL08ChartMissingMean(unittest.TestCase):
    """L-08: target_level_stats 缺 mean 键时不再抛 KeyError。"""

    def test_missing_mean_key(self) -> None:
        meta = ForumSnapshotMeta("s", "吧", sampling_strategy="member_list", level_to_valid=1, total_sampled_users=1, valid_users=1)
        report = analyze_forum_snapshot(meta, [_sample(1, {"X": 8})])
        report.target_level_stats = {}
        out = plot_forum_level_distribution(report)
        # _fig_to_b64 返回裸 base64 PNG（无 data: 前缀）
        self.assertTrue(out.startswith("iVBORw0KGgo"))


if __name__ == "__main__":
    unittest.main()
