"""UTC schedule calculations; mirrored by public.survey_next_run_at in SQL.

Daily schedules choose the later occurrence of an ambiguous wall time. A time
in a DST gap moves forward by the gap. Missed runs are coalesced, never replayed.
"""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

DEFAULT_SCHEDULE = {
    "mode": "daily",
    "timezone": "Asia/Kolkata",
    "hour": 9,
    "minute": 0,
    "interval_minutes": 120,
}


def next_run_at(schedule: dict, after: datetime) -> datetime:
    if after.tzinfo is None:
        raise ValueError("after must be timezone-aware")
    after = after.astimezone(UTC)
    config = DEFAULT_SCHEDULE | schedule
    if config["mode"] == "interval":
        minutes = config["interval_minutes"]
        if not isinstance(minutes, int) or isinstance(minutes, bool) or minutes < 1:
            raise ValueError("interval_minutes must be a positive integer")
        return after + timedelta(minutes=minutes)
    if config["mode"] != "daily":
        raise ValueError("schedule mode must be daily or interval")
    zone = ZoneInfo(config["timezone"])
    day = after.astimezone(zone).date()
    for offset in range(3):
        wall = datetime.combine(day + timedelta(days=offset), datetime.min.time()).replace(
            hour=config["hour"], minute=config["minute"]
        )
        candidates = [wall.replace(tzinfo=zone, fold=f).astimezone(UTC) for f in (0, 1)]
        # max picks standard time for a fold and the forward-shifted time for a gap.
        candidate = max(candidates)
        if candidate > after:
            return candidate
    raise ValueError("Unable to calculate the next daily run")
