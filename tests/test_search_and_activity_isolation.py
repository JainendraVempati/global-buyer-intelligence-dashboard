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

    # User 1 selects j1 and views j2; j1 hides by default for User 1, j2 stays visible
    assert (
        c1.post(f"/api/jobs/{j1}/activity", headers={"X-CSRF-Token": csrf1}, json={"status": "SELECTED"}).status_code
        == 200
    )
    assert (
        c1.post(f"/api/jobs/{j2}/activity", headers={"X-CSRF-Token": csrf1}, json={"status": "VIEWED"}).status_code
        == 200
    )

    u1_jobs = c1.get("/api/jobs").json()
    assert [j["id"] for j in u1_jobs] == [j2]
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

    # When User 1 drafts & completes (sends) Python Developer (j2), it is hidden from User 1's future searches
    assert (
        c1.post(f"/api/jobs/{j2}/activity", headers={"X-CSRF-Token": csrf1}, json={"status": "DRAFTED"}).status_code
        == 200
    )
    assert c1.get("/api/jobs?q=Python").json() == []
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
