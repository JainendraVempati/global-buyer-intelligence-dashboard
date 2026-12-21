"""Deterministic recruitment match validation against the original user query."""

from __future__ import annotations

import re
from typing import Any

_LOCATION_ALIASES: dict[str, set[str]] = {
    "usa": {
        "usa", "us", "u.s.", "u.s.a.", "united states", "america", "american",
        "texas", "tx", "california", "ca", "new york", "ny", "florida", "fl",
        "illinois", "il", "new jersey", "nj", "georgia", "ga", "ohio", "oh",
        "north carolina", "nc", "virginia", "va", "arizona", "az", "washington", "wa",
        "dallas", "austin", "houston", "chicago", "los angeles", "san francisco",
        "miami", "seattle", "atlanta", "boston", "denver", "phoenix", "remote us",
        "us remote", "remote usa", "remote - us", "cst", "est", "pst", "mst",
    },
    "canada": {
        "canada", "canadian", "ontario", "toronto", "vancouver", "montreal",
        "calgary", "ottawa", "quebec", "alberta", "british columbia", "winnipeg",
    },
    "uk": {
        "uk", "u.k.", "united kingdom", "britain", "england", "london", "manchester",
        "birmingham", "scotland", "wales",
    },
    "india": {
        "india", "indian", "delhi", "new delhi", "mumbai", "bengaluru", "bangalore",
        "hyderabad", "chennai", "pune", "noida", "gurgaon", "gurugram", "kolkata",
        "ahmedabad", "jaipur",
    },
    "uae": {"uae", "united arab emirates", "dubai", "abu dhabi", "sharjah"},
    "australia": {"australia", "australian", "sydney", "melbourne", "brisbane"},
    "japan": {"japan", "japanese", "tokyo", "osaka", "yokohama", "kyoto", "nagoya", "fukuoka", "sapporo"},
    "germany": {"germany", "german", "berlin", "munich", "frankfurt", "hamburg", "stuttgart", "cologne"},
    "france": {"france", "french", "paris", "lyon", "marseille", "toulouse"},
    "singapore": {"singapore", "singaporean"},
    "netherlands": {"netherlands", "dutch", "amsterdam", "rotterdam", "utrecht", "eindhoven"},
    "ireland": {"ireland", "irish", "dublin", "cork", "galway"},
    "switzerland": {"switzerland", "swiss", "zurich", "geneva", "basel"},
    "sweden": {"sweden", "swedish", "stockholm", "gothenburg"},
    "poland": {"poland", "polish", "warsaw", "krakow", "wroclaw"},
    "spain": {"spain", "spanish", "madrid", "barcelona"},
    "italy": {"italy", "italian", "milan", "rome"},
    "china": {"china", "chinese", "beijing", "shanghai", "shenzhen", "guangzhou"},
    "south korea": {"south korea", "korean", "seoul", "busan"},
    "brazil": {"brazil", "brazilian", "sao paulo", "rio de janeiro"},
    "mexico": {"mexico", "mexican", "mexico city", "guadalajara", "monterrey"},
    "new zealand": {"new zealand", "auckland", "wellington"},
    "saudi arabia": {"saudi arabia", "riyadh", "jeddah"},
    "qatar": {"qatar", "doha"},
    "philippines": {"philippines", "manila", "cebu"},
    "malaysia": {"malaysia", "kuala lumpur"},
    "indonesia": {"indonesia", "jakarta"},
    "vietnam": {"vietnam", "ho chi minh", "hanoi"},
}

_GENERIC_ROLE_WORDS = frozenset({
    "developer", "developers", "dev", "engineer", "engineers", "engineering",
    "programmer", "programmers", "architect", "architects", "consultant", "consultants",
    "specialist", "specialists", "analyst", "analysts", "manager", "managers",
    "lead", "senior", "junior", "mid", "staff", "principal", "associate",
    "full", "stack", "fullstack", "backend", "frontend", "software", "web",
    "application", "applications", "systems", "system", "technical", "tech",
    "it", "intern", "internship", "trainee", "fresher",
})

