"""Email drafts, Gmail OAuth accounts, sending, replies, and follow-up routes."""

from __future__ import annotations

import base64
import binascii
import secrets
import sqlite3
import time
from typing import Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse, RedirectResponse
from pydantic import BaseModel

from modules.auth.auth_dependencies import get_auth_db, get_current_user, require_csrf
from modules.email.gmail_service import (
    GmailConfigError,
    build_google_auth_url,
    exchange_code_for_tokens,
)
from modules.email.outreach_service import (
    add_draft_attachment,
    approve_draft,
    approve_followup,
    cancel_followup,
    delete_draft_attachment,
    disconnect_email_account,
    generate_drafts,
    get_draft,
    get_email_notifications,
    list_draft_attachments,
    list_drafts,
    list_sent_outreach,
    list_user_email_accounts,
    list_user_followups,
    list_user_replies,
    mark_all_replies_read,
    mark_reply_read,
    process_incoming_reply,
    reject_draft,
    save_connected_gmail_account,
    send_approved_draft,
    sync_gmail_replies,
    update_draft,
)
from modules.services.resume_customizer import (
    customize_resume_for_draft,
    remove_customized_resume_from_draft,
)

router = APIRouter(prefix="/api/email", tags=["email"])
_OAUTH_STATES: dict[str, tuple[int, float]] = {}
_OAUTH_STATE_TTL_SECONDS = 900  # 15 minutes


def _prune_oauth_states() -> None:
    now = time.monotonic()
    expired = [k for k, (_, exp) in _OAUTH_STATES.items() if exp <= now]
    for k in expired:
        _OAUTH_STATES.pop(k, None)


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


class AddAttachmentRequest(BaseModel):
    filename: str
    content_type: str | None = None
    data_base64: str
    attachment_kind: str = "FILE"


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


@router.post("/drafts/{draft_id}/attachments")
def api_add_draft_attachment(
    draft_id: int,
    payload: AddAttachmentRequest,
    current_user: dict[str, Any] = Depends(require_csrf),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    raw_b64 = payload.data_base64.strip()
    if "," in raw_b64 and raw_b64.lower().startswith("data:"):
        raw_b64 = raw_b64.split(",", 1)[1]
    try:
        file_bytes = base64.b64decode(raw_b64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(status_code=400, detail="Invalid base64 file payload.") from exc

    try:
        with conn:
            attachment = add_draft_attachment(
                conn,
                user_id=current_user["user_id"],
                draft_id=draft_id,
                filename=payload.filename,
                content_type=payload.content_type,
                data_bytes=file_bytes,
                attachment_kind=payload.attachment_kind,
            )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"success": True, "attachment": attachment}


@router.get("/drafts/{draft_id}/attachments")
def api_list_draft_attachments(
    draft_id: int,
    current_user: dict[str, Any] = Depends(get_current_user),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    try:
        get_draft(conn, current_user["user_id"], draft_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"items": list_draft_attachments(conn, current_user["user_id"], draft_id)}


@router.delete("/drafts/{draft_id}/attachments/{attachment_id}")
def api_delete_draft_attachment(
    draft_id: int,
    attachment_id: int,
    current_user: dict[str, Any] = Depends(require_csrf),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    try:
        with conn:
            ok = delete_draft_attachment(
                conn,
                user_id=current_user["user_id"],
                draft_id=draft_id,
                attachment_id=attachment_id,
            )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not ok:
        raise HTTPException(status_code=404, detail="Attachment not found")
    return {"success": True}


@router.post("/drafts/{draft_id}/customize-resume")
def api_customize_resume_for_draft(
    draft_id: int,
    current_user: dict[str, Any] = Depends(require_csrf),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    try:
        with conn:
            result = customize_resume_for_draft(
                conn,
                user_id=current_user["user_id"],
                draft_id=draft_id,
            )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"success": True, **result}


@router.delete("/drafts/{draft_id}/customized-resume")
def api_remove_customized_resume_for_draft(
    draft_id: int,
    current_user: dict[str, Any] = Depends(require_csrf),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    try:
        with conn:
            removed = remove_customized_resume_from_draft(
                conn,
                user_id=current_user["user_id"],
                draft_id=draft_id,
            )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"success": True, "removed": removed}


@router.get("/drafts/{draft_id}/customized-resume/view")
def api_view_customized_resume(
    draft_id: int,
    current_user: dict[str, Any] = Depends(get_current_user),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    row = conn.execute(
        """SELECT a.filename, a.content_type, a.storage_path
        FROM email_drafts d
        JOIN email_draft_attachments a
          ON a.attachment_id = d.customized_resume_attachment_id
         AND a.user_id = d.user_id
        WHERE d.draft_id = ? AND d.user_id = ?""",
        (draft_id, current_user["user_id"]),
    ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="No customized resume is attached to this draft.")
    from pathlib import Path

    file_path = Path(row["storage_path"])
    if not file_path.exists():
        raise HTTPException(status_code=404, detail="Customized resume file not found on disk.")
    return FileResponse(
        path=file_path,
        media_type=row["content_type"] or "application/pdf",
        headers={"Content-Disposition": f'inline; filename="{row["filename"]}"'},
    )


@router.get("/notifications")
def api_email_notifications(
    current_user: dict[str, Any] = Depends(get_current_user),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    return get_email_notifications(conn, current_user["user_id"])


@router.post("/notifications/sync")
def api_sync_email_notifications(
    current_user: dict[str, Any] = Depends(require_csrf),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    with conn:
        result = sync_gmail_replies(conn, current_user["user_id"])
    return {"success": True, **result}


@router.post("/notifications/read-all")
def api_mark_all_notifications_read(
    current_user: dict[str, Any] = Depends(require_csrf),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    with conn:
        count = mark_all_replies_read(conn, current_user["user_id"])
    return {"success": True, "marked_read": count}


@router.post("/notifications/{reply_id}/read")
def api_mark_notification_read(
    reply_id: int,
    current_user: dict[str, Any] = Depends(require_csrf),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    with conn:
        ok = mark_reply_read(conn, current_user["user_id"], reply_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Notification not found")
    return {"success": True}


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
    except httpx.RequestError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Unable to reach Gmail API: {exc}",
        ) from exc
    return {"success": True, **result}


@router.get("/accounts/connect")
def api_connect_gmail(current_user: dict[str, Any] = Depends(get_current_user)):
    _prune_oauth_states()
    state = secrets.token_urlsafe(24)
    _OAUTH_STATES[state] = (current_user["user_id"], time.monotonic() + _OAUTH_STATE_TTL_SECONDS)
    try:
        auth_url = build_google_auth_url(state)
    except GmailConfigError as exc:
        _OAUTH_STATES.pop(state, None)
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {"auth_url": auth_url, "state": state}


@router.get("/accounts/callback")
def api_gmail_callback(
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    error: str | None = Query(default=None),
    current_user: dict[str, Any] = Depends(get_current_user),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    if error or not code or not state:
        return RedirectResponse(url="/?gmail=error")
    _prune_oauth_states()
    entry = _OAUTH_STATES.pop(state, None)
    expected_user = entry[0] if entry else None
    if expected_user != current_user["user_id"]:
        raise HTTPException(status_code=400, detail="Invalid or expired OAuth state.")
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
