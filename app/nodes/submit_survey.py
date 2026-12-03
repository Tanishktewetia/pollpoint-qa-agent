from app.browser.adapter import ReviewRequired
from app.core.config import settings
from app.core.run_events import run_event


async def submit_survey_node(state):
    session = state["session"]
    await session.settle()
    if not await session.page_answered(state.get("answers_on_page", {})):
        raise ReviewRequired(
            "The form changed before submission. Verify conditional-field readiness."
        )
    await session.validate_page()
    button = await session.button(
        "submit_selector",
        r"submit(?: (?:survey|assignment|responses))?|finish|done|complete survey",
    )
    if not button:
        raise ReviewRequired("The final submission control disappeared.")
    intent = {
        **state,
        "submission_attempted": True,
        "activity_log": [
            *state.get("activity_log", []),
            run_event("Submitting the completed survey."),
        ],
    }
    await session.checkpoint(intent)
    # Keep the mutable resource aware of uncertainty even if cancellation occurs
    # before LangGraph can commit this node's return value.
    session.submission_attempted = True
    await button.click()
    for _ in range(max(1, settings.browser_timeout_ms // 200)):
        await session.page.wait_for_timeout(200)
        await session.check_access()
        if await session.success():
            session.mark_assignment_complete()
            completed = state.get("surveys_completed", 0) + 1
            return {
                "status": "running",
                "survey_complete": True,
                "submission_attempted": True,
                "surveys_completed": completed,
                "activity_log": [
                    *intent["activity_log"],
                    run_event(
                        f"Survey {completed} submitted and confirmed by the website.",
                        kind="success",
                    ),
                ],
            }
    if await session.survey_closed():
        session.mark_assignment_complete()
        return {
            "status": "running",
            "survey_complete": True,
            "submission_attempted": True,
            "activity_log": [
                *intent["activity_log"],
                run_event(
                    "The survey ended early after submitting (not qualified, quota full or closed). "
                    "Moving on to the next survey.",
                    kind="warning",
                ),
            ],
        }
    # Reopening the survey link is how the outcome is verified: a submitted
    # survey shows as closed, an unsubmitted one continues where it stopped.
    return {
        "status": "needs_review",
        "retryable": True,
        "submission_attempted": True,
        "activity_log": [
            *intent["activity_log"],
            run_event(
                "Submission was clicked but confirmation was not observed.",
                kind="warning",
            ),
        ],
        "review_reason": "Submit was clicked, but confirmation was not observed. Check the website before running again.",
    }
