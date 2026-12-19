"""Independent LinkedIn Match Validator stage for RecruitIQ.

Validates extracted LinkedIn posts against the user's ORIGINAL search request
before posts are sent to Gemini opportunity analysis.

Kept strictly separate from:
- Gemini Opportunity Intelligence (modules/ai_manager.py)
- Python Qualification Engine (modules/filtering.py)
- User-specific Activity Tracking (modules/services/activity_service.py)
"""

from modules.validation.b2b_validator import validate_b2b_match
from modules.validation.match_validator import (
    MATCH_INVALID,
    MATCH_NEEDS_REVIEW,
    MATCH_VALID,
    validate_post_match,
)
from modules.validation.recruitment_validator import validate_recruitment_match
from modules.validation.validation_manager import (
    REJECTED_MATCH_FILE,
    REVIEW_MATCH_FILE,
    VALIDATED_POSTS_FILE,
    VALIDATION_RESULTS_FILE,
    get_validation_record,
    get_validation_summary,
    list_validation_records,
    persist_validation_results,
    review_validation_record,
    validate_extracted_posts,
)

__all__ = [
    "MATCH_INVALID",
    "MATCH_NEEDS_REVIEW",
    "MATCH_VALID",
    "REJECTED_MATCH_FILE",
    "REVIEW_MATCH_FILE",
    "VALIDATED_POSTS_FILE",
    "VALIDATION_RESULTS_FILE",
    "get_validation_record",
    "get_validation_summary",
    "list_validation_records",
    "persist_validation_results",
    "review_validation_record",
    "validate_b2b_match",
    "validate_extracted_posts",
    "validate_post_match",
    "validate_recruitment_match",
]
