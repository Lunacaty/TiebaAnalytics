"""HTML and Markdown report generators for forum and user analytics."""

from __future__ import annotations

from pathlib import Path
import math
import os
import re
import tempfile
from typing import Any

from jinja2 import Environment

from ..analytics.forum_stats import ForumAnalyticsReport
from ..analytics.user_stats import UserAnalyticsReport
from .charts import (
    plot_forum_composition_ci,
    plot_forum_level_distribution,
    plot_user_activity_heatmap,
    plot_user_top_forums,
)

_HTML_ENV = Environment(autoescape=True)

FORUM_HTML_TEMPLATE = _HTML_ENV.from_string("""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Tieba Analytics 分析报告 - {{ report.meta.forum_name }}吧</title>
<style>
  body { font-family: -apple-system, BlinkMacSystemFont, "Noto Sans SC", "Segoe UI", sans-serif; color: #0F172A; background: #F8FAFC; margin: 0; padding: 28px; line-height: 1.6; }
  .container { max-width: 1080px; margin: 0 auto; background: #FFFFFF; border-radius: 12px; padding: 36px 42px; box-shadow: 0 4px 24px rgba(15,23,42,0.06); }
  h1 { margin: 0 0 8px 0; font-size: 26px; color: #0F172A; }
  .subtitle { color: #475569; font-size: 13.5px; margin-bottom: 24px; }
  h2 { font-size: 18px; border-left: 4px solid #2563EB; padding-left: 10px; margin-top: 30px; color: #1E293B; }
  .kpi-grid { display: grid; grid-template-columns: repeat(4, 1fr); gap: 14px; margin: 18px 0 26px 0; }
  .kpi { background: #F1F5F9; border-radius: 8px; padding: 14px 16px; }
  .kpi .label { font-size: 12px; color: #64748B; }
  .kpi .value { font-size: 22px; font-weight: 700; color: #0F172A; margin-top: 4px; }
  table { width: 100%; border-collapse: collapse; margin: 14px 0; font-size: 13px; }
  th, td { border-bottom: 1px solid #E2E8F0; padding: 8px 10px; text-align: left; }
  th { background: #F8FAFC; font-weight: 600; color: #334155; }
  td.num, th.num { text-align: right; font-variant-numeric: tabular-nums; }
  .chart { text-align: center; margin: 18px 0; }
  .chart img { max-width: 100%; border: 1px solid #E2E8F0; border-radius: 8px; }
  .ai-box { background: #EFF6FF; border: 1px solid #BFDBFE; border-radius: 8px; padding: 16px 20px; margin: 16px 0; }
  .badge { display: inline-block; background: #DBEAFE; color: #1D4ED8; font-size: 11px; padding: 2px 8px; border-radius: 999px; font-weight: 600; }
  .footer { margin-top: 32px; font-size: 12px; color: #64748B; border-top: 1px solid #E2E8F0; padding-top: 14px; }
</style>
</head>
<body>
<div class="container">
  <h1>{{ report.meta.forum_name }}吧 — 多维度社区成分分析报告</h1>
  <div class="subtitle">
    快照 ID: <code>{{ report.meta.snapshot_id }}</code> · 采样策略: <strong>{{ report.meta.sampling_strategy }}</strong> ·
    准出等级 ≥ Lv.{{ report.meta.level_to_out }} · 准入等级 ≥ Lv.{{ report.meta.level_to_valid }} ·
    生成时间: {{ report.meta.created_at }}
  </div>

  <div class="kpi-grid">
    <div class="kpi"><div class="label">有效公开样本 / 总采样</div><div class="value">{{ report.valid_user_count }} / {{ total_sampled_users }}</div></div>
    <div class="kpi"><div class="label">隐私隐藏率 (缺失诊断)</div><div class="value">{{ "%.1f"|format(report.privacy_hidden_rate * 100) }}%</div></div>
    <div class="kpi"><div class="label">跨吧兴趣 Shannon 熵</div><div class="value">{{ "%.2f"|format(report.shannon_entropy_bits) }} bits</div></div>
    <div class="kpi"><div class="label">Pielou 均匀度 / HHI</div><div class="value">{{ "%.3f"|format(report.pielou_evenness) }} / {{ "%.4f"|format(report.hhi_concentration) }}</div></div>
  </div>

  {% if ai_analysis %}
  <h2>AI 社区生态综述 <span class="badge">{{ ai_analysis.get('_meta', {}).get('mode', 'ai') }}</span></h2>
  <div class="ai-box">
    <p><strong>核心结论：</strong>{{ ai_analysis.executive_summary }}</p>
    <p><strong>结构多样性评估：</strong>{{ ai_analysis.structural_diversity_assessment }}</p>
    <p><strong>分层与地理特征：</strong>{{ ai_analysis.stratification_and_geography }}</p>
    {% if ai_analysis.subculture_clusters %}
    <p><strong>亚文化圈层：</strong>{% for item in ai_analysis.subculture_clusters %}{{ item.cluster_name }}（{{ item.representative_forums | join("、") }}）{% if not loop.last %}；{% endif %}{% endfor %}</p>
    {% endif %}
    {% if ai_analysis.methodological_caveats %}
    <p><strong>方法论局限：</strong>{{ ai_analysis.methodological_caveats | join("；") }}</p>
    {% endif %}
  </div>
  {% endif %}

  {% if report.related_forums %}
  {% if chart_composition %}
  <h2>一、跨吧人员成分与 95% Wilson 置信区间</h2>
  <div class="chart"><img src="data:image/png;base64,{{ chart_composition }}" alt="Composition Chart" /></div>
  {% endif %}

  <table>
    <thead>
      <tr>
        <th>排名</th><th>关联贴吧</th><th class="num">重合人数</th><th class="num">覆盖率</th>
        <th class="num">95% Wilson CI</th><th class="num">平均等级</th><th class="num">累计经验</th><th class="num">经验亲和度</th>
      </tr>
    </thead>
    <tbody>
      {% for r in report.related_forums[:25] %}
      <tr>
        <td>{{ loop.index }}</td>
        <td><strong>{{ r.fname }}</strong></td>
        <td class="num">{{ r.user_count }}</td>
        <td class="num">{{ "%.2f"|format(r.coverage * 100) }}%</td>
        <td class="num">[{{ "%.1f"|format(r.ci_low * 100) }}%, {{ "%.1f"|format(r.ci_high * 100) }}%]</td>
        <td class="num">Lv.{{ "%.1f"|format(r.mean_level) }}</td>
        <td class="num">{{ "{:,}".format(r.total_exp) }}</td>
        <td class="num">{{ "%.2f"|format(r.exp_weighted_affinity * 100) }}%</td>
      </tr>
      {% endfor %}
    </tbody>
  </table>
  {% endif %}

  {% if chart_levels %}
  <h2>二、群体等级分层与人口统计特征</h2>
  <div class="chart"><img src="data:image/png;base64,{{ chart_levels }}" alt="Level Distribution" /></div>
  {% endif %}

  {% if report.cooccurrence_edges %}
  <h2>三、跨吧显著共现网络（Top PMI / Jaccard）</h2>
  <table>
    <thead>
      <tr><th>节点 A</th><th>节点 B</th><th class="num">共现人数</th><th class="num">Jaccard</th><th class="num">PMI (bits)</th><th class="num">Lift 提升度</th></tr>
    </thead>
    <tbody>
      {% for e in report.cooccurrence_edges[:15] %}
      <tr>
        <td>{{ e.source }}</td><td>{{ e.target }}</td><td class="num">{{ e.co_users }}</td>
        <td class="num">{{ "%.3f"|format(e.jaccard) }}</td><td class="num">{{ "%.3f"|format(e.pmi) }}</td><td class="num">{{ "%.2f"|format(e.lift) }}</td>
      </tr>
      {% endfor %}
    </tbody>
  </table>
  {% endif %}

  <div class="footer">Generated by Tieba Analytics v2.0 (built on lumina37/aiotieba). Statistical intervals use Wilson Score (α=0.05).</div>
</div>
</body>
</html>
""")


