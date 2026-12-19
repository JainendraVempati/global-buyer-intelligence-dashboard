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
from modules.email import outreach_service
from modules.email.token_crypto import decrypt_credentials


@pytest.fixture
def outreach_env(tmp_path, monkeypatch):
    db_path = tmp_path / "outreach_test.db"
    monkeypatch.setenv("RECRUITIQ_DB_PATH", str(db_path))
    monkeypatch.setattr(recruitiq_app, "DB", db_path)
    recruitiq_app._migrated_dbs.clear()
    login_rate_limiter.reset()
    register_rate_limiter.reset()

    conn = database_manager.connect_database(db_path)
    try:
        with conn:
            lead_with_email, _ = database_manager.insert_business_lead(
                conn,
                {
                    "business_name": "Oak & Loom Home",
                    "business_category": "Home Decor",
                    "business_role": "BUYER",
                    "qualification_status": "QUALIFIED",
                    "contact_person": "Mark Miller",
                    "contact_email": ["mark@oakandloom.example.com"],
                    "country": "USA",
                },
                "url:https://linkedin.com/posts/oak-loom",
            )
            cid = database_manager.insert_business_contact(
                conn,
                {
                    "business_name": "Oak & Loom Home",
                    "contact_person": "Mark Miller",
                    "contact_email": ["mark@oakandloom.example.com"],
                },
            )
            conn.execute(
                "INSERT OR IGNORE INTO business_lead_contacts (business_lead_id, contact_id) VALUES (?, ?)",
                (lead_with_email, cid),
            )
            lead_no_email, _ = database_manager.insert_business_lead(
                conn,
                {
                    "business_name": "No Email Co",
                    "business_category": "Home Decor",
                    "business_role": "BUYER",
                    "qualification_status": "QUALIFIED",
                    "country": "USA",
                },
                "url:https://linkedin.com/posts/no-email",
            )
    finally:
        conn.close()

    with TestClient(recruitiq_app.app) as c1, TestClient(recruitiq_app.app) as c2:
        for c, email, name in ((c1, "sender1@example.com", "Sender 1"), (c2, "sender2@example.com", "Sender 2")):
            c.post(
                "/api/auth/register",
                json={
                    "full_name": name,
                    "email": email,
                    "password": "OutreachPassphrase2026!",
                    "confirm_password": "OutreachPassphrase2026!",
                    "accepted_terms": True,
                    "company_name": "Artisan Exports",
                },
            )
            c.post("/api/auth/login", json={"email": email, "password": "OutreachPassphrase2026!"})
        yield c1, c2, db_path, lead_with_email, lead_no_email


def test_full_outreach_lifecycle_approval_idempotency_and_reply_cancellation(outreach_env, monkeypatch):
    c1, c2, db_path, lead_with_email, lead_no_email = outreach_env
    csrf1 = c1.cookies.get("recruitiq_csrf")

    # Select both leads for User 1
    act_ok = c1.post(
        f"/api/leads/{lead_with_email}/activity",
        headers={"X-CSRF-Token": csrf1},
        json={"status": "SELECTED"},
    ).json()["activity"]["activity_id"]
    act_missing = c1.post(
        f"/api/leads/{lead_no_email}/activity",
        headers={"X-CSRF-Token": csrf1},
        json={"status": "SELECTED"},
    ).json()["activity"]["activity_id"]

    # Generate drafts: one succeeds, one returns MISSING_EMAIL without fabricating an address
    gen = c1.post(
        "/api/email/drafts/generate",
        headers={"X-CSRF-Token": csrf1},
        json={
            "activity_type": "LEAD",
            "activity_ids": [act_ok, act_missing],
            "email_type": "B2B_BUYER_OUTREACH",
        },
    )
    assert gen.status_code == 200
    gen_data = gen.json()
    assert len(gen_data["drafts"]) == 1
    assert len(gen_data["missing_email"]) == 1
    assert gen_data["missing_email"][0]["status"] == "MISSING_EMAIL"
    draft_id = gen_data["drafts"][0]["draft_id"]

    # Cross-user draft access is denied (404)
    assert c2.get(f"/api/email/drafts/{draft_id}").status_code == 404

    # Edit draft and connect encrypted Gmail account for User 1
    upd = c1.put(
        f"/api/email/drafts/{draft_id}",
        headers={"X-CSRF-Token": csrf1},
        json={"subject": "Edited Home Decor Intro"},
    )
    assert upd.status_code == 200
    assert upd.json()["draft"]["draft_stage"] == "EDITED"

    conn = database_manager.connect_database(db_path)
    try:
        with conn:
            u1_id = conn.execute("SELECT user_id FROM users WHERE email = 'sender1@example.com'").fetchone()[0]
            acc = outreach_service.save_connected_gmail_account(
                conn,
                user_id=u1_id,
                email_address="sender1@gmail.com",
                credentials={"access_token": "tok-123", "refresh_token": "ref-secret-xyz"},
            )
            raw_enc = conn.execute(
                "SELECT encrypted_credentials FROM user_email_accounts WHERE account_id = ?",
                (acc["account_id"],),
            ).fetchone()[0]
            assert "ref-secret-xyz" not in raw_enc
            assert decrypt_credentials(raw_enc)["refresh_token"] == "ref-secret-xyz"
    finally:
        conn.close()

    # Unapproved draft cannot be sent
    send_unapproved = c1.post(
        f"/api/email/drafts/{draft_id}/send",
        headers={"X-CSRF-Token": csrf1},
        json={"account_id": acc["account_id"]},
    )
    assert send_unapproved.status_code == 400

    # Approve draft
    assert (
        c1.post(f"/api/email/drafts/{draft_id}/approve", headers={"X-CSRF-Token": csrf1}).status_code == 200
    )

    # Mock Gmail send and verify idempotent sending (second send does not duplicate)
    send_calls = []

    def fake_gmail_send(**kwargs):
        send_calls.append(kwargs)
        return {"provider_message_id": "gmail-msg-1", "provider_thread_id": "gmail-thr-1"}

    monkeypatch.setattr(outreach_service, "send_gmail_message", fake_gmail_send)

    s1 = c1.post(
        f"/api/email/drafts/{draft_id}/send",
        headers={"X-CSRF-Token": csrf1},
        json={"account_id": acc["account_id"], "idempotency_key": "idem-1"},
    )
    assert s1.status_code == 200
    assert s1.json()["already_sent"] is False
    outreach_id = s1.json()["outreach"]["outreach_id"]

    s2 = c1.post(
        f"/api/email/drafts/{draft_id}/send",
        headers={"X-CSRF-Token": csrf1},
        json={"account_id": acc["account_id"], "idempotency_key": "idem-1"},
    )
    assert s2.status_code == 200
    assert s2.json()["already_sent"] is True
    assert len(send_calls) == 1

    # Verify Day-4 follow-up was scheduled
    followups = c1.get("/api/email/followups").json()["items"]
    assert len(followups) == 1
    assert followups[0]["status"] == "PENDING"

    # Out-of-office reply must NOT cancel pending follow-ups
    ooo = c1.post(
        "/api/email/replies/record",
        headers={"X-CSRF-Token": csrf1},
        json={
            "outreach_id": outreach_id,
            "provider_message_id": "reply-ooo-1",
            "subject": "Auto-Reply: Out of Office",
            "reply_text": "I am out of office until Monday.",
        },
    )
    assert ooo.status_code == 200
    assert ooo.json()["classification"]["category"] == "OUT_OF_OFFICE"
    assert c1.get("/api/email/followups").json()["items"][0]["status"] == "PENDING"

    # Genuine reply cancels pending follow-ups automatically
    genuine = c1.post(
        "/api/email/replies/record",
        headers={"X-CSRF-Token": csrf1},
        json={
            "outreach_id": outreach_id,
            "provider_message_id": "reply-real-1",
            "subject": "Re: Edited Home Decor Intro",
            "reply_text": "Yes, interested! Please send catalog and pricing.",
        },
    )
    assert genuine.status_code == 200
    assert genuine.json()["classification"]["category"] == "INTERESTED"
    assert c1.get("/api/email/followups").json()["items"][0]["status"] == "CANCELLED"


