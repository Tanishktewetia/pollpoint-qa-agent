"""Authenticated durable triggers/history. No API-side pipeline execution."""

import asyncio
import uuid
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse

from app.api.routes._safe import SafeRoute
from app.auth.dependencies import require_api_key
from app.schemas.account import ManualSurveyLink
from app.schemas.run import RunLog
from app.services.supabase import client as db
from app.services.survey_links import is_survey_url

router = APIRouter(dependencies=[Depends(require_api_key)], route_class=SafeRoute)


@router.post("/{account_id}/trigger", status_code=202)
async def trigger_run(account_id: uuid.UUID) -> dict:
    result = await db.enqueue_run(str(account_id))
    if result["outcome"] == "not_found":
        raise HTTPException(404, "Account not found.")
    run = db.public_run(result["run"])
    return {
        "message": "Run queued." if result["outcome"] == "created" else "Run already pending.",
        "account_id": str(account_id),
        "run_id": run["id"],
        "status": run["status"],
        "deduplicated": result["outcome"] == "existing",
        "run": run,
    }


@router.post("/{account_id}/continue-link", status_code=202)
async def continue_from_link(account_id: uuid.UUID, payload: ManualSurveyLink) -> dict:
    account_key = str(account_id)
    account = await db.get_public_account(account_key)
    if account is None:
        raise HTTPException(404, "Account not found.")
    survey_url = payload.url
    if not is_survey_url(survey_url, account.get("url")):
        raise HTTPException(422, "Enter a survey continuation link, not the account dashboard URL.")
    parsed = urlparse(survey_url)
    adapter = account.get("adapter") or {}
    allowed_hosts = {str(host).lower() for host in adapter.get("allowed_hosts") or []}
    account_host = urlparse(str(account.get("url") or "")).hostname
    if parsed.hostname not in allowed_hosts | {account_host}:
        raise HTTPException(422, "This link uses a host outside the account's site and allowed-host list. Add the host in Edit account first.")
    result = await db.enqueue_manual_link(account_key, survey_url)
    if result["outcome"] == "not_found":
        raise HTTPException(404, "Account not found.")
    if result["outcome"] == "busy":
        raise HTTPException(409, "A survey is already queued or running for this account. Your link was not queued; try again after that run finishes.")
    run = result["run"]
    return {
        "message": "Manual survey-link run queued. It will open this link directly and skip saved-link lookup.",
        "account_id": account_key,
        "run_id": run["id"],
        "status": run["status"],
        "deduplicated": False,
        "run": run,
    }


@router.post("/{account_id}/fresh-start", status_code=202)
async def fresh_start_run(account_id: uuid.UUID) -> dict:
    result = await db.enqueue_fresh_start(str(account_id))
    if result["outcome"] == "not_found":
        raise HTTPException(404, "Account not found.")
    run = db.public_run(result["run"])
    created = result["outcome"] == "created"
    return {
        "message": (
            "New run queued. A new run-history entry was created; the pipeline will resume a saved unfinished survey first, then check the dashboard for new surveys."
            if created else "A run is already active for this account; stop it before requesting a fresh start."
        ),
        "account_id": str(account_id),
        "run_id": run["id"],
        "status": run["status"],
        "deduplicated": not created,
        "run": run,
    }


@router.post("/{run_id}/retry", status_code=202)
async def retry_run(run_id: uuid.UUID) -> dict:
    result = await db.enqueue_retry(str(run_id))
    if result["outcome"] == "not_found":
        raise HTTPException(404, "Run not found.")
    if result["outcome"] == "not_retryable":
        raise HTTPException(409, "Only a run marked Needs review can be retried.")
    if result["outcome"] == "migration_required":
        raise HTTPException(503, "Apply migration 003_retry_run_checkpoint.sql before using guarded retry.")
    run = result["run"]
    message = (
        "Retry queued; it will reopen the last saved survey page when available. Verify the site first if the previous run may have submitted."
        if result["outcome"] == "created" and result.get("resume_url")
        else "Retry queued; it will reopen the account dashboard. Verify the site first if the previous run may have submitted."
        if result["outcome"] == "created"
        else "A run is already queued for this account."
    )
    return {
        "message": message,
        "account_id": run["account_id"],
        "run_id": run["id"],
        "status": run["status"],
        "deduplicated": result["outcome"] == "existing",
        "run": run,
    }


@router.get("/{account_id}/history", response_model=list[RunLog])
async def get_run_history(account_id: uuid.UUID, limit: int = Query(100, ge=1, le=1000)):
    if await db.get_public_account(str(account_id)) is None:
        raise HTTPException(404, "Account not found.")
    return await db.list_run_summaries(str(account_id), limit=limit)


@router.get("/", response_model=list[RunLog])
async def list_all_runs(limit: int = Query(100, ge=1, le=1000)):
    return await db.list_run_summaries(limit=limit)


@router.get("/events")
async def run_events():
    """Authenticated SSE invalidation stream; run data remains behind normal API reads."""
    async def events():
        changed = asyncio.Event()
        client, channel = await db.subscribe_run_events(changed.set)
        try:
            yield ": connected\n\n"
            while True:
                try:
                    await asyncio.wait_for(changed.wait(), timeout=20)
                except TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                changed.clear()
                yield "event: change\ndata: {}\n\n"
        finally:
            await client.remove_channel(channel)

    return StreamingResponse(
        events(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )


@router.get("/{run_id}", response_model=RunLog)
async def get_run(run_id: uuid.UUID):
    run = await db.get_run(str(run_id))
    if run is None:
        raise HTTPException(404, "Run not found.")
    return run


@router.delete("/{run_id}", status_code=204)
async def delete_run(run_id: uuid.UUID):
    outcome = await db.delete_run(str(run_id))
    if outcome == "not_found":
        raise HTTPException(404, "Run not found.")
    if outcome == "active":
        raise HTTPException(409, "Active runs cannot be deleted. Stop or finish the run first.")


@router.post("/{run_id}/cancel", status_code=200)
async def cancel_run(run_id: uuid.UUID):
    success = await db.cancel_run(str(run_id))
    if not success:
        raise HTTPException(409, "Run is already completed or not active.")
    return {"message": "Run cancelled."}
