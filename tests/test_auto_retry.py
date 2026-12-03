"""Automatic recovery: recoverable stops are retried, permanent ones are not."""

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.browser.adapter import LoginFailed, ReviewRequired
from app.pipelines import survey_pipeline
from app.services import secrets
from app.services.supabase import client as db
from app.workers.scheduler import Worker, origin_of, retry_delay_seconds


class Queue:
    """Lease/queue double that records what the worker asks for."""

    def __init__(self, audit=None, retry_of=None):
        self.job = {
            "id": "run-1", "account_id": "account-1", "status": "queued", "attempts": 0,
            "audit_log": audit or [], "retry_of_run_id": retry_of,
        }
        self.account = {"is_active": False, "cookies": [], "schedule": {}}
        self.token = None
        self.finishes = []
        self.retries = []
        self.resume_url = None
        self.reject_finish = False
        self.interrupted = []
        self.begin_manual = None

    async def recover_expired_leases(self):
        return 0

    async def enqueue_due_runs(self):
        return 0

    async def claim_run(self, worker_id, lease_seconds):
        if self.job["status"] != "queued":
            return None
        self.token = "lease-1"
        self.job.update(status="in_progress", lease_token=self.token)
        return self.job.copy()

    async def get_account(self, account_id):
        return self.account

    async def begin_run(self, run_id, token, lease_seconds, is_manual=False):
        self.begin_manual = is_manual
        return True

    async def record_run_progress(self, run_id, token, **result):
        return True

    async def finish_run(self, run_id, token, **result):
        if self.reject_finish:
            return False
        self.finishes.append(result)
        self.job["status"] = result["status"]
        return True

    async def get_retry_resume_url(self, run_id):
        return self.resume_url

    async def enqueue_auto_retry(self, source_run_id, account_id, **details):
        self.retries.append({"source": source_run_id, "account": account_id, **details})
        return {"outcome": "created"}

    async def list_interrupted_runs(self):
        return self.interrupted


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(secrets, "settings", SimpleNamespace())
    monkeypatch.setenv("WORKER_HEARTBEAT_FILE", str(tmp_path / "heartbeat"))


def run(coro):
    return asyncio.run(coro)


def manual_audit():
    return [{"event": "info", "message": db.MANUAL_TRIGGER, "timestamp": datetime.now(UTC).isoformat()}]


def retry_audit(attempt, **extra):
    return [{
        "event": "info", "trigger": "manual", "timestamp": datetime.now(UTC).isoformat(),
        "auto_retry": {"attempt": attempt, "max_attempts": 3, "origin_trigger": "manual", **extra},
    }]


def stopped(retryable, status="needs_review"):
    async def pipeline(account_id, run_id=None, progress_callback=None):
        return {"status": status, "review_reason": "Page did not load", "retryable": retryable,
                "error": "Login failed" if status == "failed" else None}

    return pipeline


def messages(queue):
    return " | ".join(str(entry.get("message")) for entry in queue.finishes[-1]["audit_log"])


def test_backoff_grows_and_is_capped():
    assert [retry_delay_seconds(n, 30) for n in (1, 2, 3, 4, 5)] == [30, 120, 480, 900, 900]


def test_recoverable_stop_is_finished_then_retried_with_backoff():
    queue = Queue(manual_audit())
    assert run(Worker(queue, stopped(True)).tick())
    assert queue.job["status"] == "needs_review"
    assert queue.retries == [{
        "source": "run-1", "account": "account-1", "attempt": 1, "max_attempts": 3,
        "delay_seconds": 30.0, "reason": "Page did not load", "origin_trigger": "manual",
        "fallback_survey_url": None,
    }]
    assert "Automatic retry 1 of 3" in messages(queue)


def test_escaped_exception_and_timeout_are_recoverable():
    async def crash(*args, **kwargs):
        raise RuntimeError("browser closed")

    async def hang(*args, **kwargs):
        await asyncio.Event().wait()

    for pipeline, options in ((crash, {}), (hang, {"timeout_seconds": 0.01, "lease_seconds": 30})):
        queue = Queue(manual_audit())
        run(Worker(queue, pipeline, **options).tick())
        assert queue.job["status"] == "needs_review"
        assert [retry["attempt"] for retry in queue.retries] == [1]


