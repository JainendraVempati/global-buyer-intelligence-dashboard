"""Deterministic B2B match validation against the original user query."""

from __future__ import annotations

import re
from typing import Any

from modules.validation.recruitment_validator import (
    _canonical_locations,
    _expand_terms,
    _has_term,
    _norm,
    _STOP_WORDS,
)

_B2B_COMMERCIAL_TERMS = (
    "buyer", "buyers", "purchasing", "procurement", "sourcing", "importer", "importers",
    "exporter", "exporters", "wholesaler", "wholesalers", "wholesale", "distributor",
    "distributors", "retailer", "retailers", "retail", "store", "stores", "showroom",
    "supplier", "suppliers", "manufacturer", "manufacturers", "vendor", "moq", "fob",
    "cif", "b2b", "bulk", "container", "private label", "looking for suppliers",
    "product", "products", "catalog", "brand", "business", "trade", "closeout",
    "liquidation", "dealer", "dealers", "merchandising", "category manager",
)

_PURE_RECRUITMENT_TERMS = (
    "c2c", "corp to corp", "corp-to-corp", "w2", "c2h", "contract to hire", "1099",
    "send resume", "share resume", "submit resume", "urgent hiring", "java developer",
    "python developer", "software engineer", "bench sales", "consultant available",
    "h1b", "opt", "cpt", "gc ead", "interview slot", "hourly rate", "job opening",
    "we are hiring", "open position",
)

_B2B_BUYER_TERMS = (
    "buyer", "buyers", "importer", "importers", "retailer", "retailers", "wholesaler",
    "wholesalers", "distributor", "distributors", "purchasing", "procurement", "sourcing",
    "looking for suppliers", "seeking suppliers", "retail store", "store owner",
    "boutique", "showroom", "interior design", "interior designer", "home furnishing",
    "stockist", "dealer", "dealers", "merchandising", "category manager",
    "buying", "import", "retail", "shop", "ecommerce", "e-commerce",
)

_B2B_SELLER_TERMS = (
    "exporter", "exporters", "manufacturer", "manufacturers", "supplier", "suppliers",
    "factory direct", "wholesale supplier", "we manufacture", "we export", "we supply",
    "closeout", "liquidation",
)


def _extract_b2b_query_parts(original_query: str, search_context: dict[str, Any] | None) -> tuple[set[str], set[str], set[str]]:
    q_norm = _norm(original_query)
    ctx = search_context if isinstance(search_context, dict) else {}

    industry_terms: set[str] = set()
    raw_ind = str(ctx.get("industry") or "")
    for tok in re.findall(r"[a-z]{3,}", _norm(raw_ind)):
        if tok not in _STOP_WORDS:
            industry_terms.add(tok)

    for tok in re.findall(r"[a-z]{3,}", q_norm):
        if tok not in _STOP_WORDS:
            industry_terms.add(tok)

    desired_roles = {str(r).upper() for r in (ctx.get("desired_commercial_roles") or [])}
    if not desired_roles:
        if any(_has_term(q_norm, t) for t in ("buyer", "buyers", "importer", "importers", "retailer", "retailers", "wholesaler", "wholesalers", "distributor", "distributors", "purchasing", "procurement", "sourcing")):
            desired_roles.add("BUYER")
        if any(_has_term(q_norm, t) for t in ("seller", "sellers", "supplier", "suppliers", "manufacturer", "manufacturers", "exporter", "exporters")):
            desired_roles.add("SELLER")

    loc_raw = ""
    loc_obj = ctx.get("location")
    if isinstance(loc_obj, dict):
        loc_raw = " ".join(str(x or "") for x in (loc_obj.get("country"), loc_obj.get("raw_text"), *(loc_obj.get("regions") or [])))
    req_locations = _canonical_locations(f"{q_norm} {_norm(loc_raw)}")

    return industry_terms, desired_roles, req_locations


