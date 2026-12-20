"""User-specific search history, activity tracking, and personalized filtering."""

from __future__ import annotations

import sqlite3
from typing import Any

from modules.database_manager import (
    upsert_user_job_activity,
    upsert_user_lead_activity,
)
from modules.database_migrations import ACTIVITY_STATUSES

DEFAULT_HIDDEN_STATUSES = frozenset(
    {"SELECTED", "DRAFTED", "APPROVED", "SENT", "REPLIED", "FOLLOWUP", "DISMISSED"}
)
VISIBLE_BY_DEFAULT_STATUSES = frozenset({"VIEWED", "SAVED"})


def get_user_job_status_map(conn: sqlite3.Connection, user_id: int) -> dict[int, str]:
    rows = conn.execute(
        "SELECT job_id, status FROM user_job_activity WHERE user_id = ?",
        (user_id,),
    ).fetchall()
    return {int(r["job_id"]): str(r["status"]).upper() for r in rows}


def get_user_lead_status_map(conn: sqlite3.Connection, user_id: int) -> dict[int, str]:
    rows = conn.execute(
        "SELECT business_lead_id, status FROM user_lead_activity WHERE user_id = ?",
        (user_id,),
    ).fetchall()
    return {int(r["business_lead_id"]): str(r["status"]).upper() for r in rows}


def get_user_suppressed_job_ids(conn: sqlite3.Connection, user_id: int) -> set[int]:
    rows = conn.execute(
        """SELECT job_id FROM email_suppression
        WHERE user_id = ? AND job_id IS NOT NULL AND scope = 'JOB'""",
        (user_id,),
    ).fetchall()
    return {int(r["job_id"]) for r in rows}


def get_user_suppressed_lead_ids(conn: sqlite3.Connection, user_id: int) -> set[int]:
    rows = conn.execute(
        """SELECT business_lead_id FROM email_suppression
        WHERE user_id = ? AND business_lead_id IS NOT NULL AND scope = 'COMPANY'""",
        (user_id,),
    ).fetchall()
    return {int(r["business_lead_id"]) for r in rows}


def filter_jobs_for_user(
    conn: sqlite3.Connection,
    user_id: int,
    jobs: list[dict[str, Any]],
    *,
    include_processed: bool = False,
) -> list[dict[str, Any]]:
    """Annotate jobs with user_status and optionally hide processed/suppressed opportunities."""
    status_map = get_user_job_status_map(conn, user_id)
    suppressed_ids = get_user_suppressed_job_ids(conn, user_id)
    filtered: list[dict[str, Any]] = []
    for job in jobs:
        jid = int(job["id"])
        user_status = status_map.get(jid)
        job["user_status"] = user_status
        job["is_suppressed"] = jid in suppressed_ids
        if not include_processed and (
            user_status in DEFAULT_HIDDEN_STATUSES or jid in suppressed_ids
        ):
            continue
        filtered.append(job)
    return filtered


def filter_leads_for_user(
    conn: sqlite3.Connection,
    user_id: int,
    leads: list[dict[str, Any]],
    *,
    include_processed: bool = False,
) -> list[dict[str, Any]]:
    """Annotate leads with user_status and optionally hide processed/suppressed companies."""
    status_map = get_user_lead_status_map(conn, user_id)
    suppressed_ids = get_user_suppressed_lead_ids(conn, user_id)
    filtered: list[dict[str, Any]] = []
    for lead in leads:
        lid = int(lead["id"])
        user_status = status_map.get(lid)
        lead["user_status"] = user_status
        lead["is_suppressed"] = lid in suppressed_ids
        if not include_processed and (
            user_status in DEFAULT_HIDDEN_STATUSES or lid in suppressed_ids
        ):
            continue
        filtered.append(lead)
    return filtered


def set_job_activity(
    conn: sqlite3.Connection,
    user_id: int,
    job_id: int,
    status: str,
    search_id: int | None = None,
) -> dict[str, Any]:
    exists = conn.execute("SELECT id FROM job_requirements WHERE id = ?", (job_id,)).fetchone()
    if not exists:
        raise LookupError("Job requirement not found")
    act_id = upsert_user_job_activity(conn, user_id, job_id, status=status, search_id=search_id)
    row = conn.execute("SELECT * FROM user_job_activity WHERE activity_id = ?", (act_id,)).fetchone()
    return dict(row)


def set_lead_activity(
    conn: sqlite3.Connection,
    user_id: int,
    lead_id: int,
    status: str,
    search_id: int | None = None,
) -> dict[str, Any]:
    exists = conn.execute("SELECT id FROM business_leads WHERE id = ?", (lead_id,)).fetchone()
    if not exists:
        raise LookupError("Business lead not found")
    act_id = upsert_user_lead_activity(conn, user_id, lead_id, status=status, search_id=search_id)
    row = conn.execute("SELECT * FROM user_lead_activity WHERE activity_id = ?", (act_id,)).fetchone()
    return dict(row)


