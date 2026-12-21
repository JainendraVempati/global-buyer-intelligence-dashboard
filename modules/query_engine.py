
import json
import os
import ollama


MODEL_NAME = os.environ.get("RECRUITIQ_QWEN_MODEL", "qwen2.5:7b")


def call_qwen(prompt):
    """Send a prompt to Qwen and return parsed JSON."""

    response = ollama.chat(
        model=MODEL_NAME,
        messages=[
            {
                "role": "user",
                "content": prompt
            }
        ],
        format="json"
    )

    content = response["message"]["content"]

    return json.loads(content)


def clean_string_list(value):
    """Keep only non-empty strings in a list."""

    if not isinstance(value, list):
        return []

    cleaned = []

    for item in value:
        if isinstance(item, str) and item.strip():
            item = item.strip()

            if item not in cleaned:
                cleaned.append(item)

    return cleaned


def validate_result(result):
    """Validate and normalize the AI output structure."""

    if not isinstance(result, dict):
        raise ValueError("AI output must be a JSON object.")

    list_fields = [
        "target_roles",
        "related_roles",
        "target_audiences",
        "desired_commercial_roles",
        "required_skills",
        "employment_type",
        "contract_type",
        "search_queries",
        "exclusion_signals"
    ]

    for field in list_fields:
        result[field] = clean_string_list(result.get(field))

    if not isinstance(result.get("contact_designations"), dict):
        result["contact_designations"] = {}

    result["contact_designations"]["explicit"] = clean_string_list(
        result["contact_designations"].get("explicit")
    )

    result["contact_designations"]["suggested"] = clean_string_list(
        result["contact_designations"].get("suggested")
    )

    if not isinstance(result.get("location"), dict):
        result["location"] = {}

    result["location"].setdefault("country", None)
    result["location"].setdefault("regions", [])
    result["location"].setdefault("raw_text", None)

    result["location"]["regions"] = clean_string_list(
        result["location"].get("regions")
    )

    result.setdefault("search_mode", None)
    result.setdefault("workflow_mode", None)
    result.setdefault("search_intent", None)
    result.setdefault("industry", None)

    result.setdefault("experience_requirement", None)
    result.setdefault("work_authorization", None)
    result.setdefault("opportunity_type", None)

    result.setdefault("search_time_window", None)
    result.setdefault("needs_clarification", False)
    result.setdefault("clarification_reason", None)

    return result


def repair_search_queries(user_query, result):
    """
    Ask Qwen to regenerate missing search queries.
    Uses the original request and dynamically extracted information.
    """

    repair_prompt = f"""
You are a search-query generation engine.

The original user request and its extracted information
are provided below.

ORIGINAL USER REQUEST:
{user_query}

EXTRACTED INFORMATION:
{json.dumps(result, indent=2)}

TASK:

Generate relevant search queries for the user's request.

First understand whether the request is:

- RECRUITMENT
- B2B_LEAD_GENERATION

For B2B:
Generate queries to discover relevant businesses,
potential buyers and business decision-makers.

For RECRUITMENT:
Generate queries to discover relevant job requirements
and recruiter posts.

Use the actual information in the original request.

Use relevant combinations of:
- Industry or professional domain.
- Business categories or job roles.
- Location.
- Required skills.
- Buyer or recruiter intent.
- Explicit employment requirements.
- Contact designations when relevant.

Do not invent missing requirements.

Do not introduce unrelated industries, roles, skills,
locations or employment arrangements.

Do not repeat the same query with trivial wording changes.

Generate several distinct and useful search queries
when the request contains enough information.

If information is insufficient, return an empty list
and explain what is missing.

Return valid JSON only, using this structure:

{{
    "search_intent": "A concise description of the user's goal",
    "search_queries": [
        "Relevant search query",
        "Another relevant search query"
    ],
    "needs_clarification": false,
    "clarification_reason": null
}}
"""

    try:

        print("\nSearch queries are missing.")
        print("Running AI query-generation repair...")

        repaired = call_qwen(repair_prompt)

        if not isinstance(repaired, dict):
            raise ValueError("Repair response is not a JSON object.")

        repaired_queries = clean_string_list(
            repaired.get("search_queries")
        )

        if repaired_queries:
            result["search_queries"] = repaired_queries

        if repaired.get("search_intent"):
            result["search_intent"] = repaired["search_intent"]

        if repaired.get("needs_clarification") is True:
            result["needs_clarification"] = True

        if repaired.get("clarification_reason"):
            result["clarification_reason"] = (
                repaired["clarification_reason"]
            )

        return result

    except Exception as error:
        print(f"Query repair failed: {error}")
        return result


