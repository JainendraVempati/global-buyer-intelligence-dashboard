import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from modules import filtering


def test_b2b_platform_and_closeout_seller_refinements():
    ctx = {
        "search_mode": "B2B_LEAD_GENERATION",
        "original_query": "Home Decor Buyers USA",
        "industry": "Home Decor",
        "location": {"country": "USA"},
        "desired_commercial_roles": ["BUYER", "RETAILER", "IMPORTER"],
    }

    gsf_match = {
        "post_category": "BUSINESS_LEAD",
        "is_business_lead": True,
        "business_name": "GSF Match",
        "business_category": "Home Decor",
        "business_type": "B2B Matching Platform",
        "lead_classification": "BUYER",
        "industry_match": "EXACT",
        "country": "USA",
        "summary": "GSF Match is a B2B matching platform connecting buyers and suppliers.",
    }
    filtering.filter_b2b_post(gsf_match, search_context=ctx)
    assert gsf_match["qualification_status"] == "REJECTED_ROLE"
    assert gsf_match["lead_classification"] == "INTERMEDIARY_PLATFORM"
    assert gsf_match["buyer_status"] == "NOT_BUYER"
    assert gsf_match["is_business_lead"] is False

    closeouts = {
        "post_category": "BUSINESS_LEAD",
        "is_business_lead": True,
        "business_name": "Buy Sell Closeouts",
        "business_category": "Home Decor",
        "business_type": "Closeout Liquidator",
        "lead_classification": "BUYER",
        "buyer_status": "CONFIRMED_BUYER",
        "industry_match": "EXACT",
        "country": "USA",
        "summary": "Buy Sell Closeouts offering wholesale closeout home decor inventory.",
    }
    filtering.filter_b2b_post(closeouts, search_context=ctx)
    assert closeouts["business_role"] == "SELLER"
    assert closeouts["buyer_status"] == "NOT_BUYER"
    assert closeouts["lead_classification"] == "SELLER"
