"""Argon2 password hashing and password policy validation."""

from __future__ import annotations

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

MIN_PASSWORD_LENGTH = 12

_COMMON_COMPROMISED_PASSWORDS = frozenset(
    {
        "123456789012",
        "1234567890123",
        "password1234",
        "password12345",
        "qwerty123456",
        "admin1234567",
        "letmein12345",
        "welcome12345",
        "iloveyou1234",
        "recruitiq123",
        "changeme1234",
        "aaaaaaaaaaaa",
        "000000000000",
        "111111111111",
    }
)

_hasher = PasswordHasher()


class PasswordPolicyError(ValueError):
    """Raised when a password violates RecruitIQ's password policy."""


def validate_password_strength(password: str) -> None:
    """Validate password length and reject common compromised passwords.

    Permits long passphrases without arbitrary character-class rules and never
    truncates passwords silently.
    """
    if not isinstance(password, str) or not password:
        raise PasswordPolicyError("Password is required.")
    if len(password) < MIN_PASSWORD_LENGTH:
        raise PasswordPolicyError(
            f"Password must be at least {MIN_PASSWORD_LENGTH} characters long."
        )
    if not password.strip():
        raise PasswordPolicyError("Password cannot be only whitespace.")
    if len(set(password)) <= 1:
        raise PasswordPolicyError("Password cannot consist of a single repeated character.")
    if password.lower() in _COMMON_COMPROMISED_PASSWORDS:
        raise PasswordPolicyError("This password is too common. Choose a stronger password or passphrase.")


def hash_password(password: str) -> str:
    """Validate password strength and return an Argon2id hash."""
    validate_password_strength(password)
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    """Verify a candidate password against a stored Argon2 hash."""
    if not password or not password_hash:
        return False
    try:
        return bool(_hasher.verify(password_hash, password))
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def needs_rehash(password_hash: str) -> bool:
    """Return True if the stored Argon2 hash should be upgraded."""
    if not password_hash:
        return False
    try:
        return bool(_hasher.check_needs_rehash(password_hash))
    except InvalidHashError:
        return False
