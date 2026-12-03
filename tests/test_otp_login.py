"""Emailed login codes (OTP) as the cookie fallback, and encrypted login secrets."""

import imaplib
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from email.utils import format_datetime
from unittest.mock import AsyncMock

import pytest
from cryptography.fernet import Fernet
from test_login_and_loop import ORIGIN, messages, patch_run, survey_page

from app.core.config import settings
from app.pipelines.survey_pipeline import run_survey_pipeline
from app.services import otp_mail
from app.services.supabase import client as db

EMAIL, APP_PASSWORD, CODE = "panelist@gmail.com", "abcd efgh ijkl mnop", "482913"

# --- code extraction -------------------------------------------------------------


@pytest.mark.parametrize(
    "body, code",
    [
        ("Your PollPoint login code is 482913. It expires in 10 minutes.", "482913"),
        ("<p>Use this one-time passcode:</p><h1>731 004</h1>", None),
        ("Verification code: 7 3 1 0 0 4", "731004"),
        ("© 2026 PollPoint. Your code: <b>55821</b>", "55821"),
        ("Hi, sign in with 902114 before it expires.", "902114"),
        ("No numbers here", None),
    ],
)
def test_extract_otp(body, code):
    assert otp_mail.extract_otp(body) == code


def test_imap_host_detection():
    assert otp_mail.imap_host_for("a@gmail.com") == "imap.gmail.com"
    assert otp_mail.imap_host_for("a@outlook.com") == "outlook.office365.com"
    assert otp_mail.imap_host_for("a@custom.org") is None
    assert otp_mail.imap_host_for("a@custom.org", "mail.custom.org") == "mail.custom.org"


# --- inbox reading against a fake IMAP server -------------------------------------


def mail(sender, subject, body, sent):
    message = EmailMessage()
    message["From"], message["Subject"], message["Date"] = sender, subject, format_datetime(sent)
    message.set_content(body)
    return message.as_bytes()


class FakeImap:
    inbox: list[bytes] = []
    reject_login = False

    def __init__(self, host, port, timeout=None):
        self.host = host

    def login(self, user, password):
        if self.reject_login:
            raise imaplib.IMAP4.error("AUTHENTICATIONFAILED")

    def select(self, *args, **kwargs):
        return "OK", [b"1"]

    def search(self, *args):
        return "OK", [" ".join(str(i + 1) for i in range(len(self.inbox))).encode()]

    def fetch(self, message_id, parts):
        return "OK", [(b"1 (BODY[] {1}", self.inbox[int(message_id) - 1])]

    def logout(self):
        pass


@pytest.fixture
def fake_imap(monkeypatch):
    FakeImap.inbox, FakeImap.reject_login = [], False
    monkeypatch.setattr(otp_mail.imaplib, "IMAP4_SSL", FakeImap)
    return FakeImap


def test_newest_matching_email_after_request_is_used(fake_imap):
    requested = datetime.now(UTC)
    fake_imap.inbox = [
        mail("PollPoint <noreply@pollpoint.example>", "Your login code", "Code: 111111", requested - timedelta(hours=2)),
        mail("Bank <alerts@bank.example>", "OTP", "Your OTP is 999999", requested + timedelta(seconds=5)),
        mail("PollPoint <noreply@pollpoint.example>", "Your login code", f"Your code is {CODE}", requested + timedelta(seconds=20)),
    ]
    assert otp_mail._find_code_once("imap.gmail.com", EMAIL, APP_PASSWORD, requested, "pollpoint") == CODE


def test_old_codes_are_ignored(fake_imap):
    requested = datetime.now(UTC)
    fake_imap.inbox = [mail("noreply@pollpoint.example", "Login", "Code: 111111", requested - timedelta(minutes=10))]
    assert otp_mail._find_code_once("imap.gmail.com", EMAIL, APP_PASSWORD, requested, "pollpoint") is None


def test_rejected_app_password_is_reported(fake_imap):
    fake_imap.reject_login = True
    with pytest.raises(otp_mail.MailboxLoginFailed, match="app password"):
        otp_mail._find_code_once("imap.gmail.com", EMAIL, "wrong", datetime.now(UTC), None)


