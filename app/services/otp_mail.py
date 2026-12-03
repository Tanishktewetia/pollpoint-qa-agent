"""Read a one-time login code from the account's email inbox over IMAP.

Used only as a cookie fallback for sites that sign in with an emailed
code (passwordless or magic-code login). The mailbox is accessed with an app password, never the main
account password. Codes, passwords and message bodies are never logged.
"""

from __future__ import annotations

import asyncio
import email
import email.header
import email.utils
import html
import imaplib
import re
from datetime import UTC, datetime, timedelta
from email.message import Message

from app.core.config import settings

# Common providers; anything else must set the IMAP server on the account.
IMAP_HOSTS = {
    "gmail.com": "imap.gmail.com",
    "googlemail.com": "imap.gmail.com",
    "outlook.com": "outlook.office365.com",
    "hotmail.com": "outlook.office365.com",
    "live.com": "outlook.office365.com",
    "msn.com": "outlook.office365.com",
    "yahoo.com": "imap.mail.yahoo.com",
    "yahoo.co.in": "imap.mail.yahoo.com",
    "ymail.com": "imap.mail.yahoo.com",
    "icloud.com": "imap.mail.me.com",
    "me.com": "imap.mail.me.com",
    "mac.com": "imap.mail.me.com",
    "zoho.com": "imap.zoho.com",
    "zohomail.in": "imap.zoho.in",
    "aol.com": "imap.aol.com",
    "gmx.com": "imap.gmx.com",
    "rediffmail.com": "imap.rediffmail.com",
}
# Tolerate small clock differences between this machine and the mail server.
CLOCK_SKEW = timedelta(seconds=60)
MAX_MESSAGES_CHECKED = 15


class MailboxLoginFailed(RuntimeError):
    """The inbox rejected the email address or app password."""


class OtpNotFound(RuntimeError):
    """No new login code arrived within the waiting period."""


def imap_host_for(address: str, override: str | None = None) -> str | None:
    if override:
        return override
    domain = address.rsplit("@", 1)[-1].strip().lower() if "@" in address else ""
    return IMAP_HOSTS.get(domain)


_KEYWORD_CODE = re.compile(
    r"(?:code|otp|passcode|pass code|pin|verification|verify|one[- ]time|log ?in|sign ?in)"
    r"[^0-9]{0,60}?\b(\d{4,8})\b",
    re.I,
)
_SIX_DIGITS = re.compile(r"(?<![\d#])(\d{6})(?!\d)")
_SPACED_SIX = re.compile(r"(?<!\d)(\d)[ -](\d)[ -](\d)[ -](\d)[ -](\d)[ -](\d)(?!\d)")


def extract_otp(text: str) -> str | None:
    """Pick the login code from an email body, preferring numbers labelled as a code."""
    text = html.unescape(re.sub(r"\s+", " ", text or ""))
    for match in _KEYWORD_CODE.finditer(text):
        code = match.group(1)
        if not re.fullmatch(r"(?:19|20)\d{2}", code):  # skip years such as 2026
            return code
    spaced = _SPACED_SIX.search(text)
    if spaced:
        return "".join(spaced.groups())
    six = _SIX_DIGITS.search(text)
    return six.group(1) if six else None


def _body_text(message: Message) -> str:
    plain, rich = [], []
    for part in message.walk() if message.is_multipart() else [message]:
        if part.get_content_maintype() == "multipart" or part.get_filename():
            continue
        payload = part.get_payload(decode=True)
        if not payload:
            continue
        charset = part.get_content_charset() or "utf-8"
        try:
            text = payload.decode(charset, errors="replace")
        except LookupError:
            text = payload.decode("utf-8", errors="replace")
        if part.get_content_type() == "text/html":
            text = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", text)
            rich.append(re.sub(r"<[^>]+>", " ", text))
        elif part.get_content_type() == "text/plain":
            plain.append(text)
    return " ".join(plain or rich)


def _header(message: Message, name: str) -> str:
    raw = message.get(name, "")
    try:
        return str(email.header.make_header(email.header.decode_header(raw)))
    except Exception:
        return str(raw)


def _received_at(message: Message) -> datetime | None:
    try:
        parsed = email.utils.parsedate_to_datetime(message.get("Date", ""))
    except (TypeError, ValueError):
        return None
    if parsed is None:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _find_code_once(
    host: str, address: str, app_password: str, since: datetime, sender_hint: str | None
) -> str | None:
    """One IMAP pass: newest matching message received after ``since``."""
    try:
        client = imaplib.IMAP4_SSL(host, 993, timeout=30)
    except (OSError, imaplib.IMAP4.error):
        raise MailboxLoginFailed(f"Could not connect to the mail server {host}.") from None
    try:
        try:
            client.login(address, app_password)
        except imaplib.IMAP4.error:
            raise MailboxLoginFailed(
                "The email inbox rejected the sign-in. Check the email address and app password."
            ) from None
        client.select("INBOX", readonly=True)
        day = (since - timedelta(days=1)).strftime("%d-%b-%Y")
        status, data = client.search(None, "SINCE", day)
        if status != "OK" or not data or not data[0]:
            return None
        hint = (sender_hint or "").strip().lower()
        for message_id in reversed(data[0].split()[-MAX_MESSAGES_CHECKED:]):
            status, parts = client.fetch(message_id, "(BODY.PEEK[])")
            raw = next((p[1] for p in parts or [] if isinstance(p, tuple)), None)
            if status != "OK" or not raw:
                continue
            message = email.message_from_bytes(raw)
            received = _received_at(message)
            if received is None or received < since - CLOCK_SKEW:
                continue
            origin = f"{_header(message, 'From')} {_header(message, 'Subject')}".lower()
            if hint and hint not in origin:
                continue
            code = extract_otp(f"{_header(message, 'Subject')} {_body_text(message)}")
            if code:
                return code
        return None
    finally:
        try:
            client.logout()
        except Exception:
            pass


async def wait_for_otp(
    address: str,
    app_password: str,
    *,
    since: datetime,
    sender_hint: str | None = None,
    imap_host: str | None = None,
    timeout_seconds: float | None = None,
    poll_seconds: float | None = None,
    on_progress=None,
) -> str:
    """Poll the inbox until a new code arrives, or raise OtpNotFound."""
    host = imap_host_for(address, imap_host)
    if not host:
        raise MailboxLoginFailed(
            "Unknown email provider. Enter the IMAP server (for example imap.gmail.com) on the account."
        )
    timeout = timeout_seconds if timeout_seconds is not None else settings.otp_timeout_seconds
    poll = poll_seconds if poll_seconds is not None else settings.otp_poll_seconds
    started = asyncio.get_running_loop().time()
    deadline = started + timeout
    while True:
        code = await asyncio.to_thread(_find_code_once, host, address, app_password, since, sender_hint)
        if code:
            return code
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            minutes = max(1, round(timeout / 60))
            raise OtpNotFound(
                f"Failed to log in: OTP not found. No login code email arrived within {minutes} minute(s)."
            )
        if on_progress is not None:
            await on_progress(asyncio.get_running_loop().time() - started, remaining)
        await asyncio.sleep(min(poll, remaining))
