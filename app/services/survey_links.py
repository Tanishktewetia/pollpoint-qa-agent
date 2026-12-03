"""Remember survey links so an interrupted survey can be resumed.

Many panels remove a survey tile from the dashboard as soon as it is opened,
leaving only the survey's own URL. Link events are stored in the run's
activity log (``run_logs.audit_log``), so no schema change is needed:

- ``opened``   the survey is in progress at ``survey_url``
- ``finished`` the survey was submitted, closed or screened out
- ``expired``  the saved link no longer shows a survey

The newest event for a URL decides its state. A later run resumes the newest
``opened`` link when the dashboard lists no surveys.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlparse

from app.core.run_events import run_event

OPENED, FINISHED, EXPIRED = "opened", "finished", "expired"
# Survey invitations rarely stay open longer than this.
MAX_LINK_AGE = timedelta(days=7)


def link_event(message: str, url: str, state: str, *, kind: str = "info") -> dict[str, Any]:
    return run_event(message, kind=kind, survey_url=url, survey_link=state)


def is_survey_url(url: str | None, dashboard_url: str | None) -> bool:
    """A resumable survey address: HTTP(S) and not the dashboard itself."""
    if not url:
        return False
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or parsed.username or parsed.password:
        return False
    normalize = lambda value: str(value or "").split("#")[0].split("?")[0].rstrip("/")  # noqa: E731
    return normalize(url) != normalize(dashboard_url)


def _timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def pending_survey_links(runs: list[dict], *, now: datetime | None = None) -> list[str]:
    """Return every recent URL whose newest recorded state is still opened."""
    events = []
    for run in runs or []:
        for entry in (run or {}).get("audit_log") or []:
            if (
                isinstance(entry, dict)
                and isinstance(entry.get("survey_url"), str)
                and entry.get("survey_link") in {OPENED, FINISHED, EXPIRED}
                and (stamp := _timestamp(entry.get("timestamp")))
            ):
                events.append((stamp, entry["survey_url"], entry["survey_link"]))
    terminal_times = [
        stamp
        for run in runs or []
        if run.get("status") in {"success", "no_survey", "failed"}
        if (stamp := (_timestamp(run.get("finished_at")) or _timestamp(run.get("ran_at"))))
    ]
    terminal_barrier = max(terminal_times, default=datetime.min.replace(tzinfo=UTC))
    events.sort(key=lambda item: item[0], reverse=True)
    cutoff = (now or datetime.now(UTC)) - MAX_LINK_AGE
    decided: set[str] = set()
    pending = []
    for stamp, url, state in events:
        if url in decided:
            continue
        decided.add(url)
        if state == OPENED and stamp >= cutoff and stamp > terminal_barrier:
            pending.append(url)
    return pending


def pending_survey_link(runs: list[dict], *, now: datetime | None = None) -> str | None:
    """Newest survey URL whose latest recorded state is still opened."""
    links = pending_survey_links(runs, now=now)
    return links[0] if links else None