USER_HTML_TEMPLATE = _HTML_ENV.from_string("""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Tieba Analytics 用户画像报告 - {{ report.profile.display_name }}</title>
<style>
  body { font-family: -apple-system, BlinkMacSystemFont, "Noto Sans SC", "Segoe UI", sans-serif; color: #0F172A; background: #F8FAFC; margin: 0; padding: 28px; line-height: 1.6; }
  .container { max-width: 1040px; margin: 0 auto; background: #FFFFFF; border-radius: 12px; padding: 36px 42px; box-shadow: 0 4px 24px rgba(15,23,42,0.06); }
  h1 { margin: 0 0 8px 0; font-size: 26px; }
  .subtitle { color: #475569; font-size: 13.5px; margin-bottom: 22px; }
  h2 { font-size: 18px; border-left: 4px solid #4F46E5; padding-left: 10px; margin-top: 28px; }
  .kpi-grid { display: grid; grid-template-columns: repeat(4, 1fr); gap: 14px; margin: 16px 0 24px 0; }
  .kpi { background: #F1F5F9; border-radius: 8px; padding: 14px 16px; }
  .kpi .label { font-size: 12px; color: #64748B; }
  .kpi .value { font-size: 21px; font-weight: 700; margin-top: 4px; }
  .ai-box { background: #EEF2FF; border: 1px solid #C7D2FE; border-radius: 8px; padding: 16px 20px; margin: 16px 0; }
  .chart { text-align: center; margin: 18px 0; }
  .chart img { max-width: 100%; border: 1px solid #E2E8F0; border-radius: 8px; }
  table { width: 100%; border-collapse: collapse; margin: 14px 0; font-size: 13px; }
  th, td { border-bottom: 1px solid #E2E8F0; padding: 8px 10px; text-align: left; }
  th { background: #F8FAFC; font-weight: 600; }
  td.num, th.num { text-align: right; font-variant-numeric: tabular-nums; }
  .tag { display: inline-block; background: #E2E8F0; color: #1E293B; padding: 2px 9px; border-radius: 999px; font-size: 12px; margin: 3px 4px 3px 0; }
  .footer { margin-top: 32px; font-size: 12px; color: #64748B; border-top: 1px solid #E2E8F0; padding-top: 14px; }
</style>
</head>
<body>
<div class="container">
  <h1>{{ report.profile.display_name }} — 用户行为与画像报告</h1>
  <div class="subtitle">
    UID: <code>{{ report.profile.user_id }}</code> · 吧龄: {{ "%.1f"|format(report.profile.age) }} 年 ·
    性别: {{ report.profile.gender }} · IP属地: {{ report.profile.ip_location or "未知" }} ·
    粉丝/关注: {{ report.follower_count }} / {{ report.following_count }}
  </div>

  <div class="kpi-grid">
    <div class="kpi"><div class="label">关注贴吧 / 兴趣熵</div><div class="value">{{ report.followed_forum_count }} / {{ "%.2f"|format(report.forum_interest_entropy) }}b</div></div>
    <div class="kpi"><div class="label">采集主题帖 / 回复</div><div class="value">{{ report.total_collected_threads }} / {{ report.total_collected_posts }}</div></div>
    <div class="kpi"><div class="label">爆发性指数 Burstiness</div><div class="value">{{ "%.3f"|format(report.burstiness) }}</div></div>
    <div class="kpi"><div class="label">熬夜率 / 词汇丰富度</div><div class="value">{{ "%.1f"|format(report.nocturnal_ratio * 100) }}% / {{ "%.3f"|format(report.type_token_ratio) }}</div></div>
  </div>

  {% if ai_analysis %}
  <h2>AI 深度画像分析 ({{ ai_analysis.get('_meta', {}).get('mode', 'ai') }})</h2>
  <div class="ai-box">
    <p><strong>核心画像：</strong>{{ ai_analysis.executive_summary }}</p>
    <p><strong>社区角色定位：</strong>{{ ai_analysis.community_role }}（置信度 {{ ai_analysis.confidence_score if ai_analysis.confidence_score is not none else '--' }}）</p>
    <p><strong>时间行为动力学：</strong>{{ ai_analysis.temporal_behavior_insight }}</p>
    <p><strong>语言风格与互动：</strong>{{ ai_analysis.discourse_and_style.tone_profile }} {{ ai_analysis.discourse_and_style.interaction_pattern }}</p>
    <p><strong>社交资本评估：</strong>{{ ai_analysis.social_capital_assessment }}</p>
    {% if ai_analysis.discourse_and_style.evidence_quotes %}
    <p><strong>证据引用：</strong>{{ ai_analysis.discourse_and_style.evidence_quotes | join("；") }}</p>
    {% endif %}
    {% if ai_analysis.interest_clusters %}
    <p><strong>兴趣圈层：</strong>{% for item in ai_analysis.interest_clusters %}{{ item.cluster }}（{{ item.interpretation }}）{% if not loop.last %}；{% endif %}{% endfor %}</p>
    {% endif %}
    {% if ai_analysis.methodological_limitations %}
    <p><strong>方法论局限：</strong>{{ ai_analysis.methodological_limitations | join("；") }}</p>
    {% endif %}
  </div>
  {% endif %}

  {% if chart_heatmap %}
  <h2>一、24×7 时间行为热力图</h2>
  <div class="chart"><img src="data:image/png;base64,{{ chart_heatmap }}" alt="Activity Heatmap" /></div>
  {% endif %}

  {% if chart_forums %}
  <h2>二、核心常驻贴吧与经验结构</h2>
  <div class="chart"><img src="data:image/png;base64,{{ chart_forums }}" alt="Top Forums" /></div>
  {% endif %}

  {% if report.top_keywords %}
  <h2>三、高频关键词提取</h2>
  <div>
    {% for kw, cnt in report.top_keywords[:20] %}
    <span class="tag">{{ kw }} ({{ cnt }})</span>
    {% endfor %}
  </div>
  {% endif %}

  <div class="footer">Generated by Tieba Analytics v2.0 (built on lumina37/aiotieba).</div>
</div>
</body>
</html>
""")


