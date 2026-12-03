"""Validated account configuration shared by API, worker and dashboard."""

import re
import uuid
from datetime import datetime
from typing import Any, Literal
from urllib.parse import urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator

# Stored inside the existing profile JSON so this feature works with current
# Supabase installations without requiring a destructive schema migration.
PROFILE_CONTEXT_KEY = "__generic_profile_context"
MAX_PROFILE_CONTEXT_CHARS = 20_000


class Schedule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["daily", "interval"] = "daily"
    timezone: str = "Asia/Kolkata"
    hour: int = Field(default=9, ge=0, le=23)
    minute: int = Field(default=0, ge=0, le=59)
    interval_minutes: int = Field(default=120, ge=1, le=525600)
    days: list[int] = Field(default_factory=list)
    dates: list[int] = Field(default_factory=list)
    months: list[int] = Field(default_factory=list)

    @field_validator("timezone")
    @classmethod
    def valid_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("Use an IANA timezone such as Asia/Kolkata") from exc
        return value


class AnswerPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    opinion_mode: Literal["persona", "plausible", "review"] = "persona"
    # Gemini handles recognized missing facts by default. Review remains
    # available as an explicit opt-out for accounts that must not infer them.
    missing_fact_mode: Literal["review", "plausible"] = "plausible"
    preferences: str = Field(default="", max_length=12000)


class SiteAdapter(BaseModel):
    model_config = ConfigDict(extra="forbid")
    form_selector: str | None = Field(default=None, max_length=1000)
    assignment_selector: str | None = Field(default=None, max_length=1000)
    next_selector: str | None = Field(default=None, max_length=1000)
    submit_selector: str | None = Field(default=None, max_length=1000)
    success_selector: str | None = Field(default=None, max_length=1000)
    no_survey_selector: str | None = Field(default=None, max_length=1000)
    login_selector: str | None = Field(default=None, max_length=1000)
    readiness_selector: str | None = Field(default=None, max_length=1000)
    # Element on the dashboard that shows the points balance. Read before and
    # after each survey so the run log shows how many points were credited.
    points_selector: str | None = Field(default=None, max_length=1000)
    # Fallback login when cookies fail. Secrets are write-only: they are
    # encrypted at rest and responses only report has_password /
    # has_email_app_password. Leave a secret blank to keep the saved one.
    login_url: str | None = Field(default=None, max_length=2000)
    email: str | None = Field(default=None, max_length=1000)
    password: str | None = Field(default=None, max_length=1000)
    requires_otp: bool = Field(default=False)
    email_app_password: str | None = Field(default=None, max_length=200)
    # Invitation match configuration is per account: the sender address the
    # site under test uses for "new survey" emails, and an optional subject.
    invitation_sender: str = Field(default="", max_length=320)
    invitation_subject: str = Field(default="", max_length=200)
    # Reuses the same saved Gmail mailbox/app-password pair as OTP fallback.
    email_workflow_enabled: bool = False
    imap_host: str | None = Field(default=None, max_length=253)
    otp_sender: str | None = Field(default=None, max_length=200)
    clear_password: bool = False
    clear_email_app_password: bool = False
    has_password: bool = False
    has_email_app_password: bool = False
    settle_ms: int = Field(default=1500, ge=0, le=15000)
    allowed_hosts: list[str] = Field(default_factory=list, max_length=30)

    @field_validator("allowed_hosts")
    @classmethod
    def hosts_only(cls, hosts: list[str]) -> list[str]:
        if any(not h or any(c in h for c in "/:@* ") for h in hosts):
            raise ValueError("Allowed hosts must be exact hostnames without scheme or path")
        return [h.lower() for h in hosts]

    @field_validator("login_url")
    @classmethod
    def login_url_http(cls, value: str | None) -> str | None:
        value = (value or "").strip() or None
        if value is None:
            return None
        parsed = urlparse(value)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError("Fallback login URL must be an HTTP(S) URL without credentials")
        return value

    @field_validator("invitation_sender")
    @classmethod
    def invitation_sender_address(cls, value: str) -> str:
        value = value.strip()
        if not value:
            return ""
        local, separator, domain = value.rpartition("@")
        if not separator or not local or not domain or any(ch.isspace() for ch in value):
            raise ValueError("Enter a valid invitation sender email address.")
        if "." not in domain or domain.startswith(".") or domain.endswith("."):
            raise ValueError("Enter a valid invitation sender email address.")
        return value.lower()

    @field_validator("invitation_subject")
    @classmethod
    def invitation_subject_trimmed(cls, value: str) -> str:
        return value.strip()

    @field_validator("imap_host")
    @classmethod
    def imap_hostname(cls, value: str | None) -> str | None:
        value = (value or "").strip().lower() or None
        if value and not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", value):
            raise ValueError("IMAP server must be a hostname such as imap.gmail.com")
        return value


