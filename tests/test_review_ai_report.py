"""Regression tests for AI / analytics / reporting findings (BUG-03/07/08)."""
from __future__ import annotations

import json
import math
import tempfile
import unittest
from pathlib import Path

from tieba_scholar.ai.llm_client import _extract_json_block
from tieba_scholar.analytics.metrics import descriptive_stats
from tieba_scholar.analytics.forum_stats import analyze_forum_snapshot
from tieba_scholar.models import (
    FollowForumRecord,
    ForumMemberSample,
    ForumSnapshotMeta,
    UserProfile,
)
from tieba_scholar.reporting.report_generator import (
    generate_forum_html_report,
    generate_forum_markdown_report,
)


class TestBug03ThinkInsideJson(unittest.TestCase):
    def test_quoted_think_in_single_field_survives(self) -> None:
        text = '结果如下：\n{"quote": "贴吧网友说<think>这是引用</think>", "role": "参与者"}'
        obj = _extract_json_block(text)
        self.assertEqual(obj["quote"], "贴吧网友说<think>这是引用</think>")
        self.assertEqual(obj["role"], "参与者")

    def test_cross_field_think_does_not_drop_keys(self) -> None:
        text = '结果如下：\n{"a": "<think>引用1", "secret": "important", "b": "引用2</think>"}'
        obj = _extract_json_block(text)
        self.assertEqual(obj.get("secret"), "important")
        self.assertIn("a", obj)
        self.assertIn("b", obj)

    def test_think_starting_inside_json_survives_stray_close(self) -> None:
        # NEW-01: 开标签在 JSON 内、闭标签在 JSON 外——起点在对象区间内即必须保留，
        # 否则整段清理会把 JSON 右括号一并吞掉，合法响应被误判为无 JSON。
        text = '前缀 {"quote": "<think>hello"} 后缀 </think>'
        obj = _extract_json_block(text)
        self.assertEqual(obj["quote"], "<think>hello")

    def test_genuine_think_block_still_removed(self) -> None:
        text = '思考<think>推理{"draft": 1}</think>\n{"a": 1}'
        obj = _extract_json_block(text)
        self.assertEqual(obj, {"a": 1})


class TestBug07PercentileOverflow(unittest.TestCase):
    def test_extreme_values_stay_json_safe(self) -> None:
        res = descriptive_stats([-1e308, 1e308])
        json.dumps(res, allow_nan=False)  # must not raise
        for value in res.values():
            self.assertTrue(math.isfinite(float(value)))
        self.assertAlmostEqual(res["median"], 0.0, places=4)
        self.assertAlmostEqual(res["q25"], -5e307, delta=1e294)


class TestBug08TotalSampledFallback(unittest.TestCase):
    def _report(self):
        meta = ForumSnapshotMeta(snapshot_id="s", forum_name="显卡", level_to_valid=1,
                                 total_sampled_users=0, valid_users=0)
        samples = [
            ForumMemberSample(
                profile=UserProfile(user_id=i, portrait=f"tb.1.u{i}", user_name=f"u{i}"),
                target_forum_level=8,
                followed_forums=[FollowForumRecord(user_key=f"tb.1.u{i}", fname="X", level=8)],
            )
            for i in (1, 2)
        ]
        return analyze_forum_snapshot(meta, samples)

    def test_header_agrees_with_user_tiers(self) -> None:
        report = self._report()
        expected = sum(report.user_tiers.values()) or report.meta.total_sampled_users
        self.assertGreater(expected, 0)
        with tempfile.TemporaryDirectory() as tmp:
            md = Path(tmp) / "r.md"
            generate_forum_markdown_report(report, md)
            md_text = md.read_text(encoding="utf-8")
            html = Path(tmp) / "r.html"
            generate_forum_html_report(report, html)
            html_text = html.read_text(encoding="utf-8")
        self.assertIn(f"**{report.valid_user_count} / {expected}**", md_text)
        self.assertIn(f"{report.valid_user_count} / {expected}", html_text)
        self.assertNotIn("/ 0**", md_text)


if __name__ == "__main__":
    unittest.main()
