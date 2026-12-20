import base64
import io
import sys
from pathlib import Path

import pytest
from docx import Document
from fastapi.testclient import TestClient

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import app as recruitiq_app
from modules import database_manager
from modules.auth.auth_manager import login_rate_limiter, register_rate_limiter
from modules.email import outreach_service
from modules.services import resume_service


def _sample_docx() -> bytes:
    doc = Document()
    doc.add_paragraph("Maya Patel")
    doc.add_paragraph("Skills: Python, SQL, FastAPI")
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


@pytest.fixture
def home_env(tmp_path, monkeypatch):
    db_path = tmp_path / "home_test.db"
    resumes_dir = tmp_path / "resumes"
    monkeypatch.setenv("RECRUITIQ_DB_PATH", str(db_path))
    monkeypatch.setattr(recruitiq_app, "DB", db_path)
    monkeypatch.setattr(resume_service, "RESUMES_DIR", resumes_dir)
    recruitiq_app._migrated_dbs.clear()
    login_rate_limiter.reset()
    register_rate_limiter.reset()

    conn = database_manager.connect_database(db_path)
    try:
        with conn:
            lead_id, _ = database_manager.insert_business_lead(
                conn,
                {
                    "business_name": "Suncrest Decor",
                    "business_category": "Home Decor",
                    "business_role": "BUYER",
                    "qualification_status": "QUALIFIED",
                    "contact_person": "Sam Lee",
                    "contact_email": ["sam@suncrest.example.com"],
                    "country": "USA",
                },
                "url:https://linkedin.com/posts/suncrest-decor",
            )
            cid = database_manager.insert_business_contact(
                conn,
                {
                    "business_name": "Suncrest Decor",
                    "contact_person": "Sam Lee",
                    "contact_email": ["sam@suncrest.example.com"],
                },
            )
            conn.execute(
                "INSERT OR IGNORE INTO business_lead_contacts (business_lead_id, contact_id) VALUES (?, ?)",
                (lead_id, cid),
            )
            conn.execute(
                """INSERT INTO post_sources (source_key, business_lead_id, search_mode, post_category, linkedin_author, post_url, original_content, imported_at)
                VALUES ('url:https://linkedin.com/posts/suncrest-decor', ?, 'B2B_LEAD_GENERATION', 'BUSINESS_LEAD', 'Sam Lee', 'https://linkedin.com/posts/suncrest-decor', 'Looking for wholesale ceramic vases.', '2026-12-20')""",
                (lead_id,),
            )
    finally:
        conn.close()

    with TestClient(recruitiq_app.app) as c1, TestClient(recruitiq_app.app) as c2:
        for c, email, name in ((c1, "maya@example.com", "Maya Patel"), (c2, "other@example.com", "Other User")):
            c.post(
                "/api/auth/register",
                json={
                    "full_name": name,
                    "email": email,
                    "password": "HomePassword2026!",
                    "confirm_password": "HomePassword2026!",
                    "accepted_terms": True,
                },
            )
            c.post("/api/auth/login", json={"email": email, "password": "HomePassword2026!"})
        yield c1, c2, db_path, lead_id


