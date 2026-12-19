"""Authentication, session, and profile API routes."""

from __future__ import annotations

import os
import sqlite3
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel

from modules.auth.auth_dependencies import get_auth_db, get_current_user, require_csrf
from modules.auth.auth_manager import (
    AuthError,
    authenticate_user,
    change_password,
    complete_password_reset,
    log_auth_event,
    login_rate_limiter,
    register_rate_limiter,
    register_user,
    reset_rate_limiter,
    start_password_reset,
    verify_email_token,
)
from modules.auth.profile_manager import get_user_with_profile, update_user_profile
from modules.auth.session_manager import (
    CSRF_COOKIE_NAME,
    SESSION_COOKIE_NAME,
    list_user_sessions,
    revoke_all_user_sessions,
    revoke_session,
    revoke_session_by_id,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])


class RegisterRequest(BaseModel):
    full_name: str
    email: str
    password: str
    confirm_password: str
    accepted_terms: bool = False
    phone: str | None = None
    company_name: str | None = None
    designation: str | None = None
    location: str | None = None


class LoginRequest(BaseModel):
    email: str
    password: str
    remember_me: bool = False


class ProfileUpdateRequest(BaseModel):
    full_name: str | None = None
    phone: str | None = None
    company_name: str | None = None
    designation: str | None = None
    location: str | None = None
    products_services: str | None = None
    website: str | None = None
    email_signature: str | None = None
    preferred_tone: str | None = None


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str
    confirm_password: str


class ForgotPasswordRequest(BaseModel):
    email: str


class ResetPasswordRequest(BaseModel):
    token: str
    new_password: str
    confirm_password: str


class VerifyEmailRequest(BaseModel):
    token: str


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("X-Forwarded-For")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _is_secure_cookie(request: Request) -> bool:
    env_flag = os.environ.get("RECRUITIQ_COOKIE_SECURE", "").strip().lower()
    if env_flag in {"1", "true", "yes"}:
        return True
    return request.url.scheme == "https"


def _set_auth_cookies(
    response: Response,
    request: Request,
    raw_token: str,
    raw_csrf: str,
    ttl_days: int,
) -> None:
    secure = _is_secure_cookie(request)
    max_age = ttl_days * 24 * 60 * 60
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=raw_token,
        max_age=max_age,
        httponly=True,
        secure=secure,
        samesite="lax",
        path="/",
    )
    response.set_cookie(
        key=CSRF_COOKIE_NAME,
        value=raw_csrf,
        max_age=max_age,
        httponly=False,
        secure=secure,
        samesite="lax",
        path="/",
    )


def _clear_auth_cookies(response: Response, request: Request) -> None:
    secure = _is_secure_cookie(request)
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/", secure=secure, samesite="lax")
    response.delete_cookie(key=CSRF_COOKIE_NAME, path="/", secure=secure, samesite="lax")


