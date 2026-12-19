"""Batch validation, file persistence, and SQLite storage for LinkedIn Match Validator."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from modules.ai_manager import MODE_B2B, MODE_RECRUITMENT, normalize_search_mode
from modules.database_manager import make_source_key
from modules.validation.match_validator import (
    MATCH_INVALID,
    MATCH_NEEDS_REVIEW,
    MATCH_VALID,
    validate_post_match,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
DATA_DIR = PROJECT_ROOT / "data"

RAW_POSTS_FILE = DATA_DIR / "linkedin_posts.json"
VALIDATION_RESULTS_FILE = DATA_DIR / "match_validation_results.json"
VALIDATED_POSTS_FILE = DATA_DIR / "validated_posts.json"
REJECTED_MATCH_FILE = DATA_DIR / "rejected_match_posts.json"
REVIEW_MATCH_FILE = DATA_DIR / "review_match_posts.json"


def _save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
    tmp.replace(path)


def _load_posts(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ("posts", "results", "records"):
            if isinstance(data.get(key), list):
                return data[key]
    return []


def persist_validation_results(
    conn: sqlite3.Connection,
    records: list[dict[str, Any]],
    *,
    user_search_id: int | None = None,
) -> int:
    """Upsert match validation results into SQLite and return count saved."""
    saved = 0
    for rec in records:
        mode = normalize_search_mode(rec.get("search_mode")) or MODE_RECRUITMENT
        source_key = str(rec.get("source_key") or "").strip()
        original_query = str(rec.get("original_query") or "").strip()
        if not source_key or not original_query:
            continue

        evidence_json = json.dumps(rec.get("matched_evidence") or [], ensure_ascii=False)
        conn.execute(
            """INSERT INTO match_validation_results (
                source_key, user_search_id, original_query, search_mode,
                post_url, activity_urn, linkedin_author, original_content,
                match_status, match_score,
                industry_match, location_match, intent_match, role_match,
                reason, matched_evidence, validator_engine
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(source_key, original_query, search_mode) DO UPDATE SET
                user_search_id = COALESCE(excluded.user_search_id, match_validation_results.user_search_id),
                match_status = excluded.match_status,
                match_score = excluded.match_score,
                industry_match = excluded.industry_match,
                location_match = excluded.location_match,
                intent_match = excluded.intent_match,
                role_match = excluded.role_match,
                reason = excluded.reason,
                matched_evidence = excluded.matched_evidence,
                validator_engine = excluded.validator_engine""",
            (
                source_key,
                user_search_id,
                original_query,
                mode,
                rec.get("post_url"),
                rec.get("activity_urn"),
                rec.get("linkedin_author"),
                rec.get("original_content"),
                rec["match_status"],
                int(rec["match_score"]),
                1 if rec.get("industry_match") else 0,
                1 if rec.get("location_match") else 0,
                1 if rec.get("intent_match") else 0,
                1 if rec.get("role_match") else 0,
                rec.get("reason"),
                evidence_json,
                rec.get("validator_engine", "DETERMINISTIC"),
            ),
        )
        saved += 1
    return saved


def validate_extracted_posts(
    posts: list[dict[str, Any]] | None = None,
    *,
    original_query: str = "",
    search_mode: str | None = None,
    search_context: dict[str, Any] | None = None,
    use_llm: bool = False,
    conn: sqlite3.Connection | None = None,
    user_search_id: int | None = None,
    save_files: bool = True,
) -> dict[str, Any]:
    """Validate a batch of extracted LinkedIn posts against the original query."""
    input_posts = posts if posts is not None else _load_posts(RAW_POSTS_FILE)
    mode = (
        normalize_search_mode(search_mode)
        or normalize_search_mode((search_context or {}).get("search_mode"))
        or MODE_RECRUITMENT
    )
    query = (
        (original_query or "").strip()
        or str((search_context or {}).get("original_query") or "").strip()
    )

    valid_posts: list[dict[str, Any]] = []
    invalid_posts: list[dict[str, Any]] = []
    review_posts: list[dict[str, Any]] = []
    validation_records: list[dict[str, Any]] = []

    for post in input_posts:
        if not isinstance(post, dict):
            continue
        post_query = query or str(post.get("search_query") or "").strip()
        result = validate_post_match(
            post,
            post_query,
            search_mode=mode,
            search_context=search_context,
            use_llm=use_llm,
        )
        source_key = make_source_key(post)

        enriched_post = dict(post)
        enriched_post["match_validation"] = result
        enriched_post["match_status"] = result["match_status"]
        enriched_post["match_score"] = result["match_score"]

        record = {
            "source_key": source_key,
            "original_query": post_query,
            "search_mode": mode,
            "post_url": post.get("post_url"),
            "activity_urn": post.get("activity_urn"),
            "linkedin_author": post.get("author") or post.get("linkedin_author"),
            "original_content": post.get("content") or post.get("original_content") or "",
            **result,
        }
        validation_records.append(record)

        status = result["match_status"]
        if status == MATCH_VALID:
            valid_posts.append(enriched_post)
        elif status == MATCH_NEEDS_REVIEW:
            review_posts.append(enriched_post)
        else:
            invalid_posts.append(enriched_post)

    if save_files:
        _save_json(VALIDATION_RESULTS_FILE, validation_records)
        _save_json(VALIDATED_POSTS_FILE, valid_posts)
        _save_json(REVIEW_MATCH_FILE, review_posts)
        _save_json(REJECTED_MATCH_FILE, invalid_posts)

    persisted_count = 0
    if conn is not None and validation_records:
        persisted_count = persist_validation_results(
            conn,
            validation_records,
            user_search_id=user_search_id,
        )

    return {
        "search_mode": mode,
        "original_query": query,
        "total_posts": len(validation_records),
        "valid_count": len(valid_posts),
        "invalid_count": len(invalid_posts),
        "review_count": len(review_posts),
        "persisted_count": persisted_count,
        "valid_posts": valid_posts,
        "review_posts": review_posts,
        "invalid_posts": invalid_posts,
        "records": validation_records,
    }


def _decode_validation_row(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    for bkey in ("industry_match", "location_match", "intent_match", "role_match"):
        d[bkey] = bool(d.get(bkey))
    raw_ev = d.get("matched_evidence")
    if isinstance(raw_ev, str):
        try:
            d["matched_evidence"] = json.loads(raw_ev)
        except Exception:
            d["matched_evidence"] = []
    elif raw_ev is None:
        d["matched_evidence"] = []
    return d


def list_validation_records(
    conn: sqlite3.Connection,
    *,
    status: str = "ALL",
    search_mode: str = "ALL",
    q: str = "",
    limit: int = 200,
) -> list[dict[str, Any]]:
    sql = "SELECT * FROM match_validation_results WHERE 1=1"
    params: list[Any] = []
    norm_status = (status or "ALL").strip().upper()
    if norm_status != "ALL":
        sql += " AND match_status = ?"
        params.append(norm_status)
    norm_mode = (search_mode or "ALL").strip().upper()
    if norm_mode != "ALL":
        resolved = normalize_search_mode(norm_mode)
        if resolved:
            sql += " AND search_mode = ?"
            params.append(resolved)
    if q:
        like = f"%{q}%"
        sql += " AND (original_query LIKE ? OR original_content LIKE ? OR linkedin_author LIKE ? OR reason LIKE ?)"
        params.extend([like, like, like, like])
    sql += " ORDER BY validation_id DESC LIMIT ?"
    params.append(max(1, min(limit, 500)))
    return [_decode_validation_row(r) for r in conn.execute(sql, params).fetchall()]


def get_validation_record(conn: sqlite3.Connection, validation_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM match_validation_results WHERE validation_id = ?",
        (validation_id,),
    ).fetchone()
    return _decode_validation_row(row) if row else None


def review_validation_record(
    conn: sqlite3.Connection,
    validation_id: int,
    *,
    decision: str,
    reviewer_user_id: int,
) -> dict[str, Any]:
    norm_decision = decision.strip().upper()
    if norm_decision not in {"APPROVED", "REJECTED"}:
        raise ValueError("Decision must be APPROVED or REJECTED.")
    new_status = MATCH_VALID if norm_decision == "APPROVED" else MATCH_INVALID
    cur = conn.execute(
        """UPDATE match_validation_results
        SET review_decision = ?,
            match_status = ?,
            reviewed_by = ?,
            reviewed_at = CURRENT_TIMESTAMP
        WHERE validation_id = ?""",
        (norm_decision, new_status, reviewer_user_id, validation_id),
    )
    if cur.rowcount == 0:
        raise LookupError("Validation record not found.")
    rec = get_validation_record(conn, validation_id)
    assert rec is not None
    return rec


def get_validation_summary(conn: sqlite3.Connection) -> dict[str, int]:
    rows = conn.execute(
        "SELECT match_status, COUNT(*) AS cnt FROM match_validation_results GROUP BY match_status"
    ).fetchall()
    counts = {str(r["match_status"]): int(r["cnt"]) for r in rows}
    valid_c = counts.get(MATCH_VALID, 0)
    invalid_c = counts.get(MATCH_INVALID, 0)
    review_c = counts.get(MATCH_NEEDS_REVIEW, 0)
    return {
        "total": valid_c + invalid_c + review_c,
        "valid": valid_c,
        "invalid": invalid_c,
        "needs_review": review_c,
    }
