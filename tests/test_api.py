from datetime import UTC, datetime
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes import accounts, runs
from app.core.config import settings
from app.services.secrets import CookieEncryptionError
from app.services.supabase import client as db


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setattr(settings, "api_key", "test-api-key")

    async def forbidden(*args, **kwargs):
        pytest.fail("API must not access live Supabase or decrypted cookies")

    monkeypatch.setattr(db, "get_supabase", forbidden)
    monkeypatch.setattr(db, "get_account", forbidden)
    app = FastAPI()
    app.include_router(accounts.router, prefix="/accounts")
    app.include_router(runs.router, prefix="/runs")
    with TestClient(app) as client:
        client.headers["X-API-Key"] = "test-api-key"
        yield client


def account(**kwargs):
    return {
        "id": str(uuid4()),
        "url": "https://example.test/",
        "created_at": datetime.now(UTC).isoformat(),
        "has_cookies": True,
        "cookies": [{"value": "DO_NOT_RETURN"}],
        "cookies_ciphertext": "DO_NOT_RETURN",
        **kwargs,
    }


def run_row(account_id=None, **kwargs):
    return {
        "id": str(uuid4()),
        "account_id": account_id or str(uuid4()),
        "status": "queued",
        "ran_at": datetime.now(UTC).isoformat(),
        "lease_token": "DO_NOT_RETURN",
        **kwargs,
    }


def mock_async(monkeypatch, name, result):
    async def call(*args, **kwargs):
        return result

    monkeypatch.setattr(db, name, call)


def test_authentication(api):
    api.headers.pop("X-API-Key")
    assert api.get("/accounts/").status_code == 401
    assert api.get("/accounts/", headers={"X-API-Key": "wrong"}).status_code == 403


def test_account_list_masks_credentials(api, monkeypatch):
    mock_async(monkeypatch, "list_accounts", [account()])
    response = api.get("/accounts/")
    assert response.status_code == 200
    assert "DO_NOT_RETURN" not in response.text and '"cookies"' not in response.text
    assert response.json()[0]["has_cookies"] is True


def test_create_contract_and_masking(api, monkeypatch):
    captured = []

    async def create(payload):
        captured.append(payload)
        return account(**{k: v for k, v in payload.items() if k != "cookies"})

    monkeypatch.setattr(db, "create_account", create)
    response = api.post(
        "/accounts/",
        json={
            "url": "https://example.test",
            "profile": {"age": 28},
            "cookies": [{"name": "sid", "value": "SECRET", "domain": "example.test"}],
            "schedule": {"mode": "interval", "interval_minutes": 45},
        },
    )
    assert response.status_code == 201, response.text
    assert captured[0]["profile"] == {"age": 28}
    assert captured[0]["schedule"]["interval_minutes"] == 45
    assert "SECRET" not in response.text and "DO_NOT_RETURN" not in response.text


def test_validation_error_does_not_echo_cookie_inputs(api):
    response = api.post(
        "/accounts/", json={"url": "https://example.test", "cookies": [{"value": "COOKIE_SECRET"}]}
    )
    assert response.status_code == 422
    assert "COOKIE_SECRET" not in response.text and '"input"' not in response.text


def test_invalid_id_and_schedule(api):
    assert api.get("/accounts/not-a-uuid").status_code == 422
    response = api.post(
        "/accounts/", json={"url": "https://example.test", "schedule": {"timezone": "not/a-zone"}}
    )
    assert response.status_code == 422


def test_patch_missing_and_empty(api, monkeypatch):
    mock_async(monkeypatch, "update_account", None)
    aid = str(uuid4())
    assert api.patch(f"/accounts/{aid}", json={}).status_code == 422
    assert api.patch(f"/accounts/{aid}", json={"profile": {}}).status_code == 404


def test_patch_preserves_false_and_empty_cookies(api, monkeypatch):
    captured = []

    async def update(aid, payload):
        captured.append(payload)
        return account(id=aid, is_active=False, has_cookies=False)

    monkeypatch.setattr(db, "update_account", update)
    response = api.patch(f"/accounts/{uuid4()}", json={"is_active": False, "cookies": []})
    assert response.status_code == 200
    assert captured == [{"is_active": False, "cookies": []}]


