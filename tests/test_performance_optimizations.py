"""Regression & concurrency tests for forum/circle collection & 3-tier panel fetcher."""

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
from tieba_analytics.collector.gateway import TiebaGateway
from tieba_analytics.collector.panel_fetcher import (
    PanelFetcher,
    PanelFetchResult,
    _AiohttpPanelBackend,
    _BasePanelBackend,
    is_degraded_panel_payload,
)
from tieba_analytics.collector.user_collector import UserCollector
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
            assert peak_active >= 4, f"Expected concurrent execution, peak_active={peak_active}"
            assert elapsed < 0.45, f"Requests appeared serialized: elapsed={elapsed:.3f}s"
    finally:
        await runner.cleanup()


def test_degraded_panel_payload_detection() -> None:
    """Verify silent 2-key degradation stub is accurately distinguished from healthy payloads."""
    # Exact degraded payload observed in CURRENT_STATE_2026-12-07.md
    assert is_degraded_panel_payload(
        {"no": 0, "error": "成功", "data": {"tb_vip": False, "followed_count": 0}}
    ) is True
    # Healthy payload with honor.grade
    assert is_degraded_panel_payload(
        {"no": 0, "error": "成功", "data": {"honor": {"grade": {"6": {"forum_list": ["拉康"]}}}}}
    ) is False
    # Healthy payload where user simply has no Lv>=6 forums (honor key present as empty dict/list)
    assert is_degraded_panel_payload(
        {"no": 0, "error": "成功", "data": {"id": 123, "name": "u1", "honor": {}}}
    ) is False
    # Business error (no != 0) is NOT degradation
    assert is_degraded_panel_payload({"no": 1130025, "error": "用户不存在", "data": {}}) is False


@pytest.mark.asyncio
async def test_panel_fetcher_auto_escalates_three_tiers() -> None:
    """Verify automatic escalation: Tier 1 (degraded) -> Tier 2 (playwright) -> Tier 3 (selenium)."""
    calls: list[tuple[str, str]] = []

    class _FakeTier(_BasePanelBackend):
        def __init__(self, name: str, degraded: bool, grade: dict[str, list[str]]) -> None:
            self.name = name
            self._degraded = degraded
            self._grade = grade
            self.closed = False

        async def fetch(self, user_name: str) -> PanelFetchResult:
            calls.append((self.name, user_name))
            return PanelFetchResult(
                grade={} if self._degraded else dict(self._grade),
                degraded=self._degraded,
                backend=self.name,
                raw_ok=not self._degraded,
            )

        async def aclose(self) -> None:
            self.closed = True

    t1 = _FakeTier("curl_cffi", degraded=True, grade={})
    t2 = _FakeTier("playwright", degraded=True, grade={})
    t3 = _FakeTier("selenium", degraded=False, grade={"8": ["拉康", "哲学"]})

    fetcher = PanelFetcher(mode="auto", backends=[t1, t2, t3], degrade_threshold=2)
    assert fetcher.active_backend_name == "curl_cffi"

    # 1st degraded hit on t1: still below threshold=2
    assert await fetcher.fetch("u1") == {}
    assert fetcher.active_backend_name == "curl_cffi"

    # 2nd degraded hit on t1: escalates to t2 and immediately retries u2 on t2
    assert await fetcher.fetch("u2") == {}
    assert fetcher.active_backend_name == "playwright"

    # 1st degraded hit on t2 (during normal fetch of u3)
    assert await fetcher.fetch("u3") == {}
    assert fetcher.active_backend_name == "playwright"

    # 2nd degraded hit on t2 -> escalates to t3 (selenium) and returns full honor grade!
    res = await fetcher.fetch("u4")
    assert res == {"8": ["拉康", "哲学"]}
    assert fetcher.active_backend_name == "selenium"

    await fetcher.aclose()
    assert t1.closed and t2.closed and t3.closed


@pytest.mark.asyncio
async def test_fetch_honor_grade_reuses_session_and_deduplicates_inflight() -> None:
    """Verify gateway.fetch_honor_grade reuses pooled aiohttp backend and coalesces inflight calls."""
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
        cfg = TiebaConfig(panel_mode="http", panel_max_concurrency=6, panel_rate_limit_per_sec=0.0)
        async with TiebaGateway(cfg, client_factory=lambda: SimpleNamespace()) as gw:
            fetcher = gw._ensure_panel_fetcher()
            backend = fetcher._backends[0]
            assert isinstance(backend, _AiohttpPanelBackend)
            session = backend._ensure_session()
            backend._warmed = True  # skip live tieba.baidu.com warmup in offline test
            orig_get = session.get

            def _local_get(url, **kwargs):
                return orig_get(f"{base}/home/get/panel", **kwargs)

            session.get = _local_get  # type: ignore[method-assign]

            results = await asyncio.gather(*(gw.fetch_honor_grade("alice") for _ in range(5)))
            assert calls == 1
            assert all(r == {"10": ["拉康", "哲学"]} for r in results)
            assert backend._ensure_session() is session

        assert session.closed
    finally:
        await runner.cleanup()


@pytest.mark.asyncio
async def test_fetch_follow_forums_guards_against_zero_user_id() -> None:
    """Verify id_arg=0 never hits aiotieba.get_follow_forums(0) (which leaks self account)."""
    called_ids: list[object] = []

    class _Client:
        async def get_follow_forums(self, id_arg, pn=1, rn=200):
            called_ids.append(id_arg)
            return SimpleNamespace(objs=[], has_more=False, err=None)

    cfg = TiebaConfig(max_retries=0, rate_limit_per_sec=0.0)
    async with TiebaGateway(cfg, client_factory=_Client) as gw:
        uc = UserCollector(gw)
        # uid=0 with no hint -> skipped completely, 0 upstream calls
        recs, hidden = await uc.fetch_follow_forums("k0", 0)
        assert recs == [] and hidden is True
        assert called_ids == []

        # uid=0 with user_name_hint -> falls back to user_name_hint, never passes 0
        recs2, hidden2 = await uc.fetch_follow_forums("k1", 0, user_name_hint="alice_un")
        assert recs2 == [] and hidden2 is True
        assert called_ids == ["alice_un"]


@pytest.mark.asyncio
async def test_forum_collector_prefers_int_uid_and_rn_200_and_cross_forum_cache() -> None:
    """Verify int user_id priority, rn=200, enrich_profile=False, and cross-forum SQLite/memory cache."""
    recorded_follow_calls: list[tuple[object, int]] = []
    homepage_calls = 0

    class _MockClient:
        async def get_fid(self, fname: str) -> int:
            return 100 if fname == "吧A" else 200

        async def get_member_users(self, fname: str, pn: int = 1):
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
            meta_a, samples_a = await svc.forum_composition(
                "吧A", strategy="member_list", pages=1, level_to_out=1, level_to_valid=4, enrich_profile=False
            )
            assert len(samples_a) == 5
            assert homepage_calls == 0
            assert len(recorded_follow_calls) == 5
            assert all(isinstance(uid, int) and rn == 200 for uid, rn in recorded_follow_calls)

            meta_b, samples_b = await svc.forum_composition(
                "吧B", strategy="member_list", pages=1, level_to_out=1, level_to_valid=4, enrich_profile=False
            )
            assert len(samples_b) == 5
            assert len(recorded_follow_calls) == 5

            svc2 = CollectionService(db, gw)
            meta_c, samples_c = await svc2.forum_composition(
                "吧C", strategy="member_list", pages=1, level_to_out=1, level_to_valid=4, enrich_profile=False
            )
            assert len(samples_c) == 5
            assert len(recorded_follow_calls) == 5
