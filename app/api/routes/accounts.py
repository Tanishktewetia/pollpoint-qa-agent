"""Authenticated account CRUD; never use the decrypted pipeline read here."""

import asyncio
import uuid

from fastapi import APIRouter, Depends, HTTPException, Response

from app.api.routes._safe import SafeRoute
from app.auth.dependencies import require_api_key
from app.schemas.account import AccountCreate, AccountUpdate, EmailWorkflowUpdate, SurveyAccount
from app.services.email_workflow import MailboxLoginFailed, gmail_mailbox_snapshot
from app.services.supabase import client as db

router = APIRouter(dependencies=[Depends(require_api_key)], route_class=SafeRoute)


@router.post("/", response_model=SurveyAccount, status_code=201)
async def create_account(payload: AccountCreate):
    data = payload.model_dump(mode="json")
    adapter = data.get("adapter") or {}
    if adapter.get("email_workflow_enabled"):
        email = str(adapter.get("email") or "")
        if not email.lower().endswith(("@gmail.com", "@googlemail.com")):
            raise HTTPException(422, "Use a Gmail address for invitation monitoring.")
        password = adapter.get("email_app_password")
        if not password:
            raise HTTPException(422, "Enter the Gmail app password before enabling email monitoring.")
        try:
            adapter["email_monitor_state"] = await asyncio.to_thread(gmail_mailbox_snapshot, email, password)
        except MailboxLoginFailed as exc:
            raise HTTPException(422, str(exc)) from None
    return await db.create_account(data)


@router.get("/", response_model=list[SurveyAccount])
async def list_accounts():
    return await db.list_accounts()


@router.get("/{account_id}", response_model=SurveyAccount)
async def get_account(account_id: uuid.UUID):
    record = await db.get_public_account(str(account_id))
    if record is None:
        raise HTTPException(404, "Account not found.")
    return record


@router.patch("/{account_id}", response_model=SurveyAccount)
async def update_account(account_id: uuid.UUID, payload: AccountUpdate):
    data = payload.model_dump(mode="json", exclude_none=True)
    updates = {key: value for key, value in data.items() if key in payload.model_fields_set}
    if not updates:
        raise HTTPException(422, "No fields provided for update.")
    # Older clients may omit the new sender fields; retain saved values.
    if "adapter" in updates and payload.adapter is not None:
        current = await db.get_public_account(str(account_id))
        if current is None:
            raise HTTPException(404, "Account not found.")
        saved_adapter = current.get("adapter") or {}
        for key in ("invitation_sender", "invitation_subject"):
            if key not in payload.adapter.model_fields_set and key in saved_adapter:
                updates["adapter"][key] = saved_adapter[key]
    if isinstance(updates.get("adapter"), dict) and updates["adapter"].get("email_workflow_enabled"):
        current = await db.get_public_account(str(account_id))
        if current is None:
            raise HTTPException(404, "Account not found.")
        adapter = updates["adapter"]
        if adapter.get("clear_email_app_password"):
            raise HTTPException(422, "Disable Gmail invitation monitoring before removing its app password.")
        email = str(adapter.get("email") or current.get("adapter", {}).get("email") or "")
        password = adapter.get("email_app_password") or await db.get_email_app_password(str(account_id))
        if not email.lower().endswith(("@gmail.com", "@googlemail.com")):
            raise HTTPException(422, "Use a Gmail address for invitation monitoring.")
        if not password:
            raise HTTPException(422, "Enter the Gmail app password before enabling email monitoring.")
        try:
            snapshot = await asyncio.to_thread(gmail_mailbox_snapshot, email, password)
        except MailboxLoginFailed as exc:
            raise HTTPException(422, str(exc)) from None
        prior = await db.get_email_monitor_state(str(account_id))
        same_mailbox = email.casefold() == str(current.get("adapter", {}).get("email") or "").casefold()
        if not same_mailbox or not current.get("adapter", {}).get("email_workflow_enabled") or prior.get("uidvalidity") != snapshot.get("uidvalidity"):
            adapter["email_monitor_state"] = snapshot
    record = await db.update_account(str(account_id), updates)
    if record is None:
        raise HTTPException(404, "Account not found.")
    return record


