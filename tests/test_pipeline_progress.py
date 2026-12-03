from copy import deepcopy
from datetime import UTC, datetime

import pytest

from app.pipelines import survey_pipeline


@pytest.mark.asyncio
async def test_live_activity_persists_latest_checkpoint_not_stale_graph_state(monkeypatch):
    snapshots = []

    class Session:
        def __init__(self):
            self.progress_callback = None
            self.activity_sink = None
            self.activity = []
            self.submission_attempted = False

        async def checkpoint(self, state):
            activity = list(state.get("activity_log", []))
            known = {(e.get("timestamp"), e.get("message")) for e in activity if isinstance(e, dict)}
            activity.extend(e for e in self.activity if (e.get("timestamp"), e.get("message")) not in known)
            await self.progress_callback({**state, "activity_log": activity})

        async def emit(self, message, kind="info", **details):
            event = {"event": kind, "message": message,
                     "timestamp": datetime.now(UTC).isoformat(), **details}
            self.activity.append(event)
            await self.activity_sink(event)

        async def close(self):
            return None

    session = Session()
    monkeypatch.setattr(survey_pipeline, "BrowserSession", lambda: session)

    class Graph:
        async def astream(self, initial, **kwargs):
            answered = {
                **initial,
                "questions_answered": 1,
                "run_log": [{"question": "Q", "answer": "A", "timestamp": datetime.now(UTC).isoformat()}],
                "activity_log": [{"event": "success", "message": "Answer filled", "timestamp": datetime.now(UTC).isoformat()}],
            }
            # This node checkpoint is authoritative, but the outer graph state
            # remains at zero until the generator yields its node delta.
            await session.checkpoint(answered)
            await session.emit("Knowledge save succeeded", kind="success")
            yield {"fill_answer": {"questions_answered": 1, "run_log": answered["run_log"], "activity_log": answered["activity_log"]}}

    monkeypatch.setattr(survey_pipeline, "build_graph", lambda: Graph())

    async def capture(state):
        snapshots.append({
            "questions_answered": state["questions_answered"],
            "audit_log": deepcopy(state.get("run_log", []) + state.get("activity_log", [])),
        })

    result = await survey_pipeline.run_survey_pipeline("account-1", "run-1", capture)

    assert result["questions_answered"] == 1
    assert len(snapshots) >= 2
    assert all(item["questions_answered"] >= 1 for item in snapshots)
    audit_lengths = [len(item["audit_log"]) for item in snapshots]
    assert audit_lengths == sorted(audit_lengths)
    assert any(any(event.get("message") == "Knowledge save succeeded" for event in item["audit_log"])
               for item in snapshots)


@pytest.mark.asyncio
async def test_pipeline_attempts_retry_url_before_discovering_dashboard():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from app.nodes.open_survey import open_survey_node

    session = SimpleNamespace(
        activity_sink=None,
        page=SimpleNamespace(url="https://panel.test/survey/page-4"),
        open=AsyncMock(),
        dashboard_points_balance=AsyncMock(return_value=None),
        resume_link=AsyncMock(return_value="running"),
        note_survey_url=lambda url: None,
    )
    state = {
        "session": session,
        "account": {"url": "https://panel.test/dashboard"},
        "resume_survey_url": "https://panel.test/survey/page-4",
        "activity_log": [], "pages_visited": 0, "surveys_completed": 0,
        "saved_link_tried": False, "max_pages": 20,
    }
    result = await open_survey_node(state)
    session.open.assert_awaited_once_with(state["account"])
    session.resume_link.assert_awaited_once_with("https://panel.test/survey/page-4")
    assert result["status"] == "running"
    assert result["pages_visited"] == 1


