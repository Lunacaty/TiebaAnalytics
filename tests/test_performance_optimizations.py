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

    fetcher = PanelFetcher(mode="auto", backends=[t1, t2, t3], degrade_threshold=2, human_verify=False)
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


@pytest.mark.asyncio
async def test_selenium_ensure_pool_timeout_never_deadlocks() -> None:
    """Regression for INCIDENT_2026-12-07_DEADLOCK: hung driver init must time out cleanly."""
    from tieba_analytics.collector.panel_fetcher import _SeleniumPanelBackend

    backend = _SeleniumPanelBackend(timeout=1.0, init_timeout=0.15, pool_size=1)
    # Override _init_timeout directly for fast test (ctor clamps to 10.0)
    backend._init_timeout = 0.15

    def _hung_driver():
        time.sleep(5.0)
        return object()

    backend._create_one_driver = _hung_driver  # type: ignore[method-assign]
    t0 = time.monotonic()
    res = await backend.fetch("wkyyaaa")
    elapsed = time.monotonic() - t0
    assert res.timed_out is True
    assert res.degraded is True
    assert elapsed < 1.5
    # Critical: _drivers must remain None (never an empty Queue that would deadlock next caller)
    assert backend._drivers is None
    await backend.aclose()


@pytest.mark.asyncio
async def test_panel_fetcher_human_verify_injects_cookies_and_recovers() -> None:
    """Verify Option 3 human-in-the-loop verification injects cookies and stays on Tier 1."""
    verify_calls = 0

    class _CookieAwareTier(_BasePanelBackend):
        name = "curl_cffi"

        def __init__(self) -> None:
            self.cookies: dict[str, str] = {}

        def apply_cookies(self, cookies: dict[str, str]) -> None:
            self.cookies.update(cookies)

        async def fetch(self, user_name: str) -> PanelFetchResult:
            if self.cookies.get("BAIDUID") == "verified_cookie":
                return PanelFetchResult(
                    grade={"9": ["拉康"]}, degraded=False, backend=self.name, raw_ok=True
                )
            return PanelFetchResult(grade={}, degraded=True, backend=self.name, raw_ok=False)

    async def _fake_human_verify(probe_user: str) -> dict[str, str]:
        nonlocal verify_calls
        verify_calls += 1
        return {"BAIDUID": "verified_cookie"}

    tier1 = _CookieAwareTier()
    fetcher = PanelFetcher(
        mode="auto",
        backends=[tier1],
        degrade_threshold=2,
        human_verify=True,
        human_verifier=_fake_human_verify,
    )
    assert await fetcher.fetch("u1") == {}
    assert verify_calls == 0
    # 2nd degraded response triggers human verification once, injects cookies, and immediately succeeds!
    assert await fetcher.fetch("u2") == {"9": ["拉康"]}
    assert verify_calls == 1
    assert fetcher.active_backend_name == "curl_cffi"
    assert await fetcher.fetch("u3") == {"9": ["拉康"]}
    assert verify_calls == 1
    await fetcher.aclose()


@pytest.mark.asyncio
async def test_panel_inflight_owner_cancellation_does_not_leak_future() -> None:
    """Regression for Section 10: cancelled owner must resolve inflight Future so waiters never hang."""
    started = asyncio.Event()

    class _SlowBackend(_BasePanelBackend):
        name = "slow"

        async def fetch(self, user_name: str) -> PanelFetchResult:
            started.set()
            await asyncio.sleep(10.0)
            return PanelFetchResult(grade={"6": ["x"]}, degraded=False, backend=self.name)

    cfg = TiebaConfig(panel_mode="http", panel_rate_limit_per_sec=0.0, panel_timeout=5.0)
    async with TiebaGateway(cfg, client_factory=lambda: SimpleNamespace()) as gw:
        gw._panel_fetcher = PanelFetcher(mode="auto", backends=[_SlowBackend()], human_verify=False)
        owner = asyncio.create_task(gw.fetch_honor_grade("bob"))
        await started.wait()
        waiter = asyncio.create_task(gw.fetch_honor_grade("bob"))
        await asyncio.sleep(0.02)
        owner.cancel()
        with pytest.raises(asyncio.CancelledError):
            await owner
        # Waiter must wake up immediately instead of hanging forever
        res = await asyncio.wait_for(waiter, timeout=1.0)
        assert res == {}


def test_sqlite_direct_affinity_matches_in_memory_exact() -> None:
    """Verify analyze_affinity_from_snapshots matches analyze_affinity bit-for-bit (full & subsampled)."""
    import random
    from tieba_analytics.analytics.affinity import analyze_affinity, analyze_affinity_from_snapshots
    from tieba_analytics.models import FollowForumRecord, ForumMemberSample, ForumSnapshotMeta, UserProfile

    rng = random.Random(7)
    popular = [f"hot_{i}" for i in range(40)]
    tail = [f"tail_{i}" for i in range(500)]
    with tempfile.TemporaryDirectory() as tmp:
        db = AnalyticsDatabase(Path(tmp) / "aff.db")
        snapshot_ids: dict[str, str] = {}
        samples_by_forum: dict[str, list[ForumMemberSample]] = {}
        for fi in range(5):
            fname = f"bar_{fi}"
            samples: list[ForumMemberSample] = []
            for mi in range(80):
                ukey = f"tb.1.{fi}_{mi}"
                prof = UserProfile(user_id=fi * 1000 + mi + 1, portrait=ukey, user_name=f"u_{fi}_{mi}")
                follows = {
                    f.fname: f
                    for f in (
                        [FollowForumRecord(user_key=ukey, fname=rng.choice(popular), level=rng.randint(1, 10)) for _ in range(8)]
                        + [FollowForumRecord(user_key=ukey, fname=rng.choice(tail), level=rng.randint(1, 10)) for _ in range(6)]
                    )
                }
                samples.append(
                    ForumMemberSample(
                        profile=prof,
                        target_forum_level=rng.randint(1, 10),
                        followed_forums=list(follows.values()),
                        privacy_hidden=(mi % 9 == 0),
                        weight=1.0,
                    )
                )
            meta = ForumSnapshotMeta(
                snapshot_id=f"snap_{fi}",
                forum_name=fname,
                fid=fi + 1,
                sampling_strategy="member_list",
                pages_requested=5,
                level_to_out=1,
                level_to_valid=1,
                total_sampled_users=len(samples),
                valid_users=len(samples),
            )
            db.save_forum_snapshot(meta, samples)
            snapshot_ids[fname] = meta.snapshot_id
            samples_by_forum[fname] = samples

        loaded_full = {f: db.load_forum_snapshot(sid)[1] for f, sid in snapshot_ids.items()}
        r_mem = analyze_affinity(loaded_full, level_to_valid=3, axes=["hot_1", "hot_2"])
        r_sql = analyze_affinity_from_snapshots(db, snapshot_ids, level_to_valid=3, axes=["hot_1", "hot_2"])
        assert r_mem.to_dict() == r_sql.to_dict()

        # Also verify subsampled pushdown matches exactly
        r_mem_sub = analyze_affinity(loaded_full, level_to_valid=3, axes=["hot_1", "hot_2"], max_samples_per_forum=30)
        r_sql_sub = analyze_affinity_from_snapshots(db, snapshot_ids, level_to_valid=3, axes=["hot_1", "hot_2"], max_samples_per_forum=30)
        assert r_mem_sub.to_dict() == r_sql_sub.to_dict()
