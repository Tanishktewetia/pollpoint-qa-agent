"""Operator maintenance: inspect, start, restart and terminate local worker processes."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

from fastapi import APIRouter, Depends

from app.api.routes._safe import SafeRoute
from app.auth.dependencies import require_api_key
from app.core.config import settings
from app.services.supabase import client as db
from app.workers import health

logger = logging.getLogger(__name__)
router = APIRouter(dependencies=[Depends(require_api_key)], route_class=SafeRoute)

PROJECT_ROOT = Path(__file__).resolve().parents[3]
# Matches `python -m app.workers.scheduler|supervisor`, not shells/editors mentioning them.
WORKER_COMMAND = re.compile(r"(?:^|\s)-m\s+app\.workers\.(scheduler|supervisor)(?:\s|$)")
# Seconds a freshly started worker must stay alive before it counts as started.
START_GRACE_SECONDS = 3.0
_lock = asyncio.Lock()

# (pid, parent pid, command line[, creation time]); later creation time means younger.
Process = tuple
WATCHDOG_SECONDS = 30


class ProcessScanError(RuntimeError):
    pass


def in_container() -> bool:
    # Compose restarts the worker container itself; the API cannot see its processes.
    return Path("/.dockerenv").exists() or bool(os.environ.get("KUBERNETES_SERVICE_HOST"))


def _list_processes() -> list[Process]:
    try:
        if os.name == "nt":
            # One CIM query for the whole table; parent links let us find orphaned browsers.
            script = (
                "Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,CommandLine,"
                "@{n='Created';e={if ($_.CreationDate) { $_.CreationDate.ToFileTimeUtc() } else { 0 }}}"
                " | ConvertTo-Json -Compress"
            )
            output = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                capture_output=True, text=True, timeout=20, check=True,
                creationflags=subprocess.CREATE_NO_WINDOW,
            ).stdout
            rows = json.loads(output or "[]")
            rows = rows if isinstance(rows, list) else [rows]
            return [
                (int(row["ProcessId"]), int(row["ParentProcessId"] or 0),
                 row.get("CommandLine") or "", int(row.get("Created") or 0))
                for row in rows
            ]
        processes = []
        for entry in Path("/proc").iterdir():
            if not entry.name.isdigit():
                continue
            try:
                stat = (entry / "stat").read_text()
                cmdline = (entry / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
            except OSError:
                continue  # Exited while scanning.
            fields = stat.rsplit(")", 1)[1].split()
            # Linux reparents orphans, so ppid is always live; start time is field 22.
            processes.append((int(entry.name), int(fields[1]), cmdline.strip(), int(fields[19])))
        return processes
    except (OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
        raise ProcessScanError(str(exc)) from exc


def select_targets(processes: list[Process], own_pid: int) -> tuple[list[int], list[int]]:
    """Return (worker pids, supervisors first, and descendants such as Chromium)."""
    kinds = {
        row[0]: match.group(1)
        for row in processes
        if row[0] != own_pid and (match := WORKER_COMMAND.search(row[2]))
    }
    workers = set(kinds)
    created = {row[0]: row[3] if len(row) > 3 else 0 for row in processes}
    children: dict[int, list[int]] = {}
    for row in processes:
        # Windows keeps a dead parent's PID on its children and reuses PIDs, so a process
        # older than its "parent" belongs to an earlier owner of that PID.
        if created[row[0]] >= created.get(row[1], 0):
            children.setdefault(row[1], []).append(row[0])
    descendants: set[int] = set()
    stack = list(workers)
    while stack:
        for child in children.get(stack.pop(), []):
            if child not in descendants and child not in workers and child != own_pid:
                descendants.add(child)
                stack.append(child)
    # Supervisors die first so they cannot respawn a worker during cleanup.
    ordered = sorted(workers, key=lambda pid: (kinds[pid] != "supervisor", pid))
    return ordered, sorted(descendants)


def count_workers(processes: list[Process], own_pid: int) -> int:
    """Logical workers: a venv launcher and the interpreter it spawns count once."""
    workers, _ = select_targets(processes, own_pid)
    parents = {row[0]: row[1] for row in processes}
    return sum(1 for pid in workers if parents.get(pid) not in workers)


def _terminate(pids: list[int]) -> int:
    sig = signal.SIGTERM if os.name == "nt" else signal.SIGKILL  # SIGTERM = TerminateProcess on Windows.
    killed = 0
    for pid in pids:
        try:
            os.kill(pid, sig)
            killed += 1
        except OSError:
            pass  # Already exited or owned by another user.
    return killed


def _kill_local_workers() -> dict:
    workers, descendants = select_targets(_list_processes(), os.getpid())
    # Workers first so they cannot launch replacement browsers mid-cleanup.
    killed_workers = _terminate(workers)
    killed_children = _terminate(descendants)
    return {"workers": killed_workers, "child_processes": killed_children}


def worker_command() -> list[str]:
    # The supervisor restarts the scheduler whenever it exits or hangs.
    return [sys.executable, "-m", "app.workers.supervisor"]


def desired_state_path() -> Path:
    return health.heartbeat_path().with_name("survey-worker-desired")


def set_desired(state: str) -> None:
    """Remember whether the operator wants a worker; the API watchdog enforces it."""
    try:
        desired_state_path().write_text(state, encoding="utf-8")
    except OSError:
        logger.warning("Could not record desired worker state %s", state)


def desired_running() -> bool:
    try:
        return desired_state_path().read_text(encoding="utf-8").strip() != "stopped"
    except OSError:
        return True


def _heartbeat_age() -> float | None:
    return health.heartbeat_age()


def _worker_status() -> dict:
    if in_container():
        return {"state": "unmanaged", "workers": 0, "heartbeat_age_seconds": _heartbeat_age(),
                "can_manage": False,
                "message": "Workers run in their own container and are restarted automatically."}
    processes = _list_processes()
    workers = count_workers(processes, os.getpid())
    age = _heartbeat_age()
    supervised = any(WORKER_COMMAND.search(row[2]) and "supervisor" in row[2] for row in processes)
    scheduling = any(WORKER_COMMAND.search(row[2]) and "scheduler" in row[2] for row in processes)
    if workers == 0:
        state, message = "stopped", "No worker is running. Scheduled runs are paused."
    elif supervised and not scheduling:
        state, message = "restarting", "The worker exited and is being restarted automatically."
    elif not health.healthy():
        state, message = "stuck", "A worker is running but has stopped checking in. Restart it."
    elif workers > 1:
        state, message = "duplicate", f"{workers} workers are running. Restart to keep only one."
    else:
        state, message = "running", "Worker is running normally."
    return {"state": state, "workers": workers, "heartbeat_age_seconds": age,
            "can_manage": True, "message": message}


def _start_worker() -> dict:
    """Launch one detached worker, mirroring start-local-worker.ps1."""
    if in_container():
        return {"status": "error", "message": "Workers in containers are managed by Docker."}
    if count_workers(_list_processes(), os.getpid()):
        return {"status": "already_running", "message": "A worker is already running."}
    # Settings load .env from the working directory, so the project root supplies every key.
    stdout = open(PROJECT_ROOT / "worker.local.log", "ab")  # noqa: SIM115 - handed to the child
    stderr = open(PROJECT_ROOT / "worker.local.err.log", "ab")  # noqa: SIM115
    options: dict = {"cwd": PROJECT_ROOT, "stdin": subprocess.DEVNULL, "stdout": stdout,
                     "stderr": stderr, "env": os.environ.copy()}
    command = worker_command()
    try:
        if os.name == "nt":
            # Detach so the worker outlives an API restart; breaking out of the API's job
            # object keeps it alive when the API's launcher tears that job down.
            flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
            try:
                process = subprocess.Popen(
                    command, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, **options
                )
            except OSError:
                process = subprocess.Popen(command, creationflags=flags, **options)
        else:
            process = subprocess.Popen(command, start_new_session=True, **options)
    finally:
        stdout.close()
        stderr.close()
    deadline = time.monotonic() + START_GRACE_SECONDS
    while time.monotonic() < deadline:
        if process.poll() is not None:
            return {"status": "error",
                    "message": "The worker exited right after starting. Check worker.local.err.log."}
        time.sleep(0.2)
    return {"status": "success", "message": "Worker started. Scheduled runs will resume."}


async def _kill(result_message_suffix: str = " Restart the worker to resume scheduled runs.") -> dict:
    result = await asyncio.to_thread(_kill_local_workers)
    released = 0
    if result["workers"]:
        # Every worker on this host is gone, so its leases can never be renewed.
        try:
            released = await db.release_host_leases(socket.gethostname())
        except Exception:
            logger.exception("Could not release leases held by terminated workers")
        message = (
            f"Terminated {result['workers']} worker process(es) and "
            f"{result['child_processes']} browser/child process(es)."
        )
        if released:
            message += f" {released} interrupted run(s) moved to review."
        message += result_message_suffix
    else:
        message = "No worker processes were running on the API host."
    return {"status": "success", **result, "released_runs": released, "message": message}


def _scan_failed(exc: Exception, **extra) -> dict:
    logger.error("Worker process scan failed: %s", exc)
    return {"status": "error", "message": "Could not list processes on the API host.", **extra}


@router.get("/worker-status")
async def worker_status() -> dict:
    try:
        return await asyncio.to_thread(_worker_status)
    except ProcessScanError as exc:
        return {"state": "unknown", "workers": 0, "heartbeat_age_seconds": _heartbeat_age(),
                "can_manage": False, "message": _scan_failed(exc)["message"]}


async def _database_health() -> dict:
    started = time.monotonic()
    try:
        async with asyncio.timeout(5):
            client = await db.get_supabase()
            await client.table("survey_accounts").select("id").limit(1).execute()
    except Exception:
        return {"state": "down", "message": "The database is not answering.", "latency_ms": None}
    return {"state": "running", "message": "Connected.",
            "latency_ms": round((time.monotonic() - started) * 1000)}


@router.get("/overview")
async def overview() -> dict:
    """Service health and the effective automation settings. No secrets."""
    worker, database = await asyncio.gather(worker_status(), _database_health())
    local = "127.0.0.1" in settings.supabase_url or "localhost" in settings.supabase_url
    fallbacks = [m.strip() for m in settings.llm_fallback_models.split(",") if m.strip()]
    return {
        "services": {
            "api": {"state": "running", "message": "Serving requests."},
            "database": {**database, "mode": "local" if local else "hosted"},
            "worker": worker,
        },
        "automation": {
            "auto_retry_max_attempts": settings.auto_retry_max_attempts,
            "auto_retry_base_seconds": settings.auto_retry_base_seconds,
            "llm_model": settings.llm_model,
            "llm_fallback_models": fallbacks,
            "llm_max_attempts": settings.llm_max_attempts,
            "llm_configured": bool(settings.google_api_key),
            "run_timeout_seconds": settings.run_timeout_seconds,
            "browser_timeout_ms": settings.browser_timeout_ms,
            "browser_headless": settings.browser_headless,
        },
    }


@router.post("/kill-workers")
async def kill_workers() -> dict:
    async with _lock:
        set_desired("stopped")
        try:
            return await _kill()
        except ProcessScanError as exc:
            return _scan_failed(exc, workers=0, child_processes=0, released_runs=0)


@router.post("/start-worker")
async def start_worker() -> dict:
    async with _lock:
        set_desired("running")
        try:
            return await asyncio.to_thread(_start_worker)
        except ProcessScanError as exc:
            return _scan_failed(exc)
        except OSError:
            logger.exception("Worker launch failed")
            return {"status": "error", "message": "The worker could not be launched."}


@router.post("/restart-worker")
async def restart_worker() -> dict:
    async with _lock:
        set_desired("running")
        try:
            killed = await _kill(result_message_suffix="")
            # Terminated processes can linger briefly; don't mistake them for a live worker.
            for _ in range(25):
                if not await asyncio.to_thread(lambda: count_workers(_list_processes(), os.getpid())):
                    break
                await asyncio.sleep(0.2)
            started = await asyncio.to_thread(_start_worker)
        except ProcessScanError as exc:
            return _scan_failed(exc)
        except OSError:
            logger.exception("Worker launch failed")
            return {"status": "error", "message": "Old workers were stopped, but a new one could not be launched."}
        if started["status"] != "success":
            return {"status": "error", "message": f"{killed['message']} {started['message']}".strip()}
        prefix = killed["message"] if killed["workers"] else ""
        return {"status": "success", "message": f"{prefix} Fresh worker started.".strip()}


async def watchdog(interval: float = WATCHDOG_SECONDS) -> None:
    """Start a worker whenever none is running and the operator has not stopped it."""
    while True:
        await asyncio.sleep(interval)
        if not desired_running() or _lock.locked():
            continue
        try:
            if await asyncio.to_thread(lambda: count_workers(_list_processes(), os.getpid())):
                continue
            async with _lock:
                result = await asyncio.to_thread(_start_worker)
            logger.warning("Watchdog found no worker running: %s", result["message"])
        except Exception:
            logger.exception("Worker watchdog check failed")
