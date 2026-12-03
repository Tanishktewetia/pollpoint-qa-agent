"""Durable worker: python -m app.workers.scheduler. No import-time jobs.

Each worker executes up to WORKER_CONCURRENCY jobs at once, each in its own
browser, so different accounts run in parallel. Postgres coordinates claims
(and worker processes) and allows only one active run per account.

Recovery model: a run that stops for a recoverable reason (timeout, browser
crash, page that never became ready, model outage, worker restart) is finished
as-is and a new linked run is queued with a growing delay. The new run starts
a fresh browser and reopens the saved survey link, so the survey site itself
decides whether the survey continues or is already complete. Stops that need a
person (captcha, rejected credentials, unsupported control) are not retried.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import socket
import time
import uuid
import zoneinfo
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

import httpx

from app.core.config import settings
from app.services.email_workflow import POLL_SECONDS, process_email_workflows, send_completion_email
from app.services.secrets import CookieEncryptionError, redact, validate_cookie_encryption
from app.services.supabase import client as db
from app.workers.health import write_heartbeat

logger = logging.getLogger(__name__)
TERMINAL = {"success", "no_survey", "needs_review", "failed"}
MANUAL_TRIGGER = "Manual run triggered"
PROGRESS_WRITE_ATTEMPTS = 3
AUTO_RETRY_MAX_DELAY_SECONDS = 900
INTERRUPTED_CHECK_SECONDS = 60


def retry_delay_seconds(attempt: int, base_seconds: float) -> float:
    """30s, 2m, 8m, then 15m with the default base."""
    return float(min(AUTO_RETRY_MAX_DELAY_SECONDS, base_seconds * 4 ** max(0, attempt - 1)))


def auto_retry_info(audit: list) -> dict:
    """The auto-retry marker of a run that is itself an automatic retry."""
    for entry in audit or []:
        if isinstance(entry, dict) and isinstance(entry.get("auto_retry"), dict):
            return entry["auto_retry"]
    return {}


def origin_of(audit: list) -> tuple[str, str | None]:
    """How the run chain was first triggered, and the survey link it was given."""
    inherited = auto_retry_info(audit)
    if inherited:
        return inherited.get("origin_trigger") or "scheduled", inherited.get("fallback_survey_url")
    for entry in audit or []:
        if not isinstance(entry, dict):
            continue
        if entry.get("trigger") in ("email", "manual_link"):
            return entry["trigger"], entry.get("survey_url")
        if entry.get("message") == MANUAL_TRIGGER:
            return "manual", None
    return "scheduled", None


class LeaseLostError(RuntimeError):
    """No browser action may follow a rejected or unconfirmed progress write."""


def _persisted_activity(state: dict, initial: list | None = None) -> list[dict]:
    """Merge human-readable activity and Q&A entries in chronological order.

    ``initial`` holds entries written when the run was queued (e.g. the manual
    trigger), which the pipeline state does not carry.
    """

    legacy_or_answer_log = state.get("run_log")
    if not isinstance(legacy_or_answer_log, list):
        legacy_or_answer_log = state.get("audit_log", [])
    activity_log = state.get("activity_log", [])
    if not isinstance(activity_log, list):
        activity_log = []
    entries = [
        entry
        for entry in [*(initial or []), *legacy_or_answer_log, *activity_log]
        if isinstance(entry, dict)
    ]
    return sorted(entries, key=lambda entry: str(entry.get("timestamp", "")))


async def _pipeline(
    account_id: str,
    run_id: str | None = None,
    progress_callback=None,
    resume_survey_url: str | None = None,
    direct_survey_url: str | None = None,
) -> dict:
    from app.pipelines.survey_pipeline import run_survey_pipeline

    return await run_survey_pipeline(
        account_id,
        run_id=run_id,
        progress_callback=progress_callback,
        resume_survey_url=resume_survey_url,
        direct_survey_url=direct_survey_url,
    )


class Worker:
    def __init__(
        self,
        persistence=db,
        pipeline: Callable[..., Awaitable[dict]] = _pipeline,
        *,
        poll_seconds: float | None = None,
        lease_seconds: int | None = None,
        timeout_seconds: float | None = None,
        concurrency: int | None = None,
    ):
        self.db = persistence
        self.pipeline = pipeline
        self.poll_seconds = (
            poll_seconds
            if poll_seconds is not None
            else getattr(settings, "worker_poll_seconds", 15)
        )
        self.lease_seconds = (
            lease_seconds
            if lease_seconds is not None
            else getattr(settings, "worker_lease_seconds", 900)
        )
        self.timeout_seconds = (
            timeout_seconds
            if timeout_seconds is not None
            else getattr(settings, "run_timeout_seconds", 600)
        )
        if (
            self.poll_seconds <= 0
            or self.timeout_seconds <= 0
            or not 30 <= self.lease_seconds <= 86400
        ):
            raise ValueError(
                "Worker poll/timeout must be positive and lease must be 30..86400 seconds"
            )
        if self.lease_seconds <= self.timeout_seconds + 10:
            raise ValueError(
                "WORKER_LEASE_SECONDS must exceed RUN_TIMEOUT_SECONDS by more than 10 seconds"
            )
        self.worker_id = f"{socket.gethostname()}:{uuid.uuid4()}"
        self.next_wake_at: str | None = None
        self.wakeup = asyncio.Event()
        self.email_config_dirty = asyncio.Event()
        self.auto_retry_max = int(getattr(settings, "auto_retry_max_attempts", 3))
        self.auto_retry_base = float(getattr(settings, "auto_retry_base_seconds", 30))
        self._interrupted_checked_at = 0.0
        self.concurrency = max(
            1,
            int(
                concurrency
                if concurrency is not None
                else getattr(settings, "worker_concurrency", 1)
            ),
        )
        self.active: set[asyncio.Task] = set()

    def _retry_plan(self, audit: list, *, status: str, retryable: bool | None) -> dict | None:
        """The next automatic attempt for a stopped run, or None when there is none."""
        if status not in ("needs_review", "failed") or not retryable or self.auto_retry_max <= 0:
            return None
        attempt = int(auto_retry_info(audit).get("attempt") or 0) + 1
        if attempt > self.auto_retry_max:
            return None
        return {"attempt": attempt, "delay": retry_delay_seconds(attempt, self.auto_retry_base)}

    async def _queue_auto_retry(
        self, run_id: str, account_id: str, audit: list, plan: dict, reason: str
    ) -> None:
        enqueue = getattr(self.db, "enqueue_auto_retry", None)
        if enqueue is None:
            return
        origin, fallback_url = origin_of(audit)
        try:
            outcome = await enqueue(
                run_id, account_id, attempt=plan["attempt"], max_attempts=self.auto_retry_max,
                delay_seconds=plan["delay"], reason=reason, origin_trigger=origin,
                fallback_survey_url=fallback_url,
            )
            logger.info(
                "Automatic retry %s/%s for run %s: %s", plan["attempt"], self.auto_retry_max,
                run_id, outcome.get("outcome"),
            )
        except Exception as exc:
            logger.warning("Automatic retry for run %s was not queued (%s)", run_id, type(exc).__name__)

    async def recover_interrupted_runs(self) -> int:
        """Continue runs that a worker stop, crash or shutdown cut off."""
        list_interrupted = getattr(self.db, "list_interrupted_runs", None)
        if list_interrupted is None or self.auto_retry_max <= 0:
            return 0
        self._interrupted_checked_at = time.monotonic()
        queued = 0
        for run in await list_interrupted():
            audit = run.get("audit_log") or []
            plan = self._retry_plan(audit, status="needs_review", retryable=True)
            if plan is None:
                continue
            # The interruption was not the survey's fault: continue promptly.
            plan["delay"] = min(plan["delay"], 5.0)
            await self._queue_auto_retry(
                str(run["id"]), str(run["account_id"]), audit, plan,
                "The worker stopped while this run was in progress.",
            )
            queued += 1
        return queued

    async def tick(self) -> bool:
        """Claim one job and execute it to completion (one sequential step)."""
        job = await self.claim()
        if not job:
            return False
        await self.execute(job)
        write_heartbeat()
        return True

    async def fill_slots(self) -> int:
        """Claim jobs until every slot is busy or the queue is empty.

        Each claimed job runs as its own task, so accounts proceed in parallel.
        Returns the number of jobs started.
        """
        started = 0
        while len(self.active) < self.concurrency:
            job = await self.claim()
            if not job:
                break
            task = asyncio.create_task(self._run_job(job), name=f"survey-run-{job.get('id')}")
            self.active.add(task)
            task.add_done_callback(self._job_done)
            started += 1
        return started

    def _job_done(self, task: asyncio.Task) -> None:
        self.active.discard(task)
        # A freed slot may pick up queued work immediately.
        self.wakeup.set()

    async def _run_job(self, job: dict) -> None:
        try:
            await self.execute(job)
        except asyncio.CancelledError:
            raise
        except Exception:
            # Leases recover the run; one failed job must not stop the others.
            logger.exception("Run %s failed outside terminal handling", job.get("id"))
        finally:
            write_heartbeat()

    async def claim(self) -> dict | None:
        if time.monotonic() - self._interrupted_checked_at >= INTERRUPTED_CHECK_SECONDS:
            try:
                await self.recover_interrupted_runs()
            except Exception as exc:
                logger.warning("Interrupted-run recovery failed (%s)", type(exc).__name__)
        cycle = getattr(self.db, "worker_cycle", None)
        if cycle is not None:
            result = await cycle(self.worker_id, self.lease_seconds)
            job = result.get("run") if isinstance(result, dict) else None
            self.next_wake_at = result.get("wake_at") if isinstance(result, dict) else None
        else:
            await self.db.recover_expired_leases()
            await self.db.enqueue_due_runs()
            job = await self.db.claim_run(self.worker_id, self.lease_seconds)
        write_heartbeat()
        return job or None

    async def execute(self, job: dict) -> None:
        run_id, token = str(job["id"]), str(job["lease_token"])
        # Only read/decryption preflight is retried. Even a transient pipeline
        # exception may follow a remote submission.
        try:
            account = await asyncio.wait_for(
                self.db.get_account(str(job["account_id"])), timeout=min(30, self.timeout_seconds)
            )
        except CookieEncryptionError as exc:
            await self.db.finish_run(run_id, token, status="needs_review", review_reason=str(exc))
            return
        except (httpx.TransportError, TimeoutError, ConnectionError):
            await self.db.retry_prebrowser(
                run_id, token, delay_seconds=min(60, 5 * 2 ** min(job.get("attempts", 1), 3))
            )
            return
        except Exception:
            await self.db.finish_run(
                run_id,
                token,
                status="failed",
                error="Account preflight failed; inspect worker configuration.",
            )
            return
        audit = job.get("audit_log") or []
        initial_audit = [entry for entry in audit if isinstance(entry, dict)]
        # "Run now" is independent of the active toggle and the schedule filters.
        email_triggered = any(entry.get("trigger") == "email" for entry in initial_audit)
        direct_link_triggered = any(
            entry.get("trigger") == "manual_link" for entry in initial_audit
        )
        inherited = auto_retry_info(initial_audit)
        # A retry of an email-triggered run still reports its completion by email.
        email_triggered = email_triggered or inherited.get("origin_trigger") == "email"
        is_manual = (
            email_triggered
            or direct_link_triggered
            or any(
                entry.get("message") == MANUAL_TRIGGER or entry.get("trigger") == "manual"
                for entry in initial_audit
            )
        )

        if not account:
            await self.db.finish_run(run_id, token, status="failed", error="Account is missing.")
            return

        if not is_manual and not account.get("is_active", False):
            await self.db.finish_run(
                run_id,
                token,
                status="failed",
                error="Scheduled check skipped: the account's schedule toggle was turned off.",
                audit_log=initial_audit,
            )
            return

        schedule = account.get("schedule") or {}
        if not is_manual and schedule.get("mode") == "daily":
            try:
                zone = zoneinfo.ZoneInfo(schedule.get("timezone", "Asia/Kolkata"))
            except Exception:
                zone = UTC
            today = datetime.now(zone)
            days = schedule.get("days") or []
            dates = schedule.get("dates") or []
            months = schedule.get("months") or []
            # Dashboard weekdays use JavaScript numbering: Sun=0 ... Sat=6.
            if (
                (days and today.isoweekday() % 7 not in days)
                or (dates and today.day not in dates)
                or (months and today.month not in months)
            ):
                await self.db.finish_run(
                    run_id,
                    token,
                    status="no_survey",
                    audit_log=[
                        *initial_audit,
                        {
                            "event": "info",
                            "timestamp": datetime.now(UTC).isoformat(),
                            "message": "Scheduled check skipped today because of the day/date/month filters.",
                        },
                    ],
                )
                return

        if not await self.db.begin_run(run_id, token, self.lease_seconds, is_manual=is_manual):
            return
        run_started_at = datetime.now(UTC)

        retryable: bool | None = None
        progress_lock = asyncio.Lock()
        persisted_audit = []
        persisted_audit_keys = set()
        questions_answered = 0
        submission_attempted = False

        def merge_progress_audit(entries):
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                key = json.dumps(entry, sort_keys=True, ensure_ascii=False, default=str)
                if key not in persisted_audit_keys:
                    persisted_audit_keys.add(key)
                    persisted_audit.append(entry)

        merge_progress_audit(initial_audit)

        async def progress_callback(state: dict) -> None:
            nonlocal questions_answered, submission_attempted
            async with progress_lock:
                merge_progress_audit(_persisted_activity(state, initial_audit))
                questions_answered = max(
                    questions_answered, max(0, int(state.get("questions_answered", 0)))
                )
                submission_attempted = submission_attempted or bool(
                    state.get("submission_attempted", False)
                )
                progress = redact(
                    {
                        "audit_log": list(persisted_audit),
                        "questions_answered": questions_answered,
                        "submission_attempted": submission_attempted,
                    },
                    account.get("cookies", []),
                )
                # A dropped connection is retried: writes remain fenced by lease.
                for attempt in range(1, PROGRESS_WRITE_ATTEMPTS + 1):
                    try:
                        owned = await self.db.record_run_progress(run_id, token, **progress)
                        break
                    except Exception as exc:
                        logger.warning(
                            "Progress write attempt %s/%s failed for run %s (%s)",
                            attempt,
                            PROGRESS_WRITE_ATTEMPTS,
                            run_id,
                            type(exc).__name__,
                        )
                        if attempt == PROGRESS_WRITE_ATTEMPTS:
                            raise LeaseLostError(
                                "Progress persistence could not be confirmed; stop browser execution."
                            ) from None
                        await asyncio.sleep(attempt)
                if not owned:
                    diagnosis = "unknown lease/progress guard rejection"
                    try:
                        diagnosis = await self.db.diagnose_run_progress_rejection(
                            run_id,
                            token,
                            progress["questions_answered"],
                            len(progress["audit_log"]),
                        )
                    except Exception as exc:
                        logger.warning(
                            "Progress rejection diagnosis failed (%s)", type(exc).__name__
                        )
                    logger.warning("Progress write rejected for run %s: %s", run_id, diagnosis)
                    raise LeaseLostError(
                        f"Run progress was rejected ({diagnosis}); stop browser execution."
                    )

        try:
            pipeline_kwargs = {"run_id": run_id, "progress_callback": progress_callback}
            retry_parent = job.get("retry_of_run_id")
            manual_link_url = next(
                (
                    entry.get("survey_url")
                    for entry in initial_audit
                    if entry.get("trigger") == "manual_link" and entry.get("survey_url")
                ),
                None,
            )
            resume_url = next(
                (
                    entry.get("survey_url")
                    for entry in initial_audit
                    if entry.get("trigger") == "email" and entry.get("survey_url")
                ),
                None,
            )
            if not manual_link_url and not resume_url and retry_parent:
                resume_url = await self.db.get_retry_resume_url(retry_parent)
            if not manual_link_url and not resume_url:
                # No link was saved before the earlier attempt stopped: start
                # from the link that attempt was originally given, if any.
                resume_url = inherited.get("fallback_survey_url")
            if manual_link_url:
                parameters = inspect.signature(self.pipeline).parameters
                if self.pipeline is _pipeline or "direct_survey_url" in parameters:
                    pipeline_kwargs["direct_survey_url"] = manual_link_url
            elif resume_url:
                parameters = inspect.signature(self.pipeline).parameters
                if self.pipeline is _pipeline or "resume_survey_url" in parameters:
                    pipeline_kwargs["resume_survey_url"] = resume_url
            state = await asyncio.wait_for(
                self.pipeline(str(job["account_id"]), **pipeline_kwargs),
                self.timeout_seconds,
            )
            status = getattr(state.get("status"), "value", state.get("status"))
            retryable = state.get("retryable")
            if status not in TERMINAL:
                retryable = True
                result = {
                    "status": "needs_review",
                    "review_reason": "Pipeline returned no recognized terminal status; verify the website before retrying.",
                }
            else:
                result = {
                    "status": status,
                    "error": state.get("error"),
                    "review_reason": state.get("review_reason"),
                    "questions_answered": max(0, int(state.get("questions_answered", 0))),
                    "audit_log": _persisted_activity(state, initial_audit),
                }
                if status == "needs_review" and not result["review_reason"]:
                    result["review_reason"] = "Pipeline requested review before another attempt."
            for field in ("error", "review_reason", "audit_log"):
                if field in result:
                    result[field] = redact(result[field], account.get("cookies", []))
        except TimeoutError:
            retryable = True
            reason = "Pipeline timed out; submission may have occurred. Verify the website before retrying."
            result = {
                "status": "needs_review",
                "review_reason": reason,
                "audit_log": [
                    *initial_audit,
                    {
                        "event": "warning",
                        "message": reason,
                        "timestamp": datetime.now(UTC).isoformat(),
                    },
                ],
            }
        except asyncio.CancelledError:
            # Recovery records needs_review after expiry.
            raise
        except Exception as exc:
            # The pipeline usually converts node failures to terminal state. If
            # one escapes, persist a safe, useful diagnostic rather than erasing
            # the cause behind a generic interruption message.
            notes = getattr(exc, "__notes__", [])
            stage = next(
                (note.split(":", 1)[1] for note in notes if note.startswith("survey_node:")), None
            )
            if isinstance(exc, KeyError):
                raw_key = exc.args[0] if exc.args else "unknown"
                key = (
                    raw_key
                    if isinstance(raw_key, str) and raw_key.isidentifier() and len(raw_key) <= 64
                    else "unknown field"
                )
                reason = f"Survey stopped: required field '{key}' was missing{f' during {stage.replace(chr(95), chr(32))}' if stage else ''}. Check the survey controls and account adapter."
            else:
                reason = f"Survey execution was interrupted ({type(exc).__name__}){f' during {stage.replace(chr(95), chr(32))}' if stage else ''}. Review the last activity and account adapter."
            logger.error(
                "Pipeline escaped terminal handling: stage=%s type=%s run=%s",
                stage or "unknown",
                type(exc).__name__,
                run_id,
            )
            retryable = not isinstance(exc, LeaseLostError)
            result = {
                "status": "needs_review",
                "review_reason": reason,
                "audit_log": [
                    *initial_audit,
                    {
                        "event": "warning",
                        "message": reason,
                        "timestamp": datetime.now(UTC).isoformat(),
                    },
                ],
            }
        # Decide recovery before finishing, so the run's own log says what happens next.
        plan = self._retry_plan(initial_audit, status=result["status"], retryable=retryable)
        if result["status"] in ("needs_review", "failed"):
            attempt = int(inherited.get("attempt") or 0)
            if plan is not None:
                note = (
                    f"Recoverable failure. Automatic retry {plan['attempt']} of {self.auto_retry_max} "
                    f"starts in about {int(plan['delay'])} seconds in a fresh browser."
                )
            elif retryable and self.auto_retry_max > 0 and attempt >= self.auto_retry_max:
                note = f"Automatic retries are used up ({attempt} of {self.auto_retry_max}). This run needs attention."
            else:
                note = "This stop needs attention and is not retried automatically."
            result["audit_log"] = [
                *(result.get("audit_log") or initial_audit),
                {
                    "event": "info" if plan is not None else "warning",
                    "message": note,
                    "timestamp": datetime.now(UTC).isoformat(),
                    **({"auto_retry_scheduled": plan["attempt"]} if plan is not None else {}),
                },
            ]
        # A rejected completion means the run was cancelled or taken over: do not retry it.
        if not await self.db.finish_run(run_id, token, **result):
            logger.warning("Completion rejected for run %s: lease no longer owned", run_id)
            return
        if plan is not None:
            await self._queue_auto_retry(
                run_id, str(job["account_id"]), initial_audit, plan,
                result.get("review_reason") or result.get("error") or "",
            )
        if result.get("status") == "success":
            address = account.get("adapter", {}).get("email")
            app_password = account.get("adapter", {}).get("email_app_password")
            if address and app_password:
                duration = max(0, int((datetime.now(UTC) - run_started_at).total_seconds()))
                points_earned = next(
                    (
                        entry["points_earned_total"]
                        for entry in reversed(result.get("audit_log") or [])
                        if isinstance(entry, dict) and isinstance(entry.get("points_earned_total"), int)
                    ),
                    None,
                )
                try:
                    await send_completion_email(
                        address,
                        app_password,
                        {
                            "account_name": account.get("url"),
                            "account_email": account.get("adapter", {}).get("email"),
                            "completed_at": datetime.now(UTC).isoformat(),
                            "duration_seconds": duration,
                            "questions_answered": result.get("questions_answered", 0),
                            "points_earned": points_earned,
                            "run_id": run_id,
                        },
                    )
                except Exception as exc:
                    logger.warning(
                        "Completion email failed for run %s (%s)", run_id, type(exc).__name__
                    )

    async def run_forever(self) -> None:
        if getattr(settings, "cookie_encryption_key", ""):
            validate_cookie_encryption()

        async def subscribe():
            subscribe_events = getattr(self.db, "subscribe_worker_events", None)
            if subscribe_events is None:
                return None
            try:
                def on_queue_change():
                    self.wakeup.set()

                def on_account_change():
                    self.wakeup.set()
                    self.email_config_dirty.set()

                return await subscribe_events(on_queue_change, on_account_change)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception(
                    "Worker realtime subscription failed; slow recovery timer remains active"
                )
                return None

        if os.environ.get("WORKER_RELEASE_STALE_LEASES", "").lower() == "true":
            # Single-worker hosts (the desktop app): a run still marked in progress
            # for this machine was cut off by the previous worker. Release it now
            # instead of waiting out its lease; recovery below continues it.
            try:
                released = await self.db.release_host_leases(socket.gethostname())
                if released:
                    logger.info("Released %s run(s) left in progress by a previous worker", released)
            except Exception as exc:
                logger.warning("Stale lease release failed (%s)", type(exc).__name__)

        subscription = await subscribe()
        monitor_task = asyncio.create_task(self._monitor_email_workflows())
        try:
            logger.info("Worker started with %s parallel run slot(s)", self.concurrency)
            while True:
                self.wakeup.clear()
                try:
                    await self.fill_slots()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.error("Worker database cycle failed; pending leases will be recovered")
                # Wait for a freed slot, newly queued work, or the next due time.
                if len(self.active) >= self.concurrency:
                    delay = 30.0
                else:
                    delay = self._sleep_until_next_wake()
                try:
                    await asyncio.wait_for(self.wakeup.wait(), timeout=min(delay, 30))
                except TimeoutError:
                    # Keep healthchecks fresh without touching Supabase while idle.
                    write_heartbeat()
        finally:
            running = list(self.active)
            for task in running:
                task.cancel()
            monitor_task.cancel()
            await asyncio.gather(monitor_task, *running, return_exceptions=True)
            if subscription:
                client, channel = subscription
                try:
                    await client.remove_channel(channel)
                except Exception:
                    logger.exception("Could not close worker realtime channel")

    def _sleep_until_next_wake(self) -> float:
        # A local timer honors the earliest schedule/lease from the atomic RPC;
        # the five-minute cap recovers missed notifications and disconnected clients.
        fallback = max(self.poll_seconds, 300)
        if not self.next_wake_at:
            return fallback
        try:
            due = datetime.fromisoformat(self.next_wake_at.replace("Z", "+00:00"))
            return max(1.0, min(fallback, (due - datetime.now(UTC)).total_seconds()))
        except (TypeError, ValueError):
            return fallback

    async def _monitor_email_workflows(self) -> None:
        """Keep Gmail invitation checks for enabled accounts, but cache DB settings."""
        workflows = None
        dirty = True

        async def cycle():
            nonlocal workflows, dirty
            nonlocal last_refresh
            if dirty or self.email_config_dirty.is_set() or workflows is None:
                self.email_config_dirty.clear()
                workflows = await self.db.list_email_workflows()
                dirty = False
                last_refresh = asyncio.get_running_loop().time()
            await process_email_workflows(self.db, workflows=workflows)

        # Account changes use the same Realtime channel as queue wakeups. A slow
        # refresh is retained as a recovery path for missed configuration events.
        last_refresh = asyncio.get_running_loop().time()
        while True:
            try:
                await cycle()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Email monitor cycle failed")
                dirty = True
            elapsed = asyncio.get_running_loop().time() - last_refresh
            if elapsed >= 300:
                dirty = True
            try:
                await asyncio.wait_for(self.email_config_dirty.wait(), timeout=POLL_SECONDS)
            except TimeoutError:
                pass


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    try:
        asyncio.run(Worker().run_forever())
    except (CookieEncryptionError, ValueError) as exc:
        raise SystemExit(str(exc)) from None
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
