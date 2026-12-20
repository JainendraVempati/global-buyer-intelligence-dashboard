"""Authenticated API routes for per-user resume upload and OpenRouter AI extraction."""

from __future__ import annotations

import base64
import binascii
import os
import sqlite3
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from modules.auth.auth_dependencies import get_auth_db, get_current_user, require_csrf
from modules.services.resume_service import (
    DEFAULT_OPENROUTER_MODEL,
    delete_user_resume,
    get_user_resume,
    reparse_user_resume,
    save_and_parse_resume,
)

router = APIRouter(prefix="/api/resume", tags=["resume"])


class UploadResumeRequest(BaseModel):
    filename: str
    content_type: str | None = None
    data_base64: str


def _openrouter_status() -> dict[str, Any]:
    return {
        "openrouter_configured": bool(os.environ.get("OPENROUTER_API_KEY", "").strip()),
        "openrouter_model": os.environ.get("OPENROUTER_MODEL", DEFAULT_OPENROUTER_MODEL).strip()
        or DEFAULT_OPENROUTER_MODEL,
    }


@router.get("")
def api_get_resume(
    current_user: dict[str, Any] = Depends(get_current_user),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    return {
        "resume": get_user_resume(conn, current_user["user_id"]),
        **_openrouter_status(),
    }


@router.post("/upload")
def api_upload_resume(
    payload: UploadResumeRequest,
    current_user: dict[str, Any] = Depends(require_csrf),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    raw_b64 = payload.data_base64.strip()
    if "," in raw_b64 and raw_b64.lower().startswith("data:"):
        raw_b64 = raw_b64.split(",", 1)[1]
    try:
        file_bytes = base64.b64decode(raw_b64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(status_code=400, detail="Invalid base64 file payload.") from exc

    try:
        with conn:
            resume = save_and_parse_resume(
                conn,
                user_id=current_user["user_id"],
                filename=payload.filename,
                content_type=payload.content_type,
                data_bytes=file_bytes,
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {"success": True, "resume": resume, **_openrouter_status()}


@router.post("/reparse")
def api_reparse_resume(
    current_user: dict[str, Any] = Depends(require_csrf),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    try:
        with conn:
            resume = reparse_user_resume(conn, user_id=current_user["user_id"])
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {"success": True, "resume": resume, **_openrouter_status()}


@router.delete("")
def api_delete_resume(
    current_user: dict[str, Any] = Depends(require_csrf),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    with conn:
        ok = delete_user_resume(conn, current_user["user_id"])
    if not ok:
        raise HTTPException(status_code=404, detail="No resume found to delete.")
    return {"success": True}
