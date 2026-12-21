"""Import mode-aware analyzed/filtered LinkedIn records into a structured SQLite database.

Run from the project root:
    python -m modules.database_manager

Or specify paths:
    python -m modules.database_manager --input data/filtered_posts.json --db data/recruitment.db

Preserves all existing records using idempotent SQLite migrations and prevents
the same source post from being imported twice via source_key.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import re
import sqlite3
from urllib.parse import urlparse, urlunparse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from modules.ai_manager import (
    MODE_B2B,
    MODE_RECRUITMENT,
    normalize_b2b_record,
    normalize_employment_fields,
    normalize_search_mode,
)
from modules.database_migrations import ACTIVITY_STATUSES, apply_migrations
from modules.db_connection import open_connection

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_INPUT = PROJECT_ROOT / "data" / "analyzed_posts.json"
DEFAULT_FILTERED = PROJECT_ROOT / "data" / "filtered_posts.json"
DEFAULT_DB = PROJECT_ROOT / "data" / "recruitment.db"

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
logger = logging.getLogger(__name__)


def clean_text(value: Any) -> str | None:
    """Return a clean string, converting empty/placeholder values to None."""
    if value is None:
        return None
    if isinstance(value, (dict, list)):
        if not value:
            return None
        return json.dumps(value, ensure_ascii=False)
    text = str(value).strip()
    if not text or text.lower() in {
        "none", "null", "n/a", "na", "not specified", "not_specified",
        "unknown", "not available", "not_available", "[]", "{}",
    }:
        return None
    return text


def json_text(value: Any) -> str | None:
    if value is None or value == "" or value == [] or value == {}:
        return None
    try:
        return json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return json.dumps(str(value), ensure_ascii=False)


def normalize_email(value: Any) -> str | None:
    if isinstance(value, list):
        emails = [str(v).strip().lower() for v in value if clean_text(v)]
        return json.dumps(emails, ensure_ascii=False) if emails else None
    cleaned = clean_text(value)
    return cleaned.lower() if cleaned else None


def extract_email_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith("["):
            try:
                parsed = json.loads(stripped)
                if isinstance(parsed, list):
                    value = parsed
            except json.JSONDecodeError:
                pass
    items = value if isinstance(value, list) else [value]
    result = []
    for item in items:
        s = clean_text(item)
        if s and s.lower() not in result:
            result.append(s.lower())
    return result


def normalize_url(value: Any) -> str | None:
    value = clean_text(value)
    if not value:
        return None
    parsed = urlparse(value)
    if parsed.scheme and parsed.netloc:
        cleaned = parsed._replace(query="", fragment="")
        return urlunparse(cleaned).rstrip("/")
    return value.rstrip("/")


def make_source_key(post: dict[str, Any]) -> str:
    """Stable identity for one source post; does not use post_number."""
    post_url = normalize_url(post.get("post_url"))
    if post_url:
        return "url:" + post_url

    activity_urn = clean_text(post.get("activity_urn"))
    if activity_urn:
        return "urn:" + activity_urn

    content = clean_text(post.get("original_content") or post.get("content")) or ""
    author = clean_text(post.get("linkedin_author") or post.get("author")) or ""
    date_text = clean_text(post.get("date_text") or post.get("date")) or ""
    normalized = re.sub(r"\s+", " ", f"{author}|{date_text}|{content}").strip().lower()
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
    return "sha256:" + digest


def make_recruiter_key(post: dict[str, Any]) -> str | None:
    emails = extract_email_list(post.get("recruiter_email"))
    if emails:
        # Preserve legacy recruiter_key format ('email:["a@b.com"]') to avoid duplicates with existing rows
        return "email:" + json.dumps(emails, ensure_ascii=False)
    profile = normalize_url(post.get("recruiter_profile"))
    if profile:
        return "profile:" + profile
    name = clean_text(post.get("recruiter_name"))
    company = clean_text(post.get("recruiter_company")) or clean_text(post.get("company_name"))
    if name:
        raw = f"{name.lower()}|{(company or '').lower()}"
        return "name_company:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return None


def make_business_contact_key(post: dict[str, Any]) -> str | None:
    emails = extract_email_list(post.get("contact_email"))
    if emails:
        return "email:" + "|".join(sorted(emails))
    profile = normalize_url(post.get("contact_linkedin_profile"))
    if profile:
        return "profile:" + profile.lower()
    phones = post.get("contact_phone") or []
    if isinstance(phones, list) and phones:
        first_phone = clean_text(phones[0])
        if first_phone:
            return "phone:" + re.sub(r"\s+", "", first_phone)
    elif isinstance(phones, str) and clean_text(phones):
        return "phone:" + re.sub(r"\s+", "", str(phones).strip())
    name = clean_text(post.get("contact_person"))
    company = clean_text(post.get("business_name"))
    if name:
        raw = f"{name.lower()}|{(company or '').lower()}"
        return "name_company:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return None


def _normalize_company_name(value: Any) -> str:
    text = clean_text(value)
    if not text:
        return ""
    low = re.sub(
        r"\b(inc|incorporated|llc|ltd|limited|corp|corporation|co|company|pvt|private|gmbh|llp|lp|plc)\b",
        "",
        text.lower(),
    )
    return re.sub(r"[^a-z0-9]+", "", low)


def make_business_key(post: dict[str, Any]) -> str | None:
    """Stable identity for one business entity across multiple LinkedIn posts."""
    site = clean_text(post.get("website"))
    if site:
        norm_site = re.sub(r"^https?://(www\.)?", "", site.lower()).split("/")[0].strip()
        if norm_site:
            return "site:" + norm_site

    comp_li = normalize_url(post.get("company_linkedin_url"))
    if comp_li:
        return "li:" + comp_li.lower()

    alnum = _normalize_company_name(post.get("business_name"))
    if len(alnum) >= 3:
        return "name:" + alnum

    return None


def _table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
    return {row[1] for row in rows}


def migrate_schema(conn: sqlite3.Connection) -> None:
    """Apply safe, non-destructive, versioned SQLite migrations."""
    apply_migrations(conn)


def create_tables(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS job_requirements (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_key TEXT NOT NULL UNIQUE,
            job_title TEXT,
            related_titles TEXT,
            required_skills TEXT,
            experience TEXT,
            location TEXT,
            country TEXT,
            employment_type TEXT,
            employment_arrangement TEXT,
            contract_type TEXT,
            work_mode TEXT,
            work_authorization TEXT,
            contract_duration TEXT,
            rate_or_salary TEXT,
            job_responsibilities TEXT,
            eligibility_requirements TEXT,
            company_name TEXT,
            client_name TEXT,
            vendor_name TEXT,
            duplicate_status TEXT,
            duplicate_group TEXT,
            confidence TEXT,
            summary TEXT,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS recruiters (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            recruiter_key TEXT NOT NULL UNIQUE,
            recruiter_name TEXT,
            recruiter_company TEXT,
            recruiter_email TEXT,
            recruiter_phone TEXT,
            recruiter_profile TEXT,
            contact_method TEXT,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS job_recruiter_contacts (
            job_id INTEGER NOT NULL,
            recruiter_id INTEGER NOT NULL,
            PRIMARY KEY (job_id, recruiter_id),
            FOREIGN KEY (job_id) REFERENCES job_requirements(id) ON DELETE CASCADE,
            FOREIGN KEY (recruiter_id) REFERENCES recruiters(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS post_sources (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_key TEXT NOT NULL UNIQUE,
            job_id INTEGER,
            business_lead_id INTEGER,
            search_mode TEXT,
            post_category TEXT,
            is_job_requirement INTEGER,
            linkedin_author TEXT,
            linkedin_profile_url TEXT,
            linkedin_group_name TEXT,
            source_email_addresses TEXT,
            post_url TEXT,
            activity_urn TEXT,
            date_text TEXT,
            date_filter_reason TEXT,
            original_content TEXT,
            search_query TEXT,
            source TEXT,
            extracted_at TEXT,
            imported_at TEXT NOT NULL,
            FOREIGN KEY (job_id) REFERENCES job_requirements(id) ON DELETE SET NULL
        );

        CREATE TABLE IF NOT EXISTS candidate_marketing (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_key TEXT NOT NULL UNIQUE,
            candidate_name TEXT,
            candidate_email TEXT,
            candidate_phone TEXT,
            candidate_profile TEXT,
            skills TEXT,
            experience TEXT,
            location TEXT,
            summary TEXT,
            original_content TEXT,
            post_url TEXT,
            activity_urn TEXT,
            date_text TEXT,
            source TEXT,
            imported_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS general_recruitment_posts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_key TEXT NOT NULL UNIQUE,
            summary TEXT,
            original_content TEXT,
            post_url TEXT,
            activity_urn TEXT,
            date_text TEXT,
            source TEXT,
            imported_at TEXT NOT NULL
        );
        """
    )
    migrate_schema(conn)
    conn.commit()


