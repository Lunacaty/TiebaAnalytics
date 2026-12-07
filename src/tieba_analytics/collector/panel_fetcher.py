"""Adaptive, deadlock-safe fetcher for Tieba's `/home/get/panel` endpoint.

Key guarantees (addressing INCIDENT_2026-12-07_DEADLOCK.md)
-----------------------------------------------------------
1. **Strict bounded timeouts everywhere**:
   - Every backend init (`_ensure_page`, `_ensure_pool`, `_create_one_driver`) and
     every single `fetch()` call is wrapped in `asyncio.wait_for`.
   - Driver pools are never exposed until fully initialized (no empty-queue
     deadlock if driver creation times out or fails).
2. **Cooldown & automatic recovery back to Tier 1**:
   - Transient rate-limit degradation no longer permanently traps the process on
     Selenium. After a cooldown (`recovery_interval`), `PanelFetcher` probes Tier
     1 (`curl_cffi` / `aiohttp`) again and drops back as soon as it recovers.
3. **Human-in-the-Loop manual verification + cookie handoff (Option 3)**:
   - When `/home/get/panel` silently degrades (2-key stub without `honor`) or
     `百度安全验证` is detected, and `human_verify=True`, opens **one** visible
     browser window (Playwright preferred, Selenium fallback) so the user can
     complete verification manually.
   - Once verified, copies the fresh browser cookies (`BAIDUID`, `BAIDUID_BFESS`,
     `ab_sr`, etc.) back into the lightweight Tier 1 HTTP session, closes the
     popup, and resumes high-speed Tier 1 fetching.
   - Never deadlocks: if verification times out, is cancelled, or no browser
     backend is installed, enters a short cooldown and returns `{}` cleanly.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import socket
import ssl
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Callable, Awaitable
from urllib.parse import quote

logger = logging.getLogger(__name__)

_PANEL_URL = "https://tieba.baidu.com/home/get/panel"
_ORIGIN_URL = "https://tieba.baidu.com/"
_DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_CAPTCHA_MARKERS = ("百度安全验证", "BiocPassCaptcha", "BiocCaptcha", "passMod_slide")


def _permissive_ssl_context() -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def is_captcha_html(html: str, title: str = "") -> bool:
    """True when a page title or HTML body indicates Baidu's security verification page."""
    combined = f"{title}\n{html}"
    return any(marker in combined for marker in _CAPTCHA_MARKERS)


def is_degraded_panel_payload(payload: Any) -> bool:
    """Detect Tieba's silent `/home/get/panel` degradation stub.

    Healthy responses include full user-panel keys (such as ``id``, ``name``,
    ``sex``, ``honor``). Degraded responses return ``no=0`` with only
    ``{"tb_vip": ..., "followed_count": ...}`` and omit ``honor`` entirely.
    """
    if not isinstance(payload, dict):
        return True
    no = payload.get("no")
    if no not in (0, "0", None):
        return False  # Explicit business error (e.g. 1130025), not degradation
    data = payload.get("data")
    if not isinstance(data, dict):
        return True
    if "honor" in data:
        return False
    if not data:
        return True
    if set(data.keys()) <= {"tb_vip", "followed_count"}:
        return True
    if len(data) <= 2 and "id" not in data and "name" not in data:
        return True
    return False


def parse_honor_grade(payload: Any) -> dict[str, list[str]]:
    """Extract ``{level_str: [forum_name, ...]}`` from a `/home/get/panel` JSON payload."""
    if not isinstance(payload, dict):
        return {}
    grade = ((payload.get("data") or {}).get("honor") or {}).get("grade")
    out: dict[str, list[str]] = {}
    if isinstance(grade, dict):
        for level, block in grade.items():
            names = (block or {}).get("forum_list") if isinstance(block, dict) else None
            if names:
                cleaned = [str(n).strip() for n in names if str(n).strip()]
                if cleaned:
                    out[str(level)] = cleaned
    return out


@dataclass(slots=True)
class PanelFetchResult:
    grade: dict[str, list[str]]
    degraded: bool = False
    backend: str = ""
    raw_ok: bool = False
    timed_out: bool = False


class _BasePanelBackend:
    name: str = "base"

    async def fetch(self, user_name: str) -> PanelFetchResult:
        raise NotImplementedError

    def apply_cookies(self, cookies: dict[str, str]) -> None:
        """Optionally inject verified session cookies from human verification."""
        return None

    async def aclose(self) -> None:
        return None


