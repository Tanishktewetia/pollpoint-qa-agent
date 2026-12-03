"""Own browser lifetime and bound the workflow, including exception paths."""

import asyncio
import logging

from app.browser.adapter import BrowserSession, LoginFailed, ReviewRequired
from app.core.config import settings
from app.core.graph import build_graph
from app.core.run_events import run_event

logger = logging.getLogger(__name__)


def _append_event(state: dict, message: str, kind: str) -> None:
    state["activity_log"] = [*state.get("activity_log", []), run_event(message, kind=kind)]


def _failure_reason(exc: Exception) -> str:
    """Describe a failure with safe stage/key detail, never page or prompt data."""
    notes = getattr(exc, "__notes__", [])
    stage = next((note.split(":", 1)[1] for note in notes if note.startswith("survey_node:")), None)
    location = f" during {stage.replace('_', ' ')}" if stage else ""
    if isinstance(exc, KeyError):
        raw_key = exc.args[0] if exc.args else "unknown"
        key = raw_key if isinstance(raw_key, str) and raw_key.isidentifier() and len(raw_key) <= 64 else "unknown field"
        return (f"Survey stopped{location}: required field '{key}' was missing from extracted survey data. "
                "Refresh the survey and check that its question controls are supported.")
    if isinstance(exc, (TypeError, ValueError)):
        return (f"Survey stopped{location} because extracted survey data was invalid ({type(exc).__name__}). "
                "Review the last question and account adapter settings.")
    return (f"Browser workflow stopped{location} ({type(exc).__name__}). "
            "Review the last activity and account adapter settings before retrying.")


def _timeout_reason(exc: Exception) -> str:
    """Describe the likely timed-out browser operation without echoing page data."""
    details = str(exc).casefold()
    if "waiting for locator" in details or "locator(" in details or "selector" in details:
        operation = "a page element to become ready"
    elif "navigation" in details or "load state" in details or "goto" in details:
        operation = "page navigation to complete"
    elif "click" in details:
        operation = "a page control to respond to a click"
    elif "fill" in details or "input" in details:
        operation = "a form field operation to complete"
    else:
        operation = "a browser operation to complete"
    return (
        f"Browser timed out while waiting for {operation}. Inspect the last saved activity "
        "and verify the site before retrying."
    )


async def run_survey_pipeline(
    account_id: str, run_id: str | None = None, progress_callback=None,
    resume_survey_url: str | None = None,
    direct_survey_url: str | None = None,
):
    session = BrowserSession()
    state = {
        "account_id": account_id,
        "run_id": run_id,
        "resume_survey_url": resume_survey_url,
        "direct_survey_url": direct_survey_url,
        "session": session,
        "status": "running",
        "questions_answered": 0,
        "pages_visited": 0,
        "run_log": [],
        "activity_log": [],
        "answered_ids": [],
        "answers_on_page": {},
        "answer_cache": {},
        "error": None,
        "review_reason": None,
        "retryable": None,
        "survey_complete": False,
        "submission_attempted": False,
        "graph_steps": 0,
        "last_checkpoint_at": None,
    }
    # Keep the latest checkpointed node state separately from the graph's outer
    # state. Activity can fire while a node is still running, before its returned
    # delta is merged into that outer state.
    progress_state = dict(state)

    async def checkpoint_progress(snapshot):
        # Promote a checkpoint to the local authoritative snapshot only after
        # durable persistence accepts it. A failed pre-action fence must not
        # make uncommitted submission intent look committed in the final state.
        candidate = {**progress_state, **snapshot}
        if progress_callback is not None:
            await progress_callback(dict(candidate))
        progress_state.update(candidate)

    session.progress_callback = checkpoint_progress

    # Browser-layer events are saved immediately using the freshest node state.
    async def live_activity(event):
        if progress_callback is not None:
            await session.checkpoint(progress_state)

    session.activity_sink = live_activity
    try:
        async with asyncio.timeout(settings.run_timeout_seconds):
            # Stream committed node deltas so partial progress survives failures.
            # The graph loops through multiple nodes per question. Derive the
            # recursion budget from the configured survey capacity instead of a
            # fixed 90-page-era constant, while retaining a hard safety ceiling.
            graph_budget = min(10000, max(2400, int(state.get("max_questions", 100)) * 8 + int(state.get("max_pages", 30)) * 4))
            async for update in build_graph().astream(
                state, config={"recursion_limit": graph_budget}, stream_mode="updates"
            ):
                for delta in update.values():
                    if delta:
                        state.update(delta)
                        progress_state.update(delta)
    except LoginFailed as exc:
        state.update(progress_state)
        # Nothing can have been submitted before a login succeeds; the worker/SQL
        # still downgrades this to review if submission intent was ever recorded.
        state.update(status="failed", error=str(exc), retryable=not getattr(exc, "permanent", True))
        _append_event(state, str(exc), "warning")
    except ReviewRequired as exc:
        state.update(progress_state)
        state.update(
            status="needs_review", review_reason=str(exc),
            retryable=not getattr(exc, "permanent", False),
        )
        _append_event(state, str(exc), "warning")
    except TimeoutError as exc:
        state.update(progress_state)
        reason = _timeout_reason(exc)
        state.update(status="needs_review", review_reason=reason, retryable=True)
        _append_event(state, reason, "warning")
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        state.update(progress_state)
        notes = getattr(exc, "__notes__", [])
        stage = next((note.split(":", 1)[1] for note in notes if note.startswith("survey_node:")), "unknown")
        logger.error("Pipeline failed at stage=%s type=%s account=%s", stage, type(exc).__name__, account_id)
        if type(exc).__name__ == "LeaseLostError":
            reason = (
                "Stopped for safety: the database rejected a progress checkpoint. The worker may have "
                "lost its lease or tried to write stale progress. Browser actions stopped; verify the "
                "survey and last saved activity before retrying."
            )
        elif type(exc).__name__ == "TimeoutError":
            reason = _timeout_reason(exc)
        else:
            reason = _failure_reason(exc)
        # A browser crash, a dropped connection or an unexpected page shape is
        # worth a fresh attempt. A lost lease means another owner took the run.
        state.update(
            status="needs_review", review_reason=reason,
            retryable=type(exc).__name__ != "LeaseLostError",
        )
        _append_event(state, reason, "warning")
    finally:
        state["submission_attempted"] = state.get("submission_attempted", False) or getattr(
            session, "submission_attempted", False
        )
        # Keep browser-layer events (login attempts etc.) even when a node raised
        # before returning its activity delta.
        activity = list(state.get("activity_log") or [])
        known = {(e.get("timestamp"), e.get("message")) for e in activity if isinstance(e, dict)}
        for event in getattr(session, "activity", []):
            if (event.get("timestamp"), event.get("message")) not in known:
                activity.append(event)
        state["activity_log"] = sorted(activity, key=lambda e: str(e.get("timestamp", "")))
        try:
            await session.close()
        except Exception:
            logger.warning("Browser cleanup failed, account=%s", account_id)
        state.pop("session", None)
        # Never send browser resources or authentication material back to workers.
        state.pop("account", None)
        state.pop("profile", None)
    return state
