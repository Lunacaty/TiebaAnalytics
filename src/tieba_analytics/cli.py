"""Modern Click + Rich CLI for Tieba Analytics."""

from __future__ import annotations

import asyncio
import json
import math
import sqlite3
from pathlib import Path
from typing import Any

import click
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from .ai.profiler import AIProfiler
from .analytics.affinity import analyze_affinity
from .analytics.forum_stats import (
    analyze_forum_snapshot,
    compare_forum_snapshots,
    discover_related_candidates,
    export_cooccurrence_gexf,
)
from .analytics.history_stats import analyze_history
from .analytics.user_stats import analyze_user_dataset
from .collector.forum_collector import ForumCollector
from .collector.gateway import TiebaGateway, UpstreamCollectionError
from .collector.activity_history import build_periods, parse_date_to_ts
from .collector.cache import CollectionService
from .config import AppConfig
from .reporting.report_generator import (
    atomic_write_text,
    generate_forum_html_report,
    generate_forum_markdown_report,
    generate_user_html_report,
    generate_user_markdown_report,
)
from .storage.database import AnalyticsDatabase

console = Console()

# SQLite 的整数是 64 位有符号；任何落库的整数参数都必须守住这个上界，
# 否则 sqlite3 会抛 OverflowError（API 返回 500、CLI 打印原始 traceback）。
MAX_SQLITE_INT = (1 << 63) - 1


def _run_async(fn) -> None:
    try:
        asyncio.run(fn())
    except (ValueError, UpstreamCollectionError, RuntimeError, TimeoutError, OSError) as exc:
        # Upstream (aiotieba/aiohttp) errors surface as one friendly line, never a traceback.
        raise click.ClickException(str(exc)) from exc


def _finite(value: float, name: str) -> float:
    """Reject NaN/inf: ``click.FloatRange`` only compares, so both slip through."""
    if not math.isfinite(value):
        raise click.BadParameter(f"{name} 必须是有限数值（不能为 nan/inf）", param_hint=f"--{name}")
    return value


def _required_name(value: str, name: str) -> str:
    """Trim a positional forum/user argument and reject a blank one."""
    text = (value or "").strip()
    if not text:
        raise click.BadParameter(f"{name} 不能为空")
    return text


def _is_loopback(host: str) -> bool:
    """True when binding ``host`` cannot expose the service beyond this machine.

    An empty host is NOT loopback: ``sock.bind(("", port))`` binds INADDR_ANY
    (every interface), so treating it as local silently disabled the token
    warning for a fully exposed service. Only literal IPs are accepted: a
    hostname such as ``127.0.0.1.nip.io`` is not a loopback address.
    """
    text = (host or "").strip().strip("[]").lower()
    if not text:
        return False
    if text == "localhost":
        return True
    import ipaddress

    try:
        return ipaddress.ip_address(text).is_loopback
    except ValueError:
        return False


def _safe_name(value: Any, default: str = "unknown") -> str:
    """Make an arbitrary forum/user string safe as a single file-name component.

    Strips path separators and traversal segments so a tampered ``snapshot_id``
    (e.g. ``../../etc/passwd``) can never escape the target directory.
    """
    text = str(value or default).strip()
    cleaned = "".join(ch if (ch.isalnum() or ch in "-_.() ") else "_" for ch in text)
    cleaned = cleaned.replace(" ", "_").strip("._")
    cleaned = cleaned.replace("..", "_")
    # M-15: 按 UTF-8 字节预算截断而非字符数——中文 3 字节/字，80 个中文
    # 字符拼上前后缀即超过 Linux NAME_MAX=255 字节，写盘触发 ENAMETOOLONG。
    max_bytes = 180
    out: list[str] = []
    used = 0
    for ch in cleaned:
        size = len(ch.encode("utf-8"))
        if used + size > max_bytes:
            break
        out.append(ch)
        used += size
    return ("".join(out) or default)


def _print_rows(rows: list[dict[str, Any]], columns: list[tuple[str, str]], title: str) -> None:
    table = Table(title=title)
    for key, label in columns:
        table.add_column(label)
    for row in rows:
        table.add_row(
            *["" if row.get(key) is None else escape(str(row.get(key))) for key, _ in columns]
        )
    console.print(table)


def _print_forum_table(report: Any, top_n: int = 15) -> None:
    table = Table(title=f"{escape(str(report.meta.forum_name))}吧 — Top {top_n} 关联贴吧成分 (有效样本 N={report.valid_user_count})")
    table.add_column("排名", justify="right")
    table.add_column("贴吧")
    table.add_column("重合人数", justify="right")
    table.add_column("覆盖率", justify="right")
    table.add_column("95% Wilson CI", justify="right")
    table.add_column("均值等级", justify="right")
    table.add_column("累计经验", justify="right")
    for i, r in enumerate(report.related_forums[:top_n], 1):
        table.add_row(
            str(i),
            escape(str(r.fname)),
            str(r.user_count),
            f"{r.coverage:.1%}",
            f"[{r.ci_low:.1%}, {r.ci_high:.1%}]",
            f"Lv.{r.mean_level:.1f}",
            f"{r.total_exp:,}",
        )
    console.print(table)


@click.group()
@click.option("--db", default=None, help="SQLite 数据库路径（默认读取 TIEBA_DB_PATH）")
@click.pass_context
def main(ctx: click.Context, db: str | None) -> None:
    """Tieba Analytics: 基于 aiotieba 的贴吧数据分析与 AI 画像工具。"""
    try:
        cfg = AppConfig.from_env()
    except ValueError as exc:
        # 非法环境变量（如未知 LLM_PROVIDER）不应向用户倾倒原始 traceback。
        raise click.ClickException(f"配置加载失败: {exc}") from exc
    if db:
        cfg.db_path = Path(db)
    ctx.obj = cfg


@main.command()
@click.argument("forum_name")
@click.option("--strategy", type=click.Choice(["member_list", "rank_list", "active_threads"]), default="member_list")
@click.option("--pages", default=10, type=click.IntRange(1, 500), show_default=True, help="采集页数")
@click.option("--max-members", default=7000, type=click.IntRange(0, 12000), show_default=True, help="最多分析成员数（超出均匀抽样；0=不限，受 12000 硬上限）")
@click.option("--follow-pages", "follow_forum_pages", default=200, type=click.IntRange(1, 200), show_default=True, help="每个成员最多抓取关注吧页数（200=尽量抓全）")
@click.option("--level-out", default=4, type=click.IntRange(1, 18), show_default=True, help="目标吧准出等级")
@click.option("--level-valid", default=4, type=click.IntRange(1, 18), show_default=True, help="关联吧准入等级")
@click.option("--no-ai", is_flag=True, help="禁用 AI 生态综述")
@click.option("--refresh", is_flag=True, help="忽略缓存，强制重新采集（仍可从断点续采）")
@click.option("--restart", is_flag=True, help="忽略断点，从头重新采集")
@click.option("--max-age-hours", default=168, type=click.IntRange(min=0), show_default=True, help="当前数据的缓存有效期（小时）")
@click.option("--out-dir", default=None, help="报告输出目录")
@click.pass_obj
def forum(
    cfg: AppConfig,
    forum_name: str,
    strategy: str,
    pages: int,
    max_members: int,
    follow_forum_pages: int,
    level_out: int,
    level_valid: int,
    no_ai: bool,
    refresh: bool,
    restart: bool,
    max_age_hours: int,
    out_dir: str | None,
) -> None:
    """采集并分析单个贴吧的人员成分与多维生态指标。"""
    forum_name = _required_name(forum_name, "吧名")

    async def _run() -> None:
        db = AnalyticsDatabase(cfg.db_path)
        async with TiebaGateway(cfg.tieba) as gw:
            service = CollectionService(db, gw)
            meta, samples = await service.forum_composition(
                forum_name,
                strategy=strategy,
                pages=pages,
                level_to_out=level_out,
                level_to_valid=level_valid,
                max_members=(max_members if max_members and max_members > 0 else None),
                follow_forum_pages=follow_forum_pages,
                refresh=refresh,
                restart=restart,
                max_age_seconds=max_age_hours * 3600,
            )
        report = analyze_forum_snapshot(meta, samples)
        ai_res = None if no_ai else await AIProfiler(cfg.llm).analyze_forum(report)
        if ai_res:
            db.save_ai_analysis("forum", meta.snapshot_id, ai_res["_meta"]["model"], ai_res)

        _print_forum_table(report)
        target_dir = Path(out_dir) if out_dir else cfg.output_dir
        safe_sid = _safe_name(str(meta.snapshot_id), "snapshot")
        html_path = generate_forum_html_report(report, target_dir / f"forum_{safe_sid}.html", ai_res)
        md_path = generate_forum_markdown_report(report, target_dir / f"forum_{safe_sid}.md", ai_res)
        gexf_path = export_cooccurrence_gexf(report, target_dir / f"network_{safe_sid}.gexf")
        console.print(f"[green]快照已保存:[/green] {escape(str(meta.snapshot_id))}")
        console.print(f"[green]报告输出:[/green] {escape(str(html_path))} | {escape(str(md_path))} | {escape(str(gexf_path))}")

    _run_async(_run)