def test_enable_email_workflow_validates_mailbox_and_never_returns_password(api, monkeypatch):
    aid = str(uuid4())
    mock_async(monkeypatch, "get_public_account", account(
        id=aid, url="https://pollpoint.example", adapter={"email": "person@gmail.com", "email_workflow_enabled": False},
    ))
    mock_async(monkeypatch, "get_email_app_password", None)
    mock_async(monkeypatch, "get_email_monitor_state", {})
    snapshots = []

    def snapshot(address, password):
        snapshots.append((address, password))
        return {"uidvalidity": "555", "last_uid": 42}

    monkeypatch.setattr(accounts, "gmail_mailbox_snapshot", snapshot)
    captured = []

    async def update(account_id, updates):
        captured.append((account_id, updates))
        public_adapter = dict(updates["adapter"])
        public_adapter.pop("email_app_password", None)
        public_adapter.pop("email_monitor_state", None)
        public_adapter["has_email_app_password"] = True
        return account(id=account_id, adapter=public_adapter)

    monkeypatch.setattr(db, "update_account", update)
    response = api.put(f"/accounts/{aid}/email-workflow", json={
        "enabled": True, "email": "person@gmail.com", "email_app_password": "GMAIL_APP_SECRET",
        "invitation_sender": "surveys@pollpoint.example", "invitation_subject": "A new survey is waiting",
    })
    assert response.status_code == 200, response.text
    assert snapshots == [("person@gmail.com", "GMAIL_APP_SECRET")]
    assert captured[0][1]["adapter"]["email_workflow_enabled"] is True
    assert captured[0][1]["adapter"]["invitation_sender"] == "surveys@pollpoint.example"
    assert captured[0][1]["adapter"]["invitation_subject"] == "A new survey is waiting"
    assert captured[0][1]["adapter"]["email_monitor_state"] == {"uidvalidity": "555", "last_uid": 42}
    assert "GMAIL_APP_SECRET" not in response.text


def test_email_workflow_requires_password_before_attempting_enable(api, monkeypatch):
    aid = str(uuid4())
    mock_async(monkeypatch, "get_public_account", account(
        id=aid, url="https://pollpoint.example", adapter={"email": "person@gmail.com", "email_workflow_enabled": False},
    ))
    mock_async(monkeypatch, "get_email_app_password", None)
    monkeypatch.setattr(accounts, "gmail_mailbox_snapshot", lambda *_: pytest.fail("must not connect"))
    response = api.put(f"/accounts/{aid}/email-workflow", json={
        "enabled": True, "email": "person@gmail.com",
    })
    assert response.status_code == 422


@pytest.mark.parametrize("outcome,code", [("not_found", 404), ("busy", 409), ("deleted", 204)])
def test_delete_outcomes(api, monkeypatch, outcome, code):
    mock_async(monkeypatch, "delete_account", outcome)
    assert api.delete(f"/accounts/{uuid4()}").status_code == code


@pytest.mark.parametrize("outcome,deduplicated", [("created", False), ("existing", True)])
def test_trigger_returns_durable_run_id(api, monkeypatch, outcome, deduplicated):
    row = run_row()
    mock_async(monkeypatch, "enqueue_run", {"outcome": outcome, "run": row})
    response = api.post(f"/runs/{row['account_id']}/trigger")
    assert response.status_code == 202
    assert response.json()["run_id"] == row["id"]
    assert response.json()["deduplicated"] is deduplicated
    assert "DO_NOT_RETURN" not in response.text


# Manual triggers intentionally run paused accounts, so enqueue has no "inactive" outcome.
@pytest.mark.parametrize("outcome,code", [("not_found", 404)])
def test_trigger_errors(api, monkeypatch, outcome, code):
    mock_async(monkeypatch, "enqueue_run", {"outcome": outcome})
    assert api.post(f"/runs/{uuid4()}/trigger").status_code == code


