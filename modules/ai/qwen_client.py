"""Shared Ollama/Qwen 2.5 7B JSON client with retries and Pydantic validation."""

from __future__ import annotations

import json
import os
import time
from typing import TypeVar

import ollama
from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)
DEFAULT_QWEN_MODEL = os.environ.get("RECRUITIQ_QWEN_MODEL", "qwen2.5:7b")


def call_qwen_json(
    prompt: str,
    schema: type[T],
    *,
    model: str = DEFAULT_QWEN_MODEL,
    temperature: float = 0.2,
    max_retries: int = 2,
    max_prompt_chars: int = 12000,
) -> T:
    """Call local Qwen via Ollama expecting JSON and validate with a Pydantic schema."""
    trimmed_prompt = prompt[:max_prompt_chars]
    last_exc: Exception | None = None

    for attempt in range(max_retries + 1):
        try:
            response = ollama.chat(
                model=model,
                messages=[{"role": "user", "content": trimmed_prompt}],
                format="json",
                options={"temperature": temperature},
            )
            content = response["message"]["content"]
            parsed = json.loads(content) if isinstance(content, str) else content
            return schema.model_validate(parsed)
        except Exception as exc:
            last_exc = exc
            if attempt < max_retries:
                time.sleep(0.3 * (attempt + 1))

    raise RuntimeError(f"Qwen structured call failed: {last_exc}") from last_exc
