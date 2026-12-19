import json
import shutil
import sqlite3
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from modules import ai_manager, database_manager, filtering
import app as app_module


def test_mode_classification_and_prompts():
    assert ai_manager.normalize_search_mode("b2b") == ai_manager.MODE_B2B
    assert ai_manager.normalize_search_mode("RECRUITMENT") == ai_manager.MODE_RECRUITMENT

    b2b_posts = [{"search_query": "Home Décor Buyers USA", "content": "Looking for wholesale buyers and retail store owners"}]
    rec_posts = [{"search_query": "Java Developer C2C USA", "content": "Hiring Senior Java Developer for C2C contract role"}]
    assert ai_manager.infer_search_mode_from_posts(b2b_posts) == ai_manager.MODE_B2B
    assert ai_manager.infer_search_mode_from_posts(rec_posts) == ai_manager.MODE_RECRUITMENT

    payload = ai_manager.build_post_payload(b2b_posts)
    b2b_prompt = ai_manager.build_prompt(
        payload,
        ai_manager.MODE_B2B,
        search_context={
            "original_query": "Furniture Importers in Canada",
            "industry": "Furniture",
            "location": {"country": "Canada", "regions": [], "raw_text": "Canada"},
        },
    )
    rec_prompt = ai_manager.build_prompt(payload, ai_manager.MODE_RECRUITMENT)

    assert "BUSINESS_LEAD" in b2b_prompt
    assert "business_role" in b2b_prompt
    assert "Furniture Importers in Canada" in b2b_prompt
    assert "SERVICE_PROVIDER" in b2b_prompt
    assert "JOB_REQUIREMENT" in rec_prompt
    assert "employment_arrangement" in rec_prompt


def test_b2b_qualification_engine_rejects_irrelevant_and_calibrates_confidence():
    ctx = {
        "original_query": "Furniture Importers, Wholesale Distributors, and Home Furnishing Retailers in Canada",
        "industry": "Furniture and Home Furnishings",
        "location": {"country": "Canada", "regions": [], "raw_text": "Canada"},
    }

    # 1. Freight forwarder mentioning furniture importers -> REJECTED_SERVICE_PROVIDER
    forwarder = {
        "post_category": "BUSINESS_LEAD",
        "is_business_lead": True,
        "business_name": "NovaLynk Freight",
        "business_category": "Freight Forwarding",
        "business_type": "Freight Forwarder",
        "lead_classification": "SERVICE_PROVIDER",
        "business_role": "SELLER",
        "industry_match": "NONE",
        "location_match": "EXACT",
        "location": ["Toronto"],
        "country": "Canada",
        "target_market": ["Furniture importers"],
        "confidence": "HIGH",
    }
    filtering.qualify_b2b_lead(forwarder, search_context=ctx)
    assert forwarder["qualification_status"] == "REJECTED_SERVICE_PROVIDER"
    assert forwarder["is_business_lead"] is False

    # 2. Foreign exporter in India targeting Canada -> REJECTED_LOCATION
    exporter = {
        "post_category": "BUSINESS_LEAD",
        "is_business_lead": True,
        "business_name": "B R Overseas Trading",
        "business_category": "Handicrafts & Home Décor",
        "business_type": "Exporter",
        "lead_classification": "SELLER",
        "business_role": "SELLER",
        "industry_match": "EXACT",
        "location_match": "TARGET_MARKET_ONLY",
        "location": ["Jodhpur"],
        "country": "India",
        "target_market": ["Canada", "USA"],
        "confidence": "HIGH",
    }
    filtering.qualify_b2b_lead(exporter, search_context=ctx)
    assert exporter["qualification_status"] == "REJECTED_LOCATION"
    assert exporter["is_business_lead"] is False

    # 3. Qualified Canadian Furniture Retailer missing direct contact -> QUALIFIED with MEDIUM confidence (not HIGH)
    retailer = {
        "post_category": "BUSINESS_LEAD",
        "is_business_lead": True,
        "business_name": "Maple Home Furnishings",
        "business_category": "Home Furnishing Retail",
        "business_type": "Retailer",
        "lead_classification": "RETAILER",
        "business_role": "BUYER",
        "industry_match": "EXACT",
        "location_match": "EXACT",
        "location": ["Toronto, ON"],
        "country": "Canada",
        "products": ["Sofas", "Dining tables"],
        "confidence": "HIGH",
    }
    filtering.qualify_b2b_lead(retailer, search_context=ctx)
    assert retailer["qualification_status"] == "QUALIFIED"
    assert retailer["is_business_lead"] is True
    assert retailer["confidence"] == "MEDIUM"


