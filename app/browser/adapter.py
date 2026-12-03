"""A conservative native-form adapter with explicit site overrides."""

from __future__ import annotations

import asyncio
import functools
import ipaddress
import re
import socket
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import async_playwright

from app.core.config import settings
from app.core.run_events import run_event

EXTRACT = Path(__file__).with_name("extract.js").read_text(encoding="utf-8")

# How many times saved cookies are retried before the email/password fallback.
COOKIE_LOGIN_ATTEMPTS = 3
NAVIGATION_ATTEMPTS = 3
FRAME_CHURN_READ_ATTEMPTS = 5
ASSIGNMENT_PATTERN = (
    r"(?:start|begin|take|open|continue|go|earn) (?:survey|assignment|reward|offer|points)"
)
# Buttons that move past an introduction/consent page without answering anything.
INTRO_NEXT_PATTERN = (
    r"^\s*(?:next(?: page| question)?|continue(?: to (?:the )?survey)?|start(?: (?:the )?survey| now)?"
    r"|begin(?: (?:the )?survey| now)?|take (?:the )?(?:survey|part)|get started|resume(?: survey)?"
    r"|let[’']?s (?:go|start|begin)|proceed|forward|got it|ok(?:ay)?|[>›→»])\s*$"
)
# Clickable dashboard tiles/cards that open a survey but have no "Start" wording.
# Account/navigation areas are excluded so the agent stays on the survey list and
# never wanders into rewards, history or settings pages.
SURVEY_TILE_FILTER = """el => {
  const text = (el.innerText || el.getAttribute('aria-label') || '').replace(/\\s+/g, ' ').trim();
  if (!text || text.length > 400 || !/\\bsurveys?\\b/i.test(text)) return false;
  if (/\\b(?:reward|redeem|redemption|cash ?out|withdraw|history|my account|profile|settings|refer|invite|log ?out|sign ?out|privacy|terms|help|faq)\\b/i.test(text)) return false;
  if (el.closest('nav, header, footer, [role=navigation], [role=banner], [role=contentinfo], [role=tablist], aside')) return false;
  const href = el.getAttribute('href');
  if (href !== null && (href === '' || href.startsWith('#') || href.startsWith('javascript:'))) return false;
  if (href && new URL(href, location.href).href.split('#')[0] === location.href.split('#')[0]) return false;
  // Prefer the innermost clickable tile rather than a wrapper around several.
  return !el.querySelector('a[href], button, [role=button], [role=link]');
}"""
LOGIN_BUTTON_PATTERN = (
    r"^\s*(?:sign ?in|log ?in|login|continue|submit|next|verify|confirm"
    r"|send(?: me)?(?: an?)?(?: login| verification| one[- ]time)? code|get(?: a)? code)\s*$"
)
# Path segments that mark a login page, e.g. /in-en/login/email.
LOGIN_PATH = re.compile(r"/(?:log-?in|sign-?in|signin)(?:/|$)", re.I)
COOKIE_REJECT_PATTERN = re.compile(
    r"^\s*(?:reject all(?: cookies)?|decline(?: all)?(?: cookies)?|only necessary(?: cookies)?|necessary only)\s*$",
    re.I,
)
# Dashboards carry list controls (filters, sorting) that are not survey questions.
DASHBOARD_CONTROL_PATTERN = re.compile(
    r"^\s*(?:sort(?: by)?|order by|filter(?: by)?|search|show|per page|items per page|category)\b",
    re.I,
)
# Pages that end a survey without completing it (external survey platforms).
SURVEY_CLOSED_PATTERN = re.compile(
    r"\b(?:(?:did not|didn[’']t|do not|don[’']t) qualify|not (?:been )?(?:qualified|eligible)"
    r"|quota (?:is |has been )?(?:full|reached|closed)|screened out"
    r"|survey (?:is |has )?(?:closed|ended|no longer available|not available)"
    r"|(?:already|previously) (?:taken|participated|completed) (?:in )?this survey"
    r"|(?:was|is|wasn't|was not) the right (?:match|fit)"
    r"|thanks for your time"
    r"|credited?\s+(?:you\s+)?(?:\d+|some)\s+(?:points?|credits?)"
    r"|no longer accepting responses)\b",
    re.I,
)
LOGIN_ERROR_SELECTORS = (
    "[role='alert'], [aria-live='assertive'], [aria-live='polite'], .error, .form-error, "
    ".text-danger, .text-red-500, .text-red-600, .alert-danger, [class*='error' i]"
)


def _masked_email(address):
    """j***@gmail.com: enough to recognise the inbox without printing it in full."""
    name, _, domain = str(address or "").partition("@")
    return f"{name[:1]}***@{domain}" if domain else "the saved email"


class ReviewRequired(Exception):
    """The browser cannot safely infer the next action from this page.

    ``permanent`` separates the two kinds of stop. A transient stop (a slow
    page, a control that never became ready, a browser hiccup) is retried
    automatically in a fresh browser. A permanent stop is caused by the
    account's configuration or needs a person (captcha, a host that is not
    allowed, an unsupported control), so retrying would only fail again.
    """

    def __init__(self, message: str = "", *, permanent: bool = False):
        super().__init__(message)
        self.permanent = permanent


class FrameChanged(Exception):
    """The frame holding a question was removed or replaced; re-read the page."""


# Errors Playwright raises when an iframe is removed or the document navigates
# while it is being inspected. Pages with ad/analytics iframes do this constantly.
_FRAME_CHURN_MARKERS = (
    "frame was detached",
    "frame has been detached",
    "execution context was destroyed",
    "cannot find context with specified id",
    "most likely because of a navigation",
)


def is_frame_churn(exc: BaseException) -> bool:
    return isinstance(exc, PlaywrightError) and any(
        marker in str(exc).lower() for marker in _FRAME_CHURN_MARKERS
    )


def retry_frame_churn(method):
    """Retry a read-only page scan when frames change underneath it.

    Only use on methods that do not click, type or submit anything, so a retry
    can never repeat an action on the website.
    """

    @functools.wraps(method)
    async def wrapper(self, *args, **kwargs):
        for attempt in range(FRAME_CHURN_READ_ATTEMPTS):
            try:
                return await method(self, *args, **kwargs)
            except PlaywrightError as exc:
                if not is_frame_churn(exc) or attempt + 1 >= FRAME_CHURN_READ_ATTEMPTS:
                    raise
                await asyncio.sleep(0.2 * (attempt + 1))

    return wrapper


class LoginFailed(Exception):
    """The account could not be authenticated. Nothing was submitted, so the run fails.

    Most login failures need new credentials or cookies and are permanent.
    Failures caused by timing (a code email that has not arrived yet, a login
    form that did not render) are marked transient and retried.
    """

    def __init__(self, message: str = "", *, permanent: bool = True):
        super().__init__(message)
        self.permanent = permanent


