"""Publication-quality Matplotlib charts encoded as Base64 PNGs."""

from __future__ import annotations

import base64
import io
import logging
import math
import os
import threading

import matplotlib
matplotlib.use("Agg")
import matplotlib.font_manager as font_manager
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
import numpy as np

from ..analytics.forum_stats import ForumAnalyticsReport
from ..analytics.user_stats import UserAnalyticsReport

logger = logging.getLogger(__name__)


def _pick_cjk_font() -> str:
    override = (os.getenv("TIEBA_CHART_FONT") or "").strip()
    # Sorted for determinism across PYTHONHASHSEED values.
    available = sorted({f.name for f in font_manager.fontManager.ttflist})
    if override:
        if override in available:
            return override
        logger.warning("TIEBA_CHART_FONT=%r 不存在于系统字体，回退自动探测", override)
    for name in (
        "Microsoft YaHei", "SimHei", "PingFang SC", "Noto Sans CJK SC",
        "Noto Sans SC", "Source Han Sans SC", "WenQuanYi Zen Hei",
        "Noto Serif CJK SC",
    ):
        if name in available:
            return name
    # Prefer simplified-Chinese variants before generic CJK families.
    for prefix in (
        "Noto Sans CJK SC", "Noto Sans SC", "Source Han Sans SC",
        "Source Han Sans CN", "Noto Serif CJK SC", "Noto Sans CJK",
        "Source Han Sans", "Noto Serif CJK", "WenQuanYi",
    ):
        for name in available:
            if prefix in name:
                return name
    logger.warning("No CJK font found; charts will use DejaVu Sans (Chinese may show as boxes). Set TIEBA_CHART_FONT to a font name.")
    return "DejaVu Sans"


_FONT_CACHE: dict[str, str] = {}


# Reentrant: _fig_to_b64 holds the lock across savefig() and calls _ensure_font(),
# which must be able to take the same lock.
_PLOT_LOCK = threading.RLock()


def _ensure_font() -> str:
    """Re-evaluate the chart font lazily so ``.env`` loaded after import works."""
    env = (os.getenv("TIEBA_CHART_FONT") or "").strip()
    with _PLOT_LOCK:
        cached = _FONT_CACHE.get(env)
        if cached is None:
            cached = _pick_cjk_font()
            _FONT_CACHE[env] = cached
        # Always re-apply: a cache hit after switching back must restore rcParams.
        matplotlib.rcParams["font.sans-serif"] = [cached, "DejaVu Sans"]
    return cached


_CJK_FONT_NAME = _ensure_font()
matplotlib.rcParams["axes.unicode_minus"] = False
# Forum/user names are external text; a pair of "$" must never be parsed as TeX.
matplotlib.rcParams["text.parse_math"] = False


def _fig_to_b64(fig: Figure) -> str:
    buf = io.BytesIO()
    try:
        with _PLOT_LOCK:
            # rcParams are process-global: resolving the font outside this lock
            # left a window where another thread could overwrite font.sans-serif
            # between the assignment and savefig().
            _ensure_font()
            FigureCanvasAgg(fig)
            fig.savefig(buf, format="png", bbox_inches="tight")
        return base64.b64encode(buf.getvalue()).decode("ascii")
    finally:
        buf.close()
        fig.clear()


def plot_forum_composition_ci(report: ForumAnalyticsReport, top_n: int = 15) -> str:
    """Horizontal bar chart of Top-N related forums with 95% Wilson Score CI error bars."""
    if top_n <= 0:
        return ""
    items = list(reversed(report.related_forums[:top_n]))
    if not items:
        return ""
    labels = [f"{r.fname} (n={r.user_count})" for r in items]
    covs = np.nan_to_num(np.asarray([r.coverage * 100.0 for r in items], dtype=float), nan=0.0, posinf=0.0, neginf=0.0)
    err_low = np.nan_to_num(np.asarray([max(0.0, (r.coverage - r.ci_low) * 100.0) for r in items], dtype=float), nan=0.0, posinf=0.0, neginf=0.0)
    err_high = np.nan_to_num(np.asarray([max(0.0, (r.ci_high - r.coverage) * 100.0) for r in items], dtype=float), nan=0.0, posinf=0.0, neginf=0.0)

    fig = Figure(figsize=(8.6, max(4.0, 0.36 * len(items) + 1.2)))
    ax = fig.subplots()
    y = np.arange(len(items))
    ax.barh(y, covs, xerr=[err_low, err_high], color="#2563EB", alpha=0.86, ecolor="#1E293B", capsize=3)
    ax.set_yticks(y)
    ax.set_yticklabels(labels, fontsize=9)
    ax.set_xlabel("Coverage Among Valid Users (%) with 95% Wilson CI", fontsize=9.5)
    ax.set_title(f"Top-{len(items)} Cross-Forum Composition: {report.meta.forum_name}", fontsize=11, fontweight="bold")
    ax.grid(axis="x", linestyle="--", alpha=0.35)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    return _fig_to_b64(fig)


