"""User-scoped email outreach, approval, idempotent sending, replies, and follow-ups."""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

import httpx

from modules.ai.email_generator import generate_personalized_email
from modules.ai.followup_generator import generate_followup_draft
from modules.ai.reply_classifier import classify_reply
from modules.auth.profile_manager import get_user_with_profile
from modules.database_manager import clean_text, extract_email_list
from modules.email.gmail_service import refresh_access_token, send_gmail_message
from modules.email.token_crypto import decrypt_credentials, encrypt_credentials

_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")


def _is_valid_email(value: str | None) -> bool:
    return bool(value and _EMAIL_RE.match(value.strip()))


def _first_valid_email(raw: Any) -> str | None:
    for item in extract_email_list(raw):
        if _is_valid_email(item):
            return item
    return None


def extract_opportunity_contact(
    conn: sqlite3.Connection,
    *,
    user_id: int,
    activity_type: str,
    activity_id: int,
) -> dict[str, Any]:
    """Retrieve verified contact and opportunity context for a user-owned activity."""
    kind = activity_type.strip().upper()
    if kind == "JOB":
        row = conn.execute(
            """SELECT a.activity_id, a.job_id, j.job_title, j.company_name, j.required_skills,
                      j.location, j.country, j.employment_type, j.summary,
                      r.recruiter_name, r.recruiter_company, r.recruiter_email
               FROM user_job_activity a
               JOIN job_requirements j ON j.id = a.job_id
               LEFT JOIN job_recruiter_contacts jrc ON jrc.job_id = j.id
               LEFT JOIN recruiters r ON r.id = jrc.recruiter_id
               WHERE a.activity_id = ? AND a.user_id = ?
               LIMIT 1""",
            (activity_id, user_id),
        ).fetchone()
        if not row:
            raise LookupError("Job activity not found")
        email = _first_valid_email(row["recruiter_email"])
        return {
            "activity_id": row["activity_id"],
            "job_id": row["job_id"],
            "activity_type": "JOB",
            "recipient_email": email,
            "recipient_name": row["recruiter_name"],
            "contact_status": "READY" if email else "MISSING_EMAIL",
            "context": {
                "job_title": row["job_title"],
                "company_name": row["company_name"] or row["recruiter_company"],
                "recruiter_name": row["recruiter_name"],
                "required_skills": row["required_skills"],
                "location": row["location"],
                "country": row["country"],
                "employment_type": row["employment_type"],
                "summary": row["summary"],
            },
        }

    if kind == "LEAD":
        row = conn.execute(
            """SELECT a.activity_id, a.business_lead_id, b.business_name, b.business_category,
                      b.business_role, b.products, b.location, b.country, b.website,
                      b.evidence_quote, b.summary,
                      c.contact_name, c.designation, c.contact_email
               FROM user_lead_activity a
               JOIN business_leads b ON b.id = a.business_lead_id
               LEFT JOIN business_lead_contacts blc ON blc.business_lead_id = b.id
               LEFT JOIN business_contacts c ON c.id = blc.contact_id
               WHERE a.activity_id = ? AND a.user_id = ?
               LIMIT 1""",
            (activity_id, user_id),
        ).fetchone()
        if not row:
            raise LookupError("Lead activity not found")
        email = _first_valid_email(row["contact_email"])
        return {
            "activity_id": row["activity_id"],
            "business_lead_id": row["business_lead_id"],
            "activity_type": "LEAD",
            "recipient_email": email,
            "recipient_name": row["contact_name"],
            "contact_status": "READY" if email else "MISSING_EMAIL",
            "context": {
                "business_name": row["business_name"],
                "contact_name": row["contact_name"],
                "designation": row["designation"],
                "industry": row["business_category"],
                "business_role": row["business_role"],
                "products": row["products"],
                "location": row["location"],
                "country": row["country"],
                "website": row["website"],
                "evidence_quote": row["evidence_quote"],
                "summary": row["summary"],
            },
        }

    raise ValueError(f"Unsupported activity_type: {activity_type}")