def validate_cookies(cookies: list[dict[str, Any]]) -> list[dict[str, Any]]:
    allowed = {
        "name",
        "value",
        "domain",
        "path",
        "url",
        "expires",
        "httpOnly",
        "secure",
        "sameSite",
    }
    result = []
    for original in cookies:
        cookie = {k: v for k, v in original.items() if k in allowed}
        if not isinstance(cookie.get("name"), str) or not isinstance(cookie.get("value"), str):
            raise ValueError("Each cookie needs string name and value")
        if not cookie.get("url") and not cookie.get("domain"):
            raise ValueError("Each cookie needs a URL or domain")
        if cookie.get("domain"):
            cookie.setdefault("path", "/")
        same_site = str(cookie.get("sameSite", "Lax")).lower()
        mapping = {
            "no_restriction": "None",
            "none": "None",
            "lax": "Lax",
            "strict": "Strict",
            "unspecified": "Lax",
        }
        if same_site not in mapping:
            raise ValueError("Invalid cookie sameSite")
        cookie["sameSite"] = mapping[same_site]
        result.append(cookie)
    return result


class AccountSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: HttpUrl
    is_active: bool = True
    profile: dict[str, Any] = Field(default_factory=dict)
    profile_context: str = Field(default="", max_length=MAX_PROFILE_CONTEXT_CHARS)
    answer_policy: AnswerPolicy = Field(default_factory=AnswerPolicy)
    schedule: Schedule = Field(default_factory=Schedule)
    adapter: SiteAdapter = Field(default_factory=SiteAdapter)
    max_questions: int = Field(default=100, ge=1, le=1000)
    max_pages: int = Field(default=30, ge=1, le=500)


class AccountCreate(AccountSettings):
    cookies: list[dict[str, Any]] = Field(default_factory=list, max_length=500)
    _cookies = field_validator("cookies")(validate_cookies)


class SurveyAccount(AccountSettings):
    model_config = ConfigDict(extra="ignore", from_attributes=True)
    id: uuid.UUID
    created_at: datetime
    has_cookies: bool = False
    next_run_at: datetime | None = None


class AccountUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: HttpUrl | None = None
    cookies: list[dict[str, Any]] | None = Field(default=None, max_length=500)
    is_active: bool | None = None
    profile: dict[str, Any] | None = None
    profile_context: str | None = Field(default=None, max_length=MAX_PROFILE_CONTEXT_CHARS)
    answer_policy: AnswerPolicy | None = None
    schedule: Schedule | None = None
    adapter: SiteAdapter | None = None
    max_questions: int | None = Field(default=None, ge=1, le=1000)
    max_pages: int | None = Field(default=None, ge=1, le=500)

    @field_validator("cookies")
    @classmethod
    def cookies_valid(cls, value):
        return validate_cookies(value) if value is not None else value


class ManualSurveyLink(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field(min_length=8, max_length=4000)

    @field_validator("url")
    @classmethod
    def safe_survey_link(cls, value: str) -> str:
        value = value.strip()
        parsed = urlparse(value)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError("Survey continuation links must be HTTP(S) URLs without embedded credentials.")
        try:
            port = parsed.port
        except ValueError:
            raise ValueError("Enter a valid survey continuation URL.") from None
        if port not in (None, 80, 443):
            raise ValueError("Survey continuation links may not use a custom port.")
        return value


class EmailWorkflowUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool
    email: str = Field(min_length=3, max_length=1000)
    email_app_password: str | None = Field(default=None, max_length=200)
    invitation_sender: str = Field(default="", max_length=320)
    invitation_subject: str = Field(default="", max_length=200)

    @field_validator("invitation_sender")
    @classmethod
    def valid_invitation_sender(cls, value: str) -> str:
        value = value.strip()
        if not value:
            return ""
        local, separator, domain = value.rpartition("@")
        if not separator or not local or not domain or any(ch.isspace() for ch in value):
            raise ValueError("Enter a valid invitation sender email address.")
        return value.strip().lower()

    @field_validator("invitation_subject")
    @classmethod
    def clean_invitation_subject(cls, value: str) -> str:
        return value.strip()

    @field_validator("email")
    @classmethod
    def valid_gmail_address(cls, value: str) -> str:
        value = value.strip()
        local, separator, domain = value.rpartition("@")
        if not separator or not local or domain.lower() not in {"gmail.com", "googlemail.com"}:
            raise ValueError("Use a Gmail address for invitation monitoring.")
        return value
