"""Runtime settings, loaded from environment variables (and a local .env file if present)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent

load_dotenv(PROJECT_ROOT / ".env", override=False)


def _env(name: str, default: str = "") -> str:
    value = os.environ.get(name)
    return value.strip() if value is not None and value.strip() != "" else default


def _env_int(name: str, default: int) -> int:
    raw = _env(name)
    try:
        return int(raw) if raw else default
    except ValueError:
        raise SystemExit(f"Environment variable {name} must be an integer, got {raw!r}")


def _env_float(name: str, default: float) -> float:
    raw = _env(name)
    try:
        return float(raw) if raw else default
    except ValueError:
        raise SystemExit(f"Environment variable {name} must be a number, got {raw!r}")


def _env_bool(name: str, default: bool) -> bool:
    raw = _env(name).lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on", "y"}


def _env_list(name: str) -> list[str]:
    return [part.strip() for part in _env(name).replace(";", ",").split(",") if part.strip()]


@dataclass
class Settings:
    # Screening: free keyword scorer by default; Claude only when USE_CLAUDE=true.
    use_claude: bool = field(default_factory=lambda: _env_bool("USE_CLAUDE", False))

    # Claude (optional)
    anthropic_api_key: str = field(default_factory=lambda: _env("ANTHROPIC_API_KEY"))
    claude_model: str = field(default_factory=lambda: _env("CLAUDE_MODEL", "claude-sonnet-4-6"))
    claude_batch_size: int = field(default_factory=lambda: _env_int("CLAUDE_BATCH_SIZE", 15))
    claude_max_concurrency: int = field(default_factory=lambda: _env_int("CLAUDE_MAX_CONCURRENCY", 3))
    max_candidates_per_run: int = field(default_factory=lambda: _env_int("MAX_CANDIDATES_PER_RUN", 400))

    # Scoring thresholds
    min_score: int = field(default_factory=lambda: _env_int("MIN_RELEVANCE_SCORE", 6))
    high_priority_score: int = field(default_factory=lambda: _env_int("HIGH_PRIORITY_SCORE", 8))

    # Scraping
    portals_file: Path = field(
        default_factory=lambda: Path(_env("PORTALS_FILE", str(PROJECT_ROOT / "portals.yaml")))
    )
    db_path: Path = field(default_factory=lambda: Path(_env("DB_PATH", str(PROJECT_ROOT / "tenders.db"))))
    scrape_concurrency: int = field(default_factory=lambda: _env_int("SCRAPE_CONCURRENCY", 8))
    browser_concurrency: int = field(default_factory=lambda: _env_int("BROWSER_CONCURRENCY", 2))
    request_timeout: float = field(default_factory=lambda: _env_float("REQUEST_TIMEOUT", 45.0))
    portal_timeout: float = field(default_factory=lambda: _env_float("PORTAL_TIMEOUT", 420.0))
    default_max_pages: int = field(default_factory=lambda: _env_int("MAX_PAGES_PER_PORTAL", 15))
    max_detail_fetches: int = field(default_factory=lambda: _env_int("MAX_DETAIL_FETCHES_PER_PORTAL", 40))
    playwright_enabled: bool = field(default_factory=lambda: _env_bool("PLAYWRIGHT_ENABLED", True))
    user_agent: str = field(
        default_factory=lambda: _env(
            "SCRAPER_USER_AGENT",
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/131.0 Safari/537.36",
        )
    )

    # Daily web page
    site_dir: Path = field(default_factory=lambda: Path(_env("SITE_DIR", str(PROJECT_ROOT / "site"))))
    site_days: int = field(default_factory=lambda: _env_int("SITE_DAYS", 30))
    site_url: str = field(default_factory=lambda: _env("SITE_URL"))

    # Email (optional)
    email_enabled: bool = field(default_factory=lambda: _env_bool("EMAIL_ENABLED", False))
    email_provider: str = field(default_factory=lambda: _env("EMAIL_PROVIDER", "smtp").lower())
    email_from: str = field(default_factory=lambda: _env("EMAIL_FROM"))
    email_to: list[str] = field(default_factory=lambda: _env_list("EMAIL_TO"))
    email_subject_prefix: str = field(
        default_factory=lambda: _env("EMAIL_SUBJECT_PREFIX", "India IT & AI Tenders")
    )
    send_empty_digest: bool = field(default_factory=lambda: _env_bool("SEND_EMPTY_DIGEST", True))
    smtp_host: str = field(default_factory=lambda: _env("SMTP_HOST"))
    smtp_port: int = field(default_factory=lambda: _env_int("SMTP_PORT", 587))
    smtp_user: str = field(default_factory=lambda: _env("SMTP_USER"))
    smtp_password: str = field(default_factory=lambda: _env("SMTP_PASSWORD"))
    smtp_security: str = field(default_factory=lambda: _env("SMTP_SECURITY", "starttls").lower())
    resend_api_key: str = field(default_factory=lambda: _env("RESEND_API_KEY"))

    log_level: str = field(default_factory=lambda: _env("LOG_LEVEL", "INFO").upper())

    def validate_for_classification(self) -> None:
        if not self.anthropic_api_key:
            raise SystemExit("USE_CLAUDE=true but ANTHROPIC_API_KEY is not set. Add the key or set USE_CLAUDE=false.")

    def validate_for_email(self) -> None:
        if not self.email_to:
            raise SystemExit("EMAIL_TO is not set (comma-separated list of recipients).")
        if not self.email_from:
            raise SystemExit("EMAIL_FROM is not set.")
        if self.email_provider == "smtp":
            missing = [n for n, v in (("SMTP_HOST", self.smtp_host),) if not v]
            if missing:
                raise SystemExit(f"Missing SMTP settings: {', '.join(missing)}")
            if self.smtp_security not in {"starttls", "ssl", "none"}:
                raise SystemExit("SMTP_SECURITY must be one of: starttls, ssl, none")
        elif self.email_provider == "resend":
            if not self.resend_api_key:
                raise SystemExit("RESEND_API_KEY is not set but EMAIL_PROVIDER=resend.")
        else:
            raise SystemExit("EMAIL_PROVIDER must be 'smtp' or 'resend'.")


def get_settings() -> Settings:
    return Settings()
