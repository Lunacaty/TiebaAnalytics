"""Bounded asyncio concurrency helpers used by the collectors.

The crawlers are I/O bound. aiotieba is fully async, so "multi-threaded" speed
is achieved here through **bounded coroutine concurrency**: many HTTP requests
are in flight at once, but the number of simultaneously pending tasks is capped
so we neither build a million-task storm nor trip the server's rate limiting.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable
from typing import Any, TypeVar

T = TypeVar("T")
R = TypeVar("R")


async def run_bounded(
    items: Iterable[T],
    worker: Callable[[T], Awaitable[R | None]],
    *,
    limit: int = 8,
) -> list[R | None]:
    """Apply ``worker`` to every item with at most ``limit`` concurrent tasks.

    Results keep input order. A task that raises is recorded as ``None`` so one
    flaky page never aborts a long crawl.
    """
    seq = list(items)
    out: list[R | None] = [None] * len(seq)
    width = max(1, int(limit))
    for start in range(0, len(seq), width):
        chunk = seq[start : start + width]
        results = await asyncio.gather(*(worker(item) for item in chunk), return_exceptions=True)
        for offset, result in enumerate(results):
            if isinstance(result, BaseException):
                # Propagate cancellation / KeyboardInterrupt instead of swallowing.
                if not isinstance(result, Exception):
                    raise result
                out[start + offset] = None
            else:
                out[start + offset] = result
    return out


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
) -> list[Any]:
    """Fetch a paginated resource efficiently.

    Strategy:
    1. Always fetch page 1 first (cheap, also reveals ``total_page`` / ``has_more``).
    2. If the endpoint exposes ``page.total_page``, fetch the remaining pages
       concurrently up to ``max_pages`` (this is the large win: 500 member pages
       are no longer fetched one-after-another).
    3. Otherwise fall back to the classic sequential ``has_more`` walk.

    Returns the list of successful page results (page order preserved).
    """
    if int(max_pages) <= 0:
        return []
    first = await fetch_page(1)
    pages: list[Any] = [first]
    total_page = get_total_page(first)
    if total_page > 1:
        last = min(total_page, max_pages)
        if last > 1:
            extras = await run_bounded(
                range(2, last + 1), fetch_page, limit=concurrency
            )
            pages.extend(p for p in extras if p is not None)
    elif getattr(first, "has_more", False):
        pn = 2
        while pn <= max_pages:
            try:
                res = await fetch_page(pn)
            except Exception:  # noqa: BLE001 - one failed page must not abort the crawl
                break
            if not getattr(res, "objs", []):
                break
            pages.append(res)
            if not getattr(res, "has_more", False):
                break
            pn += 1
    return pages
