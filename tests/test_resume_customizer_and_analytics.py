import base64
import io
import sys
from pathlib import Path

import pytest
from docx import Document
from docx.shared import Pt
from fastapi.testclient import TestClient

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import app as recruitiq_app
from modules.auth.auth_manager import login_rate_limiter, register_rate_limiter
from modules.db_connection import open_connection
from modules.services import analytics_service, lock_util, resume_customizer, resume_service


def _styled_docx_bytes(name: str, summary_text: str, skill_text: str) -> bytes:
    doc = Document()
    h = doc.add_heading(name, level=1)
    h.runs[0].bold = True

    doc.add_heading("Professional Summary", level=2)
    p_sum = doc.add_paragraph()
    r_sum = p_sum.add_run(summary_text)
    r_sum.font.name = "Calibri"
    r_sum.font.size = Pt(11)
    r_sum.italic = True

    doc.add_heading("Work Experience", level=2)
    doc.add_paragraph("Senior Java Engineer at CloudCo — Built distributed microservices and REST APIs.")

    doc.add_heading("Technical Skills", level=2)
    doc.add_paragraph(skill_text)

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


@pytest.fixture
def customizer_env(tmp_path, monkeypatch):
    db_path = tmp_path / "customizer_test.db"
    resumes_dir = tmp_path / "resumes"
    attachments_dir = tmp_path / "attachments"
    scratch_dir = tmp_path / "scratch"
    data_dir = tmp_path / "data"

    monkeypatch.setenv("RECRUITIQ_DB_PATH", str(db_path))
    monkeypatch.setenv("OPENROUTER_API_KEY", "")
    monkeypatch.setattr(recruitiq_app, "DB", db_path)
    monkeypatch.setattr(resume_service, "RESUMES_DIR", resumes_dir)
    monkeypatch.setattr(resume_customizer, "SCRATCH_DIR", scratch_dir)
    monkeypatch.setattr(lock_util, "SCRATCH_DIR", scratch_dir)
    monkeypatch.setattr(lock_util, "LOCK_FILE", scratch_dir / ".word_com.lock")
    monkeypatch.setattr(analytics_service, "DATA_DIR", data_dir)

    from modules.email import outreach_service
    monkeypatch.setattr(outreach_service, "ATTACHMENTS_DIR", attachments_dir)

    recruitiq_app._migrated_dbs.clear()
    login_rate_limiter.reset()
    register_rate_limiter.reset()

    with open_connection(db_path) as conn:
        from modules.database_migrations import apply_migrations
        apply_migrations(conn)
        conn.execute(
            """INSERT INTO job_requirements
            (source_key, job_title, required_skills, location, company_name, summary, created_at)
            VALUES ('job-1', 'Senior Java Developer', '["Java", "Spring Boot", "AWS", "Kafka"]', '["Austin, TX"]', 'Acme Tech', 'Need Java + Spring Boot + AWS.', '2026-12-20')"""
        )
        conn.execute(
            """INSERT INTO recruiters
            (recruiter_key, recruiter_name, recruiter_company, recruiter_email, created_at)
            VALUES ('rec-1', 'Alex Recruiter', 'Acme Tech', 'alex@acmetech.com', '2026-12-20')"""
        )
        conn.execute("INSERT INTO job_recruiter_contacts (job_id, recruiter_id) VALUES (1, 1)")
        conn.execute(
            """INSERT INTO business_leads
            (source_key, business_name, business_role, location, qualification_status, created_at)
            VALUES ('lead-1', 'Suncrest Decor', 'BUYER', '["Chicago, IL"]', 'QUALIFIED', '2026-12-20')"""
        )
        conn.execute(
            """INSERT INTO business_contacts
            (contact_key, contact_name, business_name, contact_email, created_at)
            VALUES ('bc-1', 'Sam Buyer', 'Suncrest Decor', 'sam@suncrest.com', '2026-12-20')"""
        )
        conn.execute("INSERT INTO business_lead_contacts (business_lead_id, contact_id) VALUES (1, 1)")
        conn.commit()

    with TestClient(recruitiq_app.app) as client:
        client.post(
            "/api/auth/register",
            json={
                "full_name": "Test Candidate",
                "email": "cand@example.com",
                "password": "StrongPassword2026!",
                "confirm_password": "StrongPassword2026!",
                "accepted_terms": True,
            },
        )
        client.post("/api/auth/login", json={"email": "cand@example.com", "password": "StrongPassword2026!"})
        yield client, data_dir