def generate_drafts(
    conn: sqlite3.Connection,
    *,
    user_id: int,
    activity_type: str,
    activity_ids: list[int],
    email_type: str = "B2B_BUYER_OUTREACH",
    tone: str | None = None,
) -> dict[str, Any]:
    """Generate personalized drafts for one or more user-owned activities."""
    profile = get_user_with_profile(conn, user_id) or {}
    chosen_tone = tone or profile.get("preferred_tone") or "professional"
    kind = activity_type.strip().upper()

    created_drafts: list[dict[str, Any]] = []
    missing_email: list[dict[str, Any]] = []

    for act_id in activity_ids:
        info = extract_opportunity_contact(
            conn, user_id=user_id, activity_type=kind, activity_id=act_id
        )
        if info["contact_status"] == "MISSING_EMAIL":
            missing_email.append(
                {
                    "activity_id": act_id,
                    "activity_type": kind,
                    "status": "MISSING_EMAIL",
                    "name": info["context"].get("business_name") or info["context"].get("job_title"),
                }
            )
            continue

        generated = generate_personalized_email(
            email_type=email_type,
            tone=chosen_tone,
            opportunity_context=info["context"],
            user_profile=profile,
        )
        job_act_id = act_id if kind == "JOB" else None
        lead_act_id = act_id if kind == "LEAD" else None
        cur = conn.execute(
            """INSERT INTO email_drafts
            (user_id, activity_type, job_activity_id, lead_activity_id,
             recipient_email, recipient_name, email_type, subject, body, status, draft_stage)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'DRAFT', 'GENERATED')""",
            (
                user_id,
                kind,
                job_act_id,
                lead_act_id,
                info["recipient_email"],
                info["recipient_name"],
                email_type,
                generated["subject"],
                generated["body"],
            ),
        )
        draft_id = int(cur.lastrowid)
        if kind == "JOB":
            conn.execute(
                "UPDATE user_job_activity SET status = 'DRAFTED', updated_at = CURRENT_TIMESTAMP WHERE activity_id = ? AND user_id = ?",
                (act_id, user_id),
            )
        else:
            conn.execute(
                "UPDATE user_lead_activity SET status = 'DRAFTED', updated_at = CURRENT_TIMESTAMP WHERE activity_id = ? AND user_id = ?",
                (act_id, user_id),
            )
        draft_row = conn.execute("SELECT * FROM email_drafts WHERE draft_id = ?", (draft_id,)).fetchone()
        created_drafts.append(dict(draft_row))

    return {"drafts": created_drafts, "missing_email": missing_email}


def list_drafts(conn: sqlite3.Connection, user_id: int, status: str | None = None) -> list[dict[str, Any]]:
    sql = "SELECT * FROM email_drafts WHERE user_id = ?"
    params: list[Any] = [user_id]
    if status and status.upper() != "ALL":
        sql += " AND status = ?"
        params.append(status.strip().upper())
    sql += " ORDER BY draft_id DESC"
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def get_draft(conn: sqlite3.Connection, user_id: int, draft_id: int) -> dict[str, Any]:
    row = conn.execute(
        "SELECT * FROM email_drafts WHERE draft_id = ? AND user_id = ?",
        (draft_id, user_id),
    ).fetchone()
    if not row:
        raise LookupError("Email draft not found")
    return dict(row)