@main.command()
@click.argument("snapshot_id")
@click.argument("sub_forum_name")
@click.option("--level-valid", default=4, type=click.IntRange(1, 18), show_default=True)
@click.pass_obj
def drilldown(cfg: AppConfig, snapshot_id: str, sub_forum_name: str, level_valid: int) -> None:
    """基于已有快照对某关联吧人群执行交叉成分二次下钻（离线零请求）。"""
    snapshot_id = _required_name(snapshot_id, "快照 ID")
    sub_forum_name = _required_name(sub_forum_name, "关联吧名")
    db = AnalyticsDatabase(cfg.db_path)
    try:
        parent_meta, parent_samples = db.load_forum_snapshot(snapshot_id)
    except KeyError as exc:
        raise click.ClickException(f"快照不存在: {snapshot_id}") from exc
    meta, samples = ForumCollector.build_drilldown_snapshot(
        parent_meta, parent_samples, sub_forum_name, level_to_valid=level_valid
    )
    db.save_forum_snapshot(meta, samples)
    report = analyze_forum_snapshot(meta, samples)
    _print_forum_table(report)
    console.print(f"[green]下钻快照已保存:[/green] {escape(str(meta.snapshot_id))} (样本 N={report.valid_user_count})")


@main.command()
@click.argument("identifier")
@click.option("--thread-pages", default=5, type=click.IntRange(1, 200), show_default=True, help="主帖最多抓取页数（200=尽量抓全）")
@click.option("--post-pages", default=5, type=click.IntRange(1, 200), show_default=True, help="回复最多抓取页数（200=尽量抓全）")
@click.option("--follow-pages", default=10, type=click.IntRange(1, 200), show_default=True, help="关注吧最多抓取页数（200=尽量抓全）")
@click.option("--no-ai", is_flag=True, help="禁用 AI 深度画像")
@click.option("--refresh", is_flag=True, help="忽略缓存，强制重新采集（仍可从断点续采）")
@click.option("--restart", is_flag=True, help="忽略断点，从头重新采集")
@click.option("--max-age-hours", default=168, type=click.IntRange(min=0), show_default=True, help="当前数据的缓存有效期（小时）")
@click.option("--out-dir", default=None)
@click.pass_obj
def user(
    cfg: AppConfig,
    identifier: str,
    thread_pages: int,
    post_pages: int,
    follow_pages: int,
    no_ai: bool,
    refresh: bool,
    restart: bool,
    max_age_hours: int,
    out_dir: str | None,
) -> None:
    """采集指定用户的历史主题帖、评论回复、关注信息并生成 AI 画像。"""
    identifier = _required_name(identifier, "用户标识")
    ident: str | int = identifier
    if identifier.isascii() and identifier.isdigit():
        if len(identifier) > 19:
            raise click.BadParameter("user_id 超出 64 位整数范围")
        number = int(identifier)
        if not (1 <= number <= (1 << 63) - 1):
            raise click.BadParameter("user_id 必须为 1..2^63-1 的正整数")
        ident = number

    async def _run() -> None:
        db = AnalyticsDatabase(cfg.db_path)
        async with TiebaGateway(cfg.tieba) as gw:
            service = CollectionService(db, gw)
            dataset = await service.user_dataset(
                ident,
                thread_pages=thread_pages,
                post_pages=post_pages,
                follow_forum_pages=follow_pages,
                refresh=refresh,
                restart=restart,
                max_age_seconds=max_age_hours * 3600,
            )
        report = analyze_user_dataset(dataset)
        ai_res = None if no_ai else await AIProfiler(cfg.llm).analyze_user(dataset, report)
        if ai_res:
            db.save_ai_analysis("user", dataset.profile.canonical_key, ai_res["_meta"]["model"], ai_res)

        target_dir = Path(out_dir) if out_dir else cfg.output_dir
        # Keep the full identity in the slug so two users sharing a 24-char
        # prefix cannot overwrite each other's reports.
        slug = _safe_name(dataset.profile.canonical_key or dataset.profile.user_id, "user")
        html_path = generate_user_html_report(report, target_dir / f"user_{slug}.html", ai_res)
        md_path = generate_user_markdown_report(report, target_dir / f"user_{slug}.md", ai_res)
        console.print(f"[bold cyan]用户:[/bold cyan] {escape(str(dataset.profile.display_name))} | 关注吧: {report.followed_forum_count} | 主题帖: {report.total_collected_threads} | 回复: {report.total_collected_posts}")
        if ai_res:
            console.print(f"[bold magenta]AI 摘要:[/bold magenta] {escape(str(ai_res.get('executive_summary', '')))}")
        console.print(f"[green]报告输出:[/green] {escape(str(html_path))} | {escape(str(md_path))}")

    _run_async(_run)


@main.command()
@click.argument("snapshot_a")
@click.argument("snapshot_b")
@click.pass_obj
def compare(cfg: AppConfig, snapshot_a: str, snapshot_b: str) -> None:
    """对两个贴吧快照执行卡方检验 + Benjamini-Hochberg FDR 多重校正对比。"""
    db = AnalyticsDatabase(cfg.db_path)
    try:
        rep_a = analyze_forum_snapshot(*db.load_forum_snapshot(snapshot_a))
        rep_b = analyze_forum_snapshot(*db.load_forum_snapshot(snapshot_b))
    except KeyError as exc:
        raise click.ClickException(str(exc)) from exc
    comp = compare_forum_snapshots(rep_a, rep_b)
    console.print(
        f"[bold]{escape(str(comp.forum_a))}[/bold] (N={comp.n_a}) vs [bold]{escape(str(comp.forum_b))}[/bold] (N={comp.n_b}) | "
        f"Cosine={comp.cosine_similarity:.3f} | JSD={comp.jensen_shannon_divergence:.3f} bits"
    )
    table = Table(title="统计显著差异伴生吧 (BH-FDR)")
    table.add_column("贴吧")
    table.add_column("A覆盖率", justify="right")
    table.add_column("B覆盖率", justify="right")
    table.add_column("差值(pp)", justify="right")
    table.add_column("log2OR", justify="right")
    table.add_column("q-value(FDR)", justify="right")
    table.add_column("显著")
    for item in comp.items[:20]:
        table.add_row(
            escape(str(item.fname)),
            f"{item.rate_a:.1%}",
            f"{item.rate_b:.1%}",
            f"{item.diff_pp:+.1f}",
            f"{item.log2_odds_ratio:+.2f}",
            f"{item.q_value_fdr:.4f}",
            "*" if item.significant else "",
        )
    console.print(table)


