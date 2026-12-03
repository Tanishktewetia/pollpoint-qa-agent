from __future__ import annotations

from email.message import EmailMessage

import pytest

from app.schemas.account import EmailWorkflowUpdate
from app.services import email_workflow

SENDER = "surveys@pollpoint.example"
SUBJECT = "A new survey is waiting"
HOSTS = frozenset({"pollpoint.example"})
LINK = "https://pollpoint.example/surveys/test-token"


def invitation(sender=f"PollPoint <{SENDER}>", subject=SUBJECT, link=LINK):
    message = EmailMessage()
    message["From"] = sender
    message["To"] = "person@gmail.com"
    message["Subject"] = subject
    message.set_content("You have been selected. Start here: " + link)
    message.add_alternative(
        f'<a href="{link}">Start survey</a>', subtype="html"
    )
    return message.as_bytes()


def test_recognizes_the_site_invitation_and_extracts_its_link():
    matched, link = email_workflow.is_survey_invitation(invitation(), SENDER, SUBJECT, HOSTS)
    assert matched is True
    assert link == LINK


def test_invitation_link_must_point_at_the_account_site():
    raw = invitation(link="https://elsewhere.example/surveys/test-token")
    assert email_workflow.is_survey_invitation(raw, SENDER, SUBJECT, HOSTS) == (True, None)


def test_invitation_hosts_are_the_account_site_plus_its_allowlist():
    account = {"url": "https://PollPoint.example/dashboard", "allowed_hosts": ["Runner.pollpoint.example"]}
    assert email_workflow.invitation_hosts(account) == {"pollpoint.example", "runner.pollpoint.example"}


@pytest.mark.parametrize(
    "raw",
    [
        invitation(sender="attacker@pollpoint.example"),
        invitation(subject="You have been selected for a survey!"),
        invitation(link="https://pollpoint.example.attacker.invalid/surveys/token"),
        invitation(link="http://pollpoint.example/surveys/token"),
    ],
)
def test_rejects_wrong_sender_subject_or_untrusted_link(raw):
    matched, link = email_workflow.is_survey_invitation(raw, SENDER, SUBJECT, HOSTS)
    assert matched is False or link is None


def test_invitation_match_uses_configured_sender_and_optional_exact_subject():
    raw = invitation(sender="Staging <qa@staging.pollpoint.example>", subject="A new assignment")
    assert email_workflow.is_survey_invitation(raw, "qa@staging.pollpoint.example", "A new assignment", HOSTS) == (
        True, LINK,
    )
    assert email_workflow.is_survey_invitation(raw, "other@pollpoint.example", "A new assignment", HOSTS) == (False, None)
    assert email_workflow.is_survey_invitation(raw, "qa@staging.pollpoint.example", "Different subject", HOSTS) == (False, None)
    assert email_workflow.is_survey_invitation(raw, "qa@staging.pollpoint.example", "", HOSTS) == (True, LINK)


def test_email_workflow_settings_accept_gmail_and_reject_other_providers():
    assert EmailWorkflowUpdate(enabled=True, email=" person@gmail.com ").email == "person@gmail.com"
    with pytest.raises(ValueError, match="Gmail"):
        EmailWorkflowUpdate(enabled=True, email="person@example.com")


def test_completion_confirmation_uses_the_monitored_gmail_account(monkeypatch):
    captured = {}

    class FakeSMTP:
        def __init__(self, host, port, timeout):
            captured["server"] = (host, port, timeout)

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def ehlo(self):
            pass

        def starttls(self, context):
            captured["tls"] = True

        def login(self, address, password):
            captured["credentials"] = (address, password)

        def send_message(self, message):
            captured["message"] = message

    monkeypatch.setattr(email_workflow.smtplib, "SMTP", FakeSMTP)
    email_workflow._send_completion_email_sync(
        "person@gmail.com", "abcd efgh ijkl mnop", {
            "account_name": "PollPoint 1", "account_email": "survey@example.com",
            "completed_at": "2026-10-20T10:00:00+00:00",
            "duration_seconds": 321, "questions_answered": 7, "run_id": "run-1",
        },
    )
    message = captured["message"]
    assert captured["server"][:2] == ("smtp.gmail.com", 587)
    assert captured["credentials"] == ("person@gmail.com", "abcdefghijklmnop")
    assert message["To"] == "person@gmail.com"
    assert "5.35 minutes" in message.get_content()
    assert "Survey account email: survey@example.com" in message.get_content()
    assert "Questions answered: 7" in message.get_content()
    assert "run-1" in message.get_content()


