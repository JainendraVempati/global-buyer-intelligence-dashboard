import argparse
import calendar
import json
import os
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv
from google import genai
from google.genai import types

from modules.ai_manager import (
    MODE_B2B,
    MODE_RECRUITMENT,
    calibrate_b2b_confidence,
    get_post_date_status,
    infer_search_mode_from_posts,
    normalize_b2b_record,
    normalize_employment_fields,
    normalize_search_mode,
    parse_json_response,
    resolve_search_context,
)


# ---------------------------------------------------------
# PATHS AND CONFIGURATION
# ---------------------------------------------------------

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"

INPUT_FILE = DATA_DIR / "analyzed_posts.json"
FILTERED_FILE = DATA_DIR / "filtered_posts.json"
REVIEW_FILE = DATA_DIR / "manual_review_posts.json"
DUPLICATE_FILE = DATA_DIR / "possible_duplicates.json"
REJECTED_B2B_FILE = DATA_DIR / "rejected_b2b_posts.json"

MAX_AGE_MONTHS = 6

load_dotenv(PROJECT_ROOT / ".env")


# ---------------------------------------------------------
# JSON HELPERS
# ---------------------------------------------------------

def load_json(file_path):
    if not file_path.exists():
        raise FileNotFoundError(f"File not found: {file_path}")

    with open(file_path, "r", encoding="utf-8") as file:
        return json.load(file)


def save_json(file_path, data):
    file_path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = file_path.with_suffix(file_path.suffix + ".tmp")

    with open(temp_path, "w", encoding="utf-8") as file:
        json.dump(data, file, indent=4, ensure_ascii=False)

    temp_path.replace(file_path)


def get_post_records(data):
    """
    Accepts either:
      - A list of posts
      - {"results": [...]}
      - {"posts": [...]}
      - {"analyzed_posts": [...]}
    """
    if isinstance(data, list):
        return data

    if isinstance(data, dict):
        for key in ("results", "posts", "analyzed_posts"):
            if isinstance(data.get(key), list):
                return data[key]

    raise ValueError(
        "Unexpected JSON structure. Expected a list of posts "
        "or an object containing results/posts/analyzed_posts."
    )


def first_value(post, possible_keys, default=None):
    for key in possible_keys:
        value = post.get(key)
        if value not in (None, "", []):
            return value
    return default


# ---------------------------------------------------------
# SHARED DATE FILTERING
# ---------------------------------------------------------

def subtract_months(date_value, months):
    """Subtract calendar months without requiring extra packages."""
    month_index = date_value.month - 1 - months
    year = date_value.year + month_index // 12
    month = month_index % 12 + 1
    day = min(date_value.day, calendar.monthrange(year, month)[1])
    return date_value.replace(year=year, month=month, day=day)


def parse_linkedin_age(date_text):
    """
    Convert LinkedIn relative dates or absolute date strings to approximate age in days.
    Returns age in days, or None if it cannot parse the date.
    """
    if not date_text:
        return None

    text = str(date_text).lower().replace("•", "").replace("edited", "").strip()
    text = re.sub(r"\s+", " ", text)

    if not text:
        return None

    if text in {"just now", "now", "today"}:
        return 0
    if text == "yesterday":
        return 1

    patterns = [
        (r"\b(\d+)\s*(?:mo|mos|months?)\b", 30),
        (r"\b(\d+)\s*(?:y|yr|yrs|years?)\b", 365),
        (r"\b(\d+)\s*(?:w|wk|wks|weeks?)\b", 7),
        (r"\b(\d+)\s*(?:d|days?)\b", 1),
        (r"\b(\d+)\s*(?:h|hr|hrs|hours?)\b", 1 / 24),
        (r"\b(\d+)\s*(?:m|min|mins|minutes?)\b", 1 / 1440),
        (r"\b(\d+)\s*(?:s|sec|secs|seconds?)\b", 1 / 86400),
    ]

    for pattern, multiplier in patterns:
        match = re.search(pattern, text)
        if match:
            return int(int(match.group(1)) * multiplier)

    today = date.today()
    for fmt in (
        "%Y-%m-%d", "%Y/%m/%d", "%d-%m-%Y", "%d/%m/%Y",
        "%b %d, %Y", "%B %d, %Y", "%d %b %Y", "%d %B %Y",
    ):
        try:
            parsed = datetime.strptime(text, fmt).date()
            return max(0, (today - parsed).days)
        except ValueError:
            continue

    return None


def filter_by_date(post, today=None):
    """
    Shared six-month date filtering using calendar-aware evaluation.
    Returns 'KEEP', 'REJECT', or 'REVIEW'.
    """
    today = today or date.today()
    date_text = first_value(
        post,
        [
            "date_text",
            "post_age",
            "age",
            "posted_date",
            "date",
            "relative_date",
        ],
    )

    post["date_text_used"] = date_text
    status, reason = get_post_date_status(date_text, today=today)
    post["date_filter_reason"] = reason

    age_days = parse_linkedin_age(date_text)
    post["age_days"] = age_days
    if age_days is not None:
        post["estimated_post_date"] = (today - timedelta(days=age_days)).isoformat()

    if status == "eligible":
        post["date_status"] = "WITHIN_LIMIT"
        return "KEEP"

    if status == "old":
        post["date_status"] = "OLDER_THAN_LIMIT"
        return "REJECT"

    post["date_status"] = "DATE_UNVERIFIED"
    return "REVIEW"


# ---------------------------------------------------------
# SHARED LINKEDIN SOURCE CLASSIFICATION
# ---------------------------------------------------------

