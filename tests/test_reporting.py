"""Reporting layer regression tests (charts + Markdown escaping)."""

from __future__ import annotations

import base64
import tempfile
import unittest
from pathlib import Path

import numpy as np

from tieba_analytics.analytics.forum_stats import analyze_forum_snapshot
from tieba_analytics.analytics.user_stats import analyze_user_dataset
from tieba_analytics.models import (
    FollowForumRecord,
    ForumMemberSample,
    ForumSnapshotMeta,
    UserDataset,
    UserProfile,
)
from tieba_analytics.reporting import charts
from tieba_analytics.reporting.report_generator import (
    generate_forum_markdown_report,
    generate_user_markdown_report,
)


def _forum_report(name: str = "显卡"):
    meta = ForumSnapshotMeta(
        snapshot_id="snap_chart", forum_name=name, sampling_strategy="member_list",
        level_to_valid=1, total_sampled_users=2, valid_users=2,
    )
    samples = []
    for i, followed in enumerate(("$100_to_$200", "a[b]c"), 1):
        profile = UserProfile(user_id=i, portrait=f"tb.1.u{i}", user_name=f"u{i}")
        samples.append(
            ForumMemberSample(
                profile=profile, target_forum_level=8,
                followed_forums=[
                    FollowForumRecord(user_key=profile.canonical_key, fname=followed, level=8)
                ],
            )
        )
    return analyze_forum_snapshot(meta, samples)


def _user_dataset():
    profile = UserProfile(user_id=1, portrait="tb.1.u1", user_name="u1", nick_name="用户")
    return UserDataset(profile=profile)


class TestCharts(unittest.TestCase):
    def test_dollar_names_do_not_crash_mathtext(self) -> None:
        report = _forum_report()
        encoded = charts.plot_forum_composition_ci(report)
        self.assertTrue(encoded)
        self.assertGreater(len(base64.b64decode(encoded)), 100)

    def test_heatmap_inf_is_sanitized(self) -> None:
        report = analyze_user_dataset(_user_dataset())
        report.heatmap_7x24 = [[0.0] * 24 for _ in range(7)]
        report.heatmap_7x24[0][0] = 1.0
        report.heatmap_7x24[0][1] = np.inf
        encoded = charts.plot_user_activity_heatmap(report)
        self.assertTrue(encoded)


class TestMarkdownEscaping(unittest.TestCase):
    def test_forum_summary_html_is_escaped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "f.md"
            generate_forum_markdown_report(
                _forum_report(), path,
                {"executive_summary": "<script>alert(1)</script>\n## Injected", "_meta": {}},
            )
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("<script>", text)
            self.assertIn("&lt;script&gt;", text)

    def test_markdown_links_are_neutralized(self) -> None:
        report = _forum_report("![x](javascript:alert(1))")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "f.md"
            generate_forum_markdown_report(report, path, None)
            text = path.read_text(encoding="utf-8")
            self.assertIn("!\\[x\\]", text)
            self.assertNotIn("![x](", text)

    def test_user_inline_code_with_backticks(self) -> None:
        report = analyze_user_dataset(_user_dataset())
        report.profile.ip_location = "a`b<c>"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "u.md"
            generate_user_markdown_report(report, path, None)
            text = path.read_text(encoding="utf-8")
            self.assertIn("``a`b<c>``", text)


if __name__ == "__main__":
    unittest.main()