def test_employment_field_separation():
    legacy = {
        "employment_type": ["W2", "C2C"],
        "contract_type": ["Long-Term Contract"],
        "work_mode": "REMOTE",
    }
    norm = ai_manager.normalize_employment_fields(dict(legacy))
    assert norm["employment_arrangement"] == ["Contract"]
    assert norm["employment_type"] == ["Contract"]
    assert norm["contract_type"] == ["C2C", "W2"]
    assert norm["work_mode"] == "REMOTE"
    assert norm["contract_duration"] == "Long-Term"

    mixed = {
        "employment_type": ["Full-Time", "Contract", "C2H"],
        "contract_type": [],
        "work_mode": None,
    }
    norm2 = ai_manager.normalize_employment_fields(dict(mixed))
    assert set(norm2["employment_arrangement"]) == {"Full-time", "Contract"}
    assert norm2["contract_type"] == ["C2H"]
    assert norm2["work_mode"] == "NOT_SPECIFIED"


def test_date_filtering_shared_consistency():
    today = date(2026, 12, 19)
    assert ai_manager.get_post_date_status("5mo •", today=today)[0] == "eligible"
    assert ai_manager.get_post_date_status("6mo •", today=today)[0] == "eligible"
    assert ai_manager.get_post_date_status("9mo • Edited •", today=today)[0] == "old"
    assert ai_manager.get_post_date_status("23h •", today=today)[0] == "eligible"
    assert ai_manager.get_post_date_status(None, today=today)[0] == "manual_review"

    post = {"date_text": "3mo •"}
    assert filtering.filter_by_date(post, today=today) == "KEEP"
    assert post["date_status"] == "WITHIN_LIMIT"

    old_post = {"date_text": "10mo •"}
    assert filtering.filter_by_date(old_post, today=today) == "REJECT"
    assert old_post["date_status"] == "OLDER_THAN_LIMIT"


def test_b2b_record_normalization_and_filtering(monkeypatch):
    raw_ai = {
        "post_id": 1,
        "post_category": "BUSINESS_LEAD",
        "is_business_lead": True,
        "business_name": "AP Export Hub",
        "business_category": "Home Décor & Handicrafts",
        "business_type": "Exporter",
        "business_role": "SELLER",
        "buyer_or_seller_reason": "Exporter seeking US wholesale buyers and retailers.",
        "products": ["Handcrafted home décor", "Wooden furniture"],
        "target_market": ["USA", "UAE"],
        "location": ["India"],
        "country": "India",
        "website": "www.apexporthub.com",
        "contact_person": "Animesh Das",
        "contact_designation": "Representative",
        "contact_email": ["Info.Apexporthub@Yahoo.com"],
        "contact_phone": ["+91 99338 74322"],
        "contact_linkedin_profile": "https://www.linkedin.com/in/animesh-das-a9450a149/",
        "company_linkedin_url": None,
        "contact_method": ["email", "WhatsApp"],
        "exclusion_signals": [],
        "confidence": "HIGH",
        "summary": "AP Export Hub supplies handcrafted home décor to US buyers.",
    }
    orig = {
        "post_number": 7,
        "author": "Animesh Das •",
        "profile_url": "https://www.linkedin.com/in/animesh-das-a9450a149/",
        "group_name": "",
        "date": "5mo •",
        "post_url": "https://www.linkedin.com/feed/update/urn:li:activity:123456/",
        "activity_urn": "urn:li:activity:123456",
        "emails": ["info.apexporthub@yahoo.com"],
        "content": "Looking for Home Décor Buyers in USA...",
        "search_query": "Home Décor Buyers USA",
        "source": "LinkedIn",
        "extracted_at": "2026-12-19T11:41:10",
    }

    final_rec = ai_manager.build_final_record(
        raw_ai, orig, overall_number=7, date_reason="5 month(s) old.", search_mode=ai_manager.MODE_B2B
    )
    assert final_rec["search_mode"] == ai_manager.MODE_B2B
    assert final_rec["post_id"] == 7
    assert final_rec["post_url"] == "https://www.linkedin.com/feed/update/urn:li:activity:123456/"
    assert final_rec["contact_email"] == ["info.apexporthub@yahoo.com"]
    assert final_rec["business_role"] == "SELLER"

    filtering.classify_linkedin_source(final_rec)
    filtering.filter_b2b_post(final_rec)
    assert final_rec["source_type"] == "INDIVIDUAL_PROFILE"
    assert final_rec["relevance_status"] == "RELEVANT_B2B_LEAD"
    assert final_rec["decision_maker_validation"] == "DECISION_MAKER_IDENTIFIED"


