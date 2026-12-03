"""Real Chromium tests against local HTML; no Gemini or Supabase traffic."""

from unittest.mock import AsyncMock

import pytest

from app.browser.adapter import LoginFailed, ReviewRequired
from app.core.config import settings
from app.pipelines.survey_pipeline import run_survey_pipeline


@pytest.mark.asyncio
async def test_scoped_identical_options_and_multiple_fields(session):
    await session.page.set_content("""<form>
      <label>Name <input type="text" required></label>
      <fieldset><legend>Tea?</legend><label><input name="tea" type="radio" checked>Yes</label><label><input name="tea" type="radio">No</label></fieldset>
      <fieldset><legend>Coffee?</legend><label><input name="coffee" type="radio">Yes</label><label><input name="coffee" type="radio">No</label></fieldset>
      <fieldset><legend>Colors</legend><label><input type="checkbox" checked>Red</label><label><input type="checkbox">Blue</label></fieldset>
      <label>Country<select><option value="">Choose</option><option value="in">India</option></select></label>
    </form>""")
    questions = await session.extract()
    assert [q["text"] for q in questions] == ["Name", "Tea?", "Coffee?", "Colors", "Country"]
    for question, answer in zip(questions, ["Asha", "No", "Yes", ["Blue"], "India"], strict=True):
        await session.fill(question, answer)
    assert await session.page.locator("[name=tea]").nth(1).is_checked()
    assert await session.page.locator("[name=coffee]").first.is_checked()
    assert not await session.page.locator("[type=checkbox]").first.is_checked()
    assert await session.page.locator("select").input_value() == "in"
    await session.validate_page()


@pytest.mark.asyncio
async def test_hidden_controls_and_native_constraints(session):
    await session.page.set_content("""<form>
      <label hidden>Hidden<input type="text" required></label>
      <label>Age<input type="number" min="18" max="80" required></label>
      <label>Birthday<input type="date"></label>
      <label>Rating<input type="range" min="1" max="5" step="1"></label>
    </form>""")
    questions = await session.extract()
    assert len(questions) == 3
    assert questions[0]["min"] == "18"
    await session.fill(questions[0], "12")
    with pytest.raises(ReviewRequired, match="form rejected"):
        await session.validate_page()
    await session.fill(questions[0], "30")
    await session.fill(questions[1], "1996-03-01")
    await session.fill(questions[2], "4")
    await session.validate_page()


@pytest.mark.asyncio
async def test_next_submit_type_is_not_final_submit(session):
    await session.page.set_content('<button type="submit">Next</button>')
    assert await session.button("next_selector", "next|continue")
    assert await session.button("submit_selector", "submit|finish") is None


@pytest.mark.asyncio
async def test_no_survey_and_expired_session(session):
    await session.page.set_content("<p>No assignments available today</p>")
    assert await session.discover() == "no_survey"
    await session.page.set_content('<label>Password<input type="password"></label>')
    with pytest.raises(LoginFailed, match="no fallback email/password"):
        await session.discover()


@pytest.mark.asyncio
async def test_success_is_not_a_phrase_in_a_question(session):
    await session.page.set_content(
        '<label>What does responses recorded mean?<input type="text"></label>'
    )
    assert not await session.success()
    await session.page.set_content("<p>Your responses have been recorded</p>")
    assert await session.success()


@pytest.mark.asyncio
async def test_same_dom_with_changed_question_is_progress(session, monkeypatch):
    await session.page.set_content('<label id="label">First<input type="text"></label>')
    before = {(q["id"], q["text"], tuple(q["options"])) for q in await session.extract()}
    await session.page.evaluate(
        "document.querySelector('#label').firstChild.textContent = 'Second'"
    )
    monkeypatch.setattr(settings, "browser_timeout_ms", 500)
    await session.wait_changed(before)


def patch_pipeline(monkeypatch, session, html, answers, adapter=None, max_questions=100, saved_runs=None):
    from app.core import graph
    from app.nodes import load_account
    from app.pipelines import survey_pipeline

    async def open_page(account):
        session.adapter = {"settle_ms": 10, **(adapter or {})}
        # Mirror BrowserSession.open: navigation stays on the account's site.
        session.hosts = {"panel.test", *session.adapter.get("allowed_hosts", [])}
        await session.page.set_content(html)

    async def decide(state):
        return {
            "current_answer": answers[state["current_question"]["text"]],
            "answer_source": "fixture",
        }

    monkeypatch.setattr(session, "open", open_page)
    monkeypatch.setattr(survey_pipeline, "BrowserSession", lambda: session)
    monkeypatch.setattr(graph, "generate_answer_node", decide)
    monkeypatch.setattr(
        load_account.db,
        "get_account",
        AsyncMock(
            return_value={
                "url": "https://panel.test/",
                "is_active": True,
                "max_questions": max_questions,
            }
        ),
    )
    # Earlier runs are the source of saved survey links; never query a real database.
    monkeypatch.setattr(load_account.db, "list_run_logs", AsyncMock(return_value=saved_runs or []))
    monkeypatch.setattr(settings, "browser_timeout_ms", 600)