_STOP_WORDS = frozenset({
    "find", "looking", "for", "and", "the", "with", "from", "that", "this", "are",
    "in", "on", "at", "to", "of", "or", "is", "as", "by", "an", "a", "be", "need",
    "want", "seeking", "show", "me", "all", "get", "roles", "role", "jobs", "job",
    "positions", "position", "opportunities", "opportunity", "openings", "opening",
    "usa", "us", "united", "states", "canada", "uk", "india", "australia", "uae",
    "remote", "hybrid", "onsite", "contract", "full", "time", "fulltime", "part",
    "c2c", "w2", "c2h", "corp", "1099", "permanent", "perm", "fte",
    "buyers", "buyer", "sellers", "seller", "retailers", "retailer", "importers",
    "importer", "exporters", "exporter", "distributors", "distributor", "wholesale",
    "wholesalers", "wholesaler", "store", "owners", "companies", "businesses",
    "preferably", "experience", "senior", "junior", "lead", "staff", "principal",
    "new", "york", "san", "francisco", "los", "angeles", "north", "south", "east", "west",
})

_LOCATION_WORDS: frozenset[str] = frozenset(
    word
    for aliases in _LOCATION_ALIASES.values()
    for alias in aliases
    for word in re.findall(r"[a-z0-9]+", alias.lower())
)

_DOMAIN_SYNONYMS: list[set[str]] = [
    {"decor", "décor", "home decor", "home décor", "furnishing", "furnishings", "furniture", "interior", "interiors", "upholstery", "rug", "rugs", "lighting", "tableware", "handicraft", "handicrafts", "living room", "accent", "textile", "textiles"},
    {"java", "spring", "spring boot", "springboot", "j2ee", "jvm", "hibernate", "maven", "gradle", "microservices"},
    {"python", "django", "flask", "fastapi", "pandas", "numpy", "pyspark", "scikit"},
    {"javascript", "typescript", "node", "nodejs", "react", "angular", "vue", "nextjs", "frontend"},
    {"devops", "sre", "kubernetes", "k8s", "docker", "terraform", "ansible", "jenkins", "ci/cd", "cicd"},
    {"cloud", "aws", "azure", "gcp", "google cloud"},
    {"data", "sql", "snowflake", "databricks", "spark", "kafka", "etl", "bigquery", "data engineer", "analytics"},
    {"ml", "machine learning", "ai", "llm", "deep learning", "nlp", "pytorch", "tensorflow", "data scientist"},
    {"qa", "sdet", "selenium", "playwright", "cypress", "automation testing", "testing"},
    {"salesforce", "sfdc", "apex", "lwc"},
    {"sap", "abap", "s4hana", "s/4hana"},
]

_RECRUITMENT_INTENT_TERMS = (
    "hiring", "we are hiring", "looking for", "urgent requirement", "immediate requirement",
    "job requirement", "open position", "open role", "contract role", "full-time", "full time",
    "c2c", "corp to corp", "corp-to-corp", "w2", "c2h", "contract to hire", "1099",
    "send resume", "share resume", "share profile", "send profile", "recruiter", "staffing",
    "talent acquisition", "interview", "rate:", "duration:", "location:", "client:",
    "developer", "engineer", "architect", "analyst", "consultant", "manager", "designer",
    "years of experience", "yoe", "onsite", "hybrid", "remote",
)

_PURE_B2B_COMMERCIAL_TERMS = (
    "retail store", "retail business", "looking for suppliers", "seeking suppliers",
    "wholesale buyers", "bulk order", "moq", "fob", "cif", "container load",
    "private label", "factory direct", "export quality", "importers and wholesalers",
    "product catalog", "price list", "distributor inquiry", "sourcing from india",
    "showroom", "closeout", "liquidation",
)


def _norm(text: str | None) -> str:
    if not text:
        return ""
    return re.sub(r"\s+", " ", str(text).lower().replace("é", "e")).strip()


def _has_term(text: str, term: str) -> bool:
    if not term:
        return False
    norm_term = _norm(term)
    if " " in norm_term or "-" in norm_term or "/" in norm_term:
        return norm_term in text
    return bool(re.search(rf"\b{re.escape(norm_term)}\b", text))


from modules.filtering import _WORLD_COUNTRIES

def _canonical_locations(text: str) -> set[str]:
    found: set[str] = set()
    for canon, aliases in _LOCATION_ALIASES.items():
        if any(_has_term(text, alias) for alias in aliases):
            found.add(canon)
    for country in _WORLD_COUNTRIES:
        if _has_term(text, country):
            found.add(country)
    return found