def classify_linkedin_source(post):
    """
    Distinguishes individual profiles, company pages, and group posts.
    """
    profile_url = first_value(
        post,
        [
            "recruiter_profile",
            "contact_linkedin_profile",
            "company_linkedin_url",
            "linkedin_profile_url",
            "profile_url",
            "author_profile_url",
        ],
        "",
    )

    parsed_url = urlparse(str(profile_url))
    path = parsed_url.path.lower()
    group_name = first_value(post, ["linkedin_group_name", "group_name"])

    if "/groups/" in path or (group_name and not profile_url):
        post["source_type"] = "LINKEDIN_GROUP"
        return

    if "/in/" in path:
        post["source_type"] = "INDIVIDUAL_PROFILE"
        return

    if "/company/" in path:
        post["source_type"] = "COMPANY_PAGE"
        return

    if profile_url:
        post["source_type"] = "OTHER_LINKEDIN_SOURCE"
        return

    post["source_type"] = "UNKNOWN_SOURCE"


# ---------------------------------------------------------
# RECRUITMENT NORMALIZATION & FILTERING
# ---------------------------------------------------------

def normalize_employment_types(post):
    """
    Separately normalize employment arrangement, contract type, and work mode.
    Also preserves employment_types_normalized for backward compatibility.
    """
    normalize_employment_fields(post)

    normalized = []
    for item in post.get("employment_arrangement", []):
        val = item.upper().replace("-", "_")
        if val not in normalized:
            normalized.append(val)
    for item in post.get("contract_type", []):
        val = item.upper().replace("-", "_")
        if val not in normalized:
            normalized.append(val)

    post["employment_types_normalized"] = normalized


_RECRUITMENT_GENERIC_WORDS = frozenset({
    "find", "looking", "for", "and", "the", "in", "of", "to", "with", "on", "at", "by",
    "jobs", "job", "roles", "role", "positions", "position", "openings", "opening",
    "opportunities", "opportunity", "developer", "developers", "dev", "engineer",
    "engineers", "engineering", "programmer", "programmers", "architect", "architects",
    "consultant", "consultants", "specialist", "specialists", "analyst", "analysts",
    "manager", "managers", "lead", "senior", "junior", "mid", "staff", "principal",
    "full", "stack", "fullstack", "backend", "frontend", "software", "web",
    "remote", "hybrid", "onsite", "contract", "fulltime", "permanent", "c2c", "w2", "c2h",
})


def _recruitment_specific_keywords(search_context: dict | None) -> list[str]:
    if not isinstance(search_context, dict):
        return []
    parts = [
        str(search_context.get("original_query") or ""),
        " ".join(str(x) for x in (search_context.get("required_skills") or [])),
        " ".join(str(x) for x in (search_context.get("target_roles") or [])),
    ]
    combined = " ".join(parts).lower()
    loc_words = {w for aliases in COUNTRY_ALIASES.values() for a in aliases for w in re.findall(r"[a-z0-9]+", a)}
    tokens: list[str] = []
    for tok in re.findall(r"[a-z0-9+#]{2,}", combined):
        if tok in _RECRUITMENT_GENERIC_WORDS or tok in loc_words:
            continue
        if (len(tok) >= 3 or tok in {"ml", "ai", "qa", "go", "c#", "c++"}) and tok not in tokens:
            tokens.append(tok)
    return tokens


def filter_recruitment_post(post, search_context: dict | None = None):
    """Apply recruitment-specific normalization, query-context filtering, and recruiter validation."""
    post["search_mode"] = MODE_RECRUITMENT
    normalize_employment_types(post)

    category = str(post.get("post_category") or "").strip().upper()
    if category == "JOB_REQUIREMENT" or post.get("is_job_requirement") is True:
        post["relevance_status"] = "RELEVANT_JOB"
    elif category in {"CANDIDATE_MARKETING", "BENCH_MARKETING"}:
        post["relevance_status"] = "CANDIDATE_OR_BENCH"
    elif category == "GENERAL_RECRUITMENT":
        post["relevance_status"] = "GENERAL_RECRUITMENT"
    else:
        post["relevance_status"] = "IRRELEVANT"

    # Enforce strict location & skill/domain alignment when search_context is provided
    if search_context and post.get("relevance_status") == "RELEVANT_JOB":
        req_country = _requested_country(search_context)
        if req_country:
            loc_parts = [
                str(post.get("country") or ""),
                " ".join(post.get("location") or []) if isinstance(post.get("location"), list) else str(post.get("location") or ""),
                str(post.get("original_content") or post.get("content") or "")[:600],
            ]
            post_country = _canonical_country(" ".join(loc_parts))
            if not post_country or post_country != req_country:
                post["qualification_status"] = "REJECTED_LOCATION"
                post["qualification_reason"] = f"Job location ({post_country or 'unverified'}) does not match requested country ({req_country.upper()})."
                post["relevance_status"] = "REJECTED_LOCATION"
                post["is_job_requirement"] = False
                post["post_category"] = "IRRELEVANT"

        if post.get("relevance_status") == "RELEVANT_JOB":
            spec_kws = _recruitment_specific_keywords(search_context)
            if spec_kws:
                rec_blob = " ".join([
                    str(post.get("job_title") or ""),
                    " ".join(post.get("related_titles") or []) if isinstance(post.get("related_titles"), list) else str(post.get("related_titles") or ""),
                    " ".join(post.get("required_skills") or []) if isinstance(post.get("required_skills"), list) else str(post.get("required_skills") or ""),
                    str(post.get("summary") or ""),
                    str(post.get("original_content") or post.get("content") or "")[:1200],
                ]).lower()
                if not any(re.search(rf"\b{re.escape(kw)}\b", rec_blob) if kw.isalnum() else kw in rec_blob for kw in spec_kws):
                    post["qualification_status"] = "REJECTED_ROLE"
                    post["qualification_reason"] = f"Job does not match requested skills/domain ({', '.join(spec_kws[:4])})."
                    post["relevance_status"] = "REJECTED_ROLE"
                    post["is_job_requirement"] = False
                    post["post_category"] = "IRRELEVANT"

    has_recruiter_contact = any([
        bool(post.get("recruiter_email")),
        bool(post.get("recruiter_phone")),
        bool(post.get("recruiter_profile")),
        bool(post.get("recruiter_name")),
    ])
    source_type = post.get("source_type")
    if has_recruiter_contact:
        post["recruiter_validation"] = "RECRUITER_CONTACT_FOUND"
    elif source_type == "INDIVIDUAL_PROFILE":
        post["recruiter_validation"] = "INDIVIDUAL_PROFILE_FOUND"
    elif source_type == "LINKEDIN_GROUP":
        post["recruiter_validation"] = "GROUP_NOT_INDIVIDUAL"
    elif source_type == "OTHER_LINKEDIN_SOURCE":
        post["recruiter_validation"] = "PROFILE_TYPE_UNVERIFIED"
    else:
        post["recruiter_validation"] = "PROFILE_NOT_FOUND"