def test_analytics_report_and_recruitment_resume_customization(customizer_env):
    client, data_dir = customizer_env
    csrf = client.cookies.get("recruitiq_csrf")

    # 1. Word COM lock acquires/releases cleanly
    with lock_util.word_com_lock(timeout_seconds=5.0):
        assert lock_util.LOCK_FILE.exists()
    assert not lock_util.LOCK_FILE.exists()

    # 2. Dark-theme analytics_report.html export works
    rep = client.get("/api/analytics/report")
    assert rep.status_code == 200
    assert "#070b14" in rep.text
    assert "Outreach &amp; Pipeline Intelligence" in rep.text
    assert (data_dir / "analytics_report.html").exists()

    dl = client.get("/api/analytics/report?download=1")
    assert dl.status_code == 200
    assert "analytics_report.html" in dl.headers.get("content-disposition", "")

    # 3. Upload initial DOCX resume
    docx1 = _styled_docx_bytes(
        "Candidate One",
        "Backend engineer building Java services.",
        "Java, SQL, Docker",
    )
    up1 = client.post(
        "/api/resume/upload",
        headers={"X-CSRF-Token": csrf},
        json={"filename": "resume_v1.docx", "data_base64": base64.b64encode(docx1).decode("ascii")},
    )
    assert up1.status_code == 200

    # 4. Select JOB and LEAD, generate drafts for both
    assert client.post("/api/jobs/1/activity", headers={"X-CSRF-Token": csrf}, json={"status": "SELECTED"}).status_code == 200
    assert client.post("/api/leads/1/activity", headers={"X-CSRF-Token": csrf}, json={"status": "SELECTED"}).status_code == 200

    job_draft = client.post(
        "/api/email/drafts/generate",
        headers={"X-CSRF-Token": csrf},
        json={"activity_type": "JOB", "activity_ids": [1], "email_type": "RECRUITER_OUTREACH"},
    ).json()["drafts"][0]
    lead_draft = client.post(
        "/api/email/drafts/generate",
        headers={"X-CSRF-Token": csrf},
        json={"activity_type": "LEAD", "activity_ids": [1], "email_type": "B2B_BUYER_OUTREACH"},
    ).json()["drafts"][0]

    # 5. B2B LEAD draft cannot customize resume
    bad = client.post(f"/api/email/drafts/{lead_draft['draft_id']}/customize-resume", headers={"X-CSRF-Token": csrf})
    assert bad.status_code == 400

    # 6. Recruitment JOB draft customizes resume, preserves run styles, attaches & views it
    cust = client.post(f"/api/email/drafts/{job_draft['draft_id']}/customize-resume", headers={"X-CSRF-Token": csrf})
    assert cust.status_code == 200
    cust_payload = cust.json()
    att_id = cust_payload["attachment"]["attachment_id"]
    assert att_id > 0

    view = client.get(f"/api/email/drafts/{job_draft['draft_id']}/customized-resume/view")
    assert view.status_code == 200
    assert "inline" in view.headers.get("content-disposition", "")

    # Verify style preservation on the generated DOCX bytes (italic + Calibri on summary)
    out_doc = Document(io.BytesIO(view.content))
    all_text = "\n".join(p.text for p in out_doc.paragraphs)
    assert "Candidate One" in all_text
    assert "Spring Boot" in all_text
    sum_para = next(p for p in out_doc.paragraphs if "Backend engineer" in p.text)
    assert sum_para.runs[0].italic is True
    assert sum_para.runs[0].font.name == "Calibri"

    # 7. Replacing resume on /resume invalidates old customized attachment on unsent draft
    docx2 = _styled_docx_bytes(
        "Candidate Two",
        "Cloud architect specializing in Python and Kubernetes.",
        "Python, Kubernetes, Terraform",
    )
    up2 = client.post(
        "/api/resume/upload",
        headers={"X-CSRF-Token": csrf},
        json={"filename": "resume_v2.docx", "data_base64": base64.b64encode(docx2).decode("ascii")},
    )
    assert up2.status_code == 200

    draft_after_swap = client.get(f"/api/email/drafts/{job_draft['draft_id']}").json()
    assert draft_after_swap["customized_resume_attachment_id"] is None
    assert draft_after_swap["attachments"] == []

    # 8. Re-customizing now uses the NEW resume (Candidate Two)
    cust2 = client.post(f"/api/email/drafts/{job_draft['draft_id']}/customize-resume", headers={"X-CSRF-Token": csrf})
    assert cust2.status_code == 200
    view2 = client.get(f"/api/email/drafts/{job_draft['draft_id']}/customized-resume/view")
    out_doc2 = Document(io.BytesIO(view2.content))
    assert "Candidate Two" in "\n".join(p.text for p in out_doc2.paragraphs)

    # 9. Deleting resume on /resume also clears unsent customized attachment
    assert client.delete("/api/resume", headers={"X-CSRF-Token": csrf}).status_code == 200
    draft_after_del = client.get(f"/api/email/drafts/{job_draft['draft_id']}").json()
    assert draft_after_del["customized_resume_attachment_id"] is None
    assert draft_after_del["attachments"] == []