def update_draft(
    conn: sqlite3.Connection,
    *,
    user_id: int,
    draft_id: int,
    recipient_email: str | None = None,
    subject: str | None = None,
    body: str | None = None,
) -> dict[str, Any]:
    draft = get_draft(conn, user_id, draft_id)
    if draft["status"] == "SENT":
        raise ValueError("Cannot edit a draft that has already been sent.")
    new_email = clean_text(recipient_email) if recipient_email is not None else draft["recipient_email"]
    if new_email and not _is_valid_email(new_email):
        raise ValueError("Invalid recipient email address.")
    new_subject = subject if subject is not None else draft["subject"]
    new_body = body if body is not None else draft["body"]
    conn.execute(
        """UPDATE email_drafts SET
            recipient_email = ?,
            subject = ?,
            body = ?,
            status = 'DRAFT',
            draft_stage = 'EDITED',
            updated_at = CURRENT_TIMESTAMP
        WHERE draft_id = ? AND user_id = ?""",
        (new_email, new_subject, new_body, draft_id, user_id),
    )
    return get_draft(conn, user_id, draft_id)


def approve_draft(conn: sqlite3.Connection, user_id: int, draft_id: int) -> dict[str, Any]:
    draft = get_draft(conn, user_id, draft_id)
    if draft["status"] == "SENT":
        raise ValueError("Draft is already sent.")
    if not _is_valid_email(draft.get("recipient_email")):
        raise ValueError("A valid recipient_email is required before approval.")
    conn.execute(
        """UPDATE email_drafts SET
            status = 'APPROVED',
            draft_stage = 'APPROVED',
            approved_at = CURRENT_TIMESTAMP,
            updated_at = CURRENT_TIMESTAMP
        WHERE draft_id = ? AND user_id = ?""",
        (draft_id, user_id),
    )
    if draft["activity_type"] == "JOB" and draft["job_activity_id"]:
        conn.execute(
            "UPDATE user_job_activity SET status = 'APPROVED', updated_at = CURRENT_TIMESTAMP WHERE activity_id = ? AND user_id = ?",
            (draft["job_activity_id"], user_id),
        )
    elif draft["activity_type"] == "LEAD" and draft["lead_activity_id"]:
        conn.execute(
            "UPDATE user_lead_activity SET status = 'APPROVED', updated_at = CURRENT_TIMESTAMP WHERE activity_id = ? AND user_id = ?",
            (draft["lead_activity_id"], user_id),
        )
    return get_draft(conn, user_id, draft_id)


def reject_draft(conn: sqlite3.Connection, user_id: int, draft_id: int) -> dict[str, Any]:
    draft = get_draft(conn, user_id, draft_id)
    if draft["status"] == "SENT":
        raise ValueError("Cannot reject a draft that has already been sent.")
    conn.execute(
        """UPDATE email_drafts SET
            draft_stage = 'REJECTED',
            updated_at = CURRENT_TIMESTAMP
        WHERE draft_id = ? AND user_id = ?""",
        (draft_id, user_id),
    )
    return get_draft(conn, user_id, draft_id)


def save_connected_gmail_account(
    conn: sqlite3.Connection,
    *,
    user_id: int,
    email_address: str,
    credentials: dict[str, Any],
) -> dict[str, Any]:
    encrypted = encrypt_credentials(credentials)
    norm_email = email_address.strip().lower()
    conn.execute(
        """INSERT INTO user_email_accounts
        (user_id, provider, email_address, encrypted_credentials, connection_status)
        VALUES (?, 'Gmail', ?, ?, 'CONNECTED')
        ON CONFLICT(user_id, provider, email_address) DO UPDATE SET
            encrypted_credentials = excluded.encrypted_credentials,
            connection_status = 'CONNECTED',
            updated_at = CURRENT_TIMESTAMP""",
        (user_id, norm_email, encrypted),
    )
    row = conn.execute(
        """SELECT account_id, user_id, provider, email_address, connection_status, created_at, updated_at
        FROM user_email_accounts
        WHERE user_id = ? AND provider = 'Gmail' AND email_address = ?""",
        (user_id, norm_email),
    ).fetchone()
    return dict(row)


