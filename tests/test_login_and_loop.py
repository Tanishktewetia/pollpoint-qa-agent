"""End-to-end browser flow against a fake panel: cookie login, fallback login, many surveys."""

from unittest.mock import AsyncMock

import pytest

from app.core.config import settings
from app.pipelines.survey_pipeline import run_survey_pipeline

ORIGIN = "https://panel.test"
EMAIL, PASSWORD = "user@example.com", "correct-horse"

LOGIN = f"""<form id="login">
  <label>Email address<input id="email" name="email" type="email"></label>
  <label>Password<input id="password" name="password" type="password"></label>
  <p id="error" role="alert"></p>
  <button type="submit">Sign in</button>
</form>
<script>
document.getElementById('login').addEventListener('submit', event => {{
  event.preventDefault();
  if (email.value === '{EMAIL}' && password.value === '{PASSWORD}') {{
    document.cookie = 'sid=good; path=/';
    location.href = '/dashboard';
  }} else {{
    document.getElementById('error').textContent = 'Invalid email or password';
  }}
}});
</script>"""


def survey_page(number: int) -> str:
    return f"""<form onsubmit="event.preventDefault()">
  <label>Favourite colour {number}<input type="text" required></label>
  <button type="button" onclick="document.cookie='done{number}=1; path=/';
    document.body.innerHTML='<p>Your responses have been recorded</p>'">Submit</button>
</form>"""


async def serve_panel(session, survey_count):
    async def handle(route):
        request = route.request
        path = request.url.removeprefix(ORIGIN).split("?")[0]
        cookies = request.headers.get("cookie", "")
        logged_in = "sid=good" in cookies
        if path == "/login":
            body = LOGIN
        elif not logged_in:
            body = "<script>location.replace('/login?next=%2Fdashboard')</script>"
        elif path == "/dashboard":
            cards = [
                f'<article><h3>Survey {n}</h3><a href="/survey/{n}">Take survey</a></article>'
                for n in range(1, survey_count + 1)
                if f"done{n}=1" not in cookies
            ]
            body = "".join(cards) or "<p>No surveys available right now</p>"
        elif path.startswith("/survey/"):
            body = survey_page(int(path.rsplit("/", 1)[1]))
        else:
            return await route.fulfill(status=404, body="missing")
        await route.fulfill(status=200, content_type="text/html; charset=utf-8", body=f"<html><body>{body}</body></html>")

    await session.context.route(f"{ORIGIN}/**", handle)


def patch_run(monkeypatch, session, *, cookie="good", adapter=None):
    from app.core import graph
    from app.nodes import load_account
    from app.pipelines import survey_pipeline

    cookies = [{"name": "sid", "value": cookie, "url": ORIGIN}] if cookie else []

    async def decide(state):
        return {"current_answer": "Blue", "answer_source": "fixture"}

    monkeypatch.setattr(settings, "allow_private_network", True)
    monkeypatch.setattr(settings, "browser_timeout_ms", 3000)
    monkeypatch.setattr(survey_pipeline, "BrowserSession", lambda: session)
    monkeypatch.setattr(graph, "generate_answer_node", decide)
    monkeypatch.setattr(load_account.db, "list_run_logs", AsyncMock(return_value=[]))
    monkeypatch.setattr(
        load_account.db,
        "get_account",
        AsyncMock(
            return_value={
                "url": f"{ORIGIN}/dashboard",
                "is_active": True,
                "cookies": cookies,
                "adapter": {"settle_ms": 10, **(adapter or {})},
            }
        ),
    )
    return cookies


def messages(result):
    return [entry.get("message", "") for entry in result["activity_log"]]


@pytest.mark.asyncio
async def test_valid_cookies_complete_every_available_survey(session, monkeypatch):
    await serve_panel(session, survey_count=3)
    cookies = patch_run(monkeypatch, session)
    await session.context.add_cookies(cookies)

    result = await run_survey_pipeline("fixture")

    assert result["status"] == "success", result
    assert result["surveys_completed"] == 3
    assert result["questions_answered"] == 3
    assert "Completed 3 survey(s). No more surveys available." in messages(result)
    assert not any("email and password" in m for m in messages(result))