def plot_forum_level_distribution(report: ForumAnalyticsReport) -> str:
    """Bar chart of target forum member level distribution."""
    if not report.level_distribution:
        return ""
    levels = sorted(report.level_distribution.keys())
    counts = [float(report.level_distribution[lv]) for lv in levels]
    # L-08: 反序列化或外部构造的对象可能缺失 mean 键、counts 可能含
    # NaN/inf，直接下标访问会抛 KeyError/产生坏图。
    counts = [c if math.isfinite(c) else 0.0 for c in counts]
    mean = 0.0
    if isinstance(report.target_level_stats, dict):
        try:
            mean = float(report.target_level_stats.get("mean", 0.0))
        except (TypeError, ValueError):
            mean = 0.0
        if not math.isfinite(mean):
            mean = 0.0

    fig = Figure(figsize=(7.6, 3.6))
    ax = fig.subplots()
    ax.bar([f"Lv.{lv}" for lv in levels], counts, color="#0D9488", alpha=0.88)
    ax.set_ylabel("Member Count", fontsize=9.5)
    ax.set_title(
        f"Member Level Stratification (Gini={report.target_level_gini:.3f}, Mean={mean:.2f})",
        fontsize=10.5,
        fontweight="bold",
    )
    ax.grid(axis="y", linestyle="--", alpha=0.35)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    return _fig_to_b64(fig)


def plot_user_activity_heatmap(report: UserAnalyticsReport) -> str:
    """7x24 temporal activity heatmap (CST)."""
    mat = np.asarray(report.heatmap_7x24, dtype=float)
    if mat.shape != (7, 24):
        return ""
    if not np.isfinite(mat).all():
        mat = np.nan_to_num(mat, nan=0.0, posinf=0.0, neginf=0.0)
    if float(mat.sum()) == 0.0:
        return ""
    fig = Figure(figsize=(9.2, 3.2))
    ax = fig.subplots()
    im = ax.imshow(mat, aspect="auto", cmap="YlGnBu")
    ax.set_yticks(range(7))
    ax.set_yticklabels(["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"], fontsize=9)
    ax.set_xticks(range(0, 24, 2))
    ax.set_xticklabels([f"{h:02d}h" for h in range(0, 24, 2)], fontsize=8.5)
    ax.set_xlabel("Hour of Day (UTC+8 / CST)", fontsize=9.5)
    peak_txt = f"{report.peak_hour_cst:02d}:00" if report.peak_hour_cst is not None else "--"
    ax.set_title(
        f"Temporal Activity Heatmap (Peak={peak_txt}, Burstiness B={report.burstiness:.2f})",
        fontsize=10.5,
        fontweight="bold",
    )
    cbar = fig.colorbar(im, ax=ax, pad=0.02)
    cbar.set_label("Posts + Threads", fontsize=8.5)
    return _fig_to_b64(fig)


def plot_user_top_forums(report: UserAnalyticsReport, top_n: int = 12) -> str:
    """Horizontal bar chart of a user's top followed forums by effective experience."""
    if top_n <= 0:
        return ""
    items = list(reversed(report.top_followed_forums[:top_n]))
    if not items:
        return ""
    labels = [f"{x['fname']} (Lv.{x['level']})" for x in items]
    exps = np.nan_to_num(
        np.asarray([x["exp"] for x in items], dtype=float), nan=0.0, posinf=0.0, neginf=0.0
    )

    fig = Figure(figsize=(8.2, max(3.4, 0.34 * len(items) + 1.0)))
    ax = fig.subplots()
    y = np.arange(len(items))
    ax.barh(y, exps, color="#4F46E5", alpha=0.86)
    ax.set_yticks(y)
    ax.set_yticklabels(labels, fontsize=9)
    ax.set_xlabel("Experience Points (Exp)", fontsize=9.5)
    ax.set_title(
        f"Top Followed Forums by Experience (Entropy H={report.forum_interest_entropy:.2f} bits)",
        fontsize=10.5,
        fontweight="bold",
    )
    ax.grid(axis="x", linestyle="--", alpha=0.35)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    return _fig_to_b64(fig)
