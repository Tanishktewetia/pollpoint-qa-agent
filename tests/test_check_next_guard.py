from types import SimpleNamespace

import pytest
from playwright.async_api import Error as PlaywrightError

from app.browser.adapter import BrowserSession, ReviewRequired
from app.nodes.check_next import _click_next_with_readiness_retries, check_next_node


class Button:
    def __init__(self):
        self.clicks = 0

    async def click(self):
        self.clicks += 1


class Session:
    def __init__(self):
        self.next_button = Button()
        self.page = SimpleNamespace(url="https://panel.test/survey")

    async def settle(self): pass
    async def page_answered(self, _): return True
    async def validate_page(self, **_): return []
    async def button(self, name, _): return self.next_button if name == "next_selector" else None
    async def checkpoint(self, _): pass
    async def wait_changed(self, _):
        raise ReviewRequired("Next did not produce a new question page")
    async def read_page_errors(self): return []


@pytest.mark.asyncio
async def test_uncertain_next_click_is_not_repeated():
    browser = Session()
    question = {"id": "0:q", "text": "Age", "options": ["30", "40"]}
    state = {
        "session": browser,
        "answers_on_page": {"0:q": {"signature": ("Age", "radio", ["30", "40"]), "answer": "30"}},
        "page_questions": [question],
        "activity_log": [],
        "pages_visited": 1,
        "survey_start_page": 1,
        "max_pages": 50,
        "account": {"url": "https://panel.test"},
    }
    with pytest.raises(ReviewRequired, match="Next did not produce"):
        await check_next_node(state)
    assert browser.next_button.clicks == 1


@pytest.mark.asyncio
async def test_identical_page_reappearance_stops_before_another_click():
    browser = Session()
    question = {"id": "0:q", "text": "Age", "options": ["30", "40"]}
    state = {
        "session": browser,
        "answers_on_page": {"0:q": {"signature": ("Age", "radio", ["30", "40"]), "answer": "30"}},
        "page_questions": [question],
        "_last_completed_page_signature": (("0:q", "Age", ("30", "40")),),
        "_identical_page_visits": 2,
        "activity_log": [],
        "pages_visited": 3,
        "survey_start_page": 1,
        "max_pages": 50,
        "account": {"url": "https://panel.test"},
    }
    with pytest.raises(ReviewRequired, match="no-progress loop"):
        await check_next_node(state)
    assert browser.next_button.clicks == 0


@pytest.mark.asyncio
async def test_wait_changed_retries_readiness_without_replaying_action():
    browser = object.__new__(BrowserSession)
    browser.activity = []
    attempts = 0

    class Page:
        async def wait_for_timeout(self, _): pass

    browser.page = Page()

    async def check_access():
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise PlaywrightError("Timeout while waiting for element")

    async def success(): return True
    async def emit(message, kind="info", **_): browser.activity.append(message)

    browser.check_access = check_access
    browser.success = success
    browser.emit = emit
    await browser.wait_changed({("q", "Question", ())})
    assert attempts == 3
    assert len(browser.activity) == 2


@pytest.mark.asyncio
async def test_settle_retries_read_only_timeout_three_attempts():
    browser = object.__new__(BrowserSession)
    browser.activity = []
    calls = 0

    async def settle_once(**_):
        nonlocal calls
        calls += 1
        if calls < 3:
            raise PlaywrightError("Timeout waiting for page element")
        return None

    async def emit(message, kind="info", **_): browser.activity.append(message)

    browser._settle_once = settle_once
    browser.emit = emit
    await browser.settle()
    assert calls == 3
    assert len(browser.activity) == 2


@pytest.mark.asyncio
async def test_next_actionability_timeout_retries_up_to_three_times():
    class ReadinessButton:
        def __init__(self): self.clicks = 0
        async def click(self):
            self.clicks += 1
            if self.clicks < 3:
                raise PlaywrightError(
                    "Locator.click: Timeout 15000ms exceeded. Call log: waiting for locator to be visible"
                )

    class Session:
        def __init__(self):
            self.btn = ReadinessButton()
            self.messages = []
        async def success(self): return False
        async def survey_closed(self): return False
        async def extract(self): return [{"id": "q1", "text": "Age", "options": ["30"]}]
        async def emit(self, message, **_): self.messages.append(message)
        async def button(self, *_): return self.btn

    session = Session()
    await _click_next_with_readiness_retries(session, session.btn, {("q1", "Age", ("30",))})
    assert session.btn.clicks == 3
    assert len(session.messages) == 2
