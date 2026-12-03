import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet

from app.services import secrets
from app.services.supabase import client as db


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr(
        secrets, "settings", SimpleNamespace(cookie_encryption_key=Fernet.generate_key().decode())
    )

    async def forbidden():
        pytest.fail("Tests must never contact Supabase")

    monkeypatch.setattr(db, "get_supabase", forbidden)


def test_encryption_round_trip_random_nonce_and_no_plaintext():
    cookies = [{"name": "sid", "value": "COOKIE_SECRET", "domain": "example.test"}]
    first, second = secrets.encrypt_cookies(cookies), secrets.encrypt_cookies(cookies)
    assert first != second and "COOKIE_SECRET" not in first
    assert secrets.decrypt_cookies(first) == cookies


def test_missing_key_allows_empty_cookies_but_not_credentials(monkeypatch):
    monkeypatch.setattr(secrets.settings, "cookie_encryption_key", "")
    assert secrets.encrypt_cookies([]) is None
    assert secrets.decrypt_cookies(None) == []
    with pytest.raises(secrets.CookieEncryptionError, match="COOKIE_ENCRYPTION_KEY is required"):
        secrets.encrypt_cookies([{"value": "secret"}])


def test_wrong_key_and_corrupt_ciphertext_fail_without_disclosure(monkeypatch):
    encrypted = secrets.encrypt_cookies([{"value": "COOKIE_SECRET"}])
    monkeypatch.setattr(secrets.settings, "cookie_encryption_key", Fernet.generate_key().decode())
    for value in (encrypted, "COOKIE_SECRET"):
        with pytest.raises(secrets.CookieEncryptionError) as exc:
            secrets.decrypt_cookies(value)
        assert "COOKIE_SECRET" not in str(exc.value) and encrypted not in str(exc.value)


def test_redaction_includes_credential_keys_and_cookie_values_used_as_keys():
    result = secrets.redact(
        {"COOKIE_SECRET": "echo COOKIE_SECRET", "authorization": "Bearer secret"},
        [{"value": "COOKIE_SECRET"}],
    )
    assert result == {"[REDACTED]": "echo [REDACTED]", "authorization": "[REDACTED]"}


class Query:
    def __init__(self, fake, name, data=None):
        self.fake, self.name, self.data = fake, name, data
        self.columns = None
        self.filters = []

    def select(self, columns):
        self.columns = columns
        return self

    def eq(self, field, value):
        self.filters.append((field, value))
        return self

    def order(self, *args, **kwargs):
        return self

    def limit(self, *args):
        return self

    def insert(self, data):
        self.data = data
        return self

    def update(self, data):
        self.update_data = data
        return self

    async def execute(self):
        await asyncio.sleep(0)  # interleave concurrent independent builders
        self.fake.calls.append(self)
        if self.name.startswith("survey_") and self.name != "survey_accounts":
            return SimpleNamespace(data=self.data)
        rows = self.fake.rows
        if hasattr(self, "update_data"):
            for row in rows:
                if all(row.get(field) == value for field, value in self.filters):
                    row.update(self.update_data)
            return SimpleNamespace(data=rows)
        if self.data:
            rows = [{"id": "new", **self.data}]
        for field, value in self.filters:
            rows = [row for row in rows if row.get(field) == value]
        return SimpleNamespace(data=rows)


class FakeClient:
    def __init__(self, rows=None):
        self.rows = rows or []
        self.calls = []

    def table(self, name):
        return Query(self, name)

    def rpc(self, name, params):
        return Query(self, name, params)


def use_fake(monkeypatch, rows=None):
    fake = FakeClient(rows)

    async def get():
        return fake

    monkeypatch.setattr(db, "get_supabase", get)
    return fake


def test_create_encrypts_input_and_masks_output(monkeypatch):
    fake = use_fake(monkeypatch)
    payload = {
        "url": "https://example.test",
        "cookies": [{"name": "sid", "value": "SECRET"}],
        "id": "attacker-chosen",
        "next_run_at": "attacker-time",
        "review_required": False,
    }
    row = asyncio.run(db.create_account(payload))
    persisted = fake.calls[0].data
    assert "cookies" not in persisted and "SECRET" not in str(persisted)
    assert "id" not in persisted and "review_required" not in persisted
    assert persisted["next_run_at"] != "attacker-time"
    assert row["has_cookies"] and "cookies_ciphertext" not in row and "cookies" not in row
    assert payload["cookies"][0]["value"] == "SECRET"


def test_public_read_does_not_select_secrets_internal_read_decrypts(monkeypatch):
    encrypted = secrets.encrypt_cookies([{"name": "sid", "value": "SECRET"}])
    fake = use_fake(
        monkeypatch,
        [
            {
                "id": "a",
                "url": "https://example.test",
                "has_cookies": True,
                "cookies": [],
                "cookies_ciphertext": encrypted,
            }
        ],
    )
    public = asyncio.run(db.get_public_account("a"))
    assert "cookies" not in public and "cookies_ciphertext" not in public
    assert "cookies_ciphertext" not in fake.calls[0].columns.split(",")
    internal = asyncio.run(db.get_account("a"))
    assert internal["cookies"][0]["value"] == "SECRET" and "cookies_ciphertext" not in internal


