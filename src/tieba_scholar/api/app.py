"""FastAPI async service and lightweight web console for TiebaScholar."""

from __future__ import annotations

import asyncio
import secrets
from typing import Any, Callable, Literal

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from ..ai.profiler import AIProfiler
from ..analytics.forum_stats import analyze_forum_snapshot, compare_forum_snapshots
from ..analytics.user_stats import analyze_user_dataset
from ..collector.forum_collector import ForumCollector
from ..collector.gateway import TiebaGateway
from ..collector.user_collector import UserCollector
from ..config import AppConfig
from ..storage.database import ScholarDatabase


class ForumAnalyzeRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    forum_name: str = Field(..., min_length=1)
    strategy: Literal["member_list", "rank_list", "active_threads"] = Field("member_list")
    pages: int = Field(5, ge=1, le=500)
    level_to_out: int = Field(4, ge=1, le=18)
    level_to_valid: int = Field(4, ge=1, le=18)
    with_ai: bool = True


class UserAnalyzeRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    identifier: str = Field(..., min_length=1, description="user_id, portrait, or user_name")
    thread_pages: int = Field(3, ge=1, le=20)
    post_pages: int = Field(3, ge=1, le=20)
    follow_forum_pages: int = Field(5, ge=1, le=20)
    with_ai: bool = True


