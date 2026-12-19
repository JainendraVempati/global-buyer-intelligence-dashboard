import sqlite3
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from modules import database_manager


def _seed_shared_opportunities(conn: sqlite3.Connection) -> tuple[int, int]:
    job_id = database_manager.insert_job(
        conn,
        {
            "job_title": "Java Developer C2C",
            "required_skills": ["Java", "Spring Boot"],
            "country": "USA",
            "summary": "Java C2C contract",
        },
        "url:https://linkedin.com/posts/shared-java-1",
    )
    lead_id, _ = database_manager.insert_business_lead(
        conn,
        {
            "business_name": "Home Decor Buyers Inc",
            "business_category": "Home Decor",
            "business_role": "BUYER",
            "country": "USA",
            "summary": "US home decor buyer",
        },
        "url:https://linkedin.com/posts/shared-lead-1",
    )
    return job_id, lead_id


def test_two_users_isolated_on_shared_jobs_and_leads(tmp_path):
    db_path = tmp_path / "isolation.db"
    conn = database_manager.connect_database(db_path)
    try:
        with conn:
            job_id, lead_id = _seed_shared_opportunities(conn)

            user1 = database_manager.create_user(conn, "User One", "user1@example.com", "pbkdf2:hash1")
            user2 = database_manager.create_user(conn, "User Two", "user2@example.com", "pbkdf2:hash2")

            database_manager.upsert_user_profile(
                conn, user1, phone="+1-555-0101", company_name="Staffing One", designation="Recruiter", location="Austin, TX"
            )
            database_manager.upsert_user_profile(
                conn, user2, phone="+1-555-0202", company_name="Export Two", designation="BD Manager", location="New York, NY"
            )

            # Duplicate email (even different case) must be rejected
            with pytest.raises(sqlite3.IntegrityError):
                database_manager.create_user(conn, "Dup User", "USER1@example.com", "hash")

            # Search history isolation
            s1 = database_manager.record_user_search(conn, user1, "Java Developers C2C USA", "RECRUITMENT", {"country": "USA"}, 1)
            s2 = database_manager.record_user_search(conn, user2, "Home Decor Buyers USA", "B2B", {"country": "USA"}, 1)

            # Same user selecting same job twice produces only one activity row
            act1_first = database_manager.upsert_user_job_activity(conn, user1, job_id, status="VIEWED", search_id=s1)
            act1_second = database_manager.upsert_user_job_activity(conn, user1, job_id, status="SELECTED", search_id=s1)
            assert act1_first == act1_second

            # Two users selecting the same job get two separate activity rows
            act2 = database_manager.upsert_user_job_activity(conn, user2, job_id, status="SAVED", search_id=s2)
            assert act2 != act1_second

            # Shared job_requirements table is never duplicated
            assert conn.execute("SELECT COUNT(*) FROM job_requirements").fetchone()[0] == 1

            # Two users selecting the same B2B lead get two separate activity rows
            lead_act1 = database_manager.upsert_user_lead_activity(conn, user1, lead_id, status="SELECTED", search_id=s1)
            lead_act2 = database_manager.upsert_user_lead_activity(conn, user2, lead_id, status="DISMISSED", search_id=s2)
            assert lead_act1 != lead_act2
            assert conn.execute("SELECT COUNT(*) FROM business_leads").fetchone()[0] == 1

            # Verify queries return only each user's own status
            u1_jobs = database_manager.get_user_job_activities(conn, user1)
            u2_jobs = database_manager.get_user_job_activities(conn, user2)
            assert len(u1_jobs) == 1 and u1_jobs[0]["status"] == "SELECTED"
            assert len(u2_jobs) == 1 and u2_jobs[0]["status"] == "SAVED"

            u1_leads = database_manager.get_user_lead_activities(conn, user1)
            u2_leads = database_manager.get_user_lead_activities(conn, user2)
            assert len(u1_leads) == 1 and u1_leads[0]["status"] == "SELECTED"
            assert len(u2_leads) == 1 and u2_leads[0]["status"] == "DISMISSED"

            # Email drafts, accounts, outreach, replies, and follow-ups stay scoped per user
            draft1 = database_manager.create_email_draft(
                conn, user1, "JOB", act1_second, "recruiter@acme.com", "Java Role", "Hello", "DRAFT"
            )
            acc1 = conn.execute(
                """INSERT INTO user_email_accounts (user_id, provider, email_address, encrypted_credentials, connection_status)
                VALUES (?, 'Gmail', 'user1@gmail.com', 'enc_blob_1', 'CONNECTED')""",
                (user1,),
            ).lastrowid
            outreach1 = conn.execute(
                """INSERT INTO outreach_tracking (user_id, draft_id, account_id, recipient_email, provider_message_id, provider_thread_id, delivery_status, reply_status)
                VALUES (?, ?, ?, 'recruiter@acme.com', 'msg-1', 'thr-1', 'SENT', 'REPLIED')""",
                (user1, draft1, acc1),
            ).lastrowid
            conn.execute(
                """INSERT INTO email_replies (user_id, outreach_id, provider_message_id, reply_content_ref, is_read)
                VALUES (?, ?, 'msg-2', 'ref:reply-1', 0)""",
                (user1, outreach1),
            )
            conn.execute(
                """INSERT INTO followup_tracking (user_id, outreach_id, followup_number, status)
                VALUES (?, ?, 1, 'PENDING')""",
                (user1, outreach1),
            )

            assert conn.execute("SELECT COUNT(*) FROM email_drafts WHERE user_id = ?", (user1,)).fetchone()[0] == 1
            assert conn.execute("SELECT COUNT(*) FROM email_drafts WHERE user_id = ?", (user2,)).fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM outreach_tracking WHERE user_id = ?", (user2,)).fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM email_replies WHERE user_id = ?", (user2,)).fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM followup_tracking WHERE user_id = ?", (user2,)).fetchone()[0] == 0
    finally:
        conn.close()
