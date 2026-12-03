import pytest_asyncio
from playwright.async_api import async_playwright

from app.browser.adapter import BrowserSession


@pytest_asyncio.fixture
async def session():
    instance = BrowserSession()
    instance.playwright = await async_playwright().start()
    instance.browser = await instance.playwright.chromium.launch()
    instance.context = await instance.browser.new_context()
    instance.page = await instance.context.new_page()
    instance.adapter = {"settle_ms": 10}
    instance.page.set_default_timeout(1200)
    yield instance
    await instance.close()
