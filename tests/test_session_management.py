import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import app as recruitiq_app
from modules.auth.auth_manager import login_rate_limiter, register_rate_limiter
from modules.auth.session_manager import hash_token
from modules.database_manager import connect_database


@pytest.fixture
def client_factory(tmp_path, monkeypatch):
    db_path = tmp_path / "sess_test.db"
    monkeypatch.setenv("RECRUITIQ_DB_PATH", str(db_path))
    monkeypatch.setattr(recruitiq_app, "DB", db_path)
    login_rate_limiter.reset()
    register_rate_limiter.reset()

    def make_client():
        return TestClient(recruitiq_app.app)

    return make_client, db_path


def test_session_token_hashed_in_db_and_cookie_httponly(client_factory):
    make_client, db_path = client_factory
    pw = "SessionPassphrase2026"
    with make_client() as c:
        c.post(
            "/api/auth/register",
            json={
                "full_name": "Sess User",
                "email": "sess@example.com",
                "password": pw,
                "confirm_password": pw,
                "accepted_terms": True,
            },
        )
        login_res = c.post("/api/auth/login", json={"email": "sess@example.com", "password": pw})
        assert login_res.status_code == 200
        raw_cookie = c.cookies.get("recruitiq_session")
        assert raw_cookie
        set_cookie_header = login_res.headers.get("set-cookie", "")
        assert "HttpOnly" in set_cookie_header or "httponly" in set_cookie_header.lower()

        conn = connect_database(db_path)
        try:
            row = conn.execute("SELECT token_hash FROM user_sessions").fetchone()
            assert row["token_hash"] != raw_cookie
            assert row["token_hash"] == hash_token(raw_cookie)
        finally:
            conn.close()


def test_logout_revokes_only_current_session_while_logout_all_revokes_all(client_factory):
    make_client, _ = client_factory
    pw = "MultiDevicePass2026"
    with make_client() as c1, make_client() as c2:
        c1.post(
            "/api/auth/register",
            json={
                "full_name": "Multi User",
                "email": "multi@example.com",
                "password": pw,
                "confirm_password": pw,
                "accepted_terms": True,
            },
        )
        c1.post("/api/auth/login", json={"email": "multi@example.com", "password": pw})
        c2.post("/api/auth/login", json={"email": "multi@example.com", "password": pw})

        sessions = c1.get("/api/auth/sessions").json()["sessions"]
        assert len(sessions) == 2
        assert all("token_hash" not in s for s in sessions)

        # Logout device 1; device 2 must remain active
        csrf1 = c1.cookies.get("recruitiq_csrf")
        assert c1.post("/api/auth/logout", headers={"X-CSRF-Token": csrf1}).status_code == 200
        assert c1.get("/api/auth/me").status_code == 401
        assert c2.get("/api/auth/me").status_code == 200

        # Log device 1 back in, then logout-all from device 2
        c1.post("/api/auth/login", json={"email": "multi@example.com", "password": pw})
        csrf2 = c2.cookies.get("recruitiq_csrf")
        assert c2.post("/api/auth/logout-all", headers={"X-CSRF-Token": csrf2}).status_code == 200
        assert c1.get("/api/auth/me").status_code == 401
        assert c2.get("/api/auth/me").status_code == 401


def test_expired_and_invalid_sessions_rejected(client_factory):
    make_client, db_path = client_factory
    pw = "ExpiryPassphrase2026"
    with make_client() as c:
        c.post(
            "/api/auth/register",
            json={
                "full_name": "Exp User",
                "email": "exp@example.com",
                "password": pw,
                "confirm_password": pw,
                "accepted_terms": True,
            },
        )
        c.post("/api/auth/login", json={"email": "exp@example.com", "password": pw})
        assert c.get("/api/auth/me").status_code == 200

        conn = connect_database(db_path)
        try:
            with conn:
                conn.execute("UPDATE user_sessions SET expires_at = datetime('now', '-1 day')")
        finally:
            conn.close()

        assert c.get("/api/auth/me").status_code == 401

        c.cookies.set("recruitiq_session", "forged-invalid-token")
        assert c.get("/api/auth/me").status_code == 401
