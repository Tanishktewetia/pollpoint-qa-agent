from app.core.run_events import run_event
from app.services.survey_links import EXPIRED, FINISHED, OPENED, is_survey_url, link_event

# Hard stop so a dashboard that never empties cannot keep one run alive forever.
MAX_SURVEYS_PER_RUN = 25


async def open_survey_node(state):
    session = state["session"]
    surveys_completed = state.get("surveys_completed", 0)
    first_visit = surveys_completed == 0 and not state.get("pages_visited")
    events = list(state.get("activity_log", []))
    survey_url = state.get("survey_url")
    saved_link_tried = state.get("saved_link_tried", False)
    manual_link_tried = state.get("manual_link_tried", False)

    # The previous survey in this run ended (submitted, closed or screened out):
    # its saved link must not be resumed again.
    if state.get("survey_complete"):
        for url in dict.fromkeys(
            [*session.take_survey_urls(), *([survey_url] if survey_url else [])]
        ):
            events.append(link_event("Survey finished; its saved link is cleared.", url, FINISHED))
        survey_url = None

    # Browser-layer events (cookie attempts, fallback login) stream to the live log.
    async def sink(event):
        events.append(event)
        if state.get("run_id"):
            await session.checkpoint({**state, "activity_log": events})

    previous_sink = session.activity_sink
    session.activity_sink = sink
    try:
        if surveys_completed >= MAX_SURVEYS_PER_RUN:
            events.append(
                run_event(
                    f"Completed {surveys_completed} surveys; stopping at the per-run limit. "
                    "Remaining surveys will be picked up on the next scheduled check.",
                    kind="success",
                )
            )
            return {"status": "success", "survey_url": survey_url, "activity_log": events}
        if first_visit:
            events.append(
                run_event(
                    "Opening the dashboard with saved cookies."
                    if state["account"].get("cookies")
                    else "Opening the dashboard (no saved cookies)."
                )
            )
            if state.get("run_id"):
                await session.checkpoint({**state, "activity_log": events})
        else:
            events.append(run_event("Returning to the dashboard to look for more surveys."))
        await session.open(state["account"])
        resumed = False
        points_balance = await session.dashboard_points_balance()

        # A user-supplied continuation link is exclusive for the first attempt
        # and bypasses saved-link lookup for this run. It is already recorded as
        # OPENED at enqueue time, so a crash still leaves a resumable link.
        direct_url = state.get("direct_survey_url")
        if direct_url and not manual_link_tried:
            manual_link_tried = True
            events.append(
                run_event(
                    "Opening the manually supplied survey continuation link directly.",
                    survey_url=direct_url,
                )
            )
            outcome = await session.resume_link(direct_url)
            if outcome == "running":
                status, resumed = "running", True
            else:
                events.append(
                    link_event(
                        "The manually supplied survey is closed or screened out."
                        if outcome == "closed"
                        else "The manually supplied survey link is no longer active.",
                        direct_url,
                        FINISHED if outcome == "closed" else EXPIRED,
                        kind="warning",
                    )
                )
                status = "no_survey"
        else:
            # Continue any known unfinished survey before inspecting the dashboard.
            # Manual-link runs intentionally never check these older links.
            retry_url = state.get("resume_survey_url")
            saved = (
                None
                if state.get("manual_link_mode")
                else (retry_url or state.get("saved_survey_url"))
            )
            if saved and not saved_link_tried:
                saved_link_tried = True
                events.append(
                    run_event(
                        "Opening the saved unfinished survey before checking the dashboard for new surveys.",
                        survey_url=saved,
                    )
                )
                outcome = await session.resume_link(saved)
                if outcome == "running":
                    status, resumed = "running", True
                else:
                    events.append(
                        link_event(
                            "The saved survey link was closed or screened out; clearing it."
                            if outcome == "closed"
                            else "The saved survey link is no longer active; checking the dashboard for new surveys.",
                            saved,
                            FINISHED if outcome == "closed" else EXPIRED,
                            kind="warning",
                        )
                    )
                    status = await session.discover()
            else:
                status = await session.discover()
    finally:
        session.activity_sink = previous_sink

    # Discovering no survey means the authenticated dashboard check has just
    # finished. Re-read the balance there: survey points may have been credited
    # during the survey, after the initial dashboard load at the top of this node.
    if status == "no_survey":
        refreshed_points = await session.dashboard_points_balance()
        if refreshed_points is not None:
            points_balance = refreshed_points

    # Points earned = balance now minus the balance read before the survey.
    points_start = state.get("points_run_start")
    points_before = state.get("points_before_survey")
    points_counted = state.get("points_surveys_counted", 0)
    if points_balance is not None:
        if points_start is None:
            points_start = points_balance
        if state.get("survey_complete") and points_before is not None:
            earned = points_balance - points_before
            which = (
                f"Survey {surveys_completed}"
                if surveys_completed > points_counted
                else "The survey that ended early"
            )
            events.append(
                run_event(
                    f"{which} earned {earned:+,} points "
                    f"(balance {points_before:,} → {points_balance:,}).",
                    kind="success" if earned > 0 else "info",
                    points_balance=points_balance,
                    points_earned=earned,
                )
            )
        else:
            events.append(
                run_event(
                    f"Points balance: {points_balance:,}.",
                    points_balance=points_balance,
                )
            )
        points_before = points_balance
        points_counted = surveys_completed

    if status == "no_survey":
        if surveys_completed > 0:
            status = "success"
            # Only a balance read before this one gives a real "before" figure.
            known_start = state.get("points_run_start")
            total = (
                points_balance - known_start
                if points_balance is not None and known_start is not None
                else None
            )
            events.append(
                run_event(
                    f"Completed {surveys_completed} survey(s) and earned {total:+,} points this run "
                    f"(balance {known_start:,} → {points_balance:,}). No more surveys available."
                    if total is not None
                    else f"Completed {surveys_completed} survey(s). No more surveys available.",
                    kind="success",
                    points_balance=points_balance if total is not None else None,
                    points_earned_total=total,
                )
            )
        else:
            events.append(
                run_event(
                    "No survey available on the dashboard right now.",
                    kind="info",
                )
            )
    else:
        events.append(
            run_event(
                f"Resumed survey {surveys_completed + 1} from its saved link; reading its questions."
                if resumed
                else f"Survey {surveys_completed + 1} opened; reading its questions.",
                kind="success",
            )
        )
        current = session.page.url
        if is_survey_url(current, state["account"].get("url")):
            survey_url = current
            session.note_survey_url(current)
            events.append(link_event("Survey link saved for resuming later.", current, OPENED))
    pages_visited = state.get("pages_visited", 0)
    if status == "running" or not pages_visited:
        pages_visited += 1
    # Every survey starts with clean per-page bookkeeping.
    return {
        "status": status,
        "pages_visited": pages_visited,
        "survey_start_page": pages_visited,
        "answered_ids": [],
        "answers_on_page": {},
        "page_questions": [],
        "current_question": {},
        "ready_to_submit": False,
        "survey_complete": False,
        "survey_url": survey_url,
        "saved_link_tried": saved_link_tried,
        "manual_link_tried": manual_link_tried,
        "manual_link_mode": bool(state.get("manual_link_mode")),
        "direct_survey_url": state.get("direct_survey_url"),
        "_next_retries": 0,
        "_page_errors": None,
        "points_run_start": points_start,
        "points_before_survey": points_before,
        "points_surveys_counted": points_counted,
        "activity_log": events,
    }