@main.command()
@click.argument("snapshot_id")
@click.option("--out-dir", default=None)
@click.pass_obj
def export(cfg: AppConfig, snapshot_id: str, out_dir: str | None) -> None:
    """导出快照为 CSV 二分边表、JSON 统计汇总与 Gephi GEXF 网络文件。"""
    db = AnalyticsDatabase(cfg.db_path)
    try:
        meta, samples = db.load_forum_snapshot(snapshot_id)
    except KeyError as exc:
        raise click.ClickException(f"快照不存在: {snapshot_id}") from exc
    report = analyze_forum_snapshot(meta, samples)
    target_dir = Path(out_dir) if out_dir else cfg.output_dir
    safe_sid = _safe_name(str(snapshot_id), "snapshot")
    # L-06: 同步命令必须像 _run_async 一样把写盘 OSError 转成可读的 ClickException，
    # 否则路径冲突/无权限时会直接倾倒原始 traceback。
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        csv_path = db.export_snapshot_csv(snapshot_id, target_dir / f"{safe_sid}_edges.csv")
        json_path = target_dir / f"{safe_sid}_stats.json"
        # BUG-08: 原子写盘，进程中断不留半截 JSON。
        atomic_write_text(json_path, json.dumps(report.to_dict(), ensure_ascii=False, indent=2, allow_nan=False))
        gexf_path = export_cooccurrence_gexf(report, target_dir / f"{safe_sid}_network.gexf")
    except OSError as exc:
        raise click.ClickException(f"导出失败: {exc}") from exc
    console.print(f"[green]已导出:[/green] {escape(str(csv_path))} | {escape(str(json_path))} | {escape(str(gexf_path))}")