@pytest.mark.asyncio
async def test_waiting_times_out_with_clear_message(fake_imap):
    with pytest.raises(otp_mail.OtpNotFound, match="OTP not found"):
        await otp_mail.wait_for_otp(
            EMAIL, APP_PASSWORD, since=datetime.now(UTC), timeout_seconds=0.3, poll_seconds=0.1
        )


# --- Passwordless (emailed code) login in a real browser ------------------------

EMAIL_PAGE = """<div id="banner"><button onclick="banner.remove()">Reject All Cookies</button></div>
<form id="f"><label>Email address<input id="email" type="email" oninput="next.disabled=!this.value.includes('@')"></label>
<button id="next" type="submit" disabled>Next</button></form>
<script>f.onsubmit = e => { e.preventDefault(); location.href = '/login/code?email=' + encodeURIComponent(email.value); };</script>"""

CODE_PAGE = """<p>Enter the 6-digit code we emailed you</p><p id="error" role="alert"></p>
<div>""" + "".join(f'<input class="d" maxlength="1" inputmode="numeric" aria-label="Digit {i}">' for i in range(1, 7)) + """</div>
<script>
const boxes = [...document.querySelectorAll('.d')];
boxes.forEach((box, i) => box.addEventListener('input', () => {
  if (box.value && boxes[i + 1]) boxes[i + 1].focus();
  const code = boxes.map(b => b.value).join('');
  if (code.length === 6) {
    if (code === '%s') { document.cookie = 'sid=good; path=/'; location.href = '/dashboard'; }
    else { error.textContent = 'That code is not valid'; }
  }
}));
</script>""" % CODE  # noqa: UP031 (JS braces make an f-string unreadable)


async def serve_passwordless_panel(session):
    async def handle(route):
        path = route.request.url.removeprefix(ORIGIN).split("?")[0]
        logged_in = "sid=good" in route.request.headers.get("cookie", "")
        if path == "/login/email":
            body = EMAIL_PAGE
        elif path == "/login/code":
            body = CODE_PAGE
        elif not logged_in:
            body = "<script>location.replace('/login/email')</script>"
        elif path == "/dashboard":
            body = '<article><h3>Survey 1</h3><a href="/survey/1">Take survey</a></article>'
            if "done1=1" in route.request.headers.get("cookie", ""):
                body = "<p>No surveys available right now</p>"
        elif path.startswith("/survey/"):
            body = survey_page(1)
        else:
            return await route.fulfill(status=404, body="missing")
        await route.fulfill(status=200, content_type="text/html; charset=utf-8", body=f"<html><body>{body}</body></html>")

    await session.context.route(f"{ORIGIN}/**", handle)


def otp_adapter(**extra):
    return {"email": EMAIL, "requires_otp": True, "email_app_password": APP_PASSWORD, **extra}


@pytest.mark.asyncio
async def test_expired_cookies_fall_back_to_emailed_code(session, monkeypatch):
    await serve_passwordless_panel(session)
    patch_run(monkeypatch, session, cookie="expired", adapter=otp_adapter(login_url=f"{ORIGIN}/login/email"))
    monkeypatch.setattr(db, "list_run_logs", AsyncMock(return_value=[]))
    reader = AsyncMock(return_value=CODE)
    monkeypatch.setattr(otp_mail, "wait_for_otp", reader)

    result = await run_survey_pipeline("fixture")

    assert result["status"] == "success", result
    assert result["questions_answered"] == 1
    log = messages(result)
    assert "Logged in with the emailed login code." in log
    call = reader.await_args
    assert call.args == (EMAIL, APP_PASSWORD)
    assert call.kwargs["sender_hint"] == "panel"
    assert datetime.now(UTC) - call.kwargs["since"] < timedelta(minutes=1)
    assert CODE not in str(result) and APP_PASSWORD not in str(result)


@pytest.mark.asyncio
async def test_missing_code_email_fails_login_clearly(session, monkeypatch):
    await serve_passwordless_panel(session)
    patch_run(monkeypatch, session, cookie="expired", adapter=otp_adapter())
    monkeypatch.setattr(db, "list_run_logs", AsyncMock(return_value=[]))
    monkeypatch.setattr(
        otp_mail,
        "wait_for_otp",
        AsyncMock(side_effect=otp_mail.OtpNotFound("Failed to log in: OTP not found. No login code email arrived within 2 minute(s).")),
    )

    result = await run_survey_pipeline("fixture")

    assert result["status"] == "failed"
    assert "OTP not found" in result["error"]


