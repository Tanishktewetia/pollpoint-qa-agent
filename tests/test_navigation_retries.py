"""Browser navigation gets three total attempts before failing the run."""

import pytest

from app.browser.adapter import BrowserSession


class FakePage:
    def __init__(self, failures):
        self.failures = failures
        self.calls = 0

    async def goto(self, url, *, wait_until):
        self.calls += 1
        if self.calls <= self.failures:
            raise RuntimeError("simulated navigation failure")
        return url


@pytest.mark.asyncio
async def test_navigation_retries_and_succeeds_on_third_attempt():
    session = BrowserSession()
    session.page = FakePage(failures=2)
    events = []

    async def capture(message, kind="info", **details):
        events.append((message, kind, details))

    session.emit = capture

    result = await session._goto_with_retries("https://example.test/survey")

    assert result == "https://example.test/survey"
    assert session.page.calls == 3
    assert len(events) == 2


@pytest.mark.asyncio
async def test_navigation_stops_after_three_total_failures():
    session = BrowserSession()
    session.page = FakePage(failures=3)
    events = []

    async def capture(message, kind="info", **details):
        events.append((message, kind, details))

    session.emit = capture

    with pytest.raises(RuntimeError, match="simulated navigation failure"):
        await session._goto_with_retries("https://example.test/survey")

    assert session.page.calls == 3
    assert len(events) == 2