def enforce_b2b_query_coverage(result: dict, user_query: str) -> dict:
    """
    Ensure B2B search_queries are anchored to the target industry, exclude overly
    broad generic queries, and cover separate queries for retailers, importers,
    wholesalers, and purchasing decision-makers when targeting buyers.
    """
    if not isinstance(result, dict) or result.get("search_mode") != "B2B_LEAD_GENERATION":
        return result

    industry = (result.get("industry") or "").strip()
    if not industry:
        return result

    # Primary industry anchor (first comma-separated term if multiple)
    primary_industry = [part.strip() for part in industry.split(",") if part.strip()][0]
    industry_tokens = {
        tok.lower()
        for part in industry.split(",")
        for tok in part.strip().split()
        if len(tok) >= 3
    }

    loc = result.get("location") or {}
    geo = ""
    if isinstance(loc, dict):
        geo = (loc.get("country") or loc.get("raw_text") or "").strip()

    raw_queries = clean_string_list(result.get("search_queries"))
    anchored_queries: list[str] = []
    seen: set[str] = set()

    def add_query(q: str):
        q_clean = " ".join(q.split()).strip()
        if not q_clean:
            return
        key = q_clean.casefold()
        if key not in seen:
            seen.add(key)
            anchored_queries.append(q_clean)

    # Keep only existing queries that actually contain an industry keyword
    for q in raw_queries:
        q_low = q.lower()
        if any(tok in q_low for tok in industry_tokens):
            add_query(q)

    # Infer desired_commercial_roles if Qwen left it empty
    req_low = f"{user_query} {' '.join(result.get('target_audiences') or [])}".lower()
    roles = clean_string_list(result.get("desired_commercial_roles"))
    if not roles:
        role_map = [
            ("IMPORTER", ("importer", "importers", "import")),
            ("RETAILER", ("retailer", "retailers", "retail", "store")),
            ("WHOLESALER", ("wholesaler", "wholesalers", "wholesale", "distributor", "distributors")),
            ("BUYER", ("buyer", "buyers", "purchasing", "procurement", "sourcing")),
            ("MANUFACTURER", ("manufacturer", "manufacturers")),
            ("EXPORTER", ("exporter", "exporters")),
        ]
        for role_name, kws in role_map:
            if any(kw in req_low for kw in kws):
                roles.append(role_name)
        if not roles:
            roles = ["BUYER", "RETAILER", "IMPORTER", "WHOLESALER"]
        result["desired_commercial_roles"] = roles

    # Ensure separate queries for retailers, importers, wholesalers, and purchasing decision-makers
    # whenever the user is looking for buyers/retailers/importers/wholesalers (not purely sellers)
    wants_buyers = any(r.upper() in {"BUYER", "IMPORTER", "RETAILER", "WHOLESALER", "DISTRIBUTOR", "PURCHASING_DECISION_MAKER"} for r in roles)
    if wants_buyers:
        suffix = f" {geo}" if geo else ""
        joined_low = " ".join(anchored_queries).lower()
        if "retail" not in joined_low:
            add_query(f"{primary_industry} retailers{suffix}")
        if "import" not in joined_low:
            add_query(f"{primary_industry} importers{suffix}")
        if "wholesal" not in joined_low and "distribut" not in joined_low:
            add_query(f"{primary_industry} wholesalers{suffix}")
        if not any(k in joined_low for k in ("purchasing", "procurement", "sourcing manager", "buyer")):
            add_query(f"{primary_industry} purchasing manager{suffix}")
            add_query(f"{primary_industry} sourcing manager{suffix}")

    result["search_queries"] = anchored_queries
    return result