# ---------------------------------------------------------
# B2B NORMALIZATION, QUALIFICATION & FILTERING
# ---------------------------------------------------------

SERVICE_PROVIDER_TERMS = (
    "freight forward", "ocean freight", "air freight", "sea freight", "logistics",
    "customs broker", "customs clearance", "clearing and forwarding", "shipping line",
    "3pl", "cargo", "container shipping", "supply chain service", "warehousing",
    "data to list", "b2b database", "lead list", "email list", "retailers list",
    "buyers list", "contact list", "lead generation agency", "lead-generation agency",
    "digital marketing agency", "seo agency", "marketing agency",
    "export intelligence", "import-export data", "trade intelligence", "trade data",
    "shipment data", "b2b research", "market research service", "rfq | b2b procurement",
    "b2b procurement & trade network",
)

UNRELATED_INDUSTRY_CLUSTERS = {
    "cannabis": ("cannabis", "marijuana", "cbd", "hemp", "thc", "dispensary"),
    "mobile_electronics": ("mobile accessories", "phone case", "charger", "earphone", "earbuds", "power bank", "screen protector", "consumer electronics", "smartphone"),
    "perfume": ("perfume", "perfumes", "fragrance", "fragrances", "cologne", "attar", "essential oil"),
    "food_spices": ("spice", "spices", "turmeric", "cumin", "cardamom", "dietary fiber", "food distribution", "beverages", "snacks", "agriculture", "pulses", "rice exporter"),
    "healthcare": ("healthcare", "pharma", "pharmaceutical", "medical device", "ayurvedic", "supplements", "nutraceutical", "surgical"),
    "cleaning": ("household cleaning", "cleaning product", "detergent", "disinfectant", "janitorial", "bleach", "dishwash"),
    "apparel": ("apparel", "garment", "clothing", "knitwear", "footwear", "fashion brand"),
}

