"""User profile retrieval and update operations."""

from __future__ import annotations

import sqlite3
from typing import Any

from modules.database_manager import clean_text, upsert_user_profile


def get_user_with_profile(conn: sqlite3.Connection, user_id: int) -> dict[str, Any] | None:
    """Fetch a user's public account fields and profile without sensitive hashes."""
    row = conn.execute(
        """SELECT
            u.user_id,
            u.full_name,
            u.email,
            u.role,
            u.is_active,
            u.email_verified,
            u.created_at,
            u.updated_at,
            p.phone,
            p.company_name,
            p.designation,
            p.location,
            p.products_services,
            p.website,
            p.email_signature,
            p.preferred_tone
        FROM users u
        LEFT JOIN user_profiles p ON p.user_id = u.user_id
        WHERE u.user_id = ?""",
        (user_id,),
    ).fetchone()
    if not row:
        return None
    data = dict(row)
    data["is_active"] = bool(data["is_active"])
    data["email_verified"] = bool(data.get("email_verified"))
    return data


def update_user_profile(
    conn: sqlite3.Connection,
    user_id: int,
    *,
    full_name: str | None = None,
    phone: str | None = None,
    company_name: str | None = None,
    designation: str | None = None,
    location: str | None = None,
    products_services: str | None = None,
    website: str | None = None,
    email_signature: str | None = None,
    preferred_tone: str | None = None,
) -> dict[str, Any]:
    """Update the authenticated user's name and profile/outreach fields."""
    if full_name is not None:
        cleaned_name = clean_text(full_name)
        if not cleaned_name:
            raise ValueError("Full name cannot be empty.")
        conn.execute(
            "UPDATE users SET full_name = ?, updated_at = CURRENT_TIMESTAMP WHERE user_id = ?",
            (cleaned_name, user_id),
        )

    upsert_user_profile(
        conn,
        user_id=user_id,
        phone=phone,
        company_name=company_name,
        designation=designation,
        location=location,
    )
    conn.execute(
        """UPDATE user_profiles SET
            products_services = COALESCE(?, products_services),
            website = COALESCE(?, website),
            email_signature = COALESCE(?, email_signature),
            preferred_tone = COALESCE(?, preferred_tone),
            updated_at = CURRENT_TIMESTAMP
        WHERE user_id = ?""",
        (
            clean_text(products_services),
            clean_text(website),
            clean_text(email_signature),
            clean_text(preferred_tone),
            user_id,
        ),
    )
    profile = get_user_with_profile(conn, user_id)
    if not profile:
        raise ValueError("User not found.")
    return profile