def enforce_recruitment_query_coverage(result: dict, user_query: str) -> dict:
    """
    Ensure RECRUITMENT search_queries stay anchored to the user's requested
    location/country and primary skills/roles so LinkedIn searches don't drift
    into unrelated countries or tech stacks.
    """
    if not isinstance(result, dict) or result.get("search_mode") != "RECRUITMENT":
        return result

    loc = result.get("location") or {}
    geo = ""
    if isinstance(loc, dict):
        geo = (loc.get("country") or loc.get("raw_text") or "").strip()
        if not geo and loc.get("regions"):
            geo = str(loc["regions"][0]).strip()

    raw_queries = clean_string_list(result.get("search_queries"))
    if not raw_queries:
        return result

    # Primary skill/role anchor tokens
    anchor_terms: list[str] = []
    for item in (result.get("required_skills") or []) + (result.get("target_roles") or []):
        tok = str(item).strip()
        if tok and tok.lower() not in {t.lower() for t in anchor_terms}:
            anchor_terms.append(tok)

    geo_low = geo.lower()
    enforced: list[str] = []
    seen: set[str] = set()
    for q in raw_queries:
        q_clean = " ".join(q.split()).strip()
        if not q_clean:
            continue
        q_low = q_clean.lower()
        if geo and geo_low not in q_low:
            # Also check common aliases like US/USA/UK
            alias_hit = (
                (geo_low in {"united states", "usa", "us"} and any(a in q_low for a in ("usa", "united states", " us ")))
                or (geo_low in {"united kingdom", "uk"} and any(a in q_low for a in ("uk", "united kingdom")))
            )
            if not alias_hit:
                q_clean = f"{q_clean} {geo}"
        key = q_clean.casefold()
        if key not in seen:
            seen.add(key)
            enforced.append(q_clean)

    result["search_queries"] = enforced
    return result


