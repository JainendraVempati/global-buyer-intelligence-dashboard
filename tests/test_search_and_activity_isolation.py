import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import app as recruitiq_app
from modules import database_manager
from modules.auth.auth_manager import login_rate_limiter, register_rate_limiter


@pytest.fixture
def two_user_clients(tmp_path, monkeypatch):
    db_path = tmp_path / "phase5_6.db"
    monkeypatch.setenv("RECRUITIQ_DB_PATH", str(db_path))
    monkeypatch.setattr(recruitiq_app, "DB", db_path)
    recruitiq_app._migrated_dbs.clear()
    login_rate_limiter.reset()
    register_rate_limiter.reset()

    conn = database_manager.connect_database(db_path)
    try:
        with conn:
            j1 = database_manager.insert_job(
                conn,
                {"job_title": "Java Developer C2C", "country": "USA", "summary": "Java role 1"},
                "url:https://linkedin.com/posts/j1",
            )
            j2 = database_manager.insert_job(
                conn,
                {"job_title": "Python Developer W2", "country": "USA", "summary": "Python role 2"},
                "url:https://linkedin.com/posts/j2",
            )
            l1, _ = database_manager.insert_business_lead(
                conn,
                {
                    "business_name": "Alpha Decor Retail",
                    "business_role": "BUYER",
                    "qualification_status": "QUALIFIED",
                    "country": "USA",
                },
                "url:https://linkedin.com/posts/l1",
            )
            l2, _ = database_manager.insert_business_lead(
                conn,
                {
                    "business_name": "Beta Furniture Wholesale",
                    "business_role": "BUYER",
                    "qualification_status": "QUALIFIED",
                    "country": "USA",
                },
                "url:https://linkedin.com/posts/l2",
            )
    finally:
        conn.close()

    with TestClient(recruitiq_app.app) as c1, TestClient(recruitiq_app.app) as c2:
        for c, email, name in ((c1, "u1@example.com", "User 1"), (c2, "u2@example.com", "User 2")):
            c.post(
                "/api/auth/register",
                json={
                    "full_name": name,
                    "email": email,
                    "password": "SearchPassphrase2026!",
                    "confirm_password": "SearchPassphrase2026!",
                    "accepted_terms": True,
                },
            )
            c.post("/api/auth/login", json={"email": email, "password": "SearchPassphrase2026!"})
        yield c1, c2, j1, j2, l1, l2


def test_search_history_and_personalized_filtering_isolated(two_user_clients, monkeypatch):
    c1, c2, j1, j2, l1, l2 = two_user_clients
    csrf1 = c1.cookies.get("recruitiq_csrf")

    # Avoid spawning background LinkedIn pipeline in unit test
    monkeypatch.setattr(recruitiq_app, "run_pipeline", lambda *a, **kw: None)

    s1 = c1.post(
        "/api/search",
        headers={"X-CSRF-Token": csrf1},
        json={"query": "Java Developers C2C USA", "run_linkedin": False, "mode_hint": "RECRUITMENT"},
    )
    assert s1.status_code == 200
    assert s1.json()["search_id"] > 0

    assert len(c1.get("/api/search-history").json()["items"]) == 1
    assert len(c2.get("/api/search-history").json()["items"]) == 0

    # User 1 selects j1 and views j2; both remain visible until an email is actually SENT
    assert (
        c1.post(f"/api/jobs/{j1}/activity", headers={"X-CSRF-Token": csrf1}, json={"status": "SELECTED"}).status_code
        == 200
    )
    assert (
        c1.post(f"/api/jobs/{j2}/activity", headers={"X-CSRF-Token": csrf1}, json={"status": "VIEWED"}).status_code
        == 200
    )

    u1_jobs = c1.get("/api/jobs").json()
    assert {j["id"] for j in u1_jobs} == {j1, j2}
    assert len(c1.get("/api/jobs?include_processed=true").json()) == 2

    # User 2 still sees both j1 and j2
    u2_jobs = c2.get("/api/jobs").json()
    assert {j["id"] for j in u2_jobs} == {j1, j2}

    # User 1 dismisses l1 -> hidden for User 1, visible for User 2
    assert (
        c1.post(f"/api/leads/{l1}/activity", headers={"X-CSRF-Token": csrf1}, json={"status": "DISMISSED"}).status_code
        == 200
    )
    assert [l["id"] for l in c1.get("/api/leads").json()["items"]] == [l2]
    assert {l["id"] for l in c2.get("/api/leads").json()["items"]} == {l1, l2}

    # My Activity shows User 1's processed records only
    act1 = c1.get("/api/activity").json()
    act2 = c2.get("/api/activity").json()
    assert len(act1["jobs"]) == 2
    assert len(act1["leads"]) == 1
    assert len(act2["jobs"]) == 0
    assert len(act2["leads"]) == 0
    assert act1["summary"]["selected"] == 1
    assert act1["summary"]["completed"] == 0
    assert act2["summary"]["total"] == 0

    # When User 1 drafts Python Developer (j2), it stays visible; once SENT, it is hidden from User 1's future searches
    assert (
        c1.post(f"/api/jobs/{j2}/activity", headers={"X-CSRF-Token": csrf1}, json={"status": "DRAFTED"}).status_code
        == 200
    )
    assert [j["id"] for j in c1.get("/api/jobs?q=Python").json()] == [j2]
    assert [j["id"] for j in c2.get("/api/jobs?q=Python").json()] == [j2]

    assert (
        c1.post(f"/api/jobs/{j2}/activity", headers={"X-CSRF-Token": csrf1}, json={"status": "SENT"}).status_code
        == 200
    )
    assert c1.get("/api/jobs?q=Python").json() == []
    assert [j["id"] for j in c2.get("/api/jobs?q=Python").json()] == [j2]

    act1_after = c1.get("/api/activity").json()
    assert act1_after["summary"]["sent"] == 1
    assert act1_after["summary"]["completed"] == 1
    assert c2.get("/api/activity").json()["summary"]["total"] == 0