class _AiohttpPanelBackend(_BasePanelBackend):
    """Lightweight aiohttp backend with a real CookieJar and optional cookie injection."""

    name = "aiohttp"

    def __init__(
        self,
        *,
        bduss: str = "",
        proxy: str | None = None,
        timeout: float = 20.0,
        concurrency: int = 6,
    ) -> None:
        self._bduss = bduss
        self._proxy = proxy
        self._timeout = min(float(timeout), 30.0)
        self._concurrency = concurrency
        self._session: Any = None
        self._extra_cookies: dict[str, str] = {}

    def apply_cookies(self, cookies: dict[str, str]) -> None:
        self._extra_cookies.update({str(k): str(v) for k, v in cookies.items() if k and v})

    def _ensure_session(self) -> Any:
        import aiohttp

        if self._session is None or self._session.closed:
            connector_kwargs: dict[str, Any] = {
                "ssl": _permissive_ssl_context(),
                "family": socket.AF_UNSPEC,
                "limit": max(16, self._concurrency * 2) if self._concurrency > 0 else 0,
                "keepalive_timeout": 30.0,
                "ttl_dns_cache": 600,
            }
            if sys.version_info < (3, 12, 7):
                connector_kwargs["enable_cleanup_closed"] = True
            conn = aiohttp.TCPConnector(**connector_kwargs)
            self._session = aiohttp.ClientSession(
                connector=conn,
                cookie_jar=aiohttp.CookieJar(unsafe=True),
                trust_env=False,
            )
        return self._session

    def _build_cookie_header(self) -> str:
        merged = dict(self._extra_cookies)
        if self._bduss:
            merged["BDUSS"] = self._bduss
        return "; ".join(f"{k}={v}" for k, v in merged.items())

    async def fetch(self, user_name: str) -> PanelFetchResult:
        import aiohttp

        session = self._ensure_session()
        headers = {
            "User-Agent": _DEFAULT_UA,
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Accept-Encoding": "gzip, deflate",
            "Connection": "keep-alive",
            "X-Requested-With": "XMLHttpRequest",
            "Sec-Fetch-Dest": "empty",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Site": "same-origin",
            "Referer": f"https://tieba.baidu.com/home/main?un={quote(user_name)}",
        }
        cookie_header = self._build_cookie_header()
        if cookie_header:
            headers["Cookie"] = cookie_header
        timeout = aiohttp.ClientTimeout(total=self._timeout)
        for attempt in range(2):
            try:
                async with session.get(
                    _PANEL_URL,
                    params={"un": user_name},
                    headers=headers,
                    proxy=self._proxy,
                    timeout=timeout,
                ) as resp:
                    if resp.status == 429 or resp.status >= 500:
                        if attempt == 0:
                            await asyncio.sleep(random.uniform(0.8, 1.5))
                            continue
                        return PanelFetchResult({}, degraded=True, backend=self.name)
                    if resp.status != 200:
                        return PanelFetchResult({}, degraded=False, backend=self.name)
                    payload = await resp.json(content_type=None)
                    degraded = is_degraded_panel_payload(payload)
                    return PanelFetchResult(
                        grade=parse_honor_grade(payload),
                        degraded=degraded,
                        backend=self.name,
                        raw_ok=not degraded,
                    )
            except asyncio.TimeoutError:
                return PanelFetchResult({}, degraded=False, backend=self.name, timed_out=True)
            except Exception as exc:  # noqa: BLE001
                logger.debug("aiohttp panel fetch failed for %r (attempt %d): %s", user_name, attempt + 1, exc)
                if attempt == 0:
                    await asyncio.sleep(random.uniform(0.3, 0.7))
                    continue
        return PanelFetchResult({}, degraded=False, backend=self.name)

    async def aclose(self) -> None:
        session = self._session
        self._session = None
        if session is not None and not session.closed:
            await session.close()


