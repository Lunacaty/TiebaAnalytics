"""FastAPI REST service for Tieba Analytics.

Every CLI capability is exposed here; the only web surface is the OpenAPI
documentation at ``/docs`` (Swagger UI) and ``/redoc``. There is deliberately no
bundled HTML console — clients call the JSON API directly.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import secrets
import sqlite3
import tempfile
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Callable, Literal
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .. import __version__
from ..ai.profiler import AIProfiler
from ..analytics.affinity import analyze_affinity, analyze_affinity_from_snapshots
from ..analytics.forum_stats import (
    analyze_forum_snapshot,
    compare_forum_snapshots,
    discover_related_candidates,
    export_cooccurrence_gexf,
)
from ..analytics.history_stats import analyze_history
from ..analytics.user_stats import analyze_user_dataset
from ..collector.activity_history import build_periods
from ..collector.cache import CollectionService
from ..collector.forum_collector import ForumCollector
from ..collector.gateway import TiebaGateway, UpstreamCollectionError
from ..config import AppConfig
from ..storage.database import AnalyticsDatabase

logger = logging.getLogger(__name__)
MAX_SQLITE_INT = (1 << 63) - 1

TAGS = [
    {"name": "meta", "description": "健康检查与服务信息"},
    {"name": "collect", "description": "联网采集：吧成分 / 用户 / 家族 / 两种时序历史"},
    {"name": "snapshots", "description": "快照报告、下钻、对比与导出"},
    {"name": "archive", "description": "归档检索与管理（吧 / 用户 / 快照 / 事件 / 全文检索）"},
    {"name": "maintenance", "description": "断点、缓存、FTS、只读 SQL、删除与压缩"},
]


# --------------------------------------------------------------------------- #
# Request models
# --------------------------------------------------------------------------- #
class ForumAnalyzeRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    forum_name: str = Field(..., min_length=1, description="目标吧名")
    # active_threads 按「发帖时间」倒序取最新主题帖（不使用 aiotieba 默认的按回复排序）
    strategy: Literal["member_list", "rank_list", "active_threads"] = Field(
        "member_list", description="采样策略"
    )
    pages: int = Field(500, ge=1, le=500, description="成员/列表页数（默认 500 页 ≈ 12000 人）")
    level_to_out: int = Field(4, ge=1, le=18, description="目标吧准出等级")
    level_to_valid: int = Field(4, ge=1, le=18, description="关联吧准入等级")
    max_members: int = Field(7000, ge=0, le=12000, description="成员采样上限，0=不限（仍受 12000 硬上限）")
    follow_forum_pages: int = Field(5, ge=1, le=200, description="每个成员最多抓取关注吧页数；查吧成分默认只取前 5 页")
    enrich_profile: bool = Field(False, description="是否额外拉取成员主页资料（性别/吧龄/IP）；关闭可显著提速")
    with_ai: bool = True
    refresh: bool = Field(False, description="忽略缓存重新采集（仍可断点续采）")
    restart: bool = Field(False, description="忽略断点从头采集")
    max_age_hours: int = Field(168, ge=0, description="缓存有效期（小时）")


class UserAnalyzeRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    identifier: str = Field(..., min_length=1, description="user_id / portrait / user_name")
    # 上限放到 200 页是为了支持前端「爬取全部」一次性抓完；
    # 正常按需查询仍可用小值（默认 5/5/10）。
    thread_pages: int = Field(5, ge=1, le=200)
    post_pages: int = Field(5, ge=1, le=200)
    follow_forum_pages: int = Field(200, ge=1, le=200)
    with_ai: bool = True
    refresh: bool = False
    restart: bool = False
    max_age_hours: int = Field(168, ge=0)


class FamilyAnalyzeRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, allow_inf_nan=False)

    center_forum: str = Field(..., min_length=1, description="中心吧")
    forums: list[str] = Field(
        default_factory=list,
        max_length=200,
        description="其它成员吧（上限 200，含中心吧共 201 个）",
    )
    discover: int = Field(0, ge=0, le=200, description="从中心吧成分自动发现 Top N 关联吧")
    match: str = Field("", description="discover 时只保留名字含该子串的吧")
    pages: int = Field(500, ge=1, le=500, description="每个成员吧的成员列表页数（默认 500 页 ≈ 12000 人）")
    follow_forum_pages: int = Field(5, ge=1, le=200, description="每个成员最多抓取关注吧页数；查家族默认只取前 5 页")
    sample_per_forum: int = Field(7000, ge=0, le=12000)
    level_valid: int = Field(4, ge=1, le=18)
    distance_metric: Literal["hellinger", "jsd", "aitchison", "cosine"] = "hellinger"
    weight: Literal["tfidf", "count", "proportion", "binary"] = "tfidf"
    embedding_method: Literal["ca", "mds"] = "mds"
    cluster_threshold: float = Field(0.25, ge=0.0, le=1.0)
    manual_center: str = Field("", description="手动指定中心吧（留空=全维距离 Medoid）")
    axes: list[str] = Field(default_factory=list, description="降维坐标轴，可任意多个")

    @field_validator("axes")
    @classmethod
    def _drop_blank_axes(cls, value: list[str]) -> list[str]:
        # A whitespace-only entry became a real axis name and produced an empty
        # dimension in the report.
        return [item.strip() for item in value if isinstance(item, str) and item.strip()]
    dims: int = Field(0, ge=0, description="保留的外部成分维度数，0=次线性自动 20~60 维")
    min_share: float = Field(0.02, ge=0.0, le=1.0, description="稀有成分剔除阈值")
    min_count: int = Field(0, ge=0)
    centrifugality_k: float = Field(3.0, ge=0.0, le=1000.0, description="离心度阈值 k")
    exclude_stopwords: bool = Field(True, description="是否过滤全站跨圈大吧黑名单（自动豁免成员吧与 axes）")
    max_samples_per_forum: int = Field(
        0, ge=0, le=12000,
        description="每个吧参与计算的最大样本数（均匀抽样，0=不限，默认不限）",
    )
    extra_stopwords: list[str] = Field(default_factory=list, description="额外过滤的自定义黑名单吧名")
    refresh: bool = False
    restart: bool = False
    max_age_hours: int = Field(168, ge=0)


class MemberHistoryRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    forum_name: str = Field(..., min_length=1)
    cohorts: int = Field(8, ge=1, le=100)
    sample_per_cohort: int = Field(0, ge=0, description="0=自动（总上限 7000 按批均分）")
    max_pages: int = Field(500, ge=1, le=500)
    follow_forum_pages: int = Field(200, ge=1, le=200)
    level_valid: int = Field(1, ge=1, le=18)
    refresh: bool = False
    restart: bool = False
    max_age_hours: int = Field(168, ge=0)


class ActivityHistoryRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, allow_inf_nan=False)

    forum_name: str = Field(..., min_length=1)
    start: str = Field(..., description="起始日期 YYYY-MM-DD")
    end: str = Field(..., description="结束日期 YYYY-MM-DD")
    segments: int = Field(4, ge=1, le=100)
    max_pages: int = Field(200, ge=1, le=500)
    max_threads: int = Field(400, ge=1, le=5000)
    with_comments: bool = True
    comment_limit: int = Field(10, ge=1, le=50)
    max_reply_pages: int = Field(3, ge=1, le=20)
    activity_window_hours: float = Field(8.0, ge=1.0, le=87600.0, description="同人多条发言的对数加权时间窗")
    sample_per_period: int = Field(
        7000, ge=0, le=MAX_SQLITE_INT, description="每段最多分析的用户数，0=不限"
    )
    follow_forum_pages: int = Field(200, ge=1, le=200)
    level_valid: int = Field(1, ge=1, le=18)
    refresh: bool = False
    restart: bool = False
    max_age_hours: int = Field(168, ge=0)


class DrilldownRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    sub_forum_name: str = Field(..., min_length=1, description="要下钻的关联吧")
    level_valid: int = Field(4, ge=1, le=18)
    save: bool = Field(True, description="是否把下钻结果保存为新快照")


class CredentialRequest(BaseModel):
    """贴吧凭证：BDUSS 必填项可从浏览器 Cookie 取得；STOKEN 用于成员列表等接口。"""

    model_config = ConfigDict(str_strip_whitespace=True)

    bduss: str = Field("", description="百度贴吧 BDUSS cookie 值")
    stoken: str = Field("", description="百度贴吧 STOKEN cookie 值（可选）")
    proxy: str = Field("", description="HTTP 代理，如 http://127.0.0.1:7897（可选）")
    proxy_bypass: bool = Field(False, description="直连贴吧（忽略代理）；国内站点通常更快")


class LlmSettingsRequest(BaseModel):
    """LLM 配置：留空的字段表示不修改。api_key 为空串表示清除密钥。"""

    model_config = ConfigDict(str_strip_whitespace=True)

    provider: str = Field("", description="openai_compatible | gemini | ollama | offline")
    base_url: str = Field("", description="API 基址，留空则按 provider 自动选择")
    model: str = Field("", description="模型名，如 gpt-4o-mini")
    api_key: str = Field("", description="API 密钥；传 __CLEAR__ 表示清除")
    temperature: float = Field(-1.0, ge=-1.0, le=2.0)
    timeout: float = Field(0.0, ge=0.0, le=600.0)
class SqlRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    sql: str = Field(..., min_length=1, description="只读 SQL（SELECT / WITH / PRAGMA）")
    limit: int = Field(500, ge=1, le=10000)


# --------------------------------------------------------------------------- #
# Collection runtime
# --------------------------------------------------------------------------- #
class _CollectionRuntime:
    """Owns the gateway and the CollectionService on a private event loop thread.

    ``CollectionService`` mixes ``aiotieba``/``aiohttp`` awaits with inline SQLite
    I/O (including per-sample writes and FTS rebuilds). Running it on the FastAPI
    loop would freeze every other request, so it lives on its own loop in its own
    thread and handlers await it from the outside.

    The single instance per app keeps the single-flight locks, the concurrency
    semaphore, the token bucket and the aiotieba session intact across requests,
    which a per-call ``asyncio.to_thread`` could not do: those primitives are bound
    to the loop they first run on.
    """

    def __init__(
        self,
        config: AppConfig,
        db: AnalyticsDatabase,
        client_factory: Callable[[], Any] | None = None,
    ) -> None:
        self._config = config
        self._db = db
        self._client_factory = client_factory
        self._loop: asyncio.AbstractEventLoop | None = asyncio.new_event_loop()
        self._thread: threading.Thread | None = None
        self.gateway: TiebaGateway | None = None
        self.service: CollectionService | None = None

    def _spawn(self) -> asyncio.AbstractEventLoop:
        loop = self._loop
        if loop is None or self._thread is None:
            raise RuntimeError("collection runtime 已关闭")
        return loop

    async def _astart(self) -> None:
        gateway = TiebaGateway(self._config.tieba, client_factory=self._client_factory)
        await gateway.__aenter__()
        self.gateway = gateway
        self.service = CollectionService(self._db, gateway)

    async def start(self) -> None:
        loop = self._loop
        if loop is None:
            raise RuntimeError("collection runtime 已关闭")
        self._thread = threading.Thread(
            target=loop.run_forever, name="tieba-collection", daemon=True
        )
        self._thread.start()
        try:
            await self._await_future(asyncio.run_coroutine_threadsafe(self._astart(), loop))
        except BaseException:
            # 初始化失败时 lifespan 还没把 runtime 交给 state，aclose() 永远
            # 不会被调用：先自己收尾，否则每次失败都永久泄漏一条线程和一个
            # 运行中的事件循环。
            await self.aclose()
            raise

    async def _await_future(self, future: Any) -> Any:
        current = asyncio.get_running_loop()
        wrapped = asyncio.wrap_future(future, loop=current)
        try:
            return await wrapped
        except asyncio.CancelledError:
            # A client disconnect must reach the worker loop: never swallow it.
            future.cancel()
            raise

    async def call(self, name: str, *args: Any, **kwargs: Any) -> Any:
        """Run ``service.<name>`` on the collection loop and return its result."""
        service = self.service
        if service is None:
            raise RuntimeError("collection runtime 尚未启动")
        loop = self._spawn()
        future = asyncio.run_coroutine_threadsafe(
            getattr(service, name)(*args, **kwargs), loop
        )
        return await self._await_future(future)

    async def _drain_pending(self, loop: Any) -> None:
        """Cancel and await every task still pending on the collection loop."""

        async def _drain() -> None:
            current = asyncio.current_task()
            pending = [t for t in asyncio.all_tasks() if t is not current]
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)

        try:
            future = asyncio.run_coroutine_threadsafe(_drain(), loop)
            # 等待放在工作线程里：aclose 自身可能正在被取消，直接在事件循环
            # 上 await 会让 CancelledError 跳过后续 stop/join/close。
            await asyncio.to_thread(future.result, 5.0)
        except BaseException:  # noqa: BLE001 - shutdown must not raise
            logger.debug("draining collection loop tasks failed", exc_info=True)

    async def aclose(self) -> None:
        loop, thread, gateway = self._loop, self._thread, self.gateway
        self._loop = None
        self._thread = None
        self.gateway = None
        self.service = None
        if loop is None:
            return
        try:
            if thread is not None and thread.is_alive():
                # R16-M05: 先取消并排空在途任务，再拆掉底层 HTTP 客户端——
                # 否则在途采集会先撞上「连接已关闭」，而不是干净地取消。
                await self._drain_pending(loop)
                if gateway is not None:
                    try:
                        await self._await_future(
                            asyncio.run_coroutine_threadsafe(
                                gateway.__aexit__(None, None, None), loop
                            )
                        )
                    except Exception:  # noqa: BLE001 - shutdown must not raise
                        logger.warning("failed to close collection gateway", exc_info=True)
        finally:
            # Python 3.11+ 的 CancelledError 继承自 BaseException：停机取消时
            # 也必须停循环、等线程退出并关闭循环，否则永久泄漏后台线程。
            try:
                if thread is not None and thread.is_alive():
                    # M-09: 排空已在上面完成（R16-M05 调整了顺序）；这里只需要
                    # 停循环、等线程退出并关闭循环，避免调用方永久挂起。
                    loop.call_soon_threadsafe(loop.stop)
                    # Join off the event loop so a slow close never blocks /health.
                    await asyncio.to_thread(thread.join, 5.0)
                if thread is None or not thread.is_alive():
                    loop.close()
            except RuntimeError:  # pragma: no cover - loop already torn down
                logger.debug("collection loop already closed", exc_info=True)


async def _close_quietly(items: list[_CollectionRuntime]) -> None:
    """Close runtimes one by one; a failure or cancel must not skip the rest.

    清理必须尽量做完，但 asyncio 的取消语义不能被吞掉：期间收到的
    CancelledError 会在全部关闭尝试结束后重新抛出。若在 yield 之前吞掉它，
    一个已被客户端取消的请求会继续发起完整的上游采集。
    """
    cancelled: BaseException | None = None
    for item in items:
        try:
            await item.aclose()
        except asyncio.CancelledError as exc:
            cancelled = cancelled or exc
        except Exception:  # noqa: BLE001 - 清理失败不得掩盖上游错误
            logger.warning("failed to close collection runtime", exc_info=True)
    if cancelled is not None:
        raise cancelled

# --------------------------------------------------------------------------- #
# App factory
# --------------------------------------------------------------------------- #
def create_app(
    config: AppConfig | None = None,
    client_factory: Callable[[], Any] | None = None,
) -> FastAPI:
    cfg = config or AppConfig.from_env()
    db = AnalyticsDatabase(cfg.db_path)
    profiler = AIProfiler(cfg.llm)
    lazy: dict[str, Any] = {"runtime": None, "loop": None, "refs": {}}

    # H-03: 引用计数按 runtime 实例独立维护（id -> [实例, 计数]），而不是共享
    # 的一个 users 计数。跨事件循环换实例时，旧实例可能仍在服务旧循环上的
    # 活跃请求，只有它的计数归零才能关闭。所有调用都在 lazy_lock 内进行。
    def _ref_add(runtime: _CollectionRuntime) -> None:
        entry = lazy["refs"].get(id(runtime))
        if entry is None:
            lazy["refs"][id(runtime)] = [runtime, 1]
        else:
            entry[1] += 1

    def _ref_release(runtime: _CollectionRuntime) -> int:
        entry = lazy["refs"].get(id(runtime))
        if entry is None:
            return 0
        entry[1] -= 1
        if entry[1] > 0:
            return entry[1]
        lazy["refs"].pop(id(runtime), None)
        return 0

    def _ref_count(runtime: _CollectionRuntime) -> int:
        entry = lazy["refs"].get(id(runtime))
        return entry[1] if entry is not None else 0


    # M-16: 跨事件循环共享的 asyncio.Lock 存在跨线程唤醒竞态（循环 A 释放锁时
    # 直接唤醒循环 B 的 Future）；改用同步 threading.Lock 保护 lazy 字典的
    # 同步读写区间，所有 await 都在锁外进行。
    lazy_lock = threading.Lock()

    def _upstream_failure(exc: BaseException) -> HTTPException:
        logger.warning("upstream collection failed: %s", exc)
        text = str(exc).lower()
        # 把常见失败原因区分出来：用户需要知道是网络、凭证还是贴吧接口的问题，
        # 笼统的「请稍后重试」会让人反复重试却不知道要改什么。
        if "timeout" in text or "连接" in text or "connection" in text:
            detail = (
                "无法连接贴吧接口（连接超时）。若本机开着代理，请在设置里填写代理地址，"
                "或让代理放行 tiebac.baidu.com。"
            )
        elif "未登录" in text or "登录失败" in text or "like" in text or "无权" in text or "permission" in text:
            detail = (
                "贴吧拒绝了关注吧接口（常见于未登录或 BDUSS 失效）。"
                "请在设置里填写有效的 BDUSS 后重试。"
            )
        elif "失败过多" in text or "抓取失败" in text:
            detail = (
                "成员资料抓取失败过多，已中止以保留断点。"
                "通常是网络不稳定或凭证失效，请检查代理与 BDUSS 后重试。"
            )
        else:
            detail = "上游采集失败，请稍后重试"
        return HTTPException(status_code=502, detail=detail)

    async def _open_runtime() -> _CollectionRuntime:
        runtime = _CollectionRuntime(cfg, db, client_factory)
        await runtime.start()
        return runtime

    @asynccontextmanager
    async def lifespan(application: FastAPI):  # type: ignore[no-untyped-def]
        runtime = await _open_runtime()
        application.state.runtime = runtime
        application.state.gateway = runtime.gateway
        application.state.service = runtime.service
        try:
            yield
        finally:
            # Reset before closing so a failed shutdown cannot leave an
            # already-closed gateway behind for the next startup.
            application.state.runtime = None
            application.state.gateway = None
            application.state.service = None
            await runtime.aclose()


    @asynccontextmanager
    async def _shared_service():
        # Reuse the lifespan runtime: single-flight locks, concurrency cap, rate
        # limiter and the aiotieba session all live on one loop that must survive
        # across HTTP requests.
        runtime = getattr(app.state, "runtime", None)
        if runtime is not None:
            yield runtime
            return
        # No ASGI lifespan (a bare TestClient, some serverless adapters). Keep one
        # runtime alive while requests overlap, so the single-flight locks and the
        # concurrency cap still apply, and close it as soon as the last one ends —
        # that is what keeps an unmanaged gateway from leaking.
        loop = asyncio.get_running_loop()
        runtime: _CollectionRuntime | None = None
        unused: _CollectionRuntime | None = None
        retiring: list[_CollectionRuntime] = []
        # H-08: 引用计数必须在取得 runtime 的同一临界区内递增，并用局部
        # acquired 标记保护 finally 的递减——此前递增发生在 await stale/unused
        # 关闭之后，既存在「胜出请求已关闭实例、后到请求仍拿到它」的
        # Use-After-Close，也存在「从未递增却因取消进入 finally 误减」的
        # 活跃实例误关。
        acquired = False
        with lazy_lock:
            current = lazy["runtime"]
            if current is not None and lazy["loop"] is loop:
                runtime = current
                _ref_add(runtime)
                acquired = True
            elif current is not None:
                # H-03: 跨事件循环换实例时只摘槽位，不能直接关闭旧实例——它
                # 可能仍在服务旧循环上的活跃请求。计数归零时由最后一个使用者
                # 关闭；若此刻已无使用者，就在本请求里退役它。
                lazy["runtime"] = None
                lazy["loop"] = None
                if _ref_count(current) == 0:
                    retiring.append(current)
        if runtime is None:
            # H-07/M-16: 重建在锁外 await；任何取消/异常都必须先于引用计数
            # 递增发生，否则计数会永久滞留。
            try:
                opened = await _open_runtime()
            except BaseException:
                for item in retiring:
                    try:
                        await item.aclose()
                    except Exception:  # noqa: BLE001 - shutdown must not raise
                        logger.warning("failed to close retired runtime", exc_info=True)
                raise
            with lazy_lock:
                current = lazy["runtime"]
                if current is None:
                    lazy["runtime"] = opened
                    lazy["loop"] = loop
                    _ref_add(opened)
                    runtime = opened
                    acquired = True
                else:
                    # 并发协程已抢先登记：本请求登记对同一实例的使用权，
                    # 并关闭自己多开出来的那个（从未登记，关闭安全）。
                    runtime = current
                    _ref_add(runtime)
                    acquired = True
                    unused = opened
        try:
            # H-07: 未采用实例的关闭在 try 内进行——此前位于 try/finally 之外，
            # 客户端断开触发的 CancelledError 会跳过 finally，让引用计数永久
            # 滞留并泄漏后台线程。
            await _close_quietly([unused] if unused is not None else [])
            yield runtime
        finally:
            to_close: _CollectionRuntime | None = None
            # H-08: 只有真正登记过引用计数（acquired）的请求才递减，避免
            # 取消发生在登记之前时误减、进而关闭活跃实例。
            if acquired:
                with lazy_lock:
                    remaining = _ref_release(runtime)
                    if remaining == 0:
                        # 引用归零：若它仍是共享槽位，顺带摘掉槽位，让下一个
                        # 请求开新实例而不是复用正在关闭的这个。
                        if lazy["runtime"] is runtime:
                            lazy["runtime"] = None
                            lazy["loop"] = None
                        to_close = runtime
            # 加固：退役实例统一在 finally 里逐个独立关闭——即便 to_close 的
            # 关闭被取消，也不会漏掉 retiring 里的后台线程。
            await _close_quietly(
                ([to_close] if to_close is not None else []) + retiring
            )

    app = FastAPI(
        title="Tieba Analytics API",
        version=__version__,
        lifespan=lifespan,
        description=(
            "Baidu Tieba community & user analytics built on lumina37/aiotieba。\n\n"
            "**能力对齐 CLI**：`forum` → `/api/v1/collect/forum`，`family` → `/api/v1/collect/family`，"
            "`history` → `/api/v1/collect/history/member-order`，`activity` → `/api/v1/collect/history/activity`，"
            "`user` → `/api/v1/collect/user`，`drilldown`/`compare`/`export` → `/api/v1/snapshots/...`，"
            "`db *` → `/api/v1/archive/...` 与 `/api/v1/maintenance/...`。\n\n"
            "鉴权：服务端设置 `TIEBA_ANALYTICS_API_TOKEN` 后，除 `/health`、`/`、`/docs`、`/openapi.json`、"
            "`/redoc` 外所有接口需 `Authorization: Bearer <token>`。"
        ),
        openapi_tags=TAGS,
    )

    # BUG-08: 全局兜底——锁库超时等 OperationalError 统一 503，不再裸 500。
    # rebuild_fts / vacuum 等已局部捕获的端点不受影响。
    @app.exception_handler(sqlite3.OperationalError)
    async def _sqlite_busy_handler(request, exc: sqlite3.OperationalError):  # type: ignore[no-untyped-def]
        logger.warning("sqlite busy on %s %s: %s", request.method, request.url.path, exc)
        return JSONResponse(status_code=503, content={"detail": "数据库忙，请稍后重试"})

    if cfg.api_token:
        _PUBLIC_PATHS = {"/", "/health", "/docs", "/openapi.json", "/redoc", "/docs/oauth2-redirect"}

        @app.middleware("http")
        async def _require_token(request, call_next):  # type: ignore[no-untyped-def]
            if request.url.path in _PUBLIC_PATHS:
                return await call_next(request)
            header = request.headers.get("authorization", "")
            scheme, _, credential = header.partition(" ")
            # RFC 7235: the auth scheme name is case-insensitive.
            # compare_digest(str, str) only accepts ASCII: a header carrying
            # 0x80-0xFF bytes (or a non-ASCII configured token) raised TypeError
            # and turned every such request into an unhandled 500.
            if scheme.lower() != "bearer" or not secrets.compare_digest(
                credential.strip().encode("utf-8"), cfg.api_token.encode("utf-8")
            ):
                return JSONResponse(
                    status_code=401,
                    content={"detail": "Unauthorized"},
                    # RFC 7235 §3.1：401 响应必须携带 WWW-Authenticate。
                    headers={"WWW-Authenticate": "Bearer"},
                )
            return await call_next(request)

    # ------------------------------------------------------------------ #
    # meta
    # ------------------------------------------------------------------ #
    @app.get("/", tags=["meta"], summary="服务信息（API 索引）")
    def index() -> dict[str, Any]:
        return {
            "name": "Tieba Analytics API",
            "version": __version__,
            "docs": "/docs",
            "openapi": "/openapi.json",
            "auth": "bearer" if cfg.api_token else "none",
            "endpoints": sorted(
                {
                    f"{method} {route.path}"
                    for route in app.routes
                    # Deprecated aliases carry include_in_schema=False; listing them
                    # advertised endpoints that are intentionally hidden.
                    if getattr(route, "include_in_schema", True)
                    for method in getattr(route, "methods", set())
                    if method not in {"HEAD", "OPTIONS"}
                }
            ),
        }


    # ------------------------------------------------------------------ #
    # settings: 凭证（BDUSS / STOKEN）
    # ------------------------------------------------------------------ #
    @app.get("/api/v1/settings/credentials", tags=["meta"], summary="查询凭证配置状态")
    def get_credentials() -> dict[str, Any]:
        """只返回是否已配置，绝不回显凭证内容。"""
        return {
            "bduss_configured": bool(cfg.tieba.bduss),
            "stoken_configured": bool(cfg.tieba.stoken),
            "proxy": cfg.tieba.proxy or "",
            "proxy_bypass": cfg.tieba.proxy_bypass,
        }

    @app.post("/api/v1/settings/credentials", tags=["meta"], summary="设置贴吧凭证")
    async def set_credentials(req: CredentialRequest) -> dict[str, Any]:
        """运行时更新凭证，无需重启；同时写入 .env 以便下次启动仍生效。"""
        cfg.tieba.bduss = (req.bduss or "").strip()
        cfg.tieba.stoken = (req.stoken or "").strip()
        if req.proxy.strip():
            cfg.tieba.proxy = req.proxy.strip()
        cfg.tieba.proxy_bypass = bool(req.proxy_bypass)
        if cfg.tieba.proxy_bypass:
            cfg.tieba.proxy = None
        # 网关是懒创建的，清掉缓存让下次采集用新凭证
        lazy["runtime"] = None
        # 落盘到 .env 只在该文件已存在时进行：否则测试或一次性运行会凭空
        # 造出一个 .env，污染后续进程的配置（曾导致跨测试相互影响）。
        env_path = Path(".env")
        if not env_path.is_file():
            return {
                "bduss_configured": bool(cfg.tieba.bduss),
                "stoken_configured": bool(cfg.tieba.stoken),
                "proxy": cfg.tieba.proxy or "",
            "proxy_bypass": cfg.tieba.proxy_bypass,
                "persisted": False,
            }
        try:
            lines: list[str] = []
            if env_path.is_file():
                lines = [
                    ln for ln in env_path.read_text(encoding="utf-8").splitlines()
                    if not ln.strip().startswith(("TIEBA_BDUSS=", "TIEBA_STOKEN=", "TIEBA_PROXY="))
                ]
            if cfg.tieba.bduss:
                lines.append(f"TIEBA_BDUSS={cfg.tieba.bduss}")
            if cfg.tieba.stoken:
                lines.append(f"TIEBA_STOKEN={cfg.tieba.stoken}")
            if cfg.tieba.proxy:
                lines.append(f"TIEBA_PROXY={cfg.tieba.proxy}")
            await asyncio.to_thread(env_path.write_text, "\n".join(lines) + "\n", encoding="utf-8")
        except OSError as exc:
            logger.warning("写入 .env 失败（凭证仅在本次运行生效）: %s", exc)
        return {
            "bduss_configured": bool(cfg.tieba.bduss),
            "stoken_configured": bool(cfg.tieba.stoken),
            "proxy": cfg.tieba.proxy or "",
            "proxy_bypass": cfg.tieba.proxy_bypass,
            "persisted": env_path.is_file(),
        }

    # ------------------------------------------------------------------ #
    # settings: LLM
    # ------------------------------------------------------------------ #
    @app.get("/api/v1/settings/llm", tags=["meta"], summary="查询 LLM 配置")
    def get_llm_settings() -> dict[str, Any]:
        """只返回是否已配置密钥，不回显明文。"""
        return {
            "provider": cfg.llm.provider,
            "base_url": cfg.llm.base_url,
            "model": cfg.llm.model,
            "temperature": cfg.llm.temperature,
            "timeout": cfg.llm.timeout,
            "api_key_configured": bool(cfg.llm.api_key),
            "is_configured": cfg.llm.is_configured,
        }

    @app.post("/api/v1/settings/llm", tags=["meta"], summary="设置 LLM 配置")
    async def set_llm_settings(req: LlmSettingsRequest) -> dict[str, Any]:
        """运行时更新 LLM 配置并重建 profiler，无需重启。"""
        nonlocal profiler
        if req.provider:
            cfg.llm.provider = req.provider.strip().lower()
        if req.base_url:
            cfg.llm.base_url = req.base_url.strip()
        if req.model:
            cfg.llm.model = req.model.strip()
        if req.api_key == "__CLEAR__":
            cfg.llm.api_key = ""
        elif req.api_key:
            cfg.llm.api_key = req.api_key.strip()
        if req.temperature >= 0:
            cfg.llm.temperature = float(req.temperature)
        if req.timeout > 0:
            cfg.llm.timeout = float(req.timeout)
        profiler = AIProfiler(cfg.llm)
        env_path = Path(".env")
        persisted = False
        if env_path.is_file():
            try:
                keep = [
                    ln for ln in env_path.read_text(encoding="utf-8").splitlines()
                    if not ln.strip().startswith(("LLM_PROVIDER=", "LLM_BASE_URL=", "LLM_MODEL=", "LLM_API_KEY="))
                ]
                keep.append(f"LLM_PROVIDER={cfg.llm.provider}")
                if cfg.llm.base_url:
                    keep.append(f"LLM_BASE_URL={cfg.llm.base_url}")
                keep.append(f"LLM_MODEL={cfg.llm.model}")
                if cfg.llm.api_key:
                    keep.append(f"LLM_API_KEY={cfg.llm.api_key}")
                await asyncio.to_thread(env_path.write_text, "\n".join(keep) + "\n", encoding="utf-8")
                persisted = True
            except OSError as exc:
                logger.warning("写入 .env 失败（LLM 配置仅本次运行生效）: %s", exc)
        return {
            "provider": cfg.llm.provider,
            "base_url": cfg.llm.base_url,
            "model": cfg.llm.model,
            "temperature": cfg.llm.temperature,
            "timeout": cfg.llm.timeout,
            "api_key_configured": bool(cfg.llm.api_key),
            "is_configured": cfg.llm.is_configured,
            "persisted": persisted,
        }
    @app.get("/health", tags=["meta"], summary="健康检查")
    def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    # ------------------------------------------------------------------ #
    # collect: forum
    # ------------------------------------------------------------------ #
    @app.post("/api/v1/collect/forum", tags=["collect"], summary="单吧成分采集 + 多维统计 + AI 综述")
    async def collect_forum(req: ForumAnalyzeRequest) -> dict[str, Any]:
        # M-14: 网关/runtime 初始化失败也必须走统一的脱敏 502，而不是裸 500。
        try:
            async with _shared_service() as runtime:
                meta, samples = await runtime.call(
                    "forum_composition",
                    req.forum_name,
                    strategy=req.strategy,
                    pages=req.pages,
                    level_to_out=req.level_to_out,
                    level_to_valid=req.level_to_valid,
                    max_members=(req.max_members or None),
                    follow_forum_pages=req.follow_forum_pages,
                    enrich_profile=req.enrich_profile,
                    refresh=req.refresh,
                    restart=req.restart,
                    max_age_seconds=req.max_age_hours * 3600,
                )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except (UpstreamCollectionError, RuntimeError, TimeoutError, OSError) as exc:
            raise _upstream_failure(exc) from exc
        report = await asyncio.to_thread(analyze_forum_snapshot, meta, samples)
        ai_res = await profiler.analyze_forum(report) if req.with_ai else None
        if ai_res:
            await asyncio.to_thread(
                db.save_ai_analysis, "forum", meta.snapshot_id, ai_res["_meta"]["model"], ai_res
            )
        return {
            "snapshot_id": meta.snapshot_id,
            "report": report.to_dict(),
            "ai_analysis": ai_res,
        }

    # ------------------------------------------------------------------ #
    # collect: user
    # ------------------------------------------------------------------ #
    @app.post("/api/v1/collect/user", tags=["collect"], summary="用户历史（主题帖/回复/关注/社交）+ AI 画像")
    async def collect_user(req: UserAnalyzeRequest) -> dict[str, Any]:
        raw = req.identifier
        ident: str | int = raw
        if raw.isascii() and raw.isdigit():
            if len(raw) > 19 or (raw.isascii() and raw.isdigit() and int(raw) > (1 << 63) - 1):
                raise HTTPException(status_code=400, detail="user_id 超出 64 位整数范围")
            ident = int(raw)
            if ident <= 0:
                raise HTTPException(status_code=400, detail="user_id 必须为正整数")
        try:
            async with _shared_service() as runtime:
                dataset = await runtime.call(
                    "user_dataset",
                    ident,
                    thread_pages=req.thread_pages,
                    post_pages=req.post_pages,
                    follow_forum_pages=req.follow_forum_pages,
                    refresh=req.refresh,
                    restart=req.restart,
                    max_age_seconds=req.max_age_hours * 3600,
                )
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (UpstreamCollectionError, RuntimeError, TimeoutError, OSError) as exc:
            raise _upstream_failure(exc) from exc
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
        return {
            "user_key": dataset.profile.canonical_key,
            "report": report.to_dict(),
            "ai_analysis": ai_res,
        }

    # ------------------------------------------------------------------ #
    # collect: family
    # ------------------------------------------------------------------ #
    @app.post("/api/v1/collect/family", tags=["collect"], summary="家族亲和度 / 距离 / 坐标轴 / 离心度")
    async def collect_family(req: FamilyAnalyzeRequest) -> dict[str, Any]:
        center = req.center_forum.strip()
        if not center:
            raise HTTPException(status_code=400, detail="center_forum 不能为空")
        if not req.forums and not req.discover:
            raise HTTPException(
                status_code=400, detail="至少提供一个成员吧（forums）或启用 discover"
            )
        names: list[str] = []
        for name in [center, *(x.strip() for x in req.forums)]:
            if name and name not in names:
                names.append(name)
        # Reject a body that can never yield two forums before touching the network:
        # a duplicate/blank member list must not burn a full centre-forum crawl first.
        if len(names) < 2 and not req.discover:
            raise HTTPException(
                status_code=400,
                detail=f"去重后只有 {len(names)} 个贴吧，至少需要 2 个（或用 discover 自动发现）",
            )

        # M-14: gateway/runtime init failures must map to the unified 502.
        try:
            async with _shared_service() as runtime:
                sem = asyncio.Semaphore(8)  # concurrent forum fan-out

                async def _collect(name: str, *, need_samples: bool = False):
                    async with sem:
                        meta, samples = await runtime.call(
                            "forum_composition",
                            name,
                            strategy="member_list",
                            pages=req.pages,
                            level_to_out=1,
                            level_to_valid=req.level_valid,
                            max_members=(req.sample_per_forum or None),
                            follow_forum_pages=req.follow_forum_pages,
                            enrich_profile=False,
                            refresh=req.refresh,
                            restart=req.restart,
                            max_age_seconds=req.max_age_hours * 3600,
                            load_samples=need_samples,
                            max_load_samples=req.max_samples_per_forum if need_samples else 0,
                        )
                    return meta.snapshot_id, samples

                try:
                    center_sid, center_samples = await _collect(center, need_samples=bool(req.discover))
                except ValueError as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc
                except (UpstreamCollectionError, RuntimeError, TimeoutError, OSError) as exc:
                    raise _upstream_failure(exc) from exc
                snapshot_ids_by_forum: dict[str, str] = {center: center_sid}
                failed_forums = 0
                skipped: list[str] = []

                if req.discover:
                    # BUG-08: 去重/空名过滤收敛到共享 helper。
                    candidates = discover_related_candidates(center_samples, center, req.level_valid)
                    if req.match:
                        candidates = [n for n in candidates if req.match in n]
                    names += [n for n in candidates if n not in names][: req.discover]
                    center_samples = []  # release RAM immediately after discovery

                others = names[1:]
                if others:
                    collected = await asyncio.gather(
                        *(_collect(n, need_samples=False) for n in others), return_exceptions=True
                    )
                    for name, result in zip(others, collected):
                        if isinstance(result, asyncio.CancelledError):
                            # gather(return_exceptions=True) also catches cancellation;
                            # a disconnect must still unwind the whole fan-out.
                            raise result
                        if isinstance(result, BaseException):
                            logger.warning("family collect failed for %s: %s", name, result)
                            skipped.append(name)
                            failed_forums += 1
                            continue
                        snapshot_ids_by_forum[name] = result[0]
                    if len(snapshot_ids_by_forum) < 2:
                        raise HTTPException(
                            status_code=502,
                            detail=f"可用贴吧不足 2 个（失败 {failed_forums} 个）",
                        )

        except (UpstreamCollectionError, RuntimeError, TimeoutError, OSError) as exc:
            raise _upstream_failure(exc) from exc
        if len(snapshot_ids_by_forum) < 2:
            raise HTTPException(status_code=400, detail="至少需要 2 个贴吧")
        try:
            report = await asyncio.to_thread(
                analyze_affinity_from_snapshots,
                db,
                snapshot_ids_by_forum,
                level_to_valid=req.level_valid,
                weight=req.weight,
                distance_metric=req.distance_metric,
                embedding_method=req.embedding_method,
                cluster_threshold=req.cluster_threshold,
                center_forum=req.manual_center.strip() or None,
                axes=req.axes,
                top_k_components=(req.dims or None),
                min_component_share=req.min_share,
                min_component_count=req.min_count,
                centrifugality_k=req.centrifugality_k,
                exclude_stopwords=req.exclude_stopwords,
                extra_stopwords=req.extra_stopwords,
                max_samples_per_forum=req.max_samples_per_forum,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {**report.to_dict(), "skipped_forums": skipped}

    # ------------------------------------------------------------------ #
    # collect: histories
    # ------------------------------------------------------------------ #
    @app.post(
        "/api/v1/collect/history/member-order",
        tags=["collect"],
        summary="成员加入顺序近似的成分历史",
    )
    async def collect_member_history(req: MemberHistoryRequest) -> dict[str, Any]:
        try:
            async with _shared_service() as runtime:
                dataset = await runtime.call(
                    "member_history",
                    req.forum_name,
                    cohorts=req.cohorts,
                    sample_per_cohort=(req.sample_per_cohort or None),
                    max_pages=req.max_pages,
                    follow_forum_pages=req.follow_forum_pages,
                    refresh=req.refresh,
                    restart=req.restart,
                    max_age_seconds=req.max_age_hours * 3600,
                )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except (UpstreamCollectionError, RuntimeError, TimeoutError, OSError) as exc:
            raise _upstream_failure(exc) from exc
        report = await asyncio.to_thread(
            analyze_history,
            dataset.cohorts,
            forum_name=req.forum_name,
            level_to_valid=req.level_valid,
            note=dataset.note,
        )
        return {
            "truncated": dataset.truncated,
            "total_pages": dataset.total_pages,
            "total_members_listed": dataset.total_members_listed,
            "report": report.to_dict(),
        }

    @app.post(
        "/api/v1/collect/history/activity",
        tags=["collect"],
        summary="按真实发帖时间的成分历史（精确时序）",
    )
    async def collect_activity_history(req: ActivityHistoryRequest) -> dict[str, Any]:
        try:
            periods = build_periods(req.start, req.end, req.segments)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        try:
            async with _shared_service() as runtime:
                dataset = await runtime.call(
                    "activity_history",
                    req.forum_name,
                    periods,
                    max_pages=req.max_pages,
                    max_threads=req.max_threads,
                    with_comments=req.with_comments,
                    comment_limit=req.comment_limit,
                    max_reply_pages=req.max_reply_pages,
                    max_users_per_period=req.sample_per_period,
                    follow_forum_pages=req.follow_forum_pages,
                    activity_window_hours=req.activity_window_hours,
                    refresh=req.refresh,
                    restart=req.restart,
                    max_age_seconds=req.max_age_hours * 3600,
                )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except (UpstreamCollectionError, RuntimeError, TimeoutError, OSError) as exc:
            raise _upstream_failure(exc) from exc
        report = await asyncio.to_thread(
            analyze_history,
            dataset.cohorts,
            forum_name=req.forum_name,
            level_to_valid=req.level_valid,
            note=dataset.note,
        )
        return {
            "periods": [
                {"label": p.label, "start_ts": p.start_ts, "end_ts": p.end_ts}
                for p in dataset.periods
            ],
            "truncated": dataset.truncated,
            "threads_scanned": dataset.threads_scanned,
            "posts_scanned": dataset.posts_scanned,
            "report": report.to_dict(),
        }

    # ------------------------------------------------------------------ #
    # snapshots
    # ------------------------------------------------------------------ #
    @app.get("/api/v1/snapshots", tags=["snapshots"], summary="快照列表（分页）")
    def list_snapshots(
        limit: int = Query(50, ge=1, le=500),
        offset: int = Query(0, ge=0, le=MAX_SQLITE_INT),
    ) -> list[dict[str, Any]]:
        return [s.to_dict() for s in db.list_snapshots(limit=limit, offset=offset)]

    def _load(snapshot_id: str):
        try:
            return db.load_forum_snapshot(snapshot_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"快照不存在: {snapshot_id}") from exc

    @app.get("/api/v1/snapshots/{snapshot_id}", tags=["snapshots"], summary="快照重新分析")
    async def snapshot_report(snapshot_id: str, with_ai: bool = False) -> dict[str, Any]:
        meta, samples = await asyncio.to_thread(_load, snapshot_id)
        report = await asyncio.to_thread(analyze_forum_snapshot, meta, samples)
        ai_res = None
        if with_ai:
            ai_res = await asyncio.to_thread(db.load_ai_analysis, "forum", snapshot_id)
        return {"snapshot_id": snapshot_id, "report": report.to_dict(), "ai_analysis": ai_res}

    @app.get("/api/v1/snapshots/{snapshot_id}/ai", tags=["snapshots"], summary="读取已保存的 AI 分析")
    def snapshot_ai(snapshot_id: str) -> dict[str, Any]:
        analysis = db.load_ai_analysis("forum", snapshot_id)
        if analysis is None:
            raise HTTPException(status_code=404, detail="该快照没有 AI 分析")
        return analysis

    @app.post("/api/v1/snapshots/{snapshot_id}/drilldown", tags=["snapshots"], summary="按关联吧交叉下钻")
    def drilldown(snapshot_id: str, req: DrilldownRequest) -> dict[str, Any]:
        meta, samples = _load(snapshot_id)
        new_meta, matched = ForumCollector.build_drilldown_snapshot(
            meta, samples, req.sub_forum_name, level_to_valid=req.level_valid
        )
        if req.save:
            db.save_forum_snapshot(new_meta, matched)
        report = analyze_forum_snapshot(new_meta, matched)
        return {
            "snapshot_id": new_meta.snapshot_id,
            "saved": req.save,
            "report": report.to_dict(),
        }

    @app.get("/api/v1/snapshots/{a}/compare/{b}", tags=["snapshots"], summary="两个快照的成分差异检验")
    def compare(a: str, b: str) -> dict[str, Any]:
        meta_a, samples_a = _load(a)
        meta_b, samples_b = _load(b)
        rep_a = analyze_forum_snapshot(meta_a, samples_a)
        rep_b = analyze_forum_snapshot(meta_b, samples_b)
        return compare_forum_snapshots(rep_a, rep_b).to_dict()


    @app.get(
        "/api/v1/compare/forums",
        tags=["snapshots"],
        summary="按吧名对比（自动取最新快照，过期则重新采集）",
    )
    async def compare_forums(
        forum_a: str = Query(..., min_length=1, description="吧 A"),
        forum_b: str = Query(..., min_length=1, description="吧 B"),
        max_age_days: int = Query(15, ge=0, le=3650, description="快照超过该天数视为过期并重采，0=总是重采"),
        level_to_out: int = Query(4, ge=1, le=18),
        level_to_valid: int = Query(4, ge=1, le=18),
        pages: int = Query(500, ge=1, le=500),
    ) -> dict[str, Any]:
        """Compare two forums by name; refresh a stale snapshot automatically."""
        import datetime as _dt

        async def ensure(forum_name: str) -> str:
            meta = await asyncio.to_thread(db.latest_snapshot_for_forum, forum_name)
            stale = True
            if meta is not None:
                try:
                    created = _dt.datetime.fromisoformat(str(meta["created_at"]).replace("Z", "+00:00"))
                    if created.tzinfo is None:
                        created = created.replace(tzinfo=_dt.timezone.utc)
                    age_days = (_dt.datetime.now(_dt.timezone.utc) - created).total_seconds() / 86400.0
                    stale = age_days > max_age_days
                except (TypeError, ValueError):
                    stale = True
            if not stale:
                return str(meta["snapshot_id"])
            # 过期或从未采集：重新采集一次
            async with _shared_service() as runtime:
                new_meta, _samples = await runtime.call(
                    "forum_composition",
                    forum_name,
                    strategy="active_threads",
                    pages=pages,
                    level_to_out=level_to_out,
                    level_to_valid=level_to_valid,
                    max_members=None,
                    refresh=False,
                    restart=False,
                    max_age_seconds=max_age_days * 86400,
                )
            return new_meta.snapshot_id

        try:
            sid_a = await ensure(forum_a)
            sid_b = await ensure(forum_b)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except (UpstreamCollectionError, RuntimeError, TimeoutError, OSError) as exc:
            raise _upstream_failure(exc) from exc
        return compare(sid_a, sid_b)
    @app.get("/api/v1/snapshots/{snapshot_id}/export", tags=["snapshots"], summary="导出报告/边表/网络")
    async def export_snapshot(
        snapshot_id: str,
        format: Literal["json", "csv", "gexf"] = Query("json"),
    ) -> Response:
        # The CSV branch streams the edge table straight from the database; only the
        # report-backed formats need the (whole-snapshot) re-analysis.
        if format != "csv":
            meta, samples = await asyncio.to_thread(_load, snapshot_id)
            report = await asyncio.to_thread(analyze_forum_snapshot, meta, samples)
        safe = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in snapshot_id)
        safe = safe.replace("..", "_").strip("._") or "snapshot"
        # Content-Disposition 只展示截断后的名字：超长 snapshot_id 拼出的
        # 临时文件名会超过 Linux NAME_MAX（255 字节）直接 500。
        safe = safe[:80]
        ascii_name = "".join(
            ch if (ch.isascii() and (ch.isalnum() or ch in "-_.")) else "_" for ch in safe
        ) or "snapshot"

        def _disp(ext: str) -> str:
            return (
                f'attachment; filename="{ascii_name}{ext}"; '
                f"filename*=UTF-8''{quote(safe + ext)}"
            )

        with tempfile.TemporaryDirectory(prefix="tieba_export_") as tmp:
            tmpdir = Path(tmp)
            if format == "csv":
                try:
                    path = await asyncio.to_thread(
                        db.export_snapshot_csv,
                        snapshot_id,
                        tmpdir / "edges.csv",
                        base_dir=tmpdir,
                    )
                except KeyError as exc:
                    raise HTTPException(
                        status_code=404, detail=f"快照不存在: {snapshot_id}"
                    ) from exc
                # Read bytes, not text: the UTF-8 BOM is intentional (Excel 中文).
                content = await asyncio.to_thread(path.read_bytes)
                return Response(
                    content,
                    media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": _disp("_edges.csv")},
                )
            if format == "gexf":
                path = await asyncio.to_thread(
                    export_cooccurrence_gexf, report, tmpdir / "network.gexf"
                )
                content = await asyncio.to_thread(path.read_bytes)
                return Response(
                    content,
                    media_type="application/gexf+xml",
                    headers={"Content-Disposition": _disp(".gexf")},
                )
            # json.dumps 对大报告是纯 CPU 同步操作，移出事件循环避免阻塞并发请求。
            payload = await asyncio.to_thread(
                json.dumps, report.to_dict(), ensure_ascii=False, indent=2, allow_nan=False
            )
            return Response(
                payload.encode("utf-8"),
                media_type="application/json",
                headers={"Content-Disposition": _disp("_stats.json")},
            )

    # ------------------------------------------------------------------ #
    # archive: read
    # ------------------------------------------------------------------ #
    @app.get("/api/v1/archive/stats", tags=["archive"], summary="归档总量统计")
    def archive_stats() -> dict[str, Any]:
        return db.archive_stats()

    @app.get("/api/v1/archive/forums", tags=["archive"], summary="检索贴吧档案")
    def archive_forums(
        keyword: str = "",
        limit: int = Query(50, ge=1, le=500),
        offset: int = Query(0, ge=0, le=MAX_SQLITE_INT),
    ) -> dict[str, Any]:
        return {
            "total": db.count_forums(keyword),
            "items": db.search_forums(keyword, limit=limit, offset=offset),
        }

    @app.get("/api/v1/archive/users", tags=["archive"], summary="检索用户档案")
    def archive_users(
        keyword: str = "",
        ip: str = "",
        min_post: int = Query(0, ge=0, le=MAX_SQLITE_INT),
        order: Literal["fetched_at", "post_num", "fan_num", "age", "name"] = Query("fetched_at"),
        gender: Literal["", "male", "female", "unknown", "m", "f"] = Query(""),
        limit: int = Query(50, ge=1, le=500),
        offset: int = Query(0, ge=0, le=MAX_SQLITE_INT),
    ) -> dict[str, Any]:
        total = db.count_users(keyword, gender, ip, min_post)
        items = db.search_users(
            keyword, gender=gender, ip=ip, min_post=min_post, order=order, limit=limit, offset=offset
        )
        return {"total": total, "items": items}

    @app.get(
        "/api/v1/archive/users/{user_key:path}/prompt",
        tags=["archive"],
        summary="导出用户画像提示词（未配置 LLM 时供外部 AI 使用）",
    )
    async def archive_user_prompt(
        user_key: str,
        max_samples: int = Query(60, ge=0, le=500, description="主题帖/回复各侧抽样上限"),
    ) -> Response:
        try:
            dataset = await asyncio.to_thread(db.load_user_dataset, user_key)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"User not found: {user_key}") from exc
        report = await asyncio.to_thread(analyze_user_dataset, dataset)
        markdown = profiler.build_user_prompt_markdown(
            dataset, report, max_sample_texts=max_samples
        )
        return Response(
            markdown.encode("utf-8"),
            media_type="text/markdown; charset=utf-8",
            headers={
                "Content-Disposition": (
                    f'attachment; filename="user-prompt.md"; '
                    f"filename*=UTF-8''{quote(user_key + '.md')}"
                )
            },
        )

    @app.get(
        "/api/v1/archive/users/{user_key:path}/activity",
        tags=["archive"],
        summary="用户发言时间线（主题帖 + 回复 + 楼中楼，分页）",
    )
    def archive_user_activity(
        user_key: str,
        kind: Literal["all", "thread", "reply", "comment"] = Query("all"),
        forum: str = Query("", description="按吧筛选，留空=全部"),
        keyword: str = Query("", description="关键词搜索（标题或正文）"),
        limit: int = Query(20, ge=1, le=500),
        offset: int = Query(0, ge=0, le=MAX_SQLITE_INT),
    ) -> dict[str, Any]:
        try:
            return db.list_user_activity(
                user_key, kind=kind, forum=forum, keyword=keyword,
                limit=limit, offset=offset,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"User not found: {user_key}") from exc
    @app.get("/api/v1/archive/users/{user_key:path}", tags=["archive"], summary="用户档案详情")
    def archive_user(user_key: str) -> dict[str, Any]:
        detail = db.get_user_detail(user_key)
        if detail is None:
            raise HTTPException(status_code=404, detail=f"User not found: {user_key}")
        return detail


    @app.get("/api/v1/archive/snapshots", tags=["archive"], summary="检索快照")
    def archive_snapshots(
        forum: str = "",
        strategy: str = "",
        limit: int = Query(50, ge=1, le=500),
        offset: int = Query(0, ge=0, le=MAX_SQLITE_INT),
    ) -> dict[str, Any]:
        return {
            "total": db.count_snapshots(forum=forum, strategy=strategy),
            "items": db.search_snapshots(forum=forum, strategy=strategy, limit=limit, offset=offset),
        }

    @app.get("/api/v1/archive/snapshots/{snapshot_id}", tags=["archive"], summary="快照档案详情")
    def archive_snapshot(snapshot_id: str) -> dict[str, Any]:
        detail = db.get_snapshot_detail(snapshot_id)
        if detail is None:
            raise HTTPException(status_code=404, detail=f"Snapshot not found: {snapshot_id}")
        return detail

    @app.get("/api/v1/archive/events", tags=["archive"], summary="检索原始活动事件")
    def archive_events(
        forum: str = "",
        user_key: str = "",
        start_ts: int = Query(0, ge=0, le=MAX_SQLITE_INT),
        end_ts: int = Query(0, ge=0, le=MAX_SQLITE_INT),
        limit: int = Query(200, ge=1, le=2000),
        offset: int = Query(0, ge=0, le=MAX_SQLITE_INT),
    ) -> dict[str, Any]:
        if start_ts and end_ts and end_ts < start_ts:
            raise HTTPException(status_code=400, detail="end_ts 不能早于 start_ts")
        return {
            "total": db.count_activity_events(
                forum=forum, user_key=user_key, start_ts=start_ts, end_ts=end_ts
            ),
            "items": db.query_activity_events(
                forum=forum,
                user_key=user_key,
                start_ts=start_ts,
                end_ts=end_ts,
                limit=limit,
                offset=offset,
            ),
        }

    @app.get("/api/v1/archive/search", tags=["archive"], summary="全文检索用户/主题帖/回复")
    def archive_search(
        kind: Literal["users", "threads", "posts"] = "posts",
        q: str = "",
        limit: int = Query(50, ge=1, le=500),
        offset: int = Query(0, ge=0, le=MAX_SQLITE_INT),
    ) -> dict[str, Any]:
        return {
            "kind": kind,
            "total": db.count_content(kind, q),
            "items": db.search_content(kind, q, limit=limit, offset=offset),
        }

    # ------------------------------------------------------------------ #
    # maintenance
    # ------------------------------------------------------------------ #
    @app.get("/api/v1/maintenance/runs", tags=["maintenance"], summary="未完成采集断点")
    def list_runs(
        kind: str = "",
        limit: int = Query(100, ge=1, le=500),
        include_done: bool = Query(False, description="包含已完成记录（默认只看未完成断点）"),
    ) -> dict[str, Any]:
        return {"items": db.list_runs(kind, limit=limit, include_done=include_done)}

    @app.get("/api/v1/maintenance/runs/{run_key:path}", tags=["maintenance"], summary="单个断点详情")
    def get_run(run_key: str) -> dict[str, Any]:
        run = db.get_run(run_key)
        if run is None:
            raise HTTPException(status_code=404, detail=f"断点不存在: {run_key}")
        run["partial_samples"] = db.count_partial_samples(run_key)
        return run

    @app.delete("/api/v1/maintenance/runs/{run_key:path}", tags=["maintenance"], summary="清除断点")
    def clear_run(run_key: str) -> dict[str, Any]:
        if db.get_run(run_key) is None:
            raise HTTPException(status_code=404, detail=f"断点不存在: {run_key}")
        db.clear_run(run_key)
        return {"deleted": run_key}

    @app.get("/api/v1/maintenance/cache", tags=["maintenance"], summary="查看采集缓存")
    def list_cache(kind: str = "", limit: int = Query(100, ge=1, le=1000)) -> dict[str, Any]:
        return {"items": db.list_cache_entries(kind=kind, limit=limit)}

    @app.delete("/api/v1/maintenance/cache", tags=["maintenance"], summary="清空采集缓存")
    def clear_cache(kind: str = "") -> dict[str, Any]:
        return {"cleared": db.clear_cache(kind)}

    @app.delete("/api/v1/maintenance/cache/{cache_key:path}", tags=["maintenance"], summary="删除单条缓存")
    def delete_cache(cache_key: str) -> dict[str, Any]:
        if not db.delete_cache_entry(cache_key):
            raise HTTPException(status_code=404, detail=f"缓存不存在: {cache_key}")
        return {"deleted": cache_key}

    @app.post("/api/v1/maintenance/fts/rebuild", tags=["maintenance"], summary="重建全文索引")
    def rebuild_fts() -> dict[str, Any]:
        if not getattr(db, "_fts_enabled", False):
            raise HTTPException(
                status_code=409, detail="当前 SQLite 不支持 FTS5/trigram，已降级为 LIKE 检索"
            )
        try:
            db.rebuild_fts()
        except sqlite3.OperationalError as exc:
            # 次要项3: 响应不携带原始异常细节，仅记入日志。
            logger.warning("rebuild_fts failed: %s", exc)
            raise HTTPException(status_code=503, detail="数据库忙，请稍后重试") from exc
        return {"rebuilt": True}

    @app.post("/api/v1/maintenance/sql", tags=["maintenance"], summary="执行只读 SQL")
    def run_sql(req: SqlRequest) -> dict[str, Any]:
        try:
            rows = db.run_readonly_query(req.sql, limit=req.limit)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        safe_rows: list[dict[str, Any]] = []
        for row in rows:
            clean: dict[str, Any] = {}
            for key, value in row.items():
                if isinstance(value, (bytes, bytearray, memoryview)):
                    clean[key] = bytes(value).hex()
                elif isinstance(value, float) and not math.isfinite(value):
                    clean[key] = None
                else:
                    clean[key] = value
            safe_rows.append(clean)
        return {"rows": safe_rows, "count": len(safe_rows)}

    @app.delete("/api/v1/maintenance/users/{user_key:path}", tags=["maintenance"], summary="删除用户档案")
    def delete_user(user_key: str) -> dict[str, Any]:
        if not db.delete_user(user_key):
            raise HTTPException(status_code=404, detail=f"用户不存在: {user_key}")
        return {"deleted": user_key}

    @app.delete("/api/v1/maintenance/forums/{forum_name:path}", tags=["maintenance"], summary="删除贴吧归档")
    def delete_forum(forum_name: str) -> dict[str, Any]:
        counts = db.delete_forum(forum_name)
        if not counts or sum(int(v) for v in counts.values()) == 0:
            raise HTTPException(status_code=404, detail=f"贴吧归档不存在: {forum_name}")
        return {"deleted": forum_name, "counts": counts}

    @app.post("/api/v1/maintenance/vacuum", tags=["maintenance"], summary="压缩数据库")
    def vacuum() -> dict[str, Any]:
        try:
            db.vacuum()
        except sqlite3.OperationalError as exc:
            logger.warning("vacuum failed: %s", exc)
            raise HTTPException(status_code=503, detail="数据库忙，请稍后重试") from exc
        return {"vacuumed": True, "at": int(time.time())}

    # ------------------------------------------------------------------ #
    # Backwards-compatible aliases for the pre-2.1 endpoint names
    # ------------------------------------------------------------------ #
    @app.post(
        "/api/v1/forums/analyze",
        tags=["collect"],
        summary="（兼容别名）单吧成分采集",
        deprecated=True,
        include_in_schema=False,
    )
    async def legacy_forum(req: ForumAnalyzeRequest) -> dict[str, Any]:
        result = await collect_forum(req)
        return {"report": result["report"], "ai_analysis": result["ai_analysis"]}

    @app.post(
        "/api/v1/users/analyze",
        tags=["collect"],
        summary="（兼容别名）用户画像",
        deprecated=True,
        include_in_schema=False,
    )
    async def legacy_user(req: UserAnalyzeRequest) -> dict[str, Any]:
        result = await collect_user(req)
        return {"report": result["report"], "ai_analysis": result["ai_analysis"]}

    @app.get(
        "/api/v1/compare/{a}/{b}",
        tags=["snapshots"],
        summary="（兼容别名）快照对比",
        deprecated=True,
        include_in_schema=False,
    )
    def legacy_compare(a: str, b: str) -> dict[str, Any]:
        return compare(a, b)

    if cfg.api_token:
        _build_openapi = app.openapi

        def _openapi_with_security() -> dict[str, Any]:
            if app.openapi_schema:
                return app.openapi_schema
            schema = _build_openapi()
            components = schema.setdefault("components", {})
            components.setdefault("securitySchemes", {})["bearerAuth"] = {
                "type": "http",
                "scheme": "bearer",
            }
            for path, operations in schema.get("paths", {}).items():
                if path in {"/", "/health"}:
                    continue
                for operation in operations.values():
                    if isinstance(operation, dict):
                        operation.setdefault("security", [{"bearerAuth": []}])
            app.openapi_schema = schema
            return schema

        app.openapi = _openapi_with_security  # type: ignore[method-assign]

    return app
