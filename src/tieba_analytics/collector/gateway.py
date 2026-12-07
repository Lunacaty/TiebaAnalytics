"""Async gateway wrapping lumina37/aiotieba with rate limiting, retries, and DI support."""

from __future__ import annotations

import asyncio
import json
import logging
import random
import socket
import ssl
import time
from typing import Any, Callable, Coroutine, TypeVar

from ..config import TiebaConfig

logger = logging.getLogger(__name__)

#: Answers that will not change on retry (missing forum/user, no permission).
_PERMANENT_ERROR_HINTS = ("不存在", "已被封", "无权", "not exist", "banned")

#: Auth/login errors that will not change on retry with the same credentials,
#: but are NOT permanent user/forum errors (callers may still fall back to
#: unauthenticated endpoints such as get_follow_forums_pc).
_NO_RETRY_ERROR_HINTS = ("未登录", "登录失败")

#: 允许以软错误对象返回（不重试）的上游提示。网关放行与 user_collector 的
#: 隐私判定必须共用同一份——两处不一致会把「无权/不存在」误记成公开 0 关注。
SOFT_ERROR_HINTS = (
    "privacy", "hidden", "隐藏", "隐私",
    "不存在", "权限", "无权", "not exist",
)


class UpstreamCollectionError(RuntimeError):
    """Upstream (aiotieba/aiohttp/HTTP) failure surfaced to API/CLI as a 502."""


class _PermanentUpstreamError(UpstreamCollectionError):
    """Upstream answered with a terminal business error; retrying is pointless."""


class _NoRetryUpstreamError(UpstreamCollectionError):
    """Upstream error that should fail fast without retries, but still allow endpoint fallback."""


T = TypeVar("T")


def _build_permissive_ssl_context() -> ssl.SSLContext:
    """Create a real SSLContext for aiohttp proxy CONNECT + TLS handshakes.

    Passing ``ssl=False`` to aiohttp fails with ``ClientConnectorError`` after
    an HTTP proxy CONNECT tunnel is established; a concrete ``SSLContext`` with
    verification disabled works reliably both direct and through proxies.
    """
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


class _SessionNetCore:
    """Per-client replacement for ``aiotieba.core.net.NetCore`` using ``aiohttp.ClientSession``.

    Installed only on the ``aiotieba.Client`` instance owned by a ``TiebaGateway``
    (never monkeypatching ``NetCore`` globally):
    - Uses ``family=socket.AF_UNSPEC`` instead of aiotieba's hardcoded ``AF_INET``,
      preventing hangs under TUN + fake-IP proxies (e.g. Clash) on ``tiebac.baidu.com``.
    - Routes requests through ``aiohttp.ClientSession`` with an explicit ``SSLContext``
      and ``trust_env=False`` so both direct networks and explicit HTTP proxies work.
    - Enables ``allow_redirects=True`` so benign 302 redirects on ``tieba.baidu.com``
      (such as ``/f/like/furank``) succeed instead of raising ``HTTPStatusError(302)``.
    """

    def __init__(self, base_net_core: Any, *, total_timeout: float = 30.0) -> None:
        self._base = base_net_core
        self.connector = base_net_core.connector
        self.proxy = base_net_core.proxy
        self.timeout = base_net_core.timeout
        self._total_timeout = max(float(total_timeout), 10.0)
        self._session: Any = None
        self._lock = asyncio.Lock()

    def _ensure_session(self) -> Any:
        import aiohttp

        if self._session is None or self._session.closed:
            connector = aiohttp.TCPConnector(
                ssl=_build_permissive_ssl_context(),
                family=socket.AF_UNSPEC,
                limit=0,
                keepalive_timeout=getattr(self.timeout, "http_keepalive", 30.0),
                ttl_dns_cache=getattr(self.timeout, "dns_ttl", 600),
                enable_cleanup_closed=True,
            )
            self._session = aiohttp.ClientSession(
                connector=connector,
                cookie_jar=aiohttp.DummyCookieJar(),
                trust_env=False,
            )
        return self._session

    @staticmethod
    def _sanitize_headers(request: Any) -> dict[str, str]:
        req_host = (getattr(request.url, "host", None) or "").lower()
        req_host_port = f"{req_host}:{request.url.port}" if getattr(request.url, "port", None) else req_host
        headers: dict[str, str] = {}
        for key, value in request.headers.items():
            lower = key.lower()
            # aiohttp recalculates Content-Length from `data`; forwarding a stale
            # value can conflict with MultipartWriter or redirects.
            if lower == "content-length":
                continue
            # Drop default Host header matching the target URL so cross-host 302
            # redirects compute the new Host automatically.
            if lower == "host" and value.lower() in (req_host, req_host_port):
                continue
            headers[key] = value
        return headers

    async def req2res(self, request: Any, read_until_eof: bool = True) -> Any:
        import aiohttp

        del read_until_eof  # ClientSession manages response framing automatically.
        session = self._ensure_session()
        proxy_url = getattr(request, "proxy", None) or getattr(self.proxy, "url", None)
        proxy = str(proxy_url) if proxy_url is not None else None
        proxy_auth = getattr(request, "proxy_auth", None) or getattr(self.proxy, "auth", None)
        headers = self._sanitize_headers(request)
        body = request.body
        data = body if body else None
        client_timeout = aiohttp.ClientTimeout(
            total=self._total_timeout,
            sock_connect=min(self._total_timeout, 15.0),
            sock_read=self._total_timeout,
        )
        # aiohttp.ClientSession.request() 是协程安全的；移除全局串行锁以释放
        # 真正的多协程并发吞吐（此前串行化导致并发度被锁死为 1）。
        return await session.request(
            request.method,
            request.url,
            headers=headers,
            data=data,
            proxy=proxy,
            proxy_auth=proxy_auth,
            allow_redirects=True,
            timeout=client_timeout,
        )

    async def send(self, request: Any, headers_checker: Any = None) -> bytes:
        if headers_checker is None:
            from aiotieba.core.net import check_status_code

            headers_checker = check_status_code

        response = await self.req2res(request, True)
        try:
            headers_checker(response)
            return await response.read()
        finally:
            response.release()

    async def aclose(self) -> None:
        session = self._session
        self._session = None
        if session is not None and not session.closed:
            await session.close()


