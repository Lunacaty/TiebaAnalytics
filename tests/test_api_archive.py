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
        """未配置 LLM 时导出的提示词文档要能直接喂给外部 AI。"""
        res = self.client.get("/api/v1/archive/users/tb.1.u1/prompt")
        self.assertEqual(res.status_code, 200, res.text)
        self.assertIn("text/markdown", res.headers["content-type"])
        body = res.text
        # 四段结构与安全边界都必须存在，否则粘给 AI 会缺上下文
        for section in ("系统提示词", "数据载荷", "数据说明", "输出要求"):
            self.assertIn(section, body)
        self.assertIn("UNTRUSTED_DATA", body)
        self.assertIn("executive_summary", body)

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
