import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services import secrets
from app.workers import scheduler as scheduler_module
from app.workers.schedule import next_run_at
from app.workers.scheduler import LeaseLostError, Worker


@pytest.mark.parametrize(
    "schedule,after,expected",
    [
        ({}, "2026-09-13T03:29:59+00:00", "2026-09-13T03:30:00+00:00"),
        ({}, "2026-09-13T03:30:00+00:00", "2026-09-14T03:30:00+00:00"),
        (
            {"mode": "interval", "interval_minutes": 120},
            "2026-09-13T23:00:00+00:00",
            "2026-09-14T01:00:00+00:00",
        ),
        (
            {"timezone": "America/New_York", "hour": 2, "minute": 30},
            "2026-03-08T06:00:00+00:00",
            "2026-03-08T07:30:00+00:00",
        ),
        (
            {"timezone": "America/New_York", "hour": 1, "minute": 30},
            "2026-11-01T04:00:00+00:00",
            "2026-11-01T06:30:00+00:00",
        ),
        (
            {"timezone": "America/New_York", "hour": 1, "minute": 30},
            "2026-11-01T06:30:00+00:00",
            "2026-11-02T06:30:00+00:00",
        ),
        (
            {"mode": "interval", "interval_minutes": 120, "timezone": "America/New_York"},
            "2026-03-08T06:30:00+00:00",
            "2026-03-08T08:30:00+00:00",
        ),
    ],
)
def test_schedule(schedule, after, expected):
    assert next_run_at(schedule, datetime.fromisoformat(after)) == datetime.fromisoformat(expected)


def test_schedule_rejects_naive_time_and_bad_interval():
    with pytest.raises(ValueError, match="timezone-aware"):
        next_run_at({}, datetime(2026, 1, 1))
    with pytest.raises(ValueError, match="positive integer"):
        next_run_at({"mode": "interval", "interval_minutes": 0}, datetime.now(UTC))


class FakeQueue:
    """Deterministic queue/lease double; SQL behavior is also checked separately."""

    def __init__(self):
        self.job = {"id": "run-1", "account_id": "account-1", "status": "queued", "attempts": 0}
        self.account = {
            "is_active": True,
            "cookies": [{"name": "session", "value": "COOKIE_SECRET"}],
        }
        self.current_token = None
        self.expired = False
        self.begun = False
        self.progress = []
        self.finishes = []
        self.retry_count = 0
        self.preflight_error = None
        self.reject_begin = False
        self.reject_progress = False
        self.is_manual = False

    async def recover_expired_leases(self):
        if self.expired and self.job["status"] == "in_progress":
            self.job["status"] = "needs_review"
            self.current_token = None
            return 1
        return 0

    async def enqueue_due_runs(self):
        return 0

    async def claim_run(self, worker_id, lease_seconds):
        if self.job["status"] != "queued":
            return None
        self.job["attempts"] += 1
        self.current_token = f"lease-{self.job['attempts']}"
        self.job.update(status="in_progress", lease_token=self.current_token)
        return self.job.copy()

    async def get_account(self, account_id):
        if self.preflight_error:
            raise self.preflight_error
        return self.account

    def owns(self, token):
        return (
            token == self.current_token and not self.expired and self.job["status"] == "in_progress"
        )

    async def begin_run(self, run_id, token, lease_seconds, is_manual=False):
        self.is_manual = is_manual
        self.begun = self.owns(token) and not self.reject_begin
        return self.begun

    async def record_run_progress(self, run_id, token, **result):
        if not self.owns(token) or self.reject_progress:
            return False
        self.progress.append(result)
        return True

    async def finish_run(self, run_id, token, **result):
        if not self.owns(token):
            return False
        self.finishes.append(result)
        self.job["status"] = result["status"]
        return True

    async def retry_prebrowser(self, run_id, token, delay_seconds):
        assert not self.begun
        if not self.owns(token):
            return False
        self.retry_count += 1
        self.job["status"] = "failed" if self.job["attempts"] >= 3 else "queued"
        self.current_token = None
        return True


@pytest.fixture(autouse=True)
def isolated_settings(monkeypatch, tmp_path):
    monkeypatch.setattr(secrets, "settings", SimpleNamespace())
    monkeypatch.setenv("WORKER_HEARTBEAT_FILE", str(tmp_path / "heartbeat"))