@pytest.mark.asyncio
async def test_expired_cookies_retry_then_fallback_login_succeeds(session, monkeypatch):
    await serve_panel(session, survey_count=2)
    cookies = patch_run(
        monkeypatch, session, cookie="expired", adapter={"email": EMAIL, "password": PASSWORD}
    )
    await session.context.add_cookies(cookies)

    result = await run_survey_pipeline("fixture")

    assert result["status"] == "success", (result.get("review_reason"), messages(result))
    assert result["surveys_completed"] == 2
    log = messages(result)
    assert sum("Cookie login attempt" in m for m in log) == 3
    assert "Logged in with the saved email and password." in log
    assert PASSWORD not in str(result)


@pytest.mark.asyncio
async def test_wrong_password_fails_with_clear_error(session, monkeypatch):
    await serve_panel(session, survey_count=1)
    cookies = patch_run(
        monkeypatch, session, cookie="expired", adapter={"email": EMAIL, "password": "wrong"}
    )
    await session.context.add_cookies(cookies)

    result = await run_survey_pipeline("fixture")

    assert result["status"] == "failed", result
    assert "incorrect email or password" in result["error"]
    assert "Invalid email or password" in result["error"]
    assert result["questions_answered"] == 0


@pytest.mark.asyncio
async def test_expired_cookies_without_credentials_fail(session, monkeypatch):
    await serve_panel(session, survey_count=1)
    cookies = patch_run(monkeypatch, session, cookie="expired")
    await session.context.add_cookies(cookies)

    result = await run_survey_pipeline("fixture")

    assert result["status"] == "failed", result
    assert "Cookies expired or invalid" in result["error"]
    assert "no fallback email/password" in result["error"]


@pytest.mark.asyncio
async def test_empty_dashboard_reports_no_survey(session, monkeypatch):
    await serve_panel(session, survey_count=0)
    cookies = patch_run(monkeypatch, session)
    await session.context.add_cookies(cookies)

    result = await run_survey_pipeline("fixture")

    assert result["status"] == "no_survey", result
    assert any("No survey available" in m for m in messages(result))


EXTERNAL = "https://surveys.external.test"


async def serve_survey_hub(session, outcomes):
    """A survey hub: async list, sort control, JS redirect to an external platform.

    outcomes maps survey number -> "complete" | "screenout" | "popup".
    """
    taken = set()

    async def handle(route):
        url = route.request.url
        if url.startswith(EXTERNAL):
            number = int(url.rsplit("/", 1)[1])
            taken.add(number)
            if outcomes[number] == "screenout":
                body = "<h1>Sorry, you did not qualify for this survey.</h1>"
            else:
                body = f"""<form onsubmit="event.preventDefault()">
                  <label>Favourite colour {number}<input type="text" required></label>
                  <button type="button" onclick="location.href='{ORIGIN}/Hub/Thanks'">Submit</button>
                </form>"""
        elif url.startswith(f"{ORIGIN}/Hub/Thanks"):
            body = "<p>Redirecting you back to your account.</p>"
        elif url.startswith(f"{ORIGIN}/Hub/Surveys"):
            cards = "".join(
                f"""<div class="survey-row"><span>SC{n} 80 Points</span>
                <input type="submit" value="Take Survey" onclick="setTimeout(() => {{
                  {'window.open' if outcomes[n] == 'popup' else 'location.assign'}('{EXTERNAL}/s/{n}');
                }}, 300)"></div>"""
                for n in outcomes
                if n not in taken
            )
            body = f"""<label>Sort By<select><option>Relevance</option><option>Points</option></select></label>
            <div id="list"></div>
            <script>setTimeout(() => {{ document.getElementById('list').innerHTML = {cards!r}; }}, 1200);</script>"""
        else:
            return await route.fulfill(status=404, body="missing")
        await route.fulfill(status=200, content_type="text/html; charset=utf-8", body=f"<html><body>{body}</body></html>")

    await session.context.route(f"{ORIGIN}/**", handle)
    await session.context.route(f"{EXTERNAL}/**", handle)


def patch_survey_hub(monkeypatch, session):
    patch_run(monkeypatch, session, cookie=None)
    from app.nodes import load_account

    load_account.db.get_account.return_value["url"] = f"{ORIGIN}/Hub/Surveys"


