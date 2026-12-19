"""API routes for the independent LinkedIn Match Validator stage."""

from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from modules.auth.auth_dependencies import get_auth_db, get_current_user, require_csrf
from modules.validation.validation_manager import (
    get_validation_record,
    get_validation_summary,
    list_validation_records,
    review_validation_record,
    validate_extracted_posts,
)

router = APIRouter(prefix="/api/validation", tags=["validation"])


class ReviewValidationRequest(BaseModel):
    decision: str


class RunValidationRequest(BaseModel):
    original_query: str = ""
    search_mode: str | None = None
    use_llm: bool = False


@router.get("/summary")
def api_validation_summary(
    current_user: dict[str, Any] = Depends(get_current_user),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    return get_validation_summary(conn)


@router.get("")
def api_list_validation(
    status: str = "ALL",
    search_mode: str = "ALL",
    q: str = "",
    limit: int = 200,
    current_user: dict[str, Any] = Depends(get_current_user),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    items = list_validation_records(
        conn,
        status=status,
        search_mode=search_mode,
        q=q,
        limit=limit,
    )
    return {
        "items": items,
        "summary": get_validation_summary(conn),
    }


@router.get("/{validation_id}")
def api_get_validation(
    validation_id: int,
    current_user: dict[str, Any] = Depends(get_current_user),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    record = get_validation_record(conn, validation_id)
    if not record:
        raise HTTPException(status_code=404, detail="Validation record not found.")
    return record


@router.post("/{validation_id}/review")
def api_review_validation(
    validation_id: int,
    payload: ReviewValidationRequest,
    current_user: dict[str, Any] = Depends(require_csrf),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    try:
        with conn:
            updated = review_validation_record(
                conn,
                validation_id,
                decision=payload.decision,
                reviewer_user_id=current_user["user_id"],
            )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"success": True, "record": updated}


@router.post("/run")
def api_run_validation(
    payload: RunValidationRequest,
    current_user: dict[str, Any] = Depends(require_csrf),
    conn: sqlite3.Connection = Depends(get_auth_db),
):
    with conn:
        result = validate_extracted_posts(
            posts=None,
            original_query=payload.original_query,
            search_mode=payload.search_mode,
            use_llm=payload.use_llm,
            conn=conn,
            save_files=True,
        )
    return {
        "success": True,
        "total_posts": result["total_posts"],
        "valid_count": result["valid_count"],
        "invalid_count": result["invalid_count"],
        "review_count": result["review_count"],
        "persisted_count": result["persisted_count"],
    }
