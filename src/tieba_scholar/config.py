"""Application configuration loaded from environment variables and optional .env files."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def load_dotenv(dotenv_path: str | Path = ".env") -> None:
    """Load simple KEY=VALUE pairs from a .env file without overriding existing env vars."""
    path = Path(dotenv_path)
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


@dataclass(slots=True)
class TiebaConfig:
    bduss: str = ""
    stoken: str = ""
    max_concurrency: int = 12
    rate_limit_per_sec: float = 8.0
    request_timeout: float = 15.0
    max_retries: int = 3
    retry_base_delay: float = 0.6
    proxy: str | None = None


@dataclass(slots=True)
class LLMConfig:
    provider: str = "openai_compatible"  # "openai_compatible" | "gemini" | "offline"
    api_key: str = ""
    base_url: str = "https://api.openai.com/v1"
    model: str = "gpt-4o-mini"
    temperature: float = 0.2
    timeout: float = 60.0

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key) and self.provider != "offline"


@dataclass(slots=True)
class AppConfig:
    tieba: TiebaConfig = field(default_factory=TiebaConfig)
    llm: LLMConfig = field(default_factory=LLMConfig)
    db_path: Path = Path("data/tieba_scholar.db")
    output_dir: Path = Path("outputs")

    @classmethod
    def from_env(cls, dotenv_path: str | Path = ".env") -> "AppConfig":
        load_dotenv(dotenv_path)
        bduss = os.getenv("TIEBA_BDUSS") or os.getenv("BDUSS", "")
        stoken = os.getenv("TIEBA_STOKEN") or os.getenv("STOKEN", "")
        return cls(
            tieba=TiebaConfig(
                bduss=bduss,
                stoken=stoken,
                max_concurrency=int(os.getenv("TIEBA_MAX_CONCURRENCY", "12")),
                rate_limit_per_sec=float(os.getenv("TIEBA_RATE_LIMIT_PER_SEC", "8.0")),
                request_timeout=float(os.getenv("TIEBA_REQUEST_TIMEOUT", "15.0")),
                max_retries=int(os.getenv("TIEBA_MAX_RETRIES", "3")),
                proxy=os.getenv("TIEBA_PROXY") or None,
            ),
            llm=LLMConfig(
                provider=os.getenv("LLM_PROVIDER", "openai_compatible"),
                api_key=os.getenv("LLM_API_KEY", ""),
                base_url=os.getenv("LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/"),
                model=os.getenv("LLM_MODEL", "gpt-4o-mini"),
                temperature=float(os.getenv("LLM_TEMPERATURE", "0.2")),
                timeout=float(os.getenv("LLM_TIMEOUT", "60.0")),
            ),
            db_path=Path(os.getenv("TIEBA_DB_PATH", "data/tieba_scholar.db")),
            output_dir=Path(os.getenv("TIEBA_OUTPUT_DIR", "outputs")),
        )