def get_user_search_history(
    conn: sqlite3.Connection,
    user_id: int,
    limit: int = 50,
) -> list[dict[str, Any]]:
    rows = conn.execute(
        """SELECT search_id, search_query, search_mode, search_filters, result_count, created_at
        FROM user_searches
        WHERE user_id = ?
        ORDER BY search_id DESC
        LIMIT ?""",
        (user_id, max(1, min(limit, 200))),
    ).fetchall()
    return [dict(r) for r in rows]


def get_user_activity_feed(
    conn: sqlite3.Connection,
    user_id: int,
    *,
    kind: str = "ALL",
    status: str = "ALL",
) -> dict[str, Any]:
    norm_kind = (kind or "ALL").strip().upper()
    norm_status = (status or "ALL").strip().upper()
    if norm_status != "ALL" and norm_status not in ACTIVITY_STATUSES:
        raise ValueError(f"Unsupported activity status: {status}")

    jobs: list[dict[str, Any]] = []
    leads: list[dict[str, Any]] = []

    if norm_kind in {"ALL", "JOB"}:
        sql = """
            SELECT a.activity_id, a.job_id, a.search_id, a.status, a.created_at, a.updated_at,
                   j.job_title, j.company_name, j.location, j.country, j.work_mode, j.confidence
            FROM user_job_activity a
            JOIN job_requirements j ON j.id = a.job_id
            WHERE a.user_id = ?
        """
        params: list[Any] = [user_id]
        if norm_status != "ALL":
            sql += " AND a.status = ?"
            params.append(norm_status)
        sql += " ORDER BY a.updated_at DESC, a.activity_id DESC"
        jobs = [dict(r) for r in conn.execute(sql, params).fetchall()]

    if norm_kind in {"ALL", "LEAD"}:
        sql = """
            SELECT a.activity_id, a.business_lead_id, a.search_id, a.status, a.created_at, a.updated_at,
                   b.business_name, b.business_category, b.business_role, b.lead_classification,
                   b.location, b.country, b.confidence
            FROM user_lead_activity a
            JOIN business_leads b ON b.id = a.business_lead_id
            WHERE a.user_id = ?
        """
        params = [user_id]
        if norm_status != "ALL":
            sql += " AND a.status = ?"
            params.append(norm_status)
        sql += " ORDER BY a.updated_at DESC, a.activity_id DESC"
        leads = [dict(r) for r in conn.execute(sql, params).fetchall()]

    summary = {
        "total": len(jobs) + len(leads),
        "selected": sum(1 for x in jobs + leads if x.get("status") == "SELECTED"),
        "drafted": sum(1 for x in jobs + leads if x.get("status") == "DRAFTED"),
        "approved": sum(1 for x in jobs + leads if x.get("status") == "APPROVED"),
        "sent": sum(1 for x in jobs + leads if x.get("status") == "SENT"),
        "replied": sum(1 for x in jobs + leads if x.get("status") == "REPLIED"),
        "completed": sum(1 for x in jobs + leads if x.get("status") in {"SENT", "REPLIED"}),
    }
    return {"jobs": jobs, "leads": leads, "summary": summary}


def get_user_dashboard_metrics(conn: sqlite3.Connection, user_id: int) -> dict[str, int]:
    total_searches = int(
        conn.execute("SELECT COUNT(*) FROM user_searches WHERE user_id = ?", (user_id,)).fetchone()[0]
    )
    selected_jobs = int(
        conn.execute(
            "SELECT COUNT(*) FROM user_job_activity WHERE user_id = ? AND status = 'SELECTED'",
            (user_id,),
        ).fetchone()[0]
    )
    selected_leads = int(
        conn.execute(
            "SELECT COUNT(*) FROM user_lead_activity WHERE user_id = ? AND status = 'SELECTED'",
            (user_id,),
        ).fetchone()[0]
    )
    drafts_pending = int(
        conn.execute(
            "SELECT COUNT(*) FROM email_drafts WHERE user_id = ? AND status = 'DRAFT'",
            (user_id,),
        ).fetchone()[0]
    )
    emails_sent = int(
        conn.execute("SELECT COUNT(*) FROM outreach_tracking WHERE user_id = ?", (user_id,)).fetchone()[0]
    )
    replies_received = int(
        conn.execute("SELECT COUNT(*) FROM email_replies WHERE user_id = ?", (user_id,)).fetchone()[0]
    )
    followups_pending = int(
        conn.execute(
            "SELECT COUNT(*) FROM followup_tracking WHERE user_id = ? AND status IN ('PENDING', 'DRAFTED')",
            (user_id,),
        ).fetchone()[0]
    )
    return {
        "total_searches": total_searches,
        "selected_opportunities": selected_jobs + selected_leads,
        "selected_jobs": selected_jobs,
        "selected_leads": selected_leads,
        "drafts_pending": drafts_pending,
        "emails_sent": emails_sent,
        "replies_received": replies_received,
        "followups_pending": followups_pending,
    }