def test_run_history_and_lookup(api, monkeypatch):
    row = run_row(
        status="needs_review",
        review_reason="Unconfirmed",
        audit_log=[
            {"event": "info", "survey_url": "https://example.test/survey", "survey_link": "opened"},
            {"event": "llm_prompt", "prompt": "large prompt omitted from summaries"},
            {"event": "success", "points_balance": 42},
        ],
    )
    summary = {**row, "audit_log": [row["audit_log"][0], row["audit_log"][2]]}
    mock_async(monkeypatch, "get_public_account", account())
    mock_async(monkeypatch, "list_run_summaries", [summary])
    mock_async(monkeypatch, "get_run", row)
    history = api.get(f"/runs/{row['account_id']}/history")
    assert history.status_code == 200 and history.json()[0]["audit_log"] == summary["audit_log"]
    assert all("prompt" not in entry for entry in history.json()[0]["audit_log"])
    response = api.get(f"/runs/{row['id']}")
    assert response.status_code == 200 and "DO_NOT_RETURN" not in response.text


@pytest.mark.parametrize("outcome,code", [("not_found", 404), ("active", 409), ("deleted", 204)])
def test_delete_run_outcomes(api, monkeypatch, outcome, code):
    mock_async(monkeypatch, "delete_run", outcome)
    assert api.delete(f"/runs/{uuid4()}").status_code == code


def test_missing_account_history_and_run(api, monkeypatch):
    mock_async(monkeypatch, "get_public_account", None)
    mock_async(monkeypatch, "get_run", None)
    assert api.get(f"/runs/{uuid4()}/history").status_code == 404
    assert api.get(f"/runs/{uuid4()}").status_code == 404


def test_upstream_errors_do_not_leak(api, monkeypatch):
    async def failure():
        raise RuntimeError("SUPABASE_CREDENTIAL_AND_COOKIES")

    monkeypatch.setattr(db, "list_accounts", failure)
    response = api.get("/accounts/")
    assert response.status_code == 503 and "SUPABASE_CREDENTIAL" not in response.text


def test_encryption_configuration_error_actionable(api, monkeypatch):
    async def failure(payload):
        raise CookieEncryptionError("COOKIE_ENCRYPTION_KEY is required.")

    monkeypatch.setattr(db, "create_account", failure)
    response = api.post("/accounts/", json={"url": "https://example.test"})
    assert response.status_code == 503 and "COOKIE_ENCRYPTION_KEY" in response.text


def test_kill_workers_requires_api_key(monkeypatch):
    from app.api.routes import system

    monkeypatch.setattr(settings, "api_key", "test-api-key")
    app = FastAPI()
    app.include_router(system.router, prefix="/system")
    with TestClient(app) as client:
        assert client.post("/system/kill-workers").status_code == 401


def test_kill_workers_selects_worker_tree_only():
    from app.api.routes.system import select_targets

    processes = [
        (10, 1, r"C:\venv\Scripts\python.exe -m app.workers.scheduler"),
        (11, 10, r"C:\Python\python.exe -m app.workers.scheduler"),  # venv launcher child
        (12, 11, "node playwright driver"),
        (13, 12, "chrome.exe --type=renderer"),
        (20, 1, "python -m uvicorn main:app"),  # the API itself
        (21, 20, "powershell -Command ... app.workers.scheduler ..."),
        (30, 1, "code app/workers/scheduler.py"),
    ]
    workers, descendants = select_targets(processes, own_pid=20)
    assert workers == [10, 11]
    assert descendants == [12, 13]


def test_kill_workers_releases_host_leases(monkeypatch):
    from app.api.routes import system

    monkeypatch.setattr(settings, "api_key", "test-api-key")
    monkeypatch.setattr(system, "_kill_local_workers", lambda: {"workers": 2, "child_processes": 5})
    released = []

    async def release(hostname):
        released.append(hostname)
        return 1

    monkeypatch.setattr(db, "release_host_leases", release)
    app = FastAPI()
    app.include_router(system.router, prefix="/system")
    with TestClient(app) as client:
        body = client.post("/system/kill-workers", headers={"X-API-Key": "test-api-key"}).json()
    assert body["status"] == "success" and body["workers"] == 2 and body["released_runs"] == 1
    assert len(released) == 1 and "Restart the worker" in body["message"]


