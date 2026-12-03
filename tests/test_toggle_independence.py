"""Persistence rules: the active toggle is user-controlled and only gates scheduled checks."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from app.services.supabase import client as db


class Query:
    def __init__(self, store, table):
        self.store, self.table, self.filters, self.op, self.values = store, table, [], "select", None

    def select(self, *_):
        return self

    def order(self, *_ , **__):
        return self

    def limit(self, *_):
        return self

    def eq(self, key, value):
        self.filters.append(lambda row: row.get(key) == value)
        return self

    def in_(self, key, values):
        self.filters.append(lambda row: row.get(key) in values)
        return self

    def lte(self, key, value):
        self.filters.append(lambda row: row.get(key) is not None and row[key] <= value)
        return self

    def update(self, values):
        self.op, self.values = "update", values
        return self

    def insert(self, values):
        self.op, self.values = "insert", values
        return self

    async def execute(self):
        rows = self.store[self.table]
        if self.op == "insert":
            if any(r["account_id"] == self.values["account_id"] and r["status"] in db.PENDING for r in rows):
                raise db.APIError({"message": "duplicate", "code": "23505"})
            row = {"id": f"run-{len(rows) + 1}", **self.values}
            rows.append(row)
            return type("R", (), {"data": [row]})
        matched = [r for r in rows if all(f(r) for f in self.filters)]
        if self.op == "update":
            for row in matched:
                row.update(self.values)
        return type("R", (), {"data": [dict(row) for row in matched]})


class FakeClient:
    def __init__(self, accounts, runs):
        self.store = {"survey_accounts": accounts, "run_logs": runs}
        self.rpcs = []

    def table(self, name):
        return Query(self.store, name)


@pytest.fixture
def fake(monkeypatch):
    past = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
    account = {
        "id": "a1", "is_active": True, "review_required": False, "next_run_at": past,
        "schedule": {"mode": "interval", "interval_minutes": 120}, "cookies": [],
    }
    client = FakeClient([account], [])

    async def get_supabase():
        return client

    async def get_public_account(account_id):
        return account if account_id == "a1" else None

    monkeypatch.setattr(db, "get_supabase", get_supabase)
    monkeypatch.setattr(db, "get_public_account", get_public_account)
    return client, account


def test_manual_trigger_on_paused_account_does_not_touch_schedule(fake):
    client, account = fake
    account.update(is_active=False, next_run_at=None)
    result = asyncio.run(db.enqueue_run("a1"))
    assert result["outcome"] == "created"
    assert account["is_active"] is False and account["next_run_at"] is None


def test_due_check_waits_for_pending_manual_run_instead_of_being_skipped(fake):
    client, account = fake
    due_at = account["next_run_at"]
    client.store["run_logs"].append({"id": "m1", "account_id": "a1", "status": "in_progress",
                                     "audit_log": [{"message": db.MANUAL_TRIGGER}]})
    assert asyncio.run(db.enqueue_due_runs()) == 0
    assert account["next_run_at"] == due_at  # still due; queued once the manual run ends

    client.store["run_logs"][0]["status"] = "success"
    assert asyncio.run(db.enqueue_due_runs()) == 1
    assert account["next_run_at"] > due_at
    assert client.store["run_logs"][-1]["audit_log"][0]["message"] == db.SCHEDULED_TRIGGER


def test_paused_toggle_never_gets_scheduled_runs(fake):
    client, account = fake
    account["is_active"] = False
    assert asyncio.run(db.enqueue_due_runs()) == 0


def test_review_outcome_does_not_switch_toggle_off(fake, monkeypatch):
    client, account = fake
    client.store["run_logs"].append({"id": "r1", "account_id": "a1", "status": "in_progress"})

    async def sql_finish(name, params):
        # Simulates the installed SQL function, which pauses on needs_review.
        account.update(is_active=False, review_required=True, next_run_at=None)
        return True

    monkeypatch.setattr(db, "_rpc", sql_finish)
    assert asyncio.run(db.finish_run("r1", "token", status="needs_review", review_reason="check"))
    assert account["is_active"] is True and account["review_required"] is False
    assert account["next_run_at"] is not None


def test_turning_toggle_off_keeps_queued_manual_run(fake, monkeypatch):
    client, account = fake
    runs = client.store["run_logs"]
    runs.append({"id": "m1", "account_id": "a1", "status": "queued", "audit_log": [{"message": db.MANUAL_TRIGGER}]})
    runs.append({"id": "s1", "account_id": "a2", "status": "queued", "audit_log": [{"message": db.SCHEDULED_TRIGGER}]})

    async def sql_update(name, params):
        account.update(is_active=False, next_run_at=None)
        for run in runs:
            if run["status"] == "queued":
                run.update(status="failed", error="Account deactivated before execution.")
        return account

    monkeypatch.setattr(db, "_rpc", sql_update)
    asyncio.run(db.update_account("a1", {"is_active": False}))
    assert runs[0]["status"] == "queued" and runs[0]["error"] is None
