"""Heartbeat healthcheck: python -m app.workers.health (exit 0 healthy, 1 stale).

Use one heartbeat path per worker container. WORKER_HEARTBEAT_FILE overrides the
settings path. The default /tmp path uses the platform temp directory on Windows.
"""

import os
import tempfile
import time
from pathlib import Path

from app.core.config import settings


def heartbeat_path() -> Path:
    configured = os.environ.get("WORKER_HEARTBEAT_FILE") or getattr(
        settings, "worker_heartbeat_file", "/tmp/survey-worker-heartbeat"
    )
    if os.name == "nt" and configured == "/tmp/survey-worker-heartbeat":
        return Path(tempfile.gettempdir()) / "survey-worker-heartbeat"
    return Path(configured)


def write_heartbeat() -> None:
    path = heartbeat_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()


def heartbeat_age() -> float | None:
    try:
        return max(0.0, time.time() - heartbeat_path().stat().st_mtime)
    except OSError:
        return None


def healthy(*, now: float | None = None) -> bool:
    max_age = (
        getattr(settings, "run_timeout_seconds", 600)
        + getattr(settings, "worker_poll_seconds", 15)
        + 30
    )
    try:
        age = (time.time() if now is None else now) - heartbeat_path().stat().st_mtime
        return -5 <= age <= max_age
    except OSError:
        return False


def main() -> None:
    if not healthy():
        raise SystemExit("Worker heartbeat missing or stale.")


if __name__ == "__main__":
    main()
