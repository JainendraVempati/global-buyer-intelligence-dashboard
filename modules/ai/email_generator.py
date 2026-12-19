"""Qwen-powered email draft generator with deterministic fallback."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from modules.ai.prompts.email_prompts import build_email_generation_prompt
from modules.ai.qwen_client import call_qwen_json


class GeneratedEmailSchema(BaseModel):
    subject: str = Field(min_length=1)
    body: str = Field(min_length=1)
    personalization_reason: str = ""
    confidence: float = Field(default=0.75, ge=0.0, le=1.0)


def generate_personalized_email(
    *,
    email_type: str,
    tone: str,
    opportunity_context: dict[str, Any],
    user_profile: dict[str, Any],
) -> dict[str, Any]:
    """Generate a personalized email using Qwen, with a safe template fallback if Ollama is offline."""
    prompt = build_email_generation_prompt(
        email_type=email_type,
        tone=tone,
        opportunity_context=opportunity_context,
        user_profile=user_profile,
    )
    try:
        result = call_qwen_json(prompt, GeneratedEmailSchema, temperature=0.3, max_retries=1)
        data = result.model_dump()
    except Exception:
        data = _deterministic_fallback_email(
            email_type=email_type,
            opportunity_context=opportunity_context,
            user_profile=user_profile,
        )

    signature = (user_profile.get("email_signature") or "").strip()
    if signature and signature not in data["body"]:
        data["body"] = f"{data['body'].rstrip()}\n\n{signature}"
    return data


def _deterministic_fallback_email(
    *,
    email_type: str,
    opportunity_context: dict[str, Any],
    user_profile: dict[str, Any],
) -> dict[str, Any]:
    recipient = opportunity_context.get("contact_name") or opportunity_context.get("recruiter_name") or "there"
    sender_name = user_profile.get("full_name") or "RecruitIQ User"
    sender_company = user_profile.get("company_name") or ""
    company_suffix = f" at {sender_company}" if sender_company else ""

    if "RECRUITER" in email_type or "JOB" in email_type:
        job_title = opportunity_context.get("job_title") or "the open role"
        subject = f"Regarding {job_title} opportunity"
        body = (
            f"Hello {recipient},\n\n"
            f"I saw your post regarding {job_title} and wanted to reach out to learn more about the requirement.\n\n"
            f"Best regards,\n{sender_name}{company_suffix}"
        )
    else:
        target_company = opportunity_context.get("business_name") or "your team"
        products = user_profile.get("products_services") or opportunity_context.get("products") or "our products"
        subject = f"Exploring collaboration with {target_company}"
        body = (
            f"Hello {recipient},\n\n"
            f"I came across {target_company} and wanted to connect regarding {products}.\n\n"
            f"Let me know if you would be open to a brief conversation.\n\n"
            f"Best regards,\n{sender_name}{company_suffix}"
        )

    return {
        "subject": subject,
        "body": body,
        "personalization_reason": "Generated from verified opportunity and sender profile context.",
        "confidence": 0.7,
    }
