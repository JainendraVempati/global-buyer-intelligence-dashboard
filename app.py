from __future__ import annotations

import asyncio
import json
import os
import re
import sqlite3
import threading
import traceback
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

from modules.ai_manager import (
    MODE_B2B,
    MODE_RECRUITMENT,
    normalize_employment_fields,
    normalize_search_mode,
)
from modules.auth.auth_dependencies import get_auth_db, get_current_user, require_csrf
from modules.database_manager import migrate_schema, record_user_search
from modules.filtering import COUNTRY_ALIASES, _canonical_country, parse_linkedin_age
from modules.services.activity_service import (
    filter_jobs_for_user,
    filter_leads_for_user,
    filter_posts_for_user,
    get_user_dashboard_metrics,
)
from routers.auth_routes import router as auth_router
from routers.email_routes import router as email_router
from routers.home_routes import router as home_router
from routers.resume_routes import router as resume_router
from routers.validation_routes import router as validation_router
from routers.workspace_routes import router as workspace_router

DATA = ROOT / "data"
DB = DATA / "recruitment.db"
FRONTEND = ROOT / "frontend"

app = FastAPI(title="Recruitment & B2B Intelligence API", version="2.0.0")
app.include_router(auth_router)
app.include_router(workspace_router)
app.include_router(email_router)
app.include_router(home_router)
app.include_router(resume_router)
app.include_router(validation_router)
state_lock = threading.Lock()
_migrated_dbs: set[str] = set()

pipeline_state: dict[str, Any] = {
    "running": False,
    "stage": "Idle",
    "search_mode": None,
    "message": "Ready",
    "logs": [],
    "error": None,
    "last_result": None,
}


def log(message: str, stage: str | None = None, search_mode: str | None = None):
    with state_lock:
        pipeline_state["logs"].append({
            "time": datetime.now().strftime("%H:%M:%S"),
            "message": message,
        })
        pipeline_state["logs"] = pipeline_state["logs"][-100:]
        pipeline_state["message"] = message
        if stage:
            pipeline_state["stage"] = stage
        if search_mode:
            pipeline_state["search_mode"] = search_mode


def db_conn() -> sqlite3.Connection:
    if not DB.exists():
        raise HTTPException(503, "Database not found. Run modules.database_manager first.")
    conn = sqlite3.connect(DB, check_same_thread=False, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    db_key = str(DB.resolve())
    with state_lock:
        if db_key not in _migrated_dbs:
            migrate_schema(conn)
            conn.commit()
            _migrated_dbs.add(db_key)
    return conn


def safe_json(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, (list, dict)):
        return value
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return None
        try:
            return json.loads(stripped)
        except Exception:
            return value
    return value


def as_list(value: Any) -> list[str]:
    parsed = safe_json(value)
    if parsed is None:
        return []
    if isinstance(parsed, list):
        return [str(x).strip() for x in parsed if str(x).strip()]
    if isinstance(parsed, str):
        cleaned = parsed.strip()
        if cleaned.lower() in {"none", "null", "n/a", "na", "[]", ""}:
            return []
        return [cleaned]
    return [str(parsed)]


def work_mode_label(value: str | None) -> str | None:
    if not value:
        return None
    mapping = {
        "REMOTE": "Remote",
        "HYBRID": "Hybrid",
        "ONSITE": "Onsite",
        "NOT_SPECIFIED": None,
    }
    upper = str(value).strip().upper()
    return mapping.get(upper, str(value).strip().title())


def decode_job(row: dict[str, Any]) -> dict[str, Any]:
    list_keys = [
        "related_titles",
        "required_skills",
        "employment_type",
        "employment_arrangement",
        "contract_type",
        "work_authorization",
        "job_responsibilities",
        "eligibility_requirements",
        "location",
    ]
    for key in list_keys:
        row[key] = as_list(row.get(key))

    normalize_employment_fields(row)
    row["work_mode_label"] = work_mode_label(row.get("work_mode"))
    row["age_days"] = parse_linkedin_age(row.get("date_text"))
    return row


def decode_recruiter(row: dict[str, Any]) -> dict[str, Any]:
    for key in ["recruiter_email", "recruiter_phone", "contact_method"]:
        row[key] = as_list(row.get(key))
    return row


def decode_candidate(row: dict[str, Any]) -> dict[str, Any]:
    for key in ["candidate_email", "candidate_phone", "skills", "location"]:
        row[key] = as_list(row.get(key))
    return row


QUALIFIED_LEAD_FILTER = (
    "UPPER(COALESCE(b.qualification_status, 'QUALIFIED')) NOT IN "
    "('REJECTED_INDUSTRY', 'REJECTED_LOCATION', 'REJECTED_SERVICE_PROVIDER', 'REJECTED_ROLE', 'LOW_EVIDENCE', 'IRRELEVANT')"
)


def decode_lead(row: dict[str, Any]) -> dict[str, Any]:
    for key in ["products", "target_market", "location", "contact_method", "exclusion_signals"]:
        row[key] = as_list(row.get(key))
    row["contact_email"] = as_list(row.get("primary_contact_email"))
    row["contact_phone"] = as_list(row.get("primary_contact_phone"))
    row["age_days"] = parse_linkedin_age(row.get("date_text"))
    return row


def decode_contact(row: dict[str, Any]) -> dict[str, Any]:
    for key in ["contact_email", "contact_phone", "contact_method"]:
        row[key] = as_list(row.get(key))
    return row


def rows(sql: str, params: tuple[Any, ...] | list[Any] = ()) -> list[dict[str, Any]]:
    with db_conn() as conn:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]


