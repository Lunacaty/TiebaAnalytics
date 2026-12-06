"""Smoke tests for the archive REST endpoints."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
import sys

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from fastapi.testclient import TestClient

from tieba_analytics.api.app import create_app
from tieba_analytics.config import AppConfig, LLMConfig, TiebaConfig
from tieba_analytics.storage.database import AnalyticsDatabase

from tests.test_archive import _seed


class TestArchiveApi(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        self.cfg = AppConfig(
            tieba=TiebaConfig(max_concurrency=4, rate_limit_per_sec=100.0),
            llm=LLMConfig(provider="offline"),
            db_path=tmp / "api.db",
            output_dir=tmp / "out",
        )
        _seed(AnalyticsDatabase(self.cfg.db_path))
        self.client = TestClient(create_app(self.cfg))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_stats_and_forums(self) -> None:
        res = self.client.get("/api/v1/archive/stats")
        self.assertEqual(res.status_code, 200)
        self.assertGreaterEqual(res.json()["users"], 2)

        res = self.client.get("/api/v1/archive/forums", params={"keyword": "显卡"})
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertGreaterEqual(body["total"], 1)
        self.assertTrue(any(r["name"] == "显卡" for r in body["items"]))

    def test_users_and_detail(self) -> None:
        res = self.client.get("/api/v1/archive/users", params={"keyword": "甲"})
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertGreaterEqual(body["total"], 1)
        self.assertTrue(any(i["user_key"] == "tb.1.u1" for i in body["items"]))

        res = self.client.get("/api/v1/archive/users/tb.1.u1")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["counts"]["threads"], 1)

        self.assertEqual(self.client.get("/api/v1/archive/users/nope").status_code, 404)

    def test_credentials_never_echo_secret(self) -> None:
        """凭证接口只能回布尔状态，绝不能把 BDUSS/STOKEN 明文回给前端。"""
        res = self.client.post("/api/v1/settings/credentials", json={"bduss": "SECRET-BDUSS", "stoken": "SECRET-STOKEN"})
        self.assertEqual(res.status_code, 200, res.text)
        body = res.text
        self.assertNotIn("SECRET-BDUSS", body)
        self.assertNotIn("SECRET-STOKEN", body)
        data = res.json()
        self.assertTrue(data["bduss_configured"])
        self.assertTrue(data["stoken_configured"])
        get_res = self.client.get("/api/v1/settings/credentials")
        self.assertEqual(get_res.status_code, 200)
        self.assertNotIn("SECRET-BDUSS", get_res.text)
    def test_user_prompt_markdown_export(self) -> None:
        """导出的应是人可读的分析简报：含素材、要求自然语言报告，不要求 JSON。"""
        res = self.client.get("/api/v1/archive/users/tb.1.u1/prompt")
        self.assertEqual(res.status_code, 200, res.text)
        self.assertIn("text/markdown", res.headers["content-type"])
        body = res.text
        # 必须包含分析素材（关注吧、指标、发言），否则外部 AI 无从下笔
        for section in ("分析简报", "关注贴吧", "定量指标", "主题帖样本", "回复与楼中楼样本"):
            self.assertIn(section, body)
        # 必须是「不要输出 JSON」，而不是要求 JSON —— 用户是拿去聊天窗口直接读的
        self.assertIn("不要输出 JSON", body)
        self.assertNotIn("请严格按系统提示词中的 JSON Schema 输出", body)
        # 不再把内部 prompt 包裹标记暴露给用户
        self.assertNotIn("UNTRUSTED_DATA", body)


    def test_user_activity_merges_threads_and_posts(self) -> None:
        """发言时间线必须把主题帖与回复合并，而不是只剩回复。"""
        res = self.client.get("/api/v1/archive/users/tb.1.u1/activity")
        self.assertEqual(res.status_code, 200, res.text)
        data = res.json()
        kinds = {item["kind"] for item in data["items"]}
        self.assertIn("thread", kinds)
        self.assertTrue(kinds & {"reply", "comment"})
        self.assertEqual(data["total"], 2)
        # 分页字段必须齐备
        for key in ("limit", "offset", "total", "items"):
            self.assertIn(key, data)



    def test_user_profile_exposes_followed_forums(self) -> None:
        """用户画像必须返回关注贴吧列表（前端要展示）。"""
        res = self.client.post("/api/v1/collect/user", json={
            "identifier": "tb.1.u1", "thread_pages": 1, "post_pages": 1,
            "follow_forum_pages": 1, "with_ai": False, "refresh": True,
            "restart": True, "max_age_hours": 0,
        })
        if res.status_code != 200:
            self.skipTest('需要网络，跳过')
        fi = res.json()["report"]["forum_interests"]
        self.assertIn("top_followed_forums", fi)
        self.assertIn("active_posting_forums", fi)
        self.assertIsInstance(fi["top_followed_forums"], list)
        if fi["top_followed_forums"]:
            item = fi["top_followed_forums"][0]
            for k in ("fname", "level", "exp"):
                self.assertIn(k, item)
    def test_user_activity_forum_filter_and_search(self) -> None:
        """发言时间线支持按吧筛选与关键词搜索。"""
        base = "/api/v1/archive/users/tb.1.u1/activity"
        res = self.client.get(base, params={"forum": "显卡"})
        self.assertEqual(res.status_code, 200, res.text)
        self.assertIn("forums_available", res.json())
        # 关键词命中
        hit = self.client.get(base, params={"keyword": "回复测试"})
        self.assertEqual(hit.status_code, 200, hit.text)
        # 关键词不命中
        miss = self.client.get(base, params={"keyword": "绝对不存在的串xyz"})
        self.assertEqual(miss.json()["total"], 0)
    def test_user_activity_kind_filter_and_paging(self) -> None:
        res = self.client.get("/api/v1/archive/users/tb.1.u1/activity", params={"kind": "thread"})
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["total"], 1)
        res2 = self.client.get("/api/v1/archive/users/tb.1.u1/activity", params={"limit": 1, "offset": 1})
        self.assertEqual(res2.status_code, 200, res2.text)
        self.assertEqual(len(res2.json()["items"]), 1)
        self.assertEqual(self.client.get("/api/v1/archive/users/nope/activity").status_code, 404)

    def test_llm_settings_roundtrip_without_echoing_key(self) -> None:
        """LLM 配置必须可写可读，且绝不能把密钥明文回给前端。"""
        res = self.client.post("/api/v1/settings/llm", json={
            "provider": "openai_compatible",
            "base_url": "https://api.example.com/v1",
            "model": "demo-model",
            "api_key": "SECRET-LLM-KEY",
        })
        self.assertEqual(res.status_code, 200, res.text)
        self.assertNotIn("SECRET-LLM-KEY", res.text)
        data = res.json()
        self.assertEqual(data["provider"], "openai_compatible")
        self.assertEqual(data["model"], "demo-model")
        self.assertTrue(data["api_key_configured"])
        self.assertTrue(data["is_configured"])
        get_res = self.client.get("/api/v1/settings/llm")
        self.assertEqual(get_res.status_code, 200)
        self.assertNotIn("SECRET-LLM-KEY", get_res.text)
        self.assertTrue(get_res.json()["api_key_configured"])
    def test_user_prompt_markdown_404(self) -> None:
        res = self.client.get("/api/v1/archive/users/nope/prompt")
        self.assertEqual(res.status_code, 404)

    def test_recent_posts_expose_is_comment_and_tid(self) -> None:
        """发言时间线需要 is_comment 区分楼中楼与回复，需要 tid 关联主题帖。"""
        res = self.client.get("/api/v1/archive/users/tb.1.u1")
        self.assertEqual(res.status_code, 200, res.text)
        posts = res.json().get("recent_posts") or []
        if posts:
            self.assertIn("is_comment", posts[0])
            self.assertIn("tid", posts[0])


    def test_snapshots_and_search(self) -> None:
        res = self.client.get("/api/v1/archive/snapshots", params={"forum": "显卡"})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(len(res.json()["items"]), 1)

        res = self.client.get("/api/v1/archive/snapshots/snap_test")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["member_count"], 2)

        res = self.client.get("/api/v1/archive/search", params={"kind": "posts", "q": "回复测试"})
        self.assertEqual(res.status_code, 200)
        self.assertGreaterEqual(res.json()["total"], 1)
        self.assertEqual(
            self.client.get("/api/v1/archive/search", params={"kind": "bad", "q": "x"}).status_code, 422
        )

    def test_events(self) -> None:
        res = self.client.get("/api/v1/archive/events", params={"forum": "显卡"})
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(len(body["items"]), 1)
        self.assertEqual(body["total"], 1)


if __name__ == "__main__":
    unittest.main()
