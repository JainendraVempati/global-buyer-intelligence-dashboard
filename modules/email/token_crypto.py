"""Fernet encryption at rest for user Gmail OAuth credentials."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_KEY_FILE = PROJECT_ROOT / "data" / ".fernet.key"


def _load_or_create_fernet_key() -> bytes:
    env_key = os.environ.get("RECRUITIQ_ENCRYPTION_KEY", "").strip()
    if env_key:
        return env_key.encode("utf-8")

    DEFAULT_KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
    if DEFAULT_KEY_FILE.exists():
        return DEFAULT_KEY_FILE.read_bytes().strip()

    key = Fernet.generate_key()
    DEFAULT_KEY_FILE.write_bytes(key)
    return key


def encrypt_credentials(payload: dict[str, Any]) -> str:
    """Encrypt an OAuth token dictionary into a Fernet ciphertext string."""
    f = Fernet(_load_or_create_fernet_key())
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return f.encrypt(raw).decode("utf-8")


def decrypt_credentials(ciphertext: str) -> dict[str, Any]:
    """Decrypt a Fernet ciphertext string back into an OAuth token dictionary."""
    if not ciphertext:
        raise ValueError("Missing encrypted credentials")
    f = Fernet(_load_or_create_fernet_key())
    raw = f.decrypt(ciphertext.encode("utf-8"))
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Invalid decrypted credentials payload")
    return data
