"""Cookie encryption boundary. Never include credential material in exceptions."""

from __future__ import annotations

import json
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

from app.core.config import settings

MIN_SECRET_LENGTH = 8


class CookieEncryptionError(ValueError):
    pass


def _fernet() -> Fernet:
    key = getattr(settings, "cookie_encryption_key", "")
    if not key:
        raise CookieEncryptionError(
            "COOKIE_ENCRYPTION_KEY is required. Generate a Fernet key with "
            'python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())" '
            "and configure the same key on API and workers."
        )
    try:
        return Fernet(key.encode())
    except (ValueError, TypeError):
        raise CookieEncryptionError("COOKIE_ENCRYPTION_KEY must be a valid Fernet key.") from None


def validate_cookie_encryption() -> None:
    _fernet()


def encrypt_cookies(cookies: list[dict[str, Any]]) -> str | None:
    if not isinstance(cookies, list) or any(not isinstance(c, dict) for c in cookies):
        raise CookieEncryptionError("Cookies must be a JSON array of objects.")
    if not cookies:
        return None
    return _fernet().encrypt(json.dumps(cookies, separators=(",", ":")).encode()).decode()


def decrypt_cookies(ciphertext: str | None) -> list[dict[str, Any]]:
    if not ciphertext:
        return []
    cipher = _fernet()
    try:
        cookies = json.loads(cipher.decrypt(ciphertext.encode()))
        if not isinstance(cookies, list) or any(not isinstance(c, dict) for c in cookies):
            raise ValueError()
        return cookies
    except (InvalidToken, ValueError, TypeError, UnicodeError, AttributeError):
        raise CookieEncryptionError(
            "Stored cookies cannot be decrypted. Restore the matching COOKIE_ENCRYPTION_KEY "
            "or replace this account's cookies."
        ) from None


def encrypt_secret(value: str) -> str:
    """Encrypt a login secret (site password, email app password) at rest."""
    if not isinstance(value, str) or not value:
        raise CookieEncryptionError("Secret must be a non-empty string.")
    return _fernet().encrypt(value.encode()).decode()


def decrypt_secret(ciphertext: str | None) -> str | None:
    if not ciphertext:
        return None
    try:
        return _fernet().decrypt(ciphertext.encode()).decode()
    except (InvalidToken, ValueError, TypeError, UnicodeError, AttributeError):
        raise CookieEncryptionError(
            "A saved login secret cannot be decrypted. Restore the matching "
            "COOKIE_ENCRYPTION_KEY or re-enter it on the account."
        ) from None


def redact(value: Any, cookies: list[dict] | None = None) -> Any:
    """Remove credential keys and known cookie values from persisted run details."""
    # Short cookie values (flags such as "1" or "en") are not secrets, and replacing
    # them would corrupt timestamps and messages throughout the audit log.
    values = [
        str(c["value"]) for c in (cookies or []) if c.get("value") and len(str(c["value"])) >= MIN_SECRET_LENGTH
    ]
    config_values = [
        getattr(settings, name, "")
        for name in ("cookie_encryption_key", "supabase_key", "api_key", "google_api_key")
    ]
    values.extend(v for v in config_values if isinstance(v, str) and v)
    sensitive = {
        "cookies",
        "cookie",
        "cookies_ciphertext",
        "ciphertext",
        "authorization",
        "password",
        "password_ciphertext",
        "email_app_password",
        "email_app_password_ciphertext",
        "otp",
        "api_key",
        "supabase_key",
        "cookie_encryption_key",
        "access_token",
        "refresh_token",
        "lease_token",
    }

    def clean(item: Any) -> Any:
        if isinstance(item, dict):
            return {
                clean(str(k)): "[REDACTED]" if str(k).lower() in sensitive else clean(v)
                for k, v in item.items()
            }
        if isinstance(item, (list, tuple)):
            return [clean(v) for v in item]
        if isinstance(item, str):
            for secret in sorted(set(values), key=len, reverse=True):
                item = item.replace(secret, "[REDACTED]")
        return item

    return clean(value)
