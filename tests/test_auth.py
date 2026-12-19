import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import app as recruitiq_app
from modules.auth.auth_manager import (
    create_security_token,
    login_rate_limiter,
    register_rate_limiter,
    reset_rate_limiter,
    start_password_reset,
)
from modules.database_manager import connect_database


@pytest.fixture
def client(tmp_path, monkeypatch):
    db_path = tmp_path / "auth_test.db"
    monkeypatch.setenv("RECRUITIQ_DB_PATH", str(db_path))
    monkeypatch.setattr(recruitiq_app, "DB", db_path)
    login_rate_limiter.reset()
    register_rate_limiter.reset()
    reset_rate_limiter.reset()
    with TestClient(recruitiq_app.app) as c:
        yield c, db_path


def _register_and_login(c: TestClient, email: str = "jane@example.com", password: str = "CorrectHorseBattery2026!"):
    reg = c.post(
        "/api/auth/register",
        json={
            "full_name": "Jane Doe",
            "email": email,
            "password": password,
            "confirm_password": password,
            "accepted_terms": True,
            "phone": "+1-555-0100",
            "company_name": "Acme Staffing",
        },
    )
    assert reg.status_code == 201, reg.text
    login = c.post("/api/auth/login", json={"email": email, "password": password})
    assert login.status_code == 200, login.text
    return login.json()["user"]


def test_registration_validation_and_duplicate_email(client):
    c, _ = client

    # Missing terms
    r1 = c.post(
        "/api/auth/register",
        json={
            "full_name": "Test User",
            "email": "test@example.com",
            "password": "StrongPassphrase2026",
            "confirm_password": "StrongPassphrase2026",
            "accepted_terms": False,
        },
    )
    assert r1.status_code == 400

    # Password mismatch
    r2 = c.post(
        "/api/auth/register",
        json={
            "full_name": "Test User",
            "email": "test@example.com",
            "password": "StrongPassphrase2026",
            "confirm_password": "DifferentPassphrase2026",
            "accepted_terms": True,
        },
    )
    assert r2.status_code == 400

    # Invalid email
    r3 = c.post(
        "/api/auth/register",
        json={
            "full_name": "Test User",
            "email": "not-an-email",
            "password": "StrongPassphrase2026",
            "confirm_password": "StrongPassphrase2026",
            "accepted_terms": True,
        },
    )
    assert r3.status_code == 400

    # Valid registration
    r4 = c.post(
        "/api/auth/register",
        json={
            "full_name": "Test User",
            "email": "Test@Example.com",
            "password": "StrongPassphrase2026",
            "confirm_password": "StrongPassphrase2026",
            "accepted_terms": True,
        },
    )
    assert r4.status_code == 201
    assert r4.json()["user"]["email"] == "test@example.com"

    # Duplicate email (case-insensitive)
    r5 = c.post(
        "/api/auth/register",
        json={
            "full_name": "Test User 2",
            "email": "test@example.com",
            "password": "StrongPassphrase2026",
            "confirm_password": "StrongPassphrase2026",
            "accepted_terms": True,
        },
    )
    assert r5.status_code == 409


def test_login_me_and_profile_update(client):
    c, _ = client
    _register_and_login(c)

    me = c.get("/api/auth/me")
    assert me.status_code == 200
    data = me.json()
    assert data["email"] == "jane@example.com"
    assert data["company_name"] == "Acme Staffing"
    assert "password_hash" not in data

    csrf = c.cookies.get("recruitiq_csrf")
    upd = c.put(
        "/api/auth/profile",
        headers={"X-CSRF-Token": csrf},
        json={
            "full_name": "Jane Updated",
            "designation": "Lead Recruiter",
            "location": "Austin, TX",
        },
    )
    assert upd.status_code == 200
    assert upd.json()["user"]["full_name"] == "Jane Updated"
    assert upd.json()["user"]["designation"] == "Lead Recruiter"
    assert upd.json()["user"]["location"] == "Austin, TX"


def test_login_generic_errors_for_bad_password_and_unknown_email(client):
    c, _ = client
    _register_and_login(c, email="known@example.com", password="ValidPassphrase2026!")

    bad_pw = c.post("/api/auth/login", json={"email": "known@example.com", "password": "WrongPassword123"})
    unknown = c.post("/api/auth/login", json={"email": "nobody@example.com", "password": "WrongPassword123"})
    assert bad_pw.status_code == 401
    assert unknown.status_code == 401
    assert bad_pw.json()["detail"] == unknown.json()["detail"] == "Invalid email or password"


def test_change_password_reset_and_verify_email(client):
    c, db_path = client
    user = _register_and_login(c, email="reset@example.com", password="InitialPassphrase2026")
    csrf = c.cookies.get("recruitiq_csrf")

    chg = c.post(
        "/api/auth/change-password",
        headers={"X-CSRF-Token": csrf},
        json={
            "current_password": "InitialPassphrase2026",
            "new_password": "RotatedPassphrase2026",
            "confirm_password": "RotatedPassphrase2026",
        },
    )
    assert chg.status_code == 200

    # Verify email and password reset tokens
    conn = connect_database(db_path)
    try:
        with conn:
            verify_tok = create_security_token(conn, user["user_id"], "EMAIL_VERIFICATION")
            reset_tok = start_password_reset(conn, "reset@example.com")
    finally:
        conn.close()

    v_res = c.post("/api/auth/verify-email", json={"token": verify_tok})
    assert v_res.status_code == 200

    r_res = c.post(
        "/api/auth/reset-password",
        json={
            "token": reset_tok,
            "new_password": "FinalResetPassphrase2026",
            "confirm_password": "FinalResetPassphrase2026",
        },
    )
    assert r_res.status_code == 200

    # Old session should be revoked after password reset
    assert c.get("/api/auth/me").status_code == 401

    # New password works
    relogin = c.post("/api/auth/login", json={"email": "reset@example.com", "password": "FinalResetPassphrase2026"})
    assert relogin.status_code == 200


def test_auth_frontend_routes_served(client):
    c, _ = client
    assert c.get("/login").status_code == 200
    assert c.get("/register").status_code == 200
