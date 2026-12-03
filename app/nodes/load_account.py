import asyncio
import logging

from app.core.run_events import run_event
from app.services.supabase import client as db
from app.services.survey_links import pending_survey_link

logger = logging.getLogger(__name__)


async def _saved_survey_url(account_id: str) -> str | None:
    """A survey left unfinished by an earlier run, if any. Never fails the run."""
    try:
        runs = await asyncio.wait_for(db.list_run_logs(account_id, limit=25), timeout=15)
        return pending_survey_link(runs)
    except Exception as exc:
        logger.warning("Saved survey link lookup failed (%s)", type(exc).__name__)
        return None


async def load_account_node(state):
    account = await db.get_account(state["account_id"])
    if not account:
        return {"status": "failed", "error": "Account not found."}
    policy = account.get("answer_policy") or {}
    policy.setdefault("missing_fact_mode", "plausible")
    policy.setdefault("opinion_mode", "persona")

    events = [run_event("Account loaded. Preparing an isolated browser session.")]
    direct_url = state.get("direct_survey_url")
    # Manual-link runs deliberately bypass the account's saved-link lookup.
    saved = None if direct_url else await _saved_survey_url(state["account_id"])
    if saved:
        events.append(
            run_event(
                "An unfinished survey link was saved by an earlier run. It will be resumed "
                "before checking the dashboard for new surveys.",
                survey_url=saved,
            )
        )
    return {
        "account": account,
        "profile": account.get("profile") or {},
        "answer_policy": policy,
        "max_questions": account.get("max_questions", 100),
        "max_pages": account.get("max_pages", 30),
        "saved_survey_url": saved,
        "saved_link_tried": False,
        "manual_link_mode": bool(direct_url),
        "manual_link_tried": False,
        "direct_survey_url": direct_url,
        "activity_log": events,
    }
