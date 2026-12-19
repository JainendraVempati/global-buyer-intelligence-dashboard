"""Core registration, authentication, password reset, and rate limiting logic."""

from __future__ import annotations

import re
import secrets
import sqlite3
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from typing import Any

from modules.auth.password_manager import (
    PasswordPolicyError,
    hash_password,
    needs_rehash,
    verify_password,
)
from modules.auth.session_manager import (
    DEFAULT_SESSION_TTL_DAYS,
    REMEMBER_ME_TTL_DAYS,
    create_session,
    hash_token,
    revoke_all_user_sessions,
)
from modules.database_manager import create_user, upsert_user_profile

_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")
# Pre-computed dummy Argon2 hash for constant-time rejection of unknown emails
_DUMMY_HASH = hash_password("dummy-timing-guard-passphrase-2026")


class AuthError(Exception):
    """Domain exception carrying an HTTP status code and safe user-facing detail."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class SlidingWindowRateLimiter:
    """Thread-safe in-memory sliding-window rate limiter for auth endpoints."""

    def __init__(self, max_attempts: int = 10, window_seconds: int = 60) -> None:
        self.max_attempts = max_attempts
        self.window_seconds = window_seconds
        self._buckets: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: str) -> None:
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            bucket = self._buckets[key]
            while bucket and bucket[0] < cutoff:
                bucket.popleft()
            if len(bucket) >= self.max_attempts:
                raise AuthError(429, "Too many attempts. Please wait a moment and try again.")
            bucket.append(now)

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()


login_rate_limiter = SlidingWindowRateLimiter(max_attempts=10, window_seconds=60)
register_rate_limiter = SlidingWindowRateLimiter(max_attempts=10, window_seconds=60)
reset_rate_limiter = SlidingWindowRateLimiter(max_attempts=5, window_seconds=60)


def normalize_and_validate_email(email: str) -> str:
    cleaned = (email or "").strip().lower()
    if not cleaned or not _EMAIL_RE.match(cleaned):
        raise AuthError(400, "Please enter a valid email address.")
    return cleaned


def log_auth_event(
    conn: sqlite3.Connection,
    event_type: str,
    *,
    user_id: int | None = None,
    email: str | None = None,
    ip_address: str | None = None,
    success: bool = True,
    details: str | None = None,
) -> None:
    """Record an auth security event without storing secrets."""
    conn.execute(
        """INSERT INTO auth_audit_logs
        (user_id, event_type, email, ip_address, success, details)
        VALUES (?, ?, ?, ?, ?, ?)""",
        (
            user_id,
            event_type,
            (email or "").strip().lower() or None,
            (ip_address or "")[:64] or None,
            1 if success else 0,
            details,
        ),
    )


def register_user(
    conn: sqlite3.Connection,
    *,
    full_name: str,
    email: str,
    password: str,
    confirm_password: str,
    accepted_terms: bool,
    phone: str | None = None,
    company_name: str | None = None,
    designation: str | None = None,
    location: str | None = None,
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Register a new standard USER account and create its profile."""
    name = (full_name or "").strip()
    if not name:
        raise AuthError(400, "Full name is required.")
    if not accepted_terms:
        raise AuthError(400, "You must accept the terms and conditions.")

    normalized_email = normalize_and_validate_email(email)

    if password != confirm_password:
        raise AuthError(400, "Password and confirm password do not match.")

    try:
        pw_hash = hash_password(password)
    except PasswordPolicyError as exc:
        raise AuthError(400, str(exc)) from exc

    existing = conn.execute(
        "SELECT user_id FROM users WHERE email = ?", (normalized_email,)
    ).fetchone()
    if existing:
        log_auth_event(
            conn,
            "REGISTER_DUPLICATE",
            email=normalized_email,
            ip_address=ip_address,
            success=False,
        )
        raise AuthError(409, "An account with this email already exists.")

    # Always assign USER role on self-registration; never trust client role input.
    user_id = create_user(
        conn,
        full_name=name,
        email=normalized_email,
        password_hash=pw_hash,
        role="USER",
        is_active=1,
    )
    upsert_user_profile(
        conn,
        user_id=user_id,
        phone=phone,
        company_name=company_name,
        designation=designation,
        location=location,
    )
    log_auth_event(
        conn,
        "REGISTER_SUCCESS",
        user_id=user_id,
        email=normalized_email,
        ip_address=ip_address,
        success=True,
    )
    return {
        "user_id": user_id,
        "full_name": name,
        "email": normalized_email,
        "role": "USER",
        "is_active": True,
    }


