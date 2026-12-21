"""Tests for the independent LinkedIn Match Validator stage and auth protections."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

from fastapi.testclient import TestClient

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import app as app_module
from modules import database_manager
from modules.validation import (
    MATCH_INVALID,
    MATCH_NEEDS_REVIEW,
    MATCH_VALID,
    get_validation_summary,
    list_validation_records,
    review_validation_record,
    validate_extracted_posts,
    validate_post_match,
)


def test_recruitment_match_validator_home_decor_c2c():
    query = "Home Decor C2C"

    valid_post = {
        "author": "Alex Recruiter",
        "content": "We are hiring a Home Decor Merchandising Specialist in USA for a C2C contract role. Share resume.",
    }
    res_valid = validate_post_match(valid_post, query, search_mode="RECRUITMENT")
    assert res_valid["match_status"] == MATCH_VALID
    assert res_valid["match_score"] >= 70
    assert res_valid["industry_match"] is True
    assert res_valid["intent_match"] is True
    assert res_valid["role_match"] is True
    assert res_valid["matched_evidence"]

    java_post = {
        "author": "Tech Staffing",
        "content": "Urgent C2C requirement for Senior Java Developer with Spring Boot and AWS in Texas.",
    }
    res_java = validate_post_match(java_post, query, search_mode="RECRUITMENT")
    assert res_java["match_status"] == MATCH_INVALID
    assert res_java["industry_match"] is False

    retail_post = {
        "author": "Decor Store Owner",
        "content": "Our home decor retail store in New York is looking for suppliers for bulk orders and MOQ pricing.",
    }
    res_retail = validate_post_match(retail_post, query, search_mode="RECRUITMENT")
    assert res_retail["match_status"] == MATCH_INVALID
    assert res_retail["intent_match"] is False


def test_recruitment_match_validator_java_c2c_usa():
    query = "Java Developers C2C USA"

    valid = validate_post_match(
        {"content": "Urgent hiring: Senior Java Developer, Spring Boot, C2C contract, Dallas Texas USA."},
        query,
        search_mode="RECRUITMENT",
    )
    assert valid["match_status"] == MATCH_VALID
    assert valid["location_match"] is True

    wrong_loc = validate_post_match(
        {"content": "Hiring Java Developer for C2C contract role in London UK."},
        query,
        search_mode="RECRUITMENT",
    )
    assert wrong_loc["match_status"] == MATCH_INVALID
    assert wrong_loc["location_match"] is False

    ambiguous = validate_post_match(
        {"content": "We are hiring Java backend engineers for our growing team."},
        query,
        search_mode="RECRUITMENT",
    )
    assert ambiguous["match_status"] == MATCH_NEEDS_REVIEW


def test_b2b_match_validator_home_decor_buyers_usa():
    query = "Home Decor Buyers and Retailers USA"

    valid_buyer = validate_post_match(
        {
            "author": "Jane Smith",
            "content": "Home decor retail store in Chicago, USA seeking wholesale buyers and interior furnishing partners.",
        },
        query,
        search_mode="B2B_LEAD_GENERATION",
    )
    assert valid_buyer["match_status"] == MATCH_VALID
    assert valid_buyer["industry_match"] is True
    assert valid_buyer["intent_match"] is True

    rec_post = validate_post_match(
        {
            "author": "IT Recruiter",
            "content": "Urgent hiring Java Developer C2C contract role. Send resume ASAP.",
        },
        query,
        search_mode="B2B_LEAD_GENERATION",
    )
    assert rec_post["match_status"] == MATCH_INVALID

    unrelated = validate_post_match(
        {
            "author": "Spice Co",
            "content": "We supply organic turmeric and cumin spices across USA for wholesale orders.",
        },
        query,
        search_mode="B2B_LEAD_GENERATION",
    )
    assert unrelated["match_status"] == MATCH_INVALID
    assert unrelated["industry_match"] is False


def test_validation_batch_persistence_and_review(tmp_path):
    db_path = tmp_path / "val_test.db"
    conn = database_manager.connect_database(db_path)
    try:
        user_id = database_manager.create_user(conn, "Reviewer", "rev@example.com", "hashed_pw_x")
        posts = [
            {
                "post_url": "https://www.linkedin.com/feed/update/urn:li:activity:111/",
                "author": "Rec A",
                "content": "Hiring Senior Java Developer C2C in Texas USA. Send resume.",
            },
            {
                "post_url": "https://www.linkedin.com/feed/update/urn:li:activity:222/",
                "author": "Rec B",
                "content": "Hiring Python Django developer in London UK.",
            },
            {
                "post_url": "https://www.linkedin.com/feed/update/urn:li:activity:333/",
                "author": "Rec C",
                "content": "We are hiring Java backend engineers to join our team.",
            },
        ]
        with conn:
            res = validate_extracted_posts(
                posts=posts,
                original_query="Java Developers C2C USA",
                search_mode="RECRUITMENT",
                use_llm=False,
                conn=conn,
                save_files=False,
            )
        assert res["total_posts"] == 3
        assert res["valid_count"] == 1
        assert res["invalid_count"] == 1
        assert res["review_count"] == 1
        assert res["persisted_count"] == 3

        summary = get_validation_summary(conn)
        assert summary == {"total": 3, "valid": 1, "invalid": 1, "needs_review": 1}

        review_rows = list_validation_records(conn, status=MATCH_NEEDS_REVIEW)
        assert len(review_rows) == 1
        val_id = review_rows[0]["validation_id"]

        with conn:
            updated = review_validation_record(
                conn,
                val_id,
                decision="APPROVED",
                reviewer_user_id=user_id,
            )
        assert updated["match_status"] == MATCH_VALID
        assert updated["review_decision"] == "APPROVED"
    finally:
        conn.close()


def test_validation_api_and_auth_guards(tmp_path, monkeypatch):
    real_db = PROJECT_ROOT / "data" / "recruitment.db"
    copy_db = tmp_path / "api_val.db"
    shutil.copy2(real_db, copy_db)

    monkeypatch.setattr(app_module, "DB", copy_db)
    monkeypatch.setenv("RECRUITIQ_DB_PATH", str(copy_db))
    app_module._migrated_dbs.clear()

    client = TestClient(app_module.app)

    # All sensitive read endpoints must now require authentication
    for ep in (
        "/api/jobs/1",
        "/api/leads/1",
        "/api/contacts",
        "/api/recruiters",
        "/api/candidates",
        "/api/posts",
        "/api/pipeline/status",
        "/api/validation",
        "/api/validation/summary",
    ):
        assert client.get(ep).status_code == 401, f"Expected 401 for unauthenticated {ep}"

    # Register & login
    reg = client.post(
        "/api/auth/register",
        json={
            "full_name": "Validator User",
            "email": "valuser@example.com",
            "password": "SafePassword!2026",
            "confirm_password": "SafePassword!2026",
            "accepted_terms": True,
        },
    )
    assert reg.status_code == 201
    login = client.post(
        "/api/auth/login",
        json={"email": "valuser@example.com", "password": "SafePassword!2026"},
    )
    assert login.status_code == 200
    assert client.get("/api/validation/summary").status_code == 200
    assert client.get("/api/validation").status_code == 200
    assert client.get("/api/pipeline/status").status_code == 200


def test_location_word_does_not_satisfy_skill_match():
    post = {
        "content": "Hiring Senior Accountant in Austin, Texas. Full-time W2 role. Send resume to hr@acct.com",
        "author": "HR Team",
    }
    res = validate_post_match(post, "Find Java C2C developers in Texas", search_mode="RECRUITMENT")
    assert res["industry_match"] is False
    assert res["match_status"] == MATCH_INVALID


def test_python_full_stack_india_strict_skill_and_location():
    query = "Python Full Stack Developers in India"

    valid_india = validate_post_match(
        {"content": "We are hiring a Python Full Stack Developer in Bengaluru, India. Share resume."},
        query,
        search_mode="RECRUITMENT",
    )
    assert valid_india["match_status"] == MATCH_VALID
    assert valid_india["industry_match"] is True
    assert valid_india["location_match"] is True

    japan_post = validate_post_match(
        {"content": "Hiring Python Full Stack Developer in Tokyo, Japan. Send resume."},
        query,
        search_mode="RECRUITMENT",
    )
    assert japan_post["match_status"] == MATCH_INVALID
    assert japan_post["location_match"] is False

    java_india_post = validate_post_match(
        {"content": "Urgent hiring: Java Full Stack Developer in Hyderabad, India. Send resume."},
        query,
        search_mode="RECRUITMENT",
    )
    assert java_india_post["match_status"] == MATCH_INVALID
    assert java_india_post["industry_match"] is False


def test_b2b_buyers_home_decor_matches_broad_buyer_signals():
    query = "buyers home decor"
    boutique_post = validate_post_match(
        {
            "author": "Aria Living",
            "content": "Our home decor showroom and interior design boutique is sourcing new accent furniture and lighting collections.",
        },
        query,
        search_mode="B2B_LEAD_GENERATION",
    )
    assert boutique_post["match_status"] == MATCH_VALID
    assert boutique_post["industry_match"] is True
    assert boutique_post["intent_match"] is True