def test_filtering_duplicate_detection_uses_genai_sdk(monkeypatch):
    captured = {}

    class FakeModels:
        def generate_content(self, model, contents, config):
            captured["model"] = model
            captured["contents"] = contents
            return SimpleNamespace(
                text=json.dumps({
                    "duplicate_groups": [
                        {"post_numbers": [1, 2], "confidence": "HIGH", "reason": "Same job"}
                    ]
                })
            )

    fake_client = SimpleNamespace(models=FakeModels())
    monkeypatch.setattr(filtering, "create_gemini_client", lambda: (fake_client, "gemini-test"))

    jobs = [
        {
            "post_number": 1,
            "post_id": 1,
            "search_mode": ai_manager.MODE_RECRUITMENT,
            "post_category": "JOB_REQUIREMENT",
            "is_job_requirement": True,
            "job_title": "Java Developer",
            "required_skills": ["Java", "Spring Boot"],
            "original_content": "Hiring Java Developer C2C in NJ",
        },
        {
            "post_number": 2,
            "post_id": 2,
            "search_mode": ai_manager.MODE_RECRUITMENT,
            "post_category": "JOB_REQUIREMENT",
            "is_job_requirement": True,
            "job_title": "Java Developer",
            "required_skills": ["Java", "Spring Boot"],
            "original_content": "Hiring Java Developer C2C in NJ",
        },
    ]

    groups = filtering.detect_semantic_duplicates(jobs, search_mode=ai_manager.MODE_RECRUITMENT)
    assert len(groups) == 1
    assert groups[0]["group_id"] == "JOB-DUP-1"
    assert jobs[0]["duplicate_status"] == "POSSIBLE_DUPLICATE"
    assert "Spring Boot" in captured["contents"]
    assert "Hiring Java Developer C2C in NJ" in captured["contents"]


