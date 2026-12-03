"""Runtime settings supplied by the deployment environment."""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    google_api_key: str = ""
    llm_model: str = "gemini-3-flash-preview"
    # Comma-separated models tried in order when the primary fails (e.g. 429 quota).
    llm_fallback_models: str = "gemini-3.6-flash,gemini-3.5-flash,gemini-3.5-flash-lite"
    llm_timeout_seconds: int = Field(default=45, ge=1, le=300)
    llm_max_attempts: int = Field(default=3, ge=1, le=5)
    supabase_url: str = ""
    supabase_key: str = ""
    api_key: str = ""
    cookie_encryption_key: str = ""
    worker_poll_seconds: int = Field(default=15, ge=1, le=300)
    worker_lease_seconds: int = Field(default=11100, ge=60)
    run_timeout_seconds: int = Field(default=10800, ge=10)
    # Runs one worker process executes at the same time, each in its own
    # browser. Different accounts run in parallel; one account never runs twice
    # at once (the queue allows a single active run per account).
    worker_concurrency: int = Field(default=3, ge=1, le=10)
    # Automatic recovery: a run that stops for a recoverable reason is retried
    # in a fresh browser, resuming the saved survey link. 0 disables it.
    auto_retry_max_attempts: int = Field(default=3, ge=0, le=10)
    # First retry delay; each further retry waits four times longer (max 15 min).
    auto_retry_base_seconds: int = Field(default=30, ge=1, le=3600)
    browser_timeout_ms: int = Field(default=15000, ge=100, le=120000)
    # How long an opened survey may take to show its first question.
    survey_form_timeout_ms: int = Field(default=45000, ge=1000, le=300000)
    browser_headless: bool = True
    # Emailed login codes (OTP fallback when cookies fail).
    otp_timeout_seconds: int = Field(default=120, ge=10, le=600)
    otp_poll_seconds: int = Field(default=5, ge=1, le=60)
    allow_private_network: bool = False
    cors_origins: list[str] = []
    scheduler_hour: int = Field(default=9, ge=0, le=23)
    scheduler_minute: int = Field(default=0, ge=0, le=59)
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")


settings = Settings()