def _as_text(value: Any) -> str:
    return value if isinstance(value, str) else ("" if value is None else str(value))


def _as_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(v) for v in value if v is not None]
    if isinstance(value, str):
        return [value] if value else []
    return []


def _normalize_cluster_list(
    value: Any, *, name_key: str, forums_key: str, text_keys: tuple[str, ...]
) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    result: list[dict[str, Any]] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        clean: dict[str, Any] = {
            name_key: _as_text(item.get(name_key)),
            forums_key: _as_list(item.get(forums_key)),
        }
        for key in text_keys:
            clean[key] = _as_text(item.get(key))
        result.append(clean)
    return result


def _normalize_forum_ai(ai: Any) -> dict[str, Any] | None:
    if not isinstance(ai, dict):
        return None
    d = dict(ai)
    d["executive_summary"] = _as_text(d.get("executive_summary"))
    d["structural_diversity_assessment"] = _as_text(d.get("structural_diversity_assessment"))
    d["stratification_and_geography"] = _as_text(d.get("stratification_and_geography"))
    d["methodological_caveats"] = _as_list(d.get("methodological_caveats"))
    d["research_hypotheses"] = _as_list(d.get("research_hypotheses"))
    d["subculture_clusters"] = _normalize_cluster_list(
        d.get("subculture_clusters"),
        name_key="cluster_name",
        forums_key="representative_forums",
        text_keys=("statistical_basis",),
    )
    d["_meta"] = d.get("_meta") if isinstance(d.get("_meta"), dict) else {"mode": "unknown"}
    return d


