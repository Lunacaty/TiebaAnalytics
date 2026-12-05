"""Regression tests for audit fixes (security & numerical correctness)."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

import numpy as np

from tieba_analytics.analytics.affinity import centrality
from tieba_analytics.analytics.forum_stats import analyze_forum_snapshot
from tieba_analytics.analytics.metrics import gini_coefficient, shannon_entropy
from tieba_analytics.config import AppConfig
from tieba_analytics.models import FollowForumRecord, ForumMemberSample, ForumSnapshotMeta, UserProfile
from tieba_analytics.reporting.report_generator import generate_forum_html_report
from tieba_analytics.storage.database import AnalyticsDatabase


class TestIdentityAndPaging(unittest.TestCase):
    def test_empty_identity_raises(self) -> None:
        with self.assertRaises(ValueError):
            _ = UserProfile().canonical_key

    def test_page_clamp(self) -> None:
        self.assertEqual(AnalyticsDatabase._page(-5, -2), (1, 0))
        self.assertEqual(AnalyticsDatabase._page(10**9, 3), (10000, 3))
        self.assertEqual(AnalyticsDatabase._page("x", "y"), (50, 0))


class TestConfigHardening(unittest.TestCase):
    def test_blank_env_falls_back(self) -> None:
        keys = {
            "TIEBA_MAX_CONCURRENCY": "",
            "TIEBA_RATE_LIMIT_PER_SEC": " ",
            "TIEBA_DB_PATH": "",
            "TIEBA_REQUEST_TIMEOUT": "",
            "LLM_BASE_URL": "",
        }
        old = {k: os.environ.get(k) for k in keys}
        try:
            os.environ.update(keys)
            cfg = AppConfig.from_env(dotenv_path="__no_such_env__")
            self.assertGreaterEqual(cfg.tieba.max_concurrency, 1)
            self.assertGreater(cfg.tieba.rate_limit_per_sec, 0)
            self.assertTrue(str(cfg.db_path).endswith("tieba_analytics.db"))
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_gemini_default_base(self) -> None:
        old = os.environ.get("LLM_PROVIDER")
        old_base = os.environ.get("LLM_BASE_URL")
        try:
            os.environ["LLM_PROVIDER"] = "gemini"
            os.environ.pop("LLM_BASE_URL", None)
            cfg = AppConfig.from_env(dotenv_path="__no_such_env__")
            self.assertIn("generativelanguage", cfg.llm.base_url)
        finally:
            if old is None:
                os.environ.pop("LLM_PROVIDER", None)
            else:
                os.environ["LLM_PROVIDER"] = old
            if old_base is not None:
                os.environ["LLM_BASE_URL"] = old_base


class TestNumericEdges(unittest.TestCase):
    def test_shannon_single_category_non_negative(self) -> None:
        self.assertEqual(shannon_entropy([5]), 0.0)
        self.assertFalse(str(shannon_entropy([5])).startswith("-"))

    def test_gini_clamped(self) -> None:
        self.assertGreaterEqual(gini_coefficient([10, 10, 10]), 0.0)
        self.assertLessEqual(gini_coefficient([0, 0, 0, 100]), 1.0)

    def test_centrality_star_hub_wins(self) -> None:
        # center 0 connected to leaves 1,2,3
        aff = np.zeros((4, 4))
        for j in (1, 2, 3):
            aff[0, j] = aff[j, 0] = 0.5
        rows = centrality(aff, ["center", "a", "b", "c"])
        self.assertEqual(rows[0].forum, "center")
        self.assertAlmostEqual(rows[0].eigenvector, 1.0, places=6)


class TestReportAutoescape(unittest.TestCase):
    def test_forum_name_is_html_escaped(self) -> None:
        meta = ForumSnapshotMeta(
            snapshot_id="snap_xss",
            forum_name="<script>alert(1)</script>",
            sampling_strategy="member_list",
            total_sampled_users=2,
            valid_users=2,
        )
        u1 = UserProfile(user_id=1, portrait="tb.1.a", user_name="a")
        u2 = UserProfile(user_id=2, portrait="tb.1.b", user_name="b")
        samples = [
            ForumMemberSample(profile=u1, target_forum_level=5, followed_forums=[
                FollowForumRecord(user_key=u1.canonical_key, fname="图拉丁", level=5, exp=100)]),
            ForumMemberSample(profile=u2, target_forum_level=5, followed_forums=[
                FollowForumRecord(user_key=u2.canonical_key, fname="Steam", level=6, exp=200)]),
        ]
        report = analyze_forum_snapshot(meta, samples)
        with tempfile.TemporaryDirectory() as tmp:
            path = generate_forum_html_report(report, Path(tmp) / "r.html")
            content = path.read_text(encoding="utf-8")
        self.assertNotIn("<script>alert(1)</script>", content)
        self.assertIn("&lt;script&gt;", content)


if __name__ == "__main__":
    unittest.main()