def test_stop_that_needs_a_person_is_not_retried():
    for retryable in (False, None):
        queue = Queue(manual_audit())
        run(Worker(queue, stopped(retryable)).tick())
        assert queue.retries == []
        assert "not retried automatically" in messages(queue)


def test_transient_login_failure_is_retried_and_permanent_one_is_not():
    queue = Queue(manual_audit())
    run(Worker(queue, stopped(True, status="failed")).tick())
    assert queue.job["status"] == "failed" and len(queue.retries) == 1
    queue = Queue(manual_audit())
    run(Worker(queue, stopped(False, status="failed")).tick())
    assert queue.retries == []


def test_retry_budget_is_enforced_and_reported():
    queue = Queue(retry_audit(2), retry_of="run-0")
    run(Worker(queue, stopped(True)).tick())
    assert [retry["attempt"] for retry in queue.retries] == [3]
    assert queue.retries[0]["delay_seconds"] == 480.0

    queue = Queue(retry_audit(3), retry_of="run-0")
    run(Worker(queue, stopped(True)).tick())
    assert queue.retries == []
    assert "used up (3 of 3)" in messages(queue)


def test_success_and_no_survey_never_retry():
    for status in ("success", "no_survey"):
        queue = Queue(manual_audit())

        async def pipeline(*args, status=status, **kwargs):
            return {"status": status, "submission_attempted": True, "retryable": True}

        run(Worker(queue, pipeline).tick())
        assert queue.retries == []


def test_cancelled_run_is_not_retried():
    queue = Queue(manual_audit())
    queue.reject_finish = True  # The user cancelled: the lease no longer belongs to the worker.
    run(Worker(queue, stopped(True)).tick())
    assert queue.retries == []


def test_disabled_auto_retry_keeps_the_old_behaviour():
    queue = Queue(manual_audit())
    worker = Worker(queue, stopped(True))
    worker.auto_retry_max = 0
    run(worker.tick())
    assert queue.retries == [] and queue.job["status"] == "needs_review"


def test_retry_keeps_the_original_trigger_and_survey_link():
    audit = [{"event": "info", "trigger": "email", "survey_url": "https://survey.example/s/1",
              "timestamp": datetime.now(UTC).isoformat()}]
    assert origin_of(audit) == ("email", "https://survey.example/s/1")
    queue = Queue(audit)
    run(Worker(queue, stopped(True)).tick())
    assert queue.retries[0]["origin_trigger"] == "email"
    assert queue.retries[0]["fallback_survey_url"] == "https://survey.example/s/1"


def test_retry_run_ignores_schedule_toggle_and_resumes_saved_or_original_link():
    seen = {}

    async def pipeline(account_id, run_id=None, progress_callback=None, resume_survey_url=None):
        seen["resume"] = resume_survey_url
        return {"status": "success", "submission_attempted": True}

    # The saved link from the earlier attempt wins.
    queue = Queue(retry_audit(1, fallback_survey_url="https://survey.example/start"), retry_of="run-0")
    queue.resume_url = "https://survey.example/page-7"
    run(Worker(queue, pipeline).tick())
    assert queue.begin_manual is True  # Account schedule is off, the retry still runs.
    assert seen["resume"] == "https://survey.example/page-7"

    # Nothing was saved before the stop: start from the link the chain was given.
    queue = Queue(retry_audit(1, fallback_survey_url="https://survey.example/start"), retry_of="run-0")
    run(Worker(queue, pipeline).tick())
    assert seen["resume"] == "https://survey.example/start"


def test_runs_cut_off_by_a_worker_stop_are_continued_promptly():
    queue = Queue()
    queue.job["status"] = "done"  # Nothing to claim; only recovery runs.
    queue.interrupted = [
        {"id": "run-9", "account_id": "account-1", "audit_log": manual_audit()},
        {"id": "run-8", "account_id": "account-2", "audit_log": retry_audit(3)},
    ]
    worker = Worker(queue, stopped(True))
    assert run(worker.recover_interrupted_runs()) == 1
    assert queue.retries[0]["source"] == "run-9" and queue.retries[0]["delay_seconds"] == 5.0
    # The periodic check is rate limited inside tick().
    run(worker.tick())
    assert len(queue.retries) == 1


class FailingGraph:
    def __init__(self, failure):
        self.failure = failure

    async def astream(self, *args, **kwargs):
        raise self.failure
        yield  # pragma: no cover - makes this an async generator