def validate_b2b_match(
    post: dict[str, Any],
    original_query: str,
    search_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate whether an extracted LinkedIn post matches a B2B_LEAD_GENERATION query."""
    content = str(post.get("content") or post.get("original_content") or "")
    author = str(post.get("author") or post.get("linkedin_author") or "")
    text = _norm(f"{content} {author}")

    if len(content.strip()) < 15:
        return {
            "match_status": "NEEDS_REVIEW",
            "match_score": 40,
            "industry_match": False,
            "location_match": False,
            "intent_match": False,
            "role_match": False,
            "reason": "Post content is too short to confidently validate B2B relevance.",
            "matched_evidence": [],
            "validator_engine": "DETERMINISTIC",
        }

    industry_terms, desired_roles, req_locations = _extract_b2b_query_parts(original_query, search_context)
    expanded_terms = _expand_terms(industry_terms)
    evidence: list[str] = []

    # 1. Pure recruitment check (reject C2C/W2 job posts in B2B mode)
    rec_hits = [t for t in _PURE_RECRUITMENT_TERMS if _has_term(text, t)]
    b2b_hits = [t for t in _B2B_COMMERCIAL_TERMS if _has_term(text, t)]
    is_pure_recruitment = bool(rec_hits) and not any(
        t in b2b_hits for t in ("buyer", "buyers", "importer", "importers", "retailer", "retailers", "wholesaler", "wholesalers", "wholesale", "moq", "fob", "cif", "private label", "closeout")
    )

    # 2. Industry match (with synonyms so exact wording isn't required)
    matched_core = sorted(t for t in industry_terms if _has_term(text, t))
    matched_synonyms = sorted(t for t in expanded_terms if t not in matched_core and _has_term(text, t))
    if matched_core:
        industry_match = True
        evidence.extend(matched_core[:5])
    elif matched_synonyms:
        industry_match = True
        evidence.extend(matched_synonyms[:4])
    elif not industry_terms:
        industry_match = True
    else:
        industry_match = False

    # 3. Intent & commercial role match
    intent_match = bool(b2b_hits) and not is_pure_recruitment
    for hit in b2b_hits[:3]:
        if hit not in evidence:
            evidence.append(hit)

    has_buyer_signal = any(_has_term(text, t) for t in _B2B_BUYER_TERMS)
    has_seller_signal = any(_has_term(text, t) for t in _B2B_SELLER_TERMS)
    wants_buyer = bool(desired_roles & {"BUYER", "IMPORTER", "RETAILER", "WHOLESALER", "DISTRIBUTOR", "PURCHASING_DECISION_MAKER"})
    wants_seller = bool(desired_roles & {"SELLER", "SUPPLIER", "MANUFACTURER", "EXPORTER"})

    if not desired_roles:
        role_match = intent_match
    elif wants_buyer and wants_seller:
        role_match = has_buyer_signal or has_seller_signal
    elif wants_buyer:
        role_match = has_buyer_signal
    elif wants_seller:
        role_match = has_seller_signal
    else:
        role_match = intent_match

    # 4. Location match (note: exporters mentioning target market still pass validation into Gemini/qualification,
    #    where qualification separates operating HQ from target market!)
    post_locations = _canonical_locations(text)
    if not req_locations:
        location_match = True
        location_conflict = False
    elif req_locations & post_locations:
        location_match = True
        location_conflict = False
        for loc in sorted(req_locations & post_locations):
            if loc.upper() not in evidence:
                evidence.append(loc.upper())
    elif post_locations and not (req_locations & post_locations):
        location_match = False
        location_conflict = True
    else:
        location_match = True
        location_conflict = False

    score = 0
    if industry_match:
        score += 40 if matched_core else 32
    if intent_match:
        score += 25
    if role_match:
        score += 20
    if location_match and not location_conflict:
        score += 15 if (req_locations and post_locations) else 10

    if is_pure_recruitment:
        return {
            "match_status": "INVALID",
            "match_score": min(score, 25),
            "industry_match": industry_match,
            "location_match": location_match,
            "intent_match": False,
            "role_match": False,
            "reason": f"Post is a recruitment/job post ({', '.join(rec_hits[:2])}) rather than a B2B business opportunity.",
            "matched_evidence": evidence[:8],
            "validator_engine": "DETERMINISTIC",
        }

    if not industry_match:
        return {
            "match_status": "INVALID",
            "match_score": min(score, 30),
            "industry_match": False,
            "location_match": location_match,
            "intent_match": intent_match,
            "role_match": role_match,
            "reason": f"Post does not match the requested B2B industry from '{original_query}'.",
            "matched_evidence": evidence[:8],
            "validator_engine": "DETERMINISTIC",
        }

    if intent_match and location_match and not location_conflict and score >= 62:
        return {
            "match_status": "VALID",
            "match_score": min(score, 100),
            "industry_match": True,
            "location_match": True,
            "intent_match": True,
            "role_match": role_match,
            "reason": f"The post matches the requested B2B search '{original_query}'.",
            "matched_evidence": evidence[:8],
            "validator_engine": "DETERMINISTIC",
        }

    if industry_match and (intent_match or location_match):
        # e.g. matches industry & commercial context but location/role is ambiguous -> NEEDS_REVIEW
        return {
            "match_status": "NEEDS_REVIEW",
            "match_score": max(score, 45),
            "industry_match": industry_match,
            "location_match": location_match,
            "intent_match": intent_match,
            "role_match": role_match,
            "reason": "Industry matches, but commercial role or location requires review before detailed qualification.",
            "matched_evidence": evidence[:8],
            "validator_engine": "DETERMINISTIC",
        }

    return {
        "match_status": "INVALID",
        "match_score": score,
        "industry_match": industry_match,
        "location_match": location_match,
        "intent_match": intent_match,
        "role_match": role_match,
        "reason": f"Post does not match the requested B2B search '{original_query}'.",
        "matched_evidence": evidence[:8],
        "validator_engine": "DETERMINISTIC",
    }
