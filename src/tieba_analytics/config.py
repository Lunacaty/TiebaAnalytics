"""Application configuration loaded from environment variables and optional .env files."""

from __future__ import annotations

import math
import os
import re
import warnings
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

# Sampling caps (statistics must never silently drop the tail; exceed -> uniform sample).
DEFAULT_SAMPLE_CAP = 7000
# Tieba member-list pagination hard limit (~500 pages * 24 members).
MAX_MEMBER_SAMPLES = 12000
MAX_MEMBER_PAGES = 500


def load_dotenv(dotenv_path: str | Path = ".env") -> None:
    """Load simple KEY=VALUE pairs from a .env file without overriding existing env vars."""
    path = Path(dotenv_path)
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        # "export KEY=1" and "export\tKEY=1" are both valid shell prefixes.
        line = re.sub(r"^export\s+", "", line, count=1, flags=re.IGNORECASE)
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key:
            continue
        if value and value[0] in ("'", '"'):
            quote = value[0]
            body = value[1:]
            if quote == "'":
                # M-09: 单引号是字面量语义（POSIX shell 约定），不处理反斜杠
                # 转义——否则 Windows 路径 'C:\\Users\\foo' 会被静默改写。
                end = body.find("'")
                value = body if end == -1 else body[:end]
            else:
                decoded: list[str] = []
                index = 0
                while index < len(body):
                    char = body[index]
                    if char == "\\" and index + 1 < len(body) and body[index + 1] in ("\\", quote):
                        decoded.append(body[index + 1])
                        index += 2
                        continue
                    if char == quote:
                        break
                    decoded.append(char)
                    index += 1
                value = "".join(decoded)
        else:
            # Inline comment only for unquoted values.
            for marker in (" #", "\t#"):
                if marker in value:
                    value = value.split(marker, 1)[0].strip()
        if key and key not in os.environ:
            os.environ[key] = value


def _env_str(name: str, default: str = "") -> str:
    value = os.getenv(name)
    if value is None:
        return default
    value = value.strip()
    return value if value else default


# Renamed from TIEBA_SCHOLAR_API_TOKEN; the old name still works but warns.
LEGACY_API_TOKEN_ENV = "TIEBA_SCHOLAR_API_TOKEN"


def _env_str_deprecated(name: str, legacy: str, default: str = "") -> str:
    """Read ``name``, falling back to the deprecated ``legacy`` variable."""
    value = _env_str(name, "")
    if value:
        return value
    legacy_value = _env_str(legacy, "")
    if legacy_value:
        warnings.warn(
            f"{legacy} 已弃用，请改用 {name}；旧名称将在后续版本移除。",
            DeprecationWarning,
            stacklevel=2,
        )
    return legacy_value or default


def _env_int(name: str, default: int, *, minimum: int | None = None, maximum: int | None = None) -> int:
    raw = _env_str(name, str(default))
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = default
    # M-08: 越界（而非仅 NaN/垃圾值）一律回退默认值，与 .env.example 的
    # “越界回退默认”契约及 LLMConfig 行为一致；截断会让 TIEBA_REQUEST_TIMEOUT=0
    # 变成 1.0 秒、TIEBA_RATE_LIMIT_PER_SEC=0 变成 0.1（10 请求/秒）。
    if minimum is not None and value < minimum:
        return default
    if maximum is not None and value > maximum:
        return default
    return value


def _env_float(name: str, default: float, *, minimum: float | None = None) -> float:
    raw = _env_str(name, str(default))
    try:
        value = float(raw)
    except (TypeError, ValueError):
        value = default
    if not math.isfinite(value):
        value = default
    if minimum is not None and value < minimum:
        return default
    return value


def _finite_float(value: Any, default: float, *, minimum: float | None = None) -> float:
    """Coerce a value to a finite float, falling back on NaN/inf/garbage/out-of-range."""
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        parsed = default
    if not math.isfinite(parsed):
        parsed = default
    if minimum is not None and parsed < minimum:
        parsed = default
    return parsed