@main.command()
@click.argument("center_forum")
@click.option("--forums", default="", help="逗号分隔的其他吧名")
@click.option("--discover", "discover_n", default=0, type=click.IntRange(0, 30), show_default=True, help="从中心吧成分中自动选取 Top N 关联吧加入家族（上限 30，与 REST API 一致）")
@click.option("--match", default="", help="discover 时只保留名字包含该子串的关联吧（如 硬件）")
@click.option("--pages", default=3, type=click.IntRange(1, 500), show_default=True, help="每个吧采集的成员列表页数")
@click.option("--sample", "sample_per_forum", default=7000, type=click.IntRange(0, 12000), show_default=True, help="每个吧最多分析的成员数（0=不限；超出均匀抽样）")
@click.option("--level-valid", default=4, type=click.IntRange(1, 18), show_default=True, help="关联吧准入等级")
@click.option("--distance", "distance_metric", type=click.Choice(["hellinger", "jsd", "aitchison", "cosine"]), default="hellinger", show_default=True)
@click.option("--weight", type=click.Choice(["tfidf", "count", "proportion", "binary"]), default="tfidf", show_default=True)
@click.option("--embedding", "embedding_method", type=click.Choice(["mds", "ca"]), default="mds", show_default=True, help="二维降维方式：mds=严格对齐所选距离矩阵（推荐），ca=列联表卡方视角")
@click.option("--cluster-threshold", default=0.25, type=click.FloatRange(0.0, 1.0), show_default=True)
@click.option("--center", "manual_center", default="", help="手动指定中心吧（留空则按全维距离 Medoid 自动判定）")
@click.option("--axes", default="", help="降维坐标轴，逗号分隔，如 A吧,B吧（可任意多个）")
@click.option("--dims", default=0, type=click.IntRange(min=0), show_default=True, help="保留的外部成分维度数（0=次线性自动 20~60 维）")
@click.option("--min-share", default=0.02, type=click.FloatRange(0.0, 1.0), show_default=True, help="成分覆盖率低于该比例视为噪声剔除（0 关闭）")
@click.option("--min-count", default=0, type=click.IntRange(min=0), show_default=True, help="成分计数低于该值视为噪声剔除（0 关闭）")
@click.option("--centrifugality-k", default=3.0, type=click.FloatRange(0.0, 1000.0), show_default=True, help="离心度阈值 k（median + k*1.4826*MAD，上限与 REST API 一致为 1000）")
@click.option("--stopwords/--no-stopwords", "exclude_stopwords", default=True, show_default=True, help="是否过滤全站跨圈大吧黑名单（自动豁免成员吧与 --axes）")
@click.option("--extra-stopwords", default="", help="额外过滤的自定义黑名单吧名，逗号分隔")
@click.option("--refresh", is_flag=True, help="忽略缓存，强制重新采集（仍可从断点续采）")
@click.option("--restart", is_flag=True, help="忽略断点，从头重新采集")
@click.option("--max-age-hours", default=168, type=click.IntRange(min=0), show_default=True, help="当前数据的缓存有效期（小时）")
@click.option("--out-dir", default=None)
@click.pass_obj
def family(
    cfg: AppConfig,
    center_forum: str,
    forums: str,
    discover_n: int,
    match: str,
    pages: int,
    sample_per_forum: int,
    level_valid: int,
    distance_metric: str,
    weight: str,
    embedding_method: str,
    cluster_threshold: float,
    manual_center: str,
    axes: str,
    dims: int,
    min_share: float,
    min_count: int,
    centrifugality_k: float,
    exclude_stopwords: bool,
    extra_stopwords: str,
    refresh: bool,
    restart: bool,
    max_age_hours: int,
    out_dir: str | None,
) -> None:
    """分析多个贴吧之间的家族亲和度与成分距离（中心吧 + 衍生吧）。"""
    center_forum = _required_name(center_forum, "中心吧")
    cluster_threshold = _finite(cluster_threshold, "cluster-threshold")
    min_share = _finite(min_share, "min-share")
    centrifugality_k = _finite(centrifugality_k, "centrifugality-k")

    async def _run() -> None:
        center = center_forum.strip()
        if not center:
            raise click.ClickException("中心吧不能为空")
        raw_names = [center] + [x.strip() for x in forums.split(",") if x.strip()]
        seen_names: set[str] = set()
        names = [n for n in raw_names if not (n in seen_names or seen_names.add(n))]
        # L-09: 成员吧数量上限与 REST API（forums <= 30）对齐。
        if len(names) > 31:
            raise click.ClickException(f"成员吧数量上限为 30（当前 {len(names) - 1} 个），与 REST API 一致")
        if len(names) < 2 and not discover_n:
            raise click.ClickException(
                "至少需要 2 个贴吧（中心吧 + 成员吧），或用 --discover 自动发现"
            )
        async with TiebaGateway(cfg.tieba) as gw:
            service = CollectionService(AnalyticsDatabase(cfg.db_path), gw)

            async def _collect(name: str):
                _, samples = await service.forum_composition(
                    name,
                    strategy="member_list",
                    pages=pages,
                    level_to_out=1,
                    level_to_valid=level_valid,
                    max_members=(sample_per_forum or None),
                    refresh=refresh,
                    restart=restart,
                    max_age_seconds=max_age_hours * 3600,
                )
                return samples

            center_samples = await _collect(center)
            samples_by_forum = {center: center_samples}

            if discover_n:
                # BUG-08: 去重/空名过滤收敛到共享 helper。
                candidates = discover_related_candidates(center_samples, center, level_valid)
                if match:
                    candidates = [n for n in candidates if match in n]
                extra = [n for n in candidates if n not in names]
                names += extra[:discover_n]

            others = names[1:]
            if len(others) > 0:
                # Unbounded gather held one in-memory buffer per forum and had them
                # all fight over the SQLite write lock; the REST API caps this at 4.
                gate = asyncio.Semaphore(4)

                async def _collect_limited(name: str):
                    async with gate:
                        return await _collect(name)

                collected = await asyncio.gather(
                    *(_collect_limited(n) for n in others), return_exceptions=True
                )
                for name, samples in zip(others, collected):
                    if isinstance(samples, asyncio.CancelledError):
                        raise samples
                    if isinstance(samples, BaseException):
                        console.print(
                            f"[yellow]跳过 {escape(str(name))}：{escape(str(samples))}[/yellow]"
                        )
                        continue
                    samples_by_forum[name] = samples

        if len(samples_by_forum) < 2:
            raise click.ClickException(
                "可用贴吧不足 2 个，无法计算家族亲和度。"
                "请用 --forums 显式指定更多吧名，或增大 --discover/--sample 以便发现更多成员吧。"
            )

        axis_list = [x.strip() for x in axes.split(",") if x.strip()]
        report = analyze_affinity(
            samples_by_forum,
            level_to_valid=level_valid,
            distance_metric=distance_metric,
            weight=weight,
            embedding_method=embedding_method,
            cluster_threshold=cluster_threshold,
            center_forum=manual_center.strip() or None,
            axes=axis_list,
            top_k_components=(dims if dims > 0 else None),
            min_component_share=max(0.0, float(min_share)),
            min_component_count=max(0, int(min_count)),
            centrifugality_k=float(centrifugality_k),
            exclude_stopwords=bool(exclude_stopwords),
            extra_stopwords=[x.strip() for x in extra_stopwords.split(",") if x.strip()],
        )

        console.print(f"[bold]家族成员:[/bold] {', '.join(escape(str(x)) for x in report.forums)}（外部特征 {report.selected_dimensions} 维）")
        if report.excluded_stopwords:
            console.print(f"[dim]已过滤跨圈黑名单吧 ({len(report.excluded_stopwords)}): {', '.join(escape(x) for x in report.excluded_stopwords)}[/dim]")
        method = "手动指定" if report.center_method == "manual" else "全维距离 Medoid"
        margin_note = f"（领先次优 {report.center_margin:.3f}）" if report.center_method != "manual" else ""
        console.print(f"[bold]成分重心（{method}）:[/bold] [cyan]{escape(report.center)}[/cyan]{margin_note}")
        if report.cohesion_hub:
            hub_score = report.cohesion_scores.get(report.cohesion_hub, 0.0)
            console.print(f"[bold]圈内凝聚核（互关入度最高）:[/bold] [green]{escape(report.cohesion_hub)}[/green]（均值被关注 {hub_score:.1%}）")

        if report.axes and report.axis_coordinates:
            axis_table = Table(title="指定坐标轴投影（自身轴 = 等级达标率；Δ = 相对中心）")
            axis_table.add_column("吧")
            for ax in report.axes:
                axis_table.add_column(f"{escape(str(ax))} 覆盖", justify="right")
                axis_table.add_column(f"Δ{escape(str(ax))}", justify="right")
            has_polarity = len(report.axes) == 2 and bool(report.axis_polarity)
            if has_polarity:
                axis_table.add_column("净立场极化", justify="right")
                axis_table.add_column("参与度", justify="right")
            for forum in report.forums:
                vals = report.axis_coordinates.get(forum, [])
                row = [escape(forum)]
                for j in range(len(report.axes)):
                    value = vals[j] if j < len(vals) else 0.0
                    base = report.center_axis[j] if j < len(report.center_axis) else 0.0
                    row += [f"{value:.3f}", f"{value - base:+.3f}"]
                if has_polarity:
                    pol = report.axis_polarity.get(forum, {})
                    row += [f"{pol.get('polarity', 0.0):+.2f}", f"{pol.get('participation', 0.0):.2f}"]
                axis_table.add_row(*row)
            console.print(axis_table)

        if report.internal_relations:
            rel_labels = {"rivalry": "同源对立/互避", "dependency": "单向依附", "ally": "圈内互关同盟", "neutral": "一般"}
            rel_table = Table(title="圈内互关与对立检验（基于内部有向关注矩阵）")
            rel_table.add_column("吧 A")
            rel_table.add_column("吧 B")
            rel_table.add_column("A→B", justify="right")
            rel_table.add_column("B→A", justify="right")
            rel_table.add_column("外部相似", justify="right")
            rel_table.add_column("对立指数", justify="right")
            rel_table.add_column("关系判定")
            for rel in report.internal_relations[:20]:
                rel_table.add_row(
                    escape(rel.a), escape(rel.b),
                    f"{rel.a_to_b:.1%}", f"{rel.b_to_a:.1%}",
                    f"{rel.external_similarity:.3f}", f"{rel.rivalry_score:.3f}",
                    rel_labels.get(rel.relation, rel.relation),
                )
            console.print(rel_table)

        if report.centrifugality:
            status_labels = {"core": "圈内成员", "peripheral": "边缘/特色成员", "outsider": "疑似圈外人"}
            cent_table = Table(title=f"归属度与离心度检验（LOO 质心；阈值 {report.centrifugality_threshold:.3f}）")
            cent_table.add_column("吧")
            cent_table.add_column("有效样本", justify="right")
            cent_table.add_column("归属度", justify="right")
            cent_table.add_column("离心距离", justify="right")
            cent_table.add_column("稳健分数", justify="right")
            cent_table.add_column("判定")
            for row in report.centrifugality:
                sample_str = f"{int(round(row.valid_members))}" + (" ⚠" if row.low_sample_warning else "")
                cent_table.add_row(
                    escape(row.forum), sample_str, f"{row.belongingness:.2f}",
                    f"{row.distance:.3f}", f"{row.score:+.2f}",
                    status_labels.get(row.status, row.status),
                )
            console.print(cent_table)

        pair_table = Table(title="家族亲和度 Top 20（TF-IDF 余弦 / JSD 相似度）")
        pair_table.add_column("吧 A")
        pair_table.add_column("吧 B")
        pair_table.add_column("余弦亲和", justify="right")
        pair_table.add_column("JSD 相似", justify="right")
        pair_table.add_column("Bhattacharyya", justify="right")
        for p in report.pairwise[:20]:
            pair_table.add_row(escape(str(p.a)), escape(str(p.b)), f"{p.cosine:.3f}", f"{p.jsd_similarity:.3f}", f"{p.bhattacharyya:.3f}")
        console.print(pair_table)

        dist_table = Table(title=f"成分距离矩阵（{report.distance_metric}）")
        dist_table.add_column("吧")
        for f in report.forums:
            dist_table.add_column(escape(str(f)), justify="right")
        matrix = report.distances.get(report.distance_metric) or report.distances.get("hellinger") or []
        for i, f in enumerate(report.forums):
            row = matrix[i] if i < len(matrix) else []
            dist_table.add_row(escape(str(f)), *[f"{row[j]:.2f}" for j in range(min(len(row), len(report.forums)))])
        console.print(dist_table)

        cluster_table = Table(title="族群聚类与中心性")
        cluster_table.add_column("吧")
        cluster_table.add_column("族群", justify="right")
        cluster_table.add_column("加权度", justify="right")
        cluster_table.add_column("特征向量中心性", justify="right")
        for row in report.centrality:
            cluster_table.add_row(
                escape(str(row.forum)),
                str(report.clusters.get(row.forum, "-")),
                f"{row.weighted_degree:.3f}",
                f"{row.eigenvector:.3f}",
            )
        console.print(cluster_table)

        target_dir = Path(out_dir) if out_dir else cfg.output_dir
        target_dir.mkdir(parents=True, exist_ok=True)
        json_path = target_dir / f"family_{_safe_name(center_forum, 'family')}.json"
        atomic_write_text(json_path, json.dumps(report.to_dict(), ensure_ascii=False, indent=2, allow_nan=False))
        console.print(f"[green]结果已保存:[/green] {escape(str(json_path))}")

    _run_async(_run)


