"""Authenticated API route returning a complete user-scoped home profile overview."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from fastapi import APIRouter, Depends

from modules.auth.auth_dependencies import get_auth_db, get_current_user
from modules.auth.profile_manager import get_user_with_profile
from modules.services.activity_service import (
    get_user_dashboard_metrics,
    get_user_search_history,
)
from modules.services.resume_service import get_user_resume

router = APIRouter(prefix="/api/home", tags=["home"])


def _parse_reply_ref(raw_ref: Any, fallback_status: str | None) -> tuple[str | None, str | None]:
    if not raw_ref:
        return None, None
    try:
        parsed = json.loads(raw_ref)
        return (
            str(parsed.get("category") or fallback_status or "REPLIED"),
            str(parsed.get("snippet") or ""),
        )
    except (TypeError, ValueError):
        return (fallback_status or "REPLIED"), str(raw_ref)


def _fetch_selected_jobs(conn: sqlite3.Connection, user_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        """SELECT a.activity_id, a.job_id, a.status, a.created_at, a.updated_at,
                  j.job_title, j.company_name, j.location, j.country, j.work_mode,
                  (SELECT ps.post_url FROM post_sources ps WHERE ps.job_id = j.id ORDER BY ps.id DESC LIMIT 1) AS post_url,
                  (SELECT ps.linkedin_author FROM post_sources ps WHERE ps.job_id = j.id ORDER BY ps.id DESC LIMIT 1) AS linkedin_author,
                  (SELECT ps.date_text FROM post_sources ps WHERE ps.job_id = j.id ORDER BY ps.id DESC LIMIT 1) AS date_text,
                  (SELECT ps.original_content FROM post_sources ps WHERE ps.job_id = j.id ORDER BY ps.id DESC LIMIT 1) AS post_excerpt
           FROM user_job_activity a
           JOIN job_requirements j ON j.id = a.job_id
           WHERE a.user_id = ?
           ORDER BY a.updated_at DESC, a.activity_id DESC""",
        (user_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def _fetch_selected_leads(conn: sqlite3.Connection, user_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        """SELECT a.activity_id, a.business_lead_id, a.status, a.created_at, a.updated_at,
                  b.business_name, b.business_category, b.business_role, b.lead_classification,
                  b.location, b.country,
                  (SELECT ps.post_url FROM post_sources ps WHERE ps.business_lead_id = b.id ORDER BY ps.id DESC LIMIT 1) AS post_url,
                  (SELECT ps.linkedin_author FROM post_sources ps WHERE ps.business_lead_id = b.id ORDER BY ps.id DESC LIMIT 1) AS linkedin_author,
                  (SELECT ps.date_text FROM post_sources ps WHERE ps.business_lead_id = b.id ORDER BY ps.id DESC LIMIT 1) AS date_text,
                  (SELECT ps.original_content FROM post_sources ps WHERE ps.business_lead_id = b.id ORDER BY ps.id DESC LIMIT 1) AS post_excerpt
           FROM user_lead_activity a
           JOIN business_leads b ON b.id = a.business_lead_id
           WHERE a.user_id = ?
           ORDER BY a.updated_at DESC, a.activity_id DESC""",
        (user_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def _fetch_drafts_and_sent(conn: sqlite3.Connection, user_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        """SELECT d.draft_id, d.activity_type, d.job_activity_id, d.lead_activity_id,
                  d.recipient_name, d.recipient_email, d.email_type, d.subject, d.body,
                  d.status AS draft_status, d.draft_stage, d.created_at, d.approved_at, d.sent_at,
                  o.outreach_id, o.delivery_status, o.reply_status, o.sent_at AS outreach_sent_at,
                  acc.email_address AS sender_email,
                  (SELECT r.reply_id FROM email_replies r
                   WHERE r.outreach_id = o.outreach_id AND r.user_id = d.user_id
                   ORDER BY r.reply_id DESC LIMIT 1) AS reply_id,
                  (SELECT r.reply_content_ref FROM email_replies r
                   WHERE r.outreach_id = o.outreach_id AND r.user_id = d.user_id
                   ORDER BY r.reply_id DESC LIMIT 1) AS latest_reply_ref,
                  (SELECT r.received_at FROM email_replies r
                   WHERE r.outreach_id = o.outreach_id AND r.user_id = d.user_id
                   ORDER BY r.reply_id DESC LIMIT 1) AS reply_received_at
           FROM email_drafts d
           LEFT JOIN outreach_tracking o ON o.draft_id = d.draft_id AND o.user_id = d.user_id
           LEFT JOIN user_email_accounts acc ON acc.account_id = o.account_id
           WHERE d.user_id = ?
           ORDER BY d.draft_id DESC""",
        (user_id,),
    ).fetchall()

    items: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        raw_ref = item.pop("latest_reply_ref", None)
        cat, snippet = _parse_reply_ref(raw_ref, item.get("reply_status"))
        item["reply_category"] = cat
        item["reply_snippet"] = snippet
        # Attach LinkedIn post link & label
        if item.get("activity_type") == "JOB" and item.get("job_activity_id"):
            meta = conn.execute(
                """SELECT j.job_title AS target_title, j.company_name AS target_org,
                          (SELECT ps.post_url FROM post_sources ps WHERE ps.job_id = j.id ORDER BY ps.id DESC LIMIT 1) AS post_url,
                          (SELECT ps.linkedin_author FROM post_sources ps WHERE ps.job_id = j.id ORDER BY ps.id DESC LIMIT 1) AS linkedin_author
                   FROM user_job_activity a
                   JOIN job_requirements j ON j.id = a.job_id
                   WHERE a.activity_id = ? AND a.user_id = ?""",
                (item["job_activity_id"], user_id),
            ).fetchone()
            if meta:
                item.update(dict(meta))
        elif item.get("activity_type") == "LEAD" and item.get("lead_activity_id"):
            meta = conn.execute(
                """SELECT b.business_name AS target_title, b.business_role AS target_org,
                          (SELECT ps.post_url FROM post_sources ps WHERE ps.business_lead_id = b.id ORDER BY ps.id DESC LIMIT 1) AS post_url,
                          (SELECT ps.linkedin_author FROM post_sources ps WHERE ps.business_lead_id = b.id ORDER BY ps.id DESC LIMIT 1) AS linkedin_author
                   FROM user_lead_activity a
                   JOIN business_leads b ON b.id = a.business_lead_id
                   WHERE a.activity_id = ? AND a.user_id = ?""",
                (item["lead_activity_id"], user_id),
            ).fetchone()
            if meta:
                item.update(dict(meta))
        items.append(item)
    return items


def _fetch_replies(conn: sqlite3.Connection, user_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        """SELECT r.reply_id, r.outreach_id, r.provider_message_id, r.reply_content_ref,
                  r.received_at, r.is_read,
                  o.recipient_email, o.reply_status,
                  d.recipient_name, d.subject
           FROM email_replies r
           JOIN outreach_tracking o ON o.outreach_id = r.outreach_id
           LEFT JOIN email_drafts d ON d.draft_id = o.draft_id
           WHERE r.user_id = ?
           ORDER BY r.reply_id DESC""",
        (user_id,),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        raw_ref = item.pop("reply_content_ref", None)
        cat, snippet = _parse_reply_ref(raw_ref, item.get("reply_status"))
        item["reply_category"] = cat
        item["reply_snippet"] = snippet
        item["is_read"] = bool(item.get("is_read"))
        out.append(item)
    return out


@router.get("")
def api_home_overview(
    current_user: dict[str, Any] = Depends(get_current_user),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    user_id = current_user["user_id"]
    profile = get_user_with_profile(conn, user_id) or {}
    resume = get_user_resume(conn, user_id)
    metrics = get_user_dashboard_metrics(conn, user_id)
    searches = get_user_search_history(conn, user_id, limit=100)
    selected_jobs = _fetch_selected_jobs(conn, user_id)
    selected_leads = _fetch_selected_leads(conn, user_id)
    drafts_and_sent = _fetch_drafts_and_sent(conn, user_id)
    replies = _fetch_replies(conn, user_id)

    accounts = [
        dict(r)
        for r in conn.execute(
            """SELECT account_id, provider, email_address, connection_status, updated_at
               FROM user_email_accounts
               WHERE user_id = ?
               ORDER BY account_id DESC""",
            (user_id,),
        ).fetchall()
    ]

    return {
        "user": profile,
        "resume": resume,
        "metrics": metrics,
        "gmail_accounts": accounts,
        "searches": searches,
        "selected_jobs": selected_jobs,
        "selected_leads": selected_leads,
        "drafts_and_sent": drafts_and_sent,
        "replies": replies,
    }