class _CurlCffiPanelBackend(_BasePanelBackend):
    """Tier 1 backend: curl_cffi Chrome TLS/HTTP2 impersonation + verified cookie handoff.

    Note: deliberately does NOT auto-visit `https://tieba.baidu.com/` homepage on
    startup because Section 6 of INCIDENT_2026-12-07_DEADLOCK.md showed that the
    homepage can trigger `百度安全验证` even while `/home/get/panel` itself works.
    """

    name = "curl_cffi"

    def __init__(
        self,
        *,
        bduss: str = "",
        proxy: str | None = None,
        timeout: float = 20.0,
        impersonate: str = "chrome",
    ) -> None:
        self._bduss = bduss
        self._proxy = proxy
        self._timeout = min(float(timeout), 30.0)
        self._impersonate = impersonate
        self._session: Any = None
        self._extra_cookies: dict[str, str] = {}

    @staticmethod
    def is_available() -> bool:
        try:
            import curl_cffi.requests  # noqa: F401
            return True
        except Exception:  # noqa: BLE001
            return False

    def apply_cookies(self, cookies: dict[str, str]) -> None:
        self._extra_cookies.update({str(k): str(v) for k, v in cookies.items() if k and v})
        if self._session is not None:
            for k, v in cookies.items():
                if k and v:
                    try:
                        self._session.cookies.set(str(k), str(v), domain=".baidu.com")
                    except Exception:  # noqa: BLE001
                        pass

    def _ensure_session(self) -> Any:
        from curl_cffi.requests import AsyncSession

        if self._session is None:
            kwargs: dict[str, Any] = {
                "impersonate": self._impersonate,
                "timeout": self._timeout,
                "verify": False,
            }
            if self._proxy:
                kwargs["proxies"] = {"http": self._proxy, "https": self._proxy}
            self._session = AsyncSession(**kwargs)
            if self._bduss:
                self._session.cookies.set("BDUSS", self._bduss, domain=".baidu.com")
            for k, v in self._extra_cookies.items():
                self._session.cookies.set(k, v, domain=".baidu.com")
        return self._session

    async def fetch(self, user_name: str) -> PanelFetchResult:
        session = self._ensure_session()
        headers = {
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "X-Requested-With": "XMLHttpRequest",
            "Sec-Fetch-Dest": "empty",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Site": "same-origin",
            "Referer": f"https://tieba.baidu.com/home/main?un={quote(user_name)}",
        }
        for attempt in range(2):
            try:
                resp = await asyncio.wait_for(
                    session.get(
                        _PANEL_URL,
                        params={"un": user_name},
                        headers=headers,
                        timeout=self._timeout,
                    ),
                    timeout=self._timeout + 5.0,
                )
                if resp.status_code == 429 or resp.status_code >= 500:
                    if attempt == 0:
                        await asyncio.sleep(random.uniform(0.8, 1.5))
                        continue
                    return PanelFetchResult({}, degraded=True, backend=self.name)
                if resp.status_code != 200:
                    return PanelFetchResult({}, degraded=False, backend=self.name)
                payload = resp.json()
                degraded = is_degraded_panel_payload(payload)
                return PanelFetchResult(
                    grade=parse_honor_grade(payload),
                    degraded=degraded,
                    backend=self.name,
                    raw_ok=not degraded,
                )
            except asyncio.TimeoutError:
                return PanelFetchResult({}, degraded=False, backend=self.name, timed_out=True)
            except Exception as exc:  # noqa: BLE001
                logger.debug("curl_cffi panel fetch failed for %r (attempt %d): %s", user_name, attempt + 1, exc)
                if attempt == 0:
                    await asyncio.sleep(random.uniform(0.3, 0.7))
                    continue
        return PanelFetchResult({}, degraded=False, backend=self.name)

    async def aclose(self) -> None:
        session = self._session
        self._session = None
        if session is not None:
            try:
                await session.close()
            except Exception:  # noqa: BLE001
                pass


class _PlaywrightPanelBackend(_BasePanelBackend):
    """Tier 2 backend: single headless Chromium + concurrent in-page fetch() with strict timeouts."""

    name = "playwright"

    def __init__(
        self,
        *,
        bduss: str = "",
        proxy: str | None = None,
        timeout: float = 20.0,
        init_timeout: float = 35.0,
        headless: bool = True,
    ) -> None:
        self._bduss = bduss
        self._proxy = proxy
        self._timeout = min(float(timeout), 30.0)
        self._init_timeout = max(10.0, float(init_timeout))
        self._headless = headless
        self._pw: Any = None
        self._browser: Any = None
        self._context: Any = None
        self._page: Any = None
        self._init_lock = asyncio.Lock()
        self._extra_cookies: dict[str, str] = {}

    @staticmethod
    def is_available() -> bool:
        try:
            import playwright.async_api  # noqa: F401
            return True
        except Exception:  # noqa: BLE001
            return False

    def apply_cookies(self, cookies: dict[str, str]) -> None:
        self._extra_cookies.update({str(k): str(v) for k, v in cookies.items() if k and v})

    async def _init_page_impl(self) -> Any:
        from playwright.async_api import async_playwright

        pw = await async_playwright().start()
        try:
            launch_kwargs: dict[str, Any] = {
                "headless": self._headless,
                "args": [
                    "--disable-blink-features=AutomationControlled",
                    "--disable-gpu",
                    "--no-sandbox",
                ],
            }
            if self._proxy:
                launch_kwargs["proxy"] = {"server": self._proxy}
            browser = await pw.chromium.launch(**launch_kwargs)
            context = await browser.new_context(
                user_agent=_DEFAULT_UA,
                locale="zh-CN",
                ignore_https_errors=True,
            )
            cookies_to_add: list[dict[str, Any]] = []
            merged = dict(self._extra_cookies)
            if self._bduss:
                merged["BDUSS"] = self._bduss
            for k, v in merged.items():
                cookies_to_add.append({"name": k, "value": v, "domain": ".baidu.com", "path": "/"})
            if cookies_to_add:
                await context.add_cookies(cookies_to_add)
            page = await context.new_page()

            async def _block_assets(route: Any) -> None:
                if route.request.resource_type in ("image", "media", "font", "stylesheet"):
                    await route.abort()
                else:
                    await route.continue_()

            await page.route("**/*", _block_assets)
            # Navigate to robots.txt / panel origin instead of homepage to avoid homepage captcha trap
            await page.goto(
                "https://tieba.baidu.com/robots.txt",
                wait_until="domcontentloaded",
                timeout=int(min(self._init_timeout, 20.0) * 1000),
            )
            self._pw = pw
            self._browser = browser
            self._context = context
            self._page = page
            return page
        except BaseException:
            try:
                await pw.stop()
            except Exception:  # noqa: BLE001
                pass
            raise

    async def _ensure_page(self) -> Any:
        if self._page is not None and not self._page.is_closed():
            return self._page
        async with self._init_lock:
            if self._page is not None and not self._page.is_closed():
                return self._page
            return await asyncio.wait_for(self._init_page_impl(), timeout=self._init_timeout)

    async def _in_page_fetch(self, page: Any, user_name: str) -> Any:
        return await page.evaluate(
            """async (un) => {
                const resp = await fetch('/home/get/panel?un=' + encodeURIComponent(un), {
                    method: 'GET',
                    credentials: 'include',
                    headers: {
                        'Accept': 'application/json, text/javascript, */*; q=0.01',
                        'X-Requested-With': 'XMLHttpRequest'
                    }
                });
                const text = await resp.text();
                try {
                    return {status: resp.status, json: JSON.parse(text)};
                } catch (e) {
                    return {status: resp.status, json: null};
                }
            }""",
            user_name,
        )

    async def fetch(self, user_name: str) -> PanelFetchResult:
        try:
            page = await self._ensure_page()
            res = await asyncio.wait_for(
                self._in_page_fetch(page, user_name),
                timeout=self._timeout,
            )
            payload = (res or {}).get("json")
            degraded = is_degraded_panel_payload(payload)
            return PanelFetchResult(
                grade=parse_honor_grade(payload),
                degraded=degraded,
                backend=self.name,
                raw_ok=not degraded,
            )
        except asyncio.TimeoutError:
            logger.warning("playwright panel fetch/init timed out for %r", user_name)
            return PanelFetchResult({}, degraded=True, backend=self.name, timed_out=True)
        except Exception as exc:  # noqa: BLE001
            logger.debug("playwright panel fetch failed for %r: %s", user_name, exc)
            return PanelFetchResult({}, degraded=True, backend=self.name)

    async def aclose(self) -> None:
        for obj, method in (
            (self._page, "close"),
            (self._context, "close"),
            (self._browser, "close"),
            (self._pw, "stop"),
        ):
            if obj is not None:
                try:
                    await asyncio.wait_for(getattr(obj, method)(), timeout=5.0)
                except Exception:  # noqa: BLE001
                    pass
        self._page = None
        self._context = None
        self._browser = None
        self._pw = None