def _finite_int(value: Any, default: int, *, minimum: int | None = None) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError):
        parsed = default
    if minimum is not None and parsed < minimum:
        parsed = default
    return parsed


@dataclass(slots=True)
class TiebaConfig:
    # 凭据字段不进 repr：日志/堆栈中的 dataclass 打印曾会明文泄露凭证。
    bduss: str = field(default="", repr=False)
    stoken: str = field(default="", repr=False)
    max_concurrency: int = 32
    rate_limit_per_sec: float = 40.0
    panel_max_concurrency: int = 6
    panel_rate_limit_per_sec: float = 6.0
    panel_mode: str = "auto"  # "auto" | "http" | "curl_cffi" | "playwright" | "selenium"
    panel_driver_fallback: bool = True
    panel_driver_pool_size: int = 1
    panel_headless: bool = True
    panel_driver_path: str | None = None
    panel_human_verify: bool = True
    panel_verify_timeout: float = 180.0
    panel_timeout: float = 20.0
    panel_cooldown_seconds: float = 45.0
    panel_recovery_interval: float = 90.0
    request_timeout: float = 15.0
    max_retries: int = 3
    retry_base_delay: float = 0.6
    proxy: str | None = field(default=None, repr=False)
    # 贴吧是国内站点，直连通常更快也更稳。开这个开关会忽略 proxy，
    # 用于「代理只对境外站有意义」的机器。
    proxy_bypass: bool = False

    def __post_init__(self) -> None:
        # Credentials read from .env routinely carry a trailing newline; an
        # unstripped token fails authentication with a confusing upstream error.
        self.bduss = str(self.bduss or "").strip()
        self.stoken = str(self.stoken or "").strip()
        # 空白 proxy 归一化为 None（而非空串），与“未配置代理”语义一致。
        self.proxy = (str(self.proxy).strip() if self.proxy is not None else "") or None
        self.proxy_bypass = bool(self.proxy_bypass)
        if self.proxy_bypass:
            # bypass 时不给客户端任何代理，确保真的直连。
            self.proxy = None
        # NaN/inf would hang the rate limiter or the retry backoff, so every
        # numeric field is coerced to a finite value and falls back to default.
        # 0 表示「不限制」：速率与并发都由用户按网络情况自行决定。
        # 0 会被下游解释为「跳过令牌桶 / 不建信号量」，不再有隐式下限。
        self.max_concurrency = _finite_int(self.max_concurrency, 32, minimum=0)
        self.rate_limit_per_sec = _finite_float(self.rate_limit_per_sec, 40.0, minimum=0.0)
        self.panel_max_concurrency = _finite_int(self.panel_max_concurrency, 6, minimum=0)
        self.panel_rate_limit_per_sec = _finite_float(self.panel_rate_limit_per_sec, 6.0, minimum=0.0)
        mode = str(self.panel_mode or "auto").strip().lower()
        if mode not in {"auto", "http", "curl_cffi", "playwright", "selenium"}:
            mode = "auto"
        self.panel_mode = mode
        self.panel_driver_fallback = bool(self.panel_driver_fallback)
        self.panel_driver_pool_size = _finite_int(self.panel_driver_pool_size, 1, minimum=1)
        self.panel_headless = bool(self.panel_headless)
        self.panel_driver_path = (
            str(self.panel_driver_path).strip() if self.panel_driver_path is not None else ""
        ) or None
        self.panel_human_verify = bool(self.panel_human_verify)
        self.panel_verify_timeout = _finite_float(self.panel_verify_timeout, 180.0, minimum=15.0)
        self.panel_timeout = _finite_float(self.panel_timeout, 20.0, minimum=3.0)
        self.panel_cooldown_seconds = _finite_float(self.panel_cooldown_seconds, 45.0, minimum=1.0)
        self.panel_recovery_interval = _finite_float(self.panel_recovery_interval, 90.0, minimum=5.0)
        self.request_timeout = _finite_float(self.request_timeout, 15.0, minimum=1.0)
        self.max_retries = _finite_int(self.max_retries, 3, minimum=0)
        self.retry_base_delay = _finite_float(self.retry_base_delay, 0.6, minimum=0.0)


