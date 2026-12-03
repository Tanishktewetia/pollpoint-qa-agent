from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.services.supabase import client as db


class RetryQuery:
    def __init__(self, client):
        self.client = client
        self.filters = []
        self.data = None

    def select(self, *_):
        return self

    def eq(self, field, value):
        self.filters.append((field, value))
        return self

    def in_(self, field, values):
        self.filters.append((field, set(values)))
        return self

    def limit(self, *_):
        return self

    def insert(self, data):
        self.data = data
        return self

    async def execute(self):
        if self.data is not None:
            row = {"id": "retry-run", **self.data}
            self.client.inserted = row
            return SimpleNamespace(data=[row])
        if any(field == "id" for field, _ in self.filters):
            return SimpleNamespace(data=[self.client.source])
        return SimpleNamespace(data=[])


class RetryClient:
    def __init__(self, source):
        self.source, self.inserted = source, None

    def table(self, _):
        return RetryQuery(self)


@pytest.mark.asyncio
async def test_explicit_manual_retry_can_resume_uncertain_run(monkeypatch):
    source = {
        "id": "original-run",
        "account_id": "account-1",
        "status": "needs_review",
        "submission_attempted": True,
        "audit_log": [],
    }
    fake = RetryClient(source)

    async def get_client():
        return fake

    async def list_runs(*_, **__):
        return [
            {
                "audit_log": [
                    {
                        "survey_url": "https://survey.example/active",
                        "survey_link": "opened",
                        "timestamp": datetime.now(UTC).isoformat(),
                    }
                ]
            }
        ]

    monkeypatch.setattr(db, "get_supabase", get_client)
    monkeypatch.setattr(db, "list_run_logs", list_runs)

    result = await db.enqueue_retry("original-run")

    assert result["outcome"] == "created"
    assert result["run"]["retry_of_run_id"] == "original-run"
    assert result["resume_url"] == "https://survey.example/active"


@pytest.mark.asyncio
async def test_retry_resume_url_is_available_after_submission_uncertainty(monkeypatch):
    fake = RetryClient(
        {
            "id": "original-run",
            "account_id": "account-1",
            "status": "needs_review",
            "submission_attempted": True,
        }
    )

    async def get_client():
        return fake

    async def list_runs(*_, **__):
        return [
            {
                "audit_log": [
                    {
                        "survey_url": "https://survey.example/active",
                        "survey_link": "opened",
                        "timestamp": datetime.now(UTC).isoformat(),
                    }
                ]
            }
        ]

    monkeypatch.setattr(db, "get_supabase", get_client)
    monkeypatch.setattr(db, "list_run_logs", list_runs)

    assert await db.get_retry_resume_url("original-run") == "https://survey.example/active"