@pytest.mark.asyncio
async def test_pipeline_conditional_fields_then_next_then_confirm(session, monkeypatch):
    html = """<form onsubmit="event.preventDefault(); document.querySelector('#stage').innerHTML = '<label>Age<input type=number required></label><button type=button onclick=finish()>Submit</button>'">
      <div id="stage"><label>Name<input type="text" required></label>
      <fieldset><legend>Extra detail?</legend><label><input type="checkbox" onchange="if(this.checked) document.querySelector('#extra').innerHTML='<label>Detail<input type=text required></label>'">Yes</label></fieldset>
      <div id="extra"></div><button type="submit">Next</button></div>
    </form><script>function finish(){document.body.innerHTML='<p>Your responses have been recorded</p>'}</script>"""
    patch_pipeline(
        monkeypatch,
        session,
        html,
        {"Name": "Asha", "Extra detail?": ["Yes"], "Detail": "Test detail", "Age": "30"},
    )
    progress = []

    async def checkpoint(state):
        progress.append((state["questions_answered"], state.get("submission_attempted", False)))

    result = await run_survey_pipeline("fixture", progress_callback=checkpoint)
    assert result["status"] == "success", result
    assert result["questions_answered"] == 4
    assert result["pages_visited"] == 2
    assert progress[-1] == (4, True)
    assert not session.browser.is_connected()


@pytest.mark.asyncio
async def test_unconfirmed_submission_requires_review(session, monkeypatch):
    patch_pipeline(
        monkeypatch,
        session,
        "<label>Name<input type=text></label><button>Submit</button>",
        {"Name": "Asha"},
    )
    result = await run_survey_pipeline("fixture")
    assert result["status"] == "needs_review"
    assert result["submission_attempted"]
    assert not result["survey_complete"]
    assert not session.browser.is_connected()


@pytest.mark.asyncio
async def test_budget_and_missing_next_close_browser(session, monkeypatch):
    patch_pipeline(
        monkeypatch,
        session,
        "<label>One<input type=text></label><label>Two<input type=text></label>",
        {"One": "a"},
        max_questions=1,
    )
    result = await run_survey_pipeline("fixture")
    assert result["status"] == "needs_review"
    assert "budget" in result["review_reason"]
    assert result["questions_answered"] == 1
    assert not session.browser.is_connected()


@pytest.mark.asyncio
async def test_checkpoint_failure_prevents_submission(session, monkeypatch):
    patch_pipeline(
        monkeypatch,
        session,
        '<label>Name<input type=text></label><button onclick="window.submitted=true">Submit</button>',
        {"Name": "Asha"},
    )

    async def checkpoint(state):
        if state.get("submission_attempted"):
            raise RuntimeError("lease lost")

    result = await run_survey_pipeline("fixture", progress_callback=checkpoint)
    assert result["status"] == "needs_review"
    assert not result["submission_attempted"]
    assert not session.browser.is_connected()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text",
    [
        "You’re all caught up. There are no surveys waiting here right now.",
        "No surveys available right now",
        "No survey found",
        "It seems there is nothing for you at this time",
        "Ohh! We have not found the best survey to match your interest.",
    ],
)
async def test_empty_dashboard_wordings_are_no_survey(session, text):
    await session.page.set_content(f"<p>{text}</p>")
    assert await session.no_survey()


CHURN_SCRIPT = """<script>
  // Mimic ad/analytics tags: iframes constantly inserted and removed.
  setInterval(() => {
    const frame = document.createElement('iframe');
    frame.srcdoc = '<p>tracking</p>';
    document.body.appendChild(frame);
    setTimeout(() => frame.remove(), 15);
  }, 10);
</script>"""


@pytest.mark.asyncio
async def test_pipeline_survives_constant_iframe_churn(session, monkeypatch):
    html = f"""<form onsubmit="event.preventDefault()">
      <label>Name<input type="text" required></label>
      <fieldset><legend>Colour</legend><label><input type="radio" name="c">Blue</label>
      <label><input type="radio" name="c">Red</label></fieldset>
      <button type="button" onclick="document.querySelector('form').outerHTML='<p>Your responses have been recorded</p>'">Submit</button>
    </form>{CHURN_SCRIPT}"""
    patch_pipeline(monkeypatch, session, html, {"Name": "Asha", "Colour": "Blue"})
    result = await run_survey_pipeline("fixture", progress_callback=AsyncMock())
    assert result["status"] == "success", result.get("review_reason")
    assert result["questions_answered"] == 2


@pytest.mark.asyncio
async def test_question_frame_replaced_before_fill_is_reported_not_misfilled(session):
    from app.browser.adapter import FrameChanged

    await session.page.set_content(
        '<iframe id="survey" srcdoc="<label>Name<input type=text></label>"></iframe>'
    )
    await session.page.wait_for_timeout(300)
    question = next(q for q in await session.extract() if q["text"] == "Name")
    # The site swaps the iframe for a fresh copy (same content, new frame).
    await session.page.evaluate(
        "() => { const old = document.getElementById('survey'); const copy = old.cloneNode(); old.replaceWith(copy); }"
    )
    await session.page.wait_for_timeout(300)
    with pytest.raises(FrameChanged):
        await session.fill(question, "Asha")
    fresh = next(q for q in await session.extract() if q["text"] == "Name")
    await session.fill(fresh, "Asha")
    assert await session.matches(fresh, "Asha")