def test_api_jobs_strict_query_and_country_filtering(two_user_clients):
    c1, _, j1, j2, _, _ = two_user_clients
    # j1 is Java in USA, j2 is Python in India (from fixture) or let's insert an India Python job & Japan Python job
    with recruitiq_app.db_conn() as conn:
        with conn:
            conn.execute(
                """INSERT INTO job_requirements (source_key, job_title, required_skills, location, country, created_at)
                VALUES ('url:india_py', 'Python Full Stack Developer', '["Python", "Django"]', '["Bengaluru, India"]', 'India', '2026-12-20T00:00:00Z')"""
            )
            conn.execute(
                """INSERT INTO job_requirements (source_key, job_title, required_skills, location, country, created_at)
                VALUES ('url:japan_py', 'Python Full Stack Developer', '["Python", "FastAPI"]', '["Tokyo, Japan"]', 'Japan', '2026-12-20T00:00:00Z')"""
            )
            conn.execute(
                """INSERT INTO job_requirements (source_key, job_title, required_skills, location, country, created_at)
                VALUES ('url:india_java', 'Java Full Stack Developer', '["Java", "Spring"]', '["Pune, India"]', 'India', '2026-12-20T00:00:00Z')"""
            )

    res = c1.get("/api/jobs?q=Python Full Stack Developers in India").json()
    titles_countries = [(r["job_title"], r["country"]) for r in res]
    assert titles_countries == [("Python Full Stack Developer", "India")]


def test_normalize_url_strips_tracking_query_params():
    u1 = database_manager.make_source_key({"post_url": "https://www.linkedin.com/posts/abc-123/?utm_source=share&rcm=xyz"})
    u2 = database_manager.make_source_key({"post_url": "https://www.linkedin.com/posts/abc-123"})
    assert u1 == u2


def test_api_leads_accented_query_and_role_words(two_user_clients):
    c1, _, _, _, _, _ = two_user_clients
    with recruitiq_app.db_conn() as conn:
        with conn:
            conn.execute(
                """INSERT INTO business_leads (
                    source_key, business_name, business_category, business_type,
                    business_role, lead_classification, qualification_status,
                    products, location, country, created_at
                ) VALUES (
                    'url:usa_decor', 'Avenue Home Living', 'Home Decor', 'Retailer',
                    'BUYER', 'RETAILER', 'QUALIFIED',
                    '["Accent Furniture", "Lighting"]', '["Chicago, USA"]', 'USA', '2026-12-20T00:00:00Z'
                )"""
            )
    res = c1.get(
        "/api/leads?q=Home%20D%C3%A9cor%20Retailers%2C%20Wholesalers%2C%20Importers%20and%20Purchasing%20Managers%20in%20USA"
    ).json()
    names = [item["business_name"] for item in res["items"]]
    assert "Avenue Home Living" in names