@main.command()
@click.argument("forum_name")
@click.option("--cohorts", default=8, type=click.IntRange(1, 100), show_default=True, help="按成员加入顺序划分的批次数量")
@click.option("--sample", "sample_per_cohort", default=0, type=click.IntRange(min=0), show_default=True, help="每批最多分析的成员数（0=自动：总上限 7000 按批均分）")
@click.option("--max-pages", default=500, type=click.IntRange(1, 500), show_default=True, help="成员列表最多抓取页数（上限 500）")
@click.option("--follow-forum-pages", default=5, type=click.IntRange(1, 20), show_default=True, help="用户关注吧最多抓取页数")
@click.option("--level-valid", default=1, type=click.IntRange(1, 18), show_default=True, help="关联吧准入等级")
@click.option("--refresh", is_flag=True, help="忽略缓存，强制重新采集（仍可从断点续采）")
@click.option("--restart", is_flag=True, help="忽略断点，从头重新采集")
@click.option("--max-age-hours", default=168, type=click.IntRange(min=0), show_default=True, help="当前数据的缓存有效期（小时）")
@click.option("--out-dir", default=None)
@click.pass_obj
def history(
    cfg: AppConfig,
    forum_name: str,
    cohorts: int,
    sample_per_cohort: int,
    max_pages: int,
    follow_forum_pages: int,
    level_valid: int,
    refresh: bool,
    restart: bool,
    max_age_hours: int,
    out_dir: str | None,
) -> None:
    """按成员加入顺序（新→旧）近似还原吧的成分发展历史。"""
    forum_name = _required_name(forum_name, "吧名")
    async def _run() -> None:
        db = AnalyticsDatabase(cfg.db_path)
        async with TiebaGateway(cfg.tieba) as gw:
            service = CollectionService(db, gw)
            dataset = await service.member_history(
                forum_name,
                cohorts=cohorts,
                sample_per_cohort=(sample_per_cohort or None),
                max_pages=max_pages,
                follow_forum_pages=follow_forum_pages,
                refresh=refresh,
                restart=restart,
                max_age_seconds=max_age_hours * 3600,
            )
        report = analyze_history(
            dataset.cohorts,
            forum_name=forum_name,
            level_to_valid=level_valid,
            note=dataset.note,
        )

        console.print(f"[bold]{escape(str(forum_name))}吧[/bold] 成员页数={dataset.total_pages} 列表成员≈{dataset.total_members_listed} 截断={dataset.truncated}")
        console.print(f"[yellow]说明:[/yellow] {escape(str(dataset.note))}")

        table = Table(title="成分发展历史（各批次 Top 关联吧覆盖率）")
        table.add_column("批次")
        table.add_column("成员数", justify="right")
        for ctx in report.contexts[:8]:
            table.add_column(escape(str(ctx)), justify="right")
        for i, label in enumerate(report.cohort_labels):
            row = [escape(str(label)), str(report.cohort_member_counts[i])]
            row += [f"{report.timeline[i][j] * 100:.1f}%" for j in range(min(8, len(report.contexts)))]
            table.add_row(*row)
        console.print(table)

        drift_table = Table(title="相邻批次成分漂移（JSD，越大变化越剧烈）")
        drift_table.add_column("批次区间")
        drift_table.add_column("JSD", justify="right")
        for i, value in enumerate(report.drift):
            drift_table.add_row(f"{escape(str(report.cohort_labels[i]))} → {escape(str(report.cohort_labels[i + 1]))}", f"{value:.4f}")
        console.print(drift_table)

        if report.rising:
            rg = Table(title="升起的关联吧（最早批 → 最新批 覆盖率变化）")
            rg.add_column("吧")
            rg.add_column("最早", justify="right")
            rg.add_column("最新", justify="right")
            rg.add_column("Δ", justify="right")
            for item in report.rising[:10]:
                rg.add_row(escape(str(item["forum"])), f"{item['first_coverage'] * 100:.1f}%", f"{item['last_coverage'] * 100:.1f}%", f"{item['delta'] * 100:+.1f}pp")
            console.print(rg)

        target_dir = Path(out_dir) if out_dir else cfg.output_dir
        target_dir.mkdir(parents=True, exist_ok=True)
        json_path = target_dir / f"history_{_safe_name(forum_name, 'forum')}.json"
        atomic_write_text(json_path, json.dumps(report.to_dict(), ensure_ascii=False, indent=2, allow_nan=False))
        console.print(f"[green]结果已保存:[/green] {escape(str(json_path))}")

    _run_async(_run)