class FakeMailDatabase:
    def __init__(self, outcome="created"):
        self.outcome = outcome
        self.queued = []
        self.states = []

    async def list_email_workflows(self):
        return [{
            "id": "account-1",
            "email": "person@gmail.com",
            "email_app_password": "test-only",
            "url": "https://pollpoint.example/dashboard",
            "invitation_sender": SENDER,
            "invitation_subject": SUBJECT,
            "email_monitor_state": {"uidvalidity": "777", "last_uid": 8},
        }]

    async def enqueue_email_run(self, account_id, survey_url, dedupe_key):
        self.queued.append((account_id, survey_url, dedupe_key))
        return {"outcome": self.outcome}

    async def update_email_monitor_state(self, account_id, state):
        self.states.append((account_id, state))


@pytest.mark.asyncio
async def test_monitor_queues_invitation_and_advances_uid_cursor(monkeypatch):
    monkeypatch.setattr(
        email_workflow,
        "_read_new_messages",
        lambda *_: [{"uidvalidity": "777", "entries": [
            {"uid": 9, "survey_url": None},
            {"uid": 10, "survey_url": "https://pollpoint.example/surveys/abc"},
        ]}],
    )
    db = FakeMailDatabase()
    await email_workflow.process_email_workflows(db)
    assert len(db.queued) == 1
    assert db.queued[0][1] == "https://pollpoint.example/surveys/abc"
    assert len(db.queued[0][2]) == 64
    assert db.states == [("account-1", {"folders": {"INBOX": {"uidvalidity": "777", "last_uid": 10}}})]


@pytest.mark.asyncio
async def test_busy_account_does_not_advance_past_unqueued_invitation(monkeypatch):
    monkeypatch.setattr(
        email_workflow,
        "_read_new_messages",
        lambda *_: [{"uidvalidity": "777", "entries": [
            {"uid": 9, "survey_url": "https://pollpoint.example/surveys/abc"},
            {"uid": 10, "survey_url": "https://pollpoint.example/surveys/def"},
        ]}],
    )
    db = FakeMailDatabase(outcome="busy")
    await email_workflow.process_email_workflows(db)
    assert len(db.queued) == 1
    assert db.states == []


class FakeIMAP:
    def __init__(self):
        self.folder = "INBOX"
        self.uids = {"INBOX": [b"8", b"9"], "[Gmail]/Spam": [b"3", b"4"]}

    def list(self):
        return "OK", [b'(\\HasNoChildren \\Junk) "/" "[Gmail]/Spam"']

    def select(self, folder, readonly=True):
        self.folder = folder
        return "OK", [b"2"]

    def response(self, name):
        return name, [b"777"]

    def uid(self, operation, *args):
        if operation == "search":
            return "OK", [b" ".join(self.uids[self.folder])]
        uid = int(args[0])
        if self.folder == "[Gmail]/Spam" and uid == 4:
            return "OK", [(b"BODY[]", invitation())]
        return "OK", [(b"BODY[]", invitation(subject="Not an invitation"))]

    def logout(self):
        return "BYE", []


def test_reader_scans_inbox_and_spam_with_independent_uid_cursors(monkeypatch):
    fake = FakeIMAP()
    monkeypatch.setattr(email_workflow, "_with_mailbox", lambda *_: fake)
    batches = email_workflow._read_new_messages("person@gmail.com", "test-only", {
        "folders": {
            "INBOX": {"uidvalidity": "777", "last_uid": 8},
            "[Gmail]/Spam": {"uidvalidity": "777", "last_uid": 3},
        },
    }, SENDER, SUBJECT, HOSTS)
    assert [batch["folder"] for batch in batches] == ["INBOX", "[Gmail]/Spam"]
    assert batches[0]["entries"] == [{"uid": 9, "survey_url": None}]
    assert batches[1]["entries"] == [{"uid": 4, "survey_url": LINK}]