def test_migration_preserves_existing_real_db(tmp_path):
    real_db = PROJECT_ROOT / "data" / "recruitment.db"
    assert real_db.exists()

    copy_db = tmp_path / "recruitment_copy.db"
    shutil.copy2(real_db, copy_db)

    before_conn = sqlite3.connect(copy_db)
    tables = [
        "job_requirements",
        "recruiters",
        "job_recruiter_contacts",
        "post_sources",
        "candidate_marketing",
        "general_recruitment_posts",
    ]
    before_counts = {t: before_conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables}
    before_conn.close()

    conn = database_manager.connect_database(copy_db)
    after_counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables}
    new_tables = {
        r[0]
        for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    ps_cols = {r[1] for r in conn.execute("PRAGMA table_info(post_sources)").fetchall()}
    conn.close()

    assert after_counts == before_counts
    assert {"business_leads", "business_contacts", "business_lead_contacts"}.issubset(new_tables)
    assert {"business_lead_id", "search_mode"}.issubset(ps_cols)


def test_import_and_api_end_to_end(tmp_path, monkeypatch):
    db_path = tmp_path / "test.db"
    input_path = tmp_path / "filtered_posts.json"

    records = [
        {
            "search_mode": "RECRUITMENT",
            "post_category": "JOB_REQUIREMENT",
            "is_job_requirement": True,
            "job_title": "Senior Java Developer",
            "related_titles": ["Backend Engineer"],
            "required_skills": ["Java", "Spring Boot", "AWS"],
            "experience": "7+ Years",
            "location": ["Dallas, TX"],
            "country": "USA",
            "employment_type": ["W2", "C2C"],
            "contract_type": ["Contract"],
            "work_mode": "REMOTE",
            "recruiter_name": "Jane Doe",
            "recruiter_company": "Acme Staffing",
            "recruiter_email": ["jane@acmestaffing.com"],
            "recruiter_phone": [],
            "post_url": "https://www.linkedin.com/feed/update/urn:li:activity:99001/",
            "activity_urn": "urn:li:activity:99001",
            "date_text": "2d •",
            "original_content": "Hiring Senior Java Developer Remote W2/C2C.",
            "confidence": "HIGH",
            "summary": "Remote Java Developer role.",
        },
        {
            "search_mode": "B2B_LEAD_GENERATION",
            "post_category": "BUSINESS_LEAD",
            "is_business_lead": True,
            "business_name": "Oak & Loom Home",
            "business_category": "Home Décor Retail",
            "business_type": "Retailer",
            "lead_classification": "RETAILER",
            "business_role": "BUYER",
            "qualification_status": "QUALIFIED",
            "buyer_or_seller_reason": "Retailer actively looking to source wholesale handmade baskets.",
            "products": ["Handmade baskets", "Wall decor"],
            "target_market": ["USA"],
            "location": ["Austin, TX"],
            "country": "USA",
            "website": "oakandloom.example.com",
            "contact_person": "Mark Miller",
            "contact_designation": "Head Buyer",
            "contact_email": ["mark@oakandloom.example.com"],
            "contact_phone": ["+1-512-555-0100"],
            "contact_linkedin_profile": "https://www.linkedin.com/in/mark-miller-buyer/",
            "post_url": "https://www.linkedin.com/feed/update/urn:li:activity:99002/",
            "activity_urn": "urn:li:activity:99002",
            "date_text": "3mo •",
            "original_content": "We are expanding our US home decor retail stores and sourcing new handmade decor suppliers.",
            "confidence": "HIGH",
            "summary": "US home decor retailer sourcing wholesale suppliers.",
        },
        {
            "search_mode": "B2B_LEAD_GENERATION",
            "post_category": "BUSINESS_LEAD",
            "is_business_lead": True,
            "business_name": "Artisan Export Co",
            "business_category": "Home Décor Export",
            "business_type": "Exporter",
            "lead_classification": "SELLER",
            "business_role": "SELLER",
            "qualification_status": "QUALIFIED",
            "buyer_or_seller_reason": "Manufacturer seeking US retail buyers.",
            "products": ["Brass planters", "Wooden trays"],
            "target_market": ["USA"],
            "location": ["Moradabad, India"],
            "country": "India",
            "contact_person": "Rohan Sharma",
            "contact_designation": "Export Manager",
            "contact_email": ["rohan@artisanexport.example.com"],
            "post_url": "https://www.linkedin.com/feed/update/urn:li:activity:99003/",
            "activity_urn": "urn:li:activity:99003",
            "date_text": "1mo •",
            "original_content": "Looking for US wholesale buyers for brass planters.",
            "confidence": "HIGH",
            "summary": "Exporter offering brass planters to US buyers.",
        },
        {
            "search_mode": "B2B_LEAD_GENERATION",
            "post_category": "BUSINESS_LEAD",
            "is_business_lead": True,
            "business_name": "Oak & Loom Home",
            "business_category": "Home Décor Retail",
            "business_type": "Retailer",
            "lead_classification": "RETAILER",
            "business_role": "BUYER",
            "qualification_status": "QUALIFIED",
            "website": "oakandloom.example.com",
            "location": ["Austin, TX"],
            "country": "USA",
            "contact_person": "Mark Miller",
            "contact_email": ["mark@oakandloom.example.com"],
            "post_url": "https://www.linkedin.com/feed/update/urn:li:activity:99004/",
            "activity_urn": "urn:li:activity:99004",
            "date_text": "1w •",
            "original_content": "Second post from Oak & Loom Home looking for lamps.",
            "confidence": "HIGH",
            "summary": "Repeat post from Oak & Loom Home.",
        },
    ]
    input_path.write_text(json.dumps(records), encoding="utf-8")

    summary = database_manager.import_records(input_path, db_path)
    assert summary["jobs_inserted"] == 1
    assert summary["business_leads_inserted"] == 2
    assert summary["duplicate_businesses_merged"] == 1
    assert summary["business_contacts_created_or_reused"] == 3
    assert summary["source_posts_inserted"] == 4

    # Re-importing the exact same file skips duplicates safely
    summary_again = database_manager.import_records(input_path, db_path)
    assert summary_again["duplicate_source_posts_skipped"] == 4
    assert summary_again["jobs_inserted"] == 0
    assert summary_again["business_leads_inserted"] == 0

    monkeypatch.setattr(app_module, "DB", db_path)
    monkeypatch.setenv("RECRUITIQ_DB_PATH", str(db_path))
    app_module._migrated_dbs.clear()
    client = TestClient(app_module.app)

    # Unauthenticated dashboard access is rejected
    assert client.get("/api/dashboard").status_code == 401

    client.post(
        "/api/auth/register",
        json={
            "full_name": "E2E Tester",
            "email": "e2e@example.com",
            "password": "E2ePassphrase2026!",
            "confirm_password": "E2ePassphrase2026!",
            "accepted_terms": True,
        },
    )
    assert client.post(
        "/api/auth/login",
        json={"email": "e2e@example.com", "password": "E2ePassphrase2026!"},
    ).status_code == 200

    dash = client.get("/api/dashboard").json()
    assert dash["counts"]["job_requirements"] == 1
    assert dash["counts"]["business_leads"] == 2
    assert dash["counts"]["buyers_count"] == 1
    assert dash["counts"]["sellers_count"] == 1
    assert len(dash["recent_leads"]) == 2

    jobs = client.get("/api/jobs?mode=c2c&work_mode=REMOTE").json()
    assert len(jobs) == 1
    assert jobs[0]["employment_arrangement"] == ["Contract"]
    assert jobs[0]["contract_type"] == ["C2C", "W2"]
    assert jobs[0]["work_mode"] == "REMOTE"

    leads_resp = client.get("/api/leads?role=BUYER").json()
    assert leads_resp["counts"]["relevant_leads"] == 2
    assert leads_resp["counts"]["buyers"] == 1
    assert leads_resp["counts"]["sellers"] == 1
    assert leads_resp["counts"]["distributors_retailers"] == 1
    assert len(leads_resp["items"]) == 1
    assert leads_resp["items"][0]["business_name"] == "Oak & Loom Home"
    assert leads_resp["items"][0]["contact_email"] == ["mark@oakandloom.example.com"]

    dist_ret_resp = client.get("/api/leads?classification=DISTRIBUTORS_RETAILERS").json()
    assert len(dist_ret_resp["items"]) == 1
    assert dist_ret_resp["items"][0]["lead_classification"] == "RETAILER"

    lead_id = leads_resp["items"][0]["id"]
    lead_detail = client.get(f"/api/leads/{lead_id}").json()
    assert lead_detail["lead"]["business_role"] == "BUYER"
    assert len(lead_detail["contacts"]) == 1
    assert len(lead_detail["sources"]) == 2

    contacts = client.get("/api/contacts").json()
    assert len(contacts) == 2

    recruiters = client.get("/api/recruiters").json()
    assert recruiters[0]["recruiter_email"] == ["jane@acmestaffing.com"]

    job_id = jobs[0]["id"]
    job_detail = client.get(f"/api/jobs/{job_id}").json()
    assert job_detail["job"]["employment_arrangement"] == ["Contract"]
    assert job_detail["job"]["contract_type"] == ["C2C", "W2"]
    assert job_detail["recruiters"][0]["recruiter_email"] == ["jane@acmestaffing.com"]

    b2b_posts = client.get("/api/posts?search_mode=b2b").json()
    assert len(b2b_posts) == 3

    status = client.get("/api/pipeline/status").json()
    assert status["running"] is False

    # Verify mode-aware pipeline execution without invoking external services
    import modules.query_engine as qe_mod
    import modules.linkedin_extractor as le_mod

    monkeypatch.setattr(
        qe_mod,
        "analyze_query",
        lambda q: {"search_mode": "B2B_LEAD_GENERATION", "search_queries": ["Home Decor Buyers USA"]},
    )

    async def fake_extract(queries):
        return [{"content": "Looking for home decor suppliers", "date": "2d"}]

    monkeypatch.setattr(le_mod, "extract_posts", fake_extract)
    seen_modes = []
    monkeypatch.setattr(
        ai_manager,
        "analyze_all_posts",
        lambda search_mode=None, search_context=None, posts_override=None: seen_modes.append(("ai", search_mode, bool(search_context))) or [],
    )
    monkeypatch.setattr(
        filtering,
        "run_filtering",
        lambda search_mode=None, search_context=None: seen_modes.append(("filter", search_mode, bool(search_context))) or {"eligible_posts": 1},
    )
    monkeypatch.setattr(
        database_manager,
        "import_records",
        lambda inp, db, search_mode=None: seen_modes.append(("db", search_mode, True)) or {"business_leads_inserted": 1},
    )

    app_module.run_pipeline("Find home decor buyers in USA", run_linkedin=True, mode_hint="b2b")
    assert seen_modes == [
        ("ai", "B2B_LEAD_GENERATION", True),
        ("filter", "B2B_LEAD_GENERATION", True),
        ("db", "B2B_LEAD_GENERATION", True),
    ]
    assert app_module.pipeline_state["stage"] == "Completed"
    assert app_module.pipeline_state["search_mode"] == "B2B_LEAD_GENERATION"



def test_query_engine_b2b_query_coverage(monkeypatch):
    from modules import query_engine

    monkeypatch.setattr(
        query_engine,
        "call_qwen",
        lambda prompt: {
            "search_mode": "B2B_LEAD_GENERATION",
            "industry": "Furniture, Home Decor",
            "target_audiences": ["Retailers", "Importers"],
            "desired_commercial_roles": [],
            "location": {"country": "Canada", "regions": [], "raw_text": "Canada"},
            "search_queries": [
                "Wholesale Distributors Decision-makers",
                "Furniture Importers Canada",
            ],
        },
    )
    enriched = query_engine.analyze_query("Find furniture buyers, retailers, importers and wholesalers in Canada")
    queries_low = " | ".join(enriched["search_queries"]).lower()

    assert "wholesale distributors decision-makers" not in queries_low
    assert "furniture importers canada" in queries_low
    assert "retailers" in queries_low
    assert "wholesalers" in queries_low
    assert "purchasing manager" in queries_low or "sourcing manager" in queries_low


def test_b2b_unrelated_industries_and_service_providers_rejected():
    ctx = {
        "original_query": "Furniture Importers, Retailers and Wholesalers in Canada",
        "industry": "Furniture and Home Decor",
        "desired_commercial_roles": ["BUYER", "IMPORTER", "RETAILER", "WHOLESALER"],
        "location": {"country": "Canada", "regions": [], "raw_text": "Canada"},
    }

    unrelated_cases = [
        ("Space Cannon", "Cannabis Retail & Wholesale", "Wholesaler", ["Cannabis"], "SELLER"),
        ("TechGadget", "Consumer Electronics & Mobile Accessories", "Manufacturer", ["Phone cases", "Chargers"], "MANUFACTURER"),
        ("Uniquorn Enterprises", "Perfumes & Fragrances", "Exporter", ["Perfumes"], "EXPORTER"),
        ("Spice Nest", "Spices and Dietary Fiber", "Wholesaler", ["Turmeric", "Spices"], "WHOLESALER"),
        ("Satvedic Resources", "Health & Wellness", "Manufacturer", ["Ayurvedic supplements"], "MANUFACTURER"),
        ("CleanCo", "Household Cleaning Products", "Manufacturer", ["Detergent"], "MANUFACTURER"),
        ("Export Intel Co", "Export Intelligence & B2B Research", "Service Provider", ["Trade data"], "SERVICE_PROVIDER"),
        ("Data To List", "B2B Data and Lead Generation", "Data Provider", ["Furniture Retailers Email List"], "SERVICE_PROVIDER"),
    ]

    for bname, bcat, btype, prods, lclass in unrelated_cases:
        rec = {
            "post_category": "BUSINESS_LEAD",
            "is_business_lead": True,
            "business_name": bname,
            "business_category": bcat,
            "business_type": btype,
            "lead_classification": lclass,
            "industry_match": "PARTIAL",
            "location_match": "EXACT",
            "location": ["Toronto"],
            "country": "Canada",
            "products": prods,
            "confidence": "HIGH",
        }
        filtering.qualify_b2b_lead(rec, search_context=ctx)
        assert rec["is_business_lead"] is False, f"{bname} should be rejected"
        assert rec["qualification_status"] in {"REJECTED_INDUSTRY", "REJECTED_SERVICE_PROVIDER"}


def test_b2b_role_classification_buyer_status_and_extraction():
    ctx = {
        "original_query": "Furniture Importers and Retailers in Canada",
        "industry": "Furniture and Home Decor",
        "desired_commercial_roles": ["BUYER", "IMPORTER", "RETAILER", "WHOLESALER"],
        "location": {"country": "Canada", "regions": [], "raw_text": "Canada"},
    }

    # Buying agent should be BUYER (CONFIRMED_BUYER), not SELLER
    buying_agent = {
        "post_category": "BUSINESS_LEAD",
        "is_business_lead": True,
        "business_name": "NorthStar Sourcing",
        "business_category": "Furniture & Home Decor",
        "business_type": "Buying Agent",
        "lead_classification": "SELLER",
        "business_role": "SELLER",
        "industry_match": "EXACT",
        "location_match": "EXACT",
        "location": ["Vancouver"],
        "country": "Canada",
        "products": ["Wooden furniture"],
        "linkedin_author": "Sarah Jenkins",
        "linkedin_profile_url": "https://www.linkedin.com/in/sarah-jenkins-buyer/",
        "original_content": "As Purchasing Manager at NorthStar Sourcing, looking for suppliers of solid wood dining tables.",
        "confidence": "HIGH",
    }
    filtering.qualify_b2b_lead(buying_agent, search_context=ctx)
    assert buying_agent["business_role"] == "BUYER"
    assert buying_agent["buyer_status"] == "CONFIRMED_BUYER"
    assert buying_agent["contact_person"] == "Sarah Jenkins"
    assert buying_agent["contact_designation"] == "Purchasing Manager"
    assert buying_agent["lead_tier"] == "PRIMARY_TARGET"

    # Generic business name is stripped and confidence cannot be HIGH
    generic = {
        "post_category": "BUSINESS_LEAD",
        "is_business_lead": True,
        "business_name": "Home & Garden Retailer",
        "business_category": "Home Decor",
        "business_type": "Retailer",
        "lead_classification": "RETAILER",
        "industry_match": "EXACT",
        "location_match": "EXACT",
        "location": ["Toronto"],
        "country": "Canada",
        "products": ["Home decor"],
        "confidence": "HIGH",
    }
    filtering.qualify_b2b_lead(generic, search_context=ctx)
    assert generic["business_name"] is None
    assert generic["qualification_status"] == "LOW_EVIDENCE"

    # In-market manufacturer is marked SECONDARY_SUPPLIER when buyers are requested
    mfg = {
        "post_category": "BUSINESS_LEAD",
        "is_business_lead": True,
        "business_name": "Ontario Woodcraft Ltd",
        "business_category": "Furniture",
        "business_type": "Manufacturer",
        "lead_classification": "MANUFACTURER",
        "industry_match": "EXACT",
        "location_match": "EXACT",
        "location": ["Ottawa"],
        "country": "Canada",
        "products": ["Sofas"],
        "original_content": "We manufacture custom sofas in Ottawa.",
        "confidence": "MEDIUM",
    }
    filtering.qualify_b2b_lead(mfg, search_context=ctx)
    assert mfg["qualification_status"] == "QUALIFIED"
    assert mfg["lead_tier"] == "SECONDARY_SUPPLIER"
    assert mfg["buyer_status"] == "NOT_BUYER"


def test_b2b_deduplication_merges_businesses_and_contacts(tmp_path):
    db_path = tmp_path / "dedup.db"
    input_path = tmp_path / "posts.json"

    records = [
        {
            "search_mode": "B2B_LEAD_GENERATION",
            "post_category": "BUSINESS_LEAD",
            "is_business_lead": True,
            "business_name": "Maple Home Furnishings Inc.",
            "business_category": "Furniture",
            "business_type": "Retailer",
            "lead_classification": "RETAILER",
            "business_role": "BUYER",
            "buyer_status": "POTENTIAL_BUYER",
            "industry_match": "EXACT",
            "location_match": "EXACT",
            "qualification_status": "QUALIFIED",
            "products": ["Sofas"],
            "location": ["Toronto"],
            "country": "Canada",
            "contact_person": "Alex Mercer",
            "contact_email": ["alex@maplehome.ca"],
            "post_url": "https://www.linkedin.com/feed/update/urn:li:activity:101/",
            "original_content": "New sofa showroom opening in Toronto.",
            "date_text": "1w",
        },
        {
            "search_mode": "B2B_LEAD_GENERATION",
            "post_category": "BUSINESS_LEAD",
            "is_business_lead": True,
            "business_name": "Maple Home Furnishings",
            "business_category": "Furniture",
            "business_type": "Retailer",
            "lead_classification": "RETAILER",
            "business_role": "BUYER",
            "buyer_status": "CONFIRMED_BUYER",
            "industry_match": "EXACT",
            "location_match": "EXACT",
            "qualification_status": "QUALIFIED",
            "products": ["Dining tables"],
            "location": ["Toronto"],
            "country": "Canada",
            "website": "https://maplehome.ca",
            "contact_person": "Alex Mercer",
            "contact_designation": "Purchasing Manager",
            "contact_linkedin_profile": "https://www.linkedin.com/in/alex-mercer/",
            "post_url": "https://www.linkedin.com/feed/update/urn:li:activity:102/",
            "original_content": "Looking for suppliers of solid wood dining tables.",
            "date_text": "2d",
        },
    ]
    input_path.write_text(json.dumps(records), encoding="utf-8")

    summary = database_manager.import_records(input_path, db_path, search_mode="B2B_LEAD_GENERATION")
    assert summary["business_leads_inserted"] == 1
    assert summary["duplicate_businesses_merged"] == 1

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    leads = conn.execute("SELECT * FROM business_leads").fetchall()
    contacts = conn.execute("SELECT * FROM business_contacts").fetchall()
    sources = conn.execute("SELECT * FROM post_sources").fetchall()
    conn.close()

    assert len(leads) == 1
    assert leads[0]["merged_post_count"] == 2
    assert leads[0]["buyer_status"] == "CONFIRMED_BUYER"
    assert leads[0]["website"] == "https://maplehome.ca"
    assert len(contacts) == 1
    assert contacts[0]["designation"] == "Purchasing Manager"
    assert len(sources) == 2
    assert all(s["business_lead_id"] == leads[0]["id"] for s in sources)
