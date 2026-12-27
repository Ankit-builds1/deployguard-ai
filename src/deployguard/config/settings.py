"""Application configuration loaded from environment variables and .env."""

import os
from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Centralized settings for WakeQuill."""

    model_config = SettingsConfigDict(
        env_file=None,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    env: str = Field(default="development", alias="DEPLOYGUARD_ENV")
    timezone: str = Field(default="UTC", alias="DEPLOYGUARD_TIMEZONE")
    kill_switch: bool = Field(default=False, alias="DEPLOYGUARD_KILL_SWITCH")
    dry_run: bool = Field(default=True, alias="DEPLOYGUARD_DRY_RUN")

    home: Path = Field(
        default_factory=lambda: Path.home() / ".deployguard", alias="DEPLOYGUARD_HOME"
    )
    retention_days: int = Field(default=90, ge=1, le=3650, alias="DEPLOYGUARD_RETENTION_DAYS")
    # Monitoring
    monthly_cycles: int = Field(default=1000, ge=1, le=10000, alias="DEPLOYGUARD_MONTHLY_CYCLES")
    max_endpoints: int = Field(default=50, ge=1, le=250, alias="DEPLOYGUARD_MAX_ENDPOINTS")
    max_concurrency: int = Field(default=6, ge=1, le=20, alias="DEPLOYGUARD_MAX_CONCURRENCY")
    http_timeout_seconds: float = Field(default=20.0, ge=1, le=90, alias="DEPLOYGUARD_HTTP_TIMEOUT")
    max_response_bytes: int = Field(
        default=2_097_152, ge=1024, le=8_388_608, alias="DEPLOYGUARD_MAX_RESPONSE_BYTES"
    )
    scheduler_mode: str = Field(default="normal", alias="DEPLOYGUARD_SCHEDULER_MODE")

    # GitHub & Hugging Face
    github_token: str | None = Field(default=None, alias="GITHUB_TOKEN")
    github_username: str = Field(default="", alias="GITHUB_USERNAME")
    vercel_token: str | None = Field(default=None, alias="VERCEL_TOKEN")
    render_token: str | None = Field(default=None, alias="RENDER_TOKEN")
    netlify_token: str | None = Field(default=None, alias="NETLIFY_TOKEN")
    cloudflare_token: str | None = Field(default=None, alias="CLOUDFLARE_TOKEN")
    huggingface_token: str | None = Field(default=None, alias="HUGGINGFACE_TOKEN")
    vercel_team_id: str = Field(default="", alias="VERCEL_TEAM_ID")
    cloudflare_account_id: str = Field(default="", alias="CLOUDFLARE_ACCOUNT_ID")
    # AI Providers
    ai_provider_priority: str = Field(
        default="deterministic",
        alias="AI_PROVIDER_PRIORITY",
    )
    ai_monthly_budget_usd: float = Field(default=0.0, alias="AI_MONTHLY_BUDGET_USD")
    ai_monthly_calls: int = Field(default=100, ge=0, alias="AI_MONTHLY_CALLS")
    nvidia_nim_api_key: str | None = Field(default=None, alias="NVIDIA_NIM_API_KEY")
    nvidia_nim_model: str = Field(
        default="nvidia/nemotron-3.5-bolt-e4b",
        alias="NVIDIA_NIM_MODEL",
    )
    groq_api_key: str | None = Field(default=None, alias="GROQ_API_KEY")
    groq_model: str = Field(default="openai/gpt-oss-120b", alias="GROQ_MODEL")
    gemini_api_key: str | None = Field(default=None, alias="GEMINI_API_KEY")
    gemini_model: str = Field(default="gemini-3.6-flash", alias="GEMINI_MODEL")

    # Notifications
    telegram_bot_token: str | None = Field(default=None, alias="TELEGRAM_BOT_TOKEN")
    telegram_chat_id: str | None = Field(default=None, alias="TELEGRAM_CHAT_ID")
    smtp_host: str = Field(default="smtp.gmail.com", alias="SMTP_HOST")
    smtp_port: int = Field(default=587, alias="SMTP_PORT")
    smtp_user: str | None = Field(default=None, alias="SMTP_USER")
    smtp_password: str | None = Field(default=None, alias="SMTP_PASSWORD")
    alert_email_to: str | None = Field(default=None, alias="ALERT_EMAIL_TO")
    alert_webhook_url: str | None = Field(default=None, alias="ALERT_WEBHOOK_URL")

    # MCP
    mcp_transport: str = Field(default="stdio", alias="MCP_TRANSPORT")
    mcp_http_host: str = Field(default="127.0.0.1", alias="MCP_HTTP_HOST")
    mcp_http_port: int = Field(default=8001, alias="MCP_HTTP_PORT")
    mcp_auth_token: str | None = Field(default=None, alias="MCP_AUTH_TOKEN")

    @property
    def active_database_url(self) -> str:
        return "sqlite+aiosqlite:///" + (self.project_root / "data/deployguard.db").as_posix()

    @property
    def sync_database_url(self) -> str:
        """Return a synchronous SQLAlchemy URL for Alembic and sync utilities."""
        url = self.active_database_url
        if url.startswith("sqlite+aiosqlite:///"):
            return url.replace("sqlite+aiosqlite:///", "sqlite:///", 1)
        return url

    @property
    def project_root(self) -> Path:
        return self.home.expanduser().resolve()


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    root = Path(os.environ.get("DEPLOYGUARD_HOME", Path.home() / ".deployguard")).expanduser()
    if not root.is_absolute():
        raise ValueError("DEPLOYGUARD_HOME must be absolute")
    settings = Settings(_env_file=root / ".env", DEPLOYGUARD_HOME=root)  # type: ignore[call-arg]
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder = root / "configs"
    folder.mkdir(exist_ok=True)
    from filelock import FileLock

    with FileLock(str(root / ".defaults.lock"), timeout=10):
        for src in (Path(__file__).resolve().parents[1] / "defaults").glob("*.yaml"):
            target = folder / src.name
            if not target.exists():
                tmp = target.with_suffix(".tmp")
                tmp.write_bytes(src.read_bytes())
                tmp.replace(target)
    return settings
