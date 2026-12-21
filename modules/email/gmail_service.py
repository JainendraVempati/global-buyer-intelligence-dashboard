"""Google OAuth 2.0 and Gmail API v1 client helpers."""

from __future__ import annotations

import base64
import mimetypes
import os
import re
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import parseaddr
from typing import Any
from urllib.parse import urlencode

import httpx

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://www.googleapis.com/oauth2/v2/userinfo"
GMAIL_SEND_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"
GMAIL_THREAD_URL = "https://gmail.googleapis.com/gmail/v1/users/me/threads/{thread_id}"

GMAIL_SCOPES = (
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/userinfo.email",
)


class GmailConfigError(RuntimeError):
    """Raised when Google OAuth client credentials are not configured."""


def get_google_oauth_config() -> tuple[str, str, str]:
    client_id = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
    client_secret = os.environ.get("GOOGLE_CLIENT_SECRET", "").strip()
    redirect_uri = os.environ.get(
        "GOOGLE_OAUTH_REDIRECT_URI",
        "http://localhost:8000/api/email/accounts/callback",
    ).strip()
    if not client_id or not client_secret:
        raise GmailConfigError(
            "Google OAuth is not configured. Set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET in .env."
        )
    return client_id, client_secret, redirect_uri


def build_google_auth_url(state: str) -> str:
    client_id, _, redirect_uri = get_google_oauth_config()
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(GMAIL_SCOPES),
        "access_type": "offline",
        "prompt": "consent",
        "state": state,
    }
    return f"{GOOGLE_AUTH_URL}?{urlencode(params)}"


def exchange_code_for_tokens(code: str) -> dict[str, Any]:
    client_id, client_secret, redirect_uri = get_google_oauth_config()
    with httpx.Client(timeout=15.0) as client:
        resp = client.post(
            GOOGLE_TOKEN_URL,
            data={
                "code": code,
                "client_id": client_id,
                "client_secret": client_secret,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
            },
        )
        resp.raise_for_status()
        tokens = resp.json()

        user_resp = client.get(
            GOOGLE_USERINFO_URL,
            headers={"Authorization": f"Bearer {tokens['access_token']}"},
        )
        user_resp.raise_for_status()
        profile = user_resp.json()
        tokens["email_address"] = profile.get("email")
        if tokens.get("expires_in"):
            tokens["expires_at"] = (
                datetime.now(timezone.utc) + timedelta(seconds=int(tokens["expires_in"]) - 60)
            ).isoformat()
        return tokens


def refresh_access_token(refresh_token: str) -> dict[str, Any]:
    client_id, client_secret, _ = get_google_oauth_config()
    with httpx.Client(timeout=15.0) as client:
        resp = client.post(
            GOOGLE_TOKEN_URL,
            data={
                "refresh_token": refresh_token,
                "client_id": client_id,
                "client_secret": client_secret,
                "grant_type": "refresh_token",
            },
        )
        resp.raise_for_status()
        return resp.json()


def send_gmail_message(
    *,
    access_token: str,
    sender_email: str,
    recipient_email: str,
    subject: str,
    body: str,
    thread_id: str | None = None,
    in_reply_to: str | None = None,
    references: str | None = None,
    attachments: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    msg = EmailMessage()
    msg["To"] = recipient_email
    msg["From"] = sender_email
    msg["Subject"] = subject
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
    if references:
        msg["References"] = references
    msg.set_content(body)

    for att in attachments or []:
        data = att.get("data")
        filename = str(att.get("filename") or "attachment")
        if not data:
            continue
        content_type = str(att.get("content_type") or "").split(";", 1)[0].strip()
        if not content_type or "/" not in content_type:
            guessed, _ = mimetypes.guess_type(filename)
            content_type = (guessed or "application/octet-stream").split(";", 1)[0].strip()
        maintype, subtype = (p.strip() for p in content_type.split("/", 1))
        if not maintype or not subtype:
            maintype, subtype = "application", "octet-stream"
        msg.add_attachment(
            data,
            maintype=maintype,
            subtype=subtype,
            filename=filename,
        )

    raw_b64 = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")
    payload: dict[str, Any] = {"raw": raw_b64}
    if thread_id:
        payload["threadId"] = thread_id

    with httpx.Client(timeout=30.0) as client:
        resp = client.post(
            GMAIL_SEND_URL,
            headers={"Authorization": f"Bearer {access_token}"},
            json=payload,
        )
        resp.raise_for_status()
        data = resp.json()
        return {
            "provider_message_id": data.get("id"),
            "provider_thread_id": data.get("threadId"),
        }


def fetch_thread_messages(*, access_token: str, thread_id: str) -> list[dict[str, Any]]:
    with httpx.Client(timeout=20.0) as client:
        resp = client.get(
            GMAIL_THREAD_URL.format(thread_id=thread_id),
            headers={"Authorization": f"Bearer {access_token}"},
            params={"format": "full"},
        )
        resp.raise_for_status()
        return resp.json().get("messages", [])


def _extract_plain_text_from_payload(payload: dict[str, Any] | None) -> str:
    if not payload:
        return ""
    mime = str(payload.get("mimeType") or "").lower()
    body = payload.get("body") or {}
    data = body.get("data")
    if data and mime == "text/plain":
        try:
            padded = data + "=" * (-len(data) % 4)
            return base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8", errors="replace").strip()
        except Exception:
            pass
    for part in payload.get("parts") or []:
        text = _extract_plain_text_from_payload(part)
        if text:
            return text
    if data and mime.startswith("text/"):
        try:
            padded = data + "=" * (-len(data) % 4)
            decoded = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8", errors="replace").strip()
            if mime == "text/html":
                decoded = re.sub(r"<[^>]+>", " ", decoded)
                decoded = re.sub(r"\s+", " ", decoded).strip()
            return decoded
        except Exception:
            pass
    return ""


def parse_gmail_message(msg: dict[str, Any]) -> dict[str, Any]:
    """Extract normalized sender, subject, date, and text snippet from a Gmail API message."""
    payload = msg.get("payload") or {}
    headers_raw = payload.get("headers") or []
    headers: dict[str, str] = {}
    for h in headers_raw:
        name = str(h.get("name") or "").strip().lower()
        if name:
            headers[name] = str(h.get("value") or "").strip()

    from_name, from_email = parseaddr(headers.get("from", ""))
    text = _extract_plain_text_from_payload(payload) or str(msg.get("snippet") or "").strip()
    return {
        "provider_message_id": str(msg.get("id") or "").strip(),
        "provider_thread_id": str(msg.get("threadId") or "").strip(),
        "from_name": from_name.strip(),
        "from_email": from_email.strip().lower(),
        "subject": headers.get("subject", ""),
        "date": headers.get("date", ""),
        "snippet": str(msg.get("snippet") or text[:500]).strip(),
        "body_text": text,
    }
