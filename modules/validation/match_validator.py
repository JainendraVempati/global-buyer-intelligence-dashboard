"""Core LinkedIn Match Validator orchestrator.

Compares each extracted LinkedIn post against the user's ORIGINAL search query
using Qwen (Ollama) when enabled/available, with a deterministic synonym-aware
fallback for both RECRUITMENT and B2B_LEAD_GENERATION modes.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from modules.ai.qwen_client import call_qwen_json
from modules.ai_manager import MODE_B2B, MODE_RECRUITMENT, normalize_search_mode
from modules.validation.b2b_validator import validate_b2b_match
from modules.validation.recruitment_validator import validate_recruitment_match

MATCH_VALID = "VALID"
MATCH_INVALID = "INVALID"
MATCH_NEEDS_REVIEW = "NEEDS_REVIEW"
VALID_MATCH_STATUSES = frozenset({MATCH_VALID, MATCH_INVALID, MATCH_NEEDS_REVIEW})


class MatchValidationSchema(BaseModel):
    match_status: str = Field(description="VALID, INVALID, or NEEDS_REVIEW")
    match_score: int = Field(ge=0, le=100)
    industry_match: bool
    location_match: bool
    intent_match: bool
    role_match: bool
    reason: str
    matched_evidence: list[str] = Field(default_factory=list)


def _build_qwen_validation_prompt(
    post: dict[str, Any],
    original_query: str,
    search_mode: str,
    search_context: dict[str, Any] | None = None,
) -> str:
    content = str(post.get("content") or post.get("original_content") or "")[:3000]
    author = str(post.get("author") or post.get("linkedin_author") or "")
    search_query = str(post.get("search_query") or "")
    ctx_summary = ""
    if isinstance(search_context, dict):
        ctx_summary = (
            f"Industry: {search_context.get('industry')}\n"
            f"Location: {search_context.get('location')}\n"
            f"Target roles: {search_context.get('target_roles')}\n"
            f"Desired commercial roles: {search_context.get('desired_commercial_roles')}\n"
        )

    return f"""You are the LinkedIn Match Validator for RecruitIQ.
Your ONLY job is to decide whether the extracted LinkedIn post genuinely matches
the user's ORIGINAL search request (NOT whether it is a high-quality lead).

ORIGINAL USER REQUEST: {original_query}
SEARCH MODE: {search_mode}
{ctx_summary}
LINKEDIN SEARCH PHRASE USED: {search_query}
POST AUTHOR: {author}
POST CONTENT:
{content}

RULES:
- Compare against the ORIGINAL user request.
- Accept synonyms and equivalent domain terms.
- Strictly distinguish RECRUITMENT (jobs, C2C/W2/C2H, recruiters) from B2B_LEAD_GENERATION (buyers, retailers, importers, wholesalers, suppliers).
- Return VALID for strong matches, INVALID for clearly unrelated posts, NEEDS_REVIEW for uncertain or conflicting evidence.
- match_score is 0-100 relevance score (not probability of truth).
- Provide concrete short phrases from the post in matched_evidence.

Return ONLY valid JSON:
{{
  "match_status": "VALID",
  "match_score": 88,
  "industry_match": true,
  "location_match": true,
  "intent_match": true,
  "role_match": true,
  "reason": "Short factual explanation.",
  "matched_evidence": ["evidence phrase 1", "evidence phrase 2"]
}}
"""


def _normalize_validation_output(result: dict[str, Any], engine: str) -> dict[str, Any]:
    status = str(result.get("match_status") or MATCH_NEEDS_REVIEW).strip().upper()
    if status not in VALID_MATCH_STATUSES:
        status = MATCH_NEEDS_REVIEW
    try:
        score = max(0, min(100, int(result.get("match_score", 0))))
    except (TypeError, ValueError):
        score = 50
    evidence = result.get("matched_evidence") or []
    if not isinstance(evidence, list):
        evidence = [str(evidence)]
    evidence = [str(x).strip() for x in evidence if str(x).strip()][:10]
    return {
        "match_status": status,
        "match_score": score,
        "industry_match": bool(result.get("industry_match")),
        "location_match": bool(result.get("location_match")),
        "intent_match": bool(result.get("intent_match")),
        "role_match": bool(result.get("role_match")),
        "reason": str(result.get("reason") or "").strip(),
        "matched_evidence": evidence,
        "validator_engine": engine,
    }


def validate_post_match(
    post: dict[str, Any],
    original_query: str,
    *,
    search_mode: str | None = None,
    search_context: dict[str, Any] | None = None,
    use_llm: bool = False,
) -> dict[str, Any]:
    """Validate a single extracted LinkedIn post against the original user query.

    When use_llm=True, attempts Qwen (via Ollama) first and falls back cleanly
    to the deterministic validator if Ollama is unavailable.
    """
    mode = (
        normalize_search_mode(search_mode)
        or normalize_search_mode((search_context or {}).get("search_mode"))
        or MODE_RECRUITMENT
    )
    query = (original_query or "").strip() or str((search_context or {}).get("original_query") or post.get("search_query") or "").strip()

    # Optional smart hybrid mode: when use_llm=True, only invoke Qwen for ambiguous
    # NEEDS_REVIEW posts so 50+ extracted posts finish in seconds instead of ~40 minutes.
    if mode == MODE_B2B:
        result = validate_b2b_match(post, query, search_context=search_context)
    else:
        result = validate_recruitment_match(post, query, search_context=search_context)

    if use_llm and query and result.get("match_status") == MATCH_NEEDS_REVIEW:
        try:
            prompt = _build_qwen_validation_prompt(post, query, mode, search_context)
            parsed = call_qwen_json(prompt, MatchValidationSchema, temperature=0.1, max_retries=1)
            return _normalize_validation_output(parsed.model_dump(), engine="QWEN")
        except Exception:
            pass

    return _normalize_validation_output(result, engine="DETERMINISTIC")
