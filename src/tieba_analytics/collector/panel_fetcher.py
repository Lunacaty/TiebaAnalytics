"""Three-tier adaptive fetcher for Tieba's `/home/get/panel` endpoint.

Why this exists
---------------
When `/home/get/panel?un=<username>` is accessed repeatedly with a plain Python
HTTP client (`aiohttp`), Tieba's anti-bot layer silently degrades the response
while still returning HTTP 200 and ``no=0``:

    {"no": 0, "error": "成功", "data": {"tb_vip": false, "followed_count": 0}}

Notice that ``data.honor`` is omitted without raising an HTTP or business error.
A real browser (or Chrome-impersonating TLS/HTTP2 client with genuine session
cookies from ``tieba.baidu.com``) continues to receive the full ``data.honor.grade``.

Architecture (lowest memory -> highest compatibility)
-----------------------------------------------------
1. **Tier 1 — Browser-TLS HTTP (`curl_cffi` with ``impersonate="chrome"`` + real
   CookieJar + ``tieba.baidu.com`` warmup)**, falling back to `aiohttp` with a
   real CookieJar if `curl_cffi` is not installed. Uses ~5-15 MB RAM.
2. **Tier 2 — Single Headless Chromium via Playwright (`page.evaluate(fetch)`)**:
   One headless browser + one origin tab with images/CSS/fonts blocked. Executes
   concurrent same-origin ``fetch('/home/get/panel?un=...')`` calls inside the
   real Chromium network stack (~80-120 MB RAM total, 10-20x lighter than
   spawning multiple ChromeDriver processes).
3. **Tier 3 — Selenium / ChromeDriver fallback**:
   Bounded pool of ChromeDriver instances (default 1-2) running on a worker
   thread pool, preferring in-page ``execute_async_script(fetch(...))`` and
   falling back to ``driver.get()`` + ``<pre>`` JSON extraction.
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
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

logger = logging.getLogger(__name__)

_PANEL_URL = "https://tieba.baidu.com/home/get/panel"
_ORIGIN_URL = "https://tieba.baidu.com/"
_DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _permissive_ssl_context() -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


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
        return False  # Explicit business error (e.g. user not found / 1130025), not degradation
    data = payload.get("data")
    if not isinstance(data, dict):
        return True
    if "honor" in data:
        return False
    # Degraded stub contains only tb_vip / followed_count (<= 2 keys, no honor/id/name)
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


class _BasePanelBackend:
    name: str = "base"

    async def fetch(self, user_name: str) -> PanelFetchResult:
        raise NotImplementedError

    async def aclose(self) -> None:
        return None


class _AiohttpPanelBackend(_BasePanelBackend):
    """Lightweight aiohttp backend with a real CookieJar and one-time warmup."""

    name = "aiohttp"

    def __init__(
        self,
        *,
        bduss: str = "",
        proxy: str | None = None,
        timeout: float = 15.0,
        concurrency: int = 6,
    ) -> None:
        self._bduss = bduss
        self._proxy = proxy
        self._timeout = timeout
        self._concurrency = concurrency
        self._session: Any = None
        self._warmed = False
        self._warmup_lock = asyncio.Lock()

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
            # Use a real CookieJar (not DummyCookieJar) so BAIDUID / BAIDUID_BFESS persist.
            self._session = aiohttp.ClientSession(
                connector=conn,
                cookie_jar=aiohttp.CookieJar(unsafe=True),
                trust_env=False,
            )
            self._warmed = False
        return self._session

    async def _ensure_warmup(self, session: Any) -> None:
        if self._warmed:
            return
        async with self._warmup_lock:
            if self._warmed:
                return
            import aiohttp

            headers = {
                "User-Agent": _DEFAULT_UA,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            }
            if self._bduss:
                headers["Cookie"] = f"BDUSS={self._bduss}"
            try:
                async with session.get(
                    _ORIGIN_URL,
                    headers=headers,
                    proxy=self._proxy,
                    timeout=aiohttp.ClientTimeout(total=min(self._timeout, 10.0)),
                ) as resp:
                    await resp.read()
            except Exception as exc:  # noqa: BLE001
                logger.debug("aiohttp panel warmup failed (non-fatal): %s", exc)
            self._warmed = True

    async def fetch(self, user_name: str) -> PanelFetchResult:
        import aiohttp

        session = self._ensure_session()
        await self._ensure_warmup(session)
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
        if self._bduss:
            headers["Cookie"] = f"BDUSS={self._bduss}"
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
    """Tier 1 backend: curl_cffi Chrome TLS/HTTP2 impersonation + persistent cookies."""

    name = "curl_cffi"

    def __init__(
        self,
        *,
        bduss: str = "",
        proxy: str | None = None,
        timeout: float = 15.0,
        impersonate: str = "chrome",
    ) -> None:
        self._bduss = bduss
        self._proxy = proxy
        self._timeout = timeout
        self._impersonate = impersonate
        self._session: Any = None
        self._warmed = False
        self._warmup_lock = asyncio.Lock()

    @staticmethod
    def is_available() -> bool:
        try:
            import curl_cffi.requests  # noqa: F401
            return True
        except Exception:  # noqa: BLE001
            return False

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
            self._warmed = False
        return self._session

    async def _ensure_warmup(self, session: Any) -> None:
        if self._warmed:
            return
        async with self._warmup_lock:
            if self._warmed:
                return
            try:
                await session.get(
                    _ORIGIN_URL,
                    headers={
                        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                    },
                    timeout=min(self._timeout, 10.0),
                )
            except Exception as exc:  # noqa: BLE001
                logger.debug("curl_cffi panel warmup failed (non-fatal): %s", exc)
            self._warmed = True

    async def fetch(self, user_name: str) -> PanelFetchResult:
        session = self._ensure_session()
        await self._ensure_warmup(session)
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
                resp = await session.get(
                    _PANEL_URL,
                    params={"un": user_name},
                    headers=headers,
                    timeout=self._timeout,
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
    """Tier 2 backend: single headless Chromium + concurrent in-page fetch()."""

    name = "playwright"

    def __init__(
        self,
        *,
        bduss: str = "",
        proxy: str | None = None,
        timeout: float = 15.0,
        headless: bool = True,
    ) -> None:
        self._bduss = bduss
        self._proxy = proxy
        self._timeout = timeout
        self._headless = headless
        self._pw: Any = None
        self._browser: Any = None
        self._context: Any = None
        self._page: Any = None
        self._init_lock = asyncio.Lock()
        self._reloaded_once = False

    @staticmethod
    def is_available() -> bool:
        try:
            import playwright.async_api  # noqa: F401
            return True
        except Exception:  # noqa: BLE001
            return False

    async def _ensure_page(self) -> Any:
        if self._page is not None and not self._page.is_closed():
            return self._page
        async with self._init_lock:
            if self._page is not None and not self._page.is_closed():
                return self._page
            from playwright.async_api import async_playwright

            self._pw = await async_playwright().start()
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
            self._browser = await self._pw.chromium.launch(**launch_kwargs)
            self._context = await self._browser.new_context(
                user_agent=_DEFAULT_UA,
                locale="zh-CN",
                ignore_https_errors=True,
            )
            if self._bduss:
                await self._context.add_cookies(
                    [
                        {
                            "name": "BDUSS",
                            "value": self._bduss,
                            "domain": ".baidu.com",
                            "path": "/",
                        }
                    ]
                )
            page = await self._context.new_page()

            # Block heavy static assets so the single origin tab uses minimal RAM & bandwidth.
            async def _block_assets(route: Any) -> None:
                if route.request.resource_type in ("image", "media", "font", "stylesheet"):
                    await route.abort()
                else:
                    await route.continue_()

            await page.route("**/*", _block_assets)
            await page.goto(
                _ORIGIN_URL,
                wait_until="domcontentloaded",
                timeout=int(max(self._timeout, 15.0) * 1000),
            )
            self._page = page
            return self._page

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
            if degraded and not self._reloaded_once:
                # Refresh origin session cookies once if degraded
                self._reloaded_once = True
                try:
                    await page.reload(wait_until="domcontentloaded", timeout=15000)
                    res = await asyncio.wait_for(
                        self._in_page_fetch(page, user_name),
                        timeout=self._timeout,
                    )
                    payload = (res or {}).get("json")
                    degraded = is_degraded_panel_payload(payload)
                except Exception:  # noqa: BLE001
                    pass
            return PanelFetchResult(
                grade=parse_honor_grade(payload),
                degraded=degraded,
                backend=self.name,
                raw_ok=not degraded,
            )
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
                    await getattr(obj, method)()
                except Exception:  # noqa: BLE001
                    pass
        self._page = None
        self._context = None
        self._browser = None
        self._pw = None


class _SeleniumPanelBackend(_BasePanelBackend):
    """Tier 3 fallback: bounded ChromeDriver pool using in-page fetch() + driver.get() fallback."""

    name = "selenium"

    def __init__(
        self,
        *,
        bduss: str = "",
        proxy: str | None = None,
        timeout: float = 15.0,
        pool_size: int = 1,
        headless: bool = True,
        driver_path: str | None = None,
    ) -> None:
        self._bduss = bduss
        self._proxy = proxy
        self._timeout = timeout
        self._pool_size = max(1, int(pool_size))
        self._headless = headless
        self._driver_path = driver_path or os.getenv("CHROME_DRIVER_PATH") or None
        self._executor: ThreadPoolExecutor | None = None
        self._drivers: asyncio.Queue[Any] | None = None
        self._created_drivers: list[Any] = []
        self._init_lock = asyncio.Lock()

    @staticmethod
    def is_available() -> bool:
        try:
            import selenium.webdriver  # noqa: F401
            return True
        except Exception:  # noqa: BLE001
            return False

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
        driver.set_page_load_timeout(max(self._timeout, 15.0))
        driver.set_script_timeout(max(self._timeout, 15.0))
        driver.get(_ORIGIN_URL)
        if self._bduss:
            try:
                driver.add_cookie(
                    {"name": "BDUSS", "value": self._bduss, "domain": ".baidu.com", "path": "/"}
                )
            except Exception as exc:  # noqa: BLE001
                logger.debug("selenium add_cookie failed: %s", exc)
        return driver

    async def _ensure_pool(self) -> None:
        if self._drivers is not None:
            return
        async with self._init_lock:
            if self._drivers is not None:
                return
            self._executor = ThreadPoolExecutor(max_workers=self._pool_size, thread_name_prefix="panel-driver")
            self._drivers = asyncio.Queue()
            loop = asyncio.get_running_loop()
            for _ in range(self._pool_size):
                drv = await loop.run_in_executor(self._executor, self._create_one_driver)
                self._created_drivers.append(drv)
                await self._drivers.put(drv)

    def _fetch_sync(self, driver: Any, user_name: str) -> Any:
        # Prefer in-page fetch() so we don't pay full page navigation cost per user.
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

        # Classic ChromeDriver fallback (matches legacy untitled behavior): navigate and read <pre>.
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
            await self._ensure_pool()
            assert self._drivers is not None and self._executor is not None
            driver = await self._drivers.get()
            try:
                loop = asyncio.get_running_loop()
                payload = await asyncio.wait_for(
                    loop.run_in_executor(self._executor, self._fetch_sync, driver, user_name),
                    timeout=self._timeout + 5.0,
                )
            finally:
                await self._drivers.put(driver)
            degraded = is_degraded_panel_payload(payload)
            return PanelFetchResult(
                grade=parse_honor_grade(payload),
                degraded=degraded,
                backend=self.name,
                raw_ok=not degraded,
            )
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
                    await asyncio.get_running_loop().run_in_executor(executor, drv.quit)
                else:
                    drv.quit()
            except Exception:  # noqa: BLE001
                pass
        if executor is not None:
            executor.shutdown(wait=False)


class PanelFetcher:
    """Cascading 3-tier orchestrator for `/home/get/panel`.

    Automatically detects silent degradation (``{"no":0,"data":{"tb_vip":...,"followed_count":...}}``)
    and promotes to the next available tier:
        Tier 1 (`curl_cffi` or `aiohttp`) -> Tier 2 (`playwright`) -> Tier 3 (`selenium`)
    """

    def __init__(
        self,
        *,
        mode: str = "auto",
        bduss: str = "",
        proxy: str | None = None,
        timeout: float = 15.0,
        concurrency: int = 6,
        driver_fallback: bool = True,
        driver_pool_size: int = 1,
        headless: bool = True,
        driver_path: str | None = None,
        degrade_threshold: int = 2,
        backends: list[_BasePanelBackend] | None = None,
    ) -> None:
        self.mode = (mode or "auto").strip().lower()
        self._degrade_threshold = max(1, int(degrade_threshold))
        self._active_index = 0
        self._consecutive_degraded = 0
        self._escalate_lock = asyncio.Lock()

        if backends is not None:
            self._backends: list[_BasePanelBackend] = list(backends)
        else:
            self._backends = self._build_backends(
                mode=self.mode,
                bduss=bduss,
                proxy=proxy,
                timeout=timeout,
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

        # Default "auto" cascade: Tier 1 (curl_cffi -> aiohttp) -> Tier 2 (playwright) -> Tier 3 (selenium)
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

    async def fetch(self, user_name: str) -> dict[str, list[str]]:
        if not self._backends:
            return {}
        idx = self._active_index
        backend = self._backends[idx]
        res = await backend.fetch(user_name)
        if not res.degraded:
            self._consecutive_degraded = 0
            return res.grade

        # Current tier returned a degraded stub: count & escalate if another tier exists.
        next_backend: _BasePanelBackend | None = None
        async with self._escalate_lock:
            if self._active_index == idx:
                self._consecutive_degraded += 1
                if (
                    self._consecutive_degraded >= self._degrade_threshold
                    and self._active_index + 1 < len(self._backends)
                ):
                    prev_name = self._backends[self._active_index].name
                    self._active_index += 1
                    self._consecutive_degraded = 0
                    next_backend = self._backends[self._active_index]
                    logger.warning(
                        "/home/get/panel 在 %s 后端连续触发静默降级，自动切换至 %s 后端",
                        prev_name,
                        next_backend.name,
                    )
            elif self._active_index > idx:
                next_backend = self._backends[self._active_index]

        if next_backend is not None:
            retry_res = await next_backend.fetch(user_name)
            return retry_res.grade
        return res.grade

    async def aclose(self) -> None:
        for backend in self._backends:
            try:
                await backend.aclose()
            except Exception:  # noqa: BLE001
                pass