def _normalize_user_ai(ai: Any) -> dict[str, Any] | None:
    if not isinstance(ai, dict):
        return None
    d = dict(ai)
    d["executive_summary"] = _as_text(d.get("executive_summary"))
    d["community_role"] = _as_text(d.get("community_role"))
    d["temporal_behavior_insight"] = _as_text(d.get("temporal_behavior_insight"))
    d["social_capital_assessment"] = _as_text(d.get("social_capital_assessment"))
    d["methodological_limitations"] = _as_list(d.get("methodological_limitations"))
    d["research_hypotheses"] = _as_list(d.get("research_hypotheses"))
    d["interest_clusters"] = _normalize_cluster_list(
        d.get("interest_clusters"),
        name_key="cluster",
        forums_key="evidence_forums",
        text_keys=("intensity", "interpretation"),
    )
    discourse = d.get("discourse_and_style")
    if not isinstance(discourse, dict):
        discourse = {}
    d["discourse_and_style"] = {
        "tone_profile": _as_text(discourse.get("tone_profile")),
        "interaction_pattern": _as_text(discourse.get("interaction_pattern")),
        "evidence_quotes": [
            q for q in discourse.get("evidence_quotes", [])
            if isinstance(q, str)
        ] if isinstance(discourse.get("evidence_quotes"), list) else [],
    }
    d["_meta"] = d.get("_meta") if isinstance(d.get("_meta"), dict) else {"mode": "unknown"}
    raw_score = d.get("confidence_score")
    if isinstance(raw_score, bool) or not isinstance(raw_score, (int, float)):
        d["confidence_score"] = None
    else:
        score = float(raw_score)
        d["confidence_score"] = min(1.0, max(0.0, score)) if math.isfinite(score) else None
    return d