def test_home_page_aggregates_user_data_and_isolates_accounts(home_env, monkeypatch):
    c1, c2, db_path, lead_id = home_env
    csrf1 = c1.cookies.get("recruitiq_csrf")

    # Standalone /home HTML page loads
    html = c1.get("/home")
    assert html.status_code == 200
    assert "My Profile &amp; Extracted Resume Details" in html.text
    assert "Log out" in html.text

    # Mock resume parser and email generator
    monkeypatch.setattr(
        resume_service,
        "parse_resume_with_openrouter",
        lambda raw: (
            {
                "full_name": "Maya Patel",
                "email": "maya@example.com",
                "phone": "555-0199",
                "location": "Chicago, IL",
                "summary": "Data engineer & founder",
                "skills": ["Python", "SQL", "FastAPI"],
                "total_experience_years": 5.0,
                "experience": [],
                "education": [],
                "projects": [{"name": "Decor Analytics", "description": "Demand forecasting", "technologies": ["Python"], "url": ""}],
                "certifications": [],
                "languages": ["English"],
                "links": [],
                "preferred_roles": ["Data Engineer"],
                "work_authorization": "US Citizen",
            },
            "openrouter/free",
        ),
    )
    monkeypatch.setattr(
        outreach_service,
        "generate_personalized_email",
        lambda **kwargs: {
            "subject": "Wholesale vases for Suncrest Decor",
            "body": "Hi Sam, we saw your LinkedIn post!",
            "personalization_reason": "test",
            "confidence": 0.9,
        },
    )
    monkeypatch.setattr(
        outreach_service,
        "classify_reply",
        lambda **kwargs: {"category": "INTERESTED", "next_action": "Reply", "confidence": 0.95},
    )

    # Upload resume
    c1.post(
        "/api/resume/upload",
        headers={"X-CSRF-Token": csrf1},
        json={"filename": "maya.docx", "data_base64": base64.b64encode(_sample_docx()).decode("ascii")},
    )

    # Record a search + select lead + draft + approve + send + reply
    conn = database_manager.connect_database(db_path)
    try:
        uid = conn.execute("SELECT user_id FROM users WHERE email = 'maya@example.com'").fetchone()[0]
        with conn:
            database_manager.record_user_search(conn, uid, "home decor buyers USA", "B2B", result_count=1)
    finally:
        conn.close()

    act_id = c1.post(
        f"/api/leads/{lead_id}/activity",
        headers={"X-CSRF-Token": csrf1},
        json={"status": "SELECTED"},
    ).json()["activity"]["activity_id"]

    draft_id = c1.post(
        "/api/email/drafts/generate",
        headers={"X-CSRF-Token": csrf1},
        json={"activity_type": "LEAD", "activity_ids": [act_id], "email_type": "B2B_BUYER_OUTREACH"},
    ).json()["drafts"][0]["draft_id"]

    c1.post(f"/api/email/drafts/{draft_id}/approve", headers={"X-CSRF-Token": csrf1})

    conn = database_manager.connect_database(db_path)
    try:
        uid = conn.execute("SELECT user_id FROM users WHERE email = 'maya@example.com'").fetchone()[0]
        with conn:
            acc = outreach_service.save_connected_gmail_account(
                conn, user_id=uid, email_address="maya@gmail.com", credentials={"access_token": "tok"}
            )
            sent = outreach_service.send_approved_draft(
                conn,
                user_id=uid,
                draft_id=draft_id,
                account_id=acc["account_id"],
                sender_fn=lambda **kw: {"provider_message_id": "m1", "provider_thread_id": "t1"},
            )
            outreach_service.process_incoming_reply(
                conn,
                user_id=uid,
                outreach_id=sent["outreach"]["outreach_id"],
                provider_message_id="r1",
                subject="Re: Wholesale vases",
                reply_text="Interested! Please send your catalog.",
            )
    finally:
        conn.close()

    # Check Maya's /api/home payload
    h1 = c1.get("/api/home").json()
    assert h1["resume"]["full_name"] == "Maya Patel"
    assert h1["resume"]["projects"][0]["name"] == "Decor Analytics"
    assert len(h1["searches"]) == 1
    assert h1["searches"][0]["search_query"] == "home decor buyers USA"
    assert len(h1["selected_leads"]) == 1
    assert h1["selected_leads"][0]["post_url"] == "https://linkedin.com/posts/suncrest-decor"
    assert len(h1["drafts_and_sent"]) == 1
    assert h1["drafts_and_sent"][0]["draft_status"] == "SENT"
    assert "Wholesale vases" in h1["drafts_and_sent"][0]["subject"]
    assert len(h1["replies"]) == 1
    assert "catalog" in h1["replies"][0]["reply_snippet"]

    # Check user isolation for User 2
    h2 = c2.get("/api/home").json()
    assert h2["resume"] is None
    assert h2["searches"] == []
    assert h2["selected_leads"] == []
    assert h2["drafts_and_sent"] == []
    assert h2["replies"] == []

    # Logout invalidates session
    assert c1.post("/api/auth/logout", headers={"X-CSRF-Token": csrf1}).status_code == 200
    assert c1.get("/api/home").status_code == 401