def test_mailbox_snapshot_baselines_spam_and_inbox(monkeypatch):
    fake = FakeIMAP()
    monkeypatch.setattr(email_workflow, "_with_mailbox", lambda *_: fake)
    snapshot = email_workflow.gmail_mailbox_snapshot("person@gmail.com", "test-only")
    assert snapshot == {
        "uidvalidity": "777",
        "last_uid": 9,
        "folders": {
            "INBOX": {"uidvalidity": "777", "last_uid": 9},
            "[Gmail]/Spam": {"uidvalidity": "777", "last_uid": 4},
        },
    }


@pytest.mark.asyncio
async def test_spam_and_inbox_uid_collisions_are_independently_deduplicated(monkeypatch):
    monkeypatch.setattr(email_workflow, "_read_new_messages", lambda *_: [
        {"folder": "INBOX", "uidvalidity": "777", "entries": [
            {"uid": 9, "survey_url": "https://pollpoint.example/surveys/inbox"},
        ]},
        {"folder": "[Gmail]/Spam", "uidvalidity": "777", "entries": [
            {"uid": 9, "survey_url": "https://pollpoint.example/surveys/spam"},
        ]},
    ])
    db = FakeMailDatabase()
    db.accounts_state = {"folders": {
        "INBOX": {"uidvalidity": "777", "last_uid": 8},
        "[Gmail]/Spam": {"uidvalidity": "777", "last_uid": 8},
    }}

    async def list_workflows():
        return [{"id": "account-1", "email": "person@gmail.com", "email_app_password": "test-only", "invitation_sender": SENDER,
                 "email_monitor_state": db.accounts_state}]
    db.list_email_workflows = list_workflows
    await email_workflow.process_email_workflows(db)
    assert [item[1] for item in db.queued] == [
        "https://pollpoint.example/surveys/inbox", "https://pollpoint.example/surveys/spam",
    ]
    assert db.queued[0][2] != db.queued[1][2]
    assert db.states == [("account-1", {"folders": {
        "INBOX": {"uidvalidity": "777", "last_uid": 9},
        "[Gmail]/Spam": {"uidvalidity": "777", "last_uid": 9},
    }})]


def test_spam_folder_discovery_failure_does_not_disable_inbox_monitoring(monkeypatch):
    fake = FakeIMAP()
    fake.list = lambda: ("NO", [])
    monkeypatch.setattr(email_workflow, "_with_mailbox", lambda *_: fake)
    batches = email_workflow._read_new_messages("person@gmail.com", "test-only", {
        "folders": {"INBOX": {"uidvalidity": "777", "last_uid": 8}},
    })
    assert [batch["folder"] for batch in batches] == ["INBOX"]
    assert batches[0]["entries"] == [{"uid": 9, "survey_url": None}]


def test_invitation_update_model_has_no_default_sender_and_accepts_blank_subject():
    from app.schemas.account import EmailWorkflowUpdate

    settings = EmailWorkflowUpdate(enabled=True, email="person@gmail.com")
    assert settings.invitation_sender == ""
    assert settings.invitation_subject == ""
    no_subject_filter = EmailWorkflowUpdate(
        enabled=True, email="person@gmail.com", invitation_subject="  "
    )
    assert no_subject_filter.invitation_subject == ""


@pytest.mark.asyncio
async def test_cached_email_workflows_skip_settings_database_read(monkeypatch):
    class DB:
        async def list_email_workflows(self):
            pytest.fail("Cached workflow configuration should avoid re-querying Supabase")

    monkeypatch.setattr(email_workflow, "_read_new_messages", lambda *args: [])
    await email_workflow.process_email_workflows(DB(), workflows=[])