def _md_code(value: Any) -> str:
    """CommonMark-safe inline code span (longer fence than any embedded run)."""
    text = _as_text(value).replace("\r", " ").replace("\n", " ").strip()
    if not text:
        text = "—"
    fence_len = max((len(run) for run in re.findall(r"`+", text)), default=0) + 1
    fence = "`" * fence_len
    return f"{fence} {text} {fence}" if text.startswith("`") or text.endswith("`") else f"{fence}{text}{fence}"


_MD_BLOCK_MARKER = re.compile(
    # Setext 下划线在 CommonMark 里 1 个字符即成立（"=" / "-"），带空格的
    # "_ _ _" 也是合法水平线；两者都要拦，否则外部文本可注入标题/分割线。
    r"^(?:#{1,6}(?:\s|$)|[-+*](?:\s|$)|\d+[.)](?:\s|$)|(?:={1,}|-{1,})\s*$|(?:[-*_][ \t]*){3,}\s*$)"
)
_MD_FENCE_OPEN = re.compile(r"[`~]{3,}")


def _md_block(value: Any) -> str:
    """Escape line-start block markers so external text cannot create blocks."""
    lines = []
    for raw in _as_text(value).splitlines() or [""]:
        # 去掉全部前导空白：单次剥离 4 空格仍放过 \t 与 8 空格以上的行，
        # 渲染时依旧会成为缩进代码块并吞掉后续内容。
        line = raw.lstrip(" \t")
        line = line.replace("<", "&lt;").replace(">", "&gt;")
        # Backslash first: without it "\\[x\\](url)" rendered back to a live link
        # (and "!\\[x\\]" to a remote tracking image) in CommonMark/GFM.
        line = line.replace("\\", "\\\\")
        for marker in ("[", "]"):
            line = line.replace(marker, "\\" + marker)
        stripped = line.lstrip()
        fence = _MD_FENCE_OPEN.match(stripped)
        if fence:
            # 逐字符转义围栏，行首的反引号围栏不再截断后续报告。
            escaped = "".join("\\" + char for char in fence.group())
            lines.append(escaped + stripped[fence.end():])
        elif _MD_BLOCK_MARKER.match(stripped):
            ordered = re.match(r"^(\d+)([.)](?:\s|$))", stripped)
            if ordered:
                # "\" + "1." 里的反斜杠-数字在 CommonMark 中不是转义，会渲染出
                # 字面反斜杠；转义序号后的标点才能阻止有序列表解析。
                lines.append(stripped[: ordered.start(2)] + "\\" + stripped[ordered.start(2):])
            else:
                lines.append("\\" + stripped)
        else:
            lines.append(line)
    return "  \n".join(lines)