class _SeleniumPanelBackend(_BasePanelBackend):
    """Tier 3 fallback: bounded ChromeDriver pool with strict init/fetch timeouts (deadlock-free)."""

    name = "selenium"

    def __init__(
        self,
        *,
        bduss: str = "",
        proxy: str | None = None,
        timeout: float = 20.0,
        init_timeout: float = 40.0,
        pool_size: int = 1,
        headless: bool = True,
        driver_path: str | None = None,
    ) -> None:
        self._bduss = bduss
        self._proxy = proxy
        self._timeout = min(float(timeout), 30.0)
        self._init_timeout = max(10.0, float(init_timeout))
        self._pool_size = max(1, int(pool_size))
        self._headless = headless
        self._driver_path = driver_path or os.getenv("CHROME_DRIVER_PATH") or None
        self._executor: ThreadPoolExecutor | None = None
        self._drivers: asyncio.Queue[Any] | None = None
        self._created_drivers: list[Any] = []
        self._init_lock = asyncio.Lock()
        self._extra_cookies: dict[str, str] = {}

    @staticmethod
    def is_available() -> bool:
        try:
            import selenium.webdriver  # noqa: F401
            return True
        except Exception:  # noqa: BLE001
            return False

    def apply_cookies(self, cookies: dict[str, str]) -> None:
        self._extra_cookies.update({str(k): str(v) for k, v in cookies.items() if k and v})

    def _create_one_driver(self) -> Any:
        from selenium import webdriver
        from selenium.webdriver.chrome.options import Options
        from selenium.webdriver.chrome.service import Service

        opts = Options()
        opts.page_load_strategy = "eager"
        if self._headless:
            opts.add_argument("--headless=new")
        opts.add_argument(f"--user-agent={_DEFAULT_UA}")
        opts.add_argument("--disable-blink-features=AutomationControlled")
        opts.add_argument("--disable-gpu")
        opts.add_argument("--no-sandbox")
        opts.add_experimental_option(
            "prefs",
            {
                "profile.managed_default_content_settings.images": 2,
                "profile.managed_default_content_settings.stylesheets": 2,
                "profile.managed_default_content_settings.fonts": 2,
            },
        )
        if self._proxy:
            opts.add_argument(f"--proxy-server={self._proxy}")
        if self._driver_path:
            driver = webdriver.Chrome(service=Service(self._driver_path), options=opts)
        else:
            driver = webdriver.Chrome(options=opts)
        driver.set_page_load_timeout(self._timeout)
        driver.set_script_timeout(self._timeout)
        driver.get("https://tieba.baidu.com/robots.txt")
        merged = dict(self._extra_cookies)
        if self._bduss:
            merged["BDUSS"] = self._bduss
        for k, v in merged.items():
            try:
                driver.add_cookie({"name": k, "value": v, "domain": ".baidu.com", "path": "/"})
            except Exception as exc:  # noqa: BLE001
                logger.debug("selenium add_cookie(%s) failed: %s", k, exc)
        return driver

    async def _ensure_pool(self) -> asyncio.Queue[Any]:
        if self._drivers is not None:
            return self._drivers
        async with self._init_lock:
            if self._drivers is not None:
                return self._drivers
            # Build into local queue first so a timeout/failure NEVER leaves an empty
            # self._drivers Queue behind that would deadlock subsequent callers.
            executor = ThreadPoolExecutor(max_workers=self._pool_size, thread_name_prefix="panel-driver")
            local_queue: asyncio.Queue[Any] = asyncio.Queue()
            created: list[Any] = []
            loop = asyncio.get_running_loop()
            try:
                for _ in range(self._pool_size):
                    drv = await asyncio.wait_for(
                        loop.run_in_executor(executor, self._create_one_driver),
                        timeout=self._init_timeout,
                    )
                    created.append(drv)
                    await local_queue.put(drv)
            except BaseException:
                for drv in created:
                    try:
                        drv.quit()
                    except Exception:  # noqa: BLE001
                        pass
                executor.shutdown(wait=False, cancel_futures=True)
                raise
            self._executor = executor
            self._created_drivers.extend(created)
            self._drivers = local_queue
            return self._drivers

    def _fetch_sync(self, driver: Any, user_name: str) -> Any:
        try:
            raw = driver.execute_async_script(
                """
                const un = arguments[0];
                const done = arguments[arguments.length - 1];
                fetch('/home/get/panel?un=' + encodeURIComponent(un), {
                    method: 'GET',
                    credentials: 'include',
                    headers: {
                        'Accept': 'application/json, text/javascript, */*; q=0.01',
                        'X-Requested-With': 'XMLHttpRequest'
                    }
                })
                .then(r => r.text())
                .then(t => done(t))
                .catch(() => done(null));
                """,
                user_name,
            )
            if isinstance(raw, str) and raw.strip():
                return json.loads(raw)
        except Exception as exc:  # noqa: BLE001
            logger.debug("selenium in-page fetch failed for %r, trying driver.get: %s", user_name, exc)

        try:
            from selenium.webdriver.common.by import By

            driver.get(f"{_PANEL_URL}?un={quote(user_name)}")
            pre = driver.find_element(By.TAG_NAME, "pre")
            return json.loads(pre.text)
        except Exception as exc:  # noqa: BLE001
            logger.debug("selenium driver.get failed for %r: %s", user_name, exc)
            return None

    async def fetch(self, user_name: str) -> PanelFetchResult:
        try:
            drivers = await self._ensure_pool()
            assert self._executor is not None
            driver = await asyncio.wait_for(drivers.get(), timeout=self._timeout)
            try:
                loop = asyncio.get_running_loop()
                payload = await asyncio.wait_for(
                    loop.run_in_executor(self._executor, self._fetch_sync, driver, user_name),
                    timeout=self._timeout + 5.0,
                )
            finally:
                await drivers.put(driver)
            degraded = is_degraded_panel_payload(payload)
            return PanelFetchResult(
                grade=parse_honor_grade(payload),
                degraded=degraded,
                backend=self.name,
                raw_ok=not degraded,
            )
        except asyncio.TimeoutError:
            logger.warning("selenium panel init/fetch timed out for %r", user_name)
            return PanelFetchResult({}, degraded=True, backend=self.name, timed_out=True)
        except Exception as exc:  # noqa: BLE001
            logger.debug("selenium panel fetch failed for %r: %s", user_name, exc)
            return PanelFetchResult({}, degraded=True, backend=self.name)

    async def aclose(self) -> None:
        drivers = list(self._created_drivers)
        self._created_drivers.clear()
        self._drivers = None
        executor = self._executor
        self._executor = None
        for drv in drivers:
            try:
                if executor is not None:
                    await asyncio.wait_for(
                        asyncio.get_running_loop().run_in_executor(executor, drv.quit),
                        timeout=5.0,
                    )
                else:
                    drv.quit()
            except Exception:  # noqa: BLE001
                pass
        if executor is not None:
            executor.shutdown(wait=False, cancel_futures=True)


