"""User-authenticated workspace routes for search history and activity tracking."""

from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from modules.auth.auth_dependencies import get_auth_db, get_current_user, require_csrf
from modules.services.activity_service import (
    get_user_activity_feed,
    get_user_search_history,
    set_job_activity,
    set_lead_activity,
)

router = APIRouter(prefix="/api", tags=["workspace"])


class ActivityUpdateRequest(BaseModel):
    status: str
    search_id: int | None = None


@router.get("/search-history")
def api_search_history(
    limit: int = 50,
    current_user: dict[str, Any] = Depends(get_current_user),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    items = get_user_search_history(conn, current_user["user_id"], limit=limit)
    return {"items": items}


@router.post("/jobs/{job_id}/activity")
def api_update_job_activity(
    job_id: int,
    payload: ActivityUpdateRequest,
    current_user: dict[str, Any] = Depends(require_csrf),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    try:
        with conn:
            record = set_job_activity(
                conn,
                current_user["user_id"],
                job_id,
                payload.status,
                search_id=payload.search_id,
            )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"success": True, "activity": record}


@router.post("/leads/{lead_id}/activity")
def api_update_lead_activity(
    lead_id: int,
    payload: ActivityUpdateRequest,
    current_user: dict[str, Any] = Depends(require_csrf),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    try:
        with conn:
            record = set_lead_activity(
                conn,
                current_user["user_id"],
                lead_id,
                payload.status,
                search_id=payload.search_id,
            )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"success": True, "activity": record}


@router.get("/activity")
def api_my_activity(
    kind: str = "ALL",
    status: str = "ALL",
    current_user: dict[str, Any] = Depends(get_current_user),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    try:
        return get_user_activity_feed(conn, current_user["user_id"], kind=kind, status=status)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
