import base64
import email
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
from modules.email import gmail_service, outreach_service


@pytest.fixture
def notif_env(tmp_path, monkeypatch):
    db_path = tmp_path / "notif_test.db"
    att_dir = tmp_path / "attachments"
    monkeypatch.setenv("RECRUITIQ_DB_PATH", str(db_path))
    monkeypatch.setattr(recruitiq_app, "DB", db_path)
    monkeypatch.setattr(outreach_service, "ATTACHMENTS_DIR", att_dir)
    recruitiq_app._migrated_dbs.clear()
    login_rate_limiter.reset()
    register_rate_limiter.reset()

    conn = database_manager.connect_database(db_path)
    try:
        with conn:
            lead_id, _ = database_manager.insert_business_lead(
                conn,
                {
                    "business_name": "Cedar & Stone",
                    "business_category": "Home Decor",
                    "business_role": "BUYER",
                    "qualification_status": "QUALIFIED",
                    "contact_person": "Alice Morgan",
                    "contact_email": ["alice@cedarstone.example.com"],
                    "country": "USA",
                },
                "url:https://linkedin.com/posts/cedar-stone",
            )
            cid = database_manager.insert_business_contact(
                conn,
                {
                    "business_name": "Cedar & Stone",
                    "contact_person": "Alice Morgan",
                    "contact_email": ["alice@cedarstone.example.com"],
                },
            )
            conn.execute(
                "INSERT OR IGNORE INTO business_lead_contacts (business_lead_id, contact_id) VALUES (?, ?)",
                (lead_id, cid),
            )
    finally:
        conn.close()

    with TestClient(recruitiq_app.app) as client:
        client.post(
            "/api/auth/register",
            json={
                "full_name": "Test Sender",
                "email": "testsender@example.com",
                "password": "StrongPassword2026!",
                "confirm_password": "StrongPassword2026!",
                "accepted_terms": True,
                "company_name": "Craft Co",
            },
        )
        client.post(
            "/api/auth/login",
            json={"email": "testsender@example.com", "password": "StrongPassword2026!"},
        )
        yield client, db_path, lead_id


