"""Regression tests for AI / analytics / reporting findings (BUG-03/07/08)."""
from __future__ import annotations

import json
import math
import tempfile
import unittest

import numpy as np
from pathlib import Path

from tieba_analytics.ai.llm_client import _extract_json_block
from tieba_analytics.analytics.metrics import descriptive_stats
from tieba_analytics.analytics.forum_stats import (
    analyze_forum_snapshot,
    discover_related_candidates,
)
from tieba_analytics.models import (
    FollowForumRecord,
    ForumMemberSample,
    ForumSnapshotMeta,
    UserProfile,
)
from tieba_analytics.reporting.report_generator import (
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

    def test_truncated_think_with_quoted_close_rejected(self) -> None:
        # BUG-04: 未闭合思维链里引用了带 </think> 的 JSON 字符串——JSON 内的
        # 伪闭合不构成推理块边界，截断响应必须拒绝而非返回草稿 JSON。
        text = (
            '<think>Analyzing post {"quote": "user wrote </think>"} '
            'and drafting {"draft": "not final"} ... truncated'
        )
        with self.assertRaises(ValueError):
            _extract_json_block(text)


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


class TestBug08DiscoverCandidates(unittest.TestCase):
    def _sample(self, uid: int, follows: list[tuple[str, int]]) -> ForumMemberSample:
        profile = UserProfile(portrait=f"tb.1.u{uid}", user_name=f"u{uid}")
        return ForumMemberSample(
            profile=profile, target_forum_level=8,
            followed_forums=[FollowForumRecord(user_key=profile.canonical_key, fname=n, level=l)
                             for n, l in follows],
        )

    def test_dedup_and_empty_name_filtered(self) -> None:
        samples = [
            self._sample(1, [("X", 8), ("X", 8), ("", 5), ("Y", 9)]),
            self._sample(2, [("X", 6), ("Z", 7)]),
        ]
        cands = discover_related_candidates(samples, "A", 5)
        self.assertEqual(cands[0], "X")  # 两人关注 > 一人关注
        self.assertIn("Y", cands)
        self.assertIn("Z", cands)
        self.assertNotIn("", cands)  # 空吧名不入队

    def test_hidden_samples_skipped(self) -> None:
        s = self._sample(1, [("X", 8)])
        s.privacy_hidden = True
        self.assertEqual(discover_related_candidates([s], "A", 5), [])

    def test_low_level_record_does_not_mask_high(self) -> None:
        # NEW-02: 同一吧的低等级记录在前时，不得把其后的达标记录挡在 seen 外。
        samples = [self._sample(1, [("B", 1), ("B", 10)])]
        self.assertEqual(discover_related_candidates(samples, "A", 4), ["B"])


class TestBug05AffinityOverflow(unittest.TestCase):
    """BUG-05: 极大有限权重的求和上溢不得让指标静默失真。"""

    def test_jsd_hellinger_proportions_stay_exact(self) -> None:
        import numpy as np
        from tieba_analytics.analytics.affinity import _hellinger, _jsd
        from tieba_analytics.analytics.affinity import CompositionTable, _clr_rows

        p = np.array([1e308, 1e308, 0.0])
        q = np.array([1e308, 0.0, 1e308])
        self.assertAlmostEqual(_jsd(p, q), 0.5, places=6)  # 真值 0.5 bits
        self.assertAlmostEqual(_hellinger(p, q), math.sqrt(0.5), places=6)

        table = CompositionTable(
            forums=["F1"], contexts=["X", "Y", "Z"],
            counts=np.array([[1e308, 1e308, 0.0]]),
            valid_members=np.array([10]),
        )
        props = table.proportions()[0]
        self.assertAlmostEqual(float(props[0]), 0.5, places=9)  # 不再全归零
        self.assertAlmostEqual(float(props[1]), 0.5, places=9)

        clr = _clr_rows(np.array([[1e308, 1e308, 0.0]]))
        self.assertTrue(all(math.isfinite(float(v)) for v in clr.ravel()))

    def test_correspondence_analysis_no_overflow(self) -> None:
        # 补丁审计: CA 同源上溢——total = n.sum() 为 inf 时坐标退化 [0, 0]。
        from tieba_analytics.analytics.affinity import CompositionTable, correspondence_analysis
        table = CompositionTable(
            forums=["F1", "F2"], contexts=["X", "Y", "Z"],
            counts=np.array([[1e308, 1e308, 0.0], [1e308, 0.0, 1e308]]),
            valid_members=np.array([10, 10]),
        )
        emb = correspondence_analysis(table, dims=2)
        flat = [v for coords in emb.coordinates.values() for v in coords]
        self.assertTrue(all(math.isfinite(v) for v in flat))
        self.assertTrue(any(abs(v) > 0 for v in flat))  # 非退化
        self.assertAlmostEqual(sum(emb.explained[:1]), 0.0, delta=1.0)


if __name__ == "__main__":
    unittest.main()
