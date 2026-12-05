"""Async gateway wrapping lumina37/aiotieba with rate limiting, retries, and DI support."""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from typing import Any, Callable, Coroutine, TypeVar

from ..config import TiebaConfig

logger = logging.getLogger(__name__)

#: Answers that will not change on retry (missing forum/user, no permission).
_PERMANENT_ERROR_HINTS = ("不存在", "已被封", "无权", "not exist", "banned")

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


T = TypeVar("T")


class AsyncRateLimiter:
    """Simple token-bucket rate limiter for polite Tieba API crawling."""

    def __init__(self, rate_per_sec: float) -> None:
        self.rate = max(float(rate_per_sec), 0.1)
        self.interval = 1.0 / self.rate
        self._lock = asyncio.Lock()
        self._next_slot = 0.0

    async def acquire(self) -> None:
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
        self._semaphore = asyncio.Semaphore(max(1, self.config.max_concurrency))
        self._limiter = AsyncRateLimiter(self.config.rate_limit_per_sec)

    async def __aenter__(self) -> "TiebaGateway":
        if self._client_factory is not None:
            self._client = self._client_factory()
        else:
            import aiotieba  # Lazy import so offline/mocked tests run without aiotieba

            kwargs: dict[str, Any] = {}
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
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        client = self._client
        self._client = None
        if client is None:
            return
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
                        if isinstance(err, BaseException):
                            raise UpstreamCollectionError(f"上游接口返回错误: {err}") from err
                        raise UpstreamCollectionError(f"上游接口返回错误对象: {err!r}")
                    return res
                except (_PermanentUpstreamError, asyncio.CancelledError):
                    raise
                except json.JSONDecodeError as exc:
                    # aiotieba surfaces a truncated / non-JSON upstream body
                    # (rate-limit page, gateway 502, cut connection) as
                    # JSONDecodeError. It subclasses ValueError, so without this
                    # branch it fell into the local-bug clause below, skipped
                    # every retry, and the resulting ValueError then marked the
                    # checkpoint as a permanent failure. Treat it as transient.
                    last_exc = exc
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
