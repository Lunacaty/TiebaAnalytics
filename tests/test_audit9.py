"""回归测试：BUG-08 / 09 / 17 / 19 / 20 / 21 / 22。"""

from __future__ import annotations

import json
import math
import os
import tempfile
import unittest
from pathlib import Path

import numpy as np

from tieba_analytics.ai.llm_client import _extract_json_block
from tieba_analytics.analytics.affinity import CompositionTable, analyze_affinity, distance_matrix
from tieba_analytics.analytics.forum_stats import analyze_forum_snapshot, compare_forum_snapshots
from tieba_analytics.analytics.user_stats import analyze_user_dataset
from tieba_analytics.config import LLMConfig, TiebaConfig, load_dotenv
from tieba_analytics.models import (
    FollowForumRecord,
    ForumMemberSample,
    ForumSnapshotMeta,
    UserDataset,
    UserProfile,
)
from tieba_analytics.reporting.report_generator import (
    _md_block,
    generate_user_markdown_report,
)

# 推理模型的闭合思考标签：拆开书写，避免与提示词模板里的标记混淆。
THINK_CLOSE = "<" "/think>"


def _sample(uid: int, follows: dict[str, int]) -> ForumMemberSample:
    profile = UserProfile(portrait=f"tb.1.m{uid:04d}", user_name=f"u{uid}", nick_name=f"u{uid}")
    records = [
        FollowForumRecord(user_key=profile.canonical_key, fname=name, level=lvl, exp=lvl * 10)
        for name, lvl in follows.items()
    ]
    return ForumMemberSample(profile=profile, target_forum_level=6, followed_forums=records)


def _dataset() -> dict[str, list[ForumMemberSample]]:
    data: dict[str, list[ForumMemberSample]] = {"A": [], "B": [], "C": []}
    for uid in range(1, 9):
        data["A"].append(_sample(uid, {"X": 8, "Y": 8}))
        data["B"].append(_sample(100 + uid, {"X": 8, "Y": 7}))
        data["C"].append(_sample(200 + uid, {"W": 8, "V": 7}))
    return data


def _user_report():
    profile = UserProfile(user_id=1, portrait="tb.1.u1", user_name="u1", nick_name="用户")
    return analyze_user_dataset(UserDataset(profile=profile))


def _render_user_report(summary: str) -> str:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "u.md"
        generate_user_markdown_report(
            _user_report(), path, {"executive_summary": summary, "_meta": {}}
        )
        return path.read_text(encoding="utf-8")


class TestJsonExtractionImplicitThink(unittest.TestCase):
    """BUG-09(a)：只有闭合标签时，整段思考（含围栏示例）必须整体丢弃。"""

    def test_implicit_think_prefix_is_dropped(self) -> None:
        # 服务端预填开标签：响应里只剩闭合标签，思考中的围栏示例必须丢弃，
        # 最终答案本身不再套围栏（否则旧实现的"最后一个围栏块"会掩盖问题）。
        text = (
            "先看看输入里的结构：\n"
            "```json\n{\"wrong\": 1}\n```\n"
            f"{THINK_CLOSE}\n"
            '{"answer": 42}'
        )
        self.assertEqual(_extract_json_block(text), {"answer": 42})


class TestJsonExtractionStringField(unittest.TestCase):
    """BUG-09(b)：合法 JSON 的字符串字段内含围栏片段时，不得劫持外层对象。"""

    def test_fenced_json_inside_string_field(self) -> None:
        # 合法 JSON 字符串里换行只能写作 \n，围栏是"单行"形态；
        # 旧实现把这段 ```json {} ``` 当成最后围栏块解析，直接返回 {}。
        snippet = "```json {}```"
        payload = json.dumps(
            {"evidence_quotes": [snippet], "confidence_score": 0.8}, ensure_ascii=False
        )
        parsed = _extract_json_block(payload)
        self.assertEqual(set(parsed), {"evidence_quotes", "confidence_score"})
        self.assertEqual(parsed["evidence_quotes"], [snippet])
        self.assertEqual(parsed["confidence_score"], 0.8)