def _expand_terms(terms: set[str]) -> set[str]:
    expanded = set(terms)
    for group in _DOMAIN_SYNONYMS:
        norm_group = {_norm(g) for g in group}
        if expanded & norm_group:
            expanded.update(norm_group)
    return expanded


def _extract_query_terms(original_query: str, search_context: dict[str, Any] | None) -> tuple[set[str], set[str], set[str]]:
    """Return (core_terms, contract_terms, requested_locations)."""
    q_norm = _norm(original_query)
    ctx = search_context if isinstance(search_context, dict) else {}

    core_terms: set[str] = set()
    for raw in (
        ctx.get("industry"),
        *(ctx.get("target_roles") or []),
        *(ctx.get("required_skills") or []),
    ):
        if raw:
            for tok in re.findall(r"[a-z0-9+#]{2,}", _norm(str(raw))):
                if tok not in _STOP_WORDS:
                    core_terms.add(tok)

    for tok in re.findall(r"[a-z0-9+#]{2,}", q_norm):
        if tok in _STOP_WORDS or tok in _LOCATION_WORDS:
            continue
        if len(tok) >= 3 or tok in {"ml", "ai", "qa", "go", "c#", "c++"}:
            core_terms.add(tok)

    contract_terms: set[str] = set()
    for raw_c in (*(ctx.get("contract_type") or []), *(ctx.get("employment_type") or [])):
        c_norm = _norm(str(raw_c))
        if "c2c" in c_norm or "corp" in c_norm:
            contract_terms.add("c2c")
        elif "w2" in c_norm:
            contract_terms.add("w2")
        elif "c2h" in c_norm or "contract to hire" in c_norm or "contract-to-hire" in c_norm:
            contract_terms.add("c2h")
        elif "1099" in c_norm:
            contract_terms.add("1099")
        elif "full" in c_norm or "perm" in c_norm or "fte" in c_norm:
            contract_terms.add("full-time")
        elif "contract" in c_norm:
            contract_terms.add("contract")

    if re.search(r"\b(c2c|corp[- ]to[- ]corp)\b", q_norm):
        contract_terms.add("c2c")
    if re.search(r"\bw2\b", q_norm):
        contract_terms.add("w2")
    if re.search(r"\b(c2h|contract[- ]to[- ]hire)\b", q_norm):
        contract_terms.add("c2h")
    if re.search(r"\b1099\b", q_norm):
        contract_terms.add("1099")
    if re.search(r"\b(full[- ]time|permanent|fte)\b", q_norm):
        contract_terms.add("full-time")

    loc_raw = ""
    loc_obj = ctx.get("location")
    if isinstance(loc_obj, dict):
        loc_raw = " ".join(str(x or "") for x in (loc_obj.get("country"), loc_obj.get("raw_text"), *(loc_obj.get("regions") or [])))
    req_locations = _canonical_locations(f"{q_norm} {_norm(loc_raw)}")

    return core_terms, contract_terms, req_locations


def _extract_post_contracts(text: str) -> set[str]:
    found: set[str] = set()
    if re.search(r"\b(c2c|corp[- ]to[- ]corp)\b", text):
        found.add("c2c")
    if re.search(r"\bw2\b", text):
        found.add("w2")
    if re.search(r"\b(c2h|contract[- ]to[- ]hire)\b", text):
        found.add("c2h")
    if re.search(r"\b1099\b", text):
        found.add("1099")
    if re.search(r"\b(full[- ]time|permanent|fte)\b", text):
        found.add("full-time")
    if re.search(r"\bcontract\b", text):
        found.add("contract")
    return found


