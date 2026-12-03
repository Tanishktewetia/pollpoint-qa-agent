"""Decide whether to advance, submit, or handle page-level errors."""
from playwright.async_api import Error as PlaywrightError

from app.browser.adapter import ReviewRequired
from app.core.run_events import run_event
from app.services.survey_links import OPENED, is_survey_url, link_event

MAX_NEXT_RETRIES = 2
MAX_IDENTICAL_PAGE_VISITS = 3
MAX_NEXT_ACTION_ATTEMPTS = 3


async def check_next_node(state):
    session = state["session"]
    await session.settle()
    if not await session.page_answered(state.get("answers_on_page", {})):
        return {"ready_to_submit": False}

    # A page that keeps reappearing after Continue is a no-progress loop. Stop
    # before spending more model/browser work on an identical completed page.
    questions = state.get("page_questions", [])
    fingerprint = tuple(
        sorted((q.get("id"), q.get("text"), tuple(q.get("options", []))) for q in questions)
    )
    if fingerprint:
        previous = state.get("_last_completed_page_signature")
        repeated = state.get("_identical_page_visits", 0) + 1 if fingerprint == previous else 1
        if repeated >= MAX_IDENTICAL_PAGE_VISITS:
            raise ReviewRequired(
                "The same answered survey page reappeared 3 times after Continue. "
                "Stopped to prevent a no-progress loop; verify the website before retrying."
            )
    else:
        repeated = 0

    # Check for validation errors before trying to advance
    page_errors = await session.validate_page(raise_on_error=False)
    if page_errors:
        # There are validation errors — try reading site-rendered errors too
        site_errors = await session.read_page_errors()
        all_errors = [
            *(f"{e['name']}: {e['message']}" for e in page_errors),
            *site_errors,
        ]
        error_text = "; ".join(all_errors[:5])

        retry_count = state.get("_next_retries", 0)
        if retry_count >= MAX_NEXT_RETRIES:
            raise ReviewRequired(f"Validation errors persist after {MAX_NEXT_RETRIES} retries: {error_text}")

        # Clear the answers_on_page so extract_question re-processes the fields
        # and generate_answer can produce corrected answers
        return {
            "answered_ids": [],
            "answers_on_page": {},
            "page_done": False,
            "_next_retries": retry_count + 1,
            "_page_errors": error_text,
            "activity_log": [
                *state.get("activity_log", []),
                run_event(
                    f"Validation errors detected: {error_text[:200]}. Re-extracting fields to fix.",
                    kind="warning",
                ),
            ],
        }

    next_button = await session.button("next_selector", r"next(?: page)?|continue")
    if next_button:
        survey_pages = state["pages_visited"] - state.get("survey_start_page", 1) + 1
        if survey_pages >= state["max_pages"]:
            raise ReviewRequired(
                "Page budget reached. Check the next selector or increase the page limit.",
                permanent=True,
            )
        before = {
            (q["id"], q["text"], tuple(q["options"])) for q in state.get("page_questions", [])
        }
        # Even a Next button may submit on the final page. Persist intent before
        # every advance so an auto-submit has a durable fence too.
        next_activity = [
            *state.get("activity_log", []),
            run_event("Clicking Continue to load the next page."),
        ]
        await session.checkpoint({**state, "submission_attempted": True, "activity_log": next_activity})
        session.submission_attempted = True
        await _click_next_with_readiness_retries(session, next_button, before)

        try:
            await session.wait_changed(before)
        except ReviewRequired:
            # The click may already have been accepted even if readiness timed
            # out. Never click Next again on an uncertain page; inspect errors,
            # then stop safely if there is no recoverable validation message.
            site_errors = await session.read_page_errors()
            if site_errors:
                retry_count = state.get("_next_retries", 0)
                if retry_count >= MAX_NEXT_RETRIES:
                    raise ReviewRequired(
                        f"Page did not advance after {MAX_NEXT_RETRIES} retries. "
                        f"Site errors: {'; '.join(site_errors[:3])}"
                    ) from None
                return {
                    "answered_ids": [],
                    "answers_on_page": {},
                    "page_done": False,
                    "_next_retries": retry_count + 1,
                    "_page_errors": "; ".join(site_errors[:5]),
                    "submission_attempted": True,
                    "activity_log": [
                        *next_activity,
                        run_event(
                            f"Site rejected answers: {'; '.join(site_errors[:3])}. Retrying with corrections.",
                            kind="warning",
                        ),
                    ],
                }
            raise

        if await session.success():
            return _survey_finished(state, session, next_activity)
        if await session.survey_closed():
            return _survey_closed(state, session, next_activity)
        await session.settle()
        activity = [*next_activity, run_event("Next page loaded; continuing the survey.")]
        update = {}
        # Some surveys move to a new address per page; keep the newest one so a
        # resume lands as close as possible to where the survey stopped.
        current = session.page.url
        if current != state.get("survey_url") and is_survey_url(current, state["account"].get("url")):
            session.note_survey_url(current)
            activity.append(link_event("Saved survey link updated.", current, OPENED))
            update["survey_url"] = current
        return {
            **update,
            "answered_ids": [],
            "answers_on_page": {},
            "pages_visited": state["pages_visited"] + 1,
            "ready_to_submit": False,
            "submission_attempted": True,
            "_next_retries": 0,  # Reset retries for new page
            "_page_errors": None,
            "_last_completed_page_signature": fingerprint,
            "_identical_page_visits": repeated,
            "activity_log": activity,
        }
    submit = await session.button(
        "submit_selector",
        r"submit(?: (?:survey|assignment|responses))?|finish|done|complete survey",
    )
    if submit:
        return {"ready_to_submit": True}
    if await session.success():
        return _survey_finished(state, session, state.get("activity_log", []))
    if await session.survey_closed():
        return _survey_closed(state, session, state.get("activity_log", []))
    raise ReviewRequired(
        "All detected fields are answered, but no Next or Submit control is identifiable."
    )