class AsyncRateLimiter:
    """Simple token-bucket rate limiter for polite Tieba API crawling."""

    def __init__(self, rate_per_sec: float) -> None:
        # <=0 表示不限速：interval=0 时 acquire 直接返回，不做任何 sleep。
        rate = float(rate_per_sec)
        self.unlimited = rate <= 0
        self.rate = rate if rate > 0 else 0.0
        self.interval = 0.0 if self.unlimited else 1.0 / self.rate
        self._lock = asyncio.Lock()
        self._next_slot = 0.0

    async def acquire(self) -> None:
        if self.unlimited:
            return
        async with self._lock:
            now = time.monotonic()
            wait = self._next_slot - now
            if wait > 0:
                await asyncio.sleep(wait)
                self._next_slot = time.monotonic() + self.interval
            else:
                self._next_slot = now + self.interval


class TiebaGateway:
    """Managed async wrapper around aiotieba.Client.

    Supports injecting a mock/custom client for unit testing while defaulting
    to `aiotieba.Client` in production.
    """

    def __init__(
        self,
        config: TiebaConfig | None = None,
        client_factory: Callable[[], Any] | None = None,
    ) -> None:
        self.config = config or TiebaConfig()
        self._client_factory = client_factory
        self._client: Any = None
        self._session_net_core: _SessionNetCore | None = None
        self._panel_session: Any = None
        self._panel_inflight: dict[str, asyncio.Future[dict[str, list[str]]]] = {}
        # max_concurrency <= 0 表示不限制并发：用一个足够大的上限代替信号量，
        # 避免为「无限」单独写一条代码路径。
        concurrency = int(self.config.max_concurrency)
        self._semaphore = asyncio.Semaphore(concurrency if concurrency > 0 else 10000)
        self._limiter = AsyncRateLimiter(self.config.rate_limit_per_sec)
        panel_concurrency = int(getattr(self.config, "panel_max_concurrency", 6))
        self._panel_semaphore = asyncio.Semaphore(
            panel_concurrency if panel_concurrency > 0 else 10000
        )
        self._panel_limiter = AsyncRateLimiter(
            float(getattr(self.config, "panel_rate_limit_per_sec", 6.0))
        )

    async def __aenter__(self) -> "TiebaGateway":
        is_real_client = self._client_factory is None
        if not is_real_client:
            self._client = self._client_factory()
        else:
            import aiotieba  # Lazy import so offline/mocked tests run without aiotieba

            timeout_sec = max(float(self.config.request_timeout), 10.0)
            kwargs: dict[str, Any] = {
                "timeout": aiotieba.TimeoutConfig(
                    http_connect=min(timeout_sec, 15.0),
                    http_read=timeout_sec,
                ),
            }
            if self.config.bduss:
                kwargs["BDUSS"] = self.config.bduss
            if self.config.stoken:
                kwargs["STOKEN"] = self.config.stoken
            if self.config.proxy:
                kwargs["proxy"] = aiotieba.ProxyConfig(self.config.proxy)
            self._client = aiotieba.Client(**kwargs)

        if hasattr(self._client, "__aenter__"):
            try:
                await self._client.__aenter__()
            except BaseException:
                self._client = None
                raise

        if is_real_client:
            http_core = getattr(self._client, "_http_core", None)
            base_net_core = getattr(http_core, "net_core", None)
            if http_core is not None and base_net_core is not None:
                session_net_core = _SessionNetCore(
                    base_net_core,
                    total_timeout=max(float(self.config.request_timeout), 15.0),
                )
                http_core.net_core = session_net_core
                self._session_net_core = session_net_core

        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        client = self._client
        session_net_core = self._session_net_core
        panel_session = self._panel_session
        self._client = None
        self._session_net_core = None
        self._panel_session = None
        try:
            if panel_session is not None and not panel_session.closed:
                await panel_session.close()
        finally:
            try:
                if session_net_core is not None:
                    await session_net_core.aclose()
            finally:
                if client is not None:
                    try:
                        if hasattr(client, "__aexit__"):
                            await client.__aexit__(exc_type, exc, tb)
                        elif hasattr(client, "close"):
                            await client.close()
                    except BaseException:
                        logger.warning("failed to close aiotieba client", exc_info=True)
                        raise

    @property
    def client(self) -> Any:
        if self._client is None:
            raise RuntimeError("TiebaGateway must be used inside an `async with` block.")
        return self._client


    def _ensure_panel_session(self) -> Any:
        import aiohttp

        if self._panel_session is None or self._panel_session.closed:
            panel_conc = int(getattr(self.config, "panel_max_concurrency", 6))
            conn = aiohttp.TCPConnector(
                ssl=_build_permissive_ssl_context(),
                family=socket.AF_UNSPEC,
                limit=max(16, panel_conc * 2) if panel_conc > 0 else 0,
                keepalive_timeout=30.0,
                ttl_dns_cache=600,
                enable_cleanup_closed=True,
            )
            self._panel_session = aiohttp.ClientSession(
                connector=conn,
                cookie_jar=aiohttp.DummyCookieJar(),
                trust_env=False,
            )
        return self._panel_session

    async def fetch_honor_grade(self, user_name: str) -> dict[str, list[str]]:
        """抓 /home/get/panel 的 honor.grade —— 隐藏关注用户也能看到的高等级关注吧。

        该接口必须用**用户名**（un=），传数字 uid 会返回 no=1130025。
        复用了持久化 HTTP keep-alive 连接池、独立限流器与并发去重，
        避免每用户新建 TCPConnector/TLS 握手带来的延迟与连接开销。
        返回 {等级: [吧名...]}，失败返回空 dict。
        """
        clean_name = str(user_name or "").strip()
        if not clean_name:
            return {}
        # 并发去重：圈子查询中多个吧同时命中同一隐藏用户时只发一次请求。
        existing_fut = self._panel_inflight.get(clean_name)
        if existing_fut is not None:
            result = await asyncio.shield(existing_fut)
            return {k: list(v) for k, v in result.items()}

        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, list[str]]] = loop.create_future()
        self._panel_inflight[clean_name] = fut
        try:
            result = await self._fetch_honor_grade_once(clean_name)
            if not fut.done():
                fut.set_result(result)
            return {k: list(v) for k, v in result.items()}
        except BaseException as exc:
            if not fut.done():
                fut.set_result({})
            if isinstance(exc, asyncio.CancelledError):
                raise
            return {}
        finally:
            if self._panel_inflight.get(clean_name) is fut:
                self._panel_inflight.pop(clean_name, None)

    async def _fetch_honor_grade_once(self, clean_name: str) -> dict[str, list[str]]:
        import aiohttp

        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
            ),
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Accept-Encoding": "gzip, deflate",
            "Connection": "keep-alive",
            "X-Requested-With": "XMLHttpRequest",
            "Referer": f"https://tieba.baidu.com/home/main?un={clean_name}",
        }
        cookie = f"BDUSS={self.config.bduss}" if self.config.bduss else ""
        if cookie:
            headers["Cookie"] = cookie
        proxy = None if self.config.proxy_bypass else self.config.proxy
        session = self._ensure_panel_session()
        timeout = aiohttp.ClientTimeout(total=self.config.request_timeout)

        payload: Any = None
        for attempt in range(2):
            async with self._panel_semaphore:
                await self._panel_limiter.acquire()
                try:
                    async with session.get(
                        "https://tieba.baidu.com/home/get/panel",
                        params={"un": clean_name},
                        headers=headers,
                        proxy=proxy,
                        timeout=timeout,
                    ) as resp:
                        if resp.status == 429 or resp.status >= 500:
                            if attempt == 0:
                                await asyncio.sleep(random.uniform(0.8, 1.5))
                                continue
                            return {}
                        if resp.status != 200:
                            return {}
                        payload = await resp.json(content_type=None)
                        break
                except Exception as exc:  # noqa: BLE001
                    logger.debug("honor grade failed for %r (attempt %d): %s", clean_name, attempt + 1, exc)
                    if attempt == 0:
                        await asyncio.sleep(random.uniform(0.3, 0.7))
                        continue
                    return {}
        if not isinstance(payload, dict):
            return {}
        grade = ((payload.get("data") or {}).get("honor") or {}).get("grade")
        out: dict[str, list[str]] = {}
        if isinstance(grade, dict):
            for level, block in grade.items():
                names = (block or {}).get("forum_list") if isinstance(block, dict) else None
                if names:
                    out[str(level)] = [str(n) for n in names if str(n).strip()]
        return out
    async def call(
        self,
        fn: Callable[..., Coroutine[Any, Any, T]],
        *args: Any,
        allow_soft_errors: bool = False,
        **kwargs: Any,
    ) -> T:
        """Execute an aiotieba client method with concurrency cap, rate limit, and retry."""
        attempts = 1 + max(0, int(self.config.max_retries))
        last_exc: Exception | None = None
        for attempt in range(1, attempts + 1):
            async with self._semaphore:
                # Acquire the rate-limit token only once a concurrency slot is held,
                # so queued coroutines do not pre-consume tokens and burst later.
                await self._limiter.acquire()
                try:
                    res = await asyncio.wait_for(
                        fn(*args, **kwargs), timeout=self.config.request_timeout
                    )
                    err = getattr(res, "err", None)
                    if err is not None:
                        # aiotieba's PcFollowForums.from_json reads data["like"]
                        # unconditionally; Tieba omits "like" when priv_sets.like == 3
                        # (user hid their followed forums), producing KeyError('like').
                        if allow_soft_errors and isinstance(err, KeyError) and err.args == ("like",):
                            return res
                        # Only explicitly opted-in privacy/follow lookups may
                        # receive a soft error object; all other callers must
                        # treat it as an upstream failure (never an empty page).
                        err_text = str(err).lower()
                        if allow_soft_errors and any(k in err_text for k in SOFT_ERROR_HINTS):
                            return res
                        if any(k in err_text for k in _PERMANENT_ERROR_HINTS):
                            # Retrying a "forum does not exist" style answer only
                            # burns the retry budget and delays the real failure.
                            raise _PermanentUpstreamError(
                                f"上游接口返回永久错误: {err}"
                            )
                        if any(k in err_text for k in _NO_RETRY_ERROR_HINTS):
                            raise _NoRetryUpstreamError(f"上游接口返回未登录错误: {err}")
                        if isinstance(err, BaseException):
                            raise UpstreamCollectionError(f"上游接口返回错误: {err}") from err
                        raise UpstreamCollectionError(f"上游接口返回错误对象: {err!r}")
                    return res
                except (_PermanentUpstreamError, _NoRetryUpstreamError, asyncio.CancelledError):
                    raise
                except json.JSONDecodeError as exc:
                    # aiotieba surfaces a truncated / non-JSON upstream body
                    # (rate-limit page, gateway 502, cut connection) as
                    # JSONDecodeError. It subclasses ValueError, so without this
                    # branch it fell into the local-bug clause below, skipped
                    # every retry, and the resulting ValueError then marked the
                    # checkpoint as a permanent failure. Treat it as transient.
                    last_exc = exc
                except IndexError:
                    # aiotieba 对「空页」会抛 list index out of range（页面结构里
                    # 取不到成员数组）。实测这类页码同时伴随 err=(302,'Found')、
                    # total_page=0，说明已经翻过真实末页。
                    # 视为空页返回 None，由 fetch_pages 按 total_page 收尾，
                    # 不要重试（重试只会白烧超时预算）。
                    logger.debug("empty page for %r (IndexError), treated as empty", args)
                    return None  # type: ignore[return-value]
                except (TypeError, AttributeError, KeyError, ValueError):
                    # Local programming errors: a retry cannot fix them and would
                    # only hide the traceback behind a wrapped 502.
                    raise
                except Exception as exc:  # noqa: BLE001
                    last_exc = exc
            # Backoff OUTSIDE the semaphore so a retrying request never starves
            # healthy requests of concurrency slots.
            if attempt < attempts:
                # Full jitter avoids synchronized retry storms across coroutines.
                base = self.config.retry_base_delay * (2 ** (attempt - 1))
                delay = random.uniform(base * 0.5, base * 1.5)
                logger.debug("Retry %d/%d after error: %s", attempt, attempts, last_exc)
                await asyncio.sleep(delay)
        assert last_exc is not None
        if isinstance(last_exc, UpstreamCollectionError):
            raise last_exc
        raise UpstreamCollectionError(f"上游采集失败: {last_exc}") from last_exc