COUNTRY_ALIASES = {
    "canada": {"canada", "ca", "canadian", "ontario", "toronto", "vancouver", "montreal", "calgary", "ottawa", "quebec", "alberta", "bc", "british columbia", "saskatoon", "winnipeg", "gta", "greater toronto area"},
    "usa": {"usa", "us", "u.s.", "u.s.a.", "united states", "united states of america", "america", "american", "texas", "california", "new york", "florida", "illinois", "new jersey", "georgia", "ohio", "north carolina", "virginia", "arizona", "washington", "dallas", "austin", "chicago", "los angeles", "miami", "houston"},
    "uk": {"uk", "u.k.", "united kingdom", "britain", "great britain", "england", "london", "manchester"},
    "india": {
        "india", "indian", "delhi", "new delhi", "mumbai", "jodhpur", "moradabad",
        "kolkata", "jaipur", "bengaluru", "bangalore", "chennai", "ahmedabad",
        "surat", "noida", "gurgaon", "gurugram", "gujarat", "rajkot", "maharashtra",
        "pune", "hyderabad", "rajasthan", "haryana", "panipat", "uttar pradesh",
        "tamil nadu", "karur", "tiruppur", "coimbatore", "ludhiana", "punjab", "kerala",
    },
    "china": {"china", "chinese", "qingdao", "shanghai", "shenzhen", "guangzhou", "ningbo", "beijing", "foshan"},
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

# Standard world countries so any country name (beyond the alias/city table above) is recognized dynamically
_WORLD_COUNTRIES = {
    "afghanistan", "albania", "algeria", "andorra", "angola", "argentina", "armenia",
    "austria", "azerbaijan", "bahrain", "bangladesh", "belarus", "belgium", "belize",
    "benin", "bhutan", "bolivia", "bosnia", "botswana", "brunei", "bulgaria",
    "cambodia", "cameroon", "chile", "colombia", "costa rica", "croatia", "cuba",
    "cyprus", "czech republic", "czechia", "denmark", "dominican republic", "ecuador",
    "egypt", "el salvador", "estonia", "ethiopia", "fiji", "finland", "georgia",
    "ghana", "greece", "guatemala", "haiti", "honduras", "hong kong", "hungary",
    "iceland", "iran", "iraq", "israel", "jamaica", "jordan", "kazakhstan", "kenya",
    "kuwait", "kyrgyzstan", "laos", "latvia", "lebanon", "libya", "lithuania",
    "luxembourg", "madagascar", "malawi", "maldives", "mali", "malta", "mauritius",
    "moldova", "monaco", "mongolia", "montenegro", "morocco", "mozambique", "myanmar",
    "namibia", "nepal", "nicaragua", "niger", "nigeria", "north macedonia", "norway",
    "oman", "pakistan", "palestine", "panama", "paraguay", "peru", "portugal",
    "puerto rico", "romania", "russia", "rwanda", "senegal", "serbia", "slovakia",
    "slovenia", "somalia", "south africa", "sri lanka", "sudan", "syria", "taiwan",
    "tajikistan", "tanzania", "thailand", "tunisia", "turkey", "turkiye", "turkmenistan",
    "uganda", "ukraine", "uruguay", "uzbekistan", "venezuela", "yemen", "zambia", "zimbabwe",
}


def _canonical_country(text: str | None) -> str | None:
    if not text:
        return None
    low = str(text).strip().lower()
    for canon, aliases in COUNTRY_ALIASES.items():
        if any(re.search(rf"\b{re.escape(alias)}\b", low) for alias in aliases):
            return canon
    for country in _WORLD_COUNTRIES:
        if re.search(rf"\b{re.escape(country)}\b", low):
            return country
    return None


def _requested_country(search_context: dict | None) -> str | None:
    if not isinstance(search_context, dict):
        return None
    loc = search_context.get("location") or {}
    if isinstance(loc, dict):
        raw = loc.get("country") or loc.get("raw_text")
        if raw:
            canon = _canonical_country(str(raw))
            if canon:
                return canon
            # Fall back to the AI-extracted country/location string itself
            if loc.get("country"):
                return str(loc["country"]).strip().lower()
    orig = search_context.get("original_query") or ""
    return _canonical_country(str(orig))


def _industry_keywords(search_context: dict | None) -> list[str]:
    if not isinstance(search_context, dict):
        return []
    text_parts = [
        str(search_context.get("industry") or ""),
        str(search_context.get("original_query") or ""),
        " ".join(search_context.get("target_audiences") or []),
    ]
    combined = " ".join(text_parts).lower()
    stop = {
        "find", "looking", "for", "and", "the", "in", "of", "to", "with", "usa", "us",
        "united", "states", "canada", "uk", "buyers", "buyer", "sellers", "seller",
        "importers", "importer", "exporters", "exporter", "distributors", "distributor",
        "wholesale", "retailers", "retailer", "store", "owners", "decision", "makers",
        "purchasing", "managers", "companies", "businesses", "b2b", "leads",
    }
    words = [w for w in re.findall(r"[a-z]{3,}", combined) if w not in stop]
    # Expand common domain synonyms so furniture/home decor/furnishings match cleanly
    expanded = set(words)
    if expanded & {"furniture", "furnishing", "furnishings", "decor", "décor", "home"}:
        expanded.update({"furniture", "furnishing", "furnishings", "decor", "décor", "interior", "sofa", "chair", "table", "cabinet", "bed", "wood", "wooden", "handicraft", "handicrafts", "upholstery", "lighting", "rug", "rugs", "textile", "tableware"})
    return sorted(expanded)


def qualify_b2b_lead(post: dict, search_context: dict | None = None) -> dict:
    """
    B2B Lead Qualification Engine:
    1. Rejects non-business / irrelevant / service-provider spam (freight forwarders, data lists) when product leads are requested.
    2. Checks industry match against target industry/query keywords.
    3. Checks actual business location against requested country (separating target_market from headquarters).
    4. Checks evidence sufficiency and calibrates confidence.
    """
    normalize_b2b_record(post, search_context=search_context)

    # 1. Service provider / spam check (unless user explicitly asked for logistics/agencies/data)
    ctx_text = " ".join([
        str((search_context or {}).get("original_query") or ""),
        str((search_context or {}).get("industry") or ""),
    ]).lower()
    wants_service_provider = any(t in ctx_text for t in ("freight", "logistics", "shipping", "forwarder", "agency", "data provider", "research"))

    lead_class = str(post.get("lead_classification") or "").upper()
    core_ind_blob = " ".join([
        str(post.get("business_category") or ""),
        str(post.get("business_type") or ""),
        " ".join(post.get("products") or []),
    ]).lower()
    blob = " ".join([
        str(post.get("business_name") or ""),
        core_ind_blob,
        str(post.get("summary") or ""),
        str(post.get("original_content") or "")[:400],
    ]).lower()

    if not wants_service_provider and (
        lead_class == "SERVICE_PROVIDER"
        or any(term in blob for term in SERVICE_PROVIDER_TERMS)
    ):
        post["qualification_status"] = "REJECTED_SERVICE_PROVIDER"
        post["qualification_reason"] = "Logistics, freight, agency, export-intelligence, or data-list provider rather than target product business."
        post["is_business_lead"] = False
        post["post_category"] = "IRRELEVANT"
        return post

    # Phase 12: Distinguish B2B matching platforms/intermediaries from actual buyers
    platform_terms = (
        "b2b matching platform",
        "matching platform",
        "trade portal",
        "sourcing platform",
        "matchmaking platform",
        "gsf match",
    )
    if lead_class in {"INTERMEDIARY_PLATFORM", "PLATFORM", "MARKETPLACE"} or any(
        term in blob for term in platform_terms
    ):
        post["lead_classification"] = "INTERMEDIARY_PLATFORM"
        post["buyer_status"] = "NOT_BUYER"
        post["qualification_status"] = "REJECTED_ROLE"
        post["qualification_reason"] = "B2B matching platform or intermediary rather than a direct buyer."
        post["is_business_lead"] = False
        post["post_category"] = "IRRELEVANT"
        return post

    # Phase 12: Prevent closeout/liquidation sellers from being misclassified as CONFIRMED_BUYER
    closeout_terms = ("buy sell closeouts", "closeout", "liquidator", "liquidation")
    if any(term in blob for term in closeout_terms) and "looking to buy" not in blob:
        post["business_role"] = "SELLER"
        post["buyer_status"] = "NOT_BUYER"
        if lead_class in {"BUYER", "IMPORTER", "BUYING_AGENT", ""}:
            post["lead_classification"] = "SELLER"
            lead_class = "SELLER"

    category = str(post.get("post_category") or "IRRELEVANT").upper()
    if category == "IRRELEVANT":
        post["qualification_status"] = "IRRELEVANT"
        post["qualification_reason"] = post.get("evidence_notes") or "Marked irrelevant by AI analysis."
        post["is_business_lead"] = False
        return post

    if category == "GENERAL_B2B":
        post["qualification_status"] = "GENERAL_B2B"
        post["qualification_reason"] = "General B2B commentary without a specific actionable business entity."
        post["is_business_lead"] = False
        return post

    # 2. Industry match check (reject unrelated industries & keyword-only false positives)
    industry_match = str(post.get("industry_match") or "").upper()
    ind_keywords = _industry_keywords(search_context)
    if industry_match == "NONE":
        post["qualification_status"] = "REJECTED_INDUSTRY"
        post["qualification_reason"] = "Business industry does not match requested search industry."
        post["is_business_lead"] = False
        post["post_category"] = "IRRELEVANT"
        return post

    # Deterministic unrelated-industry guard against core business category/products
    for cluster_name, terms in UNRELATED_INDUSTRY_CLUSTERS.items():
        if not any(t in ctx_text for t in terms):
            if any(re.search(rf"\b{re.escape(t)}\b", core_ind_blob) for t in terms):
                post["qualification_status"] = "REJECTED_INDUSTRY"
                post["qualification_reason"] = f"Core business belongs to unrelated industry ({cluster_name.replace('_', ' ')}) rather than requested industry."
                post["is_business_lead"] = False
                post["post_category"] = "IRRELEVANT"
                return post

    # Verify core category/products overlap with target industry keywords (avoid keyword-only post matches)
    if ind_keywords and industry_match != "EXACT":
        if not any(kw in core_ind_blob for kw in ind_keywords):
            post["qualification_status"] = "REJECTED_INDUSTRY"
            post["qualification_reason"] = "Core business category/products do not match requested industry (keyword-only post mention)."
            post["is_business_lead"] = False
            post["post_category"] = "IRRELEVANT"
            return post

    # 3. Location / country match check
    req_country = _requested_country(search_context)
    loc_match = str(post.get("location_match") or "UNKNOWN").upper()
    biz_loc_text = " ".join([
        str(post.get("country") or ""),
        " ".join(post.get("location") or []),
    ]).strip()
    biz_country = _canonical_country(biz_loc_text)

    if req_country:
        if loc_match in {"MISMATCH", "TARGET_MARKET_ONLY"}:
            post["qualification_status"] = "REJECTED_LOCATION"
            post["qualification_reason"] = f"Business is outside requested country ({req_country.upper()})."
            post["is_business_lead"] = False
            post["post_category"] = "IRRELEVANT"
            return post
        if biz_country and biz_country != req_country:
            post["qualification_status"] = "REJECTED_LOCATION"
            post["qualification_reason"] = f"Business location ({biz_loc_text}) does not match requested country ({req_country.upper()})."
            post["is_business_lead"] = False
            post["post_category"] = "IRRELEVANT"
            return post
        if not biz_country and loc_match == "UNKNOWN":
            # Missing location when a specific country was requested -> low confidence or reject
            post["qualification_status"] = "REJECTED_LOCATION"
            post["qualification_reason"] = f"Business location unverified; requested {req_country.upper()}."
            post["is_business_lead"] = False
            post["post_category"] = "IRRELEVANT"
            return post

    # 4. Role / target check (reject unrequested exporters; separate primary targets vs secondary suppliers)
    desired_roles = {str(r).upper() for r in ((search_context or {}).get("desired_commercial_roles") or [])}
    wants_only_buyers = bool(desired_roles) and not (desired_roles & {"MANUFACTURER", "EXPORTER", "SELLER", "SUPPLIER"})
    if wants_only_buyers and lead_class == "EXPORTER":
        post["qualification_status"] = "REJECTED_ROLE"
        post["qualification_reason"] = "Exporter pitching products rather than requested buyer/importer/retailer/wholesaler."
        post["is_business_lead"] = False
        post["post_category"] = "IRRELEVANT"
        return post

    # 5. Evidence sufficiency check
    has_identity = bool(post.get("business_name") or post.get("website") or post.get("contact_email"))
    if not has_identity:
        post["qualification_status"] = "LOW_EVIDENCE"
        post["qualification_reason"] = "Insufficient business identity or contact evidence."
        post["is_business_lead"] = False
        post["post_category"] = "IRRELEVANT"
        return post

    post["qualification_status"] = "QUALIFIED"
    if post.get("lead_tier") == "SECONDARY_SUPPLIER":
        post["qualification_reason"] = "Matches target industry & location as a manufacturer/supplier (secondary to primary buyer target)."
    elif post.get("buyer_status") == "CONFIRMED_BUYER":
        post["qualification_reason"] = "Confirmed buyer/importer with explicit sourcing intent in target industry."
    elif post.get("buyer_status") == "POTENTIAL_BUYER":
        post["qualification_reason"] = "Potential buyer (retailer/wholesaler/distributor) in target industry; purchasing intent inferred."
    else:
        post["qualification_reason"] = "Matches target industry, location, and commercial evidence."
    post["is_business_lead"] = True
    post["confidence"] = calibrate_b2b_confidence(post, search_context)
    return post


def filter_b2b_post(post, search_context: dict | None = None):
    """Apply B2B-specific qualification, normalization, and decision-maker validation."""
    qualify_b2b_lead(post, search_context=search_context)

    status = post.get("qualification_status")
    if status == "QUALIFIED":
        post["relevance_status"] = "RELEVANT_B2B_LEAD"
    elif status == "GENERAL_B2B":
        post["relevance_status"] = "GENERAL_B2B"
    else:
        post["relevance_status"] = status or "IRRELEVANT"

    has_person = bool(post.get("contact_person"))
    has_direct_channel = any([
        bool(post.get("contact_email")),
        bool(post.get("contact_phone")),
        bool(post.get("contact_linkedin_profile")),
    ])
    has_business_channel = any([
        has_direct_channel,
        bool(post.get("website")),
        bool(post.get("company_linkedin_url")),
        bool(post.get("business_name")),
    ])

    if has_person and has_direct_channel:
        post["decision_maker_validation"] = "DECISION_MAKER_IDENTIFIED"
    elif has_business_channel:
        post["decision_maker_validation"] = "BUSINESS_CONTACT_FOUND"
    elif post.get("source_type") == "LINKEDIN_GROUP":
        post["decision_maker_validation"] = "GROUP_SOURCE_ONLY"
    else:
        post["decision_maker_validation"] = "NO_DIRECT_CONTACT"


# ---------------------------------------------------------
# GEMINI SEMANTIC DUPLICATE DETECTION (NATIVE GENAI SDK)
# ---------------------------------------------------------

def create_gemini_client():
    api_key = os.getenv("GEMINI_API_KEY")
    model_name = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")

    if not api_key:
        print("GEMINI_API_KEY not found. Duplicate detection skipped.")
        return None, model_name

    try:
        return genai.Client(api_key=api_key), model_name
    except Exception as error:
        print(f"Could not initialize Gemini client: {error}")
        return None, model_name


def _apply_duplicate_groups(posts, groups, prefix):
    valid_groups = []
    post_numbers_set = {str(post.get("post_number")) for post in posts if post.get("post_number") is not None}

    for index, group in enumerate(groups or [], start=1):
        if not isinstance(group, dict):
            continue
        numbers = group.get("post_numbers", [])
        if not isinstance(numbers, list) or len(numbers) < 2:
            continue

        valid_numbers = [
            number for number in numbers
            if str(number) in post_numbers_set
        ]
        if len(valid_numbers) < 2:
            continue

        group_id = f"{prefix}-{index}"
        group["group_id"] = group_id
        group["post_numbers"] = valid_numbers
        valid_num_strs = {str(n) for n in valid_numbers}

        for post in posts:
            if str(post.get("post_number")) in valid_num_strs:
                post["duplicate_status"] = "POSSIBLE_DUPLICATE"
                post["duplicate_group"] = group_id

        valid_groups.append(group)

    for post in posts:
        post.setdefault("duplicate_status", "NO_DUPLICATE_FOUND")

    return valid_groups


def detect_recruitment_duplicates(posts, client=None, model_name=None):
    """
    Compare eligible JOB_REQUIREMENT posts using native Google GenAI SDK
    to flag likely duplicate job postings without deleting records.
    """
    job_posts = [
        p for p in posts
        if str(p.get("post_category") or "").upper() == "JOB_REQUIREMENT"
        or p.get("is_job_requirement") is True
    ]

    if len(job_posts) < 2:
        for post in job_posts:
            post.setdefault("duplicate_status", "NO_DUPLICATE_FOUND")
        return []

    if client is None:
        client, detected_model = create_gemini_client()
        model_name = model_name or detected_model

    if client is None:
        for post in job_posts:
            post["duplicate_status"] = "NOT_CHECKED"
        return []

    comparison_data = [
        {
            "post_number": post.get("post_number"),
            "post_id": post.get("post_id"),
            "job_title": post.get("job_title"),
            "company_name": post.get("company_name") or post.get("vendor_name"),
            "required_skills": post.get("required_skills") or post.get("skills") or [],
            "location": post.get("location") or [],
            "experience": post.get("experience"),
            "employment_arrangement": post.get("employment_arrangement") or post.get("employment_type") or [],
            "contract_type": post.get("contract_type") or [],
            "work_mode": post.get("work_mode"),
            "content": post.get("original_content") or post.get("content") or "",
        }
        for post in job_posts
    ]

    prompt = f"""
You are comparing recruitment job requirement posts.

Identify posts that appear to describe the exact same job requirement
or repeated versions of the same opening.

Do not classify posts as duplicates just because they share:
- A similar job title (e.g., Java Developer)
- Common skills (e.g., Spring Boot, AWS)
- An employment arrangement or contract type (e.g., C2C)
- A broad location (e.g., USA)

Compare the complete requirement: responsibilities, skills, experience,
specific location, vendor/company, rate, and wording.
Be conservative: mark possible duplicates only when there is strong evidence.

Return ONLY valid JSON:
{{
  "duplicate_groups": [
    {{
      "post_numbers": [1, 2],
      "confidence": "HIGH",
      "reason": "Short explanation"
    }}
  ]
}}

If none exist, return {{"duplicate_groups": []}}.

Posts:
{json.dumps(comparison_data, ensure_ascii=False)}
"""

    try:
        response = client.models.generate_content(
            model=model_name or os.getenv("GEMINI_MODEL", "gemini-2.5-flash"),
            contents=prompt,
            config=types.GenerateContentConfig(
                temperature=0,
                response_mime_type="application/json",
            ),
        )
        result = parse_json_response(response.text)
        return _apply_duplicate_groups(job_posts, result.get("duplicate_groups", []), "JOB-DUP")
    except Exception as error:
        print(f"Gemini recruitment duplicate detection failed: {error}")
        for post in job_posts:
            post["duplicate_status"] = "NOT_CHECKED"
        return []


def _normalize_company_token(name: str | None) -> str:
    if not name:
        return ""
    low = re.sub(r"\b(inc|incorporated|llc|ltd|limited|corp|corporation|co|company|pvt|private|gmbh|llp|lp|plc)\b", "", str(name).lower())
    return re.sub(r"[^a-z0-9]+", "", low)


def _deterministic_b2b_duplicates(lead_posts):
    """Group exact business duplicates by normalized business_name, website, company_linkedin_url, or contact_email."""
    buckets: dict[str, list] = {}
    for post in lead_posts:
        bname = _normalize_company_token(post.get("business_name"))
        site = re.sub(r"^https?://(www\.)?", "", str(post.get("website") or "").lower()).strip("/")
        comp_li = str(post.get("company_linkedin_url") or "").lower().rstrip("/")
        emails = [e.lower() for e in (post.get("contact_email") or []) if e]

        keys = []
        if bname and len(bname) >= 3:
            keys.append("name:" + bname)
        if site:
            keys.append("site:" + site)
        if comp_li:
            keys.append("li:" + comp_li)
        for em in emails:
            keys.append("email:" + em)

        for k in keys:
            buckets.setdefault(k, []).append(post)

    groups = []
    seen_sets: set[tuple[int, ...]] = set()
    for key, matched in buckets.items():
        if len(matched) < 2:
            continue
        nums = sorted({p.get("post_number") for p in matched if p.get("post_number") is not None})
        if len(nums) < 2:
            continue
        sig = tuple(nums)
        if sig in seen_sets:
            continue
        seen_sets.add(sig)
        groups.append({
            "post_numbers": nums,
            "confidence": "HIGH",
            "reason": f"Matched business identity ({key.split(':', 1)[0]}).",
        })
    return groups


def detect_b2b_duplicates(posts, client=None, model_name=None):
    """
    Compare eligible BUSINESS_LEAD posts using deterministic identity matching
    and native Google GenAI SDK.
    Distinct businesses offering or seeking similar products are NOT duplicates.
    """
    lead_posts = [
        p for p in posts
        if str(p.get("post_category") or "").upper() == "BUSINESS_LEAD"
        or p.get("is_business_lead") is True
    ]

    if len(lead_posts) < 2:
        for post in lead_posts:
            post.setdefault("duplicate_status", "NO_DUPLICATE_FOUND")
        return []

    det_groups = _deterministic_b2b_duplicates(lead_posts)

    if client is None:
        client, detected_model = create_gemini_client()
        model_name = model_name or detected_model

    if client is None:
        if det_groups:
            return _apply_duplicate_groups(lead_posts, det_groups, "B2B-DUP")
        for post in lead_posts:
            post["duplicate_status"] = "NOT_CHECKED"
        return []

    comparison_data = [
        {
            "post_number": post.get("post_number"),
            "post_id": post.get("post_id"),
            "business_name": post.get("business_name"),
            "business_type": post.get("business_type"),
            "business_role": post.get("business_role"),
            "products": post.get("products") or [],
            "location": post.get("location") or [],
            "contact_person": post.get("contact_person"),
            "contact_email": post.get("contact_email") or [],
            "website": post.get("website"),
            "content": post.get("original_content") or post.get("content") or "",
        }
        for post in lead_posts
    ]

    prompt = f"""
You are comparing B2B commercial business lead posts.

Identify posts that represent the SAME business/contact repeating
the SAME promotional post or duplicate commercial listing.

CRITICAL RULE:
Two DIFFERENT businesses selling, importing, or buying similar products
(e.g., two different home decor exporters or two different retailers)
are NOT duplicates! Never group different companies as duplicates.

Only group posts when:
- They come from the same business name, website, email, or contact person, AND
- They advertise essentially the same offer or repeated post.

Return ONLY valid JSON:
{{
  "duplicate_groups": [
    {{
      "post_numbers": [1, 2],
      "confidence": "HIGH",
      "reason": "Short explanation"
    }}
  ]
}}

If none exist, return {{"duplicate_groups": []}}.

Posts:
{json.dumps(comparison_data, ensure_ascii=False)}
"""

    try:
        response = client.models.generate_content(
            model=model_name or os.getenv("GEMINI_MODEL", "gemini-2.5-flash"),
            contents=prompt,
            config=types.GenerateContentConfig(
                temperature=0,
                response_mime_type="application/json",
            ),
        )
        result = parse_json_response(response.text)
        combined_groups = det_groups + (result.get("duplicate_groups") or [])
        return _apply_duplicate_groups(lead_posts, combined_groups, "B2B-DUP")
    except Exception as error:
        print(f"Gemini B2B duplicate detection failed: {error}")
        if det_groups:
            return _apply_duplicate_groups(lead_posts, det_groups, "B2B-DUP")
        for post in lead_posts:
            post["duplicate_status"] = "NOT_CHECKED"
        return []


def detect_semantic_duplicates(posts, search_mode=None):
    """Mode-aware semantic duplicate detection dispatcher."""
    if len(posts) < 2:
        for post in posts:
            post.setdefault("duplicate_status", "NO_DUPLICATE_FOUND")
        return []

    mode = normalize_search_mode(search_mode)
    b2b_posts = [p for p in posts if detect_post_mode(p, mode) == MODE_B2B]
    rec_posts = [p for p in posts if detect_post_mode(p, mode) == MODE_RECRUITMENT]

    client, model_name = create_gemini_client()
    groups = []
    if rec_posts:
        groups.extend(detect_recruitment_duplicates(rec_posts, client=client, model_name=model_name))
    if b2b_posts:
        groups.extend(detect_b2b_duplicates(b2b_posts, client=client, model_name=model_name))

    for post in posts:
        post.setdefault("duplicate_status", "NO_DUPLICATE_FOUND")

    return groups


# ---------------------------------------------------------
# MODE DETECTION & MAIN FILTERING PIPELINE
# ---------------------------------------------------------

def detect_post_mode(post, default_mode=None):
    explicit = normalize_search_mode(post.get("search_mode"))
    if explicit:
        return explicit

    category = str(post.get("post_category") or "").strip().upper()
    if category in {"BUSINESS_LEAD", "GENERAL_B2B"} or post.get("is_business_lead") is True:
        return MODE_B2B
    if category in {"JOB_REQUIREMENT", "CANDIDATE_MARKETING", "BENCH_MARKETING", "GENERAL_RECRUITMENT"}:
        return MODE_RECRUITMENT

    if default_mode:
        return default_mode

    return infer_search_mode_from_posts([post])


def run_filtering(search_mode: str | None = None, search_context: dict | None = None):
    print("\n======================================")
    print("    MODE-AWARE INTELLIGENCE FILTER")
    print("======================================\n")

    raw_data = load_json(INPUT_FILE)
    posts = get_post_records(raw_data)

    default_mode = normalize_search_mode(search_mode) or infer_search_mode_from_posts(posts)
    active_context = resolve_search_context(posts, search_context)
    print(f"Default search mode: {default_mode}")
    print(f"Total analyzed posts: {len(posts)}")

    eligible_posts = []
    rejected_posts = []
    review_posts = []
    rejected_b2b = []

    today = date.today()

    # Step 1: Shared date filtering, shared source classification, and mode-specific qualification.
    for post in posts:
        if not isinstance(post, dict):
            continue

        date_result = filter_by_date(post, today=today)
        classify_linkedin_source(post)

        post_mode = detect_post_mode(post, default_mode=default_mode)
        if post_mode == MODE_B2B:
            filter_b2b_post(post, search_context=active_context)
            if post.get("qualification_status") not in {"QUALIFIED", "GENERAL_B2B"}:
                rejected_b2b.append({
                    "post_number": post.get("post_number"),
                    "business_name": post.get("business_name"),
                    "qualification_status": post.get("qualification_status"),
                    "qualification_reason": post.get("qualification_reason"),
                    "post_url": post.get("post_url"),
                })
        else:
            filter_recruitment_post(post, search_context=active_context)

        if date_result == "KEEP":
            eligible_posts.append(post)
        elif date_result == "REVIEW":
            review_posts.append(post)
        else:
            rejected_posts.append(post)

    print("\nDate filtering completed.")
    print(f"Within six months: {len(eligible_posts)}")
    print(f"Older than six months: {len(rejected_posts)}")
    print(f"Date needs manual review: {len(review_posts)}")
    if default_mode == MODE_B2B:
        qualified_count = sum(1 for p in eligible_posts if p.get("qualification_status") == "QUALIFIED")
        print(f"Qualified B2B leads: {qualified_count} | Disqualified/Irrelevant: {len(rejected_b2b)}")

    # Step 2: Mode-aware semantic duplicate detection.
    print("\nChecking possible duplicate records...")
    duplicate_groups = detect_semantic_duplicates(eligible_posts, search_mode=default_mode)

    duplicate_posts = [
        post for post in eligible_posts
        if post.get("duplicate_status") == "POSSIBLE_DUPLICATE"
    ]

    # Step 3: Save results.
    save_json(FILTERED_FILE, eligible_posts)
    save_json(REVIEW_FILE, review_posts)
    save_json(REJECTED_B2B_FILE, rejected_b2b)
    save_json(DUPLICATE_FILE, {
        "search_mode": default_mode,
        "duplicate_groups": duplicate_groups,
        "posts": duplicate_posts,
    })

    print("\n======================================")
    print("           FILTER SUMMARY")
    print("======================================")
    print(f"Total posts: {len(posts)}")
    print(f"Eligible posts: {len(eligible_posts)}")
    print(f"Rejected old posts: {len(rejected_posts)}")
    print(f"Manual review posts: {len(review_posts)}")
    print(f"Possible duplicate posts: {len(duplicate_posts)}")

    print("\nFiles saved:")
    print(f"1. {FILTERED_FILE}")
    print(f"2. {REVIEW_FILE}")
    print(f"3. {DUPLICATE_FILE}")
    print(f"4. {REJECTED_B2B_FILE}")
    print("\nFiltering completed.")

    return {
        "search_mode": default_mode,
        "total_posts": len(posts),
        "eligible_posts": len(eligible_posts),
        "rejected_old_posts": len(rejected_posts),
        "manual_review_posts": len(review_posts),
        "rejected_b2b_posts": len(rejected_b2b),
        "possible_duplicates": len(duplicate_posts),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Filter and normalize analyzed LinkedIn posts.")
    parser.add_argument(
        "--mode",
        choices=["RECRUITMENT", "B2B_LEAD_GENERATION"],
        default=None,
        help="Optional search mode override.",
    )
    args = parser.parse_args()
    run_filtering(search_mode=args.mode)