def list_user_email_accounts(conn: sqlite3.Connection, user_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        """SELECT account_id, user_id, provider, email_address, connection_status, created_at, updated_at
        FROM user_email_accounts
        WHERE user_id = ?
        ORDER BY account_id DESC""",
        (user_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def disconnect_email_account(conn: sqlite3.Connection, user_id: int, account_id: int) -> bool:
    cur = conn.execute(
        """UPDATE user_email_accounts
        SET connection_status = 'DISCONNECTED', encrypted_credentials = NULL, updated_at = CURRENT_TIMESTAMP
        WHERE account_id = ? AND user_id = ?""",
        (account_id, user_id),
    )
    return cur.rowcount > 0


def _refresh_account_token(conn: sqlite3.Connection, account_row: sqlite3.Row) -> str:
    creds = decrypt_credentials(account_row["encrypted_credentials"])
    refresh_token = creds.get("refresh_token")
    if not refresh_token:
        raise ValueError(
            "Gmail access token expired and no refresh token is available. Please disconnect and reconnect your Gmail account."
        )
    refreshed = refresh_access_token(str(refresh_token))
    new_access_token = refreshed.get("access_token")
    if not new_access_token:
        raise ValueError("Could not refresh Gmail access token. Please reconnect your Gmail account.")
    creds["access_token"] = new_access_token
    if refreshed.get("expires_in"):
        creds["expires_at"] = (
            datetime.now(timezone.utc) + timedelta(seconds=int(refreshed["expires_in"]) - 60)
        ).isoformat()
    conn.execute(
        "UPDATE user_email_accounts SET encrypted_credentials = ?, updated_at = CURRENT_TIMESTAMP WHERE account_id = ?",
        (encrypt_credentials(creds), account_row["account_id"]),
    )
    return str(new_access_token)


def _is_token_expired(creds: dict[str, Any]) -> bool:
    expires_at = creds.get("expires_at")
    if not expires_at:
        return False
    try:
        exp_dt = datetime.fromisoformat(str(expires_at).replace("Z", "+00:00"))
        if exp_dt.tzinfo is None:
            exp_dt = exp_dt.replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc) >= exp_dt
    except ValueError:
        return False


def _resolve_access_token(conn: sqlite3.Connection, account_row: sqlite3.Row) -> str:
    creds = decrypt_credentials(account_row["encrypted_credentials"])
    access_token = creds.get("access_token")
    refresh_token = creds.get("refresh_token")
    if access_token and not _is_token_expired(creds):
        return str(access_token)
    if refresh_token:
        return _refresh_account_token(conn, account_row)
    if access_token:
        return str(access_token)
    raise ValueError("Connected Gmail account has no valid OAuth token.")


def send_approved_draft(
    conn: sqlite3.Connection,
    *,
    user_id: int,
    draft_id: int,
    account_id: int,
    idempotency_key: str | None = None,
    sender_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Send an explicitly approved draft once using idempotency protection."""
    draft = get_draft(conn, user_id, draft_id)
    if draft["status"] == "SENT":
        existing = conn.execute(
            "SELECT * FROM outreach_tracking WHERE draft_id = ? AND user_id = ? ORDER BY outreach_id DESC LIMIT 1",
            (draft_id, user_id),
        ).fetchone()
        return {"already_sent": True, "outreach": dict(existing) if existing else None}

    if draft["status"] != "APPROVED":
        raise ValueError("Draft must be explicitly approved before sending.")

    recipient = (draft.get("recipient_email") or "").strip()
    if not _is_valid_email(recipient):
        raise ValueError("Draft recipient_email is invalid.")

    idem_key = (idempotency_key or f"draft:{user_id}:{draft_id}").strip()
    prior_attempt = conn.execute(
        "SELECT * FROM email_send_attempts WHERE idempotency_key = ?",
        (idem_key,),
    ).fetchone()
    if prior_attempt and prior_attempt["status"] == "SENT":
        existing = conn.execute(
            "SELECT * FROM outreach_tracking WHERE draft_id = ? AND user_id = ? ORDER BY outreach_id DESC LIMIT 1",
            (draft_id, user_id),
        ).fetchone()
        return {"already_sent": True, "outreach": dict(existing) if existing else None}

    account = conn.execute(
        "SELECT * FROM user_email_accounts WHERE account_id = ? AND user_id = ?",
        (account_id, user_id),
    ).fetchone()
    if not account or account["connection_status"] != "CONNECTED":
        raise ValueError("Selected Gmail account is not connected.")

    conn.execute(
        """INSERT OR IGNORE INTO email_send_attempts (user_id, draft_id, idempotency_key, status)
        VALUES (?, ?, ?, 'PENDING')""",
        (user_id, draft_id, idem_key),
    )

    try:
        access_token = _resolve_access_token(conn, account)
        dispatch = sender_fn or send_gmail_message
        try:
            send_result = dispatch(
                access_token=access_token,
                sender_email=account["email_address"],
                recipient_email=recipient,
                subject=draft["subject"] or "",
                body=draft["body"] or "",
            )
        except httpx.HTTPStatusError as http_exc:
            if http_exc.response is not None and http_exc.response.status_code == 401:
                refreshed_token = _refresh_account_token(conn, account)
                send_result = dispatch(
                    access_token=refreshed_token,
                    sender_email=account["email_address"],
                    recipient_email=recipient,
                    subject=draft["subject"] or "",
                    body=draft["body"] or "",
                )
            else:
                raise
    except Exception as exc:
        conn.execute(
            """UPDATE email_send_attempts
            SET status = 'FAILED', error_message = ?, updated_at = CURRENT_TIMESTAMP
            WHERE idempotency_key = ?""",
            (str(exc)[:500], idem_key),
        )
        raise

    msg_id = send_result.get("provider_message_id")
    thread_id = send_result.get("provider_thread_id")

    conn.execute(
        """UPDATE email_send_attempts
        SET status = 'SENT', provider_message_id = ?, updated_at = CURRENT_TIMESTAMP
        WHERE idempotency_key = ?""",
        (msg_id, idem_key),
    )
    outreach_id = int(
        conn.execute(
            """INSERT INTO outreach_tracking
            (user_id, draft_id, account_id, recipient_email, provider_message_id, provider_thread_id, delivery_status, reply_status)
            VALUES (?, ?, ?, ?, ?, ?, 'SENT', 'NONE')""",
            (user_id, draft_id, account_id, recipient, msg_id, thread_id),
        ).lastrowid
    )
    conn.execute(
        """UPDATE email_drafts
        SET status = 'SENT', draft_stage = 'SENT', sent_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP
        WHERE draft_id = ? AND user_id = ?""",
        (draft_id, user_id),
    )

    if draft["activity_type"] == "JOB" and draft["job_activity_id"]:
        conn.execute(
            "UPDATE user_job_activity SET status = 'SENT', updated_at = CURRENT_TIMESTAMP WHERE activity_id = ? AND user_id = ?",
            (draft["job_activity_id"], user_id),
        )
        job_row = conn.execute(
            "SELECT job_id FROM user_job_activity WHERE activity_id = ?",
            (draft["job_activity_id"],),
        ).fetchone()
        if job_row:
            conn.execute(
                """INSERT INTO email_suppression (user_id, job_id, suppressed_email, scope, reason)
                VALUES (?, ?, ?, 'JOB', 'SENT_OUTREACH')""",
                (user_id, job_row["job_id"], recipient.lower()),
            )
    elif draft["activity_type"] == "LEAD" and draft["lead_activity_id"]:
        conn.execute(
            "UPDATE user_lead_activity SET status = 'SENT', updated_at = CURRENT_TIMESTAMP WHERE activity_id = ? AND user_id = ?",
            (draft["lead_activity_id"], user_id),
        )
        lead_row = conn.execute(
            "SELECT business_lead_id FROM user_lead_activity WHERE activity_id = ?",
            (draft["lead_activity_id"],),
        ).fetchone()
        if lead_row:
            conn.execute(
                """INSERT INTO email_suppression (user_id, business_lead_id, suppressed_email, scope, reason)
                VALUES (?, ?, ?, 'COMPANY', 'SENT_OUTREACH')""",
                (user_id, lead_row["business_lead_id"], recipient.lower()),
            )

    # Schedule initial Day-4 follow-up (requires user approval before sending)
    scheduled_at = (datetime.now(timezone.utc) + timedelta(days=4)).strftime("%Y-%m-%d %H:%M:%S")
    conn.execute(
        """INSERT INTO followup_tracking (user_id, outreach_id, followup_number, scheduled_at, status)
        VALUES (?, ?, 1, ?, 'PENDING')""",
        (user_id, outreach_id, scheduled_at),
    )

    outreach = conn.execute(
        "SELECT * FROM outreach_tracking WHERE outreach_id = ?",
        (outreach_id,),
    ).fetchone()
    return {"already_sent": False, "outreach": dict(outreach)}


def list_sent_outreach(conn: sqlite3.Connection, user_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        """SELECT o.*, d.subject, d.email_type, d.activity_type, a.email_address AS sender_email
        FROM outreach_tracking o
        LEFT JOIN email_drafts d ON d.draft_id = o.draft_id
        LEFT JOIN user_email_accounts a ON a.account_id = o.account_id
        WHERE o.user_id = ?
        ORDER BY o.outreach_id DESC""",
        (user_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def process_incoming_reply(
    conn: sqlite3.Connection,
    *,
    user_id: int,
    outreach_id: int,
    provider_message_id: str,
    subject: str,
    reply_text: str,
) -> dict[str, Any]:
    """Record a matched reply, classify it, and cancel follow-ups for genuine replies."""
    outreach = conn.execute(
        "SELECT * FROM outreach_tracking WHERE outreach_id = ? AND user_id = ?",
        (outreach_id, user_id),
    ).fetchone()
    if not outreach:
        raise LookupError("Outreach record not found")

    classification = classify_reply(subject=subject, reply_text=reply_text)
    category = str(classification["category"])

    reply_id = int(
        conn.execute(
            """INSERT INTO email_replies
            (user_id, outreach_id, provider_message_id, reply_content_ref, is_read)
            VALUES (?, ?, ?, ?, 0)""",
            (
                user_id,
                outreach_id,
                provider_message_id,
                json.dumps({"category": category, "snippet": reply_text[:500]}, ensure_ascii=False),
            ),
        ).lastrowid
    )

    is_ooo = category == "OUT_OF_OFFICE"
    conn.execute(
        "UPDATE outreach_tracking SET reply_status = ? WHERE outreach_id = ?",
        (category, outreach_id),
    )

    if not is_ooo:
        # Genuine reply: mark activity REPLIED and cancel pending follow-ups
        conn.execute(
            """UPDATE followup_tracking
            SET status = 'CANCELLED'
            WHERE outreach_id = ? AND user_id = ? AND status IN ('PENDING', 'DRAFTED', 'APPROVED')""",
            (outreach_id, user_id),
        )
        if outreach["draft_id"]:
            draft = conn.execute(
                "SELECT activity_type, job_activity_id, lead_activity_id FROM email_drafts WHERE draft_id = ?",
                (outreach["draft_id"],),
            ).fetchone()
            if draft:
                if draft["activity_type"] == "JOB" and draft["job_activity_id"]:
                    conn.execute(
                        "UPDATE user_job_activity SET status = 'REPLIED', updated_at = CURRENT_TIMESTAMP WHERE activity_id = ?",
                        (draft["job_activity_id"],),
                    )
                elif draft["activity_type"] == "LEAD" and draft["lead_activity_id"]:
                    conn.execute(
                        "UPDATE user_lead_activity SET status = 'REPLIED', updated_at = CURRENT_TIMESTAMP WHERE activity_id = ?",
                        (draft["lead_activity_id"],),
                    )

    reply_row = conn.execute("SELECT * FROM email_replies WHERE reply_id = ?", (reply_id,)).fetchone()
    return {"reply": dict(reply_row), "classification": classification}


def list_user_replies(conn: sqlite3.Connection, user_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        """SELECT r.*, o.recipient_email, o.reply_status, d.subject
        FROM email_replies r
        JOIN outreach_tracking o ON o.outreach_id = r.outreach_id
        LEFT JOIN email_drafts d ON d.draft_id = o.draft_id
        WHERE r.user_id = ?
        ORDER BY r.reply_id DESC""",
        (user_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def list_user_followups(conn: sqlite3.Connection, user_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        """SELECT f.*, o.recipient_email, o.reply_status, d.subject AS original_subject
        FROM followup_tracking f
        JOIN outreach_tracking o ON o.outreach_id = f.outreach_id
        LEFT JOIN email_drafts d ON d.draft_id = o.draft_id
        WHERE f.user_id = ?
        ORDER BY f.followup_id DESC""",
        (user_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def approve_followup(conn: sqlite3.Connection, user_id: int, followup_id: int) -> dict[str, Any]:
    row = conn.execute(
        """SELECT f.*, o.recipient_email, o.reply_status, o.draft_id AS orig_draft_id
        FROM followup_tracking f
        JOIN outreach_tracking o ON o.outreach_id = f.outreach_id
        WHERE f.followup_id = ? AND f.user_id = ?""",
        (followup_id, user_id),
    ).fetchone()
    if not row:
        raise LookupError("Follow-up not found")
    if row["status"] == "CANCELLED":
        raise ValueError("Cannot approve a cancelled follow-up.")

    # Generate follow-up draft if not yet created
    draft_id = row["draft_id"]
    if not draft_id and row["orig_draft_id"]:
        orig = conn.execute(
            "SELECT * FROM email_drafts WHERE draft_id = ?",
            (row["orig_draft_id"],),
        ).fetchone()
        if orig:
            profile = get_user_with_profile(conn, user_id) or {}
            gen = generate_followup_draft(
                followup_number=row["followup_number"],
                original_subject=orig["subject"] or "",
                original_body=orig["body"] or "",
                recipient_name=orig["recipient_name"],
                user_profile=profile,
            )
            draft_id = int(
                conn.execute(
                    """INSERT INTO email_drafts
                    (user_id, activity_type, job_activity_id, lead_activity_id,
                     recipient_email, recipient_name, email_type, subject, body, status, draft_stage, approved_at)
                    VALUES (?, ?, ?, ?, ?, ?, 'FOLLOWUP_EMAIL', ?, ?, 'APPROVED', 'APPROVED', CURRENT_TIMESTAMP)""",
                    (
                        user_id,
                        orig["activity_type"],
                        orig["job_activity_id"],
                        orig["lead_activity_id"],
                        orig["recipient_email"],
                        orig["recipient_name"],
                        gen["subject"],
                        gen["body"],
                    ),
                ).lastrowid
            )

    conn.execute(
        """UPDATE followup_tracking
        SET status = 'APPROVED', draft_id = COALESCE(?, draft_id)
        WHERE followup_id = ? AND user_id = ?""",
        (draft_id, followup_id, user_id),
    )
    updated = conn.execute("SELECT * FROM followup_tracking WHERE followup_id = ?", (followup_id,)).fetchone()
    return dict(updated)


def cancel_followup(conn: sqlite3.Connection, user_id: int, followup_id: int) -> dict[str, Any]:
    cur = conn.execute(
        "UPDATE followup_tracking SET status = 'CANCELLED' WHERE followup_id = ? AND user_id = ?",
        (followup_id, user_id),
    )
    if cur.rowcount == 0:
        raise LookupError("Follow-up not found")
    row = conn.execute("SELECT * FROM followup_tracking WHERE followup_id = ?", (followup_id,)).fetchone()
    return dict(row)