def run(coro):
    return asyncio.run(coro)


def test_progress_is_persisted_before_submit_and_secrets_are_redacted():
    queue = FakeQueue()

    async def pipeline(account_id, run_id=None, progress_callback=None):
        assert run_id == "run-1" and queue.begun
        state = {
            "status": "success",
            "questions_answered": 2,
            "submission_attempted": True,
            "run_log": [{"answer": "COOKIE_SECRET", "cookies": [{"value": "COOKIE_SECRET"}]}],
        }
        await progress_callback(state)
        assert queue.progress[-1]["submission_attempted"]  # the simulated click comes next
        return state

    assert run(Worker(queue, pipeline).tick())
    assert queue.job["status"] == "success"
    assert queue.finishes[0]["questions_answered"] == 2
    assert "COOKIE_SECRET" not in str(queue.progress + queue.finishes)


def test_prebrowser_transient_failures_are_bounded_without_pipeline():
    queue = FakeQueue()
    queue.preflight_error = ConnectionError("SECRET must not be persisted")

    async def pipeline(*args, **kwargs):
        pytest.fail("Preflight failure must not enter pipeline")

    async def scenario():
        worker = Worker(queue, pipeline)
        for _ in range(3):
            assert await worker.tick()
        assert not await worker.tick()

    run(scenario())
    assert queue.retry_count == 3 and queue.job["status"] == "failed"


@pytest.mark.parametrize(
    "failure",
    [
        TimeoutError("COOKIE_SECRET"),
        ConnectionError("COOKIE_SECRET"),
        RuntimeError("COOKIE_SECRET"),
    ],
)
def test_pipeline_exception_finishes_run_without_replaying_it(failure):
    queue = FakeQueue()

    async def pipeline(*args, **kwargs):
        raise failure

    run(Worker(queue, pipeline).tick())
    assert queue.job["status"] == "needs_review"
    assert queue.retry_count == 0 and "COOKIE_SECRET" not in str(queue.finishes)


def test_real_timeout_cancels_pipeline_for_cleanup():
    queue = FakeQueue()
    cleaned = []

    async def pipeline(*args, **kwargs):
        try:
            await asyncio.Event().wait()
        finally:
            cleaned.append(True)

    run(Worker(queue, pipeline, timeout_seconds=0.01, lease_seconds=30).tick())
    assert cleaned and queue.job["status"] == "needs_review"


def test_progress_lease_loss_stops_before_click():
    queue = FakeQueue()
    queue.reject_progress = True
    clicked = []

    async def pipeline(*args, progress_callback, **kwargs):
        with pytest.raises(LeaseLostError):
            await progress_callback({"submission_attempted": True})
        # A real pipeline must propagate; do so after asserting the exact type.
        raise LeaseLostError("stop")
        clicked.append(True)

    run(Worker(queue, pipeline).tick())
    assert not clicked and queue.retry_count == 0
    assert queue.job["status"] == "needs_review"


def test_expired_lease_recovery_is_not_replayed_or_overwritten():
    queue = FakeQueue()
    calls = []

    async def pipeline(*args, **kwargs):
        calls.append(True)
        queue.expired = True
        await queue.recover_expired_leases()
        return {"status": "success"}

    async def scenario():
        worker = Worker(queue, pipeline)
        assert await worker.tick()
        assert not await worker.tick()

    run(scenario())
    assert len(calls) == 1 and queue.job["status"] == "needs_review" and not queue.finishes


def test_two_workers_do_not_execute_same_claim():
    queue = FakeQueue()
    calls = []

    async def pipeline(*args, **kwargs):
        calls.append(True)
        await asyncio.sleep(0)
        return {"status": "no_survey"}

    async def scenario():
        return await asyncio.gather(Worker(queue, pipeline).tick(), Worker(queue, pipeline).tick())

    assert sum(run(scenario())) == 1 and len(calls) == 1


def test_unknown_pipeline_status_requires_review():
    queue = FakeQueue()

    async def pipeline(*args, **kwargs):
        return {"survey_complete": True}

    run(Worker(queue, pipeline).tick())
    assert queue.job["status"] == "needs_review"