def validate_recruitment_match(
    post: dict[str, Any],
    original_query: str,
    search_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate whether an extracted LinkedIn post matches a RECRUITMENT query."""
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
            "reason": "Post content is too short to confidently validate relevance.",
            "matched_evidence": [],
            "validator_engine": "DETERMINISTIC",
        }

    core_terms, contract_terms, req_locations = _extract_query_terms(original_query, search_context)
    expanded_terms = _expand_terms(core_terms)
    evidence: list[str] = []

    # 1. Domain / skill / industry match
    specific_terms = {t for t in core_terms if t not in _GENERIC_ROLE_WORDS}
    check_terms = specific_terms if specific_terms else core_terms
    expanded_specific = _expand_terms(check_terms) if specific_terms else expanded_terms

    matched_core = sorted(t for t in check_terms if _has_term(text, t))
    matched_synonyms = sorted(t for t in expanded_specific if t not in matched_core and _has_term(text, t))
    if matched_core:
        industry_match = True
        evidence.extend(matched_core[:5])
    elif matched_synonyms:
        industry_match = True
        evidence.extend(matched_synonyms[:4])
    elif not check_terms:
        industry_match = True
    else:
        industry_match = False

    # 2. Recruitment vs pure B2B intent check
    rec_hits = [t for t in _RECRUITMENT_INTENT_TERMS if _has_term(text, t)]
    b2b_hits = [t for t in _PURE_B2B_COMMERCIAL_TERMS if _has_term(text, t)]

    is_pure_b2b = bool(b2b_hits) and not any(
        t in rec_hits for t in ("hiring", "we are hiring", "urgent requirement", "c2c", "w2", "c2h", "recruiter", "staffing", "send resume", "share resume", "job requirement", "open position", "open role", "contract role")
    )
    intent_match = bool(rec_hits) and not is_pure_b2b
    for hit in rec_hits[:3]:
        if hit not in evidence:
            evidence.append(hit)

    # 3. Contract / role match
    post_contracts = _extract_post_contracts(text)
    if contract_terms:
        if contract_terms & post_contracts:
            role_match = True
            for c in sorted(contract_terms & post_contracts):
                if c.upper() not in evidence:
                    evidence.append(c.upper())
        elif "contract" in contract_terms and (post_contracts & {"c2c", "w2", "c2h", "1099"}):
            role_match = True
        elif not post_contracts and intent_match:
            # Post mentions hiring/recruiting but doesn't specify contract type -> needs review
            role_match = False
        else:
            role_match = False
    else:
        role_match = intent_match

    # 4. Location match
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
        # Requested country was specified, but post omitted any recognizable location:
        # do NOT mark location_match=True (cannot be auto-VALID; requires review/rejection).
        location_match = False
        location_conflict = False

    # 5. Scoring & status decision
    score = 0
    if industry_match:
        score += 40 if matched_core else 32
    if intent_match:
        score += 25
    if role_match:
        score += 20
    if location_match and not location_conflict:
        score += 15 if (req_locations and post_locations) else 10

    if is_pure_b2b:
        return {
            "match_status": "INVALID",
            "match_score": min(score, 30),
            "industry_match": industry_match,
            "location_match": location_match,
            "intent_match": False,
            "role_match": False,
            "reason": f"Post reflects B2B commercial activity ({', '.join(b2b_hits[:2])}) rather than a recruitment opportunity.",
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
            "reason": f"Post does not match the requested domain/skills from '{original_query}'.",
            "matched_evidence": evidence[:8],
            "validator_engine": "DETERMINISTIC",
        }

    if location_conflict:
        return {
            "match_status": "INVALID",
            "match_score": min(score, 45),
            "industry_match": industry_match,
            "location_match": False,
            "intent_match": intent_match,
            "role_match": role_match,
            "reason": f"Post location ({', '.join(sorted(post_locations)).upper()}) conflicts with requested location ({', '.join(sorted(req_locations)).upper()}).",
            "matched_evidence": evidence[:8],
            "validator_engine": "DETERMINISTIC",
        }

    if intent_match and role_match and score >= 70:
        return {
            "match_status": "VALID",
            "match_score": min(score, 100),
            "industry_match": True,
            "location_match": True,
            "intent_match": True,
            "role_match": True,
            "reason": f"The post matches the requested recruitment search '{original_query}'.",
            "matched_evidence": evidence[:8],
            "validator_engine": "DETERMINISTIC",
        }

    if score >= 45:
        return {
            "match_status": "NEEDS_REVIEW",
            "match_score": score,
            "industry_match": industry_match,
            "location_match": location_match,
            "intent_match": intent_match,
            "role_match": role_match,
            "reason": "Partial match with recruitment request; manual review recommended before AI analysis.",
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
        "reason": f"Post does not show sufficient recruitment relevance to '{original_query}'.",
        "matched_evidence": evidence[:8],
        "validator_engine": "DETERMINISTIC",
    }
