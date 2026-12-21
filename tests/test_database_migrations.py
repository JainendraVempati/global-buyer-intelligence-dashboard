import shutil
import sqlite3
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from modules import database_manager, database_migrations, db_connection


EXPECTED_PHASE3_TABLES = {
    "schema_migrations",
    "users",
    "user_profiles",
    "user_searches",
    "user_job_activity",
    "user_lead_activity",
    "email_drafts",
    "user_email_accounts",
    "outreach_tracking",
    "email_replies",
    "followup_tracking",
    "user_sessions",
    "auth_tokens",
    "auth_audit_logs",
    "email_send_attempts",
    "email_suppression",
    "gmail_sync_state",
    "match_validation_results",
}

EXPECTED_PHASE3_INDEXES = {
    "idx_user_searches_user",
    "idx_user_job_activity_user",
    "idx_user_lead_activity_user",
    "idx_email_drafts_user",
    "idx_outreach_user",
    "idx_email_replies_user",
    "idx_followup_tracking_user",
    "idx_user_email_accounts_user",
}


def test_fresh_database_creates_all_tables_and_indexes(tmp_path):
    db_path = tmp_path / "fresh.db"
    conn = database_manager.connect_database(db_path)
    try:
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        indexes = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index' AND sql IS NOT NULL"
            ).fetchall()
        }
        migrations = [
            (r["version"], r["migration_name"])
            for r in conn.execute(
                "SELECT version, migration_name FROM schema_migrations ORDER BY version"
            ).fetchall()
        ]
        assert EXPECTED_PHASE3_TABLES.issubset(tables)
        assert EXPECTED_PHASE3_INDEXES.issubset(indexes)
        assert migrations == [
            (1, "shared_core_schema"),
            (2, "multi_user_preparation"),
            (3, "auth_sessions_and_security"),
            (4, "outreach_and_profile_config"),
            (5, "match_validation_results"),
            (6, "email_draft_attachments"),
            (7, "user_resumes"),
            (8, "customized_resume_drafts"),
        ]
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 8
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        conn.close()


def test_migrations_are_idempotent(tmp_path):
    db_path = tmp_path / "idempotent.db"
    conn = database_manager.connect_database(db_path)
    try:
        second_run = database_migrations.apply_migrations(conn)
        conn.commit()
        assert second_run == []
        count = conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0]
        assert count == 8
    finally:
        conn.close()


def test_migration_preserves_existing_records_and_ids(tmp_path):
    real_db = PROJECT_ROOT / "data" / "recruitment.db"
    assert real_db.exists()

    copy_db = tmp_path / "recruitment_copy.db"
    shutil.copy2(real_db, copy_db)

    before_conn = sqlite3.connect(copy_db)
    shared_tables = [
        "job_requirements",
        "recruiters",
        "job_recruiter_contacts",
        "post_sources",
        "business_leads",
        "business_contacts",
        "business_lead_contacts",
        "candidate_marketing",
        "general_recruitment_posts",
    ]
    before_counts = {t: before_conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in shared_tables}
    before_job_ids = [r[0] for r in before_conn.execute("SELECT id FROM job_requirements ORDER BY id").fetchall()]
    before_lead_ids = [r[0] for r in before_conn.execute("SELECT id FROM business_leads ORDER BY id").fetchall()]
    before_conn.close()

    conn = database_manager.connect_database(copy_db)
    try:
        after_counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in shared_tables}
        after_job_ids = [r[0] for r in conn.execute("SELECT id FROM job_requirements ORDER BY id").fetchall()]
        after_lead_ids = [r[0] for r in conn.execute("SELECT id FROM business_leads ORDER BY id").fetchall()]
        assert after_counts == before_counts
        assert after_job_ids == before_job_ids
        assert after_lead_ids == before_lead_ids
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        conn.close()


def test_foreign_keys_and_email_draft_constraints_enforced(tmp_path):
    db_path = tmp_path / "constraints.db"
    conn = database_manager.connect_database(db_path)
    try:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO user_job_activity (user_id, job_id, status) VALUES (999, 999, 'SELECTED')"
            )

        user_id = database_manager.create_user(conn, "Alice", "alice@example.com", "hashed_pw_1")
        job_id = database_manager.insert_job(
            conn,
            {"job_title": "Java Developer", "summary": "Java C2C role"},
            "url:https://example.com/job/1",
        )
        act_id = database_manager.upsert_user_job_activity(conn, user_id, job_id, status="SELECTED")

        # Violates CHECK constraint: activity_type='JOB' must set job_activity_id and leave lead_activity_id NULL
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """INSERT INTO email_drafts (user_id, activity_type, job_activity_id, lead_activity_id)
                VALUES (?, 'JOB', NULL, ?)""",
                (user_id, act_id),
            )
    finally:
        conn.close()


def test_database_backup_and_restore(tmp_path):
    db_path = tmp_path / "primary.db"
    conn = database_manager.connect_database(db_path)
    try:
        with conn:
            database_manager.create_user(conn, "Backup User", "backup@example.com", "hash123")
            database_manager.insert_job(
                conn,
                {"job_title": "Python Engineer", "summary": "W2 role"},
                "url:https://example.com/job/backup",
            )
    finally:
        conn.close()

    backup_file = db_connection.backup_database(db_path, tmp_path / "backups" / "test_backup.db")
    assert backup_file.exists()

    # Simulate corruption/loss and restore from backup
    db_path.unlink()
    restored_path = db_connection.backup_database(backup_file, db_path)
    restored_conn = database_manager.connect_database(restored_path)
    try:
        user_count = restored_conn.execute("SELECT COUNT(*) FROM users WHERE email = 'backup@example.com'").fetchone()[0]
        job_count = restored_conn.execute("SELECT COUNT(*) FROM job_requirements").fetchone()[0]
        assert user_count == 1
        assert job_count == 1
    finally:
        restored_conn.close()