def test_legacy_plaintext_requires_explicit_migration(monkeypatch):
    use_fake(monkeypatch, [{"id": "a", "cookies": [{"value": "SECRET"}]}])
    with pytest.raises(secrets.CookieEncryptionError, match="migrate_cookies --apply"):
        asyncio.run(db.get_account("a"))


def test_empty_account_without_key_and_not_found(monkeypatch):
    monkeypatch.setattr(secrets.settings, "cookie_encryption_key", "")
    use_fake(monkeypatch, [{"id": "a", "cookies": [], "cookies_ciphertext": None}])
    assert asyncio.run(db.get_account("a"))["cookies"] == []
    assert asyncio.run(db.get_account("missing")) is None


def test_concurrent_rpc_builders_do_not_share_mutable_params(monkeypatch):
    fake = use_fake(monkeypatch)

    async def scenario():
        return await asyncio.gather(
            *[
                db._rpc("survey_begin_run", {"p_run_id": str(i), "p_lease_token": f"token-{i}"})
                for i in range(20)
            ]
        )

    results = asyncio.run(scenario())
    assert len({id(query) for query in fake.calls}) == 20
    assert results == [{"p_run_id": str(i), "p_lease_token": f"token-{i}"} for i in range(20)]


def test_progress_wrapper_always_sends_lease_token(monkeypatch):
    fake = use_fake(monkeypatch)
    asyncio.run(db.record_run_progress("run", "owned-token", [{"question": "q"}], 1, True))
    assert fake.calls[-1].data == {
        "p_run_id": "run",
        "p_lease_token": "owned-token",
        "p_audit_log": [{"question": "q"}],
        "p_questions_answered": 1,
        "p_submission_attempted": True,
    }


def test_cookie_migration_dry_run_and_compare_and_swap(monkeypatch):
    from app.workers import migrate_cookies

    original = [{"name": "sid", "value": "OLD_SECRET"}]
    row = {"id": "a", "cookies": original, "cookies_ciphertext": None}
    calls = []

    class Page:
        def select(self, *args):
            return self

        def order(self, *args):
            return self

        def limit(self, *args):
            return self

        def gt(self, *args):
            self.empty = True
            return self

        async def execute(self):
            return SimpleNamespace(data=[] if getattr(self, "empty", False) else [row.copy()])

    async def get():
        return SimpleNamespace(table=lambda name: Page())

    async def rpc(name, params):
        calls.append(params)
        assert name == "survey_migrate_cookies"
        assert params["p_expected_cookies"] == original
        assert secrets.decrypt_cookies(params["p_ciphertext"]) == original
        # Simulate another writer replacing the row before CAS: reject, don't clobber.
        return False

    monkeypatch.setattr(db, "get_supabase", get)
    monkeypatch.setattr(db, "_rpc", rpc)
    assert asyncio.run(migrate_cookies.migrate()) == {"found": 1, "migrated": 0, "conflicts": 0}
    assert not calls
    assert asyncio.run(migrate_cookies.migrate(apply=True)) == {
        "found": 1,
        "migrated": 0,
        "conflicts": 1,
    }
    assert row["cookies"] == original and row["cookies_ciphertext"] is None


def test_sql_entrypoints_identical_and_restricted():
    root = Path(__file__).resolve().parents[1]
    sql = (root / "supabase_schema.sql").read_text()
    assert sql == (root / "migrations/001_durable_queue.sql").read_text()
    for name in (
        "survey_record_run_progress",
        "survey_finish_run",
        "survey_retry_prebrowser",
        "survey_begin_run",
    ):
        body = sql.split(f"FUNCTION public.{name}(", 1)[1].split("END $$;", 1)[0]
        assert "p_lease_token" in body and "clock_timestamp()" in body
    assert "survey_one_pending_run" in sql and "FOR UPDATE SKIP LOCKED" in sql
    assert "FROM PUBLIC, anon, authenticated" in sql and "FORCE ROW LEVEL SECURITY" in sql
    assert "SECURITY DEFINER" not in sql


def test_email_cursor_update_uses_atomic_cursor_only_rpc(monkeypatch):
    fake = use_fake(monkeypatch)
    asyncio.run(db.update_email_monitor_state("paused", {"folders": {"INBOX": {"last_uid": 42}}}))
    assert len(fake.calls) == 1
    assert fake.calls[0].name == "survey_update_email_monitor_state"
    assert fake.calls[0].data == {
        "p_account_id": "paused",
        "p_state": {"folders": {"INBOX": {"last_uid": 42}}},
    }


def test_manual_email_and_link_triggers_are_not_mistaken_for_scheduled_runs():
    from app.services.supabase.client import is_manual_run

    assert is_manual_run({"audit_log": [{"trigger": "email"}]})
    assert is_manual_run({"audit_log": [{"trigger": "manual_link"}]})
    assert is_manual_run({"audit_log": [{"message": "Manual run triggered"}]})
    assert not is_manual_run({"audit_log": [{"message": "Scheduled check started"}]})
