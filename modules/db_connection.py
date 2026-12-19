"""Centralized SQLite connection and backup utilities for RecruitIQ."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = PROJECT_ROOT / "data" / "recruitment.db"
DEFAULT_BACKUP_DIR = PROJECT_ROOT / "data" / "backups"


def open_connection(db_path: Path | str = DEFAULT_DB) -> sqlite3.Connection:
    """Open a SQLite connection with foreign-key enforcement and WAL mode."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def backup_database(
    db_path: Path | str = DEFAULT_DB,
    backup_path: Path | str | None = None,
) -> Path:
    """Create a consistent SQLite backup using SQLite's online backup API."""
    src_path = Path(db_path)
    if not src_path.exists():
        raise FileNotFoundError(f"Source database not found: {src_path}")

    if backup_path is None:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        dst_path = DEFAULT_BACKUP_DIR / f"recruitment_backup_{stamp}.db"
    else:
        dst_path = Path(backup_path)

    dst_path.parent.mkdir(parents=True, exist_ok=True)

    src_conn = sqlite3.connect(src_path)
    dst_conn = sqlite3.connect(dst_path)
    try:
        with dst_conn:
            src_conn.backup(dst_conn)
        integrity = dst_conn.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise RuntimeError(f"Backup integrity check failed: {integrity}")
    finally:
        dst_conn.close()
        src_conn.close()

    return dst_path
