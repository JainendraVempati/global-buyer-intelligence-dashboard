import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import app as recruitiq_app
from modules.auth.auth_manager import login_rate_limiter, register_rate_limiter
from modules.auth.password_manager import PasswordPolicyError, hash_password, verify_password
from modules.database_manager import connect_database


@pytest.fixture
def client(tmp_path, monkeypatch):
    db_path = tmp_path / "sec_test.db"
    monkeypatch.setenv("RECRUITIQ_DB_PATH", str(db_path))
    monkeypatch.setattr(recruitiq_app, "DB", db_path)
    login_rate_limiter.reset()
    register_rate_limiter.reset()
    with TestClient(recruitiq_app.app) as c:
        yield c, db_path


def test_argon2_hashing_and_password_policy():
    with pytest.raises(PasswordPolicyError):
        hash_password("short123")
    with pytest.raises(PasswordPolicyError):
        hash_password("password1234")

    # Long passphrase without symbols is permitted and never silently truncated
    long_pw = "correct horse battery staple " * 4
    digest = hash_password(long_pw)
    assert digest.startswith("$argon2id$")
    assert verify_password(long_pw, digest) is True
    assert verify_password(long_pw + "x", digest) is False


def test_role_escalation_blocked_and_no_plaintext_password_stored(client):
    c, db_path = client
    pw = "MySecurePassphrase2026"
    res = c.post(
        "/api/auth/register",
        json={
            "full_name": "Attacker",
            "email": "attacker@example.com",
            "password": pw,
            "confirm_password": pw,
            "accepted_terms": True,
            "role": "ADMIN",
        },
    )
    assert res.status_code == 201
    assert res.json()["user"]["role"] == "USER"

    conn = connect_database(db_path)
    try:
        row = conn.execute("SELECT password_hash, role FROM users WHERE email = 'attacker@example.com'").fetchone()
        assert row["role"] == "USER"
        assert row["password_hash"] != pw
        assert row["password_hash"].startswith("$argon2id$")
    finally:
        conn.close()


def test_csrf_required_for_state_changing_cookie_requests(client):
    c, _ = client
    pw = "CsrfPassphrase2026!"
    c.post(
        "/api/auth/register",
        json={
            "full_name": "CSRF User",
            "email": "csrf@example.com",
            "password": pw,
            "confirm_password": pw,
            "accepted_terms": True,
        },
    )
    c.post("/api/auth/login", json={"email": "csrf@example.com", "password": pw})

    # Missing X-CSRF-Token must fail with 403
    no_csrf = c.put("/api/auth/profile", json={"full_name": "Tampered"})
    assert no_csrf.status_code == 403

    # Valid X-CSRF-Token succeeds
    csrf = c.cookies.get("recruitiq_csrf")
    with_csrf = c.put("/api/auth/profile", headers={"X-CSRF-Token": csrf}, json={"full_name": "Safe"})
    assert with_csrf.status_code == 200


def test_login_rate_limiting(client):
    c, _ = client
    for _ in range(10):
        res = c.post("/api/auth/login", json={"email": "nobody@example.com", "password": "wrongpassword123"})
        assert res.status_code == 401
    blocked = c.post("/api/auth/login", json={"email": "nobody@example.com", "password": "wrongpassword123"})
    assert blocked.status_code == 429
