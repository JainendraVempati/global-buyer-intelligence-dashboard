"""Versioned, non-destructive SQLite schema migrations for RecruitIQ."""

from __future__ import annotations

import sqlite3
from typing import Callable

ACTIVITY_STATUSES = (
    "VIEWED",
    "SAVED",
    "SELECTED",
    "DRAFTED",
    "APPROVED",
    "SENT",
    "REPLIED",
    "FOLLOWUP",
    "DISMISSED",
)

HIDDEN_ACTIVITY_STATUSES = frozenset(
    {"SELECTED", "DRAFTED", "APPROVED", "SENT", "REPLIED", "FOLLOWUP"}
)

SCHEMA_MIGRATIONS_SQL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    migration_name TEXT NOT NULL,
    applied_at DATETIME DEFAULT CURRENT_TIMESTAMP
);
"""


def _table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
    return {row[1] for row in rows}


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name = ?",
        (table_name,),
    ).fetchone()
    return row is not None


def _migration_001_shared_core_schema(conn: sqlite3.Connection) -> None:
    """Ensure shared recruitment and B2B tables, columns, and indexes exist."""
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

        CREATE TABLE IF NOT EXISTS business_leads (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_key TEXT NOT NULL UNIQUE,
            business_key TEXT,
            business_name TEXT,
            business_category TEXT,
            business_type TEXT,
            lead_classification TEXT,
            business_role TEXT,
            buyer_status TEXT,
            lead_tier TEXT,
            industry_match TEXT,
            location_match TEXT,
            role_match TEXT,
            industry_confidence TEXT,
            classification_confidence TEXT,
            purchasing_intent TEXT,
            evidence_quote TEXT,
            qualification_status TEXT,
            qualification_reason TEXT,
            evidence_notes TEXT,
            buyer_or_seller_reason TEXT,
            products TEXT,
            target_market TEXT,
            location TEXT,
            country TEXT,
            website TEXT,
            company_linkedin_url TEXT,
            contact_method TEXT,
            exclusion_signals TEXT,
            duplicate_status TEXT,
            duplicate_group TEXT,
            confidence TEXT,
            summary TEXT,
            merged_post_count INTEGER DEFAULT 1,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS business_contacts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            contact_key TEXT NOT NULL UNIQUE,
            contact_name TEXT,
            designation TEXT,
            business_name TEXT,
            contact_email TEXT,
            contact_phone TEXT,
            contact_linkedin_profile TEXT,
            contact_method TEXT,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS business_lead_contacts (
            business_lead_id INTEGER NOT NULL,
            contact_id INTEGER NOT NULL,
            PRIMARY KEY (business_lead_id, contact_id),
            FOREIGN KEY (business_lead_id) REFERENCES business_leads(id) ON DELETE CASCADE,
            FOREIGN KEY (contact_id) REFERENCES business_contacts(id) ON DELETE CASCADE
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
            FOREIGN KEY (job_id) REFERENCES job_requirements(id) ON DELETE SET NULL,
            FOREIGN KEY (business_lead_id) REFERENCES business_leads(id) ON DELETE SET NULL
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

    if _table_exists(conn, "post_sources"):
        post_source_cols = _table_columns(conn, "post_sources")
        if "business_lead_id" not in post_source_cols:
            conn.execute(
                "ALTER TABLE post_sources ADD COLUMN business_lead_id INTEGER REFERENCES business_leads(id) ON DELETE SET NULL"
            )
        if "search_mode" not in post_source_cols:
            conn.execute("ALTER TABLE post_sources ADD COLUMN search_mode TEXT")

    job_cols = _table_columns(conn, "job_requirements")
    for col_name, col_type in (
        ("employment_arrangement", "TEXT"),
        ("duplicate_status", "TEXT"),
        ("duplicate_group", "TEXT"),
    ):
        if col_name not in job_cols:
            conn.execute(f"ALTER TABLE job_requirements ADD COLUMN {col_name} {col_type}")

    lead_cols = _table_columns(conn, "business_leads")
    for col_name, col_type in (
        ("business_key", "TEXT"),
        ("lead_classification", "TEXT"),
        ("buyer_status", "TEXT"),
        ("lead_tier", "TEXT"),
        ("industry_match", "TEXT"),
        ("location_match", "TEXT"),
        ("role_match", "TEXT"),
        ("industry_confidence", "TEXT"),
        ("classification_confidence", "TEXT"),
        ("purchasing_intent", "TEXT"),
        ("evidence_quote", "TEXT"),
        ("qualification_status", "TEXT"),
        ("qualification_reason", "TEXT"),
        ("evidence_notes", "TEXT"),
        ("merged_post_count", "INTEGER DEFAULT 1"),
    ):
        if col_name not in lead_cols:
            conn.execute(f"ALTER TABLE business_leads ADD COLUMN {col_name} {col_type}")

    conn.executescript(
        """
        CREATE INDEX IF NOT EXISTS idx_jobs_title ON job_requirements(job_title);
        CREATE INDEX IF NOT EXISTS idx_recruiters_email ON recruiters(recruiter_email);
        CREATE INDEX IF NOT EXISTS idx_sources_job_id ON post_sources(job_id);
        CREATE INDEX IF NOT EXISTS idx_sources_lead_id ON post_sources(business_lead_id);
        CREATE INDEX IF NOT EXISTS idx_sources_date ON post_sources(date_text);
        CREATE INDEX IF NOT EXISTS idx_leads_role ON business_leads(business_role);
        CREATE INDEX IF NOT EXISTS idx_leads_class ON business_leads(lead_classification);
        CREATE INDEX IF NOT EXISTS idx_leads_bkey ON business_leads(business_key);
        CREATE INDEX IF NOT EXISTS idx_leads_category ON business_leads(business_category);
        CREATE INDEX IF NOT EXISTS idx_contacts_email ON business_contacts(contact_email);
        """
    )


def _migration_002_multi_user_tables(conn: sqlite3.Connection) -> None:
    """Create Phase 3 user-specific tables, foreign keys, constraints, and indexes."""
    status_list = ", ".join(f"'{s}'" for s in ACTIVITY_STATUSES)
    conn.executescript(
        f"""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY AUTOINCREMENT,
            full_name TEXT NOT NULL,
            email TEXT NOT NULL UNIQUE COLLATE NOCASE,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'USER' CHECK (role IN ('USER', 'ADMIN')),
            is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS user_profiles (
            profile_id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL UNIQUE,
            phone TEXT,
            company_name TEXT,
            designation TEXT,
            location TEXT,
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS user_searches (
            search_id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            search_query TEXT NOT NULL,
            search_mode TEXT NOT NULL CHECK (search_mode IN ('RECRUITMENT', 'B2B')),
            search_filters TEXT,
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            result_count INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS user_job_activity (
            activity_id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            job_id INTEGER NOT NULL,
            search_id INTEGER,
            status TEXT NOT NULL DEFAULT 'VIEWED' CHECK (status IN ({status_list})),
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (user_id, job_id),
            FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
            FOREIGN KEY (job_id) REFERENCES job_requirements(id) ON DELETE CASCADE,
            FOREIGN KEY (search_id) REFERENCES user_searches(search_id) ON DELETE SET NULL
        );

        CREATE TABLE IF NOT EXISTS user_lead_activity (
            activity_id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            business_lead_id INTEGER NOT NULL,
            search_id INTEGER,
            status TEXT NOT NULL DEFAULT 'VIEWED' CHECK (status IN ({status_list})),
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (user_id, business_lead_id),
            FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
            FOREIGN KEY (business_lead_id) REFERENCES business_leads(id) ON DELETE CASCADE,
            FOREIGN KEY (search_id) REFERENCES user_searches(search_id) ON DELETE SET NULL
        );

        CREATE TABLE IF NOT EXISTS email_drafts (
            draft_id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            activity_type TEXT NOT NULL CHECK (activity_type IN ('JOB', 'LEAD')),
            job_activity_id INTEGER,
            lead_activity_id INTEGER,
            recipient_email TEXT,
            subject TEXT,
            body TEXT,
            status TEXT NOT NULL DEFAULT 'DRAFT' CHECK (status IN ('DRAFT', 'APPROVED', 'SENT')),
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CHECK (
                (activity_type = 'JOB' AND job_activity_id IS NOT NULL AND lead_activity_id IS NULL)
                OR
                (activity_type = 'LEAD' AND lead_activity_id IS NOT NULL AND job_activity_id IS NULL)
            ),
            FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
            FOREIGN KEY (job_activity_id) REFERENCES user_job_activity(activity_id) ON DELETE CASCADE,
            FOREIGN KEY (lead_activity_id) REFERENCES user_lead_activity(activity_id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS user_email_accounts (
            account_id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            provider TEXT NOT NULL DEFAULT 'Gmail',
            email_address TEXT NOT NULL,
            encrypted_credentials TEXT,
            connection_status TEXT NOT NULL DEFAULT 'DISCONNECTED'
                CHECK (connection_status IN ('CONNECTED', 'DISCONNECTED')),
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (user_id, provider, email_address),
            FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS outreach_tracking (
            outreach_id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            draft_id INTEGER,
            account_id INTEGER,
            recipient_email TEXT NOT NULL,
            provider_message_id TEXT,
            provider_thread_id TEXT,
            sent_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            delivery_status TEXT NOT NULL DEFAULT 'PENDING',
            reply_status TEXT NOT NULL DEFAULT 'NONE',
            FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
            FOREIGN KEY (draft_id) REFERENCES email_drafts(draft_id) ON DELETE SET NULL,
            FOREIGN KEY (account_id) REFERENCES user_email_accounts(account_id) ON DELETE SET NULL
        );

        CREATE TABLE IF NOT EXISTS email_replies (
            reply_id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            outreach_id INTEGER NOT NULL,
            provider_message_id TEXT,
            reply_content_ref TEXT,
            received_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            is_read INTEGER NOT NULL DEFAULT 0 CHECK (is_read IN (0, 1)),
            FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
            FOREIGN KEY (outreach_id) REFERENCES outreach_tracking(outreach_id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS followup_tracking (
            followup_id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            outreach_id INTEGER NOT NULL,
            followup_number INTEGER NOT NULL DEFAULT 1,
            scheduled_at DATETIME,
            draft_id INTEGER,
            status TEXT NOT NULL DEFAULT 'PENDING',
            sent_at DATETIME,
            FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
            FOREIGN KEY (outreach_id) REFERENCES outreach_tracking(outreach_id) ON DELETE CASCADE,
            FOREIGN KEY (draft_id) REFERENCES email_drafts(draft_id) ON DELETE SET NULL
        );

        CREATE INDEX IF NOT EXISTS idx_user_searches_user
            ON user_searches(user_id, created_at);
        CREATE INDEX IF NOT EXISTS idx_user_job_activity_user
            ON user_job_activity(user_id, status);
        CREATE INDEX IF NOT EXISTS idx_user_lead_activity_user
            ON user_lead_activity(user_id, status);
        CREATE INDEX IF NOT EXISTS idx_email_drafts_user
            ON email_drafts(user_id, status);
        CREATE INDEX IF NOT EXISTS idx_outreach_user
            ON outreach_tracking(user_id, sent_at);
        CREATE INDEX IF NOT EXISTS idx_email_replies_user
            ON email_replies(user_id, outreach_id, is_read);
        CREATE INDEX IF NOT EXISTS idx_followup_tracking_user
            ON followup_tracking(user_id, outreach_id, status);
        CREATE INDEX IF NOT EXISTS idx_user_email_accounts_user
            ON user_email_accounts(user_id, connection_status);
        """
    )


def _migration_003_auth_sessions(conn: sqlite3.Connection) -> None:
    """Create Phase 4 authentication sessions, security tokens, and audit log tables."""
    user_cols = _table_columns(conn, "users")
    if "email_verified" not in user_cols:
        conn.execute("ALTER TABLE users ADD COLUMN email_verified INTEGER NOT NULL DEFAULT 0")

    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS user_sessions (
            session_id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            token_hash TEXT NOT NULL UNIQUE,
            csrf_token_hash TEXT,
            user_agent TEXT,
            ip_address TEXT,
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            expires_at DATETIME NOT NULL,
            last_activity_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            revoked_at DATETIME,
            FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS auth_tokens (
            token_id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            token_type TEXT NOT NULL CHECK (token_type IN ('EMAIL_VERIFICATION', 'PASSWORD_RESET')),
            token_hash TEXT NOT NULL UNIQUE,
            expires_at DATETIME NOT NULL,
            used_at DATETIME,
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS auth_audit_logs (
            log_id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            event_type TEXT NOT NULL,
            email TEXT,
            ip_address TEXT,
            success INTEGER NOT NULL DEFAULT 1 CHECK (success IN (0, 1)),
            details TEXT,
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE SET NULL
        );

        CREATE INDEX IF NOT EXISTS idx_user_sessions_user
            ON user_sessions(user_id, revoked_at, expires_at);
        CREATE INDEX IF NOT EXISTS idx_user_sessions_token
            ON user_sessions(token_hash);
        CREATE INDEX IF NOT EXISTS idx_auth_tokens_hash
            ON auth_tokens(token_hash, token_type);
        CREATE INDEX IF NOT EXISTS idx_auth_audit_logs_user
            ON auth_audit_logs(user_id, created_at);
        """
    )


def _migration_004_outreach_and_profile_config(conn: sqlite3.Connection) -> None:
    """Extend user_profiles and email_drafts and add idempotency/suppression/sync tables."""
    profile_cols = _table_columns(conn, "user_profiles")
    for col_name, col_type in (
        ("products_services", "TEXT"),
        ("website", "TEXT"),
        ("email_signature", "TEXT"),
        ("preferred_tone", "TEXT DEFAULT 'professional'"),
    ):
        if col_name not in profile_cols:
            conn.execute(f"ALTER TABLE user_profiles ADD COLUMN {col_name} {col_type}")

    draft_cols = _table_columns(conn, "email_drafts")
    for col_name, col_type in (
        ("email_type", "TEXT"),
        ("recipient_name", "TEXT"),
        ("draft_stage", "TEXT DEFAULT 'GENERATED'"),
        ("approved_at", "DATETIME"),
        ("sent_at", "DATETIME"),
    ):
        if col_name not in draft_cols:
            conn.execute(f"ALTER TABLE email_drafts ADD COLUMN {col_name} {col_type}")

    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS email_send_attempts (
            attempt_id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            draft_id INTEGER NOT NULL,
            idempotency_key TEXT NOT NULL UNIQUE,
            status TEXT NOT NULL DEFAULT 'PENDING'
                CHECK (status IN ('PENDING', 'SENT', 'FAILED', 'UNCERTAIN')),
            provider_message_id TEXT,
            error_message TEXT,
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
            FOREIGN KEY (draft_id) REFERENCES email_drafts(draft_id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS email_suppression (
            suppression_id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            business_lead_id INTEGER,
            job_id INTEGER,
            suppressed_email TEXT,
            scope TEXT NOT NULL DEFAULT 'CONTACT' CHECK (scope IN ('CONTACT', 'COMPANY', 'JOB')),
            reason TEXT,
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
            FOREIGN KEY (business_lead_id) REFERENCES business_leads(id) ON DELETE CASCADE,
            FOREIGN KEY (job_id) REFERENCES job_requirements(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS gmail_sync_state (
            sync_id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER NOT NULL UNIQUE,
            user_id INTEGER NOT NULL,
            last_history_id TEXT,
            last_synced_at DATETIME,
            FOREIGN KEY (account_id) REFERENCES user_email_accounts(account_id) ON DELETE CASCADE,
            FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_send_attempts_user_draft
            ON email_send_attempts(user_id, draft_id);
        CREATE INDEX IF NOT EXISTS idx_email_suppression_user
            ON email_suppression(user_id, business_lead_id, suppressed_email);
        """
    )


def _migration_005_match_validation(conn: sqlite3.Connection) -> None:
    """Create independent LinkedIn Match Validator results table and indexes."""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS match_validation_results (
            validation_id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_key TEXT NOT NULL,
            user_search_id INTEGER,
            original_query TEXT NOT NULL,
            search_mode TEXT NOT NULL CHECK (search_mode IN ('RECRUITMENT', 'B2B_LEAD_GENERATION')),
            post_url TEXT,
            activity_urn TEXT,
            linkedin_author TEXT,
            original_content TEXT,
            match_status TEXT NOT NULL CHECK (match_status IN ('VALID', 'INVALID', 'NEEDS_REVIEW')),
            match_score INTEGER NOT NULL DEFAULT 0 CHECK (match_score >= 0 AND match_score <= 100),
            industry_match INTEGER NOT NULL DEFAULT 0 CHECK (industry_match IN (0, 1)),
            location_match INTEGER NOT NULL DEFAULT 0 CHECK (location_match IN (0, 1)),
            intent_match INTEGER NOT NULL DEFAULT 0 CHECK (intent_match IN (0, 1)),
            role_match INTEGER NOT NULL DEFAULT 0 CHECK (role_match IN (0, 1)),
            reason TEXT,
            matched_evidence TEXT,
            validator_engine TEXT NOT NULL DEFAULT 'DETERMINISTIC',
            review_decision TEXT CHECK (review_decision IN ('APPROVED', 'REJECTED')),
            reviewed_by INTEGER,
            reviewed_at DATETIME,
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (source_key, original_query, search_mode),
            FOREIGN KEY (user_search_id) REFERENCES user_searches(search_id) ON DELETE SET NULL,
            FOREIGN KEY (reviewed_by) REFERENCES users(user_id) ON DELETE SET NULL
        );

        CREATE INDEX IF NOT EXISTS idx_match_val_status
            ON match_validation_results(match_status, search_mode);
        CREATE INDEX IF NOT EXISTS idx_match_val_source
            ON match_validation_results(source_key);
        CREATE INDEX IF NOT EXISTS idx_match_val_search
            ON match_validation_results(user_search_id);
        """
    )


def _migration_006_email_draft_attachments(conn: sqlite3.Connection) -> None:
    """Create email_draft_attachments table for images, PDFs, and file attachments on drafts."""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS email_draft_attachments (
            attachment_id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            draft_id INTEGER NOT NULL,
            filename TEXT NOT NULL,
            content_type TEXT NOT NULL DEFAULT 'application/octet-stream',
            file_size INTEGER NOT NULL DEFAULT 0,
            attachment_kind TEXT NOT NULL DEFAULT 'FILE' CHECK (attachment_kind IN ('IMAGE', 'FILE')),
            storage_path TEXT NOT NULL,
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
            FOREIGN KEY (draft_id) REFERENCES email_drafts(draft_id) ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_draft_attachments_draft
            ON email_draft_attachments(draft_id, user_id);
        """
    )


def _migration_007_user_resumes(conn: sqlite3.Connection) -> None:
    """Create user_resumes table for per-user uploaded resumes and AI-extracted profile data."""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS user_resumes (
            resume_id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL UNIQUE,
            filename TEXT NOT NULL,
            content_type TEXT NOT NULL DEFAULT 'application/octet-stream',
            file_size INTEGER NOT NULL DEFAULT 0,
            storage_path TEXT NOT NULL,
            raw_text TEXT,
            full_name TEXT,
            email TEXT,
            phone TEXT,
            location TEXT,
            summary TEXT,
            skills TEXT,
            total_experience_years REAL,
            experience TEXT,
            education TEXT,
            projects TEXT,
            certifications TEXT,
            languages TEXT,
            links TEXT,
            preferred_roles TEXT,
            work_authorization TEXT,
            parse_status TEXT NOT NULL DEFAULT 'PENDING'
                CHECK (parse_status IN ('PENDING', 'COMPLETED', 'NEEDS_API_KEY', 'FAILED')),
            parse_error TEXT,
            ai_provider TEXT DEFAULT 'openrouter',
            ai_model TEXT,
            extracted_json TEXT,
            uploaded_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_user_resumes_user
            ON user_resumes(user_id);
        """
    )


def _migration_008_customized_resume_drafts(conn: sqlite3.Connection) -> None:
    """Track customized resume attachment IDs on recruitment email drafts."""
    draft_cols = _table_columns(conn, "email_drafts")
    if "customized_resume_attachment_id" not in draft_cols:
        conn.execute(
            "ALTER TABLE email_drafts ADD COLUMN customized_resume_attachment_id INTEGER"
        )


MIGRATIONS: tuple[tuple[int, str, Callable[[sqlite3.Connection], None]], ...] = (
    (1, "shared_core_schema", _migration_001_shared_core_schema),
    (2, "multi_user_preparation", _migration_002_multi_user_tables),
    (3, "auth_sessions_and_security", _migration_003_auth_sessions),
    (4, "outreach_and_profile_config", _migration_004_outreach_and_profile_config),
    (5, "match_validation_results", _migration_005_match_validation),
    (6, "email_draft_attachments", _migration_006_email_draft_attachments),
    (7, "user_resumes", _migration_007_user_resumes),
    (8, "customized_resume_drafts", _migration_008_customized_resume_drafts),
)


def apply_migrations(conn: sqlite3.Connection) -> list[int]:
    """Apply all unapplied versioned migrations in order and return applied versions."""
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA_MIGRATIONS_SQL)

    applied_rows = conn.execute("SELECT version FROM schema_migrations").fetchall()
    applied = {int(row[0]) for row in applied_rows}
    newly_applied: list[int] = []

    for version, name, migrate_fn in MIGRATIONS:
        if version in applied:
            continue
        migrate_fn(conn)
        conn.execute(
            "INSERT INTO schema_migrations (version, migration_name) VALUES (?, ?)",
            (version, name),
        )
        newly_applied.append(version)

    conn.execute(f"PRAGMA user_version = {MIGRATIONS[-1][0]}")
    return newly_applied
