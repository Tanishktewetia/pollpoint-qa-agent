"""Regression cases found by independent browser review."""

import pytest
from test_browser import patch_pipeline

from app.core.config import settings
from app.pipelines.survey_pipeline import run_survey_pipeline


@pytest.mark.asyncio
async def test_native_radios_inside_accessible_group(session):
    await session.page.set_content(
        '<div role="radiogroup" aria-label="Country"><label><input type="radio" name="country">India</label><label><input type="radio" name="country">USA</label></div>'
    )
    questions = await session.extract()
    assert len(questions) == 1
    assert questions[0]["text"] == "Country"
    assert questions[0]["type"] == "radio"


@pytest.mark.asyncio
async def test_duplicate_values_select_by_option_identity(session):
    await session.page.set_content(
        '<label>Hobby<select><option value="same">Reading</option><option value="same">Music</option></select></label>'
    )
    question = (await session.extract())[0]
    await session.fill(question, "Music")
    assert (
        await session.page.locator("select").evaluate("el => el.selectedOptions[0].textContent")
        == "Music"
    )
    assert await session.matches(question, "Music")


@pytest.mark.asyncio
async def test_navigation_is_scoped_to_configured_survey(session):
    session.adapter = {"form_selector": "#survey", "settle_ms": 10}
    await session.page.set_content(
        '<button>Next</button><section id="survey"><label>Name<input type=text></label><button>Submit</button></section>'
    )
    assert await session.button("next_selector", "next") is None
    assert await session.button("submit_selector", "submit")


@pytest.mark.asyncio
async def test_cleared_answer_is_restored_before_submission(session, monkeypatch):
    html = """<form><label>Name<input id="name" type=text></label>
    <label>Country<input type=text oninput="document.querySelector('#name').value='' "></label>
    <button type=button onclick="document.body.innerHTML='<p>Your responses have been recorded</p>'">Submit</button></form>"""
    patch_pipeline(monkeypatch, session, html, {"Name": "Asha", "Country": "India"})
    result = await run_survey_pipeline("fixture")
    assert result["status"] == "success", result
    assert [e["question"] for e in result["run_log"]] == ["Name", "Country", "Name"]


@pytest.mark.asyncio
async def test_late_conditional_field_is_answered(session, monkeypatch):
    html = """<form><label>Country<input type=text oninput="setTimeout(() => { document.querySelector('#extra').innerHTML='<label>Age<input type=number required></label>' }, 1200)"></label>
    <div id=extra></div><button type=button onclick="document.body.innerHTML='<p>Your responses have been recorded</p>'">Submit</button></form>"""
    patch_pipeline(
        monkeypatch, session, html, {"Country": "India", "Age": "30"}, adapter={"settle_ms": 1500}
    )
    monkeypatch.setattr(settings, "browser_timeout_ms", 5000)
    result = await run_survey_pipeline("fixture")
    assert result["status"] == "success", result
    assert result["questions_answered"] == 2


@pytest.mark.asyncio
async def test_input_mutation_is_fenced_before_change(session, monkeypatch):
    html = (
        '<label>Name<input type=text oninput="window.changed=true"></label><button>Submit</button>'
    )
    patch_pipeline(monkeypatch, session, html, {"Name": "Asha"})
    checkpoints = []

    async def checkpoint(state):
        checkpoints.append(
            (state.get("submission_attempted"), await session.page.evaluate("!!window.changed"))
        )
        raise RuntimeError("lost lease")

    result = await run_survey_pipeline("fixture", progress_callback=checkpoint)
    assert checkpoints == [(True, False)]
    assert result["status"] == "needs_review"
    assert result["questions_answered"] == 0


@pytest.mark.asyncio
async def test_explicit_readiness_waits_for_panel(session, monkeypatch):
    session.adapter = {"readiness_selector": "#ready", "settle_ms": 0}
    monkeypatch.setattr(settings, "browser_timeout_ms", 1000)
    await session.page.set_content(
        '<label>Name<input type=text></label><div id=container></div><script>setTimeout(() => document.querySelector("#container").innerHTML="<span id=ready>Ready</span>",350)</script>'
    )
    await session.settle()
    assert await session.configured_visible("readiness_selector")