@pytest.mark.asyncio
async def test_survey_hub_external_surveys_popups_and_screenouts(session, monkeypatch):
    await serve_survey_hub(session, {1: "complete", 2: "screenout", 3: "popup"})
    patch_survey_hub(monkeypatch, session)

    result = await run_survey_pipeline("fixture")

    assert result["status"] == "success", (result.get("review_reason"), messages(result))
    assert result["surveys_completed"] == 2
    assert result["questions_answered"] == 2  # the Sort By control is never answered
    log = messages(result)
    assert any("did not qualify" in m or "ended early" in m for m in log), log
    assert "Completed 2 survey(s). No more surveys available." in log


def test_short_cookie_values_do_not_corrupt_audit_text():
    from app.services.secrets import redact

    cookies = [{"name": "flag", "value": "2"}, {"name": "sid", "value": "LONG-SESSION-SECRET"}]
    entry = {"timestamp": "2026-09-16T20:33:00+00:00", "message": "token LONG-SESSION-SECRET"}
    assert redact(entry, cookies) == {
        "timestamp": "2026-09-16T20:33:00+00:00",
        "message": "token [REDACTED]",
    }


async def serve_tile_dashboard(session, surveys):
    """A card-style dashboard: clickable survey tiles with no Start button, a Rewards
    link in the header, and an introduction page before the first question."""
    taken = set()

    async def handle(route):
        url = route.request.url
        if url.startswith(EXTERNAL):
            number = int(url.split("/s/")[1].split("?")[0])
            taken.add(number)
            if "page=2" in url:
                body = f"""<form onsubmit="event.preventDefault(); location.href='{ORIGIN}/account'">
                  <fieldset><legend>To confirm you are reading, please choose the option “strongly agree” here.</legend>
                  <label><input type="radio" name="a{number}">Agree</label>
                  <label><input type="radio" name="a{number}">Strongly agree</label></fieldset>
                  <button type="submit">Submit</button></form>"""
            else:
                body = f"""<p>This survey is on the topic of life in India.</p>
                  <p>Please click the forward button below to continue.</p>
                  <button onclick="location.href='{EXTERNAL}/s/{number}?page=2'">Next page</button>"""
        elif url.startswith(f"{ORIGIN}/rewards"):
            body = "<h1>Redeem your survey points</h1>"
        elif url.startswith(f"{ORIGIN}/account"):
            tiles = "".join(
                f"""<li><div role="button" tabindex="0" onclick="location.href='{EXTERNAL}/s/{n}'">
                  <span>Survey</span><h3>Research survey {n}</h3><p>Tell us your views by taking part in this survey</p>
                </div></li>"""
                for n in surveys
                if n not in taken
            )
            body = f"""<header><a href="/rewards">Rewards for surveys</a></header>
              <main>{f'<ol>{tiles}</ol>' if tiles else '<p>It seems there is nothing for you at this time</p>'}</main>"""
        else:
            return await route.fulfill(status=404, body="missing")
        await route.fulfill(status=200, content_type="text/html; charset=utf-8", body=f"<html><body>{body}</body></html>")

    await session.context.route(f"{ORIGIN}/**", handle)
    await session.context.route(f"{EXTERNAL}/**", handle)


@pytest.mark.asyncio
async def test_tile_dashboard_with_intro_page_and_attention_check(session, monkeypatch):
    from app.core import graph
    from app.nodes import generate_answer, load_account

    await serve_tile_dashboard(session, [1, 2])
    patch_run(monkeypatch, session, cookie=None)
    load_account.db.get_account.return_value["url"] = f"{ORIGIN}/account"
    # Use the real answering node: the attention check needs no model call.
    monkeypatch.setattr(graph, "generate_answer_node", generate_answer.generate_answer_node)

    result = await run_survey_pipeline("fixture")

    assert result["status"] == "success", (result.get("review_reason"), messages(result))
    assert result["surveys_completed"] == 2
    assert [entry["answer"] for entry in result["run_log"]] == ["Strongly agree", "Strongly agree"]
    log = messages(result)
    assert sum("introduction page" in m for m in log) == 2
    assert not any("Redeem" in m for m in log)


@pytest.mark.asyncio
async def test_empty_tile_dashboard_is_no_survey_and_ignores_rewards_link(session, monkeypatch):
    await serve_tile_dashboard(session, [])
    patch_run(monkeypatch, session, cookie=None)
    from app.nodes import load_account

    load_account.db.get_account.return_value["url"] = f"{ORIGIN}/account"
    result = await run_survey_pipeline("fixture")
    assert result["status"] == "no_survey", (result.get("review_reason"), messages(result))