def analyze_query(user_query):

    if not user_query or not user_query.strip():
        print("Please enter a valid search request.")
        return None

    prompt = f"""
You are the central Query Intelligence Engine of a Universal
Lead Generation and Recruitment Outreach Automation System.

Understand the user's request and convert it into structured
JSON for downstream Python modules.

USER REQUEST:
{user_query}

==================================================
1. SEARCH MODE CLASSIFICATION
==================================================

Choose exactly one:

RECRUITMENT:
The user wants job requirements, recruiters, job opportunities,
candidate discovery or candidate-to-job matching.

B2B_LEAD_GENERATION:
The user wants companies, potential buyers, business customers,
distributors, retailers or business decision-makers.

Never confuse C2C recruitment with B2B.

==================================================
2. RECRUITMENT WORKFLOW CLASSIFICATION
==================================================

When search_mode is RECRUITMENT, determine workflow_mode
from the user's explicit employment requirements.

Allowed values:

- C2C_RECRUITMENT
- W2_RECRUITMENT
- FULL_TIME_RECRUITMENT
- CONTRACT_RECRUITMENT
- GENERAL_RECRUITMENT

Rules:

- Explicit Corp-to-Corp or C2C means C2C_RECRUITMENT.
- Explicit W2 means W2_RECRUITMENT.
- Explicit full-time or permanent means FULL_TIME_RECRUITMENT.
- Explicit contract without C2C or W2 means CONTRACT_RECRUITMENT.
- No employment arrangement specified means GENERAL_RECRUITMENT.

Never assume an employment arrangement.

==================================================
3. RECRUITMENT INFORMATION EXTRACTION
==================================================

Extract:

- Primary job roles.
- Related professional job titles.
- Technical skills.
- Employment type.
- Contract type.
- Country and regions.
- Experience.
- Work authorization.
- Opportunity type.
- Recruiter contact designations.

Job roles and technical skills are different concepts.

A related role must represent a genuine professional
job designation semantically related to the primary role.

Do not convert individual technologies, tools, frameworks,
databases or platforms into job titles.

If no reliable related roles can be identified,
return an empty array.

==================================================
4. EMPLOYMENT TYPE NORMALIZATION
==================================================

Keep employment_type and contract_type consistent.

- Full-time or permanent:
  employment_type contains the requested value.
  contract_type is empty.

- W2:
  employment_type contains W2.
  contract_type is empty.

- Contract without C2C:
  employment_type contains Contract.
  contract_type is empty.

- C2C:
  contract_type contains C2C.
  If contract is explicitly mentioned, employment_type
  may also contain Contract.

Include only explicitly requested arrangements.

==================================================
5. RECRUITMENT SEARCH QUERIES
==================================================

Generate search_queries dynamically from the actual request.

Consider relevant combinations of:

- Primary role.
- Genuine related roles.
- Required skills.
- Employment arrangement.
- Geography / country / region (REQUIRED in EVERY generated query when provided by the user).
- Primary skill / technology (REQUIRED in EVERY generated query when explicitly provided by the user, e.g. if user asks for Python, every query must include Python).
- Recruiter requirement terminology.
- Opportunity terminology.

CRITICAL RECRUITMENT PRECISION RULES:
- Never drop the requested country/location from any generated search query when the user specified one.
- Never drop the primary requested language/skill/role (e.g. Python) or substitute a different stack (e.g. Java).
- Generate multiple distinct and useful queries when possible.

Do not generate repetitive queries by replacing one skill
at a time.

Do not use fixed job titles or skill lists.

==================================================
6. B2B LEAD GENERATION
==================================================

When search_mode is B2B_LEAD_GENERATION, extract:

- Industry or business domain.
- Target business audiences.
- Business categories.
- Geography.
- Decision-maker designations.
- Potential buyer characteristics.

For B2B requests:

- target_roles contains professional job titles only
  when the user is actually searching for people by role.
- target_audiences describes target organizations or
  customer categories.
- contact_designations.explicit contains designations
  explicitly mentioned by the user.
- contact_designations.suggested contains additional
  relevant designations inferred from business context.

Do not copy business categories into target_roles.

==================================================
7. B2B SEARCH QUERY GENERATION
==================================================

THIS IS A REQUIRED TASK.

For every sufficiently specified B2B request,
generate relevant search_queries.

Do not return an empty array when the user has provided
a business category or industry and enough information
to form a meaningful search.

Generate distinct queries dynamically using the actual
request and its extracted information.

Consider combinations of:

- Specific industry or product domain (REQUIRED in every query when provided).
- Target business type — generate SEPARATE queries for each requested or relevant buyer role:
  1. Retailers (e.g., "<industry> retailers <location>")
  2. Importers (e.g., "<industry> importers <location>")
  3. Wholesalers / Distributors (e.g., "<industry> wholesalers <location>" or "<industry> wholesale distributors <location>")
  4. Purchasing decision-makers (e.g., "<industry> purchasing manager <location>", "<industry> sourcing manager <location>", "<industry> procurement manager <location>")
- Geography / country / region (include when provided).

CRITICAL QUERY PRECISION RULES:
- NEVER generate generic queries like "Wholesale Distributors Decision-makers" or "B2B Buyers" without the specific industry!
- Every query MUST include the target industry/product (e.g., "Furniture Importers Canada", "Home Decor Retailers Canada", "Furniture Wholesalers Canada", "Furniture Purchasing Manager Canada").
- Prioritize queries that find buyers, importers, wholesale distributors, retailers, and purchasing decision-makers rather than foreign exporters or freight forwarders.
- Also populate "desired_commercial_roles" with the commercial roles the user is targeting (e.g. ["BUYER", "IMPORTER", "RETAILER", "WHOLESALER", "PURCHASING_DECISION_MAKER"]).

Do not use fixed industry names, business categories,
audiences or contact-designation lists.

If essential information is missing, request clarification.

==================================================
8. SEARCH INTENT
==================================================

Always provide a meaningful search_intent.

It must describe what the user wants to discover.

For B2B, describe the business discovery or buyer
identification objective.

For recruitment, describe the job or recruiter
discovery objective.

Do not return null when the user's objective is clear.

==================================================
9. EXCLUSION INTELLIGENCE
==================================================

Identify contextual exclusion signals from the request.

Examples may include:

- Bench marketing.
- Candidate availability advertisements.
- Consultant marketing.
- Location mismatch.
- Employment arrangement mismatch.
- Irrelevant technical domain.
- Job-role mismatch.

These are contextual signals, not automatic rejection rules.

Do not insert unrelated exclusions.

==================================================
10. LINKEDIN SEARCH REQUIREMENTS
==================================================

For recruitment searches, prepare search information
suitable for an authorized LinkedIn search workflow.

Use the user's actual roles, skills, employment requirements,
geography, recruiter terminology and time window.

Do not assume login status.
Do not invent LinkedIn URLs.
Do not bypass access controls.

==================================================
11. OUTPUT FORMAT
==================================================

Return valid JSON only.

Use exactly this structure:

{{
    "search_mode": null,
    "workflow_mode": null,
    "search_intent": null,
    "industry": null,

    "target_roles": [],
    "related_roles": [],
    "target_audiences": [],
    "desired_commercial_roles": [],

    "required_skills": [],
    "employment_type": [],
    "contract_type": [],

    "location": {{
        "country": null,
        "regions": [],
        "raw_text": null
    }},

    "experience_requirement": null,
    "work_authorization": null,
    "opportunity_type": null,

    "contact_designations": {{
        "explicit": [],
        "suggested": []
    }},

    "search_queries": [],
    "exclusion_signals": [],

    "search_time_window": null,

    "needs_clarification": false,
    "clarification_reason": null
}}

STRICT RULES:

- Use only the specified JSON fields.
- Never invent missing information.
- Distinguish explicit information from inferred suggestions.
- Keep job titles separate from technical skills.
- Keep business categories separate from job titles.
- Never assume C2C, W2 or full-time.
- Use empty arrays for missing lists.
- Use null for missing scalar values.
- Generate search queries for sufficiently specified requests.
- Do not perform scraping in this module.

Return JSON only. No Markdown or explanations.
"""

    try:

        print("\nAnalyzing user request with Qwen...")

        result = call_qwen(prompt)

        result = validate_result(result)
        result["original_query"] = user_query.strip()

        # Repair missing queries automatically.
        if (
            result["search_mode"] in [
                "B2B_LEAD_GENERATION",
                "RECRUITMENT"
            ]
            and not result["search_queries"]
            and not result["needs_clarification"]
        ):

            result = repair_search_queries(
                user_query,
                result
            )

            result = validate_result(result)

        result = enforce_b2b_query_coverage(result, user_query)
        result = enforce_recruitment_query_coverage(result, user_query)

        # Final validation.
        if not result["search_queries"]:
            print(
                "\nWARNING: Search queries are still empty."
                "\nDo not proceed to scraping."
            )

        return result

    except json.JSONDecodeError:
        print("The AI returned invalid JSON.")
        return None

    except Exception as error:
        print(f"Query analysis failed: {error}")
        return None


if __name__ == "__main__":

    user_query = input(
        "\nEnter your lead generation request: "
    ).strip()

    if user_query:

        result = analyze_query(user_query)

        if result:

            print("\n========== QUERY ANALYSIS ==========\n")

            print(json.dumps(result, indent=4))

            print("\n========== VALIDATION SUMMARY ==========\n")

            print("Search mode:", result["search_mode"])
            print("Workflow:", result["workflow_mode"])
            print("Search intent:", result["search_intent"])
            print("Number of queries:", len(result["search_queries"]))

            if result["search_queries"]:
                print("Query generation: PASSED")
            else:
                print("Query generation: FAILED")