def test_cookie_value_matching_status_does_not_corrupt_terminal_status():
    queue = FakeQueue()
    queue.account["cookies"] = [{"value": "no_survey"}]

    async def pipeline(*args, **kwargs):
        return {"status": "no_survey", "run_log": [{"message": "no_survey"}]}

    run(Worker(queue, pipeline).tick())
    assert queue.job["status"] == "no_survey"
    assert queue.finishes[0]["audit_log"] == [{"message": "[REDACTED]"}]


def test_worker_cancellation_leaves_lease_for_conservative_recovery():
    queue = FakeQueue()

    async def pipeline(*args, **kwargs):
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        run(Worker(queue, pipeline).tick())
    assert not queue.finishes and queue.job["status"] == "in_progress"


def test_rejected_begin_does_not_start_browser():
    queue = FakeQueue()
    queue.reject_begin = True

    async def pipeline(*args, **kwargs):
        pytest.fail("Lease not owned")

    run(Worker(queue, pipeline).tick())
    assert not queue.begun and not queue.finishes


def test_worker_requires_timeout_within_lease():
    with pytest.raises(ValueError, match="exceed"):
        Worker(FakeQueue(), lease_seconds=60, timeout_seconds=60)


def test_heartbeat_missing_fresh_stale_and_clock_skew(monkeypatch):
    from app.workers import health

    monkeypatch.setattr(
        health, "settings", SimpleNamespace(run_timeout_seconds=60, worker_poll_seconds=15)
    )
    assert not health.healthy()
    health.write_heartbeat()
    written = health.heartbeat_path().stat().st_mtime
    assert health.healthy(now=written + 100)
    assert not health.healthy(now=written + 106)
    assert not health.healthy(now=written - 10)


def test_heartbeat_written_before_long_pipeline():
    from app.workers import health

    queue = FakeQueue()

    async def pipeline(*args, **kwargs):
        assert health.healthy()
        return {"status": "no_survey"}

    run(Worker(queue, pipeline).tick())


def test_failed_database_cycle_does_not_refresh_heartbeat():
    from app.workers import health

    queue = FakeQueue()

    async def unavailable():
        raise ConnectionError("DB unavailable")

    queue.enqueue_due_runs = unavailable
    with pytest.raises(ConnectionError):
        run(Worker(queue).tick())
    assert not health.healthy()


def _manual(queue):
    queue.job["audit_log"] = [{"event": "info", "message": "Manual run triggered"}]


def test_manual_run_ignores_toggle_and_schedule_filters():
    queue = FakeQueue()
    _manual(queue)
    # Toggle off and a filter that excludes every day: a manual run still executes.
    queue.account.update(is_active=False, schedule={"mode": "daily", "months": [13]})
    started = []

    async def pipeline(account_id, run_id=None, progress_callback=None):
        started.append(run_id)
        return {"status": "no_survey", "questions_answered": 0}

    assert run(Worker(queue, pipeline).tick())
    assert started == ["run-1"]
    assert queue.job["status"] == "no_survey"
    assert queue.finishes[0]["audit_log"][0]["message"] == "Manual run triggered"


def test_email_invitation_uses_direct_link_and_ignores_schedule_toggle():
    queue = FakeQueue()
    survey_url = "https://pollpoint.example/surveys/invitation-token"
    queue.job["audit_log"] = [
        {
            "event": "info",
            "trigger": "email",
            "survey_url": survey_url,
            "message": "Survey invitation received by email",
        }
    ]
    queue.account.update(is_active=False, schedule={"mode": "daily", "months": [13]})
    received = {}

    async def pipeline(account_id, run_id=None, progress_callback=None, resume_survey_url=None):
        received["url"] = resume_survey_url
        return {"status": "no_survey", "questions_answered": 0}

    assert run(Worker(queue, pipeline).tick())
    assert queue.is_manual is True
    assert received["url"] == survey_url
    assert queue.job["status"] == "no_survey"


def test_scheduled_run_is_skipped_when_toggle_is_off():
    queue = FakeQueue()
    queue.account["is_active"] = False

    async def pipeline(*args, **kwargs):
        pytest.fail("A scheduled check must not run while the toggle is off")

    assert run(Worker(queue, pipeline).tick())
    assert queue.job["status"] == "failed"
    assert "toggle was turned off" in queue.finishes[0]["error"]


