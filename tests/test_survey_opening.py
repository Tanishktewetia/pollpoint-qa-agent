"""Opening a survey entry: a panel removes the tile as soon as it is opened, so an
opened survey must never be abandoned silently."""

from unittest.mock import AsyncMock

import pytest
from test_login_and_loop import ORIGIN, messages, patch_run

from app.core.config import settings
from app.pipelines.survey_pipeline import run_survey_pipeline
from app.services.supabase import client as db
from app.services.survey_links import pending_survey_link

TILE = '<article><h3>Survey 1</h3><a href="/survey/1">Take survey</a></article>'
QUESTION_PAGE = """<form onsubmit="event.preventDefault()">
  <label>Favourite colour<input type="text" required></label>
  <button type="button" onclick="document.body.innerHTML='<p>Your responses have been recorded</p>'">Submit</button>
</form>"""
# A cookie banner "Continue" next to the survey's own forward control: two matches.
INTRO_PAGE = """<div id="banner"><p>We use cookies</p><button onclick="banner.remove()">Continue</button></div>
<p>Welcome to this survey</p><a href="/survey/1/questions">Next page</a>"""
ICON_INTRO_PAGE = """<p>Welcome to this survey</p>
<button class="survey-forward-arrow" aria-label="Next page"><svg viewBox="0 0 20 20"><path d="M7 4l6 6-6 6" /></svg></button>
<script>document.querySelector(".survey-forward-arrow").onclick = () => document.body.innerHTML = `<form><label>Favourite colour<input type="text" required></label><button type="button" onclick="document.body.innerHTML='<p>Your responses have been recorded</p>'">Submit</button></form>`</script>"""
STUCK_PAGE = "<p>Loading your survey, please wait…</p>"


async def serve(session, pages, dashboard_after_open=None, dashboard=TILE):
    """pages: path -> body or callable(count) -> body."""
    opened = {"count": 0}

    async def handle(route):
        path = route.request.url.removeprefix(ORIGIN).split("?")[0]
        if path == "/dashboard":
            body = dashboard if not opened["count"] or dashboard_after_open is None else dashboard_after_open
        elif path in pages:
            if path.startswith("/survey/"):
                opened["count"] += 1
            page = pages[path]
            body = page(opened["count"]) if callable(page) else page
        else:
            return await route.fulfill(status=404, body="missing")
        await route.fulfill(
            status=200, content_type="text/html; charset=utf-8", body=f"<html><body>{body}</body></html>"
        )

    await session.context.route(f"{ORIGIN}/**", handle)
    return opened


def prepare(monkeypatch, session, saved_runs=None, form_timeout_ms=2500):
    patch_run(monkeypatch, session, adapter={"settle_ms": 10})
    monkeypatch.setattr(db, "list_run_logs", AsyncMock(return_value=saved_runs or []))
    monkeypatch.setattr(settings, "survey_form_timeout_ms", form_timeout_ms)


@pytest.mark.asyncio
async def test_ambiguous_forward_controls_still_open_the_survey(session, monkeypatch):
    """Two matching controls must not make the agent abandon an opened survey."""
    await serve(session, {"/survey/1": INTRO_PAGE, "/survey/1/questions": QUESTION_PAGE})
    prepare(monkeypatch, session)

    result = await run_survey_pipeline("fixture")

    assert result["status"] == "success", result
    assert result["questions_answered"] == 1
    assert not any("did not open a form" in m for m in messages(result))


@pytest.mark.asyncio
async def test_icon_only_forward_button_is_clicked(session, monkeypatch):
    await serve(session, {"/survey/1": ICON_INTRO_PAGE})
    prepare(monkeypatch, session)

    result = await run_survey_pipeline("fixture")

    assert result["status"] == "success", result
    assert result["questions_answered"] == 1


@pytest.mark.asyncio
async def test_screen_out_page_is_closed_and_not_saved_for_retry(session, monkeypatch):
    screen_out = """<main><h1>Thanks for your time</h1>
    <p>This survey wasn't the right match.</p>
    <p>We've credited 10 points to your account as a thank you.</p>
    <a href=\"/dashboard\">Home</a></main>"""
    await serve(session, {"/survey/1": screen_out}, dashboard_after_open="<p>No surveys available right now</p>")
    prepare(monkeypatch, session)

    result = await run_survey_pipeline("fixture")

    assert result["status"] == "no_survey", result
    assert not any("link is saved" in (e.get("message") or "") for e in result["activity_log"])
    assert pending_survey_link([{"audit_log": result["activity_log"]}]) is None
    assert any("closed or did not qualify" in (e.get("message") or "") for e in result["activity_log"])