@router.put("/{account_id}/email-workflow", response_model=SurveyAccount)
async def update_email_workflow(account_id: uuid.UUID, payload: EmailWorkflowUpdate):
    account_key = str(account_id)
    current = await db.get_public_account(account_key)
    if current is None:
        raise HTTPException(404, "Account not found.")
    adapter = dict(current.get("adapter") or {})
    email = payload.email.strip()
    password = payload.email_app_password or await db.get_email_app_password(account_key)
    was_enabled = bool(adapter.get("email_workflow_enabled", False))
    # Older clients omitting sender fields retain the stored configuration.
    invitation_sender = payload.invitation_sender
    invitation_subject = payload.invitation_subject
    if "invitation_sender" not in payload.model_fields_set:
        invitation_sender = adapter.get("invitation_sender") or ""
    if "invitation_subject" not in payload.model_fields_set:
        invitation_subject = adapter.get("invitation_subject") or ""
    monitor_state = None
    if payload.enabled:
        if not invitation_sender:
            raise HTTPException(422, "Enter the invitation sender email before enabling monitoring.")
        if not password:
            raise HTTPException(422, "Enter the Gmail app password before enabling email monitoring.")
        try:
            monitor_state = await asyncio.to_thread(gmail_mailbox_snapshot, email, password)
        except MailboxLoginFailed as exc:
            raise HTTPException(422, str(exc)) from None
    adapter.update({
        "email": email,
        "email_workflow_enabled": payload.enabled,
        "invitation_sender": invitation_sender,
        "invitation_subject": invitation_subject,
    })
    if payload.email_app_password:
        adapter["email_app_password"] = "".join(payload.email_app_password.split())
    if monitor_state is not None:
        previous = await db.get_email_monitor_state(account_key)
        same_mailbox = email.casefold() == str(current.get("adapter", {}).get("email") or "").casefold()
        if was_enabled and same_mailbox and previous.get("uidvalidity") == monitor_state.get("uidvalidity"):
            monitor_state = previous
        adapter["email_monitor_state"] = monitor_state
    updated = await db.update_account(account_key, {"adapter": adapter})
    if updated is None:
        raise HTTPException(404, "Account not found.")
    return updated


@router.delete("/{account_id}", status_code=204)
async def delete_account(account_id: uuid.UUID):
    result = await db.delete_account(str(account_id))
    if result == "not_found":
        raise HTTPException(404, "Account not found.")
    if result == "busy":
        raise HTTPException(
            409, "Account has a pending run. Deactivate it and wait for its current run to finish."
        )
    return Response(status_code=204)

@router.get("/{account_id}/knowledge-base")
async def get_knowledge_base(account_id: uuid.UUID, search: str = ""):
    account_id = str(account_id)
    if await db.get_public_account(account_id) is None:
        raise HTTPException(404, "Account not found.")
    return await db.list_knowledge_entries(account_id, search=search[:200], limit=500)


@router.delete("/{account_id}/knowledge-base/{entry_id}", status_code=204)
async def remove_knowledge_entry(account_id: uuid.UUID, entry_id: uuid.UUID):
    if await db.get_public_account(str(account_id)) is None:
        raise HTTPException(404, "Account not found.")
    if not await db.delete_knowledge_entry(str(account_id), str(entry_id)):
        raise HTTPException(404, "Knowledge entry not found.")


@router.delete("/{account_id}/knowledge-base")
async def clear_knowledge_base(account_id: uuid.UUID):
    if await db.get_public_account(str(account_id)) is None:
        raise HTTPException(404, "Account not found.")
    return {"deleted": await db.clear_knowledge_base(str(account_id))}