def authenticate_user(
    conn: sqlite3.Connection,
    *,
    email: str,
    password: str,
    ip_address: str | None = None,
    user_agent: str | None = None,
    remember_me: bool = False,
) -> dict[str, Any]:
    """Authenticate credentials, create an opaque session, and return session + user info."""
    try:
        normalized_email = normalize_and_validate_email(email)
    except AuthError:
        verify_password(password or "", _DUMMY_HASH)
        raise AuthError(401, "Invalid email or password")

    if not password:
        raise AuthError(401, "Invalid email or password")

    row = conn.execute(
        """SELECT user_id, full_name, email, password_hash, role, is_active
        FROM users WHERE email = ?""",
        (normalized_email,),
    ).fetchone()

    if not row:
        verify_password(password, _DUMMY_HASH)
        log_auth_event(
            conn,
            "LOGIN_FAILED",
            email=normalized_email,
            ip_address=ip_address,
            success=False,
            details="unknown_email",
        )
        raise AuthError(401, "Invalid email or password")

    if not verify_password(password, row["password_hash"]):
        log_auth_event(
            conn,
            "LOGIN_FAILED",
            user_id=row["user_id"],
            email=normalized_email,
            ip_address=ip_address,
            success=False,
            details="bad_password",
        )
        raise AuthError(401, "Invalid email or password")

    if int(row["is_active"]) != 1:
        log_auth_event(
            conn,
            "LOGIN_BLOCKED_INACTIVE",
            user_id=row["user_id"],
            email=normalized_email,
            ip_address=ip_address,
            success=False,
        )
        raise AuthError(401, "Invalid email or password")

    if needs_rehash(row["password_hash"]):
        conn.execute(
            "UPDATE users SET password_hash = ?, updated_at = CURRENT_TIMESTAMP WHERE user_id = ?",
            (hash_password(password), row["user_id"]),
        )

    ttl_days = REMEMBER_ME_TTL_DAYS if remember_me else DEFAULT_SESSION_TTL_DAYS
    session_id, raw_token, raw_csrf, expires_at = create_session(
        conn,
        user_id=row["user_id"],
        ttl_days=ttl_days,
        user_agent=user_agent,
        ip_address=ip_address,
    )
    log_auth_event(
        conn,
        "LOGIN_SUCCESS",
        user_id=row["user_id"],
        email=normalized_email,
        ip_address=ip_address,
        success=True,
    )
    return {
        "session_id": session_id,
        "raw_token": raw_token,
        "raw_csrf": raw_csrf,
        "expires_at": expires_at,
        "ttl_days": ttl_days,
        "user": {
            "user_id": row["user_id"],
            "full_name": row["full_name"],
            "email": row["email"],
            "role": row["role"],
        },
    }


def change_password(
    conn: sqlite3.Connection,
    *,
    user_id: int,
    current_password: str,
    new_password: str,
    confirm_password: str,
    ip_address: str | None = None,
) -> None:
    """Verify current_password and update the user's Argon2 hash."""
    if new_password != confirm_password:
        raise AuthError(400, "New password and confirm password do not match.")

    row = conn.execute(
        "SELECT user_id, email, password_hash, is_active FROM users WHERE user_id = ?",
        (user_id,),
    ).fetchone()
    if not row or int(row["is_active"]) != 1:
        raise AuthError(401, "Authentication required.")

    if not verify_password(current_password, row["password_hash"]):
        log_auth_event(
            conn,
            "PASSWORD_CHANGE_FAILED",
            user_id=user_id,
            email=row["email"],
            ip_address=ip_address,
            success=False,
        )
        raise AuthError(400, "Current password is incorrect.")

    try:
        new_hash = hash_password(new_password)
    except PasswordPolicyError as exc:
        raise AuthError(400, str(exc)) from exc

    conn.execute(
        "UPDATE users SET password_hash = ?, updated_at = CURRENT_TIMESTAMP WHERE user_id = ?",
        (new_hash, user_id),
    )
    log_auth_event(
        conn,
        "PASSWORD_CHANGED",
        user_id=user_id,
        email=row["email"],
        ip_address=ip_address,
        success=True,
    )


