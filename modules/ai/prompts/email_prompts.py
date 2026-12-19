"""Prompts for Qwen email generation, follow-ups, and reply classification."""

from __future__ import annotations

import json
from typing import Any

EMAIL_PURPOSES = {
    "B2B_BUYER_OUTREACH": "Introduce products/services to a potential B2B buyer or importer.",
    "B2B_SUPPLIER_OUTREACH": "Introduce your business to a supplier or manufacturer.",
    "DISTRIBUTOR_OUTREACH": "Explore wholesale distribution partnerships.",
    "RETAILER_OUTREACH": "Explore retail supply opportunities.",
    "RECRUITER_OUTREACH": "Introduce a candidate or staffing capability to a recruiter.",
    "JOB_APPLICATION_OUTREACH": "Express interest in a specific job requirement.",
    "FOLLOWUP_EMAIL": "Politely follow up on an earlier sent email.",
}


def build_email_generation_prompt(
    *,
    email_type: str,
    tone: str,
    opportunity_context: dict[str, Any],
    user_profile: dict[str, Any],
) -> str:
    purpose_desc = EMAIL_PURPOSES.get(email_type, EMAIL_PURPOSES["B2B_BUYER_OUTREACH"])
    return (
        "You are an expert B2B and recruitment outreach assistant.\n"
        f"Email purpose: {email_type} — {purpose_desc}\n"
        f"Tone: {tone}\n\n"
        "STRICT RULES:\n"
        "1. Use ONLY verified facts from the provided JSON context.\n"
        "2. Do NOT invent prior conversations, fake relationships, or unverified claims.\n"
        "3. Keep the email concise, clear, and professional.\n"
        "4. Return valid JSON ONLY with keys: subject, body, personalization_reason, confidence (0.0-1.0).\n\n"
        f"OPPORTUNITY CONTEXT:\n{json.dumps(opportunity_context, ensure_ascii=False)}\n\n"
        f"SENDER PROFILE:\n{json.dumps(user_profile, ensure_ascii=False)}\n"
    )


def build_followup_prompt(
    *,
    followup_number: int,
    original_subject: str,
    original_body: str,
    recipient_name: str | None,
    user_profile: dict[str, Any],
) -> str:
    return (
        "You are an outreach assistant drafting a polite follow-up email.\n"
        f"Follow-up number: {followup_number}\n"
        "Return valid JSON ONLY with keys: subject, body, personalization_reason, confidence.\n"
        "Do NOT invent any new claims. Reference the original email politely.\n\n"
        f"Recipient name: {recipient_name or 'there'}\n"
        f"Original subject: {original_subject}\n"
        f"Original body:\n{original_body[:1200]}\n\n"
        f"Sender profile:\n{json.dumps(user_profile, ensure_ascii=False)}\n"
    )


def build_reply_classification_prompt(*, subject: str, reply_text: str) -> str:
    return (
        "Classify the incoming email reply into exactly one category:\n"
        "INTERESTED, NOT_INTERESTED, DETAILS_REQUESTED, REFERRAL, OUT_OF_OFFICE, UNCLEAR.\n"
        "Return valid JSON ONLY with keys: category, next_action, confidence.\n\n"
        f"Subject: {subject}\n"
        f"Reply text:\n{reply_text[:2000]}\n"
    )
