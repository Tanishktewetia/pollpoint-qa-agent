"""Keep one worker alive: python -m app.workers.supervisor.

Runs ``python -m app.workers.scheduler`` as a child and restarts it whenever it
exits or stops writing its heartbeat. Every exit is logged with its exit code,
so an unexplained stop leaves a trace. Stopping the supervisor stops the worker.
"""

from __future__ import annotations

import logging
import os
import signal
import subprocess
import sys
import time

from app.workers import health

logger = logging.getLogger("app.workers.supervisor")

CHECK_SECONDS = 5
MIN_BACKOFF_SECONDS = 5
MAX_BACKOFF_SECONDS = 120
# A child that ran this long is considered healthy again; backoff resets.
STABLE_SECONDS = 300


def scheduler_command() -> list[str]:
    return [sys.executable, "-m", "app.workers.scheduler"]


def heartbeat_max_age() -> float:
    from app.core.config import settings

    return settings.run_timeout_seconds + settings.worker_poll_seconds + 30


def stop_tree(process: subprocess.Popen, grace_seconds: float = 20) -> None:
    """Stop the worker and every browser it launched."""
    if process.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(process.pid)],
            capture_output=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW,
        )
    else:
        try:
            os.killpg(process.pid, signal.SIGTERM)
            process.wait(grace_seconds)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    try:
        process.wait(10)
    except subprocess.TimeoutExpired:
        process.kill()


class Supervisor:
    def __init__(self, command=scheduler_command, clock=time.monotonic, sleep=time.sleep):
        self.command = command
        self.clock = clock
        self.sleep = sleep
        self.stopping = False
        self.child: subprocess.Popen | None = None
        self.restarts = 0

    def spawn(self) -> subprocess.Popen:
        options: dict = {"stdin": subprocess.DEVNULL}
        if os.name == "nt":
            options["creationflags"] = subprocess.CREATE_NO_WINDOW
        else:
            options["start_new_session"] = True  # Own process group for stop_tree.
        # stdout/stderr are inherited, so worker logs land where the supervisor's do.
        return subprocess.Popen(self.command(), **options)

    def stop(self, *_):
        self.stopping = True

    def run(self) -> None:
        backoff = MIN_BACKOFF_SECONDS
        max_age = heartbeat_max_age()
        while not self.stopping:
            started = self.clock()
            self.child = self.spawn()
            logger.info("Worker started (pid %s, restart #%s)", self.child.pid, self.restarts)
            reason = None
            while not self.stopping:
                code = self.child.poll()
                if code is not None:
                    reason = f"exited with code {code}"
                    break
                # Only judge the heartbeat once the child has had time to write one.
                uptime = self.clock() - started
                age = health.heartbeat_age()
                if uptime > max_age and (age is None or age > max_age):
                    reason = f"stopped heartbeating for {age or uptime:.0f}s; restarting it"
                    stop_tree(self.child)
                    break
                self.sleep(CHECK_SECONDS)
            if self.stopping:
                break
            uptime = self.clock() - started
            if uptime >= STABLE_SECONDS:
                backoff = MIN_BACKOFF_SECONDS
            logger.error("Worker %s after %.0fs; restarting in %ss", reason, uptime, backoff)
            self.restarts += 1
            self.sleep(backoff)
            backoff = min(backoff * 2, MAX_BACKOFF_SECONDS)
        if self.child is not None:
            logger.info("Supervisor stopping; stopping worker (pid %s)", self.child.pid)
            stop_tree(self.child)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s:%(name)s:%(message)s")
    supervisor = Supervisor()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, supervisor.stop)
    if os.name == "nt" and hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, supervisor.stop)
    try:
        supervisor.run()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
