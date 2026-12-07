"""Regression & concurrency tests for forum/circle collection performance optimizations."""

from __future__ import annotations

import asyncio
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

from aiohttp import web
import pytest
import yarl

from tieba_analytics.collector.cache import CollectionService
from tieba_analytics.collector.forum_collector import ForumCollector
from tieba_analytics.collector.gateway import TiebaGateway
from tieba_analytics.config import TiebaConfig
from tieba_analytics.storage.database import AnalyticsDatabase


@pytest.mark.asyncio
async def test_session_net_core_runs_requests_concurrently() -> None:
    """Verify _SessionNetCore no longer serializes concurrent requests behind a lock."""
    active = 0
    peak_active = 0

    async def slow_handler(request: web.Request) -> web.Response:
        nonlocal active, peak_active
        active += 1
        peak_active = max(peak_active, active)
        await asyncio.sleep(0.08)
        active -= 1
        return web.Response(text="ok")

    app = web.Application()
    app.router.add_get("/slow", slow_handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    base = f"http://127.0.0.1:{port}"

    try:
        cfg = TiebaConfig(max_concurrency=16, rate_limit_per_sec=0.0, request_timeout=10.0)
        async with TiebaGateway(cfg) as gw:
            hc = gw.client._http_core
            t0 = time.monotonic()
            reqs = [hc.pack_web_get_request(yarl.URL(f"{base}/slow"), [("i", i)]) for i in range(8)]
            bodies = await asyncio.gather(*(hc.net_core.send(r) for r in reqs))
            elapsed = time.monotonic() - t0
            assert all(b == b"ok" for b in bodies)
            # 8 concurrent 80ms requests would take >= 640ms if serialized; parallel should be << 400ms
            assert peak_active >= 4, f"Expected concurrent execution, peak_active={peak_active}"
            assert elapsed < 0.45, f"Requests appeared serialized: elapsed={elapsed:.3f}s"
    finally:
        await runner.cleanup()


@pytest.mark.asyncio
async def test_fetch_honor_grade_reuses_session_and_deduplicates_inflight() -> None:
    """Verify /home/get/panel reuses one pooled ClientSession and coalesces concurrent calls."""
    calls = 0

    async def panel_handler(request: web.Request) -> web.Response:
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.05)
        return web.json_response(
            {"no": 0, "data": {"honor": {"grade": {"10": {"forum_list": ["拉康", "哲学"]}}}}}
        )

    app = web.Application()
    app.router.add_get("/home/get/panel", panel_handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    base = f"http://127.0.0.1:{port}"

    try:
        cfg = TiebaConfig(panel_max_concurrency=6, panel_rate_limit_per_sec=0.0)
        async with TiebaGateway(cfg, client_factory=lambda: SimpleNamespace()) as gw:
            session = gw._ensure_panel_session()

            # Redirect panel URL to local test server by wrapping session.get
            orig_get = session.get

            def _local_get(url, **kwargs):
                return orig_get(f"{base}/home/get/panel", **kwargs)

            session.get = _local_get  # type: ignore[method-assign]

            # 5 concurrent requests for the same username must coalesce into 1 HTTP request
            results = await asyncio.gather(*(gw.fetch_honor_grade("alice") for _ in range(5)))
            assert calls == 1
            assert all(r == {"10": ["拉康", "哲学"]} for r in results)
            # Session is still the exact same reused instance
            assert gw._ensure_panel_session() is session

        # Panel session must be closed cleanly on gateway exit
        assert session.closed
    finally:
        await runner.cleanup()


@pytest.mark.asyncio
async def test_forum_collector_prefers_int_uid_and_rn_200_and_cross_forum_cache() -> None:
    """Verify int user_id priority, rn=200, enrich_profile=False, and cross-forum SQLite/memory cache."""
    recorded_follow_calls: list[tuple[object, int]] = []
    homepage_calls = 0

    class _MockClient:
        async def get_fid(self, fname: str) -> int:
            return 100 if fname == "吧A" else 200

        async def get_member_users(self, fname: str, pn: int = 1):
            # Shared members u1..u5 appear in both 吧A and 吧B
            objs = [
                SimpleNamespace(
                    user_id=1000 + i,
                    portrait=f"tb.1.p{i}",
                    user_name=f"user_{i}",
                    nick_name=f"nick_{i}",
                    level=8,
                )
                for i in range(1, 6)
            ]
            return SimpleNamespace(objs=objs, has_more=False, err=None, page=SimpleNamespace(total_page=1))

        async def get_homepage(self, ident, pn: int = 1):
            nonlocal homepage_calls
            homepage_calls += 1
            return SimpleNamespace(user=SimpleNamespace(user_id=1001, portrait="tb.1.p1"), err=None)

        async def get_follow_forums(self, id_arg, pn: int = 1, rn: int = 50):
            recorded_follow_calls.append((id_arg, rn))
            await asyncio.sleep(0.01)
            return SimpleNamespace(
                objs=[
                    SimpleNamespace(fname="哲学", fid=1, level=9, exp=1000),
                    SimpleNamespace(fname="数学", fid=2, level=7, exp=300),
                ],
                has_more=False,
                err=None,
            )

    with tempfile.TemporaryDirectory() as tmp:
        db = AnalyticsDatabase(Path(tmp) / "perf.db")
        cfg = TiebaConfig(max_concurrency=16, rate_limit_per_sec=0.0)
        async with TiebaGateway(cfg, client_factory=_MockClient) as gw:
            svc = CollectionService(db, gw)
            # First forum: enrich_profile=False -> 0 homepage calls, 5 follow calls with int uid & rn=200
            meta_a, samples_a = await svc.forum_composition(
                "吧A", strategy="member_list", pages=1, level_to_out=1, level_to_valid=4, enrich_profile=False
            )
            assert len(samples_a) == 5
            assert homepage_calls == 0
            assert len(recorded_follow_calls) == 5
            assert all(isinstance(uid, int) and rn == 200 for uid, rn in recorded_follow_calls)

            # Second forum with identical overlapping members: 0 additional follow calls!
            meta_b, samples_b = await svc.forum_composition(
                "吧B", strategy="member_list", pages=1, level_to_out=1, level_to_valid=4, enrich_profile=False
            )
            assert len(samples_b) == 5
            assert len(recorded_follow_calls) == 5  # Reused from shared cache!

            # Fresh CollectionService (empty memory cache) still reuses SQLite DB cache!
            svc2 = CollectionService(db, gw)
            meta_c, samples_c = await svc2.forum_composition(
                "吧C", strategy="member_list", pages=1, level_to_out=1, level_to_valid=4, enrich_profile=False
            )
            assert len(samples_c) == 5
            assert len(recorded_follow_calls) == 5  # Reused from SQLite!