@pytest.mark.asyncio
async def test_pollpoint_age_optout_is_one_question(session):
    await session.page.set_content("""<fieldset><legend>How old are you?</legend>
      <input id="age" type="number" aria-label="How old are you?" min="0" max="120" disabled>
      <label><input type="checkbox" checked onchange="document.querySelector('#age').disabled=this.checked">Prefer not to say</label>
      </fieldset>""")
    questions = await session.extract()
    assert len(questions) == 1
    assert questions[0]["type"] == "number"
    assert questions[0]["decline_selector"]
    await session.fill(questions[0], "30")
    assert await session.matches(questions[0], "30")
    assert not await session.page.locator("input[type=checkbox]").is_checked()


@pytest.mark.asyncio
async def test_pollpoint_review_page_without_inputs(session, monkeypatch):
    html = """<main id="main-content"><form onsubmit="event.preventDefault(); document.querySelector('#stage').innerHTML='<h2>Ready to make it count?</h2><button type=button onclick=finish()>Submit &amp; earn 50 points</button>'">
    <div id="stage"><label>Name<input type=text></label><button type=submit>Next</button></div></form></main>
    <script>function finish(){document.body.innerHTML='<p>Your responses have been recorded</p>'}</script>"""
    patch_pipeline(
        monkeypatch,
        session,
        html,
        {"Name": "Asha"},
        adapter={
            "form_selector": "#main-content",
            "submit_selector": "button:has-text('Submit & earn')",
            "readiness_selector": "input[type=text]",
        },
    )
    result = await run_survey_pipeline("fixture")
    assert result["status"] == "success", result
    assert result["questions_answered"] == 1
    assert result["pages_visited"] == 2


@pytest.mark.asyncio
async def test_readiness_is_not_required_on_empty_dashboard(session, monkeypatch):
    session.adapter = {"readiness_selector": "#survey-ready", "settle_ms": 0}
    monkeypatch.setattr(settings, "browser_timeout_ms", 200)
    await session.page.set_content("<p>No assignments available today</p>")
    assert await session.discover() == "no_survey"


@pytest.mark.asyncio
async def test_input_triggered_success_does_not_require_old_ready_marker(session, monkeypatch):
    html = """<form id="survey"><span id="ready">Ready</span><label>Name<input type=text oninput="document.querySelector('#survey').hidden=true; document.querySelector('#ready').remove(); document.querySelector('#result').hidden=false"></label></form><p id=result hidden>Your responses have been recorded</p>"""
    patch_pipeline(
        monkeypatch, session, html, {"Name": "Asha"}, adapter={"readiness_selector": "#ready"}
    )
    result = await run_survey_pipeline("fixture")
    assert result["status"] == "success", result
    assert result["submission_attempted"]


@pytest.mark.asyncio
async def test_empty_loading_page_still_waits_for_readiness(session, monkeypatch):
    session.adapter = {"readiness_selector": "#ready", "settle_ms": 0}
    monkeypatch.setattr(settings, "browser_timeout_ms", 1000)
    await session.page.set_content(
        '<div id=loading>Loading</div><script>setTimeout(() => document.querySelector("#loading").innerHTML="<label>Name<input type=text></label><span id=ready>Ready</span>",350)</script>'
    )
    await session.settle()
    assert (await session.extract())[0]["text"] == "Name"


@pytest.mark.asyncio
async def test_dashboard_points_balance_uses_the_configured_selector_on_the_account_site(session):
    url = "https://pollpoint.example/dashboard"
    session.account = {"url": url}
    await session.page.route(
        url,
        lambda route: route.fulfill(
            content_type="text/html",
            body="<main><p>Survey A 50 points</p><div>Your balance</div><strong id=balance>9,950 points</strong></main>",
        ),
    )
    await session.page.goto(url)
    # Without a configured selector nothing is guessed (survey cards list rewards too).
    session.adapter = {}
    assert await session.dashboard_points_balance() is None
    session.adapter = {"points_selector": "#balance"}
    assert await session.dashboard_points_balance() == 9950

    other_url = "https://elsewhere.example/account"
    await session.page.route(
        other_url,
        lambda route: route.fulfill(content_type="text/html", body="<p>9,950 points</p>"),
    )
    await session.page.goto(other_url)
    assert await session.dashboard_points_balance() is None
