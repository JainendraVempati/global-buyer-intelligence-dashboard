"""FastAPI authentication and CSRF dependencies for RecruitIQ."""

from __future__ import annotations

import os
import sqlite3
import sys
from typing import Any, Generator

from fastapi import Depends, HTTPException, Request

from modules.auth.session_manager import (
    CSRF_COOKIE_NAME,
    SESSION_COOKIE_NAME,
    validate_session,
    verify_csrf_for_session,
)
from modules.database_migrations import apply_migrations
from modules.db_connection import DEFAULT_DB, open_connection


def get_auth_db() -> Generator[sqlite3.Connection, None, None]:
    """Yield a SQLite connection with foreign keys enabled and migrations applied."""
    app_mod = sys.modules.get("app")
    app_db = getattr(app_mod, "DB", None) if app_mod is not None else None
    db_path = os.environ.get("RECRUITIQ_DB_PATH") or (str(app_db) if app_db else str(DEFAULT_DB))
    conn = open_connection(db_path)
    try:
        apply_migrations(conn)
        conn.commit()
        yield conn
    finally:
        conn.close()


def get_current_user(
    request: Request,
    conn: sqlite3.Connection = Depends(get_auth_db),
) -> dict[str, Any]:
    """Require a valid, non-expired, non-revoked session for an active user."""
    raw_token = request.cookies.get(SESSION_COOKIE_NAME)
    if not raw_token:
        raise HTTPException(status_code=401, detail="Authentication required.")

    session_user = validate_session(conn, raw_token)
    if not session_user:
        raise HTTPException(status_code=401, detail="Invalid or expired session.")

    conn.commit()
    return session_user


def get_optional_user(
    request: Request,
    conn: sqlite3.Connection = Depends(get_auth_db),
) -> dict[str, Any] | None:
    """Return authenticated user context if a valid session cookie is present, else None."""
    raw_token = request.cookies.get(SESSION_COOKIE_NAME)
    if not raw_token:
        return None
    session_user = validate_session(conn, raw_token)
    if session_user:
        conn.commit()
    return session_user


def require_csrf(
    request: Request,
    current_user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    """Enforce CSRF token verification on state-changing cookie-authenticated requests."""
    if request.method.upper() in {"POST", "PUT", "PATCH", "DELETE"}:
        header_token = request.headers.get("X-CSRF-Token")
        cookie_token = request.cookies.get(CSRF_COOKIE_NAME)
        if (
            not header_token
            or not cookie_token
            or header_token != cookie_token
            or not verify_csrf_for_session(current_user, header_token)
        ):
            raise HTTPException(status_code=403, detail="CSRF verification failed.")
    return current_user