@router.post("/register", status_code=201)
def api_register(
    payload: RegisterRequest,
    request: Request,
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    ip = _client_ip(request)
    try:
        register_rate_limiter.check(f"reg:{ip}")
        with conn:
            user = register_user(
                conn,
                full_name=payload.full_name,
                email=payload.email,
                password=payload.password,
                confirm_password=payload.confirm_password,
                accepted_terms=payload.accepted_terms,
                phone=payload.phone,
                company_name=payload.company_name,
                designation=payload.designation,
                location=payload.location,
                ip_address=ip,
            )
    except AuthError as exc:
        conn.commit()
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return {"success": True, "message": "Registration successful", "user": user}


@router.post("/login")
def api_login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    ip = _client_ip(request)
    user_agent = request.headers.get("User-Agent")
    try:
        login_rate_limiter.check(f"login:{ip}")
        with conn:
            result = authenticate_user(
                conn,
                email=payload.email,
                password=payload.password,
                ip_address=ip,
                user_agent=user_agent,
                remember_me=payload.remember_me,
            )
    except AuthError as exc:
        conn.commit()
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    _set_auth_cookies(
        response,
        request,
        result["raw_token"],
        result["raw_csrf"],
        result["ttl_days"],
    )
    return {
        "success": True,
        "message": "Login successful",
        "user": result["user"],
    }


@router.post("/logout")
def api_logout(
    request: Request,
    response: Response,
    current_user: dict[str, Any] = Depends(require_csrf),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    raw_token = request.cookies.get(SESSION_COOKIE_NAME) or ""
    with conn:
        revoke_session(conn, raw_token)
        log_auth_event(
            conn,
            "LOGOUT",
            user_id=current_user["user_id"],
            email=current_user["email"],
            ip_address=_client_ip(request),
            success=True,
        )
    _clear_auth_cookies(response, request)
    return {"success": True, "message": "Logged out"}


@router.post("/logout-all")
def api_logout_all(
    request: Request,
    response: Response,
    current_user: dict[str, Any] = Depends(require_csrf),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    with conn:
        revoked_count = revoke_all_user_sessions(conn, current_user["user_id"])
        log_auth_event(
            conn,
            "LOGOUT_ALL",
            user_id=current_user["user_id"],
            email=current_user["email"],
            ip_address=_client_ip(request),
            success=True,
            details=f"revoked={revoked_count}",
        )
    _clear_auth_cookies(response, request)
    return {"success": True, "revoked_sessions": revoked_count}


@router.get("/me")
def api_me(
    current_user: dict[str, Any] = Depends(get_current_user),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    profile = get_user_with_profile(conn, current_user["user_id"])
    if not profile:
        raise HTTPException(status_code=401, detail="Authentication required.")
    return profile


@router.get("/profile")
def api_get_profile(
    current_user: dict[str, Any] = Depends(get_current_user),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    profile = get_user_with_profile(conn, current_user["user_id"])
    if not profile:
        raise HTTPException(status_code=401, detail="Authentication required.")
    return profile


@router.put("/profile")
def api_update_profile(
    payload: ProfileUpdateRequest,
    current_user: dict[str, Any] = Depends(require_csrf),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    try:
        with conn:
            updated = update_user_profile(
                conn,
                current_user["user_id"],
                full_name=payload.full_name,
                phone=payload.phone,
                company_name=payload.company_name,
                designation=payload.designation,
                location=payload.location,
                products_services=payload.products_services,
                website=payload.website,
                email_signature=payload.email_signature,
                preferred_tone=payload.preferred_tone,
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"success": True, "user": updated}


@router.post("/change-password")
def api_change_password(
    payload: ChangePasswordRequest,
    request: Request,
    current_user: dict[str, Any] = Depends(require_csrf),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    try:
        with conn:
            change_password(
                conn,
                user_id=current_user["user_id"],
                current_password=payload.current_password,
                new_password=payload.new_password,
                confirm_password=payload.confirm_password,
                ip_address=_client_ip(request),
            )
    except AuthError as exc:
        conn.commit()
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return {"success": True, "message": "Password updated successfully."}


@router.post("/forgot-password")
def api_forgot_password(
    payload: ForgotPasswordRequest,
    request: Request,
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    ip = _client_ip(request)
    try:
        reset_rate_limiter.check(f"reset:{ip}")
        with conn:
            start_password_reset(conn, payload.email, ip_address=ip)
    except AuthError as exc:
        conn.commit()
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return {
        "success": True,
        "message": "If an active account exists for that email, a reset link has been generated.",
    }


@router.post("/reset-password")
def api_reset_password(
    payload: ResetPasswordRequest,
    request: Request,
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    try:
        with conn:
            complete_password_reset(
                conn,
                raw_token=payload.token,
                new_password=payload.new_password,
                confirm_password=payload.confirm_password,
                ip_address=_client_ip(request),
            )
    except AuthError as exc:
        conn.commit()
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return {"success": True, "message": "Password has been reset. Please sign in."}


@router.post("/verify-email")
def api_verify_email(
    payload: VerifyEmailRequest,
    request: Request,
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    try:
        with conn:
            verify_email_token(conn, payload.token, ip_address=_client_ip(request))
    except AuthError as exc:
        conn.commit()
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return {"success": True, "message": "Email verified successfully."}


@router.get("/sessions")
def api_list_sessions(
    request: Request,
    current_user: dict[str, Any] = Depends(get_current_user),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    raw_token = request.cookies.get(SESSION_COOKIE_NAME)
    sessions = list_user_sessions(conn, current_user["user_id"], current_raw_token=raw_token)
    return {"sessions": sessions}


@router.delete("/sessions/{session_id}")
def api_revoke_session(
    session_id: int,
    request: Request,
    response: Response,
    current_user: dict[str, Any] = Depends(require_csrf),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    with conn:
        revoked = revoke_session_by_id(conn, current_user["user_id"], session_id)
    if not revoked:
        raise HTTPException(status_code=404, detail="Session not found.")
    if session_id == current_user["session_id"]:
        _clear_auth_cookies(response, request)
    return {"success": True, "revoked_session_id": session_id}