def create_security_token(
    conn: sqlite3.Connection,
    user_id: int,
    token_type: str,
    ttl_minutes: int = 30,
) -> str:
    """Generate a single-use security token and store only its SHA-256 hash."""
    raw_token = secrets.token_urlsafe(32)
    expires_at = (datetime.now(timezone.utc) + timedelta(minutes=ttl_minutes)).strftime(
        "%Y-%m-%d %H:%M:%S"
    )
    conn.execute(
        """INSERT INTO auth_tokens (user_id, token_type, token_hash, expires_at)
        VALUES (?, ?, ?, ?)""",
        (user_id, token_type, hash_token(raw_token), expires_at),
    )
    return raw_token


def start_password_reset(
    conn: sqlite3.Connection,
    email: str,
    ip_address: str | None = None,
) -> str | None:
    """Initiate password reset without leaking whether the email exists."""
    normalized_email = normalize_and_validate_email(email)
    row = conn.execute(
        "SELECT user_id, is_active FROM users WHERE email = ?",
        (normalized_email,),
    ).fetchone()
    if not row or int(row["is_active"]) != 1:
        log_auth_event(
            conn,
            "PASSWORD_RESET_REQUESTED",
            email=normalized_email,
            ip_address=ip_address,
            success=False,
            details="no_active_account",
        )
        return None

    raw_token = create_security_token(conn, row["user_id"], "PASSWORD_RESET", ttl_minutes=30)
    log_auth_event(
        conn,
        "PASSWORD_RESET_REQUESTED",
        user_id=row["user_id"],
        email=normalized_email,
        ip_address=ip_address,
        success=True,
    )
    return raw_token


def complete_password_reset(
    conn: sqlite3.Connection,
    *,
    raw_token: str,
    new_password: str,
    confirm_password: str,
    ip_address: str | None = None,
) -> None:
    """Validate a reset token, update password, and revoke active sessions."""
    if new_password != confirm_password:
        raise AuthError(400, "New password and confirm password do not match.")
    try:
        new_hash = hash_password(new_password)
    except PasswordPolicyError as exc:
        raise AuthError(400, str(exc)) from exc

    row = conn.execute(
        """SELECT token_id, user_id FROM auth_tokens
        WHERE token_hash = ?
          AND token_type = 'PASSWORD_RESET'
          AND used_at IS NULL
          AND datetime(expires_at) > datetime('now')""",
        (hash_token(raw_token),),
    ).fetchone()
    if not row:
        raise AuthError(400, "Invalid or expired password reset token.")

    conn.execute(
        "UPDATE auth_tokens SET used_at = CURRENT_TIMESTAMP WHERE token_id = ?",
        (row["token_id"],),
    )
    conn.execute(
        "UPDATE users SET password_hash = ?, updated_at = CURRENT_TIMESTAMP WHERE user_id = ?",
        (new_hash, row["user_id"]),
    )
    revoke_all_user_sessions(conn, row["user_id"])
    log_auth_event(
        conn,
        "PASSWORD_RESET_COMPLETED",
        user_id=row["user_id"],
        ip_address=ip_address,
        success=True,
    )


def verify_email_token(
    conn: sqlite3.Connection,
    raw_token: str,
    ip_address: str | None = None,
) -> int:
    """Verify an email ownership token and mark the user's email as verified."""
    row = conn.execute(
        """SELECT token_id, user_id FROM auth_tokens
        WHERE token_hash = ?
          AND token_type = 'EMAIL_VERIFICATION'
          AND used_at IS NULL
          AND datetime(expires_at) > datetime('now')""",
        (hash_token(raw_token),),
    ).fetchone()
    if not row:
        raise AuthError(400, "Invalid or expired verification token.")

    conn.execute(
        "UPDATE auth_tokens SET used_at = CURRENT_TIMESTAMP WHERE token_id = ?",
        (row["token_id"],),
    )
    conn.execute(
        "UPDATE users SET email_verified = 1, updated_at = CURRENT_TIMESTAMP WHERE user_id = ?",
        (row["user_id"],),
    )
    log_auth_event(
        conn,
        "EMAIL_VERIFIED",
        user_id=row["user_id"],
        ip_address=ip_address,
        success=True,
    )
    return int(row["user_id"])
