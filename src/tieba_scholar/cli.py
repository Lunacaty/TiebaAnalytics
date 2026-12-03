"""Modern Click + Rich CLI for TiebaScholar."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import click
from rich.console import Console
from rich.table import Table

from .ai.profiler import AIProfiler
from .analytics.forum_stats import (
    analyze_forum_snapshot,
    compare_forum_snapshots,
    export_cooccurrence_gexf,
)
from .analytics.user_stats import analyze_user_dataset
from .collector.forum_collector import ForumCollector
from .collector.gateway import TiebaGateway
from .collector.user_collector import UserCollector
from .config import AppConfig
from .reporting.report_generator import (
    generate_forum_html_report,
    generate_forum_markdown_report,
    generate_user_html_report,
    generate_user_markdown_report,
)
from .storage.database import ScholarDatabase

console = Console()


def _print_forum_table(report: Any, top_n: int = 15) -> None:
    table = Table(title=f"{report.meta.forum_name}吧 — Top {top_n} 关联贴吧成分 (有效样本 N={report.valid_user_count})")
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
            r.fname,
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
    """TiebaScholar: 基于 aiotieba 的学术级贴吧数据分析与 AI 画像工具。"""
    cfg = AppConfig.from_env()
    if db:
        cfg.db_path = Path(db)
    ctx.obj = cfg


@main.command()
@click.argument("forum_name")
@click.option("--strategy", type=click.Choice(["member_list", "rank_list", "active_threads"]), default="member_list")
@click.option("--pages", default=10, show_default=True, help="采集页数")
@click.option("--level-out", default=4, show_default=True, help="目标吧准出等级")
@click.option("--level-valid", default=4, show_default=True, help="关联吧准入等级")
@click.option("--no-ai", is_flag=True, help="禁用 AI 生态综述")
@click.option("--out-dir", default=None, help="报告输出目录")
@click.pass_obj
def forum(
    cfg: AppConfig,
    forum_name: str,
    strategy: str,
    pages: int,
    level_out: int,
    level_valid: int,
    no_ai: bool,
    out_dir: str | None,
) -> None:
    """采集并分析单个贴吧的人员成分与多维生态指标。"""

    async def _run() -> None:
        db = ScholarDatabase(cfg.db_path)
        async with TiebaGateway(cfg.tieba) as gw:
            collector = ForumCollector(gw)
            meta, samples = await collector.collect_forum_composition(
                forum_name,
                strategy=strategy,
                pages=pages,
                level_to_out=level_out,
                level_to_valid=level_valid,
            )
        db.save_forum_snapshot(meta, samples)
        report = analyze_forum_snapshot(meta, samples)
        ai_res = None if no_ai else await AIProfiler(cfg.llm).analyze_forum(report)
        if ai_res:
            db.save_ai_analysis("forum", meta.snapshot_id, ai_res["_meta"]["model"], ai_res)

        _print_forum_table(report)
        target_dir = Path(out_dir) if out_dir else cfg.output_dir
        html_path = generate_forum_html_report(report, target_dir / f"forum_{meta.snapshot_id}.html", ai_res)
        md_path = generate_forum_markdown_report(report, target_dir / f"forum_{meta.snapshot_id}.md", ai_res)
        gexf_path = export_cooccurrence_gexf(report, target_dir / f"network_{meta.snapshot_id}.gexf")
        console.print(f"[green]快照已保存:[/green] {meta.snapshot_id}")
        console.print(f"[green]报告输出:[/green] {html_path} | {md_path} | {gexf_path}")

    asyncio.run(_run())


@main.command()
@click.argument("snapshot_id")
@click.argument("sub_forum_name")
@click.option("--level-valid", default=4, show_default=True)
@click.pass_obj
def drilldown(cfg: AppConfig, snapshot_id: str, sub_forum_name: str, level_valid: int) -> None:
    """基于已有快照对某关联吧人群执行交叉成分二次下钻（离线零请求）。"""
    db = ScholarDatabase(cfg.db_path)
    parent_meta, parent_samples = db.load_forum_snapshot(snapshot_id)
    meta, samples = ForumCollector.build_drilldown_snapshot(
        parent_meta, parent_samples, sub_forum_name, level_to_valid=level_valid
    )
    db.save_forum_snapshot(meta, samples)
    report = analyze_forum_snapshot(meta, samples)
    _print_forum_table(report)
    console.print(f"[green]下钻快照已保存:[/green] {meta.snapshot_id} (样本 N={report.valid_user_count})")


@main.command()
@click.argument("identifier")
@click.option("--thread-pages", default=5, show_default=True)
@click.option("--post-pages", default=5, show_default=True)
@click.option("--follow-pages", default=10, show_default=True)
@click.option("--no-ai", is_flag=True, help="禁用 AI 深度画像")
@click.option("--out-dir", default=None)
@click.pass_obj
def user(
    cfg: AppConfig,
    identifier: str,
    thread_pages: int,
    post_pages: int,
    follow_pages: int,
    no_ai: bool,
    out_dir: str | None,
) -> None:
    """采集指定用户的历史主题帖、评论回复、关注信息并生成 AI 画像。"""
    ident: str | int = int(identifier) if identifier.isdigit() else identifier

    async def _run() -> None:
        db = ScholarDatabase(cfg.db_path)
        async with TiebaGateway(cfg.tieba) as gw:
            collector = UserCollector(gw)
            dataset = await collector.collect_user(
                ident,
                thread_pages=thread_pages,
                post_pages=post_pages,
                follow_forum_pages=follow_pages,
            )
        db.save_user_dataset(dataset)
        report = analyze_user_dataset(dataset)
        ai_res = None if no_ai else await AIProfiler(cfg.llm).analyze_user(dataset, report)
        if ai_res:
            db.save_ai_analysis("user", dataset.profile.canonical_key, ai_res["_meta"]["model"], ai_res)

        target_dir = Path(out_dir) if out_dir else cfg.output_dir
        slug = str(dataset.profile.user_id or dataset.profile.canonical_key)[:24]
        html_path = generate_user_html_report(report, target_dir / f"user_{slug}.html", ai_res)
        md_path = generate_user_markdown_report(report, target_dir / f"user_{slug}.md", ai_res)
        console.print(f"[bold cyan]用户:[/bold cyan] {dataset.profile.display_name} | 关注吧: {report.followed_forum_count} | 主题帖: {report.total_collected_threads} | 回复: {report.total_collected_posts}")
        if ai_res:
            console.print(f"[bold magenta]AI 摘要:[/bold magenta] {ai_res.get('executive_summary', '')}")
        console.print(f"[green]报告输出:[/green] {html_path} | {md_path}")

    asyncio.run(_run())


@main.command()
@click.argument("snapshot_a")
@click.argument("snapshot_b")
@click.pass_obj
def compare(cfg: AppConfig, snapshot_a: str, snapshot_b: str) -> None:
    """对两个贴吧快照执行卡方检验 + Benjamini-Hochberg FDR 多重校正对比。"""
    db = ScholarDatabase(cfg.db_path)
    rep_a = analyze_forum_snapshot(*db.load_forum_snapshot(snapshot_a))
    rep_b = analyze_forum_snapshot(*db.load_forum_snapshot(snapshot_b))
    comp = compare_forum_snapshots(rep_a, rep_b)
    console.print(
        f"[bold]{comp.forum_a}[/bold] (N={comp.n_a}) vs [bold]{comp.forum_b}[/bold] (N={comp.n_b}) | "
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
            item.fname,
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
    db = ScholarDatabase(cfg.db_path)
    meta, samples = db.load_forum_snapshot(snapshot_id)
    report = analyze_forum_snapshot(meta, samples)
    target_dir = Path(out_dir) if out_dir else cfg.output_dir
    csv_path = db.export_snapshot_csv(snapshot_id, target_dir / f"{snapshot_id}_edges.csv")
    json_path = target_dir / f"{snapshot_id}_stats.json"
    json_path.write_text(json.dumps(report.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    gexf_path = export_cooccurrence_gexf(report, target_dir / f"{snapshot_id}_network.gexf")
    console.print(f"[green]已导出:[/green] {csv_path} | {json_path} | {gexf_path}")


@main.command()
@click.option("--host", default="127.0.0.1", show_default=True)
@click.option("--port", default=8000, show_default=True)
@click.pass_obj
def serve(cfg: AppConfig, host: str, port: int) -> None:
    """启动 FastAPI 异步分析服务与 Web 交互控制台。"""
    import uvicorn

    from .api.app import create_app

    uvicorn.run(create_app(cfg), host=host, port=port)


if __name__ == "__main__":
    main()