INDEX_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8" />
<title>TiebaScholar — 贴吧数据分析台</title>
<style>
  body { font-family: -apple-system, BlinkMacSystemFont, "Noto Sans SC", sans-serif; background: #0F172A; color: #E2E8F0; margin: 0; padding: 32px; }
  .wrap { max-width: 920px; margin: 0 auto; }
  h1 { color: #F8FAFC; margin-bottom: 6px; }
  .card { background: #1E293B; border: 1px solid #334155; border-radius: 12px; padding: 20px 24px; margin-top: 18px; }
  input, select, button { padding: 8px 12px; border-radius: 6px; border: 1px solid #475569; background: #0F172A; color: #F8FAFC; margin-right: 8px; }
  button { background: #2563EB; border-color: #2563EB; cursor: pointer; font-weight: 600; }
  pre { background: #020617; padding: 14px; border-radius: 8px; overflow: auto; max-height: 420px; font-size: 12.5px; }
</style>
</head>
<body>
<div class="wrap">
  <h1>TiebaScholar v2.0</h1>
  <p>基于 <code>lumina37/aiotieba</code> 的贴吧多维成分统计、用户历史行为采集与 AI 画像平台。完整 API 文档见 <a href="/docs" style="color:#60A5FA">/docs</a>。</p>
  <div class="card">
    <h3>API Token（可选：服务端启用 TIEBA_SCHOLAR_API_TOKEN 时填写）</h3>
    <input id="token" placeholder="Bearer Token" style="width:320px" />
  </div>
  <div class="card">
    <h3>1. 单吧人员成分多维分析</h3>
    <input id="fname" placeholder="输入吧名（如 显卡）" />
    <select id="strategy"><option value="member_list">会员列表</option><option value="rank_list">等级排行</option><option value="active_threads">活跃发帖</option></select>
    <input id="pages" type="number" value="3" min="1" max="500" style="width:72px" />
    <button onclick="runForum()">开始分析</button>
  </div>
  <div class="card">
    <h3>2. 用户历史发帖/评论/关注与 AI 画像</h3>
    <input id="uid" placeholder="输入 user_id / portrait / 用户名" style="width:260px" />
    <button onclick="runUser()">生成画像</button>
  </div>
  <div class="card">
    <h3>分析输出 (JSON)</h3>
    <pre id="out">等待执行...</pre>
  </div>
</div>
<script>
async function callApi(url, body) {
  const out = document.getElementById('out');
  const token = (document.getElementById('token') || {}).value || '';
  const headers = {'Content-Type': 'application/json'};
  if (token) { headers['Authorization'] = 'Bearer ' + token; }
  try {
    const r = await fetch(url, {
      method: 'POST', headers: headers,
      body: JSON.stringify(body)
    });
    const text = await r.text();
    if (!r.ok) {
      out.textContent = 'HTTP ' + r.status + '\n' + text;
      return;
    }
    try {
      out.textContent = JSON.stringify(JSON.parse(text), null, 2);
    } catch (e) {
      out.textContent = text;
    }
  } catch (e) {
    out.textContent = '请求失败: ' + e;
  }
}
async function runForum() {
  document.getElementById('out').textContent = '采集中，请稍候...';
  await callApi('/api/v1/forums/analyze', {
    forum_name: document.getElementById('fname').value,
    strategy: document.getElementById('strategy').value,
    pages: Number(document.getElementById('pages').value)
  });
}
async function runUser() {
  document.getElementById('out').textContent = '采集用户历史与 AI 画像中...';
  await callApi('/api/v1/users/analyze', {
    identifier: document.getElementById('uid').value
  });
}
</script>
</body>
</html>
"""


def create_app(
    config: AppConfig | None = None,
    client_factory: Callable[[], Any] | None = None,
) -> FastAPI:
    cfg = config or AppConfig.from_env()
    db = ScholarDatabase(cfg.db_path)
    profiler = AIProfiler(cfg.llm)

    app = FastAPI(
        title="TiebaScholar Analytics API",
        version="2.0.0",
        description="Baidu Tieba community & user analytics built on lumina37/aiotieba.",
    )

    if cfg.api_token:
        _PUBLIC_PATHS = {"/", "/health", "/docs", "/openapi.json", "/redoc"}

        @app.middleware("http")
        async def _require_token(request, call_next):  # type: ignore[no-untyped-def]
            if request.url.path in _PUBLIC_PATHS:
                return await call_next(request)
            header = request.headers.get("authorization", "")
            scheme, _, credential = header.partition(" ")
            # RFC 7235: the auth scheme name is case-insensitive.
            if scheme.lower() != "bearer" or not secrets.compare_digest(
                credential.strip(), cfg.api_token
            ):
                return JSONResponse(status_code=401, content={"detail": "Unauthorized"})
            return await call_next(request)

    @app.get("/", response_class=HTMLResponse)
    async def index() -> str:
        return INDEX_HTML

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "version": "2.0.0"}

    @app.get("/api/v1/snapshots")
    def list_snapshots(
        limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0)
    ) -> list[dict[str, Any]]:
        return [s.to_dict() for s in db.list_snapshots(limit=limit, offset=offset)]

    @app.post("/api/v1/forums/analyze")
    async def analyze_forum(req: ForumAnalyzeRequest) -> dict[str, Any]:
        try:
            async with TiebaGateway(cfg.tieba, client_factory=client_factory) as gw:
                collector = ForumCollector(gw)
                meta, samples = await collector.collect_forum_composition(
                    req.forum_name,
                    strategy=req.strategy,
                    pages=req.pages,
                    level_to_out=req.level_to_out,
                    level_to_valid=req.level_to_valid,
                )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        await asyncio.to_thread(db.save_forum_snapshot, meta, samples)
        report = await asyncio.to_thread(analyze_forum_snapshot, meta, samples)
        ai_res = await profiler.analyze_forum(report) if req.with_ai else None
        if ai_res:
            await asyncio.to_thread(
                db.save_ai_analysis, "forum", meta.snapshot_id, ai_res["_meta"]["model"], ai_res
            )
        return {"report": report.to_dict(), "ai_analysis": ai_res}

    @app.post("/api/v1/users/analyze")
    async def analyze_user(req: UserAnalyzeRequest) -> dict[str, Any]:
        raw = req.identifier
        ident: str | int = raw
        if raw.isascii() and raw.isdigit():
            if len(raw) > 19:
                raise HTTPException(status_code=400, detail="user_id 超出 64 位整数范围")
            ident = int(raw)
            if ident <= 0:
                raise HTTPException(status_code=400, detail="user_id 必须为正整数")
        async with TiebaGateway(cfg.tieba, client_factory=client_factory) as gw:
            collector = UserCollector(gw)
            try:
                dataset = await collector.collect_user(
                    ident,
                    thread_pages=req.thread_pages,
                    post_pages=req.post_pages,
                    follow_forum_pages=req.follow_forum_pages,
                )
            except ValueError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            except RuntimeError as exc:
                raise HTTPException(status_code=502, detail=str(exc)) from exc
        await asyncio.to_thread(db.save_user_dataset, dataset)
        report = await asyncio.to_thread(analyze_user_dataset, dataset)
        ai_res = await profiler.analyze_user(dataset, report) if req.with_ai else None
        if ai_res:
            await asyncio.to_thread(
                db.save_ai_analysis,
                "user",
                dataset.profile.canonical_key,
                ai_res["_meta"]["model"],
                ai_res,
            )
        return {"report": report.to_dict(), "ai_analysis": ai_res}

    @app.get("/api/v1/compare/{snap_a}/{snap_b}")
    def compare_snapshots(snap_a: str, snap_b: str) -> dict[str, Any]:
        try:
            meta_a, samples_a = db.load_forum_snapshot(snap_a)
            meta_b, samples_b = db.load_forum_snapshot(snap_b)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        rep_a = analyze_forum_snapshot(meta_a, samples_a)
        rep_b = analyze_forum_snapshot(meta_b, samples_b)
        return compare_forum_snapshots(rep_a, rep_b).to_dict()

    @app.get("/api/v1/archive/stats")
    def archive_stats() -> dict[str, Any]:
        return db.archive_stats()

    @app.get("/api/v1/archive/forums")
    def archive_forums(
        keyword: str = "", limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0)
    ) -> list[dict[str, Any]]:
        return db.search_forums(keyword, limit=limit, offset=offset)

    @app.get("/api/v1/archive/users")
    def archive_users(
        keyword: str = "",
        ip: str = "",
        min_post: int = Query(0, ge=0),
        order: Literal["fetched_at", "post_num", "fan_num", "follow_num", "level", "age"] = Query("fetched_at"),
        gender: Literal["", "m", "f", "unknown"] = Query(""),
        limit: int = Query(50, ge=1, le=500),
        offset: int = Query(0, ge=0),
    ) -> dict[str, Any]:
        total = db.count_users(keyword, gender, ip, min_post)
        items = db.search_users(
            keyword, gender=gender, ip=ip, min_post=min_post, order=order, limit=limit, offset=offset
        )
        return {"total": total, "items": items}

    @app.get("/api/v1/archive/users/{user_key}")
    def archive_user(user_key: str) -> dict[str, Any]:
        detail = db.get_user_detail(user_key)
        if detail is None:
            raise HTTPException(status_code=404, detail=f"User not found: {user_key}")
        return detail

    @app.get("/api/v1/archive/snapshots")
    def archive_snapshots(
        forum: str = "",
        strategy: str = "",
        limit: int = Query(50, ge=1, le=500),
        offset: int = Query(0, ge=0),
    ) -> list[dict[str, Any]]:
        return db.search_snapshots(forum=forum, strategy=strategy, limit=limit, offset=offset)

    @app.get("/api/v1/archive/snapshots/{snapshot_id}")
    def archive_snapshot(snapshot_id: str) -> dict[str, Any]:
        detail = db.get_snapshot_detail(snapshot_id)
        if detail is None:
            raise HTTPException(status_code=404, detail=f"Snapshot not found: {snapshot_id}")
        return detail

    @app.get("/api/v1/archive/events")
    def archive_events(
        forum: str = "",
        user_key: str = "",
        start_ts: int = Query(0, ge=0),
        end_ts: int = Query(0, ge=0),
        limit: int = Query(200, ge=1, le=2000),
        offset: int = Query(0, ge=0),
    ) -> list[dict[str, Any]]:
        if start_ts and end_ts and end_ts < start_ts:
            raise HTTPException(status_code=400, detail="end_ts 不能早于 start_ts")
        return db.query_activity_events(
            forum=forum, user_key=user_key, start_ts=start_ts, end_ts=end_ts, limit=limit, offset=offset
        )

    @app.get("/api/v1/archive/search")
    def archive_search(
        kind: Literal["users", "threads", "posts"] = "posts", q: str = "", limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0)
    ) -> dict[str, Any]:
        if kind not in ("users", "threads", "posts"):
            raise HTTPException(status_code=400, detail="kind must be users/threads/posts")
        return {
            "kind": kind,
            "total": db.count_content(kind, q),
            "items": db.search_content(kind, q, limit=limit, offset=offset),
        }

    return app