class TestAitchisonEmptyForum(unittest.TestCase):
    """BUG-08：空贴吧不得被当成均匀分布（距离 0）。"""

    def _table(self) -> CompositionTable:
        return CompositionTable(
            forums=["空", "均匀", "偏斜"],
            contexts=["X", "Y", "Z"],
            counts=np.array([[0, 0, 0], [5, 5, 5], [10, 0, 0]], dtype=float),
            valid_members=np.array([0.0, 5.0, 10.0]),
        )

    def test_empty_forum_distance_is_positive_and_finite(self) -> None:
        dist = distance_matrix(self._table(), metric="aitchison")
        self.assertTrue(np.isfinite(dist).all())
        self.assertFalse(np.isnan(dist).any())
        self.assertTrue(np.allclose(dist, dist.T))
        self.assertTrue(np.allclose(np.diag(dist), 0.0))
        empty_vs_uniform = float(dist[0, 1])
        empty_vs_skewed = float(dist[0, 2])
        self.assertGreater(empty_vs_uniform, 0.0)
        self.assertGreater(empty_vs_skewed, 0.0)
        # 空贴吧不参与真实测距，取当前矩阵内最大有效距离，语义上"最远"。
        self.assertAlmostEqual(empty_vs_uniform, float(dist[1, 2]))
        self.assertAlmostEqual(empty_vs_skewed, float(dist[1, 2]))


class TestAffinityEmbeddingValidation(unittest.TestCase):
    """BUG-19：非法 embedding_method 必须报错，不能静默回退为 CA。"""

    def test_rejects_unknown_embedding_method(self) -> None:
        for method in ("pca", "MDS", ""):
            with self.subTest(method=method), self.assertRaises(ValueError):
                analyze_affinity(_dataset(), level_to_valid=1, embedding_method=method)

    def test_accepts_mds(self) -> None:
        report = analyze_affinity(_dataset(), level_to_valid=1, embedding_method="mds")
        self.assertEqual(report.embedding_method, "mds")


class TestMarkdownBlockEscaping(unittest.TestCase):
    """BUG-17：行首围栏 / 链接注入 / 列表续行缩进。"""

    def test_line_start_fence_is_escaped(self) -> None:
        escaped = _md_block("```python\nprint(1)\n```\n~~~\n***\n___\n1) 步骤\n    indented")
        for line in escaped.splitlines():
            self.assertFalse(line.startswith("```"), line)
            self.assertFalse(line.startswith("~~~"), line)
            self.assertFalse(line.startswith("***"), line)
            self.assertFalse(line.startswith("___"), line)
            self.assertFalse(line.startswith("1)"), line)
            self.assertFalse(line.startswith("    "), line)

    def test_fence_does_not_swallow_following_content(self) -> None:
        text = _render_user_report("```\n吞掉后续内容？\n```\n## 注入标题")
        self.assertFalse(any(line.startswith("```") for line in text.splitlines()))
        self.assertIn("\\`\\`\\`", text)
        self.assertIn("- **时间行为**", text)

    def test_image_link_in_summary_is_neutralized(self) -> None:
        text = _render_user_report("![x](https://evil.example/pixel.png)")
        self.assertIn("!\\[x\\]", text)
        self.assertNotIn("![x](", text)

    def test_multiline_summary_stays_in_list_item(self) -> None:
        text = _render_user_report("第一行摘要\n第二行摘要")
        lines = text.splitlines()
        index = next(i for i, line in enumerate(lines) if line.startswith("- **摘要**:"))
        self.assertIn("第一行摘要", lines[index])
        self.assertTrue(lines[index + 1].startswith("  第二行摘要"), lines[index + 1])


class TestDotenvParsing(unittest.TestCase):
    """BUG-20：export 前缀可用制表符分隔，双引号内支持 \\" 转义。"""

    def _load(self, body: str) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text(body, encoding="utf-8")
            load_dotenv(path)

    def test_export_tab_prefix(self) -> None:
        os.environ.pop("TIEBA_TEST_EXPORT_TAB", None)
        self.addCleanup(os.environ.pop, "TIEBA_TEST_EXPORT_TAB", None)
        self._load("export\tTIEBA_TEST_EXPORT_TAB=123\n")
        self.assertEqual(os.environ.get("TIEBA_TEST_EXPORT_TAB"), "123")

    def test_escaped_quote_inside_double_quotes(self) -> None:
        os.environ.pop("TIEBA_TEST_ESCAPED", None)
        self.addCleanup(os.environ.pop, "TIEBA_TEST_ESCAPED", None)
        self._load('TIEBA_TEST_ESCAPED="abc\\"def"\n')
        self.assertEqual(os.environ.get("TIEBA_TEST_ESCAPED"), 'abc"def')