def test_expired_gmail_token_refreshes_on_401_and_retries(outreach_env, monkeypatch):
    import httpx

    c1, _, db_path, lead_with_email, _ = outreach_env
    csrf1 = c1.cookies.get("recruitiq_csrf")

    act_id = c1.post(
        f"/api/leads/{lead_with_email}/activity",
        headers={"X-CSRF-Token": csrf1},
        json={"status": "SELECTED"},
    ).json()["activity"]["activity_id"]
    draft_id = c1.post(
        "/api/email/drafts/generate",
        headers={"X-CSRF-Token": csrf1},
        json={"activity_type": "LEAD", "activity_ids": [act_id], "email_type": "B2B_BUYER_OUTREACH"},
    ).json()["drafts"][0]["draft_id"]
    assert c1.post(f"/api/email/drafts/{draft_id}/approve", headers={"X-CSRF-Token": csrf1}).status_code == 200

    conn = database_manager.connect_database(db_path)
    try:
        with conn:
            u1_id = conn.execute("SELECT user_id FROM users WHERE email = 'sender1@example.com'").fetchone()[0]
            acc = outreach_service.save_connected_gmail_account(
                conn,
                user_id=u1_id,
                email_address="sender1@gmail.com",
                credentials={"access_token": "expired-tok", "refresh_token": "valid-refresh-tok"},
            )
    finally:
        conn.close()

    tokens_used = []

    def fake_refresh(refresh_token):
        assert refresh_token == "valid-refresh-tok"
        return {"access_token": "fresh-tok-456", "expires_in": 3600}

    def fake_send(**kwargs):
        tokens_used.append(kwargs["access_token"])
        if kwargs["access_token"] == "expired-tok":
            req = httpx.Request("POST", "https://gmail.googleapis.com/gmail/v1/users/me/messages/send")
            resp = httpx.Response(401, request=req)
            raise httpx.HTTPStatusError("401 Unauthorized", request=req, response=resp)
        return {"provider_message_id": "msg-refreshed", "provider_thread_id": "thr-refreshed"}

    monkeypatch.setattr(outreach_service, "refresh_access_token", fake_refresh)
    monkeypatch.setattr(outreach_service, "send_gmail_message", fake_send)

    res = c1.post(
        f"/api/email/drafts/{draft_id}/send",
        headers={"X-CSRF-Token": csrf1},
        json={"account_id": acc["account_id"]},
    )
    assert res.status_code == 200
    assert res.json()["outreach"]["provider_message_id"] == "msg-refreshed"
    assert tokens_used == ["expired-tok", "fresh-tok-456"]

    conn = database_manager.connect_database(db_path)
    try:
        enc = conn.execute(
            "SELECT encrypted_credentials FROM user_email_accounts WHERE account_id = ?",
            (acc["account_id"],),
        ).fetchone()[0]
        saved = decrypt_credentials(enc)
        assert saved["access_token"] == "fresh-tok-456"
        assert saved["refresh_token"] == "valid-refresh-tok"
        assert "expires_at" in saved
    finally:
        conn.close()