@main.command()
@click.argument("forum_name")
@click.option("--start", required=True, help="开始日期 YYYY-MM-DD")
@click.option("--end", required=True, help="结束日期 YYYY-MM-DD")
@click.option("--segments", default=4, type=click.IntRange(1, 100), show_default=True, help="把时间区间等分为几段（分代数量）")
@click.option("--max-pages", default=200, type=click.IntRange(1, 500), show_default=True, help="最多扫描线程页数")
@click.option("--max-threads", default=400, type=click.IntRange(1, 5000), show_default=True, help="最多扫描线程数")
@click.option("--with-comments/--no-comments", default=True, show_default=True, help="是否抓取楼中楼")
@click.option("--comment-limit", default=10, type=click.IntRange(1, 50), show_default=True, help="每层最多抓取楼中楼条数")
@click.option("--reply-pages", "max_reply_pages", default=3, type=click.IntRange(1, 20), show_default=True, help="每帖最多扫描回复页数")
@click.option("--follow-forum-pages", default=5, type=click.IntRange(1, 20), show_default=True, help="用户关注吧最多抓取页数")
@click.option("--activity-window-hours", default=8.0, type=click.FloatRange(1.0, 87600.0), show_default=True, help="同人多条发言的对数加权时间窗（小时，1~87600，即至多 10 年）")
@click.option("--sample", "max_users_per_period", default=7000, type=click.IntRange(0, MAX_SQLITE_INT), show_default=True, help="每段最多分析的用户数（0=不限；超出上限均匀抽样）")
@click.option("--level-valid", default=1, type=click.IntRange(1, 18), show_default=True, help="关联吧准入等级")
@click.option("--refresh", is_flag=True, help="忽略缓存，强制重新采集（已归档的历史时间段无需刷新）")
@click.option("--restart", is_flag=True, help="忽略断点，从头重新采集")
@click.option("--max-age-hours", default=168, type=click.IntRange(min=0), show_default=True, help="当前/新数据的缓存有效期（小时）")
@click.option("--out-dir", default=None)
@click.pass_obj
def activity(
    cfg: AppConfig,
    forum_name: str,
    start: str,
    end: str,
    segments: int,
    max_pages: int,
    max_threads: int,
    with_comments: bool,
    comment_limit: int,
    max_reply_pages: int,
    follow_forum_pages: int,
    activity_window_hours: float,
    max_users_per_period: int,
    level_valid: int,
    refresh: bool,
    restart: bool,
    max_age_hours: int,
    out_dir: str | None,
) -> None:
    """按真实发帖时间采集吧成分历史（精确时序，覆盖活跃发帖用户）。"""
    forum_name = _required_name(forum_name, "吧名")
    activity_window_hours = _finite(activity_window_hours, "activity-window-hours")
    try:
        periods = build_periods(start, end, segments)
    except ValueError as exc:
        raise click.BadParameter(str(exc)) from exc

    async def _run() -> None:
        db = AnalyticsDatabase(cfg.db_path)
        async with TiebaGateway(cfg.tieba) as gw:
            service = CollectionService(db, gw)
            dataset = await service.activity_history(
                forum_name,
                periods,
                max_pages=max_pages,
                max_threads=max_threads,
                with_comments=with_comments,
                comment_limit=comment_limit,
                max_reply_pages=max_reply_pages,
                follow_forum_pages=follow_forum_pages,
                max_users_per_period=max_users_per_period,
                activity_window_hours=activity_window_hours,
                refresh=refresh,
                restart=restart,
                max_age_seconds=max_age_hours * 3600,
            )
        report = analyze_history(
            dataset.cohorts,
            forum_name=forum_name,
            level_to_valid=level_valid,
            note=dataset.note,
        )

        console.print(
            f"[bold]{escape(str(forum_name))}吧[/bold] 时间段={len(dataset.periods)} 扫描线程={dataset.threads_scanned} "
            f"扫描楼层={dataset.posts_scanned} 截断={dataset.truncated} 排序={dataset.sort}"
        )
        console.print(f"[yellow]说明:[/yellow] {escape(str(dataset.note))}")

        table = Table(title="成分发展历史（真实时间段 · 各段 Top 关联吧覆盖率）")
        table.add_column("时间段")
        table.add_column("活跃用户", justify="right")
        for ctx in report.contexts[:8]:
            table.add_column(escape(str(ctx)), justify="right")
        for i, label in enumerate(report.cohort_labels):
            row = [escape(str(label)), str(report.cohort_member_counts[i])]
            row += [f"{report.timeline[i][j] * 100:.1f}%" for j in range(min(8, len(report.contexts)))]
            table.add_row(*row)
        console.print(table)

        drift_table = Table(title="相邻时间段成分漂移（JSD）")
        drift_table.add_column("时间段区间")
        drift_table.add_column("JSD", justify="right")
        for i, value in enumerate(report.drift):
            drift_table.add_row(f"{escape(str(report.cohort_labels[i]))} → {escape(str(report.cohort_labels[i + 1]))}", f"{value:.4f}")
        console.print(drift_table)

        if report.rising:
            rg = Table(title="升起的关联吧（最早段 → 最新段）")
            rg.add_column("吧")
            rg.add_column("最早", justify="right")
            rg.add_column("最新", justify="right")
            rg.add_column("Δ", justify="right")
            for item in report.rising[:10]:
                rg.add_row(
                    escape(str(item["forum"])),
                    f"{item['first_coverage'] * 100:.1f}%",
                    f"{item['last_coverage'] * 100:.1f}%",
                    f"{item['delta'] * 100:+.1f}pp",
                )
            console.print(rg)

        target_dir = Path(out_dir) if out_dir else cfg.output_dir
        target_dir.mkdir(parents=True, exist_ok=True)
        json_path = target_dir / f"activity_history_{_safe_name(forum_name, 'forum')}.json"
        atomic_write_text(json_path, json.dumps(report.to_dict(), ensure_ascii=False, indent=2, allow_nan=False))
        console.print(f"[green]结果已保存:[/green] {escape(str(json_path))}")

    _run_async(_run)


@main.group(name="db")
def db_group() -> None:
    """归档检索与管理（类数据库）：吧、用户、快照、活动事件、缓存与只读 SQL。"""


@db_group.command("stats")
@click.pass_obj
def db_stats(cfg: AppConfig) -> None:
    """查看归档总量统计。"""
    stats = AnalyticsDatabase(cfg.db_path).archive_stats()
    table = Table(title="归档统计")
    table.add_column("项目")
    table.add_column("数值", justify="right")
    for key, value in stats.items():
        table.add_row(key, f"{value:,}" if isinstance(value, int) else str(value))
    console.print(table)


@db_group.command("forums")
@click.option("--keyword", "-k", default="", help="按吧名模糊搜索")
@click.option("--limit", default=50, type=click.IntRange(1, 500), show_default=True)
@click.option("--offset", default=0, type=click.IntRange(0, MAX_SQLITE_INT), show_default=True)
@click.option("--json", "as_json", is_flag=True, help="输出 JSON")
@click.pass_obj
def db_forums(cfg: AppConfig, keyword: str, limit: int, offset: int, as_json: bool) -> None:
    """检索已建档的贴吧。"""
    db = AnalyticsDatabase(cfg.db_path)
    total = db.count_forums(keyword)
    rows = db.search_forums(keyword, limit=limit, offset=offset)
    if as_json:
        console.print_json(data={"total": total, "items": rows})
        return
    console.print(f"[cyan]命中 {total} 个吧，显示 {len(rows)} 个[/cyan]")
    _print_rows(
        rows,
        [("name", "吧名"), ("snapshots", "快照数"), ("followed_by", "关注人数"),
         ("activity_events", "活动事件"), ("last_snapshot", "最近快照")],
        "贴吧档案",
    )


@db_group.command("users")
@click.option("--keyword", "-k", default="", help="按 user_key/用户名/昵称/签名模糊搜索")
@click.option("--gender", default="", type=click.Choice(["", "male", "female", "unknown", "m", "f"]), help="male/female/unknown（或简写 m/f，与 REST API 一致）")
@click.option("--ip", default="", help="IP 属地模糊匹配")
@click.option("--min-post", default=0, type=click.IntRange(0, MAX_SQLITE_INT), show_default=True, help="最低发帖数")
@click.option("--order", type=click.Choice(["fetched_at", "post_num", "fan_num", "age", "name"]), default="fetched_at", show_default=True)
@click.option("--limit", default=50, type=click.IntRange(1, 500), show_default=True)
@click.option("--offset", default=0, type=click.IntRange(0, MAX_SQLITE_INT), show_default=True)
@click.option("--json", "as_json", is_flag=True, help="输出 JSON")
@click.pass_obj
def db_users(cfg: AppConfig, keyword: str, gender: str, ip: str, min_post: int, order: str, limit: int, offset: int, as_json: bool) -> None:
    """检索已建档的用户。"""
    db = AnalyticsDatabase(cfg.db_path)
    total = db.count_users(keyword, gender, ip, min_post)
    rows = db.search_users(keyword, gender=gender, ip=ip, min_post=min_post, order=order, limit=limit, offset=offset)
    if as_json:
        console.print_json(data={"total": total, "items": rows})
        return
    console.print(f"[cyan]命中 {total} 人，显示 {len(rows)} 人[/cyan]")
    _print_rows(
        rows,
        [("user_key", "user_key"), ("display_name", "昵称"), ("gender", "性别"), ("age", "吧龄"),
         ("ip_location", "IP"), ("post_num", "发帖"), ("thread_rows", "采集帖"), ("follow_rows", "关注吧数"),
         ("fetched_at", "建档时间")],
        "用户档案",
    )