@pytest.mark.asyncio
async def test_points_are_refreshed_after_dashboard_reports_no_survey():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from app.nodes.open_survey import open_survey_node

    session = SimpleNamespace(
        activity_sink=None,
        activity=[],
        page=SimpleNamespace(url="https://pollpoint.example/dashboard"),
        open=AsyncMock(),
        discover=AsyncMock(return_value="no_survey"),
        dashboard_points_balance=AsyncMock(side_effect=[9950, 10000]),
        take_survey_urls=lambda: [],
    )
    state = {
        "session": session,
        "account": {"url": "https://pollpoint.example/dashboard", "cookies": [{"name": "sid"}]},
        "activity_log": [],
        "pages_visited": 1,
        "surveys_completed": 1,
        "survey_complete": True,
        "survey_url": "https://pollpoint.example/surveys/active",
        "saved_link_tried": True,
        "max_pages": 20,
    }

    result = await open_survey_node(state)

    assert session.dashboard_points_balance.await_count == 2
    assert result["status"] == "success"
    point_events = [event for event in result["activity_log"] if "points_balance" in event]
    assert len(point_events) == 1
    assert point_events[0]["points_balance"] == 10000


@pytest.mark.asyncio
async def test_points_earned_are_logged_per_survey_and_for_the_run():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from app.nodes.open_survey import open_survey_node

    url = "https://pollpoint.example/dashboard"
    session = SimpleNamespace(
        activity_sink=None,
        page=SimpleNamespace(url=url),
        open=AsyncMock(),
        discover=AsyncMock(side_effect=["running", "running", "no_survey"]),
        # Start, after survey 1, after survey 2 (first read, refreshed read).
        dashboard_points_balance=AsyncMock(side_effect=[1000, 1050, 1120, 1130]),
        take_survey_urls=lambda: [],
        note_survey_url=lambda url: None,
    )
    state = {
        "session": session, "account": {"url": url, "cookies": []}, "activity_log": [],
        "pages_visited": 0, "surveys_completed": 0, "saved_link_tried": True, "max_pages": 20,
    }

    state = {**state, **await open_survey_node(state)}
    assert state["points_run_start"] == 1000 and state["points_before_survey"] == 1000

    state = {**state, **await open_survey_node({**state, "survey_complete": True, "surveys_completed": 1})}
    state = {**state, **await open_survey_node({**state, "survey_complete": True, "surveys_completed": 2})}

    assert state["status"] == "success"
    earned = [e for e in state["activity_log"] if "points_earned" in e]
    assert [e["points_earned"] for e in earned] == [50, 80]
    assert earned[0]["message"].startswith("Survey 1 earned +50 points")
    assert "1,050 → 1,130" in earned[1]["message"]
    totals = [e for e in state["activity_log"] if "points_earned_total" in e]
    assert len(totals) == 1 and totals[0]["points_earned_total"] == 130
    assert totals[0]["points_balance"] == 1130


@pytest.mark.asyncio
async def test_screened_out_survey_points_are_labelled_as_ended_early():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from app.nodes.open_survey import open_survey_node

    url = "https://pollpoint.example/dashboard"
    session = SimpleNamespace(
        activity_sink=None, page=SimpleNamespace(url=url), open=AsyncMock(),
        discover=AsyncMock(return_value="running"),
        dashboard_points_balance=AsyncMock(return_value=1010),
        take_survey_urls=lambda: [], note_survey_url=lambda url: None,
    )
    state = {
        "session": session, "account": {"url": url, "cookies": []}, "activity_log": [],
        "pages_visited": 2, "surveys_completed": 0, "survey_complete": True,
        "saved_link_tried": True, "max_pages": 20,
        "points_run_start": 1000, "points_before_survey": 1000, "points_surveys_counted": 0,
    }
    result = await open_survey_node(state)
    event = next(e for e in result["activity_log"] if "points_earned" in e)
    assert event["points_earned"] == 10
    assert event["message"].startswith("The survey that ended early earned +10 points")


def test_completion_email_mentions_points_earned(monkeypatch):
    from app.services import email_workflow

    sent = []

    class FakeSMTP:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def ehlo(self):
            pass

        def starttls(self, **kwargs):
            pass

        def login(self, *args):
            pass

        def send_message(self, message):
            sent.append(message.get_content())

    monkeypatch.setattr(email_workflow.smtplib, "SMTP", FakeSMTP)
    email_workflow._send_completion_email_sync("a@example.com", "app pass", {"points_earned": 130})
    email_workflow._send_completion_email_sync("a@example.com", "app pass", {})
    assert "Points earned: +130" in sent[0]
    assert "Points earned" not in sent[1]