def _md_cell(value: Any) -> str:
    text = _as_text(value)
    text = text.replace("\\", "\\\\").replace("`", "\\`")
    text = text.replace("<", "&lt;").replace(">", "&gt;")
    for marker in ("[", "]"):
        text = text.replace(marker, "\\" + marker)
    return text.replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def atomic_write_text(out: Path, text: str) -> Path:
    """BUG-08: mkstemp + os.replace 原子写盘，进程中断不留半截文件。"""
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=out.parent, prefix=".report_", suffix=out.suffix)
    os.close(fd)
    try:
        Path(tmp_name).write_text(text, encoding="utf-8")
        os.replace(tmp_name, out)
    finally:
        Path(tmp_name).unlink(missing_ok=True)
    return out


def _write_report(out: Path, text: str, base_dir: str | Path | None = None) -> Path:
    if base_dir is not None:
        root = Path(base_dir).resolve()
        if not out.resolve().is_relative_to(root):
            raise ValueError(f"报告路径越界: {out}")
    out.parent.mkdir(parents=True, exist_ok=True)
    return atomic_write_text(out, text)


def generate_forum_html_report(
    report: ForumAnalyticsReport,
    output_path: str | Path,
    ai_analysis: dict[str, Any] | None = None,
    *,
    base_dir: str | Path | None = None,
) -> Path:
    ai_analysis = _normalize_forum_ai(ai_analysis)
    out = Path(output_path)
    html = FORUM_HTML_TEMPLATE.render(
        report=report,
        ai_analysis=ai_analysis,
        # BUG-08: meta.total_sampled_users is caller-supplied and often left at 0;
        # the report own user_tiers are what the analysis actually saw. Mirror
        # ai/profiler.py so the header cannot disagree with the AI summary.
        total_sampled_users=sum(report.user_tiers.values()) or report.meta.total_sampled_users,
        chart_composition=plot_forum_composition_ci(report),
        chart_levels=plot_forum_level_distribution(report),
    )
    return _write_report(out, html, base_dir)


def generate_user_html_report(
    report: UserAnalyticsReport,
    output_path: str | Path,
    ai_analysis: dict[str, Any] | None = None,
    *,
    base_dir: str | Path | None = None,
) -> Path:
    ai_analysis = _normalize_user_ai(ai_analysis)
    out = Path(output_path)
    html = USER_HTML_TEMPLATE.render(
        report=report,
        ai_analysis=ai_analysis,
        chart_heatmap=plot_user_activity_heatmap(report),
        chart_forums=plot_user_top_forums(report),
    )
    return _write_report(out, html, base_dir)