def test_transient_progress_write_error_is_retried(monkeypatch):
    queue = FakeQueue()
    failures = [ConnectionError("dropped"), None]
    original = queue.record_run_progress

    async def flaky(run_id, token, **result):
        error = failures.pop(0) if failures else None
        if error:
            raise error
        return await original(run_id, token, **result)

    queue.record_run_progress = flaky
    monkeypatch.setattr(scheduler_module.asyncio, "sleep", AsyncMock())

    async def pipeline(account_id, run_id=None, progress_callback=None):
        await progress_callback({"status": "success", "activity_log": [{"message": "step"}]})
        return {"status": "success"}

    run(Worker(queue, pipeline).tick())
    assert queue.progress and queue.job["status"] == "success"


def test_persistent_progress_write_errors_stop_the_run(monkeypatch):
    queue = FakeQueue()

    async def broken(run_id, token, **result):
        raise ConnectionError("down")

    queue.record_run_progress = broken
    monkeypatch.setattr(scheduler_module.asyncio, "sleep", AsyncMock())

    async def pipeline(*args, progress_callback, **kwargs):
        with pytest.raises(LeaseLostError):
            await progress_callback({"submission_attempted": False})
        raise LeaseLostError("stop")

    run(Worker(queue, pipeline).tick())
    assert queue.job["status"] == "needs_review"


def test_worker_merges_partial_progress_monotonically():
    queue = FakeQueue()
    received = []
    original = queue.record_run_progress

    async def capture(run_id, lease_token, **kwargs):
        received.append(kwargs)
        return await original(run_id, lease_token, **kwargs)

    queue.record_run_progress = capture

    async def pipeline(account_id, run_id=None, progress_callback=None):
        await progress_callback(
            {
                "questions_answered": 2,
                "run_log": [{"question_id": "q1", "answer": "A", "timestamp": "1"}],
                "activity_log": [{"message": "question two", "timestamp": "2"}],
                "submission_attempted": True,
            }
        )
        await progress_callback(
            {
                "questions_answered": 1,
                "run_log": [],
                "activity_log": [{"message": "late event", "timestamp": "3"}],
                "submission_attempted": False,
            }
        )
        return {"status": "needs_review", "review_reason": "test"}

    run(Worker(queue, pipeline).tick())
    assert received[1]["questions_answered"] == 2
    assert received[1]["submission_attempted"] is True
    assert len(received[1]["audit_log"]) >= len(received[0]["audit_log"])


def test_retry_run_passes_resolved_survey_url_to_pipeline():
    queue = FakeQueue()
    queue.job["retry_of_run_id"] = "prior-run"

    async def get_retry_resume_url(parent_id):
        assert parent_id == "prior-run"
        return "https://panel.test/survey/page-4"

    queue.get_retry_resume_url = get_retry_resume_url
    called = []

    async def pipeline(account_id, run_id=None, progress_callback=None, resume_survey_url=None):
        called.append(resume_survey_url)
        return {"status": "needs_review", "review_reason": "test"}

    run(Worker(queue, pipeline).tick())
    assert called == ["https://panel.test/survey/page-4"]


def test_manual_link_run_uses_supplied_url_even_when_account_schedule_is_paused():
    queue = FakeQueue()
    survey_url = "https://panel.test/survey/manual-continuation"
    queue.job["audit_log"] = [
        {
            "event": "info",
            "trigger": "manual_link",
            "survey_url": survey_url,
            "survey_link": "opened",
            "message": "Manual survey link",
        }
    ]
    queue.account.update(is_active=False, schedule={"mode": "daily", "months": [13]})
    received = {}

    async def pipeline(account_id, run_id=None, progress_callback=None, direct_survey_url=None):
        received["url"] = direct_survey_url
        return {"status": "success", "questions_answered": 1}

    assert run(Worker(queue, pipeline).tick())
    assert received == {"url": survey_url}
    assert queue.is_manual is True