class QuietSession:
    activity = []
    submission_attempted = False

    async def close(self):
        return None

    async def checkpoint(self, state):
        return None


@pytest.mark.parametrize(
    ("failure", "status", "retryable"),
    [
        (ReviewRequired("Next did not produce a new question page."), "needs_review", True),
        (ReviewRequired("Encountered a captcha.", permanent=True), "needs_review", False),
        (LoginFailed("Incorrect email or password."), "failed", False),
        (LoginFailed("No new code email arrived.", permanent=False), "failed", True),
        (TimeoutError("Timeout 15000ms exceeded"), "needs_review", True),
        (RuntimeError("Target page, context or browser has been closed"), "needs_review", True),
    ],
)
def test_pipeline_marks_each_failure_as_recoverable_or_not(monkeypatch, failure, status, retryable):
    monkeypatch.setattr(survey_pipeline, "BrowserSession", QuietSession)
    monkeypatch.setattr(survey_pipeline, "build_graph", lambda: FailingGraph(failure))
    state = run(survey_pipeline.run_survey_pipeline("account-1"))
    assert state["status"] == status
    assert state["retryable"] is retryable


def test_auto_retry_row_is_delayed_linked_and_claimable(monkeypatch):
    inserted = {}

    class Table:
        def insert(self, row):
            inserted.update(row)
            return self

        async def execute(self):
            return SimpleNamespace(data=[{"id": "retry-1", **inserted}])

    class Client:
        def table(self, name):
            assert name == "run_logs"
            return Table()

    async def client():
        return Client()

    monkeypatch.setattr(db, "get_supabase", client)
    before = datetime.now(UTC)
    result = run(db.enqueue_auto_retry(
        "run-1", "account-1", attempt=2, max_attempts=3, delay_seconds=120,
        reason="Page did not load", origin_trigger="email",
        fallback_survey_url="https://survey.example/s/1",
    ))
    assert result["outcome"] == "created"
    assert inserted["retry_of_run_id"] == "run-1" and inserted["status"] == "queued"
    delay = (datetime.fromisoformat(inserted["available_at"]) - before).total_seconds()
    assert 119 <= delay <= 125
    event = inserted["audit_log"][0]
    assert db.is_manual_run({"audit_log": [event]})  # Claimable while the schedule is off.
    assert event["auto_retry"]["attempt"] == 2
    assert event["auto_retry"]["fallback_survey_url"] == "https://survey.example/s/1"


def test_interrupted_run_is_continued_only_when_nothing_ran_after_it(monkeypatch):
    interrupted = [
        {"id": "a2", "account_id": "A", "audit_log": [], "finished_at": "2026-11-14T10:00:00+00:00"},
        {"id": "a1", "account_id": "A", "audit_log": [], "finished_at": "2026-11-14T09:00:00+00:00"},
        {"id": "b1", "account_id": "B", "audit_log": [], "finished_at": "2026-11-14T09:30:00+00:00"},
        {"id": "c1", "account_id": "C", "audit_log": [], "finished_at": "2026-11-14T09:40:00+00:00"},
    ]
    newest = {"A": "a2", "B": "b-later-manual-run", "C": "c1"}
    continued = [{"retry_of_run_id": "c1"}]

    class Query:
        def __init__(self):
            self.filters = {}
            self.columns = ""

        def select(self, columns):
            self.columns = columns
            return self

        def eq(self, field, value):
            self.filters[field] = value
            return self

        def in_(self, field, values):
            self.filters[field] = values
            return self

        def like(self, *_):
            return self

        def gte(self, *_):
            return self

        def order(self, *_, **__):
            return self

        def limit(self, *_):
            return self

        async def execute(self):
            if self.columns == "retry_of_run_id":
                return SimpleNamespace(data=continued)
            if self.columns == "id":
                return SimpleNamespace(data=[{"id": newest[self.filters["account_id"]]}])
            return SimpleNamespace(data=interrupted)

    class Client:
        def table(self, name):
            return Query()

    async def client():
        return Client()

    monkeypatch.setattr(db, "get_supabase", client)
    # A: its newest run is the interruption -> continue. B: something ran later -> leave.
    # C: already continued by a retry -> leave.
    assert [row["id"] for row in run(db.list_interrupted_runs())] == ["a2"]
