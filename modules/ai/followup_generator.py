"""Qwen-powered follow-up draft generator with deterministic fallback."""

from __future__ import annotations

from typing import Any

from modules.ai.email_generator import GeneratedEmailSchema
from modules.ai.prompts.email_prompts import build_followup_prompt
from modules.ai.qwen_client import call_qwen_json


def generate_followup_draft(
    *,
    followup_number: int,
    original_subject: str,
    original_body: str,
    recipient_name: str | None,
    user_profile: dict[str, Any],
) -> dict[str, Any]:
    prompt = build_followup_prompt(
        followup_number=followup_number,
        original_subject=original_subject,
        original_body=original_body,
        recipient_name=recipient_name,
        user_profile=user_profile,
    )
    try:
        res = call_qwen_json(prompt, GeneratedEmailSchema, temperature=0.25, max_retries=1)
        return res.model_dump()
    except Exception:
        sender_name = user_profile.get("full_name") or "RecruitIQ User"
        subj = original_subject if original_subject.lower().startswith("re:") else f"Re: {original_subject}"
        return {
            "subject": subj,
            "body": (
                f"Hello {recipient_name or 'there'},\n\n"
                f"I wanted to politely follow up on my earlier email regarding \"{original_subject}\".\n"
                f"Please let me know if you have a moment to connect.\n\n"
                f"Best regards,\n{sender_name}"
            ),
            "personalization_reason": f"Follow-up #{followup_number} referencing original outreach.",
            "confidence": 0.75,
        }