def count_table(conn: sqlite3.Connection, table: str) -> int:
    try:
        return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
    except sqlite3.Error:
        return 0


def _pipeline_snapshot() -> dict[str, Any]:
    with state_lock:
        snap = dict(pipeline_state)
        snap["logs"] = list(pipeline_state["logs"])
        return snap


@app.get("/api/health")
def health():
    return {
        "ok": True,
        "database_exists": DB.exists(),
        "timestamp": datetime.now().isoformat(),
    }


@app.get("/api/analytics/report")
def analytics_report(
    download: bool = Query(default=False),
    current_user: dict[str, Any] = Depends(get_current_user),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    from modules.services.analytics_service import export_analytics_report

    html_text, _ = export_analytics_report(conn, current_user["user_id"])
    headers = {}
    if download:
        headers["Content-Disposition"] = 'attachment; filename="analytics_report.html"'
    return HTMLResponse(content=html_text, headers=headers)


@app.get("/api/dashboard")
def dashboard(current_user: dict[str, Any] = Depends(get_current_user)):
    user_id = current_user["user_id"]
    with db_conn() as conn:
        user_metrics = get_user_dashboard_metrics(conn, user_id)
        tables = [
            "job_requirements",
            "recruiters",
            "job_recruiter_contacts",
            "business_leads",
            "business_contacts",
            "business_lead_contacts",
            "post_sources",
            "candidate_marketing",
            "general_recruitment_posts",
            "match_validation_results",
        ]
        counts = {t: count_table(conn, t) for t in tables}

        from modules.validation.validation_manager import get_validation_summary
        match_validation_summary = get_validation_summary(conn)

        counts["business_leads"] = int(
            conn.execute(
                f"SELECT COUNT(*) FROM business_leads b WHERE {QUALIFIED_LEAD_FILTER}"
            ).fetchone()[0]
        )

        role_rows = conn.execute(
            f"SELECT UPPER(COALESCE(b.business_role, 'UNKNOWN')) AS role, COUNT(*) AS cnt FROM business_leads b WHERE {QUALIFIED_LEAD_FILTER} GROUP BY role"
        ).fetchall()
        role_map = {r["role"]: r["cnt"] for r in role_rows}
        counts["buyers_count"] = role_map.get("BUYER", 0)
        counts["sellers_count"] = role_map.get("SELLER", 0)
        counts["both_count"] = role_map.get("BOTH", 0)
        counts["distributors_retailers_count"] = int(
            conn.execute(
                f"""
                SELECT COUNT(*) FROM business_leads b
                WHERE {QUALIFIED_LEAD_FILTER}
                  AND (UPPER(COALESCE(b.lead_classification, '')) IN ('DISTRIBUTOR', 'WHOLESALER', 'RETAILER')
                   OR LOWER(COALESCE(b.business_type, '')) LIKE '%distributor%'
                   OR LOWER(COALESCE(b.business_type, '')) LIKE '%wholesal%'
                   OR LOWER(COALESCE(b.business_type, '')) LIKE '%retail%')
                """
            ).fetchone()[0]
        )

        recent_jobs_raw = [
            dict(r)
            for r in conn.execute(
                """
                SELECT j.id, j.job_title, j.location, j.country, j.employment_type,
                       j.employment_arrangement, j.contract_type, j.work_mode,
                       j.company_name, j.confidence, j.created_at,
                       (SELECT COUNT(*) FROM job_recruiter_contacts x WHERE x.job_id=j.id) AS recruiter_count,
                       (SELECT r.recruiter_name FROM recruiters r
                        JOIN job_recruiter_contacts x ON x.recruiter_id=r.id
                        WHERE x.job_id=j.id LIMIT 1) AS primary_recruiter_name,
                       (SELECT ps.date_text FROM post_sources ps
                        WHERE ps.job_id=j.id ORDER BY ps.id DESC LIMIT 1) AS date_text,
                       (SELECT ps.post_url FROM post_sources ps
                        WHERE ps.job_id=j.id ORDER BY ps.id DESC LIMIT 1) AS post_url
                FROM job_requirements j
                ORDER BY j.id DESC
                LIMIT 6
                """
            ).fetchall()
        ]
        recent_jobs = filter_jobs_for_user(
            conn, user_id, [decode_job(r) for r in recent_jobs_raw], include_processed=False
        )

        recent_leads_raw = [
            dict(r)
            for r in conn.execute(
                """
                SELECT b.*,
                       (SELECT COUNT(*) FROM business_lead_contacts blc WHERE blc.business_lead_id=b.id) AS contact_count,
                       (SELECT c.contact_name FROM business_contacts c
                        JOIN business_lead_contacts blc ON blc.contact_id=c.id
                        WHERE blc.business_lead_id=b.id LIMIT 1) AS primary_contact_name,
                       (SELECT c.designation FROM business_contacts c
                        JOIN business_lead_contacts blc ON blc.contact_id=c.id
                        WHERE blc.business_lead_id=b.id LIMIT 1) AS primary_contact_designation,
                       (SELECT c.contact_email FROM business_contacts c
                        JOIN business_lead_contacts blc ON blc.contact_id=c.id
                        WHERE blc.business_lead_id=b.id LIMIT 1) AS primary_contact_email,
                       (SELECT c.contact_phone FROM business_contacts c
                        JOIN business_lead_contacts blc ON blc.contact_id=c.id
                        WHERE blc.business_lead_id=b.id LIMIT 1) AS primary_contact_phone,
                       (SELECT COUNT(*) FROM post_sources ps
                        WHERE ps.business_lead_id=b.id) AS source_count,
                       (SELECT ps.date_text FROM post_sources ps
                        WHERE ps.business_lead_id=b.id ORDER BY ps.id DESC LIMIT 1) AS date_text,
                       (SELECT ps.post_url FROM post_sources ps
                        WHERE ps.business_lead_id=b.id ORDER BY ps.id DESC LIMIT 1) AS post_url
                FROM business_leads b
                WHERE """ + QUALIFIED_LEAD_FILTER + """
                ORDER BY b.id DESC
                LIMIT 6
                """
            ).fetchall()
        ]
        recent_leads = filter_leads_for_user(
            conn, user_id, [decode_lead(r) for r in recent_leads_raw], include_processed=False
        )

        activity = [
            dict(r)
            for r in conn.execute(
                """
                SELECT post_category, search_mode, linkedin_author, date_text, post_url, imported_at
                FROM post_sources
                ORDER BY id DESC
                LIMIT 8
                """
            ).fetchall()
        ]

    return {
        "counts": counts,
        "user_metrics": user_metrics,
        "match_validation": match_validation_summary,
        "recent_jobs": recent_jobs,
        "recent_leads": recent_leads,
        "activity": activity,
        "pipeline": _pipeline_snapshot(),
    }


_SEARCH_STOP_WORDS = frozenset({
    "in", "for", "and", "the", "of", "to", "with", "on", "at", "by", "or", "a", "an",
    "find", "looking", "seeking", "show", "me", "all", "get", "jobs", "job", "roles", "role",
    "positions", "position", "openings", "opening", "opportunities", "opportunity",
})
_GENERIC_JOB_TOKENS = frozenset({
    "developer", "developers", "dev", "engineer", "engineers", "engineering",
    "programmer", "programmers", "architect", "architects", "consultant", "consultants",
    "specialist", "specialists", "analyst", "analysts", "manager", "managers",
    "lead", "senior", "junior", "mid", "staff", "principal", "associate",
    "full", "stack", "fullstack", "backend", "frontend", "software", "web",
})
_LOC_ALIAS_WORDS = frozenset(
    w for aliases in COUNTRY_ALIASES.values() for a in aliases for w in re.findall(r"[a-z0-9]+", a.lower())
)


def _fold_accents(text: str) -> str:
    return "".join(
        ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.combining(ch)
    )


def _parse_query_filters(q: str, location: str = "") -> tuple[str | None, list[str], list[str]]:
    """Return (requested_country, specific_terms, all_terms) from q and location."""
    q_folded = _fold_accents(q)
    loc_folded = _fold_accents(location)
    req_country = _canonical_country(loc_folded) if loc_folded.strip() else None
    if not req_country and q_folded.strip():
        req_country = _canonical_country(q_folded)

    all_terms: list[str] = []
    for tok in re.findall(r"[a-z0-9+#]{2,}", q_folded.lower()):
        if tok in _SEARCH_STOP_WORDS:
            continue
        if req_country and tok in COUNTRY_ALIASES.get(req_country, set()):
            continue
        if tok not in all_terms:
            all_terms.append(tok)

    specific_terms = [t for t in all_terms if t not in _GENERIC_JOB_TOKENS and t not in _LOC_ALIAS_WORDS]
    return req_country, specific_terms, all_terms


def _term_in_blob(term: str, blob: str) -> bool:
    candidates = [term]
    if len(term) > 3 and term.endswith("s"):
        candidates.append(term[:-1])
    for cand in candidates:
        if cand.isalnum():
            if re.search(rf"\b{re.escape(cand)}\b", blob):
                return True
        elif cand in blob:
            return True
    return False


def _job_matches_query(item: dict[str, Any], req_country: str | None, specific_terms: list[str], all_terms: list[str]) -> bool:
    if req_country:
        loc_blob = _fold_accents(" ".join([
            str(item.get("country") or ""),
            " ".join(item.get("location") or []),
        ])).strip()
        item_country = _canonical_country(loc_blob)
        if not item_country or item_country != req_country:
            return False

    search_terms = specific_terms if specific_terms else all_terms
    if not search_terms:
        return True

    blob = _fold_accents(" ".join([
        str(item.get("job_title") or ""),
        " ".join(item.get("related_titles") or []),
        " ".join(item.get("required_skills") or []),
        str(item.get("company_name") or ""),
        str(item.get("vendor_name") or ""),
        str(item.get("summary") or ""),
        " ".join(item.get("location") or []),
        str(item.get("country") or ""),
    ])).lower()

    return all(_term_in_blob(term, blob) for term in search_terms)


def _lead_matches_query(item: dict[str, Any], req_country: str | None, specific_terms: list[str], all_terms: list[str]) -> bool:
    if req_country:
        loc_blob = _fold_accents(" ".join([
            str(item.get("country") or ""),
            " ".join(item.get("location") or []),
        ])).strip()
        item_country = _canonical_country(loc_blob)
        if not item_country or item_country != req_country:
            return False

    buyer_role_words = {
        "buyer", "buyers", "importer", "importers", "retailer", "retailers",
        "wholesaler", "wholesalers", "wholesale", "distributor", "distributors",
        "purchasing", "procurement", "sourcing", "manager", "managers",
        "decision", "maker", "makers", "owner", "owners", "store", "stores",
        "lead", "leads", "b2b", "company", "companies", "business", "businesses",
        "partner", "partners", "seller", "sellers", "supplier", "suppliers",
    }
    non_role_terms = [t for t in (specific_terms or all_terms) if t not in buyer_role_words]
    if any(t in buyer_role_words for t in all_terms) and not any(t in {"seller", "sellers", "supplier", "suppliers"} for t in all_terms):
        cls_val = str(item.get("lead_classification") or "").upper()
        if cls_val in {"EXPORTER", "MANUFACTURER"}:
            return False

    if not non_role_terms:
        return True

    blob = _fold_accents(" ".join([
        str(item.get("business_name") or ""),
        str(item.get("business_category") or ""),
        str(item.get("business_type") or ""),
        " ".join(item.get("products") or []),
        " ".join(item.get("location") or []),
        str(item.get("country") or ""),
        str(item.get("summary") or ""),
        str(item.get("primary_contact_name") or ""),
        " ".join(item.get("contact_email") or []),
    ])).lower()

    return all(_term_in_blob(t, blob) for t in non_role_terms)


@app.get("/api/jobs")
def jobs(
    q: str = "",
    mode: str = "all",
    work_mode: str = "all",
    location: str = "",
    sort: str = "newest",
    limit: int = 200,
    include_processed: bool = False,
    current_user: dict[str, Any] = Depends(get_current_user),
):
    sql = """
      SELECT j.*,
             (SELECT COUNT(*) FROM job_recruiter_contacts x WHERE x.job_id=j.id) AS recruiter_count,
             (SELECT r.recruiter_name FROM recruiters r
              JOIN job_recruiter_contacts x ON x.recruiter_id=r.id
              WHERE x.job_id=j.id LIMIT 1) AS primary_recruiter_name,
             (SELECT r.recruiter_email FROM recruiters r
              JOIN job_recruiter_contacts x ON x.recruiter_id=r.id
              WHERE x.job_id=j.id LIMIT 1) AS primary_recruiter_email,
             (SELECT ps.date_text FROM post_sources ps
              WHERE ps.job_id=j.id ORDER BY ps.id DESC LIMIT 1) AS date_text,
             (SELECT ps.post_url FROM post_sources ps
              WHERE ps.job_id=j.id ORDER BY ps.id DESC LIMIT 1) AS post_url,
             (SELECT ps.linkedin_author FROM post_sources ps
              WHERE ps.job_id=j.id ORDER BY ps.id DESC LIMIT 1) AS linkedin_author
      FROM job_requirements j
      WHERE 1=1
    """
    sql += " ORDER BY j.id DESC"
    raw_items = rows(sql, [])
    items = [decode_job(r) for r in raw_items]

    req_country, specific_terms, all_terms = _parse_query_filters(q, location)
    if req_country or all_terms:
        items = [
            item for item in items
            if _job_matches_query(item, req_country, specific_terms, all_terms)
        ]
    elif location.strip():
        loc_low = location.strip().lower()
        items = [
            item for item in items
            if loc_low in (str(item.get("country") or "") + " " + " ".join(item.get("location") or [])).lower()
        ]

    # Clean email preview for cards
    for item in items:
        item["primary_recruiter_email"] = as_list(item.get("primary_recruiter_email"))

    mode_filter = mode.strip().lower()
    if mode_filter and mode_filter != "all":
        filtered = []
        for item in items:
            arr_vals = [x.lower() for x in item.get("employment_arrangement", [])]
            ct_vals = [x.lower() for x in item.get("contract_type", [])]
            if any(mode_filter in val for val in arr_vals + ct_vals):
                filtered.append(item)
        items = filtered

    wm_filter = work_mode.strip().upper()
    if wm_filter and wm_filter != "ALL":
        items = [item for item in items if (item.get("work_mode") or "").upper() == wm_filter]

    sort_key = sort.strip().lower()
    if sort_key == "oldest":
        items.sort(key=lambda x: x["id"])
    elif sort_key == "date":
        items.sort(key=lambda x: (x["age_days"] is None, x["age_days"] if x["age_days"] is not None else 10**9, -x["id"]))

    with db_conn() as conn:
        items = filter_jobs_for_user(
            conn,
            current_user["user_id"],
            items,
            include_processed=include_processed,
        )

    cap = max(1, min(limit, 500))
    return items[:cap]


@app.get("/api/jobs/{job_id}")
def job_detail(job_id: int, current_user: dict[str, Any] = Depends(get_current_user)):
    with db_conn() as conn:
        job_row = conn.execute("SELECT * FROM job_requirements WHERE id=?", (job_id,)).fetchone()
        if not job_row:
            raise HTTPException(404, "Job not found")
        job = dict(job_row)
        contacts = conn.execute(
            """
            SELECT r.* FROM recruiters r
            JOIN job_recruiter_contacts x ON x.recruiter_id=r.id
            WHERE x.job_id=?
            """,
            (job_id,),
        ).fetchall()
        sources = conn.execute(
            "SELECT * FROM post_sources WHERE job_id=? ORDER BY id DESC",
            (job_id,),
        ).fetchall()

    source_list = [dict(x) for x in sources]
    if source_list:
        job["date_text"] = source_list[0].get("date_text")
        job["post_url"] = source_list[0].get("post_url")
    decode_job(job)

    return {
        "job": job,
        "recruiters": [decode_recruiter(dict(x)) for x in contacts],
        "sources": source_list,
    }


@app.get("/api/leads")
def leads(
    q: str = "",
    role: str = "all",
    classification: str = "all",
    buyer_status: str = "all",
    tier: str = "all",
    confidence: str = "all",
    location: str = "",
    category: str = "",
    sort: str = "newest",
    limit: int = 200,
    include_processed: bool = False,
    current_user: dict[str, Any] = Depends(get_current_user),
):
    sql = f"""
      SELECT b.*,
             (SELECT COUNT(*) FROM business_lead_contacts blc WHERE blc.business_lead_id=b.id) AS contact_count,
             (SELECT COUNT(*) FROM post_sources ps WHERE ps.business_lead_id=b.id) AS source_count,
             (SELECT c.contact_name FROM business_contacts c
              JOIN business_lead_contacts blc ON blc.contact_id=c.id
              WHERE blc.business_lead_id=b.id LIMIT 1) AS primary_contact_name,
             (SELECT c.designation FROM business_contacts c
              JOIN business_lead_contacts blc ON blc.contact_id=c.id
              WHERE blc.business_lead_id=b.id LIMIT 1) AS primary_contact_designation,
             (SELECT c.contact_email FROM business_contacts c
              JOIN business_lead_contacts blc ON blc.contact_id=c.id
              WHERE blc.business_lead_id=b.id LIMIT 1) AS primary_contact_email,
             (SELECT c.contact_phone FROM business_contacts c
              JOIN business_lead_contacts blc ON blc.contact_id=c.id
              WHERE blc.business_lead_id=b.id LIMIT 1) AS primary_contact_phone,
             (SELECT ps.date_text FROM post_sources ps
              WHERE ps.business_lead_id=b.id ORDER BY ps.id DESC LIMIT 1) AS date_text,
             (SELECT ps.post_url FROM post_sources ps
              WHERE ps.business_lead_id=b.id ORDER BY ps.id DESC LIMIT 1) AS post_url,
             (SELECT ps.linkedin_author FROM post_sources ps
              WHERE ps.business_lead_id=b.id ORDER BY ps.id DESC LIMIT 1) AS linkedin_author
      FROM business_leads b
      WHERE {QUALIFIED_LEAD_FILTER}
    """
    params: list[Any] = []
    if role.strip().upper() != "ALL":
        sql += " AND UPPER(COALESCE(b.business_role, 'UNKNOWN')) = ?"
        params.append(role.strip().upper())
    cls_filter = classification.strip().upper()
    if cls_filter and cls_filter != "ALL":
        if cls_filter == "DISTRIBUTORS_RETAILERS":
            sql += (
                " AND (UPPER(COALESCE(b.lead_classification, '')) IN ('DISTRIBUTOR', 'WHOLESALER', 'RETAILER') "
                "OR LOWER(COALESCE(b.business_type, '')) LIKE '%distributor%' "
                "OR LOWER(COALESCE(b.business_type, '')) LIKE '%wholesal%' "
                "OR LOWER(COALESCE(b.business_type, '')) LIKE '%retail%')"
            )
        elif cls_filter == "BUYER":
            sql += " AND (UPPER(COALESCE(b.lead_classification, '')) IN ('BUYER', 'IMPORTER', 'BUYING_AGENT') OR UPPER(COALESCE(b.business_role, '')) = 'BUYER')"
        elif cls_filter == "SELLER":
            sql += " AND (UPPER(COALESCE(b.lead_classification, '')) IN ('SELLER', 'MANUFACTURER', 'EXPORTER') OR UPPER(COALESCE(b.business_role, '')) = 'SELLER')"
        else:
            sql += " AND UPPER(COALESCE(b.lead_classification, b.business_role, '')) = ?"
            params.append(cls_filter)
    bs_filter = buyer_status.strip().upper()
    if bs_filter and bs_filter != "ALL":
        sql += " AND UPPER(COALESCE(b.buyer_status, '')) = ?"
        params.append(bs_filter)
    tier_filter = tier.strip().upper()
    if tier_filter and tier_filter != "ALL":
        sql += " AND UPPER(COALESCE(b.lead_tier, 'PRIMARY_TARGET')) = ?"
        params.append(tier_filter)
    conf_filter = confidence.strip().upper()
    if conf_filter and conf_filter != "ALL":
        sql += " AND UPPER(COALESCE(b.confidence, '')) = ?"
        params.append(conf_filter)
    if category:
        cat_like = f"%{category}%"
        sql += " AND (b.business_category LIKE ? OR b.business_type LIKE ? OR b.products LIKE ?)"
        params += [cat_like, cat_like, cat_like]

    sql += " ORDER BY b.id DESC"
    items = [decode_lead(r) for r in rows(sql, params)]
    req_country, specific_terms, all_terms = _parse_query_filters(q, location)
    if req_country or all_terms:
        items = [
            item for item in items
            if _lead_matches_query(item, req_country, specific_terms, all_terms)
        ]
    elif location.strip():
        loc_low = location.strip().lower()
        items = [
            item for item in items
            if loc_low in (str(item.get("country") or "") + " " + " ".join(item.get("location") or [])).lower()
        ]
    with db_conn() as conn:
        items = filter_leads_for_user(
            conn,
            current_user["user_id"],
            items,
            include_processed=include_processed,
        )

    sort_key = sort.strip().lower()
    if sort_key == "oldest":
        items.sort(key=lambda x: x["id"])
    elif sort_key == "date":
        items.sort(key=lambda x: (x["age_days"] is None, x["age_days"] if x["age_days"] is not None else 10**9, -x["id"]))

    with db_conn() as conn:
        b2b_posts_collected = conn.execute(
            "SELECT COUNT(*) FROM post_sources WHERE search_mode = ?",
            (MODE_B2B,),
        ).fetchone()[0]
        if not b2b_posts_collected:
            b2b_posts_collected = conn.execute(
                "SELECT COUNT(*) FROM post_sources WHERE business_lead_id IS NOT NULL"
            ).fetchone()[0]
        total_leads = int(
            conn.execute(f"SELECT COUNT(*) FROM business_leads b WHERE {QUALIFIED_LEAD_FILTER}").fetchone()[0]
        )
        role_rows = conn.execute(
            f"SELECT UPPER(COALESCE(b.business_role, 'UNKNOWN')) AS role, COUNT(*) AS cnt FROM business_leads b WHERE {QUALIFIED_LEAD_FILTER} GROUP BY role"
        ).fetchall()
        role_map = {r["role"]: r["cnt"] for r in role_rows}
        dist_ret_count = int(
            conn.execute(
                f"""
                SELECT COUNT(*) FROM business_leads b
                WHERE {QUALIFIED_LEAD_FILTER}
                  AND (UPPER(COALESCE(b.lead_classification, '')) IN ('DISTRIBUTOR', 'WHOLESALER', 'RETAILER')
                   OR LOWER(COALESCE(b.business_type, '')) LIKE '%distributor%'
                   OR LOWER(COALESCE(b.business_type, '')) LIKE '%wholesal%'
                   OR LOWER(COALESCE(b.business_type, '')) LIKE '%retail%')
                """
            ).fetchone()[0]
        )

    cap = max(1, min(limit, 500))
    return {
        "items": items[:cap],
        "counts": {
            "posts_collected": int(b2b_posts_collected),
            "relevant_leads": int(total_leads),
            "buyers": int(role_map.get("BUYER", 0)),
            "sellers": int(role_map.get("SELLER", 0)),
            "both": int(role_map.get("BOTH", 0)),
            "distributors_retailers": dist_ret_count,
        },
    }


@app.get("/api/leads/{lead_id}")
def lead_detail(lead_id: int, current_user: dict[str, Any] = Depends(get_current_user)):
    with db_conn() as conn:
        lead_row = conn.execute("SELECT * FROM business_leads WHERE id=?", (lead_id,)).fetchone()
        if not lead_row:
            raise HTTPException(404, "Business lead not found")
        lead = dict(lead_row)
        contacts = conn.execute(
            """
            SELECT c.* FROM business_contacts c
            JOIN business_lead_contacts blc ON blc.contact_id=c.id
            WHERE blc.business_lead_id=?
            """,
            (lead_id,),
        ).fetchall()
        sources = conn.execute(
            "SELECT * FROM post_sources WHERE business_lead_id=? ORDER BY id DESC",
            (lead_id,),
        ).fetchall()

    source_list = [dict(x) for x in sources]
    if source_list:
        lead["date_text"] = source_list[0].get("date_text")
        lead["post_url"] = source_list[0].get("post_url")
    decode_lead(lead)

    return {
        "lead": lead,
        "contacts": [decode_contact(dict(x)) for x in contacts],
        "sources": source_list,
    }


@app.get("/api/contacts")
def business_contacts(q: str = "", limit: int = 300, current_user: dict[str, Any] = Depends(get_current_user)):
    sql = """
      SELECT c.*,
             (SELECT b.id FROM business_leads b
              JOIN business_lead_contacts blc ON blc.business_lead_id=b.id
              WHERE blc.contact_id=c.id LIMIT 1) AS business_lead_id,
             (SELECT b.business_role FROM business_leads b
              JOIN business_lead_contacts blc ON blc.business_lead_id=b.id
              WHERE blc.contact_id=c.id LIMIT 1) AS business_role
      FROM business_contacts c
      WHERE 1=1
    """
    params: list[Any] = []
    if q:
        like = f"%{q}%"
        sql += " AND (c.contact_name LIKE ? OR c.designation LIKE ? OR c.business_name LIKE ? OR c.contact_email LIKE ?)"
        params += [like, like, like, like]
    sql += " ORDER BY c.id DESC LIMIT ?"
    params.append(max(1, min(limit, 500)))
    return [decode_contact(r) for r in rows(sql, params)]


@app.get("/api/recruiters")
def recruiters(q: str = "", limit: int = 300, current_user: dict[str, Any] = Depends(get_current_user)):
    sql = "SELECT * FROM recruiters WHERE 1=1"
    params: list[Any] = []
    if q:
        like = f"%{q}%"
        sql += " AND (recruiter_name LIKE ? OR recruiter_email LIKE ? OR recruiter_company LIKE ?)"
        params += [like, like, like]
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(max(1, min(limit, 500)))
    return [decode_recruiter(r) for r in rows(sql, params)]


@app.get("/api/candidates")
def candidates(q: str = "", current_user: dict[str, Any] = Depends(get_current_user)):
    sql = "SELECT * FROM candidate_marketing WHERE 1=1"
    params: list[Any] = []
    if q:
        like = f"%{q}%"
        sql += " AND (candidate_name LIKE ? OR candidate_email LIKE ? OR skills LIKE ? OR location LIKE ?)"
        params += [like, like, like, like]
    sql += " ORDER BY id DESC LIMIT 300"
    return [decode_candidate(r) for r in rows(sql, params)]


@app.get("/api/posts")
def posts(category: str = "all", search_mode: str = "all", q: str = "", current_user: dict[str, Any] = Depends(get_current_user)):
    sql = "SELECT * FROM post_sources WHERE 1=1"
    params: list[Any] = []
    if category != "all":
        sql += " AND post_category=?"
        params.append(category)
    if search_mode != "all":
        norm_mode = normalize_search_mode(search_mode)
        if norm_mode:
            sql += " AND search_mode=?"
            params.append(norm_mode)
    if q:
        like = f"%{q}%"
        sql += " AND (original_content LIKE ? OR linkedin_author LIKE ? OR search_query LIKE ?)"
        params += [like, like, like]
    sql += " ORDER BY id DESC LIMIT 300"
    items = rows(sql, params)
    for item in items:
        item["source_email_addresses"] = as_list(item.get("source_email_addresses"))
    with db_conn() as conn:
        items = filter_posts_for_user(conn, current_user["user_id"], items)
    return items


@app.get("/api/pipeline/status")
def pipeline_status(current_user: dict[str, Any] = Depends(get_current_user)):
    return _pipeline_snapshot()


class SearchRequest(BaseModel):
    query: str
    run_linkedin: bool = True
    mode_hint: str | None = None


def run_pipeline(
    query: str,
    run_linkedin: bool,
    mode_hint: str | None = None,
    user_search_id: int | None = None,
):
    try:
        with state_lock:
            pipeline_state.update({
                "running": True,
                "stage": "Understanding request",
                "search_mode": normalize_search_mode(mode_hint),
                "error": None,
                "logs": [],
                "last_result": None,
            })

        log("Qwen is interpreting the request and generating dynamic search queries.", "Understanding request")
        from modules.query_engine import analyze_query
        from modules.linkedin_extractor import extract_posts
        from modules.validation.validation_manager import validate_extracted_posts
        from modules.ai_manager import analyze_all_posts
        from modules.filtering import run_filtering
        from modules.database_manager import import_records, DEFAULT_INPUT, DEFAULT_FILTERED, DEFAULT_DB

        analysis = analyze_query(query)
        if not isinstance(analysis, dict):
            raise RuntimeError(
                "Qwen could not interpret this request. Check that Ollama is running and qwen2.5:7b is available."
            )

        search_mode = (
            normalize_search_mode(analysis.get("search_mode"))
            or normalize_search_mode(mode_hint)
            or MODE_RECRUITMENT
        )
        queries = analysis.get("search_queries") or []
        log(
            f"Detected {search_mode} · generated {len(queries)} search queries.",
            "Request analyzed",
            search_mode=search_mode,
        )

        filter_summary = None
        validation_summary = None
        posts_collected = 0

        if run_linkedin:
            if not queries:
                reason = analysis.get("clarification_reason")
                raise RuntimeError(reason or "No search queries were generated.")
            log("Opening LinkedIn in a visible browser. Complete sign-in manually if prompted.", "LinkedIn collection")
            extracted = asyncio.run(extract_posts(queries))
            posts_collected = len(extracted or [])
            log(f"LinkedIn extraction finished. Extracted {posts_collected} posts.", "LinkedIn collection")

            log("Running LinkedIn Match Validator against original user query.", "Match validation")
            use_llm_validator = os.getenv("RECRUITIQ_VALIDATOR_USE_LLM", "0").strip().lower() in {"1", "true", "yes"}
            with db_conn() as val_conn:
                with val_conn:
                    val_result = validate_extracted_posts(
                        posts=extracted or [],
                        original_query=query,
                        search_mode=search_mode,
                        search_context=analysis,
                        use_llm=use_llm_validator,
                        conn=val_conn,
                        user_search_id=user_search_id,
                        save_files=True,
                    )
            validation_summary = {
                "total_posts": val_result["total_posts"],
                "valid_count": val_result["valid_count"],
                "invalid_count": val_result["invalid_count"],
                "review_count": val_result["review_count"],
                "persisted_count": val_result["persisted_count"],
            }
            log(
                f"Match Validator: {val_result['valid_count']} VALID · "
                f"{val_result['review_count']} NEEDS_REVIEW · {val_result['invalid_count']} INVALID.",
                "Match validation",
            )

            valid_posts = list(val_result["valid_posts"])
            if search_mode == MODE_B2B and len(valid_posts) < 15:
                for rev_post in val_result.get("review_posts") or []:
                    mv = rev_post.get("match_validation") or {}
                    if mv.get("industry_match") and mv.get("location_match"):
                        valid_posts.append(rev_post)
            if valid_posts:
                log(
                    f"Gemini is classifying and structuring {len(valid_posts)} validated posts in {search_mode} mode.",
                    "AI analysis",
                )
                analyze_all_posts(
                    search_mode=search_mode,
                    search_context=analysis,
                    posts_override=valid_posts,
                )

                log(f"Applying shared date filtering and {search_mode} qualification.", "Filtering")
                filter_summary = run_filtering(search_mode=search_mode, search_context=analysis)

                log("Importing filtered intelligence records into SQLite.", "Database import")
                import_source = DEFAULT_FILTERED if DEFAULT_FILTERED.exists() else DEFAULT_INPUT
                summary = import_records(import_source, DEFAULT_DB, search_mode=search_mode)
            else:
                log("No posts passed match validation; skipping Gemini analysis to save API calls.", "AI analysis")
                summary = {"message": "No posts passed match validation.", "jobs_inserted": 0, "business_leads_inserted": 0}

            if user_search_id is not None:
                imported_total = int(summary.get("jobs_inserted", 0)) + int(summary.get("business_leads_inserted", 0))
                with db_conn() as upd_conn:
                    with upd_conn:
                        upd_conn.execute(
                            "UPDATE user_searches SET result_count = ? WHERE search_id = ?",
                            (imported_total, user_search_id),
                        )
        else:
            summary = {"message": "Search analysis only; LinkedIn collection was not started."}

        result = {
            "search_mode": search_mode,
            "original_query": query,
            "posts_collected": posts_collected,
            "analysis": analysis,
            "match_validation": validation_summary,
            "filter_summary": filter_summary,
            "database_import": summary,
        }
        with state_lock:
            pipeline_state["last_result"] = result
            pipeline_state["running"] = False
            pipeline_state["stage"] = "Completed"
            pipeline_state["search_mode"] = search_mode
        log("Workflow completed.", "Completed", search_mode=search_mode)
    except Exception as exc:
        with state_lock:
            pipeline_state["running"] = False
            pipeline_state["stage"] = "Error"
            pipeline_state["error"] = str(exc)
        log(f"Workflow stopped: {exc}", "Error")
        traceback.print_exc()


@app.post("/api/search")
def start_search(
    req: SearchRequest,
    background: BackgroundTasks,
    current_user: dict[str, Any] = Depends(require_csrf),
):
    query_text = req.query.strip()
    if not query_text:
        raise HTTPException(400, "Enter a search request.")
    with state_lock:
        if pipeline_state["running"]:
            raise HTTPException(409, "A search is already running.")
    search_mode = normalize_search_mode(req.mode_hint) or MODE_RECRUITMENT
    with db_conn() as conn:
        with conn:
            search_id = record_user_search(
                conn,
                user_id=current_user["user_id"],
                search_query=query_text,
                search_mode=search_mode,
                search_filters={"run_linkedin": req.run_linkedin, "mode_hint": req.mode_hint},
                result_count=0,
            )
    background.add_task(run_pipeline, query_text, req.run_linkedin, req.mode_hint, search_id)
    return {"accepted": True, "search_id": search_id, "message": "Search workflow started."}


app.mount("/assets", StaticFiles(directory=FRONTEND), name="assets")


@app.get("/")
def index():
    return FileResponse(FRONTEND / "index.html")


@app.get("/login")
def login_page():
    return FileResponse(FRONTEND / "login.html")


@app.get("/register")
def register_page():
    return FileResponse(FRONTEND / "register.html")


@app.get("/resume")
def resume_page():
    return FileResponse(FRONTEND / "resume.html")


@app.get("/home")
def home_page():
    return FileResponse(FRONTEND / "home.html")