def connect_database(db_path: Path) -> sqlite3.Connection:
    conn = open_connection(db_path)
    create_tables(conn)
    return conn


def insert_recruiter(conn: sqlite3.Connection, post: dict[str, Any]) -> int | None:
    recruiter_key = make_recruiter_key(post)
    if not recruiter_key:
        return None

    values = (
        recruiter_key,
        clean_text(post.get("recruiter_name")),
        clean_text(post.get("recruiter_company")) or clean_text(post.get("company_name")),
        normalize_email(post.get("recruiter_email")),
        json_text(post.get("recruiter_phone")),
        normalize_url(post.get("recruiter_profile")),
        json_text(post.get("contact_method")),
        datetime.now(timezone.utc).isoformat(),
    )
    conn.execute(
        """INSERT OR IGNORE INTO recruiters
        (recruiter_key, recruiter_name, recruiter_company, recruiter_email,
         recruiter_phone, recruiter_profile, contact_method, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        values,
    )
    row = conn.execute("SELECT id FROM recruiters WHERE recruiter_key = ?", (recruiter_key,)).fetchone()
    return int(row["id"]) if row else None


def insert_job(conn: sqlite3.Connection, post: dict[str, Any], source_key: str) -> int:
    normalized = normalize_employment_fields(dict(post))
    arrangements = normalized.get("employment_arrangement") or []
    contracts = normalized.get("contract_type") or []
    now = datetime.now(timezone.utc).isoformat()

    values = (
        source_key,
        clean_text(normalized.get("job_title")),
        json_text(normalized.get("related_titles")),
        json_text(normalized.get("required_skills")),
        clean_text(normalized.get("experience")),
        json_text(normalized.get("location")) if isinstance(normalized.get("location"), list) else clean_text(normalized.get("location")),
        clean_text(normalized.get("country")),
        json_text(arrangements),
        json_text(arrangements),
        json_text(contracts),
        clean_text(normalized.get("work_mode")),
        json_text(normalized.get("work_authorization")),
        clean_text(normalized.get("contract_duration")),
        clean_text(normalized.get("rate_or_salary")),
        json_text(normalized.get("job_responsibilities")),
        json_text(normalized.get("eligibility_requirements")),
        clean_text(normalized.get("company_name")),
        clean_text(normalized.get("client_name")),
        clean_text(normalized.get("vendor_name")),
        clean_text(normalized.get("duplicate_status")),
        clean_text(normalized.get("duplicate_group")),
        clean_text(normalized.get("confidence")),
        clean_text(normalized.get("summary")),
        now,
    )
    conn.execute(
        """INSERT OR IGNORE INTO job_requirements
        (source_key, job_title, related_titles, required_skills, experience,
         location, country, employment_type, employment_arrangement, contract_type, work_mode,
         work_authorization, contract_duration, rate_or_salary,
         job_responsibilities, eligibility_requirements, company_name,
         client_name, vendor_name, duplicate_status, duplicate_group, confidence, summary, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        values,
    )
    row = conn.execute("SELECT id FROM job_requirements WHERE source_key = ?", (source_key,)).fetchone()
    if not row:
        raise RuntimeError("Could not retrieve inserted job requirement")
    return int(row["id"])


def _merge_json_lists(existing_raw: Any, new_items: list[str] | None) -> str | None:
    merged: list[str] = []
    seen: set[str] = set()
    for source in (extract_email_list(existing_raw) if isinstance(existing_raw, str) and existing_raw.strip().startswith("[") else [], new_items or []):
        for item in source:
            s = clean_text(item)
            if s and s.lower() not in seen:
                seen.add(s.lower())
                merged.append(s)
    if existing_raw and not (isinstance(existing_raw, str) and existing_raw.strip().startswith("[")):
        s = clean_text(existing_raw)
        if s and s.lower() not in seen:
            merged.insert(0, s)
    return json_text(merged)


def _find_existing_business_lead(conn: sqlite3.Connection, normalized: dict[str, Any], business_key: str | None) -> sqlite3.Row | None:
    if business_key:
        row = conn.execute("SELECT * FROM business_leads WHERE business_key = ?", (business_key,)).fetchone()
        if row:
            return row

    norm_name = _normalize_company_name(normalized.get("business_name"))
    if len(norm_name) >= 3:
        candidates = conn.execute("SELECT * FROM business_leads WHERE business_name IS NOT NULL").fetchall()
        for cand in candidates:
            if _normalize_company_name(cand["business_name"]) == norm_name:
                return cand
    return None


def _merge_business_lead_row(conn: sqlite3.Connection, existing: sqlite3.Row, normalized: dict[str, Any], raw_post: dict[str, Any]) -> None:
    conf_rank = {"LOW": 0, "MEDIUM": 1, "HIGH": 2}
    buyer_rank = {"NOT_BUYER": 0, "POTENTIAL_BUYER": 1, "CONFIRMED_BUYER": 2}

    existing_conf = str(existing["confidence"] or "LOW").upper()
    new_conf = str(normalized.get("confidence") or "LOW").upper()
    best_conf = new_conf if conf_rank.get(new_conf, 0) > conf_rank.get(existing_conf, 0) else existing_conf

    existing_bstatus = str(existing["buyer_status"] or "NOT_BUYER").upper()
    new_bstatus = str(normalized.get("buyer_status") or "NOT_BUYER").upper()
    best_bstatus = new_bstatus if buyer_rank.get(new_bstatus, 0) > buyer_rank.get(existing_bstatus, 0) else existing_bstatus

    new_count = int(existing["merged_post_count"] or 1) + 1
    conn.execute(
        """UPDATE business_leads SET
            website = COALESCE(website, ?),
            company_linkedin_url = COALESCE(company_linkedin_url, ?),
            country = COALESCE(country, ?),
            products = COALESCE(?, products),
            target_market = COALESCE(?, target_market),
            location = COALESCE(?, location),
            purchasing_intent = COALESCE(purchasing_intent, ?),
            evidence_quote = COALESCE(evidence_quote, ?),
            buyer_or_seller_reason = COALESCE(buyer_or_seller_reason, ?),
            qualification_reason = COALESCE(qualification_reason, ?),
            buyer_status = ?,
            confidence = ?,
            merged_post_count = ?
        WHERE id = ?""",
        (
            clean_text(normalized.get("website")),
            normalize_url(normalized.get("company_linkedin_url")),
            clean_text(normalized.get("country")),
            _merge_json_lists(existing["products"], normalized.get("products")),
            _merge_json_lists(existing["target_market"], normalized.get("target_market")),
            _merge_json_lists(existing["location"], normalized.get("location")),
            clean_text(normalized.get("purchasing_intent")),
            clean_text(normalized.get("evidence_quote")),
            clean_text(normalized.get("buyer_or_seller_reason")),
            clean_text(raw_post.get("qualification_reason")),
            best_bstatus,
            best_conf,
            new_count,
            existing["id"],
        ),
    )


def insert_business_lead(conn: sqlite3.Connection, post: dict[str, Any], source_key: str) -> tuple[int, bool]:
    normalized = normalize_b2b_record(dict(post))
    business_key = make_business_key(normalized)

    existing = _find_existing_business_lead(conn, normalized, business_key)
    if existing:
        _merge_business_lead_row(conn, existing, normalized, post)
        return int(existing["id"]), False

    now = datetime.now(timezone.utc).isoformat()
    values = (
        source_key,
        business_key,
        clean_text(normalized.get("business_name")),
        clean_text(normalized.get("business_category")),
        clean_text(normalized.get("business_type")),
        clean_text(normalized.get("lead_classification")),
        clean_text(normalized.get("business_role")) or "UNKNOWN",
        clean_text(normalized.get("buyer_status")) or "NOT_BUYER",
        clean_text(normalized.get("lead_tier")) or "PRIMARY_TARGET",
        clean_text(normalized.get("industry_match")),
        clean_text(normalized.get("location_match")),
        clean_text(normalized.get("role_match")),
        clean_text(normalized.get("industry_confidence")),
        clean_text(normalized.get("classification_confidence")),
        clean_text(normalized.get("purchasing_intent")),
        clean_text(normalized.get("evidence_quote")),
        clean_text(post.get("qualification_status")) or "QUALIFIED",
        clean_text(post.get("qualification_reason")),
        clean_text(normalized.get("evidence_notes")),
        clean_text(normalized.get("buyer_or_seller_reason")),
        json_text(normalized.get("products")),
        json_text(normalized.get("target_market")),
        json_text(normalized.get("location")),
        clean_text(normalized.get("country")),
        clean_text(normalized.get("website")),
        normalize_url(normalized.get("company_linkedin_url")),
        json_text(normalized.get("contact_method")),
        json_text(normalized.get("exclusion_signals")),
        clean_text(normalized.get("duplicate_status")),
        clean_text(normalized.get("duplicate_group")),
        clean_text(normalized.get("confidence")),
        clean_text(normalized.get("summary")),
        1,
        now,
    )
    cursor = conn.execute(
        """INSERT OR IGNORE INTO business_leads
        (source_key, business_key, business_name, business_category, business_type,
         lead_classification, business_role, buyer_status, lead_tier,
         industry_match, location_match, role_match,
         industry_confidence, classification_confidence, purchasing_intent, evidence_quote,
         qualification_status, qualification_reason, evidence_notes,
         buyer_or_seller_reason, products, target_market, location, country, website,
         company_linkedin_url, contact_method, exclusion_signals, duplicate_status,
         duplicate_group, confidence, summary, merged_post_count, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        values,
    )
    row = conn.execute("SELECT id FROM business_leads WHERE source_key = ?", (source_key,)).fetchone()
    if not row:
        raise RuntimeError("Could not retrieve inserted business lead")
    return int(row["id"]), cursor.rowcount > 0


def _find_existing_business_contact(conn: sqlite3.Connection, post: dict[str, Any], contact_key: str) -> sqlite3.Row | None:
    row = conn.execute("SELECT * FROM business_contacts WHERE contact_key = ?", (contact_key,)).fetchone()
    if row:
        return row

    emails = set(extract_email_list(post.get("contact_email")))
    profile = (normalize_url(post.get("contact_linkedin_profile")) or "").lower()
    name = (clean_text(post.get("contact_person")) or "").lower()
    norm_biz = _normalize_company_name(post.get("business_name"))

    candidates = conn.execute("SELECT * FROM business_contacts").fetchall()
    for cand in candidates:
        cand_emails = set(extract_email_list(cand["contact_email"]))
        if emails and (emails & cand_emails):
            return cand
        cand_profile = (normalize_url(cand["contact_linkedin_profile"]) or "").lower()
        if profile and cand_profile and profile == cand_profile:
            return cand
        cand_name = (clean_text(cand["contact_name"]) or "").lower()
        cand_biz = _normalize_company_name(cand["business_name"])
        if name and cand_name and name == cand_name:
            if not norm_biz or not cand_biz or norm_biz == cand_biz:
                return cand
    return None


def insert_business_contact(conn: sqlite3.Connection, post: dict[str, Any]) -> int | None:
    contact_key = make_business_contact_key(post)
    if not contact_key:
        return None

    existing = _find_existing_business_contact(conn, post, contact_key)
    if existing:
        conn.execute(
            """UPDATE business_contacts SET
                contact_name = COALESCE(contact_name, ?),
                designation = COALESCE(designation, ?),
                business_name = COALESCE(business_name, ?),
                contact_email = COALESCE(contact_email, ?),
                contact_phone = COALESCE(contact_phone, ?),
                contact_linkedin_profile = COALESCE(contact_linkedin_profile, ?),
                contact_method = COALESCE(contact_method, ?)
            WHERE id = ?""",
            (
                clean_text(post.get("contact_person")),
                clean_text(post.get("contact_designation")),
                clean_text(post.get("business_name")),
                normalize_email(post.get("contact_email")),
                json_text(post.get("contact_phone")),
                normalize_url(post.get("contact_linkedin_profile")),
                json_text(post.get("contact_method")),
                existing["id"],
            ),
        )
        return int(existing["id"])

    values = (
        contact_key,
        clean_text(post.get("contact_person")),
        clean_text(post.get("contact_designation")),
        clean_text(post.get("business_name")),
        normalize_email(post.get("contact_email")),
        json_text(post.get("contact_phone")),
        normalize_url(post.get("contact_linkedin_profile")),
        json_text(post.get("contact_method")),
        datetime.now(timezone.utc).isoformat(),
    )
    conn.execute(
        """INSERT OR IGNORE INTO business_contacts
        (contact_key, contact_name, designation, business_name, contact_email,
         contact_phone, contact_linkedin_profile, contact_method, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        values,
    )
    row = conn.execute("SELECT id FROM business_contacts WHERE contact_key = ?", (contact_key,)).fetchone()
    return int(row["id"]) if row else None


def insert_source(
    conn: sqlite3.Connection,
    post: dict[str, Any],
    source_key: str,
    job_id: int | None = None,
    business_lead_id: int | None = None,
    search_mode: str | None = None,
) -> bool:
    values = (
        source_key,
        job_id,
        business_lead_id,
        clean_text(search_mode or post.get("search_mode")),
        clean_text(post.get("post_category")),
        1 if post.get("is_job_requirement") is True else 0 if post.get("is_job_requirement") is False else None,
        clean_text(post.get("linkedin_author")),
        normalize_url(post.get("linkedin_profile_url")),
        clean_text(post.get("linkedin_group_name")),
        json_text(post.get("source_email_addresses")),
        normalize_url(post.get("post_url")),
        clean_text(post.get("activity_urn")),
        clean_text(post.get("date_text")),
        clean_text(post.get("date_filter_reason")),
        clean_text(post.get("original_content")),
        clean_text(post.get("search_query")),
        clean_text(post.get("source")) or "LinkedIn",
        clean_text(post.get("extracted_at")),
        datetime.now(timezone.utc).isoformat(),
    )
    cursor = conn.execute(
        """INSERT OR IGNORE INTO post_sources
        (source_key, job_id, business_lead_id, search_mode, post_category,
         is_job_requirement, linkedin_author, linkedin_profile_url,
         linkedin_group_name, source_email_addresses, post_url, activity_urn,
         date_text, date_filter_reason, original_content, search_query,
         source, extracted_at, imported_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        values,
    )
    return cursor.rowcount > 0


def insert_candidate_marketing(conn: sqlite3.Connection, post: dict[str, Any], source_key: str) -> bool:
    candidate_name = (
        clean_text(post.get("candidate_name"))
        or clean_text(post.get("recruiter_name"))
        or clean_text(post.get("linkedin_author"))
    )
    candidate_email = normalize_email(post.get("candidate_email")) or normalize_email(post.get("recruiter_email"))
    candidate_phone = json_text(post.get("candidate_phone")) or json_text(post.get("recruiter_phone"))
    candidate_profile = normalize_url(post.get("candidate_profile")) or normalize_url(post.get("linkedin_profile_url"))
    values = (
        source_key,
        candidate_name,
        candidate_email,
        candidate_phone,
        candidate_profile,
        json_text(post.get("required_skills")),
        clean_text(post.get("experience")),
        json_text(post.get("location")) if isinstance(post.get("location"), list) else clean_text(post.get("location")),
        clean_text(post.get("summary")),
        clean_text(post.get("original_content")),
        normalize_url(post.get("post_url")),
        clean_text(post.get("activity_urn")),
        clean_text(post.get("date_text")),
        clean_text(post.get("source")) or "LinkedIn",
        datetime.now(timezone.utc).isoformat(),
    )
    cursor = conn.execute(
        """INSERT OR IGNORE INTO candidate_marketing
        (source_key, candidate_name, candidate_email, candidate_phone,
         candidate_profile, skills, experience, location, summary,
         original_content, post_url, activity_urn, date_text, source, imported_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        values,
    )
    return cursor.rowcount > 0


def insert_general_post(conn: sqlite3.Connection, post: dict[str, Any], source_key: str) -> bool:
    values = (
        source_key,
        clean_text(post.get("summary")),
        clean_text(post.get("original_content")),
        normalize_url(post.get("post_url")),
        clean_text(post.get("activity_urn")),
        clean_text(post.get("date_text")),
        clean_text(post.get("source")) or "LinkedIn",
        datetime.now(timezone.utc).isoformat(),
    )
    cursor = conn.execute(
        """INSERT OR IGNORE INTO general_recruitment_posts
        (source_key, summary, original_content, post_url, activity_urn,
         date_text, source, imported_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        values,
    )
    return cursor.rowcount > 0


def _detect_record_mode(post: dict[str, Any], default_mode: str | None) -> str:
    explicit = normalize_search_mode(post.get("search_mode"))
    if explicit:
        return explicit

    category = (clean_text(post.get("post_category")) or "").upper()
    if category in {"BUSINESS_LEAD", "BUYER_SIGNAL", "SELLER_SIGNAL", "B2B_PARTNERSHIP", "GENERAL_B2B"} or post.get("is_business_lead") is True:
        return MODE_B2B
    if category in {"JOB_REQUIREMENT", "CANDIDATE_MARKETING", "BENCH_MARKETING", "GENERAL_RECRUITMENT"} or post.get("is_job_requirement") is True:
        return MODE_RECRUITMENT
    return default_mode or MODE_RECRUITMENT


def import_records(input_path: Path, db_path: Path, search_mode: str | None = None) -> dict[str, int]:
    if not input_path.exists():
        raise FileNotFoundError(f"Input JSON file not found: {input_path}")

    with input_path.open("r", encoding="utf-8") as file:
        records = json.load(file)
    if isinstance(records, dict):
        records = records.get("records", records.get("posts", records.get("analyzed_posts", [])))
    if not isinstance(records, list):
        raise ValueError("Expected input JSON to contain a list of records")

    default_mode = normalize_search_mode(search_mode)

    counts = {
        "input_records": len(records),
        "jobs_inserted": 0,
        "recruiters_created_or_reused": 0,
        "business_leads_inserted": 0,
        "duplicate_businesses_merged": 0,
        "business_contacts_created_or_reused": 0,
        "candidate_posts_inserted": 0,
        "general_posts_inserted": 0,
        "source_posts_inserted": 0,
        "duplicate_source_posts_skipped": 0,
        "irrelevant_posts_logged": 0,
        "unknown_categories": 0,
    }

    conn = connect_database(db_path)
    try:
        with conn:
            for index, post in enumerate(records, start=1):
                if not isinstance(post, dict):
                    logger.warning("Skipping record %s: expected an object", index)
                    continue

                category = (clean_text(post.get("post_category")) or "").upper()
                record_mode = _detect_record_mode(post, default_mode)
                source_key = make_source_key(post)

                exists = conn.execute(
                    "SELECT 1 FROM post_sources WHERE source_key = ?", (source_key,)
                ).fetchone()
                if exists:
                    counts["duplicate_source_posts_skipped"] += 1
                    continue

                job_id: int | None = None
                business_lead_id: int | None = None

                qual_status = (clean_text(post.get("qualification_status")) or "").upper()
                is_disqualified_b2b = qual_status in {
                    "REJECTED_INDUSTRY",
                    "REJECTED_LOCATION",
                    "REJECTED_SERVICE_PROVIDER",
                    "REJECTED_ROLE",
                    "LOW_EVIDENCE",
                    "IRRELEVANT",
                }

                if (
                    record_mode == MODE_B2B
                    and not is_disqualified_b2b
                    and (
                        category in {"BUSINESS_LEAD", "BUYER_SIGNAL", "SELLER_SIGNAL", "B2B_PARTNERSHIP"}
                        or post.get("is_business_lead") is True
                    )
                ):
                    business_lead_id, inserted_new = insert_business_lead(conn, post, source_key)
                    if inserted_new:
                        counts["business_leads_inserted"] += 1
                    else:
                        counts["duplicate_businesses_merged"] += 1
                    contact_id = insert_business_contact(conn, post)
                    if contact_id is not None:
                        conn.execute(
                            "INSERT OR IGNORE INTO business_lead_contacts (business_lead_id, contact_id) VALUES (?, ?)",
                            (business_lead_id, contact_id),
                        )
                        counts["business_contacts_created_or_reused"] += 1

                elif category == "JOB_REQUIREMENT" or post.get("is_job_requirement") is True:
                    job_id = insert_job(conn, post, source_key)
                    counts["jobs_inserted"] += 1
                    recruiter_id = insert_recruiter(conn, post)
                    if recruiter_id is not None:
                        conn.execute(
                            "INSERT OR IGNORE INTO job_recruiter_contacts (job_id, recruiter_id) VALUES (?, ?)",
                            (job_id, recruiter_id),
                        )
                        counts["recruiters_created_or_reused"] += 1

                elif category in {"CANDIDATE_MARKETING", "BENCH_MARKETING"}:
                    if insert_candidate_marketing(conn, post, source_key):
                        counts["candidate_posts_inserted"] += 1

                elif category in {"GENERAL_RECRUITMENT", "GENERAL_B2B"}:
                    if insert_general_post(conn, post, source_key):
                        counts["general_posts_inserted"] += 1

                elif category == "IRRELEVANT":
                    counts["irrelevant_posts_logged"] += 1

                else:
                    counts["unknown_categories"] += 1
                    logger.warning("Record %s has unrecognized category %r; preserving source only", index, category or None)

                if insert_source(
                    conn,
                    post,
                    source_key,
                    job_id=job_id,
                    business_lead_id=business_lead_id,
                    search_mode=record_mode,
                ):
                    counts["source_posts_inserted"] += 1

    finally:
        conn.close()

    return counts


def _validate_activity_status(status: str) -> str:
    normalized = (status or "").strip().upper()
    if normalized not in ACTIVITY_STATUSES:
        raise ValueError(f"Unsupported activity status: {status!r}")
    return normalized


def create_user(
    conn: sqlite3.Connection,
    full_name: str,
    email: str,
    password_hash: str,
    role: str = "USER",
    is_active: int = 1,
) -> int:
    """Insert a user account and return its user_id."""
    normalized_email = email.strip().lower()
    if not normalized_email:
        raise ValueError("Email is required")
    if not password_hash:
        raise ValueError("password_hash is required")
    cur = conn.execute(
        """INSERT INTO users (full_name, email, password_hash, role, is_active)
        VALUES (?, ?, ?, ?, ?)""",
        (full_name.strip(), normalized_email, password_hash, role.strip().upper(), int(is_active)),
    )
    return int(cur.lastrowid)


def upsert_user_profile(
    conn: sqlite3.Connection,
    user_id: int,
    phone: str | None = None,
    company_name: str | None = None,
    designation: str | None = None,
    location: str | None = None,
) -> int:
    """Create or update a user's profile and return its profile_id."""
    conn.execute(
        """INSERT INTO user_profiles (user_id, phone, company_name, designation, location)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(user_id) DO UPDATE SET
            phone = COALESCE(excluded.phone, user_profiles.phone),
            company_name = COALESCE(excluded.company_name, user_profiles.company_name),
            designation = COALESCE(excluded.designation, user_profiles.designation),
            location = COALESCE(excluded.location, user_profiles.location),
            updated_at = CURRENT_TIMESTAMP""",
        (user_id, clean_text(phone), clean_text(company_name), clean_text(designation), clean_text(location)),
    )
    row = conn.execute("SELECT profile_id FROM user_profiles WHERE user_id = ?", (user_id,)).fetchone()
    return int(row["profile_id"])


def record_user_search(
    conn: sqlite3.Connection,
    user_id: int,
    search_query: str,
    search_mode: str,
    search_filters: dict[str, Any] | str | None = None,
    result_count: int = 0,
) -> int:
    """Record a user-owned search and return its search_id."""
    mode = "B2B" if normalize_search_mode(search_mode) == MODE_B2B else "RECRUITMENT"
    filters_json = json_text(search_filters) if not isinstance(search_filters, str) else clean_text(search_filters)
    cur = conn.execute(
        """INSERT INTO user_searches (user_id, search_query, search_mode, search_filters, result_count)
        VALUES (?, ?, ?, ?, ?)""",
        (user_id, search_query.strip(), mode, filters_json, int(result_count)),
    )
    return int(cur.lastrowid)


def upsert_user_job_activity(
    conn: sqlite3.Connection,
    user_id: int,
    job_id: int,
    status: str = "VIEWED",
    search_id: int | None = None,
) -> int:
    """Create or update a user's activity for a shared job_requirements row."""
    valid_status = _validate_activity_status(status)
    conn.execute(
        """INSERT INTO user_job_activity (user_id, job_id, search_id, status)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(user_id, job_id) DO UPDATE SET
            status = excluded.status,
            search_id = COALESCE(excluded.search_id, user_job_activity.search_id),
            updated_at = CURRENT_TIMESTAMP""",
        (user_id, job_id, search_id, valid_status),
    )
    row = conn.execute(
        "SELECT activity_id FROM user_job_activity WHERE user_id = ? AND job_id = ?",
        (user_id, job_id),
    ).fetchone()
    return int(row["activity_id"])


def upsert_user_lead_activity(
    conn: sqlite3.Connection,
    user_id: int,
    business_lead_id: int,
    status: str = "VIEWED",
    search_id: int | None = None,
) -> int:
    """Create or update a user's activity for a shared business_leads row."""
    valid_status = _validate_activity_status(status)
    conn.execute(
        """INSERT INTO user_lead_activity (user_id, business_lead_id, search_id, status)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(user_id, business_lead_id) DO UPDATE SET
            status = excluded.status,
            search_id = COALESCE(excluded.search_id, user_lead_activity.search_id),
            updated_at = CURRENT_TIMESTAMP""",
        (user_id, business_lead_id, search_id, valid_status),
    )
    row = conn.execute(
        "SELECT activity_id FROM user_lead_activity WHERE user_id = ? AND business_lead_id = ?",
        (user_id, business_lead_id),
    ).fetchone()
    return int(row["activity_id"])


def get_user_job_activities(
    conn: sqlite3.Connection,
    user_id: int,
    status: str | None = None,
) -> list[sqlite3.Row]:
    """Return job activities belonging strictly to user_id."""
    if status is not None:
        valid_status = _validate_activity_status(status)
        return conn.execute(
            "SELECT * FROM user_job_activity WHERE user_id = ? AND status = ? ORDER BY updated_at DESC",
            (user_id, valid_status),
        ).fetchall()
    return conn.execute(
        "SELECT * FROM user_job_activity WHERE user_id = ? ORDER BY updated_at DESC",
        (user_id,),
    ).fetchall()


def get_user_lead_activities(
    conn: sqlite3.Connection,
    user_id: int,
    status: str | None = None,
) -> list[sqlite3.Row]:
    """Return B2B lead activities belonging strictly to user_id."""
    if status is not None:
        valid_status = _validate_activity_status(status)
        return conn.execute(
            "SELECT * FROM user_lead_activity WHERE user_id = ? AND status = ? ORDER BY updated_at DESC",
            (user_id, valid_status),
        ).fetchall()
    return conn.execute(
        "SELECT * FROM user_lead_activity WHERE user_id = ? ORDER BY updated_at DESC",
        (user_id,),
    ).fetchall()


def create_email_draft(
    conn: sqlite3.Connection,
    user_id: int,
    activity_type: str,
    activity_id: int,
    recipient_email: str | None = None,
    subject: str | None = None,
    body: str | None = None,
    status: str = "DRAFT",
) -> int:
    """Create a user-owned email draft linked to a job or lead activity."""
    kind = activity_type.strip().upper()
    if kind not in {"JOB", "LEAD"}:
        raise ValueError(f"Unsupported activity_type: {activity_type!r}")
    job_act_id = activity_id if kind == "JOB" else None
    lead_act_id = activity_id if kind == "LEAD" else None
    cur = conn.execute(
        """INSERT INTO email_drafts
        (user_id, activity_type, job_activity_id, lead_activity_id, recipient_email, subject, body, status)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (user_id, kind, job_act_id, lead_act_id, clean_text(recipient_email), subject, body, status.strip().upper()),
    )
    return int(cur.lastrowid)


def show_database_summary(db_path: Path) -> None:
    conn = connect_database(db_path)
    try:
        print("\nDATABASE SUMMARY")
        print("-" * 42)
        for table, label in [
            ("job_requirements", "Job requirements"),
            ("recruiters", "Recruiters"),
            ("business_leads", "Business leads"),
            ("business_contacts", "Business contacts"),
            ("candidate_marketing", "Candidate marketing posts"),
            ("general_recruitment_posts", "General posts"),
            ("post_sources", "Original source posts"),
        ]:
            count = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            print(f"{label}: {count}")
    finally:
        conn.close()


def main() -> None:
    default_input = DEFAULT_FILTERED if DEFAULT_FILTERED.exists() else DEFAULT_INPUT
    parser = argparse.ArgumentParser(description="Import analyzed/filtered LinkedIn posts into SQLite")
    parser.add_argument("--input", type=Path, default=default_input, help="Path to filtered_posts.json or analyzed_posts.json")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help="Path to SQLite database")
    parser.add_argument("--mode", choices=[MODE_RECRUITMENT, MODE_B2B], default=None, help="Optional search mode override")
    args = parser.parse_args()

    print(f"Input: {args.input}")
    print(f"Database: {args.db}")
    results = import_records(args.input, args.db, search_mode=args.mode)

    print("\nIMPORT RESULTS")
    print("-" * 42)
    for key, value in results.items():
        print(f"{key.replace('_', ' ').title()}: {value}")

    show_database_summary(args.db)
    print("\nImport completed. Existing source posts were not imported again.")


if __name__ == "__main__":
    main()