def _survey_closed(state, session, activity):
    """Screened out, quota full or closed: not a completion, but move on to the next survey."""
    session.mark_assignment_complete()
    return {
        "status": "running",
        "survey_complete": True,
        "submission_attempted": True,
        "activity_log": [
            *activity,
            run_event(
                "The survey ended early (not qualified, quota full or closed). Moving on to the next survey.",
                kind="warning",
            ),
        ],
    }


def _survey_finished(state, session, activity):
    """The survey ended without a separate Submit step; go look for the next one."""
    session.mark_assignment_complete()
    completed = state.get("surveys_completed", 0) + 1
    return {
        "status": "running",
        "survey_complete": True,
        "submission_attempted": True,
        "surveys_completed": completed,
        "activity_log": [
            *activity,
            run_event(f"Survey {completed} completed and confirmed by the website.", kind="success"),
        ],
    }


async def _click_next_with_readiness_retries(session, button, before):
    """Retry only Playwright timeouts known to occur before the click is dispatched."""
    for attempt in range(MAX_NEXT_ACTION_ATTEMPTS):
        try:
            await button.click()
            return
        except PlaywrightError as exc:
            details = str(exc).casefold()
            timed_out = "timeout" in details
            waiting_to_be_actionable = any(
                phrase in details
                for phrase in (
                    "waiting for locator",
                    "waiting for element to be visible",
                    "element is not visible",
                    "element is not enabled",
                    "element is not stable",
                )
            )
            if not timed_out or not waiting_to_be_actionable:
                raise
            if attempt + 1 >= MAX_NEXT_ACTION_ATTEMPTS:
                raise ReviewRequired(
                    "Continue control did not become ready after 3 attempts. "
                    "Verify the website before retrying."
                ) from None

            # A timed-out actionability check normally precedes dispatch. Before
            # retrying, verify that a response or page change wasn't observed.
            if await session.success() or await session.survey_closed():
                return
            after = await session.extract()
            after_fingerprint = {
                (q["id"], q["text"], tuple(q["options"])) for q in after
            }
            if after and after_fingerprint != before:
                return
            await session.emit(
                f"Continue control was not ready; retrying its actionability check "
                f"(attempt {attempt + 2}/{MAX_NEXT_ACTION_ATTEMPTS}).",
                kind="warning",
            )
            button = await session.button("next_selector", r"next(?: page)?|continue")
            if button is None:
                raise ReviewRequired("The Continue control disappeared before the retry.") from None