class TestTiebaConfigFiniteness(unittest.TestCase):
    """BUG-21：非有限浮点必须回退默认值。"""

    def test_non_finite_floats_fall_back(self) -> None:
        cfg = TiebaConfig(
            rate_limit_per_sec=float("inf"),
            request_timeout=float("nan"),
            retry_base_delay=float("-inf"),
        )
        for value in (cfg.rate_limit_per_sec, cfg.request_timeout, cfg.retry_base_delay):
            self.assertTrue(math.isfinite(value))


class TestLlmProxyBaseUrl(unittest.TestCase):
    """BUG-22：路径里含 api.openai.com 的自定义反代不得被覆盖。"""

    def test_proxy_path_keeps_custom_base_url(self) -> None:
        proxy = "https://proxy.example.com/api.openai.com/v1"
        for provider in ("gemini", "ollama"):
            with self.subTest(provider=provider):
                cfg = LLMConfig(provider=provider, api_key="k", base_url=proxy)
                self.assertEqual(cfg.base_url, proxy)


SUBTARGET_MENU = "原神"
SUBTARGET_SECOND = "崩坏星穹铁道"


def _forum_report(forum_name: str, follows: list[dict[str, int]], *, prefix: str):
    meta = ForumSnapshotMeta(
        snapshot_id=f"snap_{prefix}",
        forum_name=forum_name,
        sampling_strategy="member_list",
        level_to_valid=1,
        total_sampled_users=len(follows),
        valid_users=len(follows),
    )
    samples = []
    for idx, follow_map in enumerate(follows, 1):
        profile = UserProfile(
            user_id=idx, portrait=f"tb.1.{prefix}{idx}", user_name=f"{prefix}{idx}"
        )
        samples.append(
            ForumMemberSample(
                profile=profile,
                target_forum_level=8,
                followed_forums=[
                    FollowForumRecord(user_key=profile.canonical_key, fname=name, level=lvl)
                    for name, lvl in follow_map.items()
                ],
            )
        )
    return analyze_forum_snapshot(meta, samples)


class TestComparisonTargetExpansion(unittest.TestCase):
    """BUG-07：交集下钻快照对比必须按 " ∩ " 拆分目标吧并整体剔除。"""

    def _reports(self):
        follows_a = [
            {SUBTARGET_MENU: 8, SUBTARGET_SECOND: 8, "原神二创": 7, "米哈游": 6}
            for _ in range(4)
        ]
        follows_b = [
            {SUBTARGET_MENU: 8, SUBTARGET_SECOND: 7, "米哈游": 5} if idx % 2 else {"米哈游": 6}
            for idx in range(4)
        ]
        return (
            _forum_report(f"{SUBTARGET_MENU} ∩ {SUBTARGET_SECOND}", follows_a, prefix="a"),
            _forum_report("明日方舟", follows_b, prefix="b"),
        )

    def test_target_forums_excluded_from_comparison(self) -> None:
        report_a, report_b = self._reports()
        # 目标吧在快照阶段就已被剔除；这里锁住 compare 侧的对称剔除。
        self.assertNotIn(SUBTARGET_MENU, report_a.all_forum_counts)
        self.assertIn(SUBTARGET_MENU, report_b.all_forum_counts)

        comparison = compare_forum_snapshots(report_a, report_b)
        names = [item.fname for item in comparison.items]
        for target in (SUBTARGET_MENU, SUBTARGET_SECOND, "明日方舟"):
            self.assertNotIn(target, names)
        # 剔除目标吧后仍保留真正的关联吧，且没有伪造出 100% 的反向差异。
        self.assertIn("米哈游", names)
        for item in comparison.items:
            self.assertNotEqual(item.diff_pp, -100.0)

    def test_similarity_metrics_survive_target_removal(self) -> None:
        report_a, report_b = self._reports()
        comparison = compare_forum_snapshots(report_a, report_b)
        self.assertTrue(math.isfinite(comparison.cosine_similarity))
        self.assertTrue(math.isfinite(comparison.jensen_shannon_divergence))
        self.assertGreater(comparison.cosine_similarity, 0.0)
        self.assertLessEqual(comparison.cosine_similarity, 1.0 + 1e-9)
        self.assertGreaterEqual(comparison.jensen_shannon_divergence, 0.0)
        self.assertLessEqual(comparison.jensen_shannon_divergence, 1.0)


if __name__ == "__main__":
    unittest.main()
