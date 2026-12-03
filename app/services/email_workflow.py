"""Gmail invitation polling and survey-completion email delivery.

When the site under test emails a test participant ("a new survey is waiting"),
the worker wakes, reads the link and queues a run for that account. Only links
that point at the account's own site (or its exact allowed hosts) are accepted.

The mailbox credential is the account's existing encrypted email_app_password;
the feature adds no separate password field and stores its IMAP cursor in the
existing adapter JSON column.
"""

from __future__ import annotations

import asyncio
import email
import email.header
import email.utils
import hashlib
import html
import imaplib
import logging
import re
import smtplib
import ssl
from email.message import EmailMessage, Message
from html.parser import HTMLParser
from urllib.parse import urlparse

logger = logging.getLogger(__name__)
GMAIL_HOST = "imap.gmail.com"
MAX_UIDS_PER_ACCOUNT = 50
POLL_SECONDS = 20
_URL = re.compile(r"https?://[^\s\"'<>]+", re.I)


class MailboxLoginFailed(RuntimeError):
    """Gmail rejected the mailbox/app-password pair or could not be reached."""


class _Links(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.values: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "a":
            self.values.extend(value for key, value in attrs if key.lower() == "href" and value)


def _decode_header(value: str | None) -> str:
    try:
        return str(email.header.make_header(email.header.decode_header(value or "")))
    except (TypeError, ValueError, LookupError):
        return value or ""


def _parts(message: Message):
    for part in message.walk() if message.is_multipart() else [message]:
        if part.get_content_maintype() == "multipart" or part.get_filename():
            continue
        payload = part.get_payload(decode=True)
        if not payload:
            continue
        charset = part.get_content_charset() or "utf-8"
        try:
            yield part.get_content_type(), payload.decode(charset, errors="replace")
        except LookupError:
            yield part.get_content_type(), payload.decode("utf-8", errors="replace")


def is_survey_invitation(
    raw: bytes,
    expected_sender: str,
    expected_subject: str = "",
    allowed_hosts: set[str] | frozenset[str] = frozenset(),
) -> tuple[bool, str | None]:
    """Match a configured invitation sender and optional exact subject.

    Returns (matched, survey_url). The URL is the first HTTPS link whose host is
    one of allowed_hosts (the account's own site plus its allowlist).
    """
    hosts = {host.lower() for host in allowed_hosts if host}
    message = email.message_from_bytes(raw)
    sender = email.utils.parseaddr(_decode_header(message.get("From")))[1].strip().casefold()
    subject = _decode_header(message.get("Subject")).strip().casefold()
    if sender != expected_sender.strip().casefold():
        return False, None
    if expected_subject.strip() and subject != expected_subject.strip().casefold():
        return False, None

    candidates: list[str] = []
    for content_type, content in _parts(message):
        if content_type == "text/html":
            parser = _Links()
            try:
                parser.feed(content)
            except Exception:
                pass
            candidates.extend(parser.values)
        candidates.extend(_URL.findall(html.unescape(content)))
    for candidate in candidates:
        candidate = html.unescape(candidate).rstrip(".,);]}")
        try:
            parsed = urlparse(candidate)
        except ValueError:
            continue
        host = (parsed.hostname or "").lower()
        try:
            port = parsed.port
        except ValueError:
            continue
        if (
            parsed.scheme == "https"
            and host in hosts
            and port in (None, 443)
            and not parsed.username
            and not parsed.password
        ):
            return True, candidate
    return True, None


def _with_mailbox(address: str, app_password: str):
    client = None
    try:
        client = imaplib.IMAP4_SSL(GMAIL_HOST, 993, timeout=15)
        client.login(address, "".join(app_password.split()))
    except (OSError, imaplib.IMAP4.error, ssl.SSLError):
        if client is not None:
            try:
                client.logout()
            except Exception:
                pass
        raise MailboxLoginFailed(
            "Gmail could not sign in with these credentials. Check the address and Gmail app password."
        ) from None
    return client


def gmail_mailbox_snapshot(address: str, app_password: str) -> dict:
    """Validate IMAP access and baseline Inbox plus Spam without replaying old mail."""
    client = _with_mailbox(address, app_password)
    try:
        inbox = _read_folder(client, "INBOX", {})
        folders = {
            "INBOX": {
                "uidvalidity": inbox["uidvalidity"],
                "last_uid": inbox["latest_uid"],
            }
        }
        spam = _spam_folder(client)
        if spam and spam != "INBOX":
            try:
                batch = _read_folder(client, spam, {})
                folders[spam] = {
                    "uidvalidity": batch["uidvalidity"],
                    "last_uid": batch["latest_uid"],
                }
            except MailboxLoginFailed as exc:
                logger.warning("Gmail spam-folder baseline skipped: %s", exc)
        inbox_cursor = folders["INBOX"]
        return {**inbox_cursor, "folders": folders}
    finally:
        try:
            client.logout()
        except Exception:
            pass


def _mailbox_name(listing: bytes) -> str | None:
    """Extract the mailbox token from one IMAP LIST response."""
    quoted = re.search(rb'"((?:[^"]|"")*)"\s*$', listing)
    if quoted:
        raw_name = quoted.group(1).replace(b'""', b'"')
    else:
        tokens = listing.rsplit(None, 1)
        if len(tokens) < 2:
            return None
        raw_name = tokens[-1].strip(b'"')
    try:
        return raw_name.decode("utf-8")
    except UnicodeDecodeError:
        return raw_name.decode("ascii", errors="ignore")


def _spam_folder(client) -> str | None:
    """Find Gmail's Spam folder, preferring IMAP's special-use Junk flag."""
    try:
        status, rows = client.list()
    except (OSError, imaplib.IMAP4.error, ssl.SSLError):
        logger.warning("Gmail could not list folders; spam-folder monitoring skipped")
        return None
    if status != "OK":
        logger.warning("Gmail could not list folders; spam-folder monitoring skipped")
        return None

    candidates = []
    for row in rows or []:
        if not isinstance(row, bytes):
            continue
        name = _mailbox_name(row)
        if not name:
            continue
        flags = row.split(b")", 1)[0].lower()
        if b"\\junk" in flags or b"\\spam" in flags:
            return name
        if name.casefold() in {"[gmail]/spam", "spam", "junk", "[google mail]/spam"}:
            candidates.append(name)
    return candidates[0] if candidates else None


def _uidvalidity(client) -> str:
    uid_response = client.response("UIDVALIDITY")
    return next(
        (item.decode() if isinstance(item, bytes) else str(item)
         for item in (uid_response[1] or []) if item),
        "",
    ) if uid_response else ""


def _read_folder(
    client, folder: str, cursor: dict,
    sender: str = "", subject: str = "", hosts: frozenset[str] = frozenset(),
) -> dict:
    if client.select(folder, readonly=True)[0] != "OK":
        raise MailboxLoginFailed(f"Gmail could not read the {folder} folder.")
    uidvalidity = _uidvalidity(client)
    status, data = client.uid("search", None, "ALL")
    if status != "OK":
        raise MailboxLoginFailed(f"Gmail could not search the {folder} folder.")
    all_uids = [int(value) for value in (data[0].split() if data and data[0] else [])]
    latest = all_uids[-1] if all_uids else 0
    try:
        last_uid = int(cursor.get("last_uid", 0))
    except (TypeError, ValueError):
        last_uid = 0
    if cursor.get("uidvalidity") != uidvalidity:
        return {"folder": folder, "uidvalidity": uidvalidity, "latest_uid": latest, "reset": True, "entries": []}

    entries = []
    for uid in [value for value in all_uids if value > last_uid][:MAX_UIDS_PER_ACCOUNT]:
        status, parts = client.uid("fetch", str(uid), "(BODY.PEEK[])")
        raw = next((part[1] for part in parts or [] if isinstance(part, tuple)), None)
        if status != "OK" or not raw:
            break
        match, survey_url = is_survey_invitation(raw, sender, subject, hosts) if sender else (False, None)
        entries.append({"uid": uid, "survey_url": survey_url if match else None})
    return {"folder": folder, "uidvalidity": uidvalidity, "latest_uid": latest, "entries": entries}


def _read_new_messages(
    address: str, app_password: str, cursor: dict,
    invitation_sender: str = "", invitation_subject: str = "",
    hosts: frozenset[str] = frozenset(),
) -> list[dict]:
    """Read new survey invitations from Inbox and Gmail's Spam folder.

    The legacy top-level UID cursor remains the Inbox cursor during migration;
    each folder thereafter gets an independent UIDVALIDITY/UID cursor.
    """
    client = _with_mailbox(address, app_password)
    try:
        folder_cursors = cursor.get("folders") if isinstance(cursor.get("folders"), dict) else {}
        inbox_cursor = folder_cursors.get("INBOX", cursor)
        batches = [_read_folder(client, "INBOX", inbox_cursor, invitation_sender, invitation_subject, hosts)]
        spam = _spam_folder(client)
        if spam and spam != "INBOX":
            try:
                batches.append(_read_folder(client, spam, folder_cursors.get(spam, {}), invitation_sender, invitation_subject, hosts))
            except (MailboxLoginFailed, OSError, imaplib.IMAP4.error, ssl.SSLError) as exc:
                # Spam access must not prevent normal inbox monitoring.
                logger.warning("Gmail spam-folder monitoring skipped (%s)", type(exc).__name__)
        else:
            logger.info("Gmail did not advertise a Spam/Junk folder; Inbox monitoring remains active")
        return batches
    finally:
        try:
            client.logout()
        except Exception:
            pass


def invitation_hosts(account: dict) -> frozenset[str]:
    """Hosts an invitation link may point at: the account's site plus its allowlist."""
    site = (urlparse(str(account.get("url") or "")).hostname or "").lower()
    extra = {str(host).lower() for host in account.get("allowed_hosts") or []}
    return frozenset({site, *extra} - {""})


def _dedupe_key(account_id: str, uidvalidity: str, uid: int, folder: str = "INBOX") -> str:
    value = f"{account_id}:{folder}:{uidvalidity}:{uid}".encode()
    return hashlib.sha256(value).hexdigest()


async def process_email_workflows(db, *, workflows: list[dict] | None = None) -> None:
    """Poll enabled Gmail inboxes; accept cached configuration to avoid DB polling."""
    accounts = workflows if workflows is not None else await db.list_email_workflows()
    for account in accounts:
        address = account.get("email")
        password = account.get("email_app_password")
        if not address or not password:
            continue
        try:
            original_state = account.get("email_monitor_state") or {}
            invitation_sender = account.get("invitation_sender") or ""
            if not invitation_sender:
                logger.warning("Email invitation monitoring has no configured sender for account %s", account["id"])
                continue
            invitation_subject = account.get("invitation_subject") or ""
            batches = await asyncio.to_thread(
                _read_new_messages, address, password, original_state,
                invitation_sender, invitation_subject, invitation_hosts(account),
            )
            state = dict(original_state)
            folder_cursors = dict(state.get("folders") or {})
            if "INBOX" not in folder_cursors and ("uidvalidity" in state or "last_uid" in state):
                folder_cursors["INBOX"] = {
                    "uidvalidity": state.get("uidvalidity", ""),
                    "last_uid": state.get("last_uid", 0),
                }
            changed = False
            for batch in batches:
                folder = batch.get("folder", "INBOX")
                previous = folder_cursors.get(folder, {})
                if batch.get("reset"):
                    folder_cursors[folder] = {
                        "uidvalidity": batch.get("uidvalidity", ""),
                        "last_uid": batch.get("latest_uid", 0),
                    }
                    changed = True
                    continue

                uidvalidity = batch.get("uidvalidity", previous.get("uidvalidity", ""))
                last_uid = int(previous.get("last_uid", 0) or 0)
                for entry in batch.get("entries", []):
                    uid = int(entry["uid"])
                    survey_url = entry.get("survey_url")
                    if survey_url:
                        key = _dedupe_key(account["id"], uidvalidity, uid, folder)
                        queued = await db.enqueue_email_run(account["id"], survey_url, key)
                        if queued.get("outcome") == "busy":
                            break
                    last_uid = uid
                next_cursor = {"uidvalidity": uidvalidity, "last_uid": last_uid}
                if next_cursor != previous:
                    folder_cursors[folder] = next_cursor
                    changed = True
            if changed:
                updated_state = {"folders": folder_cursors}
                await db.update_email_monitor_state(account["id"], updated_state)
                account["email_monitor_state"] = updated_state
        except MailboxLoginFailed as exc:
            logger.warning("Email monitor could not read account %s: %s", account["id"], exc)
        except Exception as exc:
            logger.warning("Email monitor cycle failed for account %s (%s)", account["id"], type(exc).__name__)


def _send_completion_email_sync(address: str, app_password: str, details: dict) -> None:
    message = EmailMessage()
    message["Subject"] = "PollPoint QA Agent: survey completed"
    message["From"] = address
    message["To"] = address
    duration_minutes = max(0, int(details.get("duration_seconds", 0))) / 60
    points = details.get("points_earned")
    points_line = f"Points earned: {points:+,}\n" if isinstance(points, int) else ""
    message.set_content(
        "A survey run completed successfully.\n\n"
        f"Account: {details.get('account_name') or 'Survey account'}\n"
        f"Survey account email: {details.get('account_email') or 'Not provided'}\n"
        f"Completed: {details.get('completed_at')}\n"
        f"Duration: {duration_minutes:g} minutes\n"
        f"Questions answered: {details.get('questions_answered', 0)}\n"
        f"{points_line}"
        f"Run ID: {details.get('run_id')}\n"
    )
    try:
        with smtplib.SMTP("smtp.gmail.com", 587, timeout=30) as smtp:
            smtp.ehlo()
            smtp.starttls(context=ssl.create_default_context())
            smtp.ehlo()
            smtp.login(address, "".join(app_password.split()))
            smtp.send_message(message)
    except (OSError, smtplib.SMTPException, ssl.SSLError):
        raise MailboxLoginFailed("Gmail could not send the completion confirmation email.") from None


async def send_completion_email(address: str, app_password: str, details: dict) -> None:
    await asyncio.to_thread(_send_completion_email_sync, address, app_password, details)
