"""Service-role persistence. Every query/RPC gets its own request builder.

get_account is the INTERNAL pipeline boundary and returns decrypted cookies.
API handlers use get_public_account/list_accounts. Queue transitions are RPCs
with an expiring lease token; workers never update run rows directly by ID.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from postgrest.exceptions import APIError
from supabase import AsyncClient, create_async_client

from app.core.config import settings
from app.schemas.account import PROFILE_CONTEXT_KEY
from app.services.secrets import (
    CookieEncryptionError,
    decrypt_cookies,
    decrypt_secret,
    encrypt_cookies,
    encrypt_secret,
    redact,
)
from app.services.survey_links import pending_survey_link
from app.workers.schedule import DEFAULT_SCHEDULE, next_run_at

MANUAL_TRIGGER = "Manual run triggered"
SCHEDULED_TRIGGER = "Scheduled check started"
# Written by the queue when a worker's lease runs out mid-run.
LEASE_EXPIRED_PREFIX = "Worker lease expired"
PENDING = ["queued", "in_progress"]

_client: AsyncClient | None = None
_client_lock = asyncio.Lock()
ACCOUNT_FIELDS = (
    "id",
    "url",
    "is_active",
    "profile",
    "answer_policy",
    "schedule",
    "adapter",
    "max_questions",
    "max_pages",
    "has_cookies",
    "next_run_at",
    "created_at",
)
RUN_FIELDS = (
    "id",
    "account_id",
    "status",
    "questions_answered",
    "error",
    "review_reason",
    "audit_log",
    "ran_at",
    "started_at",
    "finished_at",
    "attempts",
    "submission_attempted",
    "retry_of_run_id",
)
EDITABLE_FIELDS = {
    "url",
    "cookies",
    "is_active",
    "profile",
    "answer_policy",
    "schedule",
    "adapter",
    "max_questions",
    "max_pages",
}


async def get_supabase() -> AsyncClient:
    global _client
    if _client is None:
        async with _client_lock:
            if _client is None:
                _client = await create_async_client(settings.supabase_url, settings.supabase_key)
    return _client


# Login secrets live encrypted inside the adapter JSON as "<name>_ciphertext".
ADAPTER_SECRETS = ("password", "email_app_password")


def _public_adapter(adapter: Any) -> dict:
    """Never return secrets; report only whether each one is saved."""
    data = dict(adapter) if isinstance(adapter, dict) else {}
    for name in ADAPTER_SECRETS:
        saved = bool(data.pop(f"{name}_ciphertext", None) or data.get(name))
        data.pop(name, None)
        data.pop(f"clear_{name}", None)
        data[f"has_{name}"] = saved
    # Mailbox cursor metadata is private worker state, not account UI data.
    data.pop("email_monitor_state", None)
    return data


def _internal_adapter(adapter: Any) -> dict:
    """Decrypted secrets for the browser worker only."""
    data = dict(adapter) if isinstance(adapter, dict) else {}
    for name in ADAPTER_SECRETS:
        ciphertext = data.pop(f"{name}_ciphertext", None)
        if ciphertext:
            data[name] = decrypt_secret(ciphertext)
        data.pop(f"has_{name}", None)
        data.pop(f"clear_{name}", None)
    return data


def _seal_adapter(adapter: dict, current: Any = None) -> dict:
    """Encrypt new secrets; keep saved ones when the field is left blank."""
    data = dict(adapter)
    current = current if isinstance(current, dict) else {}
    if "email_monitor_state" not in data and current.get("email_monitor_state"):
        data["email_monitor_state"] = current["email_monitor_state"]
    for name in ADAPTER_SECRETS:
        new = data.pop(name, None)
        clear = data.pop(f"clear_{name}", False)
        data.pop(f"has_{name}", None)
        data.pop(f"{name}_ciphertext", None)
        if isinstance(new, str) and new:
            ciphertext = encrypt_secret(new)
        elif clear:
            ciphertext = None
        elif current.get(f"{name}_ciphertext"):
            ciphertext = current[f"{name}_ciphertext"]
        elif isinstance(current.get(name), str) and current[name]:
            # Legacy plaintext from before encryption: encrypt it on this save.
            ciphertext = encrypt_secret(current[name])
        else:
            ciphertext = None
        if ciphertext:
            data[f"{name}_ciphertext"] = ciphertext
    return data


def public_account(row: dict, *, internal: bool = False) -> dict:
    data = {key: row[key] for key in ACCOUNT_FIELDS if key in row}
    if "adapter" in data:
        data["adapter"] = _internal_adapter(data["adapter"]) if internal else _public_adapter(data["adapter"])
    raw_profile = data.get("profile")
    profile = dict(raw_profile) if isinstance(raw_profile, dict) else {}
    context = profile.get(PROFILE_CONTEXT_KEY, "")
    if not isinstance(context, str):
        context = ""
    if not internal:
        profile.pop(PROFILE_CONTEXT_KEY, None)
    data["profile"] = profile
    data["profile_context"] = context
    return data


def public_run(row: dict) -> dict:
    return redact({key: row[key] for key in RUN_FIELDS if key in row})


async def _account_row(account_id: str, columns: str) -> dict | None:
    client = await get_supabase()
    response = (
        await client.table("survey_accounts")
        .select(columns)
        .eq("id", account_id)
        .limit(1)
        .execute()
    )
    return response.data[0] if response.data else None


async def get_public_account(account_id: str) -> dict | None:
    row = await _account_row(account_id, ",".join(ACCOUNT_FIELDS))
    return public_account(row) if row else None


async def get_account(account_id: str) -> dict[str, Any] | None:
    row = await _account_row(account_id, "*")
    if row is None:
        return None
    if row.get("cookies"):
        raise CookieEncryptionError(
            "Legacy plaintext cookies require migration. Run "
            "python -m app.workers.migrate_cookies --apply before starting workers."
        )
    return public_account(row, internal=True) | {"cookies": decrypt_cookies(row.get("cookies_ciphertext"))}


async def list_accounts(*, active_only: bool = False) -> list[dict]:
    client = await get_supabase()
    query = (
        client.table("survey_accounts")
        .select(",".join(ACCOUNT_FIELDS))
        .order("created_at", desc=True)
    )
    if active_only:
        query = query.eq("is_active", True)
    return [public_account(row) for row in (await query.execute()).data or []]


async def get_email_app_password(account_id: str) -> str | None:
    """Decrypt only the Gmail app password needed by the mail workflow."""
    row = await _account_row(account_id, "adapter")
    if not row or not isinstance(row.get("adapter"), dict):
        return None
    adapter = row["adapter"]
    ciphertext = adapter.get("email_app_password_ciphertext")
    if ciphertext:
        return decrypt_secret(ciphertext)
    return adapter.get("email_app_password") or None


async def get_email_monitor_state(account_id: str) -> dict:
    row = await _account_row(account_id, "adapter")
    if not row or not isinstance(row.get("adapter"), dict):
        return {}
    state = row["adapter"].get("email_monitor_state")
    return state if isinstance(state, dict) else {}


async def list_email_workflows() -> list[dict]:
    """Return enabled mailbox settings with decrypted secrets for the worker."""
    client = await get_supabase()
    response = await client.table("survey_accounts").select("id,adapter,url").execute()
    accounts = []
    for row in response.data or []:
        adapter = row.get("adapter") if isinstance(row.get("adapter"), dict) else {}
        if not adapter.get("email_workflow_enabled"):
            continue
        password = adapter.get("email_app_password")
        if adapter.get("email_app_password_ciphertext"):
            password = decrypt_secret(adapter["email_app_password_ciphertext"])
        accounts.append({
            "id": str(row["id"]),
            "url": row.get("url"),
            "email": adapter.get("email"),
            "email_app_password": password,
            "invitation_sender": adapter.get("invitation_sender") or "",
            "invitation_subject": adapter.get("invitation_subject") or "",
            "allowed_hosts": adapter.get("allowed_hosts") or [],
            "email_monitor_state": adapter.get("email_monitor_state") or {},
        })
    return accounts


async def update_email_monitor_state(account_id: str, state: dict) -> None:
    """Atomically update only mailbox cursor JSON without cancelling queued runs."""
    await _rpc("survey_update_email_monitor_state", {
        "p_account_id": account_id,
        "p_state": state,
    })

def _pending_unique_conflict(exc: APIError) -> bool:
    code = getattr(exc, "code", None)
    detail = " ".join(str(value or "") for value in (
        getattr(exc, "message", None), getattr(exc, "details", None), str(exc)
    )).casefold()
    return code == "23505" or "survey_one_pending_run" in detail


async def _pending_run(client, account_id: str) -> dict | None:
    response = await (
        client.table("run_logs").select("*").eq("account_id", account_id)
        .in_("status", PENDING).order("ran_at").limit(1).execute()
    )
    return response.data[0] if response.data else None


async def enqueue_email_run(account_id: str, survey_url: str, dedupe_key: str) -> dict:
    """Queue one email invitation; the partial unique index fences all triggers."""
    client = await get_supabase()
    recent = await (
        client.table("run_logs")
        .select("id,status,audit_log")
        .eq("account_id", account_id)
        .order("ran_at", desc=True)
        .limit(100)
        .execute()
    )
    for run in recent.data or []:
        if any(
            isinstance(event, dict) and event.get("email_dedupe_key") == dedupe_key
            for event in run.get("audit_log") or []
        ):
            return {"outcome": "duplicate", "run_id": str(run["id"])}
        if run.get("status") in PENDING:
            return {"outcome": "busy", "run": public_run(run)}
    event = {
        "event": "info",
        "message": "Survey invitation received by email; opening its survey link.",
        "trigger": "email",
        "survey_url": survey_url,
        "email_dedupe_key": dedupe_key,
        "timestamp": datetime.now(UTC).isoformat(),
    }
    try:
        response = await client.table("run_logs").insert({
            "account_id": account_id,
            "status": "queued",
            "audit_log": [event],
        }).execute()
    except APIError as exc:
        if not _pending_unique_conflict(exc):
            raise
        return {"outcome": "busy", "run": public_run(await _pending_run(client, account_id) or {})}
    return {"outcome": "created", "run_id": str(response.data[0]["id"])}


async def enqueue_manual_link(account_id: str, survey_url: str) -> dict:
    """Queue a direct survey-link run without consulting or replacing other links."""
    account = await get_public_account(account_id)
    if not account:
        return {"outcome": "not_found"}
    event = {
        "event": "info",
        "message": "Manual survey continuation link supplied; opening it directly.",
        "trigger": "manual_link",
        "survey_url": survey_url,
        "survey_link": "opened",
        "timestamp": datetime.now(UTC).isoformat(),
    }
    client = await get_supabase()
    try:
        response = await client.table("run_logs").insert({
            "account_id": account_id,
            "status": "queued",
            "audit_log": [event],
        }).execute()
    except APIError as exc:
        if not _pending_unique_conflict(exc):
            raise
        existing = await _pending_run(client, account_id)
        return {"outcome": "busy", "run": public_run(existing) if existing else None}
    return {"outcome": "created", "run": public_run(response.data[0])}


async def list_active_accounts() -> list[dict]:
    return await list_accounts(active_only=True)


def _account_payload(payload: dict, current_adapter: Any = None) -> dict:
    data = {key: value for key, value in payload.items() if key in EDITABLE_FIELDS}
    if isinstance(data.get("adapter"), dict):
        data["adapter"] = _seal_adapter(data["adapter"], current_adapter)
    if "profile_context" in payload:
        raw_profile = data.get("profile")
        profile = dict(raw_profile) if isinstance(raw_profile, dict) else {}
        context = payload.get("profile_context") or ""
        if context:
            profile[PROFILE_CONTEXT_KEY] = context
        else:
            profile.pop(PROFILE_CONTEXT_KEY, None)
        data["profile"] = profile
    if "cookies" in data:
        cookies = data.pop("cookies")
        data.update(cookies_ciphertext=encrypt_cookies(cookies), has_cookies=bool(cookies))
    return data


async def create_account(payload: dict[str, Any]) -> dict[str, Any]:
    data = _account_payload({"cookies": [], **payload})
    data.setdefault("schedule", DEFAULT_SCHEDULE.copy())
    data["next_run_at"] = (
        next_run_at(data["schedule"], datetime.now(UTC)).isoformat()
        if data.get("is_active", True)
        else None
    )
    client = await get_supabase()
    response = await client.table("survey_accounts").insert(data).execute()
    return public_account(response.data[0])


async def update_account(account_id: str, payload: dict[str, Any]) -> dict | None:
    # profile_context is stored inside profile for compatibility with the
    # existing table. Preserve the current profile when a narrow API patch
    # changes only the uploaded notes.
    if "profile_context" in payload and "profile" not in payload:
        current = await _account_row(account_id, "profile")
        payload = {**payload, "profile": (current or {}).get("profile") or {}}
    # The active toggle only controls scheduled checks. The SQL function fails
    # every queued run on deactivation, so remember queued manual runs first.
    current_adapter = None
    if "adapter" in payload:
        current_adapter = ((await _account_row(account_id, "adapter")) or {}).get("adapter")
    manual_queued = []
    if payload.get("is_active") is False:
        client = await get_supabase()
        queued = (
            await client.table("run_logs")
            .select("id,audit_log")
            .eq("account_id", account_id)
            .eq("status", "queued")
            .execute()
        )
        manual_queued = [run["id"] for run in queued.data or [] if is_manual_run(run)]
    row = await _rpc(
        "survey_update_account",
        {
            "p_account_id": account_id,
            "p_patch": _account_payload(payload, current_adapter),
        },
    )
    if manual_queued:
        await (
            client.table("run_logs")
            .update({"status": "queued", "error": None, "finished_at": None})
            .in_("id", manual_queued)
            .eq("status", "failed")
            .execute()
        )
    return public_account(row) if row else None


async def delete_account(account_id: str) -> str:
    return await _rpc("survey_delete_account", {"p_account_id": account_id})


async def _rpc(name: str, params: dict) -> Any:
    client = await get_supabase()
    response = await client.rpc(name, params).execute()
    return response.data


async def enqueue_run(account_id: str) -> dict:
    account = await get_public_account(account_id)
    if not account:
        return {"outcome": "not_found"}
    
    client = await get_supabase()
    active = await client.table("run_logs").select("*").eq("account_id", account_id).in_("status", PENDING).execute()
    if active.data:
        return {"outcome": "existing", "run": public_run(active.data[0])}

    trigger_event = {
        "event": "info",
        "message": MANUAL_TRIGGER,
        "timestamp": datetime.now(UTC).isoformat(),
    }

    # A manual run is independent of the active toggle and the schedule: it
    # neither requires the account to be active nor changes next_run_at.
    try:
        res = await client.table("run_logs").insert({
            "account_id": account_id,
            "status": "queued",
            "audit_log": [trigger_event],
        }).execute()
    except APIError as exc:
        if not _pending_unique_conflict(exc):
            raise
        existing = await _pending_run(client, account_id)
        return {"outcome": "existing", "run": public_run(existing)} if existing else {"outcome": "busy"}
    return {"outcome": "created", "run": public_run(res.data[0])}


async def enqueue_fresh_start(account_id: str) -> dict:
    """Queue a distinct dashboard run and suppress all currently open links."""
    account = await get_public_account(account_id)
    if not account:
        return {"outcome": "not_found"}

    client = await get_supabase()
    active = await (
        client.table("run_logs")
        .select("*")
        .eq("account_id", account_id)
        .in_("status", PENDING)
        .limit(1)
        .execute()
    )
    if active.data:
        return {"outcome": "existing", "run": public_run(active.data[0])}

    now = datetime.now(UTC).isoformat()
    audit = [{
        "event": "info",
        "message": MANUAL_TRIGGER,
        "fresh_start": True,
        "timestamp": now,
    }, {
        "event": "info",
        "message": "New run requested. The pipeline will resume a saved unfinished survey first, then check the dashboard for new surveys.",
        "timestamp": now,
    }]
    try:
        inserted = await client.table("run_logs").insert({
            "account_id": account_id,
            "status": "queued",
            "audit_log": audit,
        }).execute()
    except APIError:
        current = await (
            client.table("run_logs")
            .select("*")
            .eq("account_id", account_id)
            .in_("status", PENDING)
            .limit(1)
            .execute()
        )
        if current.data:
            return {"outcome": "existing", "run": public_run(current.data[0])}
        raise
    return {"outcome": "created", "run": public_run(inserted.data[0])}


def is_manual_run(run: dict) -> bool:
    return any(
        isinstance(entry, dict)
        and (
            entry.get("message") == MANUAL_TRIGGER
            or entry.get("trigger") in {"email", "manual_link", "manual"}
        )
        for entry in run.get("audit_log") or []
    )


async def enqueue_retry(source_run_id: str) -> dict:
    """Create a new history row for a safe retry of a needs-review run."""
    client = await get_supabase()
    response = await (
        client.table("run_logs")
        .select("id,account_id,status,submission_attempted,audit_log")
        .eq("id", source_run_id)
        .limit(1)
        .execute()
    )
    source_rows = response.data or []
    if not source_rows:
        return {"outcome": "not_found"}
    source = source_rows[0]
    if source.get("status") != "needs_review":
        return {"outcome": "not_retryable"}
    account_id = source["account_id"]
    existing = await (
        client.table("run_logs")
        .select("*")
        .eq("account_id", account_id)
        .in_("status", PENDING)
        .limit(1)
        .execute()
    )
    if existing.data:
        return {"outcome": "existing", "run": public_run(existing.data[0])}

    runs = await list_run_logs(account_id, limit=25)
    resume_url = pending_survey_link(runs)
    event = {
        "event": "info",
        "message": MANUAL_TRIGGER,
        "timestamp": datetime.now(UTC).isoformat(),
    }
    try:
        inserted = await client.table("run_logs").insert({
            "account_id": account_id,
            "status": "queued",
            "retry_of_run_id": source_run_id,
            "audit_log": [event],
        }).execute()
    except APIError as exc:
        if "retry_of_run_id" in str(exc) or "schema cache" in str(exc).lower():
            return {"outcome": "migration_required"}
        current = await (
            client.table("run_logs")
            .select("*")
            .eq("account_id", account_id)
            .in_("status", PENDING)
            .limit(1)
            .execute()
        )
        if current.data:
            return {"outcome": "existing", "run": public_run(current.data[0])}
        raise
    return {"outcome": "created", "run": public_run(inserted.data[0]), "resume_url": resume_url}


async def enqueue_auto_retry(
    source_run_id: str,
    account_id: str,
    *,
    attempt: int,
    max_attempts: int,
    delay_seconds: float,
    reason: str,
    origin_trigger: str = "scheduled",
    fallback_survey_url: str | None = None,
) -> dict:
    """Queue the next automatic attempt of a run that stopped for a recoverable reason.

    The new row links to its source through ``retry_of_run_id`` and becomes
    claimable after ``delay_seconds``. The one-pending-run index still applies:
    if another run was queued meanwhile, that run continues the survey instead.
    """
    now = datetime.now(UTC)
    not_before = now + timedelta(seconds=max(0.0, delay_seconds))
    event = {
        "event": "info",
        "message": f"Automatic retry {attempt} of {max_attempts} after a recoverable failure.",
        # "manual" keeps the retry claimable when the schedule toggle is off.
        "trigger": "manual",
        "auto_retry": {
            "attempt": attempt,
            "max_attempts": max_attempts,
            "not_before": not_before.isoformat(),
            "source_run_id": source_run_id,
            "origin_trigger": origin_trigger,
            "reason": str(reason or "")[:300],
            **({"fallback_survey_url": fallback_survey_url} if fallback_survey_url else {}),
        },
        "timestamp": now.isoformat(),
    }
    client = await get_supabase()
    try:
        inserted = await client.table("run_logs").insert({
            "account_id": account_id,
            "status": "queued",
            "retry_of_run_id": source_run_id,
            "available_at": not_before.isoformat(),
            "audit_log": [event],
        }).execute()
    except APIError as exc:
        if not _pending_unique_conflict(exc):
            raise
        return {"outcome": "existing"}
    return {"outcome": "created", "run": public_run(inserted.data[0])}


async def list_interrupted_runs(max_age_hours: float = 6) -> list[dict]:
    """Recent runs cut off by a worker stop or crash that nothing has continued yet."""
    client = await get_supabase()
    since = (datetime.now(UTC) - timedelta(hours=max_age_hours)).isoformat()
    interrupted = (
        await client.table("run_logs")
        .select("id,account_id,audit_log,finished_at,review_reason")
        .eq("status", "needs_review")
        .like("review_reason", f"{LEASE_EXPIRED_PREFIX}%")
        .gte("finished_at", since)
        .order("finished_at", desc=True)
        .limit(50)
        .execute()
    ).data or []
    if not interrupted:
        return []
    continued = (
        await client.table("run_logs")
        .select("retry_of_run_id")
        .in_("retry_of_run_id", [run["id"] for run in interrupted])
        .execute()
    ).data or []
    done = {row["retry_of_run_id"] for row in continued}
    # Only an account's most recent run is continued. If anything ran after the
    # interruption (a manual run, a schedule, an invitation), that run already
    # resumed the saved survey and the old one must not start again later.
    result = []
    seen_accounts: set[str] = set()
    for run in interrupted:  # Newest first.
        account_id = run["account_id"]
        if account_id in seen_accounts:
            continue
        seen_accounts.add(account_id)
        if run["id"] in done:
            continue
        newest = (
            await client.table("run_logs")
            .select("id")
            .eq("account_id", account_id)
            .order("ran_at", desc=True)
            .limit(1)
            .execute()
        ).data or []
        if newest and newest[0]["id"] == run["id"]:
            result.append(run)
    return result


async def get_retry_resume_url(retry_of_run_id: str) -> str | None:
    """Resolve the last open URL only from a retry that passed safe checks."""
    client = await get_supabase()
    response = await (
        client.table("run_logs")
        .select("id,account_id,status,submission_attempted")
        .eq("id", retry_of_run_id)
        .limit(1)
        .execute()
    )
    source = (response.data or [None])[0]
    if not source or source.get("status") != "needs_review":
        return None
    runs = await list_run_logs(source["account_id"], limit=25)
    return pending_survey_link(runs)


async def enqueue_due_runs(limit: int = 100) -> int:
    """Queue scheduled checks for accounts whose toggle is on and whose time has come.

    Unlike the SQL helper, a due check is kept (not skipped) while a manual run
    for the same account is still pending, so it starts right after that run.
    """
    client = await get_supabase()
    now = datetime.now(UTC)
    due = (
        await client.table("survey_accounts")
        .select("id,schedule,next_run_at,cookies")
        .eq("is_active", True)
        .lte("next_run_at", now.isoformat())
        .order("next_run_at")
        .limit(max(1, min(limit, 1000)))
        .execute()
    )
    total = 0
    for account in due.data or []:
        if account.get("cookies"):
            continue  # Legacy plaintext cookies must be migrated first.
        pending = (
            await client.table("run_logs")
            .select("id")
            .eq("account_id", account["id"])
            .in_("status", PENDING)
            .limit(1)
            .execute()
        )
        if pending.data:
            continue
        try:
            await client.table("run_logs").insert({
                "account_id": account["id"],
                "status": "queued",
                "audit_log": [
                    {"event": "info", "message": SCHEDULED_TRIGGER, "timestamp": now.isoformat()}
                ],
            }).execute()
        except APIError:
            continue  # Another run was queued concurrently (one pending run per account).
        total += 1
        await (
            client.table("survey_accounts")
            .update({"next_run_at": next_run_at(account.get("schedule") or {}, now).isoformat()})
            .eq("id", account["id"])
            .eq("is_active", True)
            .execute()
        )
    return total


async def _toggle_snapshot(account_ids: list[str]) -> dict[str, dict]:
    if not account_ids:
        return {}
    client = await get_supabase()
    rows = (
        await client.table("survey_accounts")
        .select("id,is_active,next_run_at,schedule")
        .in_("id", account_ids)
        .execute()
    )
    return {row["id"]: row for row in rows.data or []}


async def _restore_toggles(snapshot: dict[str, dict]) -> None:
    """Undo the SQL review pause: only the user changes the active toggle."""
    client = await get_supabase()
    for account_id, before in snapshot.items():
        update: dict[str, Any] = {"review_required": False}
        if before.get("is_active"):
            update["is_active"] = True
            update["next_run_at"] = before.get("next_run_at") or next_run_at(
                before.get("schedule") or {}, datetime.now(UTC)
            ).isoformat()
        await client.table("survey_accounts").update(update).eq("id", account_id).execute()


async def worker_cycle(worker_id: str, lease_seconds: int) -> dict:
    """Atomically recover leases, enqueue due schedules, claim work, and get the next wake time."""
    result = await _rpc("survey_worker_cycle", {
        "p_worker_id": worker_id, "p_lease_seconds": lease_seconds,
    })
    return result or {"run": None, "wake_at": None}


async def subscribe_run_events(on_change) -> tuple[Any, Any]:
    """Subscribe to run changes for authenticated dashboard event streams."""
    client = await get_supabase()
    await client.realtime.connect()
    channel = client.channel(f"survey-ui-runs-{uuid.uuid4()}")
    channel.on_postgres_changes(
        "*", lambda _payload: on_change(), schema="public", table="run_logs"
    )
    await channel.subscribe()
    return client, channel


async def subscribe_worker_events(on_queue_change, on_account_change) -> tuple[Any, Any]:
    """Subscribe to queue and account changes; callers own the returned client/channel."""
    client = await get_supabase()
    await client.realtime.connect()
    channel = client.channel(f"survey-worker-{uuid.uuid4()}")
    channel.on_postgres_changes(
        "*", lambda _payload: on_queue_change(), schema="public", table="run_logs"
    )
    channel.on_postgres_changes(
        "*", lambda _payload: on_account_change(), schema="public", table="survey_accounts"
    )
    await channel.subscribe()
    return client, channel


async def claim_run(worker_id: str, lease_seconds: int) -> dict | None:
    res = await _rpc(
        "survey_claim_run",
        {
            "p_worker_id": worker_id,
            "p_lease_seconds": lease_seconds,
        },
    )
    if res:
        return res
        
    client = await get_supabase()
    # The SQL claim skips paused accounts. Manual runs must still start; the
    # worker itself decides whether a scheduled run may proceed.
    stuck = (
        await client.table("run_logs")
        .select("*")
        .eq("status", "queued")
        .lt("attempts", 3)
        .lte("available_at", datetime.now(UTC).isoformat())
        .order("ran_at")
        .execute()
    )
    for run in stuck.data:
        if not is_manual_run(run):
            continue
        now = datetime.now(UTC)
        claimed = await client.table("run_logs").update({
            "status": "in_progress",
            "lease_token": str(uuid.uuid4()),
            "lease_expires_at": (now + timedelta(seconds=lease_seconds)).isoformat(),
            "worker_id": worker_id,
            "attempts": int(run.get("attempts") or 0) + 1,
            "started_at": now.isoformat(),
        }).eq("id", run["id"]).eq("status", "queued").execute()
        if claimed.data:
            return claimed.data[0]
    return None


async def begin_run(run_id: str, lease_token: str, lease_seconds: int, is_manual: bool = False) -> bool:
    """Mark browser execution as started, fenced by run id and live lease token.

    The account toggle is deliberately not consulted: the worker has already
    decided whether this run may start (manual runs ignore the toggle).
    """
    client = await get_supabase()
    now = datetime.now(UTC)
    res = await (
        client.table("run_logs")
        .update({
            "execution_started_at": now.isoformat(),
            "lease_expires_at": (now + timedelta(seconds=lease_seconds)).isoformat(),
        })
        .eq("id", run_id)
        .eq("lease_token", lease_token)
        .eq("status", "in_progress")
        .gt("lease_expires_at", now.isoformat())
        .is_("execution_started_at", "null")
        .execute()
    )
    return bool(res.data)


async def finish_run(
    run_id: str,
    lease_token: str,
    *,
    status: str,
    questions_answered: int = 0,
    error: str | None = None,
    review_reason: str | None = None,
    audit_log: list[dict] | None = None,
) -> bool:
    client = await get_supabase()
    run = (await client.table("run_logs").select("account_id").eq("id", run_id).limit(1).execute()).data
    snapshot = await _toggle_snapshot([run[0]["account_id"]] if run else [])
    finished = bool(
        await _rpc(
            "survey_finish_run",
            {
                "p_run_id": run_id,
                "p_lease_token": lease_token,
                "p_status": status,
                "p_questions_answered": questions_answered,
                "p_error": error,
                "p_review_reason": review_reason,
                "p_audit_log": redact(audit_log or []),
            },
        )
    )
    await _restore_toggles(snapshot)
    return finished


async def cancel_run(run_id: str) -> bool:
    client = await get_supabase()
    from datetime import UTC, datetime
    response = await client.table("run_logs").update({
        "status": "failed",
        "error": "Cancelled by user",
        "lease_token": None,
        "lease_expires_at": datetime.now(UTC).isoformat()
    }).eq("id", run_id).in_("status", ["queued", "in_progress"]).execute()
    return len(response.data) > 0


async def retry_prebrowser(run_id: str, lease_token: str, delay_seconds: int = 15) -> bool:
    return bool(
        await _rpc(
            "survey_retry_prebrowser",
            {
                "p_run_id": run_id,
                "p_lease_token": lease_token,
                "p_delay_seconds": delay_seconds,
            },
        )
    )


async def record_run_progress(
    run_id: str,
    lease_token: str,
    audit_log: list[dict],
    questions_answered: int,
    submission_attempted: bool = False,
) -> bool:
    return bool(
        await _rpc(
            "survey_record_run_progress",
            {
                "p_run_id": run_id,
                "p_lease_token": lease_token,
                "p_audit_log": redact(audit_log),
                "p_questions_answered": questions_answered,
                "p_submission_attempted": submission_attempted,
            },
        )
    )


async def diagnose_run_progress_rejection(
    run_id: str, lease_token: str, proposed_questions: int, proposed_audit_length: int
) -> str:
    """Best-effort reason for a false progress RPC result; never expose tokens."""
    client = await get_supabase()
    response = await (
        client.table("run_logs")
        .select("status,lease_token,lease_expires_at,questions_answered,audit_log,execution_started_at")
        .eq("id", run_id)
        .limit(1)
        .execute()
    )
    rows = response.data or []
    if not rows:
        return "run row missing"
    row = rows[0]
    if row.get("status") != "in_progress":
        return f"run status is {row.get('status') or 'unknown'}"
    if row.get("lease_token") != lease_token:
        return "lease token no longer owns the run"
    expiry = row.get("lease_expires_at")
    try:
        if not expiry or datetime.fromisoformat(expiry.replace("Z", "+00:00")) <= datetime.now(UTC):
            return "worker lease expired"
    except (TypeError, ValueError):
        return "lease expiry is invalid"
    if not row.get("execution_started_at"):
        return "execution start was not recorded"
    saved_questions = max(0, int(row.get("questions_answered") or 0))
    if proposed_questions < saved_questions:
        return f"question count regressed ({proposed_questions} < {saved_questions})"
    saved_audit_length = len(row.get("audit_log") or [])
    if proposed_audit_length < saved_audit_length:
        return f"audit history regressed ({proposed_audit_length} < {saved_audit_length})"
    return "database rejected progress despite current lease and monotonic counters"


async def recover_expired_leases() -> int:
    client = await get_supabase()
    expired = (
        await client.table("run_logs")
        .select("account_id")
        .eq("status", "in_progress")
        .lte("lease_expires_at", datetime.now(UTC).isoformat())
        .execute()
    )
    snapshot = await _toggle_snapshot(sorted({row["account_id"] for row in expired.data or []}))
    recovered = await _rpc("survey_recover_expired_leases", {})
    await _restore_toggles(snapshot)
    return recovered


async def release_host_leases(hostname: str) -> int:
    """Expire leases held by terminated workers on ``hostname`` and recover them now."""
    client = await get_supabase()
    rows = (
        await client.table("run_logs")
        .select("id,worker_id")
        .eq("status", "in_progress")
        .execute()
    )
    # worker_id is "<hostname>:<uuid>"; match exactly rather than with LIKE wildcards.
    run_ids = [
        row["id"] for row in rows.data or []
        if str(row.get("worker_id") or "").rpartition(":")[0] == hostname
    ]
    if not run_ids:
        return 0
    await (
        client.table("run_logs")
        .update({"lease_expires_at": datetime.now(UTC).isoformat()})
        .in_("id", run_ids)
        .eq("status", "in_progress")
        .execute()
    )
    await recover_expired_leases()
    return len(run_ids)


async def list_run_summaries(account_id: str | None = None, limit: int = 100) -> list[dict]:
    """Fetch compact run data for repeatedly refreshed UI lists."""
    client = await get_supabase()
    response = await client.rpc(
        "survey_list_run_summaries",
        {"p_account_id": account_id, "p_limit": limit},
    ).execute()
    return [public_run(row) for row in response.data or []]


async def list_run_logs(account_id: str | None = None, limit: int = 100) -> list[dict]:
    client = await get_supabase()
    query = (
        client.table("run_logs")
        .select(",".join(RUN_FIELDS))
        .order("ran_at", desc=True)
        .limit(limit)
    )
    if account_id:
        query = query.eq("account_id", account_id)
    return [public_run(row) for row in (await query.execute()).data or []]


async def get_run(run_id: str) -> dict | None:
    client = await get_supabase()
    response = (
        await client.table("run_logs")
        .select(",".join(RUN_FIELDS))
        .eq("id", run_id)
        .limit(1)
        .execute()
    )
    return public_run(response.data[0]) if response.data else None


async def delete_run(run_id: str) -> str:
    """Delete one terminal run; active jobs remain owned by the worker."""

    client = await get_supabase()
    response = (
        await client.table("run_logs")
        .select("status")
        .eq("id", run_id)
        .limit(1)
        .execute()
    )
    if not response.data:
        return "not_found"
    if response.data[0].get("status") in {"queued", "in_progress"}:
        return "active"
    await client.table("run_logs").delete().eq("id", run_id).execute()
    return "deleted"

KNOWLEDGE_FIELDS = "id,account_id,question_text,context_text,answer,answer_source,created_at,last_used_at,usage_count"


async def get_knowledge_entry(account_id: str, question_fingerprint: str) -> dict | None:
    client = await get_supabase()
    response = await (client.table("survey_knowledge_base").select("*")
                      .eq("account_id", account_id).eq("question_fingerprint", question_fingerprint)
                      .limit(1).execute())
    return response.data[0] if response.data else None


async def record_knowledge_use(entry_id: str, account_id: str) -> bool:
    client = await get_supabase()
    response = await client.rpc("survey_knowledge_touch", {
        "p_entry_id": entry_id, "p_account_id": account_id,
    }).execute()
    return bool(response.data)


async def save_knowledge_entry(*, account_id: str, question_fingerprint: str,
                               question_text: str, context_text: str, options_fingerprint: str,
                               context_fingerprint: str, answer: Any,
                               answer_source: str) -> dict:
    trusted = {"profile", "attention", "llm_persona", "llm_plausible", "llm_missing_fact", "llm_autonomous", "llm_correction"}
    if answer_source not in trusted:
        raise ValueError("Untrusted answer sources cannot be saved as reusable knowledge.")
    client = await get_supabase()
    response = await client.rpc("survey_knowledge_save", {
        "p_account_id": account_id, "p_question_fingerprint": question_fingerprint,
        "p_question_text": question_text[:2000], "p_context_text": context_text[:2000],
        "p_options_fingerprint": options_fingerprint,
        "p_context_fingerprint": context_fingerprint, "p_answer": answer,
        "p_answer_source": answer_source,
    }).execute()
    if not response.data:
        raise RuntimeError("Knowledge entry upsert was not confirmed.")
    return response.data


async def list_knowledge_entries(account_id: str, *, search: str = "", limit: int = 500) -> list[dict]:
    client = await get_supabase()
    query = (client.table("survey_knowledge_base").select(KNOWLEDGE_FIELDS)
             .eq("account_id", account_id).order("last_used_at", desc=True).limit(limit))
    if search.strip():
        query = query.ilike("question_text", f"%{search.strip()}%")
    return (await query.execute()).data or []


async def delete_knowledge_entry(account_id: str, entry_id: str) -> bool:
    client = await get_supabase()
    response = await (client.table("survey_knowledge_base").delete()
                      .eq("account_id", account_id).eq("id", entry_id).select("id").execute())
    return bool(response.data)


async def clear_knowledge_base(account_id: str) -> int:
    client = await get_supabase()
    response = await (client.table("survey_knowledge_base").delete()
                      .eq("account_id", account_id).select("id").execute())
    return len(response.data or [])