@db_group.command("user")
@click.argument("user_key")
@click.option("--json", "as_json", is_flag=True)
@click.pass_obj
def db_user(cfg: AppConfig, user_key: str, as_json: bool) -> None:
    """查看单个用户档案详情。"""
    detail = AnalyticsDatabase(cfg.db_path).get_user_detail(user_key)
    if detail is None:
        raise click.ClickException(f"未找到用户档案: {user_key}")
    if as_json:
        console.print_json(data=detail)
        return
    profile = detail["profile"]
    console.print(f"[bold]{escape(str(profile['display_name']))}[/bold]  用户ID={profile['user_id']}  user_key={escape(str(profile['user_key']))}")
    console.print(f"性别={escape(str(profile['gender']))} 吧龄={profile['age']} IP={escape(str(profile['ip_location'] or '未知'))} 建档={escape(str(profile['fetched_at']))}")
    console.print(f"统计: {detail['counts']}")
    _print_rows(detail["top_followed_forums"], [("fname", "关注吧"), ("level", "等级"), ("exp", "经验")], "Top 关注吧")
    _print_rows(detail["recent_threads"], [("tid", "tid"), ("fname", "吧"), ("title", "标题"), ("reply_num", "回复")], "最近主题帖")
    _print_rows(detail["snapshots"], [("snapshot_id", "快照"), ("forum_name", "吧"), ("created_at", "时间")], "所属快照")


@db_group.command("search")
@click.option("--kind", type=click.Choice(["users", "threads", "posts"]), default="posts", show_default=True)
@click.option("--keyword", "-k", required=True, help="全文关键词（>=3 字走 FTS5，否则 LIKE）")
@click.option("--limit", default=50, type=click.IntRange(1, 500), show_default=True)
@click.option("--offset", default=0, type=click.IntRange(0, MAX_SQLITE_INT), show_default=True)
@click.option("--json", "as_json", is_flag=True)
@click.pass_obj
def db_search(cfg: AppConfig, kind: str, keyword: str, limit: int, offset: int, as_json: bool) -> None:
    """全文检索用户 / 主题帖 / 回复（FTS5 trigram，中文可子串匹配）。"""
    db = AnalyticsDatabase(cfg.db_path)
    total = db.count_content(kind, keyword)
    rows = db.search_content(kind, keyword, limit=limit, offset=offset)
    if as_json:
        console.print_json(data={"kind": kind, "total": total, "items": rows})
        return
    console.print(f"[cyan]{kind} 命中 {total} 条，显示 {len(rows)} 条[/cyan]")
    if kind == "users":
        cols = [("user_key", "user_key"), ("nick_name", "昵称"), ("user_name", "用户名"), ("sign", "签名")]
    elif kind == "threads":
        cols = [("user_key", "user_key"), ("tid", "tid"), ("fname", "吧"), ("title", "标题"), ("snippet", "摘要")]
    else:
        cols = [("user_key", "user_key"), ("pid", "pid"), ("fname", "吧"), ("thread_title", "主题"), ("snippet", "摘要")]
    _print_rows(rows, cols, "全文检索")


@db_group.command("rebuild-fts")
@click.pass_obj
def db_rebuild_fts(cfg: AppConfig) -> None:
    """重建全文索引。"""
    db = AnalyticsDatabase(cfg.db_path)
    if not getattr(db, "_fts_enabled", False):
        raise click.ClickException("当前 SQLite 不支持 FTS5/trigram，已降级为 LIKE 检索。")
    try:
        db.rebuild_fts()
    except sqlite3.OperationalError as exc:
        raise click.ClickException(f"数据库忙，无法重建全文索引: {exc}") from exc
    console.print("[green]FTS 索引已重建[/green]")


@db_group.command("snapshots")
@click.option("--forum", default="", help="按吧名过滤")
@click.option("--strategy", default="", help="采样策略")
@click.option("--limit", default=50, type=click.IntRange(1, 500), show_default=True)
@click.option("--offset", default=0, type=click.IntRange(0, MAX_SQLITE_INT), show_default=True)
@click.option("--json", "as_json", is_flag=True)
@click.pass_obj
def db_snapshots(cfg: AppConfig, forum: str, strategy: str, limit: int, offset: int, as_json: bool) -> None:
    """检索快照。"""
    db = AnalyticsDatabase(cfg.db_path)
    total = db.count_snapshots(forum=forum, strategy=strategy)
    rows = db.search_snapshots(forum=forum, strategy=strategy, limit=limit, offset=offset)
    if as_json:
        console.print_json(data={"total": total, "items": rows})
        return
    console.print(f"[cyan]命中 {total} 个快照，显示 {len(rows)} 个[/cyan]")
    _print_rows(
        rows,
        [("snapshot_id", "快照ID"), ("forum_name", "吧"), ("sampling_strategy", "策略"),
         ("total_sampled_users", "采样"), ("valid_users", "有效"), ("created_at", "时间")],
        "快照",
    )


@db_group.command("snapshot")
@click.argument("snapshot_id")
@click.option("--json", "as_json", is_flag=True)
@click.pass_obj
def db_snapshot(cfg: AppConfig, snapshot_id: str, as_json: bool) -> None:
    """查看单个快照详情。"""
    detail = AnalyticsDatabase(cfg.db_path).get_snapshot_detail(snapshot_id)
    if detail is None:
        raise click.ClickException(f"未找到快照: {snapshot_id}")
    if as_json:
        console.print_json(data=detail)
        return
    snap = detail["snapshot"]
    console.print(f"[bold]{escape(str(snap['forum_name']))}吧[/bold] 快照 {escape(str(snap['snapshot_id']))} 策略={escape(str(snap['sampling_strategy']))} 时间={escape(str(snap['created_at']))}")
    console.print(f"成员 {detail['member_count']}（隐私隐藏 {detail['hidden_members']}）")
    _print_rows(detail["top_followed_forums"], [("fname", "关联吧"), ("users", "重合人数"), ("max_level", "最高等级")], "Top 关联吧")


@db_group.command("events")
@click.option("--forum", default="")
@click.option("--user", "user_key", default="")
@click.option("--start", default="", help="起始日期 YYYY-MM-DD 或 Unix 秒")
@click.option("--end", default="", help="结束日期 YYYY-MM-DD 或 Unix 秒")
@click.option("--limit", default=200, type=click.IntRange(1, 2000), show_default=True)
@click.option("--offset", default=0, type=click.IntRange(0, MAX_SQLITE_INT), show_default=True)
@click.option("--json", "as_json", is_flag=True)
@click.pass_obj
def db_events(cfg: AppConfig, forum: str, user_key: str, start: str, end: str, limit: int, offset: int, as_json: bool) -> None:
    """检索原始活动事件。"""
    def _ts(text: str, end_of_day: bool) -> int:
        if not text:
            return 0
        clean = text.strip()
        if clean.isascii() and clean.isdigit():
            return int(clean)
        return parse_date_to_ts(clean, end_of_day=end_of_day)

    try:
        start_ts = _ts(start, False)
        end_ts = _ts(end, True)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    if start_ts and end_ts and end_ts < start_ts:
        raise click.BadParameter("--end 不能早于 --start")
    if max(start_ts, end_ts) > (1 << 63) - 1:
        raise click.BadParameter("时间戳超出 64 位整数范围")

    db = AnalyticsDatabase(cfg.db_path)
    total = db.count_activity_events(forum=forum, user_key=user_key, start_ts=start_ts, end_ts=end_ts)
    rows = db.query_activity_events(
        forum=forum, user_key=user_key, start_ts=start_ts, end_ts=end_ts,
        limit=limit, offset=offset,
    )
    if as_json:
        console.print_json(data={"total": total, "items": rows})
        return
    console.print(f"[cyan]命中 {total} 条事件，显示 {len(rows)} 条[/cyan]")
    _print_rows(rows, [("forum_name", "吧"), ("user_name", "用户"), ("ts", "时间戳"), ("kind", "类型")], "活动事件")


