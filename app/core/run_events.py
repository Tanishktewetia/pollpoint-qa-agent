"""Small, redaction-safe events used by the live run activity feed."""

from datetime import UTC, datetime
from typing import Any


def run_event(message: str, *, kind: str = "info", **details: Any) -> dict[str, Any]:
    """Create a UI-friendly activity event without browser or secret data."""

    event: dict[str, Any] = {
        "event": kind,
        "message": message[:500],
        "timestamp": datetime.now(UTC).isoformat(),
    }
    event.update({key: value for key, value in details.items() if value is not None})
    return event


def activity_events(state: dict, message: str, *, kind: str = "info", **details: Any) -> list[dict]:
    return [*state.get("activity_log", []), run_event(message, kind=kind, **details)]
