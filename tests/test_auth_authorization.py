import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import app as recruitiq_app
from modules.auth.auth_manager import login_rate_limiter, register_rate_limiter
from modules.database_manager import connect_database


@pytest.fixture
def client_factory(tmp_path, monkeypatch):
    db_path = tmp_path / "authz_test.db"
    monkeypatch.setenv("RECRUITIQ_DB_PATH", str(db_path))
    monkeypatch.setattr(recruitiq_app, "DB", db_path)
    login_rate_limiter.reset()
    register_rate_limiter.reset()

    def make_client():
        return TestClient(recruitiq_app.app)

    return make_client, db_path


def test_unauthenticated_and_inactive_user_rejected(client_factory):
    make_client, db_path = client_factory
    pw = "AuthzPassphrase2026"
    with make_client() as c:
        assert c.get("/api/auth/me").status_code == 401
        assert c.get("/api/auth/sessions").status_code == 401

        c.post(
            "/api/auth/register",
            json={
                "full_name": "Active User",
                "email": "active@example.com",
                "password": pw,
                "confirm_password": pw,
                "accepted_terms": True,
            },
        )
        c.post("/api/auth/login", json={"email": "active@example.com", "password": pw})
        assert c.get("/api/auth/me").status_code == 200

        # Deactivate user in DB; next authenticated request must be rejected
        conn = connect_database(db_path)
        try:
            with conn:
                conn.execute("UPDATE users SET is_active = 0 WHERE email = 'active@example.com'")
        finally:
            conn.close()

        assert c.get("/api/auth/me").status_code == 401


def test_cross_user_session_revocation_denied(client_factory):
    make_client, _ = client_factory
    pw = "IsolationPassphrase2026"
    with make_client() as c1, make_client() as c2:
        for email, name in (("u1@example.com", "User 1"), ("u2@example.com", "User 2")):
            c1.post(
                "/api/auth/register",
                json={
                    "full_name": name,
                    "email": email,
                    "password": pw,
                    "confirm_password": pw,
                    "accepted_terms": True,
                },
            )
        c1.post("/api/auth/login", json={"email": "u1@example.com", "password": pw})
        c2.post("/api/auth/login", json={"email": "u2@example.com", "password": pw})

        u2_sessions = c2.get("/api/auth/sessions").json()["sessions"]
        u2_sid = u2_sessions[0]["session_id"]

        # User 1 attempts to revoke User 2's session -> 404
        csrf1 = c1.cookies.get("recruitiq_csrf")
        deny = c1.delete(f"/api/auth/sessions/{u2_sid}", headers={"X-CSRF-Token": csrf1})
        assert deny.status_code == 404
        assert c2.get("/api/auth/me").status_code == 200