@db_group.command("runs")
@click.option("--kind", "-k", default="", help="forum_composition / user_dataset / activity_history / member_history")
@click.option("--all", "include_done", is_flag=True, help="同时显示已完成的历史记录")
@click.pass_obj
def db_runs(cfg: AppConfig, kind: str, include_done: bool) -> None:
    """查看未完成的采集断点（可续采）。"""
    rows = AnalyticsDatabase(cfg.db_path).list_runs(kind, include_done=include_done)
    _print_rows(
        rows,
        [("run_key", "run_key"), ("kind", "类型"), ("stage", "阶段"),
         ("status", "状态"), ("updated_at", "更新时间")],
        "采集断点",
    )


@db_group.command("clear-run")
@click.argument("run_key")
@click.pass_obj
def db_clear_run(cfg: AppConfig, run_key: str) -> None:
    """清除一个采集断点（下次将从零开始）。"""
    db = AnalyticsDatabase(cfg.db_path)
    if db.get_run(run_key) is None:
        raise click.ClickException(f"未找到断点: {run_key}（可用 `db runs` 查看）")
    db.clear_run(run_key)
    console.print(f"[green]已清除断点[/green] {escape(str(run_key))}")


@db_group.command("cache")
@click.option("--kind", default="", help="forum / user / member_history")
@click.option("--limit", default=100, type=click.IntRange(1, 10000), show_default=True)
@click.option("--clear", is_flag=True, help="清空（可配合 --kind）")
@click.option("--delete", "delete_key", default="", help="删除指定 cache_key")
@click.pass_obj
def db_cache(cfg: AppConfig, kind: str, limit: int, clear: bool, delete_key: str) -> None:
    """查看 / 清理采集缓存。"""
    # L-05: --clear 与 --delete 互斥；此前 --delete 分支先行 return，
    # 同时传入时 --clear 被静默忽略。
    if clear and delete_key:
        raise click.UsageError("--clear 与 --delete 不能同时使用")
    db = AnalyticsDatabase(cfg.db_path)
    if delete_key:
        ok = db.delete_cache_entry(delete_key)
        if not ok:
            raise click.ClickException(f"未找到缓存: {delete_key}")
        console.print(f"[green]已删除[/green] {escape(str(delete_key))}")
        return
    if clear:
        n = db.clear_cache(kind)
        console.print(f"[green]已清空 {n} 条缓存[/green]（kind={escape(str(kind or '全部'))}）")
        return
    rows = db.list_cache_entries(kind=kind, limit=limit)
    _print_rows(rows, [("cache_key", "cache_key"), ("kind", "类型"), ("ref_id", "引用"), ("fetched_at", "抓取时间")], f"缓存（{len(rows)} 条）")


@db_group.command("sql")
@click.argument("sql")
@click.option("--limit", default=500, type=click.IntRange(1, 10000), show_default=True)
@click.pass_obj
def db_sql(cfg: AppConfig, sql: str, limit: int) -> None:
    """执行只读 SQL（SELECT / WITH / PRAGMA）。"""
    try:
        rows = AnalyticsDatabase(cfg.db_path).run_readonly_query(sql, limit=limit)
    except (ValueError, Exception) as exc:  # noqa: BLE001
        raise click.ClickException(str(exc)) from exc
    if not rows:
        console.print("[yellow]无结果[/yellow]")
        return
    table = Table(title=f"SQL 结果（{len(rows)} 行）")
    for key in rows[0]:
        table.add_column(escape(str(key)))
    for row in rows:
        table.add_row(*["" if row.get(k) is None else escape(str(row.get(k))) for k in rows[0]])
    console.print(table)


@db_group.command("delete-user")
@click.argument("user_key")
@click.option("--yes", is_flag=True, help="确认执行删除")
@click.pass_obj
def db_delete_user(cfg: AppConfig, user_key: str, yes: bool) -> None:
    """删除一个用户档案（连同其发帖/关注/活动事件）。"""
    if not yes:
        raise click.ClickException(f"未确认删除用户 {user_key}；请加 --yes")
    ok = AnalyticsDatabase(cfg.db_path).delete_user(user_key)
    if not ok:
        raise click.ClickException(f"未找到用户档案: {user_key}")
    console.print(f"[green]已删除[/green] {escape(str(user_key))}")


@db_group.command("delete-forum")
@click.argument("forum_name")
@click.option("--yes", is_flag=True, help="确认执行删除")
@click.pass_obj
def db_delete_forum(cfg: AppConfig, forum_name: str, yes: bool) -> None:
    """删除一个吧的归档（快照/活动事件/覆盖/缓存）。"""
    if not yes:
        raise click.ClickException(f"未确认删除贴吧 {forum_name}；请加 --yes")
    counts = AnalyticsDatabase(cfg.db_path).delete_forum(forum_name)
    if not counts or sum(int(v) for v in counts.values()) == 0:
        raise click.ClickException(f"未找到贴吧归档: {forum_name}")
    console.print(f"[green]已删除[/green] {escape(str(forum_name))}：{counts}")


@db_group.command("vacuum")
@click.pass_obj
def db_vacuum(cfg: AppConfig) -> None:
    """压缩数据库文件。"""
    try:
        AnalyticsDatabase(cfg.db_path).vacuum()
    except sqlite3.OperationalError as exc:
        raise click.ClickException(f"数据库忙，无法执行 VACUUM: {exc}") from exc
    console.print("[green]VACUUM 完成[/green]")


@main.command()
@click.option("--host", default="127.0.0.1", show_default=True)
@click.option("--port", default=8000, type=click.IntRange(1, 65535), show_default=True)
@click.pass_obj
def serve(cfg: AppConfig, host: str, port: int) -> None:
    """启动 FastAPI REST 服务（JSON API，交互文档在 /docs）。"""
    import uvicorn

    from .api.app import create_app

    if not cfg.api_token and not _is_loopback(host):
        console.print(
            f"[bold red]安全警告:[/bold red] 未设置 TIEBA_ANALYTICS_API_TOKEN，"
            f"却绑定了非回环地址 {escape(host)}。"
            "所有接口（含 /api/v1/maintenance/* 的删除与只读 SQL）将对网络内任何客户端开放。"
            "请设置 TIEBA_ANALYTICS_API_TOKEN 启用 Bearer 鉴权，或改回 --host 127.0.0.1。"
        )
    # An IPv6 literal must be bracketed in a URL: http://::1:8000 is unparseable.
    shown = f"[{host}]" if ":" in host and not host.startswith("[") else host
    # a-f 开头的地址加方括号后会被 Rich 当作样式标签吞掉（MarkupError 甚至
    # 直接崩溃），输出前必须转义。
    shown = escape(shown)
    console.print(f"[green]API 文档:[/green] http://{shown}:{port}/docs")
    console.print(f"[green]OpenAPI :[/green] http://{shown}:{port}/openapi.json")
    uvicorn.run(create_app(cfg), host=host, port=port)


if __name__ == "__main__":
    main()