async def run_human_verification_popup(
    *,
    bduss: str = "",
    proxy: str | None = None,
    probe_user: str = "wkyyaaa",
    timeout: float = 180.0,
    driver_path: str | None = None,
) -> dict[str, str]:
    """Open ONE visible browser window for the user to manually complete Baidu verification.

    Prefers Playwright Chromium (`headless=False`); falls back to Selenium Chrome.
    Returns the verified `.baidu.com` cookies dict on success, or `{}` on timeout/cancel.
    """
    if _PlaywrightPanelBackend.is_available():
        return await _human_verify_via_playwright(
            bduss=bduss, proxy=proxy, probe_user=probe_user, timeout=timeout
        )
    if _SeleniumPanelBackend.is_available():
        return await asyncio.to_thread(
            _human_verify_via_selenium_sync,
            bduss=bduss,
            proxy=proxy,
            probe_user=probe_user,
            timeout=timeout,
            driver_path=driver_path,
        )
    logger.warning("无法弹出人工验证窗口：未安装 playwright 或 selenium")
    return {}


async def _human_verify_via_playwright(
    *,
    bduss: str,
    proxy: str | None,
    probe_user: str,
    timeout: float,
) -> dict[str, str]:
    from playwright.async_api import async_playwright

    pw = await async_playwright().start()
    browser = None
    try:
        launch_kwargs: dict[str, Any] = {
            "headless": False,
            "args": ["--disable-blink-features=AutomationControlled"],
        }
        if proxy:
            launch_kwargs["proxy"] = {"server": proxy}
        browser = await pw.chromium.launch(**launch_kwargs)
        context = await browser.new_context(
            user_agent=_DEFAULT_UA,
            locale="zh-CN",
            ignore_https_errors=True,
        )
        if bduss:
            await context.add_cookies(
                [{"name": "BDUSS", "value": bduss, "domain": ".baidu.com", "path": "/"}]
            )
        page = await context.new_page()
        logger.warning(
            "检测到 /home/get/panel 风控降级，已弹出浏览器窗口。请在 %.0f 秒内手动完成百度安全验证...",
            timeout,
        )
        await page.goto(_ORIGIN_URL, wait_until="domcontentloaded", timeout=30000)

        deadline = time.monotonic() + max(15.0, float(timeout))
        while time.monotonic() < deadline:
            if page.is_closed():
                return {}
            try:
                title = await page.title()
                html = await page.content()
                if not is_captcha_html(html, title):
                    # Double-check that /home/get/panel returns non-degraded JSON
                    probe = await page.evaluate(
                        """async (un) => {
                            const r = await fetch('/home/get/panel?un=' + encodeURIComponent(un), {credentials: 'include'});
                            try { return await r.json(); } catch (e) { return null; }
                        }""",
                        probe_user,
                    )
                    if not is_degraded_panel_payload(probe):
                        raw_cookies = await context.cookies(["https://tieba.baidu.com"])
                        verified = {c["name"]: c["value"] for c in raw_cookies if c.get("name") and c.get("value")}
                        logger.warning("人工验证已通过，已提取 %d 个会话 Cookie 回灌至轻量抓取层", len(verified))
                        return verified
            except Exception:  # noqa: BLE001
                pass
            await asyncio.sleep(2.0)
        logger.warning("人工验证窗口等待超时（%.0fs），已自动关闭", timeout)
        return {}
    finally:
        if browser is not None:
            try:
                await browser.close()
            except Exception:  # noqa: BLE001
                pass
        try:
            await pw.stop()
        except Exception:  # noqa: BLE001
            pass