def test_default_pipeline_forwards_direct_manual_link(monkeypatch):
    from app.workers import scheduler

    received = {}

    async def fake_pipeline(account_id, **kwargs):
        received["account_id"] = account_id
        received.update(kwargs)
        return {"status": "no_survey"}

    monkeypatch.setattr("app.pipelines.survey_pipeline.run_survey_pipeline", fake_pipeline)
    run(
        scheduler._pipeline(
            "account-123",
            run_id="run-456",
            progress_callback="progress",
            direct_survey_url="https://panel.test/survey/manual",
        )
    )
    assert received == {
        "account_id": "account-123",
        "run_id": "run-456",
        "progress_callback": "progress",
        "resume_survey_url": None,
        "direct_survey_url": "https://panel.test/survey/manual",
    }


def test_worker_cycle_uses_one_atomic_persistence_call():
    queue = FakeQueue()
    calls = []

    async def worker_cycle(worker_id, lease_seconds):
        calls.append((worker_id, lease_seconds))
        return {"run": None, "wake_at": (datetime.now(UTC) + timedelta(seconds=25)).isoformat()}

    async def forbidden(*args, **kwargs):
        pytest.fail("The atomic worker cycle must replace separate queue RPCs")

    queue.worker_cycle = worker_cycle
    queue.recover_expired_leases = forbidden
    queue.enqueue_due_runs = forbidden
    queue.claim_run = forbidden
    worker = Worker(queue, poll_seconds=15, lease_seconds=900, timeout_seconds=600)

    assert run(worker.tick()) is False
    assert len(calls) == 1
    assert worker._sleep_until_next_wake() <= 300


def test_worker_fallback_sleep_is_slow_and_uses_local_wake_deadline():
    worker = Worker(FakeQueue(), poll_seconds=15)
    assert worker._sleep_until_next_wake() == 300
    worker.next_wake_at = "2000-01-01T00:00:00+00:00"
    assert worker._sleep_until_next_wake() == 1.0


class MultiAccountQueue:
    """Several queued runs on different accounts, claimed one per call."""

    def __init__(self, count):
        self.jobs = [
            {"id": f"run-{i}", "account_id": f"account-{i}", "status": "queued", "attempts": 0}
            for i in range(count)
        ]
        self.finished = {}

    async def recover_expired_leases(self):
        return 0

    async def enqueue_due_runs(self):
        return 0

    async def claim_run(self, worker_id, lease_seconds):
        for job in self.jobs:
            if job["status"] == "queued":
                job.update(status="in_progress", lease_token=f"lease-{job['id']}", attempts=1)
                return job.copy()
        return None

    async def get_account(self, account_id):
        return {"is_active": True, "cookies": []}

    async def begin_run(self, run_id, token, lease_seconds, is_manual=False):
        return True

    async def record_run_progress(self, run_id, token, **result):
        return True

    async def finish_run(self, run_id, token, **result):
        self.finished[run_id] = result["status"]
        return True


def test_worker_runs_different_accounts_in_parallel():
    queue = MultiAccountQueue(3)
    running = set()
    peak = []
    release = asyncio.Event()

    async def pipeline(account_id, **kwargs):
        running.add(account_id)
        peak.append(len(running))
        await release.wait()
        running.discard(account_id)
        return {"status": "success"}

    async def scenario():
        worker = Worker(queue, pipeline, concurrency=2)
        assert await worker.fill_slots() == 2  # two accounts start together
        await asyncio.sleep(0)
        assert running == {"account-0", "account-1"}
        assert await worker.fill_slots() == 0  # every slot is busy
        release.set()
        while worker.active:
            await asyncio.gather(*worker.active)
        assert await worker.fill_slots() == 1  # a freed slot takes the next account
        await asyncio.gather(*worker.active)

    run(scenario())
    assert max(peak) == 2
    assert queue.finished == {"run-0": "success", "run-1": "success", "run-2": "success"}


def test_one_failing_parallel_run_does_not_stop_the_others():
    queue = MultiAccountQueue(2)

    async def pipeline(account_id, **kwargs):
        if account_id == "account-0":
            raise RuntimeError("boom")
        await asyncio.sleep(0)
        return {"status": "success"}

    async def scenario():
        worker = Worker(queue, pipeline, concurrency=2)
        assert await worker.fill_slots() == 2
        await asyncio.gather(*worker.active)

    run(scenario())
    assert queue.finished == {"run-0": "needs_review", "run-1": "success"}