@pytest.mark.asyncio
async def test_emailed_code_login_needs_an_app_password(session, monkeypatch):
    await serve_passwordless_panel(session)
    patch_run(monkeypatch, session, cookie="expired", adapter={"email": EMAIL, "requires_otp": True})
    monkeypatch.setattr(db, "list_run_logs", AsyncMock(return_value=[]))
    result = await run_survey_pipeline("fixture")
    assert result["status"] == "failed"
    assert "no email app password" in result["error"]


# --- secrets are encrypted at rest and never returned ------------------------------


@pytest.fixture
def fernet_key(monkeypatch):
    monkeypatch.setattr(settings, "cookie_encryption_key", Fernet.generate_key().decode())


def test_login_secrets_are_encrypted_hidden_and_kept(fernet_key):
    sealed = db._seal_adapter({"email": EMAIL, "password": "site-pass", "email_app_password": APP_PASSWORD})
    assert "password" not in sealed and "email_app_password" not in sealed
    assert APP_PASSWORD not in str(sealed) and "site-pass" not in str(sealed)

    public = db._public_adapter(sealed)
    assert public["has_password"] and public["has_email_app_password"]
    assert "ciphertext" not in str(public) and APP_PASSWORD not in str(public)

    internal = db._internal_adapter(sealed)
    assert internal["password"] == "site-pass" and internal["email_app_password"] == APP_PASSWORD

    # A form save with blank secrets keeps them; an explicit clear removes one.
    kept = db._seal_adapter({"email": EMAIL, "password": "", "has_password": True}, sealed)
    assert db._internal_adapter(kept)["email_app_password"] == APP_PASSWORD
    cleared = db._seal_adapter({"email": EMAIL, "clear_email_app_password": True}, sealed)
    assert not db._public_adapter(cleared)["has_email_app_password"]
    assert db._public_adapter(cleared)["has_password"]


def test_legacy_plaintext_password_is_hidden_and_encrypted_on_save(fernet_key):
    legacy = {"email": EMAIL, "password": "old-plain"}
    assert "old-plain" not in str(db._public_adapter(legacy))
    resealed = db._seal_adapter({"email": EMAIL}, legacy)
    assert "old-plain" not in str(resealed)
    assert db._internal_adapter(resealed)["password"] == "old-plain"


@pytest.mark.asyncio
async def test_late_client_side_login_redirect_is_not_mistaken_for_login(session, monkeypatch):
    """Single-page apps render first and redirects to /login/email a moment later."""
    await serve_passwordless_panel(session)

    async def late_redirect(route):
        if "sid=good" in route.request.headers.get("cookie", ""):
            return await route.fallback()
        await route.fulfill(
            status=200,
            content_type="text/html; charset=utf-8",
            body="<html><body><p>Loading your account</p>"
            "<script>setTimeout(() => location.replace('/login/email'), 1200)</script></body></html>",
        )

    await session.context.route(f"{ORIGIN}/dashboard", late_redirect)
    patch_run(monkeypatch, session, cookie="expired", adapter=otp_adapter())
    monkeypatch.setattr(db, "list_run_logs", AsyncMock(return_value=[]))
    monkeypatch.setattr(otp_mail, "wait_for_otp", AsyncMock(return_value=CODE))

    result = await run_survey_pipeline("fixture")

    log = messages(result)
    assert result["status"] == "success", result
    assert result["questions_answered"] == 1
    assert not any(m.startswith("Logged in with saved cookies") for m in log[: log.index("Logged in with the emailed login code.")])
    assert any(m.startswith("Cookie login attempt 3/3") for m in log)
    assert any("switching to the fallback login" in m for m in log)
    assert any(m.startswith("Code entry screen found (6 boxes)") for m in log)
    assert any(m.startswith("The site accepted the code") for m in log)
    assert not any("Survey 1 completed" in m for m in log[: log.index("Logged in with the emailed login code.")])