def _is_openai_default(url: str) -> bool:
    """True only for the real OpenAI host, never for a proxy path containing it."""
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return False
    return host == "api.openai.com"


_SUPPORTED_PROVIDERS = frozenset({"openai_compatible", "gemini", "ollama", "offline"})


@dataclass(slots=True)
class LLMConfig:
    provider: str = "openai_compatible"  # "openai_compatible" | "gemini" | "ollama" | "offline"
    api_key: str = field(default="", repr=False)
    base_url: str = "https://api.openai.com/v1"
    model: str = "gpt-4o-mini"
    temperature: float = 0.2
    timeout: float = 60.0

    def __post_init__(self) -> None:
        self.provider = (self.provider or "").strip().lower()
        # An unknown provider used to fall through to the OpenAI branch yet still
        # report is_configured=True, so a typo in .env quietly called the wrong API.
        if self.provider not in _SUPPORTED_PROVIDERS:
            raise ValueError(
                f"未知的 LLM_PROVIDER: {self.provider!r}（可选: {sorted(_SUPPORTED_PROVIDERS)}）"
            )
        self.api_key = (self.api_key or "").strip()
        self.model = (self.model or "").strip() or "gpt-4o-mini"
        base = (self.base_url or "").strip()
        try:
            temperature = float(self.temperature)
        except (TypeError, ValueError):
            temperature = 0.2
        if not math.isfinite(temperature) or temperature < 0 or temperature > 2.0:
            # L-03: OpenAI/Gemini 的 temperature 合法上限为 2.0，越界回退默认。
            temperature = 0.2
        self.temperature = temperature
        try:
            timeout = float(self.timeout)
        except (TypeError, ValueError):
            timeout = 60.0
        if not math.isfinite(timeout) or timeout <= 0:
            timeout = 60.0
        self.timeout = timeout
        if self.provider == "ollama":
            if not base or _is_openai_default(base):
                base = "http://localhost:11434/v1"
            if self.model == "gpt-4o-mini":
                self.model = "llama3.1"
        elif self.provider == "gemini":
            if not base or _is_openai_default(base):
                base = "https://generativelanguage.googleapis.com/v1beta"
            if self.model == "gpt-4o-mini":
                self.model = "gemini-2.5-flash"
        elif not base:
            base = "https://api.openai.com/v1"
        self.base_url = base.rstrip("/")

    @property
    def is_configured(self) -> bool:
        if self.provider == "offline":
            return False
        if self.api_key:
            return True
        # Local providers (Ollama / loopback OpenAI-compatible) need no key.
        if self.provider == "ollama":
            return True
        try:
            host = (urlparse(self.base_url).hostname or "").lower()
        except ValueError:
            host = ""
        return host in {"localhost", "127.0.0.1", "0.0.0.0", "::1"}


