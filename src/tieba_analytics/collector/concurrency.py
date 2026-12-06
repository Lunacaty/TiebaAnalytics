"""Bounded asyncio concurrency helpers used by the collectors.

The crawlers are I/O bound. aiotieba is fully async, so "multi-threaded" speed
is achieved here through **bounded coroutine concurrency**: many HTTP requests
are in flight at once, but the number of simultaneously pending tasks is capped
so we neither build a million-task storm nor trip the server's rate limiting.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterable
from typing import Any, TypeVar

from .gateway import _PermanentUpstreamError

logger = logging.getLogger(__name__)

T = TypeVar("T")
R = TypeVar("R")


async def run_bounded(
    items: Iterable[T],
    worker: Callable[[T], Awaitable[R | None]],
    *,
    limit: int = 8,
) -> list[R | None]:
    """Apply ``worker`` to every item with at most ``limit`` concurrent tasks.

    Uses a sliding-window semaphore rather than fixed waves, so one slow task
    cannot block the rest of its batch. Results keep input order; exceptions are
    logged and recorded as ``None`` (cancellation still propagates).
    """
    seq = list(items)
    out: list[R | None] = [None] * len(seq)
    # limit <= 0 表示不限制并发：直接用 len(seq) 作为信号量容量。
    width = max(1, int(limit)) if int(limit) > 0 else max(1, len(seq))
    sem = asyncio.Semaphore(width)

    async def _one(index: int, item: T) -> tuple[int, R | None]:
        async with sem:
            try:
                return index, await worker(item)
            except asyncio.CancelledError:
                raise
            except _PermanentUpstreamError:
                # 永久上游错误必须穿透，否则论坛成分采集会把“无权访问/不存在”
                # 误标成可重试的 None，最终留下 running 僵尸断点（H-02）。
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning("bounded worker failed for item %r: %s", item, exc)
                return index, None

    if seq:
        results = await asyncio.gather(*(_one(i, item) for i, item in enumerate(seq)))
        for index, value in results:
            out[index] = value
    return out


def has_page_error(result: Any) -> bool:
    """True when a pagination result carries a soft "err".

    aiotieba returns an error *object* (rather than raising) for cases such as
    "权限不足" or "贴吧不存在". Such a result must never be read as a normal
    empty page, or a temporary auth failure gets cached as a 0-sample snapshot.
    """
    if result is None:
        # None 表示调用方已把该页归一化为「空页」（例如空成员列表），不算错误。
        return False
    return getattr(result, "err", None) is not None


def get_total_page(result: Any) -> int:
    """Best-effort read of ``.page.total_page`` from an aiotieba pagination result."""
    page = getattr(result, "page", None)
    value = getattr(page, "total_page", 0) if page is not None else 0
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


async def fetch_pages(
    fetch_page: Callable[[int], Awaitable[Any]],
    *,
    max_pages: int,
    concurrency: int = 8,
) -> tuple[list[Any], int]:
    """Fetch a paginated resource efficiently.

    Strategy:
    1. Always fetch page 1 first (cheap, also reveals ``total_page`` / ``has_more``).
    2. If the endpoint exposes ``page.total_page``, fetch the remaining pages
       concurrently up to ``max_pages``.
    3. Otherwise fall back to the classic sequential ``has_more`` walk.

    Returns ``(successful_pages, failed_page_count)``. Callers must treat a
    non-zero failure count as an incomplete crawl (never cache it as complete).
    """
    if int(max_pages) <= 0:
        return [], 0
    # concurrency <= 0 表示「不人为限制单页并发」，但一次发上百个请求会被
    # 贴吧直接 302/限流（实测 419 页同时发起时大面积失败），因此仍用一个
    # 足够高但不失控的窗口。
    if int(concurrency) <= 0:
        concurrency = 32
    first = await fetch_page(1)
    if has_page_error(first):
        logger.warning("fetch_pages page 1 returned err: %r", getattr(first, "err", None))
        return [], 1
    pages: list[Any] = [first]
    failed = 0
    total_page = get_total_page(first)
    if total_page > 1:
        last = min(total_page, max_pages)
        if last > 1:
            extras = await run_bounded(
                range(2, last + 1), fetch_page, limit=concurrency
            )
            for page in extras:
                if page is None:
                    # None = 该页为空（页码越界 / 空壳吧）。贴吧的页不保证连续，
                    # 空页只跳过该页，不能当成「已到末尾」直接中断，
                    # 也不能计入 failed（否则整吧被判为抓取不完整）。
                    continue
                if has_page_error(page):
                    failed += 1
                else:
                    pages.append(page)
    elif getattr(first, "has_more", False):
        pn = 2
        consecutive_failures = 0
        while pn <= max_pages:
            try:
                res = await fetch_page(pn)
            except (asyncio.CancelledError, _PermanentUpstreamError):
                # L-01: 永久错误必须穿透，否则只会在这一分支里多空跑两页，
                # 最终向上抛出无 __cause__ 的 RuntimeError 被误标为 running。
                raise
            except Exception as exc:  # noqa: BLE001 - skip this page, keep going
                failed += 1
                consecutive_failures += 1
                logger.warning("fetch_pages failed at page %d: %s", pn, exc)
                if consecutive_failures >= 3:
                    break
                pn += 1
                continue
            if has_page_error(res):
                failed += 1
                consecutive_failures += 1
                logger.warning("fetch_pages page %d returned err: %r", pn, getattr(res, "err", None))
                if consecutive_failures >= 3:
                    break
                pn += 1
                continue
            consecutive_failures = 0
            if not getattr(res, "objs", []):
                break
            pages.append(res)
            if not getattr(res, "has_more", False):
                break
            pn += 1
    return pages, failed
