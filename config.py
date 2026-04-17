from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


BASE_DIR = Path(__file__).resolve().parent


class Settings(BaseSettings):
    """Application settings loaded from environment variables and `.env`."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "RecruitMCP"
    environment: str = "development"
    log_level: str = "INFO"
    timezone: str = "Asia/Shanghai"

    data_dir: Path = Field(default_factory=lambda: BASE_DIR / "data")
    generated_dir: Path = Field(default_factory=lambda: BASE_DIR / "data" / "generated")
    reports_dir: Path = Field(default_factory=lambda: BASE_DIR / "data" / "generated" / "reports")
    offers_dir: Path = Field(default_factory=lambda: BASE_DIR / "data" / "generated" / "offers")
    emails_dir: Path = Field(default_factory=lambda: BASE_DIR / "data" / "generated" / "emails")
    resumes_dir: Path = Field(default_factory=lambda: BASE_DIR / "data" / "resumes")
    email_template_dir: Path = Field(default_factory=lambda: BASE_DIR / "data" / "email_templates")
    logs_dir: Path = Field(default_factory=lambda: BASE_DIR / "data" / "logs")

    database_url: str = Field(
        default_factory=lambda: f"sqlite+aiosqlite:///{(BASE_DIR / 'data' / 'recruitmcp.db').as_posix()}"
    )

    default_transport: str = "stdio"
    sse_host: str = "0.0.0.0"
    sse_port: int = 8000
    sse_path: str = "/sse"

    enable_sampling_generation: bool = True
    require_confirmation_by_default: bool = True
    max_report_rows: int = 5000

    google_credentials_file: Path = Field(default_factory=lambda: BASE_DIR / "data" / "oauth" / "credentials.json")
    google_token_file: Path = Field(default_factory=lambda: BASE_DIR / "data" / "oauth" / "token.json")
    google_calendar_id: str = "primary"
    gmail_sender: str | None = None

    anthropic_api_key: str | None = None
    anthropic_base_url: str = "https://api.anthropic.com"
    anthropic_model: str = "claude-sonnet-4-20250514"

    @property
    def oauth_dir(self) -> Path:
        return self.google_credentials_file.parent


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return a cached settings instance."""

    return Settings()