def _human_verify_via_selenium_sync(
    *,
    bduss: str,
    proxy: str | None,
    probe_user: str,
    timeout: float,
    driver_path: str | None,
) -> dict[str, str]:
    from selenium import webdriver
    from selenium.webdriver.chrome.options import Options
    from selenium.webdriver.chrome.service import Service

    opts = Options()
    opts.add_argument(f"--user-agent={_DEFAULT_UA}")
    opts.add_argument("--disable-blink-features=AutomationControlled")
    if proxy:
        opts.add_argument(f"--proxy-server={proxy}")
    resolved_path = driver_path or os.getenv("CHROME_DRIVER_PATH") or None
    driver = (
        webdriver.Chrome(service=Service(resolved_path), options=opts)
        if resolved_path
        else webdriver.Chrome(options=opts)
    )
    try:
        driver.set_page_load_timeout(30.0)
        driver.get("https://tieba.baidu.com/robots.txt")
        if bduss:
            driver.add_cookie({"name": "BDUSS", "value": bduss, "domain": ".baidu.com", "path": "/"})
        logger.warning(
            "检测到 /home/get/panel 风控降级，已弹出 Chrome 窗口。请在 %.0f 秒内手动完成百度安全验证...",
            timeout,
        )
        driver.get(_ORIGIN_URL)
        deadline = time.monotonic() + max(15.0, float(timeout))
        while time.monotonic() < deadline:
            try:
                if not is_captcha_html(driver.page_source or "", driver.title or ""):
                    raw = driver.execute_async_script(
                        """
                        const un = arguments[0];
                        const done = arguments[arguments.length - 1];
                        fetch('/home/get/panel?un=' + encodeURIComponent(un), {credentials: 'include'})
                            .then(r => r.text()).then(t => done(t)).catch(() => done(null));
                        """,
                        probe_user,
                    )
                    payload = json.loads(raw) if isinstance(raw, str) and raw.strip() else None
                    if not is_degraded_panel_payload(payload):
                        verified = {
                            str(c["name"]): str(c["value"])
                            for c in driver.get_cookies()
                            if c.get("name") and c.get("value")
                        }
                        logger.warning("人工验证已通过，已提取 %d 个会话 Cookie 回灌至轻量抓取层", len(verified))
                        return verified
            except Exception:  # noqa: BLE001
                pass
            time.sleep(2.0)
        logger.warning("人工验证窗口等待超时（%.0fs），已自动关闭", timeout)
        return {}
    finally:
        try:
            driver.quit()
        except Exception:  # noqa: BLE001
            pass