@dataclass(slots=True)
class AppConfig:
    tieba: TiebaConfig = field(default_factory=TiebaConfig)
    llm: LLMConfig = field(default_factory=LLMConfig)
    db_path: Path = Path("data/tieba_analytics.db")
    output_dir: Path = Path("outputs")
    api_token: str = field(default="", repr=False)

    def __post_init__(self) -> None:
        # Callers (and tests) construct AppConfig directly with str paths; without
        # this every db_path operation raised on a plain string.
        self.db_path = Path(self.db_path)
        self.output_dir = Path(self.output_dir)
        self.api_token = str(self.api_token or "").strip()

    @classmethod
    def from_env(cls, dotenv_path: str | Path = ".env") -> "AppConfig":
        load_dotenv(dotenv_path)
        bduss = _env_str("TIEBA_BDUSS") or _env_str("BDUSS")
        stoken = _env_str("TIEBA_STOKEN") or _env_str("STOKEN")
        provider = _env_str("LLM_PROVIDER", "openai_compatible").strip().lower()
        base_url = _env_str("LLM_BASE_URL", "")
        if not base_url:
            if provider == "gemini":
                base_url = "https://generativelanguage.googleapis.com/v1beta"
            elif provider == "ollama":
                base_url = "http://localhost:11434/v1"
            else:
                base_url = "https://api.openai.com/v1"
        return cls(
            tieba=TiebaConfig(
                bduss=bduss,
                stoken=stoken,
                max_concurrency=_env_int("TIEBA_MAX_CONCURRENCY", 32, minimum=0),
                rate_limit_per_sec=_env_float("TIEBA_RATE_LIMIT_PER_SEC", 40.0, minimum=0.0),
                panel_max_concurrency=_env_int("TIEBA_PANEL_MAX_CONCURRENCY", 6, minimum=0),
                panel_rate_limit_per_sec=_env_float("TIEBA_PANEL_RATE_LIMIT_PER_SEC", 6.0, minimum=0.0),
                panel_mode=_env_str("TIEBA_PANEL_MODE", "auto"),
                panel_driver_fallback=_env_str("TIEBA_PANEL_DRIVER_FALLBACK", "1").strip().lower()
                not in {"0", "false", "no", "off"},
                panel_driver_pool_size=_env_int("TIEBA_PANEL_DRIVER_POOL_SIZE", 1, minimum=1),
                panel_headless=_env_str("TIEBA_PANEL_HEADLESS", "1").strip().lower()
                not in {"0", "false", "no", "off"},
                panel_driver_path=_env_str("TIEBA_PANEL_DRIVER_PATH") or _env_str("CHROME_DRIVER_PATH") or None,
                panel_human_verify=_env_str("TIEBA_PANEL_HUMAN_VERIFY", "1").strip().lower()
                not in {"0", "false", "no", "off"},
                panel_verify_timeout=_env_float("TIEBA_PANEL_VERIFY_TIMEOUT", 180.0, minimum=15.0),
                panel_timeout=_env_float("TIEBA_PANEL_TIMEOUT", 20.0, minimum=3.0),
                panel_cooldown_seconds=_env_float("TIEBA_PANEL_COOLDOWN_SECONDS", 45.0, minimum=1.0),
                panel_recovery_interval=_env_float("TIEBA_PANEL_RECOVERY_INTERVAL", 90.0, minimum=5.0),
                request_timeout=_env_float("TIEBA_REQUEST_TIMEOUT", 15.0, minimum=1.0),
                max_retries=_env_int("TIEBA_MAX_RETRIES", 3, minimum=0),
                retry_base_delay=_env_float("TIEBA_RETRY_BASE_DELAY", 0.6, minimum=0.0),
                proxy=_env_str("TIEBA_PROXY") or None,
                proxy_bypass=_env_str("TIEBA_PROXY_BYPASS").strip().lower()
                in {"1", "true", "yes", "on"},
            ),
            llm=LLMConfig(
                provider=provider,
                api_key=_env_str("LLM_API_KEY"),
                base_url=base_url.rstrip("/"),
                model=_env_str("LLM_MODEL", "gpt-4o-mini"),
                # 越界值不在入口截断：统一交由 LLMConfig.__post_init__ 校验并
                # 回退默认值，与直接构造 LLMConfig 的语义保持一致（否则误配
                # LLM_TIMEOUT=0 会变成 1.0 秒超时而非回退 60 秒）。
                temperature=_env_float("LLM_TEMPERATURE", 0.2),
                timeout=_env_float("LLM_TIMEOUT", 60.0),
            ),
            db_path=Path(_env_str("TIEBA_DB_PATH", "data/tieba_analytics.db")),
            output_dir=Path(_env_str("TIEBA_OUTPUT_DIR", "outputs")),
            api_token=_env_str_deprecated(
                "TIEBA_ANALYTICS_API_TOKEN", LEGACY_API_TOKEN_ENV
            ),
        )