class BrowserSession:
    def __init__(self):
        self.playwright = self.browser = self.context = self.page = None
        self.adapter = {}
        self.account = {}
        self.hosts = set()
        self.address_cache = {}
        self.blocked_navigation = False
        self.progress_callback = None
        # Human-readable events raised inside the browser layer (login attempts etc.).
        self.activity = []
        self.activity_sink = None
        self.fallback_login_attempted = False
        # Assignments finished during this run, so a dashboard that keeps listing
        # a completed survey can never trap the agent in a loop.
        self.completed_assignments = set()
        self.current_assignment = None
        # Addresses the survey being worked on has used, so all of them can be
        # marked finished together (an entry link and its redirect are one survey).
        self.current_survey_urls = []
        # Set once a survey leaves the panel's own domain (external survey platform).
        self.visited_external = False
        # Question id -> the Frame object it was read from. Positions in
        # page.frames shift whenever an unrelated iframe is added or removed.
        self.question_frames = {}

    async def emit(self, message, kind="info", **details):
        event = run_event(message, kind=kind, **details)
        self.activity.append(event)
        if self.activity_sink:
            await self.activity_sink(event)

    async def _goto_with_retries(self, url, *, wait_until="domcontentloaded"):
        """Retry browser navigations up to three total attempts on any error."""
        for attempt in range(1, NAVIGATION_ATTEMPTS + 1):
            try:
                return await self.page.goto(url, wait_until=wait_until)
            except Exception as exc:
                if attempt >= NAVIGATION_ATTEMPTS:
                    raise
                await self.emit(
                    f"Page navigation failed on attempt {attempt}/{NAVIGATION_ATTEMPTS}; "
                    f"retrying ({type(exc).__name__}).",
                    kind="warning",
                    attempt=attempt,
                    max_attempts=NAVIGATION_ATTEMPTS,
                )

    async def _public_host(self, host):
        if settings.allow_private_network:
            return True
        if host not in self.address_cache:
            try:
                addresses = await asyncio.get_running_loop().getaddrinfo(
                    host, None, type=socket.SOCK_STREAM
                )
                self.address_cache[host] = bool(addresses) and all(
                    ipaddress.ip_address(x[4][0]).is_global for x in addresses
                )
            except (OSError, ValueError):
                self.address_cache[host] = False
        return self.address_cache[host]

    async def _route(self, route):
        request = route.request
        parsed = urlparse(request.url)
        if parsed.scheme not in ("http", "https"):
            return await route.continue_()
        # Private/internal addresses are always blocked unless explicitly enabled.
        allowed = await self._public_host(parsed.hostname)
        if request.is_navigation_request() and request.frame == self.page.main_frame:
            if self.restricted_navigation:
                allowed = allowed and parsed.hostname in self.hosts
            if not allowed:
                self.blocked_navigation = True
        if allowed:
            await route.continue_()
        else:
            await route.abort()

    @property
    def restricted_navigation(self):
        """The agent tests one site: navigation never leaves the account's own
        host plus the exact hosts listed in allowed_hosts."""
        return True

    def _dashboard_host(self):
        return urlparse(str(self.account.get("url") or "")).hostname

    async def dashboard_points_balance(self) -> int | None:
        """Read the points balance shown by the configured points_selector.

        Used to check the site's rewards ledger: the balance is read before and
        after each survey and the difference is logged. Only the
        account's own dashboard host is read, and nothing is read unless the
        account configures a selector.
        """
        selector = (self.adapter.get("points_selector") or "").strip()
        host = (urlparse(self.page.url).hostname or "").lower()
        if not selector or host != (self._dashboard_host() or "").lower():
            return None
        try:
            locator = self.page.locator(selector).first
            if not await locator.is_visible(timeout=2000):
                return None
            text = await locator.inner_text(timeout=2000)
        except PlaywrightError:
            return None
        match = re.search(r"\d[\d,]*", text)
        if match:
            digits = match.group(0).replace(",", "")
            if digits.isdigit() and len(digits) <= 9:
                return int(digits)
        return None

    def _note_external_host(self):
        dashboard_host = self._dashboard_host()
        current_host = urlparse(self.page.url).hostname if self.page else None
        if dashboard_host and current_host and current_host != dashboard_host:
            self.visited_external = True

    async def open(self, account):
        self.account = account
        self.adapter = account.get("adapter") or {}
        url = str(account["url"])
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or parsed.username or parsed.password:
            raise ReviewRequired("Use an HTTP(S) dashboard URL without embedded credentials.", permanent=True)
        if not await self._public_host(parsed.hostname):
            raise ReviewRequired(
                "Dashboard host is private or unresolved. Enable ALLOW_PRIVATE_NETWORK only for your trusted local panel.",
                permanent=True,
            )
        self.hosts = {parsed.hostname, *self.adapter.get("allowed_hosts", [])}

        if not hasattr(self, "browser") or not self.browser:
            self.playwright = await async_playwright().start()
            self.browser = await self.playwright.chromium.launch(headless=settings.browser_headless)
            self.context = await self.browser.new_context(
                viewport={"width": 1280, "height": 900}, service_workers="block"
            )
            cookies = account.get("cookies", [])
            if cookies:
                await self.context.add_cookies(cookies)
            self.page = await self.context.new_page()
            self.page.set_default_timeout(settings.browser_timeout_ms)
            await self.context.route("**/*", self._route)

        await self._goto_with_retries(url, wait_until="domcontentloaded")
        await self.page.wait_for_timeout(300)
        await self.ensure_logged_in()

    @retry_frame_churn
    async def login_form(self):
        """Return (frame, password locator) for a visible login wall, else (None, None)."""
        for frame in await self.allowed_frames():
            passwords = frame.locator("input[type='password']")
            try:
                for i in range(await passwords.count()):
                    if await passwords.nth(i).is_visible():
                        return frame, passwords.nth(i)
            except PlaywrightError as exc:
                # A child iframe removed mid-scan (ad/analytics churn) holds no
                # login wall; skip it instead of restarting the whole scan.
                if frame == self.page.main_frame or not is_frame_churn(exc):
                    raise
        if await self.configured_visible("login_selector"):
            return self.page.main_frame, None
        # Passwordless sign-in pages show only an email box or a code box
        # on a login address.
        if self._on_login_address() and (
            await self._visible_email_input(self.page.main_frame) or await self._otp_inputs()
        ):
            return self.page.main_frame, None
        return None, None

    def _on_login_address(self):
        if not self.page:
            return False
        current = urlparse(self.page.url)
        login_url = (self.adapter or {}).get("login_url")
        if login_url:
            configured = urlparse(login_url)
            if (
                current.hostname == configured.hostname
                and current.path.rstrip("/").startswith(configured.path.rstrip("/") or "/")
                and configured.path.rstrip("/")
            ):
                return True
        return bool(LOGIN_PATH.search(current.path))

    async def _first_visible(self, locator):
        for i in range(min(await locator.count(), 20)):
            if await locator.nth(i).is_visible():
                return locator.nth(i)
        return None

    async def _visible_email_input(self, frame):
        return await self._first_visible(
            frame.locator(
                "input[type='email'], input[autocomplete='username'], input[autocomplete='email'], "
                "input[name*='email' i], input[id*='email' i]"
            )
        )

    async def _otp_inputs(self):
        """The code entry: a row of single-character boxes or one code field."""
        frame = self.page.main_frame
        boxes = frame.locator(
            "input[maxlength='1']:not([type='hidden']):not([type='checkbox']):not([type='radio'])"
        )
        visible_boxes = [
            boxes.nth(i)
            for i in range(min(await boxes.count(), 12))
            if await boxes.nth(i).is_visible()
        ]
        if len(visible_boxes) >= 4:
            return visible_boxes
        single = await self._first_visible(
            frame.locator(
                "input[autocomplete='one-time-code'], input[name*='otp' i], input[id*='otp' i], "
                "input[name*='code' i], input[id*='code' i], input[aria-label*='code' i], "
                "input[placeholder*='code' i], input[name*='token' i], input[name*='pin' i]"
            )
        )
        return [single] if single else []

    async def _dismiss_cookie_banner(self):
        """Choose the privacy-preserving option so the banner cannot cover the login form."""
        button = await self._first_visible(
            self.page.get_by_role("button", name=COOKIE_REJECT_PATTERN)
        )
        if button:
            try:
                await button.click(timeout=2000)
                await self.page.wait_for_timeout(300)
                await self.emit("Closed the cookie banner (rejected optional cookies).")
            except PlaywrightError:
                pass

    async def _click_login_button(self, field):
        form = field.locator("xpath=ancestor::form[1]")
        scope = form if await form.count() else self.page.main_frame.locator("body")
        button = await self._first_visible(
            scope.locator("button[type='submit'], input[type='submit'], [data-cy='loginButton']")
        ) or await self._first_visible(
            scope.get_by_role("button", name=re.compile(LOGIN_BUTTON_PATTERN, re.I))
        )
        if button is None:
            await field.press("Enter")
            return
        # Sites enable the button only after validating the input.
        for _ in range(12):
            if await button.is_enabled():
                break
            await self.page.wait_for_timeout(250)
        if await button.is_enabled():
            await button.click()
        else:
            await field.press("Enter")

    async def _detect_captcha(self):
        body = (await self.page.locator("body").inner_text()).lower()
        if (
            "verify you are human" in body
            or "complete the captcha" in body
            or "cloudflare-turnstile" in body
            or await self.page.locator(
                "iframe[src*='recaptcha'], iframe[src*='hcaptcha'], .cf-turnstile"
            ).count()
            > 0
        ):
            raise ReviewRequired("Encountered a captcha. Please verify manually or check the site.", permanent=True)

    async def _login_page_after_load(self):
        """Single-page apps redirect to their login page only after
        their scripts run, so wait for the network to go quiet before deciding."""
        try:
            await self.page.wait_for_load_state("networkidle", timeout=8000)
        except PlaywrightError:
            pass
        for _ in range(8):
            frame, _ = await self.login_form()
            if frame:
                return frame
            await self.page.wait_for_timeout(250)
        return None

    def _page_path(self):
        parsed = urlparse(self.page.url)
        return f"{parsed.hostname}{parsed.path}"

    async def ensure_logged_in(self):
        """Cookies first (up to COOKIE_LOGIN_ATTEMPTS), then the fallback login."""
        url = str(self.account["url"])
        has_cookies = bool(self.account.get("cookies"))
        cookie_count = len(self.account.get("cookies") or [])
        if has_cookies:
            await self.emit(f"Checking whether the {cookie_count} saved cookies are accepted.")
        frame = await self._login_page_after_load()
        if not frame:
            if has_cookies:
                await self.emit(
                    f"Logged in with saved cookies ({self._page_path()}).", kind="success"
                )
            else:
                await self.emit(f"Dashboard opened without login ({self._page_path()}).")
            return
        if has_cookies:
            for attempt in range(1, COOKIE_LOGIN_ATTEMPTS + 1):
                await self.emit(
                    f"Cookie login attempt {attempt}/{COOKIE_LOGIN_ATTEMPTS}: the site showed its login page "
                    f"({self._page_path()}).",
                    kind="warning",
                )
                if attempt == COOKIE_LOGIN_ATTEMPTS:
                    break
                # Re-open the dashboard itself; reloading a /login redirect only
                # reloads the login page.
                await self.page.wait_for_timeout(1000)
                await self._goto_with_retries(url, wait_until="domcontentloaded")
                frame = await self._login_page_after_load()
                if not frame:
                    await self.emit(
                        f"Logged in with saved cookies ({self._page_path()}).", kind="success"
                    )
                    return
            await self.emit(
                f"The saved cookies were rejected {COOKIE_LOGIN_ATTEMPTS} times; switching to the fallback login.",
                kind="warning",
            )
        else:
            await self.emit(
                f"No cookies are saved and the site asks for login ({self._page_path()}).",
                kind="warning",
            )
        await self.fallback_login()

    async def fallback_login(self):
        """Log in when cookies fail: saved password, or a code emailed to the saved address."""
        has_cookies = bool(self.account.get("cookies"))
        email = (self.adapter.get("email") or "").strip()
        password = self.adapter.get("password") or ""
        app_password = self.adapter.get("email_app_password") or ""
        otp_mode = bool(self.adapter.get("requires_otp")) or bool(app_password and not password)
        cookie_note = (
            "Cookies expired or invalid"
            if has_cookies
            else "Login required and no cookies are saved"
        )
        if not email:
            raise LoginFailed(
                f"{cookie_note}, and no fallback email/password is saved for this account. "
                "Paste fresh cookies or add fallback login details."
            )
        if otp_mode and not app_password and not password:
            raise LoginFailed(
                f"{cookie_note}. This site logs in with an emailed code, but no email app password is "
                "saved, so the code cannot be read from the inbox."
            )
        if not otp_mode and not password:
            raise LoginFailed(
                f"{cookie_note}, and no fallback email/password is saved for this account. "
                "Paste fresh cookies or add login credentials."
            )
        if self.fallback_login_attempted:
            raise LoginFailed(
                "The site asked for login again after the fallback login. Check the account."
            )
        self.fallback_login_attempted = True

        await self.emit(
            "Fallback login method: email + login code sent to "
            f"{_masked_email(email)} (the inbox is read with the saved app password)."
            if otp_mode
            else f"Fallback login method: saved email ({_masked_email(email)}) + password."
        )
        login_url = self.adapter.get("login_url")
        if login_url:
            await self.emit(f"Opening the fallback login page: {login_url}")
            await self._goto_with_retries(login_url, wait_until="domcontentloaded")
            try:
                await self.page.wait_for_load_state("networkidle", timeout=8000)
            except PlaywrightError:
                pass
        else:
            await self.emit(f"Using the login page the site redirected to ({self._page_path()}).")
        await self._dismiss_cookie_banner()
        await self._detect_captcha()
        frame, password_input = await self.login_form()
        if password_input is not None and password:
            await self._password_login(frame, password_input, email, password, has_cookies)
            method = "the saved email and password"
        elif otp_mode:
            await self._otp_login(email, app_password, has_cookies)
            method = "the emailed login code"
        elif frame is None:
            raise LoginFailed(
                "The fallback login page did not show a login form. Check the fallback login URL."
            )
        else:
            raise LoginFailed(
                "A login screen was detected, but no password field could be found. If this site emails "
                "a login code, turn on 'Site sends a login code by email' and save an email app password."
            )
        await self.page.wait_for_load_state("domcontentloaded")
        await self.emit(f"Logged in with {method}.", kind="success")
        # Some sites land on a home page after login; always continue from the dashboard.
        dashboard = str(self.account["url"]).split("?")[0].rstrip("/")
        if self.page.url.split("?")[0].rstrip("/") != dashboard:
            await self._goto_with_retries(str(self.account["url"]), wait_until="domcontentloaded")
            await self.page.wait_for_timeout(500)
            frame, _ = await self.login_form()
            if frame:
                raise LoginFailed(
                    "Login appeared to succeed, but the dashboard still asks for login.",
                    permanent=False,
                )

    async def _wait_for_login_wall_to_clear(self, timeout_ms):
        """Return (still_on_login_page, site_error_text)."""
        error_text = ""
        frame = self.page.main_frame
        for _ in range(max(1, timeout_ms // 250)):
            await self.page.wait_for_timeout(250)
            frame, _ = await self.login_form()
            if not frame:
                return False, ""
            error_text = await self._login_error_text(frame)
            if error_text:
                break
        return True, error_text

    async def _password_login(self, frame, password_input, email, password, has_cookies):
        await self.emit(
            "Cookies did not log in; trying the saved email and password."
            if has_cookies
            else "No cookies saved; logging in with the saved email and password.",
            kind="warning",
        )
        email_input = await self._first_visible(
            frame.locator(
                "input[type='email'], input[autocomplete='username'], input[autocomplete='email'], "
                "input[name*='email' i], input[id*='email' i], input[name*='user' i], "
                "input[id*='user' i], input[name*='login' i], input[type='text']"
            )
        )
        if email_input is None:
            raise LoginFailed(
                "A login screen was detected, but no email/username field could be found."
            )
        await email_input.fill(email)
        await password_input.fill(password)

        form = password_input.locator("xpath=ancestor::form[1]")
        scope = form if await form.count() else frame.locator("body")
        submit = scope.locator("button[type='submit'], input[type='submit']")
        if not await submit.count():
            submit = scope.get_by_role("button", name=re.compile(LOGIN_BUTTON_PATTERN, re.I))
        if await submit.count() and await submit.first.is_visible():
            await submit.first.click()
        else:
            await password_input.press("Enter")

        blocked, error_text = await self._wait_for_login_wall_to_clear(settings.browser_timeout_ms)
        if blocked:
            await self._detect_captcha()
            detail = f" The site said: {error_text[:160]}" if error_text else ""
            raise LoginFailed(
                "Fallback login failed: incorrect email or password (or the cookies expired and the "
                f"credentials were rejected).{detail}"
            )

    async def _otp_login(self, email, app_password, has_cookies):
        from app.services.otp_mail import (
            MailboxLoginFailed,
            OtpNotFound,
            imap_host_for,
            wait_for_otp,
        )

        timeout = settings.otp_timeout_seconds
        email_input = await self._visible_email_input(self.page.main_frame)
        if email_input is None and not await self._otp_inputs():
            raise LoginFailed(
                "The login page has no email field for the emailed-code login. Check the fallback login URL."
            )
        requested_at = datetime.now(UTC)
        if email_input is not None:
            await self.emit(
                "Cookies did not log in; requesting a login code for the saved email."
                if has_cookies
                else "No cookies saved; requesting a login code for the saved email.",
                kind="warning",
            )
            await email_input.fill(email)
            requested_at = datetime.now(UTC)
            await self._click_login_button(email_input)
            await self.emit(
                f"Entered the email and requested a login code at {requested_at.strftime('%H:%M:%S')} UTC; "
                "waiting for the code entry screen."
            )

            code_inputs = []
            for _ in range(max(40, settings.browser_timeout_ms // 250)):
                await self.page.wait_for_timeout(250)
                code_inputs = await self._otp_inputs()
                if code_inputs:
                    break
                frame, _ = await self.login_form()
                if not frame:
                    return  # Logged in without a code.
                error_text = await self._login_error_text(frame)
                if error_text:
                    await self._detect_captcha()
                    raise LoginFailed(
                        f"The site did not accept the login email. The site said: {error_text[:160]}"
                    )
            if not code_inputs:
                await self._detect_captcha()
                raise LoginFailed(
                    "Requested a login code, but no code entry field appeared on the site.",
                    permanent=False,
                )
        else:
            await self.emit(
                "The code entry screen is already showing; reading the newest code email."
            )
        code_inputs = await self._otp_inputs()
        await self.emit(
            f"Code entry screen found ({len(code_inputs)} boxes)."
            if len(code_inputs) > 1
            else "Code entry screen found (one code field)."
        )

        dashboard_host = urlparse(str(self.account.get("url") or "")).hostname or ""
        labels = [
            part for part in dashboard_host.split(".") if part not in {"www", "account", "accounts"}
        ]
        sender_hint = (self.adapter.get("otp_sender") or "").strip() or (
            labels[-2] if len(labels) >= 2 else None
        )
        host = imap_host_for(email, self.adapter.get("imap_host")) or "an unknown mail server"
        await self.emit(
            f"Checking the inbox {_masked_email(email)} on {host} every {settings.otp_poll_seconds}s for up to "
            f"{max(1, round(timeout / 60))} minute(s), for an email from '{sender_hint or 'any sender'}' "
            "received after the code was requested."
        )

        async def inbox_progress(elapsed, remaining):
            await self.emit(
                f"No new code email yet ({int(elapsed)}s waited, {int(remaining)}s left)."
            )

        try:
            code = await wait_for_otp(
                email,
                app_password,
                since=requested_at,
                sender_hint=sender_hint,
                imap_host=self.adapter.get("imap_host"),
                timeout_seconds=timeout,
                on_progress=inbox_progress,
            )
        except (MailboxLoginFailed, OtpNotFound) as exc:
            await self.emit(str(exc), kind="warning")
            # A late code email is worth another attempt; a rejected mailbox login is not.
            raise LoginFailed(str(exc), permanent=isinstance(exc, MailboxLoginFailed)) from None
        await self.emit(
            f"Code email found in the inbox; entering the {len(code)}-digit code.", kind="success"
        )

        code_inputs = await self._otp_inputs()
        if not code_inputs:
            raise LoginFailed("The code entry field disappeared before the login code arrived.", permanent=False)
        # Many code forms submit themselves once the last digit is entered.
        if len(code_inputs) > 1:
            await code_inputs[0].click()
            await self.page.keyboard.type(code, delay=60)
            blocked, error_text = await self._wait_for_login_wall_to_clear(2000)
            if blocked and not error_text:
                try:
                    typed = "".join([await box.input_value(timeout=1000) for box in code_inputs])
                except PlaywrightError:
                    typed = code  # The boxes were replaced while navigating.
                if typed != code[: len(code_inputs)]:
                    for box, digit in zip(code_inputs, code, strict=False):
                        await box.fill(digit)
                    blocked, error_text = await self._wait_for_login_wall_to_clear(2000)
        else:
            await code_inputs[0].fill(code)
            blocked, error_text = await self._wait_for_login_wall_to_clear(2000)
        if blocked and not error_text:
            remaining = await self._otp_inputs()
            if remaining:
                await self._click_login_button(remaining[-1])
            blocked, error_text = await self._wait_for_login_wall_to_clear(
                settings.browser_timeout_ms
            )
        if blocked:
            await self._detect_captcha()
            detail = f" The site said: {error_text[:160]}" if error_text else ""
            raise LoginFailed(f"The site did not accept the emailed login code.{detail}")
        await self.emit(f"The site accepted the code ({self._page_path()}).")

    async def _login_error_text(self, frame):
        messages = []
        errors = frame.locator(LOGIN_ERROR_SELECTORS)
        for i in range(min(await errors.count(), 10)):
            element = errors.nth(i)
            try:
                if await element.is_visible():
                    text = (await element.inner_text(timeout=500)).strip()
                    if text and len(text) < 300:
                        messages.append(text)
            except Exception:
                pass
        return "; ".join(dict.fromkeys(messages))

    async def close(self):
        try:
            if self.browser:
                await self.browser.close()
        finally:
            if self.playwright:
                await self.playwright.stop()

    async def checkpoint(self, state):
        if self.progress_callback:
            activity = list(state.get("activity_log") or [])
            known = {
                (e.get("timestamp"), e.get("message")) for e in activity if isinstance(e, dict)
            }
            activity.extend(
                e for e in self.activity if (e.get("timestamp"), e.get("message")) not in known
            )
            activity.sort(key=lambda e: str(e.get("timestamp", "")))
            await self.progress_callback({**state, "activity_log": activity})

    @retry_frame_churn
    async def configured_visible(self, name):
        selector = self.adapter.get(name)
        if not selector:
            return False
        for frame in await self.allowed_frames():
            if await frame.locator(selector).first.is_visible():
                return True
        return False

    @retry_frame_churn
    async def allowed_frames(self):
        result = []
        for frame in self.page.frames:
            if frame.is_detached():
                continue
            if frame == self.page.main_frame:
                result.append(frame)
                continue
            host = urlparse(frame.url).hostname
            try:
                element = await frame.frame_element()
                visible = await element.is_visible()
            except Exception:
                # Ad/tracking iframes are frequently removed while being inspected.
                continue
            if visible and (not host or not self.restricted_navigation or host in self.hosts):
                result.append(frame)
        return result

    @retry_frame_churn
    async def settle(self, *, check_readiness=True):
        """Retry read-only readiness observation up to three times on browser timeouts."""
        for attempt in range(3):
            try:
                return await self._settle_once(check_readiness=check_readiness)
            except PlaywrightError as exc:
                if "timeout" not in str(exc).casefold():
                    raise
                if attempt == 2:
                    raise ReviewRequired(
                        "Browser page readiness timed out after 3 attempts. Verify the website before retrying."
                    ) from None
                await self.emit(
                    f"Browser readiness timed out; rechecking the page state (attempt {attempt + 2}/3).",
                    kind="warning",
                )

    @retry_frame_churn
    async def _settle_once(self, *, check_readiness=True):
        """Observe scoped DOM quietness; a site can expose an explicit ready marker.

        Arbitrary JavaScript timers cannot be inferred. For slow remote conditional
        work configure readiness_selector to match only after the panel is ready.
        """
        delay = self.adapter.get("settle_ms", 1500)
        for frame in await self.allowed_frames():
            try:
                root = frame.locator(self.adapter.get("form_selector") or "body").first
                if not await root.count():
                    continue
                if delay:
                    stable = await root.evaluate(
                        """(root, cfg) => new Promise(resolve => {
                      let quiet, done = false;
                      const finish = value => { if(done) return; done = true;
                        clearTimeout(quiet); clearTimeout(deadline); observer.disconnect(); resolve(value); };
                      const restart = () => { clearTimeout(quiet); quiet=setTimeout(() => finish(true), cfg.delay); };
                      // Ad/analytics tags keep inserting and removing iframes and scripts;
                      // those are not survey changes and must not keep the page "busy".
                      const NOISE = new Set(['IFRAME', 'SCRIPT', 'STYLE', 'LINK', 'NOSCRIPT', 'IMG']);
                      const isNoise = record => record.type === 'childList' &&
                        [...record.addedNodes, ...record.removedNodes].every(node => NOISE.has(node.nodeName)) &&
                        (record.addedNodes.length + record.removedNodes.length) > 0;
                      const observer = new MutationObserver(records => {
                        if (!records.every(isNoise)) restart();
                      });
                      const deadline=setTimeout(() => finish(false), cfg.timeout);
                      observer.observe(root, {subtree:true, childList:true, attributes:true, characterData:true});
                      restart();
                    })""",
                        {"delay": delay, "timeout": max(settings.browser_timeout_ms, delay + 500)},
                    )
                    if not stable:
                        raise ReviewRequired(
                            "The survey did not settle. Configure a readiness selector for this panel."
                        )
            except PlaywrightError as exc:
                # A child iframe vanished mid-scan: skip it. Main-frame churn
                # (navigation) is retried as a whole by the decorator.
                if is_frame_churn(exc) and frame != self.page.main_frame:
                    continue
                raise
        ready = self.adapter.get("readiness_selector")
        if ready and check_readiness:
            if await self.success() or await self.review_page():
                return
            for _ in range(max(1, settings.browser_timeout_ms // 200)):
                if await self.configured_visible("readiness_selector"):
                    return
                await self.page.wait_for_timeout(200)
            raise ReviewRequired(
                "The panel did not report readiness. Check its readiness selector."
            )

    async def check_access(self) -> bool:
        if self.blocked_navigation:
            raise ReviewRequired(
                "Navigation left the configured hosts. Add the assignment hostname to allowed hosts.",
                permanent=True,
            )
        self._note_external_host()
        await self._detect_captcha()
        frame, _ = await self.login_form()
        if frame:
            # The session expired mid-run. fallback_login refuses a second attempt
            # and reports missing credentials, so this can never loop.
            await self.emit("The site is asking for login.", kind="warning")
            await self.fallback_login()
            return True
        return False

    @retry_frame_churn
    async def no_survey(self):
        if await self.configured_visible("no_survey_selector"):
            return True
        body = (await self.page.locator("body").inner_text()).lower()
        return bool(
            re.search(
                r"\bno (?:new |available |more )?(?:surveys?|assignments?) (?:are )?"
                r"(?:available|today|right now|waiting|at the moment|for you)\b"
                r"|\bno assignments?\b|\bno surveys? found\b"
                r"|\b(?:you[’']re|you are) all caught up\b"
                r"|\bnothing (?:available |new )?for you (?:at this time|right now|at the moment|today)\b"
                r"|\b(?:have|has) not found (?:the best |any )?surveys?\b",
                body,
            )
        )

    async def success(self):
        if self.adapter.get("success_selector"):
            return await self.configured_visible("success_selector")
        body = (await self.page.locator("body").inner_text()).lower()
        matched = any(
            x in body
            for x in (
                "your responses have been recorded",
                "responses recorded",
                "survey submitted successfully",
                "assignment submitted successfully",
                "thank you for completing the survey",
                "thanks for making it count",
                "points earned",
                "has been saved",
            )
        )
        if matched and not await self.extract():
            return True

        # External survey platforms redirect back to the panel when they finish.
        self._note_external_host()
        if (
            self.visited_external
            and urlparse(self.page.url).hostname == self._dashboard_host()
            and not await self.extract()
        ):
            return True

        # If we have no questions, and we see the dashboard (assignment button or no_survey),
        # it means we successfully finished a survey and were redirected back.
        if not await self.extract():
            # Check if we returned to the exact dashboard URL
            account_url = str(self.account.get("url") or "")
            if account_url:
                current_url = self.page.url
                if account_url.split("?")[0].rstrip("/") == current_url.split("?")[0].rstrip("/"):
                    return True

            if await self.button("assignment_selector", ASSIGNMENT_PATTERN):
                return True
            if await self.no_survey():
                return True

        return False

    def _frame_key(self, frame):
        return "0" if frame == self.page.main_frame else f"f{id(frame):x}"

    @retry_frame_churn
    async def extract(self):
        questions = []
        for frame in await self.allowed_frames():
            root = frame.locator(self.adapter.get("form_selector") or "body").first
            try:
                if not await root.count() or not await root.is_visible():
                    continue
                rows = await root.evaluate(EXTRACT)
            except PlaywrightError as exc:
                # A child iframe vanished mid-scan: skip it. Main-frame churn
                # (navigation) is retried as a whole by the decorator.
                if is_frame_churn(exc) and frame != self.page.main_frame:
                    continue
                raise
            key = self._frame_key(frame)
            for row in rows:
                row["frame_key"] = key
                row["id"] = f"{key}:{row['id']}"
                self.question_frames[row["id"]] = frame
            questions.extend(rows)
        return questions

    @retry_frame_churn
    async def assignment_candidates(self):
        """Visible survey entry points on the dashboard, in page order, with a stable key."""
        explicit = self.adapter.get("assignment_selector")
        pattern = re.compile(ASSIGNMENT_PATTERN, re.I)
        found = []
        for frame in await self.allowed_frames():
            try:
                body = frame.locator("body")
                groups = (
                    [(body.locator(explicit), False)]
                    if explicit
                    else [
                        (
                            body.get_by_role("button", name=pattern).or_(
                                body.get_by_role("link", name=pattern)
                            ),
                            False,
                        ),
                        # Clickable survey tiles/cards without "Start survey" wording.
                        (
                            body.locator(
                                "[role=button], [role=link], a[href], button, "
                                "[class*='survey-tile' i], [class*='survey-card' i]"
                            ),
                            True,
                        ),
                    ]
                )
                for group, tiles_only in groups:
                    matches = []
                    for i in range(min(await group.count(), 200)):
                        candidate = group.nth(i)
                        if tiles_only and not await candidate.evaluate(SURVEY_TILE_FILTER):
                            continue
                        if await candidate.is_visible() and await candidate.is_enabled():
                            key = await candidate.evaluate(
                                """el => {
                                  const link = el.closest('a[href]');
                                  const href = el.getAttribute('href') || (link && link.getAttribute('href'));
                                  if (href && !href.startsWith('#')) return 'href:' + href.split('#')[0];
                                  const card = el.closest('article, li, [class*="card" i], [class*="tile" i]') || el.parentElement;
                                  return 'text:' + ((card && card.innerText) || el.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 300);
                                }"""
                            )
                            matches.append((candidate, key))
                    if matches:
                        found.extend(matches)
                        break
            except PlaywrightError as exc:
                # A child iframe vanished mid-scan: skip it. Main-frame churn
                # (navigation) is retried as a whole by the decorator.
                if is_frame_churn(exc) and frame != self.page.main_frame:
                    continue
                raise
        unique, seen = [], set()
        for candidate, key in found:
            if key not in seen:
                seen.add(key)
                unique.append((candidate, key))
        return unique

    @retry_frame_churn
    async def survey_closed(self):
        """A screen-out, full quota or closed survey: it ended without completion."""
        if await self.extract():
            return False
        body = await self.page.locator("body").inner_text()
        return bool(SURVEY_CLOSED_PATTERN.search(body))

    async def _survey_questions(self):
        """Extracted questions that are real survey fields, not list sort/filter controls."""
        return [
            q
            for q in await self.extract()
            if not DASHBOARD_CONTROL_PATTERN.match(q.get("text") or "")
        ]

    async def _wait_for_candidates(self):
        """Dashboards often load their survey list asynchronously after the page itself."""
        for _ in range(max(settings.browser_timeout_ms, 12000) // 500):
            if (
                await self.no_survey()
                or await self.assignment_candidates()
                or await self._survey_questions()
            ):
                return
            await self.page.wait_for_timeout(500)

    async def _follow_assignment(self, assignment, before_questions):
        """Click a survey entry and follow it: same page, redirect, or a new tab."""
        dashboard_url = str(self.account.get("url") or self.page.url)
        before_url = self.page.url
        before_pages = list(self.context.pages) if self.context else []
        # Candidate locators are positional within a live dashboard list. Keep
        # the selected DOM node: re-resolving nth() after a tile/list update can
        # click a different assignment or wait forever for a vanished index.
        entry = await assignment.element_handle()
        if entry is None:
            raise ReviewRequired(
                "The selected survey tile disappeared before opening. Refresh the dashboard and retry."
            )
        try:
            await entry.evaluate("el => el.removeAttribute('target')")
            await entry.click()
        except PlaywrightError as exc:
            details = str(exc).lower()
            if "not attached" in details or "detached" in details:
                reason = "The selected survey tile disappeared before it could be clicked. Refresh the dashboard and retry."
            elif "intercepts pointer events" in details:
                reason = "The survey tile is covered by another page element, such as a banner or dialog. Open the site, dismiss it, and retry."
            else:
                reason = "The selected survey tile could not be clicked. Open the site and check whether the tile is ready or blocked by a banner or dialog before retrying."
            await self.emit(reason, kind="warning")
            raise ReviewRequired(reason) from exc
        finally:
            await entry.dispose()
        for _ in range(max(settings.browser_timeout_ms * 2, 20000) // 250):
            await self.page.wait_for_timeout(250)
            new_pages = [
                p for p in (self.context.pages if self.context else []) if p not in before_pages
            ]
            if new_pages:
                self.page = new_pages[-1]
                self.page.set_default_timeout(settings.browser_timeout_ms)
                break
            if self.page.url != before_url:
                break
            if {q["text"] for q in await self._survey_questions()} - before_questions:
                break
        try:
            await self.page.wait_for_load_state("domcontentloaded")
        except Exception:
            pass
        opened = self.page.url
        self.current_survey_urls = []
        if opened.split("#")[0].rstrip("/") != dashboard_url.split("#")[0].rstrip("/"):
            # Do not persist a screen-out/closed page as a resumable survey.
            # Some sites remove the tile before displaying a final "not the right
            # match" page, so this check must happen before recording the link.
            if not await self.survey_closed():
                # The panel has now taken this survey off the dashboard; remember where it
                # lives so an interrupted run can come back to it.
                self.note_survey_url(opened)
                await self.emit(
                    f"Survey page opened: {opened}",
                    survey_url=opened,
                    survey_link="opened",
                )

    def note_survey_url(self, url):
        """Remember an address the current survey is served at."""
        if url and url not in self.current_survey_urls:
            self.current_survey_urls.append(url)

    def take_survey_urls(self):
        """Addresses of the survey that just ended; they are cleared as they are taken."""
        urls, self.current_survey_urls = list(self.current_survey_urls), []
        return urls

    def mark_assignment_complete(self):
        self.completed_assignments.add(self.current_assignment or f"page:{self.page.url}")

    async def _intro_next_button(self):
        """Find the forward control on a question-free intro page.

        Survey vendors often render the control as an icon-only ``button`` or an
        element containing only an SVG. Playwright's role/name lookup can miss
        those controls when the accessible name is not exposed, so inspect the
        common clickable elements and score their visible text/metadata instead.
        """
        explicit = self.adapter.get("next_selector")
        pattern = re.compile(INTRO_NEXT_PATTERN, re.I)
        candidates_selector = (
            explicit
            or "button, a, input[type='button'], input[type='submit'], "
            "[role='button'], [role='link'], [onclick], [tabindex], "
            "[class*='next' i], [class*='forward' i], [class*='arrow' i], [class*='chevron' i]"
        )
        ranked = []
        for frame in await self.allowed_frames():
            try:
                root = frame.locator(self.adapter.get("form_selector") or "body").first
                candidates = root.locator(candidates_selector)
                for i in range(min(await candidates.count(), 50)):
                    candidate = candidates.nth(i)
                    try:
                        if not await candidate.is_visible() or not await candidate.is_enabled():
                            continue
                        metadata = await candidate.evaluate("""el => ({
                            text: (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim(),
                            aria: el.getAttribute('aria-label') || '',
                            title: el.getAttribute('title') || '',
                            value: el.getAttribute('value') || '',
                            name: el.getAttribute('name') || '',
                            id: el.id || '',
                            className: typeof el.className === 'string' ? el.className : '',
                            hasSvg: !!el.querySelector('svg'),
                            inForm: !!el.closest('form')
                        })""")
                        label = " ".join(
                            str(metadata.get(k) or "")
                            for k in ("text", "aria", "title", "value", "name", "id", "className")
                        )
                        score = 100 if explicit else 0
                        if pattern.search(metadata.get("text", "")):
                            score += 30
                        if pattern.search(label):
                            score += 20
                        if metadata.get("inForm"):
                            score += 8
                        if metadata.get("hasSvg") and re.search(
                            r"(?:next|forward|continue|arrow|chevron|proceed)", label, re.I
                        ):
                            score += 25
                        if re.search(r"(?:next|forward|continue|arrow|chevron|proceed)", label, re.I):
                            score += 18
                        if metadata.get("hasSvg") and metadata.get("text") in ("", ">", "›", "→", "»"):
                            score += 6
                        if score:
                            ranked.append((score, candidate))
                    except PlaywrightError:
                        continue
            except PlaywrightError as exc:
                # A child iframe vanished mid-scan: skip it. Main-frame churn
                # (navigation) is retried as a whole by the decorator.
                if is_frame_churn(exc) and frame != self.page.main_frame:
                    continue
                raise
        if not ranked:
            return None
        ranked.sort(key=lambda item: item[0])
        return ranked[-1][1]

    async def page_summary(self, limit=300):
        """A short, human-readable description of the current page for the run log."""
        try:
            title = (await self.page.title())[:120]
        except PlaywrightError:
            title = ""
        try:
            text = re.sub(r"\s+", " ", await self.page.locator("body").inner_text()).strip()[:limit]
        except PlaywrightError:
            text = ""
        labels = []
        try:
            controls = self.page.get_by_role("button").or_(self.page.get_by_role("link"))
            for i in range(min(await controls.count(), 25)):
                control = controls.nth(i)
                if await control.is_visible():
                    label = re.sub(r"\s+", " ", await control.inner_text()).strip()[:40]
                    if label and label not in labels:
                        labels.append(label)
                if len(labels) >= 10:
                    break
        except PlaywrightError:
            pass
        return {
            "url": self.page.url,
            "title": title,
            "buttons": labels,
            "text": text,
        }

    async def _wait_for_form(self, timeout_ms=None):
        # External routers can pass through several redirects before the first question.
        intro_seen = 0
        banner_checked = False
        budget = timeout_ms or getattr(settings, "survey_form_timeout_ms", 45000)
        for step in range(max(budget, 2000) // 250):
            if (
                await self._survey_questions()
                or await self.no_survey()
                or await self.survey_closed()
            ):
                return
            # The survey host shows its own cookie banner on the first visit; it can
            # cover the form, so dismiss it once the page has had a moment to render.
            if not banner_checked and step >= 8:
                banner_checked = True
                await self._dismiss_cookie_banner()
            # An introduction page: no fields, just a forward button. Stop waiting
            # once it has been stable for about 2 seconds.
            intro_seen = intro_seen + 1 if await self._intro_next_button() else 0
            if intro_seen >= 8:
                return
            await self.page.wait_for_timeout(250)

    async def _click_through_intro(self, max_pages=3):
        """Advance past welcome/consent pages that contain no questions."""
        for _ in range(max_pages):
            if await self._survey_questions() or await self.survey_closed():
                return
            button = await self._intro_next_button()
            if not button:
                return
            before_url = self.page.url
            before_text = await self.page.locator("body").inner_text()
            await self.emit("Survey introduction page: clicking forward to reach the questions.")
            await button.click()
            for _ in range(max(settings.browser_timeout_ms, 10000) // 250):
                await self.page.wait_for_timeout(250)
                if (
                    self.page.url != before_url
                    or await self.page.locator("body").inner_text() != before_text
                ):
                    break
            await self.check_access()
            await self._wait_for_form()

    async def discover(self):
        """Open the next survey not yet completed in this run.

        Returns "running" when a survey form is open and "no_survey" when the
        dashboard has nothing left to do.
        """
        # Dashboard and no-assignment pages need not expose a survey-ready marker.
        await self.settle(check_readiness=False)
        await self.check_access()
        await self._wait_for_candidates()
        frame, _ = await self.login_form()
        if frame:
            # A late login redirect: log in, then scan the dashboard again.
            await self.check_access()
            return await self.discover()
        if await self.no_survey():
            await self.emit(f"The dashboard says no surveys are available ({self._page_path()}).")
            return "no_survey"
        dashboard = str(self.account.get("url") or self.page.url)
        tried = set()
        while True:
            pending = [
                (candidate, key)
                for candidate, key in await self.assignment_candidates()
                if key not in self.completed_assignments and key not in tried
            ]
            if not pending:
                break
            assignment, key = pending[0]
            tried.add(key)
            await self.emit(f"Dashboard entries available: {len(pending)}. Opening: {key[:160]}")
            href = await assignment.get_attribute("href")
            if (
                self.restricted_navigation
                and href
                and href.startswith(("http://", "https://"))
                and urlparse(href).hostname not in self.hosts
            ):
                raise ReviewRequired("Assignment opens another host. Add it to allowed hosts.", permanent=True)
            self.current_assignment = key
            self.visited_external = False
            before_questions = {q["text"] for q in await self._survey_questions()}
            await self._follow_assignment(assignment, before_questions)
            await self.check_access()
            await self._wait_for_form()
            await self._click_through_intro()
            if await self._survey_questions():
                await self.settle()
                return "running"

            # Opening an entry usually removes it from the dashboard, so a survey
            # that did not show its questions must not be silently abandoned.
            opened_url = self.page.url
            left_dashboard = opened_url.split("#")[0].rstrip("/") != dashboard.split("#")[0].rstrip(
                "/"
            )
            if left_dashboard and not await self.survey_closed():
                summary = await self.page_summary()
                await self.emit(
                    f"The survey page opened but showed no questions yet ({summary['title'] or 'no title'}). "
                    f"Reloading it once. Controls seen: {', '.join(summary['buttons']) or 'none'}.",
                    kind="warning",
                    survey_url=opened_url,
                )
                await self._goto_with_retries(opened_url, wait_until="domcontentloaded")
                await self._dismiss_cookie_banner()
                await self.check_access()
                await self._wait_for_form()
                await self._click_through_intro()
                if await self._survey_questions():
                    await self.emit("The survey opened after a reload.", kind="success")
                    await self.settle()
                    return "running"

            self.completed_assignments.add(key)
            if await self.survey_closed():
                await self.emit(
                    "A survey was closed or did not qualify; skipping it.", kind="warning"
                )
            elif left_dashboard:
                summary = await self.page_summary()
                # Saving the link lets the next run resume this survey even though the
                # panel has already taken it off the dashboard.
                await self.emit(
                    "This survey opened but never showed its questions, so its link is saved and the "
                    f"next run will resume it: {opened_url} | page: {summary['title'] or 'no title'} | "
                    f"controls: {', '.join(summary['buttons']) or 'none'} | text: {summary['text'][:200]}",
                    kind="warning",
                    survey_url=opened_url,
                    survey_link="opened",
                )
            else:
                summary = await self.page_summary()
                await self.emit(
                    "A dashboard entry did not open anything; skipping it. "
                    f"Controls seen: {', '.join(summary['buttons']) or 'none'}.",
                    kind="warning",
                )
            await self._goto_with_retries(dashboard, wait_until="domcontentloaded")
            await self.settle(check_readiness=False)
            await self.check_access()
            await self._wait_for_candidates()
        if not tried and await self._survey_questions():
            # The form lives directly on the dashboard page.
            key = f"page:{self.page.url.split('#')[0]}"
            if key in self.completed_assignments:
                return "no_survey"
            self.current_assignment = key
            await self.settle()
            return "running"
        return "no_survey"

    async def resume_link(self, url):
        """Open a saved survey URL after its dashboard tile disappeared.

        Returns "running" when a survey form is showing, "closed" when the survey
        ended early, and "expired" when the link no longer leads to a survey.
        """
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or parsed.username or parsed.password:
            return "expired"
        if self.restricted_navigation and parsed.hostname not in self.hosts:
            raise ReviewRequired(
                "The saved survey link opens another host. Add it to allowed hosts.",
                permanent=True,
            )
        key = f"link:{url.split('#')[0]}"
        if key in self.completed_assignments:
            return "expired"
        self.current_assignment = key
        self.visited_external = False
        self.current_survey_urls = [url]
        await self._goto_with_retries(url, wait_until="domcontentloaded")
        logged_in = await self.check_access()
        if logged_in:
            await self.emit(
                "Authenticated successfully; reopening the supplied survey continuation link."
            )
            await self._goto_with_retries(url, wait_until="domcontentloaded")
            if await self.check_access():
                raise LoginFailed(
                    "The continuation link still requires login after authentication. Check the saved session."
                )
        self._note_external_host()
        await self._wait_for_form()
        await self._click_through_intro()
        if await self._survey_questions():
            await self.settle()
            return "running"
        self.completed_assignments.add(key)
        return "closed" if await self.survey_closed() else "expired"

    @retry_frame_churn
    async def review_page(self):
        if await self.extract():
            return False
        submit = await self.button(
            "submit_selector",
            r"submit(?: (?:survey|assignment|responses))?|finish|done|complete survey",
        )
        if not submit:
            return False
        for frame in await self.allowed_frames():
            try:
                root = frame.locator(self.adapter.get("form_selector") or "body").first
                headings = root.get_by_role(
                    "heading",
                    name=re.compile(r"^(?:review(?: your answers)?|ready to make it count\?)$", re.I),
                )
                if await headings.count() and await headings.first.is_visible():
                    return True
            except PlaywrightError as exc:
                # A child iframe vanished mid-scan: skip it. Main-frame churn
                # (navigation) is retried as a whole by the decorator.
                if is_frame_churn(exc) and frame != self.page.main_frame:
                    continue
                raise
        return False

    @retry_frame_churn
    async def button(self, key, name):
        visible = []
        ranked_controls = []
        for frame in await self.allowed_frames():
            try:
                root = (
                    frame.locator(self.adapter.get("form_selector") or "body").first
                    if key != "assignment_selector"
                    else frame.locator("body")
                )
                explicit = self.adapter.get(key)
                if explicit:
                    candidates = root.locator(explicit)
                else:
                    pattern = re.compile(name, re.I)
                    if key in {"next_selector", "submit_selector"}:
                        candidates = root.locator(
                            "button, a, input[type='button'], input[type='submit'], "
                            "[role='button'], [role='link'], [onclick], [tabindex], "
                            "[class*='next' i], [class*='continue' i], [class*='submit' i], "
                            "[class*='finish' i], [class*='forward' i], [class*='arrow' i], [class*='chevron' i]"
                        )
                    else:
                        candidates = root.get_by_role("button", name=pattern).or_(
                            root.get_by_role("link", name=pattern)
                        )
                for i in range(min(await candidates.count(), 80)):
                    candidate = candidates.nth(i)
                    try:
                        if not await candidate.is_visible() or not await candidate.is_enabled():
                            continue
                        if explicit or key not in {"next_selector", "submit_selector"}:
                            visible.append(candidate)
                            continue
                        metadata = await candidate.evaluate("""el => ({
                            text: (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim(),
                            aria: el.getAttribute('aria-label') || '', title: el.getAttribute('title') || '',
                            value: el.getAttribute('value') || '', name: el.getAttribute('name') || '',
                            id: el.id || '', className: typeof el.className === 'string' ? el.className : '',
                            hasSvg: !!el.querySelector('svg')
                        })""")
                        label = " ".join(
                            str(metadata.get(k) or "")
                            for k in ("text", "aria", "title", "value", "name", "id", "className")
                        )
                        if pattern.search(label) or (
                            metadata.get("hasSvg")
                            and re.search(
                                r"(?:next|continue|submit|finish|done|complete|forward|arrow|chevron)",
                                label,
                                re.I,
                            )
                        ):
                            score = 0
                            if pattern.search(metadata.get("text", "")):
                                score += 30
                            if pattern.search(metadata.get("aria", "")):
                                score += 25
                            if pattern.search(metadata.get("title", "")):
                                score += 20
                            if pattern.search(metadata.get("className", "")):
                                score += 15
                            if metadata.get("hasSvg"):
                                score += 5
                            ranked_controls.append((score, len(ranked_controls), candidate))
                    except PlaywrightError:
                        continue
            except PlaywrightError as exc:
                # A child iframe vanished mid-scan: skip it. Main-frame churn
                # (navigation) is retried as a whole by the decorator.
                if is_frame_churn(exc) and frame != self.page.main_frame:
                    continue
                raise
        if ranked_controls and key in {"next_selector", "submit_selector"} and not explicit:
            ranked_controls.sort(key=lambda item: (item[0], item[1]))
            visible = [ranked_controls[-1][2]]
        if len(visible) > 1:
            if key == "assignment_selector":
                # A check processes one available assignment in dashboard order.
                return visible[0]
            raise ReviewRequired(
                f"Several {key.replace('_selector', '')} controls match; narrow the site selector.",
                permanent=True,
            )
        return visible[0] if visible else None

    def control(self, question, selector=None):
        frame = self.question_frames.get(question.get("id"))
        if frame is None or frame.is_detached():
            raise FrameChanged("The part of the page holding this question was reloaded.")
        return frame.locator(selector or question["selector"])

    async def fill(self, question, answer):
        try:
            await self._fill(question, answer)
        except PlaywrightError as exc:
            if is_frame_churn(exc):
                raise FrameChanged("The page changed while filling this question.") from None
            raise

    async def _fill(self, question, answer):
        if question.get("decline_selector"):
            await self.control(question, question["decline_selector"]).set_checked(False)
        kind = question["type"]
        if kind in ("radio", "checkbox"):
            answers = answer if isinstance(answer, list) else [answer]
            if kind == "radio":
                for option in question["option_controls"]:
                    if option["text"] in answers:
                        await self.control(question, option["selector"]).set_checked(True)
            for option in question["option_controls"]:
                control = self.control(question, option["selector"])
                checked = option["text"] in answers
                if kind == "checkbox" or checked:
                    await control.set_checked(checked)
                if await control.is_checked() != checked:
                    raise ReviewRequired("The selected options did not match the planned answer.")
        elif kind == "dropdown":
            values = answer if isinstance(answer, list) else [answer]
            indices = [x["index"] for x in question["option_controls"] if x["text"] in values]
            await self.control(question).select_option(index=indices)
            if not await self.matches(question, answer):
                raise ReviewRequired("The dropdown did not retain the selected answer.")
        elif kind == "range":
            control = self.control(question)
            await control.evaluate(
                "(el, value) => {el.value = value; el.dispatchEvent(new Event('input', {bubbles:true})); el.dispatchEvent(new Event('change', {bubbles:true}));}",
                str(answer),
            )
            if float(await control.input_value()) != float(answer):
                raise ReviewRequired("The slider did not retain the selected answer.")
        elif kind in ("text", "number", "email", "date"):
            control = self.control(question)
            await control.fill(str(answer))
            if await control.input_value() != str(answer):
                raise ReviewRequired("The field did not retain the answer.")
        else:
            raise ReviewRequired(f"Unsupported question control: {kind}.", permanent=True)

    async def matches(self, question, answer):
        """Compare actual retained state, not merely a past successful action."""
        if (
            question.get("decline_selector")
            and await self.control(question, question["decline_selector"]).is_checked()
        ):
            return False
        kind = question["type"]
        answers = answer if isinstance(answer, list) else [answer]
        if kind in ("radio", "checkbox"):
            for option in question["option_controls"]:
                if await self.control(question, option["selector"]).is_checked() != (
                    option["text"] in answers
                ):
                    return False
            return True
        if kind == "dropdown":
            labels = await self.control(question).evaluate(
                "el => Array.from(el.selectedOptions).map(x => x.textContent.replace(/\\s+/g, ' ').trim())"
            )
            return sorted(labels) == sorted(answers)
        value = await self.control(question).input_value()
        if kind == "range":
            return float(value) == float(answer)
        return value == str(answer)

    @retry_frame_churn
    async def page_answered(self, saved_answers):
        for question in await self.extract():
            saved = saved_answers.get(question["id"])
            signature = (question["text"], question["type"], question["options"])
            if (
                not saved
                or saved["signature"] != signature
                or not await self.matches(question, saved["answer"])
            ):
                return False
        return True

    @retry_frame_churn
    async def validate_page(self, *, raise_on_error: bool = True):
        """Check HTML5 constraint validity. Returns error list; raises only if requested."""
        errors = []
        for frame in await self.allowed_frames():
            try:
                root = frame.locator(self.adapter.get("form_selector") or "body").first
                if not await root.count():
                    continue
                invalid = await root.evaluate(
                    "root => Array.from(root.querySelectorAll('input,select,textarea')).filter(el => el.getClientRects().length && el.willValidate && !el.validity.valid).map(el => ({name: el.name || el.id || 'field', message: el.validationMessage}))"
                )
                errors.extend(invalid)
            except PlaywrightError as exc:
                # A child iframe vanished mid-scan: skip it. Main-frame churn
                # (navigation) is retried as a whole by the decorator.
                if is_frame_churn(exc) and frame != self.page.main_frame:
                    continue
                raise
        if errors and raise_on_error:
            messages = [f"{e['name']}: {e['message']}" for e in errors[:3]]
            raise ReviewRequired("The form rejected an answer: " + "; ".join(messages))
        return errors

    @retry_frame_churn
    async def read_page_errors(self):
        """Read visible error/warning messages on the page (site-rendered, not just HTML5)."""
        errors = []
        for frame in await self.allowed_frames():
            try:
                root = frame.locator(self.adapter.get("form_selector") or "body").first
                if not await root.count():
                    continue
                # Common error/alert selectors used by survey sites
                for sel in (
                    "[role='alert']",
                    ".error",
                    ".field-error",
                    ".validation-error",
                    ".invalid-feedback",
                    ".form-error",
                    ".text-danger",
                    ".text-red-500",
                    ".text-red-600",
                    ".err-msg",
                    ".alert-danger",
                    ".alert-warning",
                ):
                    for el in await root.locator(sel).all():
                        try:
                            if await el.is_visible(timeout=500):
                                txt = (await el.inner_text(timeout=1000)).strip()
                                if txt and len(txt) < 500:
                                    errors.append(txt)
                        except Exception:
                            pass
                # Also read HTML5 constraint violations
                html5_errors = await root.evaluate(
                    "root => Array.from(root.querySelectorAll('input,select,textarea')).filter(el => el.getClientRects().length && el.willValidate && !el.validity.valid).map(el => (el.name || el.id || 'field') + ': ' + el.validationMessage)"
                )
                errors.extend(html5_errors)
            except PlaywrightError as exc:
                # A child iframe vanished mid-scan: skip it. Main-frame churn
                # (navigation) is retried as a whole by the decorator.
                if is_frame_churn(exc) and frame != self.page.main_frame:
                    continue
                raise
        return list(dict.fromkeys(errors))  # deduplicate preserving order

    async def wait_changed(self, before):
        """Wait for navigation after a single click; retries observe only, never click again."""
        for attempt in range(3):
            try:
                for _ in range(max(1, settings.browser_timeout_ms // 200)):
                    await self.page.wait_for_timeout(200)
                    await self.check_access()
                    if await self.success() or await self.survey_closed():
                        return
                    after = await self.extract()
                    if not after:
                        if await self.button(
                            "submit_selector",
                            r"submit(?: (?:survey|assignment|responses))?|finish|done|complete survey",
                        ):
                            return
                        if (
                            await self.button("assignment_selector", ASSIGNMENT_PATTERN)
                            or await self.no_survey()
                        ):
                            return
                    if {
                        (q["id"], q["text"], tuple(q["options"])) for q in after
                    } != before and after:
                        return
                raise ReviewRequired(
                    "Next did not produce a new question page. Check validation or the next selector."
                )
            except PlaywrightError as exc:
                if "timeout" not in str(exc).casefold():
                    raise
                if attempt == 2:
                    raise ReviewRequired(
                        "Browser page readiness timed out after 3 observation attempts. Verify the website before retrying."
                    ) from None
                await self.emit(
                    f"Browser readiness timed out; rechecking the page state (attempt {attempt + 2}/3).",
                    kind="warning",
                )