class PanelFetcher:
    """Deadlock-safe, self-healing orchestrator for `/home/get/panel`.

    Lifecycle when Tier 1 (`curl_cffi` / `aiohttp`) hits silent degradation:
    1. After ``degrade_threshold`` consecutive degraded stubs:
       - If ``human_verify=True`` and not in verify cooldown, opens **one** visible
         browser window for manual human verification, injects the verified
         cookies back into Tier 1, and immediately retries on Tier 1!
       - Otherwise escalates to the next available tier (Playwright -> Selenium).
    2. If all tiers are degraded or timed out, opens a short circuit-breaker
       cooldown (``cooldown_seconds``) returning `{}` fast so the forum crawl
       NEVER stalls.
    3. After ``recovery_interval`` seconds on a fallback tier, automatically
       probes Tier 1 again and drops back when Tier 1 recovers.
    """

    def __init__(
        self,
        *,
        mode: str = "auto",
        bduss: str = "",
        proxy: str | None = None,
        timeout: float = 20.0,
        concurrency: int = 6,
        driver_fallback: bool = True,
        driver_pool_size: int = 1,
        headless: bool = True,
        driver_path: str | None = None,
        human_verify: bool = True,
        verify_timeout: float = 180.0,
        degrade_threshold: int = 2,
        recovery_interval: float = 90.0,
        cooldown_seconds: float = 45.0,
        backends: list[_BasePanelBackend] | None = None,
        human_verifier: Callable[[str], Awaitable[dict[str, str]]] | None = None,
    ) -> None:
        self.mode = (mode or "auto").strip().lower()
        self._bduss = bduss
        self._proxy = proxy
        self._driver_path = driver_path
        self._human_verify = bool(human_verify)
        self._verify_timeout = max(15.0, float(verify_timeout))
        self._degrade_threshold = max(1, int(degrade_threshold))
        self._recovery_interval = max(5.0, float(recovery_interval))
        self._cooldown_seconds = max(1.0, float(cooldown_seconds))
        self._human_verifier = human_verifier

        self._active_index = 0
        self._consecutive_degraded = 0
        self._escalated_at = 0.0
        self._cooldown_until = 0.0
        self._last_verify_attempt = 0.0
        self._escalate_lock = asyncio.Lock()

        if backends is not None:
            self._backends: list[_BasePanelBackend] = list(backends)
        else:
            self._backends = self._build_backends(
                mode=self.mode,
                bduss=bduss,
                proxy=proxy,
                timeout=min(float(timeout), 30.0),
                concurrency=concurrency,
                driver_fallback=driver_fallback,
                driver_pool_size=driver_pool_size,
                headless=headless,
                driver_path=driver_path,
            )

    @staticmethod
    def _build_backends(
        *,
        mode: str,
        bduss: str,
        proxy: str | None,
        timeout: float,
        concurrency: int,
        driver_fallback: bool,
        driver_pool_size: int,
        headless: bool,
        driver_path: str | None,
    ) -> list[_BasePanelBackend]:
        out: list[_BasePanelBackend] = []
        if mode == "http":
            out.append(
                _AiohttpPanelBackend(bduss=bduss, proxy=proxy, timeout=timeout, concurrency=concurrency)
            )
            return out
        if mode == "curl_cffi":
            if _CurlCffiPanelBackend.is_available():
                out.append(_CurlCffiPanelBackend(bduss=bduss, proxy=proxy, timeout=timeout))
            else:
                out.append(
                    _AiohttpPanelBackend(bduss=bduss, proxy=proxy, timeout=timeout, concurrency=concurrency)
                )
            return out
        if mode == "playwright":
            if _PlaywrightPanelBackend.is_available():
                out.append(
                    _PlaywrightPanelBackend(bduss=bduss, proxy=proxy, timeout=timeout, headless=headless)
                )
            else:
                logger.warning("panel_mode=playwright 但未安装 playwright，回退到 HTTP 后端")
                out.append(
                    _AiohttpPanelBackend(bduss=bduss, proxy=proxy, timeout=timeout, concurrency=concurrency)
                )
            return out
        if mode == "selenium":
            if _SeleniumPanelBackend.is_available():
                out.append(
                    _SeleniumPanelBackend(
                        bduss=bduss,
                        proxy=proxy,
                        timeout=timeout,
                        pool_size=driver_pool_size,
                        headless=headless,
                        driver_path=driver_path,
                    )
                )
            else:
                logger.warning("panel_mode=selenium 但未安装 selenium，回退到 HTTP 后端")
                out.append(
                    _AiohttpPanelBackend(bduss=bduss, proxy=proxy, timeout=timeout, concurrency=concurrency)
                )
            return out

        if _CurlCffiPanelBackend.is_available():
            out.append(_CurlCffiPanelBackend(bduss=bduss, proxy=proxy, timeout=timeout))
        else:
            out.append(
                _AiohttpPanelBackend(bduss=bduss, proxy=proxy, timeout=timeout, concurrency=concurrency)
            )
        if _PlaywrightPanelBackend.is_available():
            out.append(
                _PlaywrightPanelBackend(bduss=bduss, proxy=proxy, timeout=timeout, headless=headless)
            )
        if driver_fallback and _SeleniumPanelBackend.is_available():
            out.append(
                _SeleniumPanelBackend(
                    bduss=bduss,
                    proxy=proxy,
                    timeout=timeout,
                    pool_size=driver_pool_size,
                    headless=headless,
                    driver_path=driver_path,
                )
            )
        return out

    @property
    def active_backend_name(self) -> str:
        if not self._backends:
            return "none"
        return self._backends[self._active_index].name

    async def _trigger_human_verify(self, probe_user: str) -> bool:
        """Run one human-in-the-loop verification popup and inject cookies into all backends."""
        now = time.monotonic()
        if now - self._last_verify_attempt < self._recovery_interval:
            return False
        self._last_verify_attempt = now
        try:
            if self._human_verifier is not None:
                cookies = await self._human_verifier(probe_user)
            else:
                cookies = await run_human_verification_popup(
                    bduss=self._bduss,
                    proxy=self._proxy,
                    probe_user=probe_user,
                    timeout=self._verify_timeout,
                    driver_path=self._driver_path,
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning("人工验证流程异常: %s", exc)
            return False
        if not cookies:
            return False
        for backend in self._backends:
            backend.apply_cookies(cookies)
        self._active_index = 0
        self._consecutive_degraded = 0
        self._cooldown_until = 0.0
        return True

    async def fetch(self, user_name: str) -> dict[str, list[str]]:
        if not self._backends:
            return {}
        now = time.monotonic()
        # Circuit breaker open: return fast so forum collection never stalls!
        if now < self._cooldown_until:
            return {}

        # Periodic self-healing probe back to Tier 1 if we previously escalated.
        if self._active_index > 0 and (now - self._escalated_at) >= self._recovery_interval:
            probe_res = await self._backends[0].fetch(user_name)
            if not probe_res.degraded and not probe_res.timed_out:
                logger.info(
                    "/home/get/panel 的 %s 后端已恢复正常，自动回切至第一层",
                    self._backends[0].name,
                )
                self._active_index = 0
                self._consecutive_degraded = 0
                return probe_res.grade
            self._escalated_at = now

        idx = self._active_index
        backend = self._backends[idx]
        res = await backend.fetch(user_name)
        if not res.degraded:
            self._consecutive_degraded = 0
            return res.grade

        retry_backend: _BasePanelBackend | None = None
        async with self._escalate_lock:
            if time.monotonic() < self._cooldown_until:
                return {}
            if self._active_index == idx:
                self._consecutive_degraded += 1
                if self._consecutive_degraded >= self._degrade_threshold:
                    # Try human-in-the-loop verification first when enabled on Tier 1
                    if idx == 0 and self._human_verify:
                        verified = await self._trigger_human_verify(user_name)
                        if verified:
                            retry_backend = self._backends[0]
                    if retry_backend is None:
                        if self._active_index + 1 < len(self._backends):
                            prev_name = self._backends[self._active_index].name
                            self._active_index += 1
                            self._consecutive_degraded = 0
                            self._escalated_at = time.monotonic()
                            retry_backend = self._backends[self._active_index]
                            logger.warning(
                                "/home/get/panel 在 %s 后端连续触发静默降级，自动切换至 %s 后端",
                                prev_name,
                                retry_backend.name,
                            )
                        else:
                            # All tiers exhausted: open short circuit-breaker cooldown and reset to Tier 0 for next probe
                            self._consecutive_degraded = 0
                            self._active_index = 0
                            self._cooldown_until = time.monotonic() + self._cooldown_seconds
                            logger.warning(
                                "/home/get/panel 所有后端均降级或超时，熔断冷却 %.0fs 后自动恢复探测",
                                self._cooldown_seconds,
                            )
            elif self._active_index > idx:
                retry_backend = self._backends[self._active_index]

        if retry_backend is not None:
            retry_res = await retry_backend.fetch(user_name)
            return retry_res.grade
        return res.grade

    async def aclose(self) -> None:
        for backend in self._backends:
            try:
                await backend.aclose()
            except Exception:  # noqa: BLE001
                pass
