"""End-to-end async pipeline tests: collect -> SQLite -> analytics -> drilldown -> AI -> reports."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
import sys

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from tieba_analytics.ai.profiler import AIProfiler
from tieba_analytics.analytics.forum_stats import (
    analyze_forum_snapshot,
    compare_forum_snapshots,
    export_cooccurrence_gexf,
)
from tieba_analytics.analytics.user_stats import analyze_user_dataset
from tieba_analytics.collector.forum_collector import ForumCollector
from tieba_analytics.collector.gateway import TiebaGateway
from tieba_analytics.collector.user_collector import UserCollector
from tieba_analytics.config import LLMConfig, TiebaConfig
from tieba_analytics.reporting.report_generator import (
    generate_forum_html_report,
    generate_forum_markdown_report,
    generate_user_html_report,
    generate_user_markdown_report,
)
from tieba_analytics.storage.database import AnalyticsDatabase

from tests.mock_aiotieba import MockAioTiebaClient


class TestEndToEndPipeline(unittest.TestCase):
    def test_forum_and_user_full_pipeline(self) -> None:
        asyncio.run(self._run_async())

    async def _run_async(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            db = AnalyticsDatabase(tmp_path / "analytics.db")
            tb_cfg = TiebaConfig(max_concurrency=8, rate_limit_per_sec=200.0)
            profiler = AIProfiler(LLMConfig(provider="offline"))

            async with TiebaGateway(tb_cfg, client_factory=MockAioTiebaClient) as gw:
                # 1. Forum composition collection
                f_collector = ForumCollector(gw)
                meta, samples = await f_collector.collect_forum_composition(
                    "显卡", strategy="member_list", pages=1, level_to_out=4, level_to_valid=4
                )
                self.assertEqual(meta.filtered_low_level_users, 1)  # user_1 has Lv.2
                self.assertEqual(meta.total_sampled_users, 23)
                self.assertEqual(meta.hidden_users, 2)  # user_23 & user_24 hidden
                db.save_forum_snapshot(meta, samples)

                # Reload from SQLite and analyze
                meta_loaded, samples_loaded = db.load_forum_snapshot(meta.snapshot_id)
                f_report = analyze_forum_snapshot(meta_loaded, samples_loaded)
                self.assertEqual(f_report.valid_user_count, 21)
                self.assertGreater(f_report.shannon_entropy_bits, 1.0)
                self.assertTrue(any(r.fname == "图拉丁" for r in f_report.related_forums))
                self.assertGreater(len(f_report.cooccurrence_edges), 0)

                # 2. Offline drilldown into "Steam" intersection
                drill_meta, drill_samples = ForumCollector.build_drilldown_snapshot(
                    meta_loaded, samples_loaded, "Steam", level_to_valid=4
                )
                db.save_forum_snapshot(drill_meta, drill_samples)
                drill_report = analyze_forum_snapshot(drill_meta, drill_samples)
                self.assertGreater(drill_report.valid_user_count, 0)

                # 3. Statistical comparison between parent & drilldown
                comp = compare_forum_snapshots(f_report, drill_report)
                self.assertGreaterEqual(comp.cosine_similarity, 0.0)
                self.assertLessEqual(comp.cosine_similarity, 1.0001)

                # 4. AI Forum Ecology + HTML/MD/CSV/GEXF exports
                ai_forum = await profiler.analyze_forum(f_report)
                self.assertIn("executive_summary", ai_forum)
                html_f = generate_forum_html_report(f_report, tmp_path / "forum.html", ai_forum)
                md_f = generate_forum_markdown_report(f_report, tmp_path / "forum.md", ai_forum)
                csv_f = db.export_snapshot_csv(meta.snapshot_id, tmp_path / "edges.csv")
                gexf_f = export_cooccurrence_gexf(f_report, tmp_path / "net.gexf")
                for p in (html_f, md_f, csv_f, gexf_f):
                    self.assertTrue(p.exists() and p.stat().st_size > 100)

                # 5. Deep user history + social graph + AI profiling
                u_collector = UserCollector(gw)
                u_ds = await u_collector.collect_user("tb.1.mock002")
                db.save_user_dataset(u_ds)
                u_loaded = db.load_user_dataset(u_ds.profile.canonical_key)
                u_report = analyze_user_dataset(u_loaded)
                self.assertEqual(u_report.total_collected_threads, 2)
                self.assertEqual(u_report.total_collected_posts, 3)
                self.assertEqual(u_report.mutual_follow_count, 1)
                self.assertAlmostEqual(u_report.reciprocity_rate, 0.5)

                ai_user = await profiler.analyze_user(u_loaded, u_report)
                self.assertIn("community_role", ai_user)
                html_u = generate_user_html_report(u_report, tmp_path / "user.html", ai_user)
                md_u = generate_user_markdown_report(u_report, tmp_path / "user.md", ai_user)
                self.assertTrue(html_u.exists() and html_u.stat().st_size > 1000)
                self.assertTrue(md_u.exists() and md_u.stat().st_size > 100)


if __name__ == "__main__":
    unittest.main()
