"""Qwen-powered reply classification with deterministic keyword fallback."""

from __future__ import annotations

import re

from pydantic import BaseModel, Field

from modules.ai.prompts.email_prompts import build_reply_classification_prompt
from modules.ai.qwen_client import call_qwen_json

REPLY_CATEGORIES = frozenset(
    {"INTERESTED", "NOT_INTERESTED", "DETAILS_REQUESTED", "REFERRAL", "OUT_OF_OFFICE", "UNCLEAR"}
)

_OOO_RE = re.compile(r"\b(?:out of office|ooo|automatic reply|auto-reply|vacation)\b", re.IGNORECASE)
_NOT_INTERESTED_RE = re.compile(r"\b(?:not interested|unsubscribe|remove me|no thanks)\b", re.IGNORECASE)
_INTERESTED_RE = re.compile(r"\b(?:interested|let's talk|lets talk|call|schedule|send catalog|pricing)\b", re.IGNORECASE)


class ReplyClassificationSchema(BaseModel):
    category: str
    next_action: str = ""
    confidence: float = Field(default=0.7, ge=0.0, le=1.0)


def classify_reply(*, subject: str, reply_text: str) -> dict[str, object]:
    """Classify an incoming email reply; out-of-office is separated from genuine replies."""
    combined = f"{subject}\n{reply_text}"
    if _OOO_RE.search(combined):
        return {
            "category": "OUT_OF_OFFICE",
            "next_action": "Keep follow-up schedule active",
            "confidence": 0.95,
        }

    prompt = build_reply_classification_prompt(subject=subject, reply_text=reply_text)
    try:
        res = call_qwen_json(prompt, ReplyClassificationSchema, temperature=0.1, max_retries=1)
        cat = res.category.strip().upper()
        if cat not in REPLY_CATEGORIES:
            cat = "UNCLEAR"
        return {"category": cat, "next_action": res.next_action, "confidence": res.confidence}
    except Exception:
        if _NOT_INTERESTED_RE.search(combined):
            return {"category": "NOT_INTERESTED", "next_action": "Suppress future outreach", "confidence": 0.85}
        if _INTERESTED_RE.search(combined):
            return {"category": "INTERESTED", "next_action": "Respond promptly", "confidence": 0.85}
        return {"category": "UNCLEAR", "next_action": "Review reply manually", "confidence": 0.5}