@pytest.mark.asyncio
async def test_survey_that_never_shows_questions_is_saved_for_the_next_run(session, monkeypatch):
    await serve(session, {"/survey/1": STUCK_PAGE}, dashboard_after_open="<p>No surveys available right now</p>")
    prepare(monkeypatch, session)

    result = await run_survey_pipeline("fixture")

    assert result["status"] == "no_survey", result
    log = result["activity_log"]
    saved = [e for e in log if e.get("survey_link") == "opened"]
    assert saved, [e.get("message") for e in log]
    assert saved[-1]["survey_url"] == f"{ORIGIN}/survey/1"
    # The next run resumes it, because the tile is gone from the dashboard.
    assert pending_survey_link([{"audit_log": log}]) == f"{ORIGIN}/survey/1"
    # The failure is described well enough to debug without watching the run.
    assert any("Loading your survey" in (e.get("message") or "") for e in log)


@pytest.mark.asyncio
async def test_a_slow_survey_is_rescued_by_one_reload(session, monkeypatch):
    await serve(session, {"/survey/1": lambda count: STUCK_PAGE if count < 2 else QUESTION_PAGE})
    prepare(monkeypatch, session)

    result = await run_survey_pipeline("fixture")

    assert result["status"] == "success", result
    assert any("opened after a reload" in m for m in messages(result))


@pytest.mark.asyncio
async def test_saved_link_from_a_failed_opening_is_resumed_next_run(session, monkeypatch):
    """A saved survey is resumed before any new dashboard survey is opened."""
    await serve(session, {"/survey/saved": QUESTION_PAGE, "/survey/1": QUESTION_PAGE})
    prepare(
        monkeypatch,
        session,
        saved_runs=[{"audit_log": [
            {
                "message": "saved",
                "timestamp": "2099-01-01T00:00:00+00:00",
                "survey_url": f"{ORIGIN}/survey/saved",
                "survey_link": "opened",
            }
        ]}],
    )

    result = await run_survey_pipeline("fixture")

    assert result["status"] == "success", result
    assert result["questions_answered"] == 2
    logs = messages(result)
    resume_index = next(i for i, message in enumerate(logs) if "saved unfinished survey before checking the dashboard" in message)
    first_question_index = next(i for i, message in enumerate(logs) if "Question detected:" in message)
    assert resume_index < first_question_index
    assert any("Survey 2 opened" in m for m in logs)


@pytest.mark.asyncio
async def test_completing_a_survey_clears_every_link_it_used(session, monkeypatch):
    """The entry link and the page it redirects to are one survey, so both are closed."""
    await serve(
        session,
        {"/survey/1": '<script>location.replace("/survey/1/page?token=abc")</script>', "/survey/1/page": QUESTION_PAGE},
        dashboard_after_open="<p>No surveys available right now</p>",
    )
    prepare(monkeypatch, session)

    result = await run_survey_pipeline("fixture")

    assert result["status"] == "success", result
    links = [(e.get("survey_link"), e.get("survey_url")) for e in result["activity_log"] if e.get("survey_link")]
    opened = {url for state, url in links if state == "opened"}
    finished = {url for state, url in links if state == "finished"}
    assert opened and opened <= finished, links
    # Nothing is left for a later run to resume.
    assert pending_survey_link([{"audit_log": result["activity_log"]}]) is None


@pytest.mark.asyncio
async def test_selected_tile_does_not_shift_when_dashboard_list_changes(session, monkeypatch):
    """Removing a preceding tile must not make nth(1) lose the chosen entry."""
    await serve(session, {"/survey/1": QUESTION_PAGE})
    await session.page.goto(f"{ORIGIN}/dashboard")
    await session.page.set_content("""<button>Survey placeholder</button>
        <button onclick="location.href='/survey/1'">Take survey</button>""")
    session.account = {"url": f"{ORIGIN}/dashboard"}
    selected = session.page.locator("button").nth(1)
    original_element_handle = selected.element_handle

    async def capture_then_update(*args, **kwargs):
        handle = await original_element_handle(*args, **kwargs)
        await session.page.locator("button").first.evaluate("el => el.remove()")
        return handle

    monkeypatch.setattr(selected, "element_handle", capture_then_update)
    await session._follow_assignment(selected, set())

    assert session.page.url == f"{ORIGIN}/survey/1"
    assert await session._survey_questions()


@pytest.mark.asyncio
async def test_covered_tile_reports_actionable_reason_without_force_click(session):
    from app.browser.adapter import ReviewRequired

    await session.page.set_content("""<button>Take survey</button>
        <div style="position:fixed;inset:0;z-index:999">Blocking dialog</div>""")
    session.account = {"url": session.page.url}

    with pytest.raises(ReviewRequired, match="covered by another page element"):
        await session._follow_assignment(session.page.get_by_role("button"), set())
