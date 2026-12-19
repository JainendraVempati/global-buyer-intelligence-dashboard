"""Server-side opaque session management for RecruitIQ."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

SESSION_COOKIE_NAME = "recruitiq_session"
CSRF_COOKIE_NAME = "recruitiq_csrf"
DEFAULT_SESSION_TTL_DAYS = 7
REMEMBER_ME_TTL_DAYS = 30


def hash_token(raw_token: str) -> str:
    """Return a SHA-256 hex digest of a raw session or security token."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _sqlite_ts(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def create_session(
    conn: sqlite3.Connection,
    user_id: int,
    ttl_days: int = DEFAULT_SESSION_TTL_DAYS,
    user_agent: str | None = None,
    ip_address: str | None = None,
) -> tuple[int, str, str, datetime]:
    """Create a server-side session storing only token hashes.

    Returns (session_id, raw_session_token, raw_csrf_token, expires_at).
    """
    raw_token = secrets.token_urlsafe(32)
    raw_csrf = secrets.token_urlsafe(32)
    expires_at = _utc_now() + timedelta(days=ttl_days)

    cur = conn.execute(
        """INSERT INTO user_sessions
        (user_id, token_hash, csrf_token_hash, user_agent, ip_address, expires_at)
        VALUES (?, ?, ?, ?, ?, ?)""",
        (
            user_id,
            hash_token(raw_token),
            hash_token(raw_csrf),
            (user_agent or "")[:255] or None,
            (ip_address or "")[:64] or None,
            _sqlite_ts(expires_at),
        ),
    )
    return int(cur.lastrowid), raw_token, raw_csrf, expires_at


def validate_session(conn: sqlite3.Connection, raw_token: str) -> dict[str, Any] | None:
    """Validate an opaque session token against DB state and user active status."""
    if not raw_token:
        return None

    token_digest = hash_token(raw_token)
    row = conn.execute(
        """SELECT
            s.session_id,
            s.user_id,
            s.csrf_token_hash,
            s.expires_at,
            s.revoked_at,
            u.full_name,
            u.email,
            u.role,
            u.is_active,
            u.email_verified
        FROM user_sessions s
        JOIN users u ON u.user_id = s.user_id
        WHERE s.token_hash = ?
          AND s.revoked_at IS NULL
          AND datetime(s.expires_at) > datetime('now')
          AND u.is_active = 1""",
        (token_digest,),
    ).fetchone()
    if not row:
        return None

    conn.execute(
        "UPDATE user_sessions SET last_activity_at = CURRENT_TIMESTAMP WHERE session_id = ?",
        (row["session_id"],),
    )
    return dict(row)


def verify_csrf_for_session(session_row: dict[str, Any], raw_csrf_header: str | None) -> bool:
    """Verify the X-CSRF-Token header against the session's stored CSRF hash."""
    expected_hash = session_row.get("csrf_token_hash")
    if not expected_hash or not raw_csrf_header:
        return False
    return hmac.compare_digest(expected_hash, hash_token(raw_csrf_header))


def revoke_session(conn: sqlite3.Connection, raw_token: str) -> bool:
    """Revoke a single session by its raw token."""
    if not raw_token:
        return False
    cur = conn.execute(
        """UPDATE user_sessions
        SET revoked_at = CURRENT_TIMESTAMP
        WHERE token_hash = ? AND revoked_at IS NULL""",
        (hash_token(raw_token),),
    )
    return cur.rowcount > 0


def revoke_session_by_id(conn: sqlite3.Connection, user_id: int, session_id: int) -> bool:
    """Revoke a specific session owned by user_id."""
    cur = conn.execute(
        """UPDATE user_sessions
        SET revoked_at = CURRENT_TIMESTAMP
        WHERE session_id = ? AND user_id = ? AND revoked_at IS NULL""",
        (session_id, user_id),
    )
    return cur.rowcount > 0


def revoke_all_user_sessions(conn: sqlite3.Connection, user_id: int) -> int:
    """Revoke all active sessions for a user."""
    cur = conn.execute(
        """UPDATE user_sessions
        SET revoked_at = CURRENT_TIMESTAMP
        WHERE user_id = ? AND revoked_at IS NULL""",
        (user_id,),
    )
    return int(cur.rowcount)


def list_user_sessions(
    conn: sqlite3.Connection,
    user_id: int,
    current_raw_token: str | None = None,
) -> list[dict[str, Any]]:
    """List active (non-revoked, non-expired) sessions for user_id without exposing hashes."""
    current_hash = hash_token(current_raw_token) if current_raw_token else None
    rows = conn.execute(
        """SELECT session_id, token_hash, user_agent, ip_address, created_at, expires_at, last_activity_at
        FROM user_sessions
        WHERE user_id = ?
          AND revoked_at IS NULL
          AND datetime(expires_at) > datetime('now')
        ORDER BY last_activity_at DESC, session_id DESC""",
        (user_id,),
    ).fetchall()
    result: list[dict[str, Any]] = []
    for row in rows:
        result.append(
            {
                "session_id": row["session_id"],
                "user_agent": row["user_agent"],
                "ip_address": row["ip_address"],
                "created_at": row["created_at"],
                "expires_at": row["expires_at"],
                "last_activity_at": row["last_activity_at"],
                "is_current": bool(current_hash and hmac.compare_digest(row["token_hash"], current_hash)),
            }
        )
    return result