def generate_forum_markdown_report(
    report: ForumAnalyticsReport,
    output_path: str | Path,
    ai_analysis: dict[str, Any] | None = None,
    *,
    base_dir: str | Path | None = None,
) -> Path:
    ai_analysis = _normalize_forum_ai(ai_analysis)
    out = Path(output_path)
    lines = [
        f"# {_md_cell(report.meta.forum_name)}吧 — 多维度社区成分统计报告",
        "",
        f"- 快照 ID: {_md_code(report.meta.snapshot_id)}",
        f"- 采样策略: {_md_code(report.meta.sampling_strategy)}（准出 ≥ Lv.{report.meta.level_to_out}，准入 ≥ Lv.{report.meta.level_to_valid}）",
        f"- 有效公开样本 / 总采样: **{report.valid_user_count} / {sum(report.user_tiers.values()) or report.meta.total_sampled_users}**（隐私隐藏率 {report.privacy_hidden_rate:.1%}）",
        f"- 信息论与集中度: Shannon 熵 `{report.shannon_entropy_bits:.3f} bits`，Pielou 均匀度 `{report.pielou_evenness:.3f}`，HHI `{report.hhi_concentration:.4f}`，目标吧等级 Gini `{report.target_level_gini:.3f}`",
        "",
    ]
    if ai_analysis:
        lines += [
            "## AI 社区生态综述",
            "",
            _md_block(ai_analysis.get("executive_summary", "")),
            "",
        ]
        clusters = ai_analysis.get("subculture_clusters") or []
        if clusters:
            lines.append("- **亚文化圈层**：" + "；".join(
                _md_cell(f"{c.get('cluster_name', '')}（{'、'.join(c.get('representative_forums', []))}）")
                for c in clusters if isinstance(c, dict)
            ))
            lines.append("")
        hypotheses = ai_analysis.get("research_hypotheses") or []
        if hypotheses:
            lines.append("**研究假设**：")
            lines.extend(f"- {_md_cell(h)}" for h in hypotheses)
            lines.append("")
    lines += [
        "## Top 20 关联贴吧成分（含 95% Wilson 置信区间）",
        "",
        "| 排名 | 贴吧 | 重合人数 | 覆盖率 | 95% Wilson CI | 平均等级 | 累计经验 | 经验亲和度 |",
        "|---:|---|---:|---:|---|---:|---:|---:|",
    ]
    for idx, r in enumerate(report.related_forums[:20], 1):
        lines.append(
            f"| {idx} | {_md_cell(r.fname)} | {r.user_count} | {r.coverage:.2%} | "
            f"[{r.ci_low:.1%}, {r.ci_high:.1%}] | Lv.{r.mean_level:.1f} | {r.total_exp:,} | {r.exp_weighted_affinity:.2%} |"
        )
    return _write_report(out, "\n".join(lines) + "\n", base_dir)


def generate_user_markdown_report(
    report: UserAnalyticsReport,
    output_path: str | Path,
    ai_analysis: dict[str, Any] | None = None,
    *,
    base_dir: str | Path | None = None,
) -> Path:
    ai_analysis = _normalize_user_ai(ai_analysis)
    out = Path(output_path)
    peak_txt = f"{report.peak_hour_cst:02d}:00" if report.peak_hour_cst is not None else "--"
    lines = [
        f"# {_md_cell(report.profile.display_name)} — 用户行为与画像分析报告",
        "",
        f"- 基础属性: UID `{report.profile.user_id}` · 吧龄 `{report.profile.age:.1f} 年` · 性别 {_md_code(report.profile.gender)} · IP {_md_code(report.profile.ip_location or '未知')}",
        f"- 关注结构: 关注 `{report.followed_forum_count}` 个吧（兴趣熵 `{report.forum_interest_entropy:.3f} bits`，经验 Gini `{report.forum_exp_gini:.3f}`）",
        f"- 时间动力学: 主题帖 `{report.total_collected_threads}` · 回复 `{report.total_collected_posts}` · 峰值 `{peak_txt}` · 熬夜率 `{report.nocturnal_ratio:.1%}` · Burstiness `{report.burstiness:.3f}`",
        f"- 社交资本: 粉丝 `{report.follower_count}` / 关注 `{report.following_count}`（粉关比 `{report.follower_following_ratio:.2f}`，互关率 `{report.reciprocity_rate:.1%}`）",
        "",
    ]
    if ai_analysis:
        summary = _md_block(ai_analysis.get("executive_summary", "")).replace("  \n", "\n")
        summary = summary.replace("\n", "\n  ")
        lines += [
            "## AI 用户画像结论",
            "",
            f"- **角色定位**: {_md_cell(ai_analysis.get('community_role', ''))}（置信度 {ai_analysis.get('confidence_score') if ai_analysis.get('confidence_score') is not None else '--'}）",
            f"- **摘要**: {summary}",
            f"- **时间行为**: {_md_cell(ai_analysis.get('temporal_behavior_insight', ''))}",
            "",
        ]
        quotes = (ai_analysis.get("discourse_and_style") or {}).get("evidence_quotes") or []
        if quotes:
            lines.append(f"- **证据引用**: {'；'.join(_md_cell(q) for q in quotes)}")
            lines.append("")
    return _write_report(out, "\n".join(lines) + "\n", base_dir)
