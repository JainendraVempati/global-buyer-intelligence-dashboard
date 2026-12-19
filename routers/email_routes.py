"""Email drafts, Gmail OAuth accounts, sending, replies, and follow-up routes."""

from __future__ import annotations

import secrets
import sqlite3
from typing import Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import RedirectResponse
from pydantic import BaseModel

from modules.auth.auth_dependencies import get_auth_db, get_current_user, require_csrf
from modules.email.gmail_service import (
    GmailConfigError,
    build_google_auth_url,
    exchange_code_for_tokens,
)
from modules.email.outreach_service import (
    approve_draft,
    approve_followup,
    cancel_followup,
    disconnect_email_account,
    generate_drafts,
    get_draft,
    list_drafts,
    list_sent_outreach,
    list_user_email_accounts,
    list_user_followups,
    list_user_replies,
    process_incoming_reply,
    reject_draft,
    save_connected_gmail_account,
    send_approved_draft,
    update_draft,
)

router = APIRouter(prefix="/api/email", tags=["email"])
_OAUTH_STATES: dict[str, int] = {}


class GenerateDraftsRequest(BaseModel):
    activity_type: str
    activity_ids: list[int]
    email_type: str = "B2B_BUYER_OUTREACH"
    tone: str | None = None


class UpdateDraftRequest(BaseModel):
    recipient_email: str | None = None
    subject: str | None = None
    body: str | None = None


class SendDraftRequest(BaseModel):
    account_id: int
    idempotency_key: str | None = None


class RecordReplyRequest(BaseModel):
    outreach_id: int
    provider_message_id: str
    subject: str = ""
    reply_text: str


@router.post("/drafts/generate")
def api_generate_drafts(
    payload: GenerateDraftsRequest,
    current_user: dict[str, Any] = Depends(require_csrf),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    try:
        with conn:
            result = generate_drafts(
                conn,
                user_id=current_user["user_id"],
                activity_type=payload.activity_type,
                activity_ids=payload.activity_ids,
                email_type=payload.email_type,
                tone=payload.tone,
            )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return result


@router.get("/drafts")
def api_list_drafts(
    status: str = "ALL",
    current_user: dict[str, Any] = Depends(get_current_user),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    return {"items": list_drafts(conn, current_user["user_id"], status=status)}


@router.get("/drafts/{draft_id}")
def api_get_draft(
    draft_id: int,
    current_user: dict[str, Any] = Depends(get_current_user),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    try:
        return get_draft(conn, current_user["user_id"], draft_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.put("/drafts/{draft_id}")
def api_update_draft(
    draft_id: int,
    payload: UpdateDraftRequest,
    current_user: dict[str, Any] = Depends(require_csrf),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    try:
        with conn:
            draft = update_draft(
                conn,
                user_id=current_user["user_id"],
                draft_id=draft_id,
                recipient_email=payload.recipient_email,
                subject=payload.subject,
                body=payload.body,
            )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"success": True, "draft": draft}


@router.post("/drafts/{draft_id}/approve")
def api_approve_draft(
    draft_id: int,
    current_user: dict[str, Any] = Depends(require_csrf),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    try:
        with conn:
            draft = approve_draft(conn, current_user["user_id"], draft_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"success": True, "draft": draft}


@router.post("/drafts/{draft_id}/reject")
def api_reject_draft(
    draft_id: int,
    current_user: dict[str, Any] = Depends(require_csrf),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    try:
        with conn:
            draft = reject_draft(conn, current_user["user_id"], draft_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"success": True, "draft": draft}


@router.post("/drafts/{draft_id}/send")
def api_send_draft(
    draft_id: int,
    payload: SendDraftRequest,
    current_user: dict[str, Any] = Depends(require_csrf),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    try:
        with conn:
            result = send_approved_draft(
                conn,
                user_id=current_user["user_id"],
                draft_id=draft_id,
                account_id=payload.account_id,
                idempotency_key=payload.idempotency_key,
            )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except GmailConfigError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code if exc.response is not None else 502
        if status == 401:
            raise HTTPException(
                status_code=401,
                detail="Gmail authorization expired or was revoked. Please disconnect and reconnect your Gmail account.",
            ) from exc
        raise HTTPException(
            status_code=502,
            detail=f"Gmail API error ({status}). Please try again or reconnect your Gmail account.",
        ) from exc
    return {"success": True, **result}


@router.get("/accounts/connect")
def api_connect_gmail(current_user: dict[str, Any] = Depends(get_current_user)):
    state = secrets.token_urlsafe(24)
    _OAUTH_STATES[state] = current_user["user_id"]
    try:
        auth_url = build_google_auth_url(state)
    except GmailConfigError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {"auth_url": auth_url, "state": state}


@router.get("/accounts/callback")
def api_gmail_callback(
    code: str = Query(...),
    state: str = Query(...),
    current_user: dict[str, Any] = Depends(get_current_user),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    expected_user = _OAUTH_STATES.pop(state, None)
    if expected_user != current_user["user_id"]:
        raise HTTPException(status_code=400, detail="Invalid OAuth state.")
    try:
        tokens = exchange_code_for_tokens(code)
    except GmailConfigError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"Google OAuth token exchange failed: {exc}") from exc
    email_addr = tokens.get("email_address")
    if not email_addr:
        raise HTTPException(status_code=400, detail="Could not determine Gmail address.")
    with conn:
        save_connected_gmail_account(
            conn,
            user_id=current_user["user_id"],
            email_address=email_addr,
            credentials=tokens,
        )
    return RedirectResponse(url="/?gmail=connected")


@router.get("/accounts")
def api_list_accounts(
    current_user: dict[str, Any] = Depends(get_current_user),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    return {"items": list_user_email_accounts(conn, current_user["user_id"])}


@router.delete("/accounts/{account_id}")
def api_disconnect_account(
    account_id: int,
    current_user: dict[str, Any] = Depends(require_csrf),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    with conn:
        ok = disconnect_email_account(conn, current_user["user_id"], account_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Email account not found")
    return {"success": True}


@router.get("/sent")
def api_list_sent(
    current_user: dict[str, Any] = Depends(get_current_user),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    return {"items": list_sent_outreach(conn, current_user["user_id"])}


@router.get("/replies")
def api_list_replies(
    current_user: dict[str, Any] = Depends(get_current_user),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    return {"items": list_user_replies(conn, current_user["user_id"])}


@router.post("/replies/record")
def api_record_reply(
    payload: RecordReplyRequest,
    current_user: dict[str, Any] = Depends(require_csrf),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    try:
        with conn:
            res = process_incoming_reply(
                conn,
                user_id=current_user["user_id"],
                outreach_id=payload.outreach_id,
                provider_message_id=payload.provider_message_id,
                subject=payload.subject,
                reply_text=payload.reply_text,
            )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"success": True, **res}


@router.get("/followups")
def api_list_followups(
    current_user: dict[str, Any] = Depends(get_current_user),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    return {"items": list_user_followups(conn, current_user["user_id"])}


@router.post("/followups/{followup_id}/approve")
def api_approve_followup(
    followup_id: int,
    current_user: dict[str, Any] = Depends(require_csrf),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    try:
        with conn:
            item = approve_followup(conn, current_user["user_id"], followup_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"success": True, "followup": item}


@router.post("/followups/{followup_id}/cancel")
def api_cancel_followup(
    followup_id: int,
    current_user: dict[str, Any] = Depends(require_csrf),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    try:
        with conn:
            item = cancel_followup(conn, current_user["user_id"], followup_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"success": True, "followup": item}
