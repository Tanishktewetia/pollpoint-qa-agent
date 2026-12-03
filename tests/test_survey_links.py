"""Saved survey links let a run resume a survey whose dashboard tile vanished."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from test_browser import patch_pipeline

from app.pipelines.survey_pipeline import run_survey_pipeline
from app.services.survey_links import is_survey_url, pending_survey_link, pending_survey_links

NOW = datetime(2026, 9, 17, 12, 0, tzinfo=UTC)
LINK = "https://panel.test/survey/abc"


def event(url, state, minutes_ago, **extra):
    stamp = (NOW - timedelta(minutes=minutes_ago)).isoformat()
    return {"message": "x", "timestamp": stamp, "survey_url": url, "survey_link": state, **extra}


def test_newest_opened_link_is_pending():
    runs = [
        {"audit_log": [event(LINK, "opened", 5)]},
        {"audit_log": [event("https://panel.test/survey/old", "opened", 60)]},
    ]
    assert pending_survey_link(runs, now=NOW) == LINK


@pytest.mark.parametrize("state", ["finished", "expired"])
def test_finished_or_expired_link_is_not_pending(state):
    runs = [{"audit_log": [event(LINK, "opened", 30), event(LINK, state, 10)]}]
    assert pending_survey_link(runs, now=NOW) is None


def test_older_link_is_used_when_newer_one_finished():
    runs = [
        {
            "audit_log": [
                event("https://panel.test/survey/new", "opened", 20),
                event("https://panel.test/survey/new", "finished", 10),
            ]
        },
        {"audit_log": [event(LINK, "opened", 90)]},
    ]
    assert pending_survey_link(runs, now=NOW) == LINK


def test_stale_and_malformed_entries_are_ignored():
    runs = [
        {
            "audit_log": [
                event(LINK, "opened", 60 * 24 * 8),
                {"survey_url": LINK},
                "noise",
                {"message": "hi"},
            ]
        },
        {"audit_log": None},
    ]
    assert pending_survey_link(runs, now=NOW) is None


def test_pending_survey_links_returns_each_distinct_open_link_only_once():
    runs = [
        {
            "audit_log": [
                event("https://panel.test/survey/a", "opened", 1),
                event("https://panel.test/survey/a", "opened", 2),
            ]
        },
        {
            "audit_log": [
                event("https://panel.test/survey/b", "opened", 3),
                event("https://panel.test/survey/b", "finished", 2),
            ]
        },
        {"audit_log": [event("https://panel.test/survey/c", "opened", 4)]},
    ]
    assert pending_survey_links(runs, now=NOW) == [
        "https://panel.test/survey/a",
        "https://panel.test/survey/c",
    ]


def test_dashboard_itself_is_not_a_survey_link():
    assert not is_survey_url("https://panel.test/dashboard/?tab=1", "https://panel.test/dashboard")
    assert not is_survey_url("javascript:alert(1)", "https://panel.test/")
    assert is_survey_url(LINK, "https://panel.test/")


@pytest.mark.asyncio
async def test_fresh_start_queues_new_run_without_invalidating_saved_survey_links(monkeypatch):
    from types import SimpleNamespace

    from app.services.supabase import client as db

    now = datetime.now(UTC)
    old_runs = [
        {
            "audit_log": [
                {"timestamp": now.isoformat(), "survey_url": LINK, "survey_link": "opened"}
            ]
        },
        {
            "audit_log": [
                {
                    "timestamp": now.isoformat(),
                    "survey_url": "https://panel.test/survey/second",
                    "survey_link": "opened",
                }
            ]
        },
    ]
    monkeypatch.setattr(db, "get_public_account", AsyncMock(return_value={"id": "account-1"}))
    monkeypatch.setattr(db, "list_run_logs", AsyncMock(return_value=old_runs))

    class Query:
        def __init__(self):
            self.payload = None

        def select(self, *_):
            return self

        def eq(self, *_):
            return self

        def in_(self, *_):
            return self

        def limit(self, *_):
            return self

        def insert(self, payload):
            self.payload = payload
            captured.append(payload)
            return self

        async def execute(self):
            if self.payload is not None:
                return SimpleNamespace(
                    data=[
                        {
                            "id": "fresh-run",
                            "account_id": "account-1",
                            "status": "queued",
                            "audit_log": self.payload["audit_log"],
                        }
                    ]
                )
            return SimpleNamespace(data=[])

    captured = []
    client = SimpleNamespace(table=lambda _: Query())
    monkeypatch.setattr(db, "get_supabase", AsyncMock(return_value=client))

    result = await db.enqueue_fresh_start("account-1")

    assert result["outcome"] == "created"
    assert result["run"]["id"] == "fresh-run"
    audit = captured[0]["audit_log"]
    assert audit[0]["fresh_start"] is True
    from app.services.supabase.client import is_manual_run

    assert is_manual_run(result["run"])
    assert not any(e.get("survey_link") == "expired" for e in audit)
    # New run rows keep prior open links discoverable for pipeline resume.
    assert pending_survey_links(old_runs) == [LINK, "https://panel.test/survey/second"]


def saved_runs(url):
    return [
        {
            "audit_log": [
                {
                    "message": "Survey link saved",
                    "timestamp": datetime.now(UTC).isoformat(),
                    "survey_url": url,
                    "survey_link": "opened",
                }
            ]
        }
    ]


@pytest.mark.asyncio
async def test_empty_dashboard_resumes_saved_survey_link(session, monkeypatch):
    survey = """<form><label>Name<input type=text required></label>
    <button type=button onclick="document.body.innerHTML='<p>Your responses have been recorded</p>'">Submit</button></form>"""
    await session.page.route(
        LINK, lambda route: route.fulfill(content_type="text/html", body=survey)
    )
    patch_pipeline(
        monkeypatch,
        session,
        "<p>No surveys available right now</p>",
        {"Name": "Asha"},
        saved_runs=saved_runs(LINK),
    )
    result = await run_survey_pipeline("fixture")
    assert result["status"] == "success", result
    assert [e["question"] for e in result["run_log"]] == ["Name"]
    links = [
        (e["survey_link"], e["survey_url"]) for e in result["activity_log"] if e.get("survey_link")
    ]
    assert links == [("opened", LINK), ("finished", LINK)]
    assert any(
        "opening the saved unfinished survey" in e["message"].lower()
        for e in result["activity_log"]
    ), [e.get("message") for e in result["activity_log"]]


@pytest.mark.asyncio
async def test_dead_saved_link_is_cleared(session, monkeypatch):
    await session.page.route(
        LINK,
        lambda route: route.fulfill(
            content_type="text/html", body="<p>No surveys available right now</p>"
        ),
    )
    patch_pipeline(
        monkeypatch,
        session,
        "<p>No surveys available right now</p>",
        {},
        saved_runs=saved_runs(LINK),
    )
    result = await run_survey_pipeline("fixture")
    assert result["status"] == "no_survey", result
    links = [
        (e["survey_link"], e["survey_url"]) for e in result["activity_log"] if e.get("survey_link")
    ]
    assert links == [("expired", LINK)]


@pytest.mark.asyncio
async def test_manual_continuation_link_skips_saved_link_lookup(session, monkeypatch):
    from app.nodes import load_account

    survey = """<form onsubmit="event.preventDefault(); document.body.innerHTML='<p>Your responses have been recorded</p>'">
    <label>Name<input type=text required></label><button type=submit>Submit</button></form>"""
    await session.page.route(
        LINK, lambda route: route.fulfill(content_type="text/html", body=survey)
    )
    patch_pipeline(
        monkeypatch,
        session,
        "<p>No new dashboard surveys</p>",
        {"Name": "Asha"},
        saved_runs=saved_runs("https://panel.test/survey/older"),
    )
    saved_lookup = load_account.db.list_run_logs
    result = await run_survey_pipeline("fixture", direct_survey_url=LINK)
    assert result["status"] == "success", (
        result.get("error"),
        result.get("review_reason"),
        result.get("activity_log"),
    )
    saved_lookup.assert_not_awaited()
    links = [
        (item.get("survey_link"), item.get("survey_url"))
        for item in result["activity_log"]
        if item.get("survey_link")
    ]
    assert links == [("opened", LINK), ("finished", LINK)]
    assert any("manually supplied" in item["message"].lower() for item in result["activity_log"])


@pytest.mark.asyncio
async def test_resume_link_reopens_target_after_login_redirect(session, monkeypatch):
    authenticated = False
    page_body = """<form><label>Name<input type=text></label></form>"""
    navigations = 0

    async def serve(route):
        nonlocal navigations
        navigations += 1
        body = "<p>Sign in</p>" if navigations == 1 else page_body
        await route.fulfill(status=200, content_type="text/html", body=body)

    await session.page.route(LINK, serve)
    session.account = {"url": "https://panel.test/account"}
    session.hosts = {"panel.test"}

    async def recover_login():
        nonlocal authenticated
        if not authenticated:
            authenticated = True
            return True
        return False

    monkeypatch.setattr(session, "check_access", recover_login)
    result = await session.resume_link(LINK)

    assert result == "running"
    assert navigations == 2
    assert (await session.extract())[0]["text"] == "Name"


@pytest.mark.parametrize("status", ["success", "no_survey", "failed"])
def test_terminal_run_clears_older_unfinished_links(status):
    run = {
        "status": status,
        "ran_at": NOW.isoformat(),
        "finished_at": NOW.isoformat(),
        "audit_log": [event(LINK, "opened", 2)],
    }
    assert pending_survey_link([run], now=NOW) is None