def test_attachments_upload_list_delete_and_send(notif_env, monkeypatch):
    client, db_path, lead_id = notif_env
    csrf = client.cookies.get("recruitiq_csrf")

    monkeypatch.setattr(
        outreach_service,
        "generate_personalized_email",
        lambda **kwargs: {
            "subject": "Catalog for Cedar & Stone",
            "body": "Hello Alice, please see our attached catalog.",
            "personalization_reason": "test",
            "confidence": 0.9,
        },
    )

    act_id = client.post(
        f"/api/leads/{lead_id}/activity",
        headers={"X-CSRF-Token": csrf},
        json={"status": "SELECTED"},
    ).json()["activity"]["activity_id"]

    draft_id = client.post(
        "/api/email/drafts/generate",
        headers={"X-CSRF-Token": csrf},
        json={"activity_type": "LEAD", "activity_ids": [act_id], "email_type": "B2B_BUYER_OUTREACH"},
    ).json()["drafts"][0]["draft_id"]

    # Attach an image
    png_bytes = b"\x89PNG\r\n\x1a\nfakeimagebytes"
    img_res = client.post(
        f"/api/email/drafts/{draft_id}/attachments",
        headers={"X-CSRF-Token": csrf},
        json={
            "filename": "product_photo.png",
            "content_type": "image/png",
            "data_base64": base64.b64encode(png_bytes).decode("ascii"),
            "attachment_kind": "IMAGE",
        },
    )
    assert img_res.status_code == 200
    img_att = img_res.json()["attachment"]
    assert img_att["attachment_kind"] == "IMAGE"
    assert img_att["filename"] == "product_photo.png"

    # Attach a PDF document
    pdf_bytes = b"%PDF-1.4\n%fake pdf content"
    pdf_res = client.post(
        f"/api/email/drafts/{draft_id}/attachments",
        headers={"X-CSRF-Token": csrf},
        json={
            "filename": "catalog.pdf",
            "content_type": "application/pdf",
            "data_base64": base64.b64encode(pdf_bytes).decode("ascii"),
            "attachment_kind": "FILE",
        },
    )
    assert pdf_res.status_code == 200
    pdf_att = pdf_res.json()["attachment"]
    assert pdf_att["attachment_kind"] == "FILE"

    # Attach and remove a temporary doc
    tmp_res = client.post(
        f"/api/email/drafts/{draft_id}/attachments",
        headers={"X-CSRF-Token": csrf},
        json={
            "filename": "notes.txt",
            "content_type": "text/plain",
            "data_base64": base64.b64encode(b"temp").decode("ascii"),
            "attachment_kind": "FILE",
        },
    )
    tmp_att_id = tmp_res.json()["attachment"]["attachment_id"]
    del_res = client.delete(
        f"/api/email/drafts/{draft_id}/attachments/{tmp_att_id}",
        headers={"X-CSRF-Token": csrf},
    )
    assert del_res.status_code == 200

    # List should contain exactly the image and PDF
    listed = client.get(f"/api/email/drafts/{draft_id}/attachments").json()["items"]
    assert [a["filename"] for a in listed] == ["product_photo.png", "catalog.pdf"]

    # Approve and send via mocked Gmail sender capturing attachments
    assert client.post(f"/api/email/drafts/{draft_id}/approve", headers={"X-CSRF-Token": csrf}).status_code == 200

    captured = {}

    def fake_sender(**kwargs):
        captured.update(kwargs)
        return {"provider_message_id": "msg-sent-1", "provider_thread_id": "thr-1"}

    conn = database_manager.connect_database(db_path)
    try:
        user_id = conn.execute("SELECT user_id FROM users WHERE email = 'testsender@example.com'").fetchone()[0]
        with conn:
            acc = outreach_service.save_connected_gmail_account(
                conn,
                user_id=user_id,
                email_address="testsender@gmail.com",
                credentials={"access_token": "tok-abc"},
            )
            outreach_service.send_approved_draft(
                conn,
                user_id=user_id,
                draft_id=draft_id,
                account_id=acc["account_id"],
                sender_fn=fake_sender,
            )
    finally:
        conn.close()

    assert len(captured["attachments"]) == 2
    assert {a["filename"] for a in captured["attachments"]} == {"product_photo.png", "catalog.pdf"}

    # Attaching after SENT must be blocked
    blocked = client.post(
        f"/api/email/drafts/{draft_id}/attachments",
        headers={"X-CSRF-Token": csrf},
        json={
            "filename": "late.pdf",
            "content_type": "application/pdf",
            "data_base64": base64.b64encode(b"late").decode("ascii"),
            "attachment_kind": "FILE",
        },
    )
    assert blocked.status_code == 400

    # No replies yet -> notifications MUST show recipient name with "No response"
    notif = client.get("/api/email/notifications").json()
    assert notif["mode"] == "NO_RESPONSE"
    assert notif["replied_count"] == 0
    assert len(notif["no_response"]) == 1
    assert notif["no_response"][0]["recipient_name"] == "Alice Morgan"
    assert notif["no_response"][0]["caption"] == "No response"

    # Sync a mocked Gmail reply from Alice
    reply_body_b64 = base64.urlsafe_b64encode(b"Yes, please send wholesale pricing!").decode("ascii")

    def fake_fetch_thread(**kwargs):
        return [
            {
                "id": "msg-sent-1",
                "threadId": "thr-1",
                "payload": {
                    "headers": [{"name": "From", "value": "testsender@gmail.com"}],
                },
            },
            {
                "id": "msg-reply-1",
                "threadId": "thr-1",
                "snippet": "Yes, please send wholesale pricing!",
                "payload": {
                    "headers": [
                        {"name": "From", "value": "Alice Morgan <alice@cedarstone.example.com>"},
                        {"name": "Subject", "value": "Re: Catalog for Cedar & Stone"},
                    ],
                    "mimeType": "text/plain",
                    "body": {"data": reply_body_b64},
                },
            },
        ]

    monkeypatch.setattr(outreach_service, "classify_reply", lambda **kwargs: {"category": "INTERESTED", "next_action": "Reply", "confidence": 0.95})

    conn = database_manager.connect_database(db_path)
    try:
        user_id = conn.execute("SELECT user_id FROM users WHERE email = 'testsender@example.com'").fetchone()[0]
        with conn:
            sync_res = outreach_service.sync_gmail_replies(
                conn,
                user_id=user_id,
                fetch_thread_fn=fake_fetch_thread,
            )
    finally:
        conn.close()

    assert sync_res["checked_threads"] == 1
    assert sync_res["new_replies"] == 1

    # Now notifications MUST switch to REPLIES mode and show the replied email
    notif2 = client.get("/api/email/notifications").json()
    assert notif2["mode"] == "REPLIES"
    assert notif2["replied_count"] == 1
    assert notif2["unread_count"] == 1
    assert notif2["replied"][0]["recipient_name"] == "Alice Morgan"
    assert "wholesale pricing" in notif2["replied"][0]["reply_snippet"]

    # Mark reply as read
    rid = notif2["replied"][0]["reply_id"]
    assert client.post(f"/api/email/notifications/{rid}/read", headers={"X-CSRF-Token": csrf}).status_code == 200
    notif3 = client.get("/api/email/notifications").json()
    assert notif3["unread_count"] == 0


def test_gmail_service_builds_multipart_attachments(monkeypatch):
    sent_payload = {}

    class DummyResponse:
        def raise_for_status(self):
            pass

        def json(self):
            return {"id": "g-1", "threadId": "t-1"}

    class DummyClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def post(self, url, headers=None, json=None):
            sent_payload.update(json)
            return DummyResponse()

    monkeypatch.setattr(gmail_service.httpx, "Client", DummyClient)

    res = gmail_service.send_gmail_message(
        access_token="tok",
        sender_email="me@example.com",
        recipient_email="you@example.com",
        subject="With Attachments",
        body="Hello!",
        attachments=[
            {"filename": "photo.png", "content_type": "image/png", "data": b"\x89PNGdata"},
            {"filename": "brochure.pdf", "content_type": "application/pdf", "data": b"%PDF-1.4"},
        ],
    )
    assert res["provider_message_id"] == "g-1"
    raw_bytes = base64.urlsafe_b64decode(sent_payload["raw"].encode("ascii"))
    msg = email.message_from_bytes(raw_bytes)
    assert msg.is_multipart()
    attached_names = [part.get_filename() for part in msg.walk() if part.get_filename()]
    assert attached_names == ["photo.png", "brochure.pdf"]