def test_worker_count_treats_venv_launcher_as_one():
    from app.api.routes.system import count_workers

    processes = [
        (10, 1, "venv/python.exe -m app.workers.scheduler"),
        (11, 10, "base/python.exe -m app.workers.scheduler"),
        (40, 1, "python -m app.workers.scheduler"),
    ]
    assert count_workers(processes, own_pid=99) == 2


def test_start_worker_refuses_duplicate(monkeypatch):
    from app.api.routes import system

    monkeypatch.setattr(settings, "api_key", "test-api-key")
    monkeypatch.setattr(system, "in_container", lambda: False)
    monkeypatch.setattr(system, "_list_processes", lambda: [(10, 1, "python -m app.workers.scheduler")])

    def forbidden(*args, **kwargs):
        pytest.fail("must not launch a second worker")

    monkeypatch.setattr(system.subprocess, "Popen", forbidden)
    app = FastAPI()
    app.include_router(system.router, prefix="/system")
    with TestClient(app) as client:
        client.headers["X-API-Key"] = "test-api-key"
        assert client.post("/system/start-worker").json()["status"] == "already_running"
        assert client.get("/system/worker-status").json()["workers"] == 1


@pytest.mark.parametrize(
    "outcome,code", [("created", 202), ("not_found", 404), ("not_retryable", 409),
                     ("migration_required", 503)]
)
def test_guarded_retry_outcomes(api, monkeypatch, outcome, code):
    row = run_row(status="queued", retry_of_run_id=str(uuid4()))
    result = {"outcome": outcome}
    if outcome == "created":
        result.update(run=row, resume_url="https://survey.example/s/active")
    mock_async(monkeypatch, "enqueue_retry", result)
    response = api.post(f"/runs/{uuid4()}/retry")
    assert response.status_code == code
    if outcome == "created":
        assert response.json()["run_id"] == row["id"]
        assert "last saved survey page" in response.json()["message"]


@pytest.mark.parametrize("outcome,created", [("created", True), ("existing", False)])
def test_fresh_start_returns_new_run_and_refuses_to_duplicate_active_run(api, monkeypatch, outcome, created):
    row = run_row(status="queued")
    mock_async(monkeypatch, "enqueue_fresh_start", {"outcome": outcome, "run": row})
    response = api.post(f"/runs/{row['account_id']}/fresh-start")
    assert response.status_code == 202
    assert response.json()["run_id"] == row["id"]
    assert response.json()["deduplicated"] is (not created)
    if created:
        assert "resume a saved unfinished survey first" in response.json()["message"]
    else:
        assert "already active" in response.json()["message"]


def test_manual_link_queues_direct_run_and_rejects_dashboard_host(api, monkeypatch):
    aid = str(uuid4())
    mock_async(monkeypatch, "get_public_account", account(
        id=aid, url="https://account.example/dashboard", adapter={"allowed_hosts": ["surveys.example"]},
    ))
    queued = []

    async def enqueue(account_id, url):
        queued.append((account_id, url))
        return {"outcome": "created", "run": run_row(account_id, status="queued")}

    monkeypatch.setattr(db, "enqueue_manual_link", enqueue)
    response = api.post(f"/runs/{aid}/continue-link", json={"url": "https://surveys.example/survey/continue/abc"})
    assert response.status_code == 202, response.text
    assert response.json()["message"].find("directly") >= 0
    assert queued == [(aid, "https://surveys.example/survey/continue/abc")]

    rejected = api.post(f"/runs/{aid}/continue-link", json={"url": "https://other.example/survey/abc"})
    assert rejected.status_code == 422
    assert len(queued) == 1


def test_manual_link_rejects_active_account_run(api, monkeypatch):
    aid = str(uuid4())
    mock_async(monkeypatch, "get_public_account", account(
        id=aid, url="https://account.example/dashboard", adapter={},
    ))
    async def busy(account_id, url):
        return {"outcome": "busy"}
    monkeypatch.setattr(db, "enqueue_manual_link", busy)
    response = api.post(f"/runs/{aid}/continue-link", json={"url": "https://account.example/survey/abc"})
    assert response.status_code == 409
    assert "already queued or running" in response.json()["detail"]
