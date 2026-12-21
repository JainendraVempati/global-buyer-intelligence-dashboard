"""Per-user resume upload, text extraction, and LangChain + OpenRouter parsing service."""

from __future__ import annotations

import io
import json
import os
import re
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from pydantic import BaseModel, Field, field_validator

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
RESUMES_DIR = PROJECT_ROOT / "data" / "resumes"
MAX_RESUME_BYTES = 10 * 1024 * 1024  # 10 MB
ALLOWED_EXTENSIONS = frozenset({".pdf", ".doc", ".docx"})
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_OPENROUTER_MODEL = "openrouter/free"
OPENROUTER_TIMEOUT_MS = 90_000
OPENROUTER_MAX_ATTEMPTS = 3

_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._\-]+")
_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", flags=re.IGNORECASE | re.DOTALL)


class ResumeConfigError(RuntimeError):
    """Raised when OpenRouter API key or langchain-openrouter package is not configured."""


def _coerce_str(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (int, float, bool)):
        return str(value)
    return ""


def _coerce_optional_str(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        cleaned = value.strip()
        return cleaned or None
    if isinstance(value, (int, float)):
        return str(value)
    return None


def _coerce_str_list(value: Any) -> list[str]:
    if not value:
        return []
    raw_items = value if isinstance(value, list) else [value]
    result: list[str] = []
    for item in raw_items:
        if item is None:
            continue
        if isinstance(item, str):
            cleaned = item.strip()
            if cleaned:
                result.append(cleaned)
        elif isinstance(item, (int, float, bool)):
            result.append(str(item))
        elif isinstance(item, dict):
            label = item.get("name") or item.get("title") or item.get("value") or item.get("url")
            if label and str(label).strip():
                result.append(str(label).strip())
    return result


class ExperienceItem(BaseModel):
    role: str = ""
    company: str = ""
    duration: str = ""
    location: str = ""
    highlights: list[str] = Field(default_factory=list)

    @field_validator("role", "company", "duration", "location", mode="before")
    @classmethod
    def _coerce_text_fields(cls, v: Any) -> str:
        return _coerce_str(v)

    @field_validator("highlights", mode="before")
    @classmethod
    def _coerce_highlights(cls, v: Any) -> list[str]:
        return _coerce_str_list(v)


class EducationItem(BaseModel):
    degree: str = ""
    institution: str = ""
    year: str = ""
    details: str = ""

    @field_validator("degree", "institution", "year", "details", mode="before")
    @classmethod
    def _coerce_text_fields(cls, v: Any) -> str:
        return _coerce_str(v)


class ProjectItem(BaseModel):
    name: str = ""
    description: str = ""
    technologies: list[str] = Field(default_factory=list)
    url: str = ""

    @field_validator("name", "description", "url", mode="before")
    @classmethod
    def _coerce_text_fields(cls, v: Any) -> str:
        return _coerce_str(v)

    @field_validator("technologies", mode="before")
    @classmethod
    def _coerce_technologies(cls, v: Any) -> list[str]:
        return _coerce_str_list(v)


class ResumeExtractionSchema(BaseModel):
    full_name: str | None = None
    email: str | None = None
    phone: str | None = None
    location: str | None = None
    summary: str | None = None
    skills: list[str] = Field(default_factory=list)
    total_experience_years: float | None = None
    experience: list[ExperienceItem] = Field(default_factory=list)
    education: list[EducationItem] = Field(default_factory=list)
    projects: list[ProjectItem] = Field(default_factory=list)
    certifications: list[str] = Field(default_factory=list)
    languages: list[str] = Field(default_factory=list)
    links: list[str] = Field(default_factory=list)
    preferred_roles: list[str] = Field(default_factory=list)
    work_authorization: str | None = None

    @field_validator("full_name", "email", "phone", "location", "summary", "work_authorization", mode="before")
    @classmethod
    def _coerce_opt_text(cls, v: Any) -> str | None:
        return _coerce_optional_str(v)

    @field_validator("total_experience_years", mode="before")
    @classmethod
    def _coerce_experience_years(cls, v: Any) -> float | None:
        if v is None or v == "":
            return None
        if isinstance(v, bool):
            return None
        if isinstance(v, (int, float)):
            return float(v)
        m = re.search(r"\d+(?:\.\d+)?", str(v))
        return float(m.group(0)) if m else None

    @field_validator("skills", "certifications", "languages", "links", "preferred_roles", mode="before")
    @classmethod
    def _coerce_string_lists(cls, v: Any) -> list[str]:
        return _coerce_str_list(v)

    @field_validator("experience", "education", "projects", mode="before")
    @classmethod
    def _coerce_object_lists(cls, v: Any) -> list[Any]:
        if not v:
            return []
        if isinstance(v, dict):
            return [v]
        if isinstance(v, list):
            return [x for x in v if isinstance(x, dict)]
        return []


def _sanitize_filename(filename: str) -> str:
    base = Path(filename or "resume.pdf").name.strip()
    cleaned = _SAFE_NAME_RE.sub("_", base).strip("._")
    return cleaned[:120] or "resume.pdf"


def extract_resume_text(filename: str, data_bytes: bytes) -> str:
    """Extract plain text from a PDF or DOCX resume file."""
    ext = Path(filename or "").suffix.lower()
    if ext == ".pdf":
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data_bytes))
        pages: list[str] = []
        for page in reader.pages:
            txt = page.extract_text() or ""
            if txt.strip():
                pages.append(txt.strip())
        return "\n\n".join(pages).strip()

    if ext == ".docx":
        from docx import Document

        doc = Document(io.BytesIO(data_bytes))
        parts: list[str] = []
        for p in doc.paragraphs:
            if p.text and p.text.strip():
                parts.append(p.text.strip())
        for table in doc.tables:
            for row in table.rows:
                row_text = " | ".join(cell.text.strip() for cell in row.cells if cell.text.strip())
                if row_text:
                    parts.append(row_text)
        return "\n".join(parts).strip()

    if ext == ".doc":
        # Legacy binary .doc fallback: extract printable ASCII/UTF-8 runs
        decoded = data_bytes.decode("latin-1", errors="ignore")
        runs = re.findall(r"[A-Za-z0-9@.,:;!?/()\-+#'\" ]{4,}", decoded)
        return re.sub(r"\s+", " ", " ".join(runs)).strip()[:50000]

    raise ValueError(f"Unsupported resume file type '{ext}'. Upload a PDF, DOC, or DOCX file.")


def _strip_json_fences(raw: str) -> str:
    text = _THINK_BLOCK_RE.sub("", raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    return text.strip()


def _extract_message_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                if block.get("type") in (None, "text") and isinstance(block.get("text"), str):
                    parts.append(block["text"])
        return "\n".join(parts).strip()
    return str(content or "").strip()


def _extract_json_object(raw: str) -> dict[str, Any]:
    cleaned = _strip_json_fences(raw)
    if not cleaned:
        raise ValueError("OpenRouter returned an empty response.")

    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    decoder = json.JSONDecoder()
    for match in re.finditer(r"\{", cleaned):
        try:
            candidate, _ = decoder.raw_decode(cleaned, match.start())
        except json.JSONDecodeError:
            continue
        if isinstance(candidate, dict):
            return candidate

    raise ValueError("OpenRouter response did not contain a valid JSON object.")


def _is_non_retryable_openrouter_error(exc: Exception) -> bool:
    status_code = getattr(exc, "status_code", None)
    if status_code in {401, 402, 403}:
        return True
    msg = str(exc).lower()
    return any(
        token in msg
        for token in (
            "invalid api key",
            "unauthorized",
            "authentication",
            "user not found",
            "insufficient credits",
            "no cookie auth credentials",
            "error code: 401",
            "status code 401",
            "error code: 403",
            "status code 403",
        )
    )


def parse_resume_with_openrouter(raw_text: str) -> tuple[dict[str, Any], str]:
    """Parse resume text into structured JSON using LangChain + OpenRouter (supports openrouter/free)."""
    api_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    model = os.environ.get("OPENROUTER_MODEL", DEFAULT_OPENROUTER_MODEL).strip() or DEFAULT_OPENROUTER_MODEL

    if not api_key:
        raise ResumeConfigError(
            "OPENROUTER_API_KEY is blank. Add your OpenRouter API key in .env and click 'Re-parse with AI'."
        )

    try:
        from langchain_openrouter import ChatOpenRouter
    except ImportError as exc:
        raise ResumeConfigError(
            "Package 'langchain-openrouter' is not installed. Run: pip install langchain-openrouter"
        ) from exc

    from langchain_core.prompts import ChatPromptTemplate

    init_kwargs: dict[str, Any] = {
        "model": model,
        "api_key": api_key,
        "temperature": 0.0,
        "timeout": OPENROUTER_TIMEOUT_MS,
        "max_retries": 1,
        "app_url": os.environ.get("OPENROUTER_SITE_URL", "http://localhost:8000"),
        "app_title": os.environ.get("OPENROUTER_APP_NAME", "RecruitIQ"),
    }
    base_url = os.environ.get("OPENROUTER_API_BASE", "").strip()
    if base_url:
        init_kwargs["base_url"] = base_url

    llm = ChatOpenRouter(**init_kwargs)

    schema_json = json.dumps(ResumeExtractionSchema.model_json_schema(), indent=2)
    prompt = ChatPromptTemplate.from_messages(
        [
            (
                "system",
                "You are an expert technical recruiter and resume parser. "
                "Extract all factual details from the resume text and return ONLY a single valid JSON object "
                "matching the exact schema below. Do not include markdown fences, commentary, or extra text. "
                "Do not invent facts; use null for missing scalar fields and [] for missing lists.\n\n"
                "Schema:\n{schema}",
            ),
            (
                "human",
                "Parse the following resume text:\n\n{resume_text}",
            ),
        ]
    )

    chain = prompt | llm
    payload = {"schema": schema_json, "resume_text": raw_text[:28000]}

    last_error: Exception | None = None
    for attempt in range(1, OPENROUTER_MAX_ATTEMPTS + 1):
        try:
            response = chain.invoke(payload)
            content = _extract_message_text(getattr(response, "content", ""))
            parsed = _extract_json_object(content)
            validated = ResumeExtractionSchema.model_validate(parsed)
            metadata = getattr(response, "response_metadata", None) or {}
            resolved_model = str(metadata.get("model_name") or "").strip() or model
            return validated.model_dump(), resolved_model
        except Exception as exc:
            last_error = exc
            if _is_non_retryable_openrouter_error(exc):
                raise RuntimeError(f"OpenRouter authentication/access error: {exc}") from exc
            if attempt < OPENROUTER_MAX_ATTEMPTS:
                time.sleep(1.5 * attempt)

    msg = str(last_error or "Unknown OpenRouter error")
    if "429" in msg or "rate limit" in msg.lower():
        raise RuntimeError(
            "OpenRouter free-tier rate limit reached while parsing. Please wait a moment and click 'Re-parse with AI'."
        ) from last_error
    raise RuntimeError(f"OpenRouter ({model}) failed after {OPENROUTER_MAX_ATTEMPTS} attempts: {msg}") from last_error


def _decode_resume_row(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if not row:
        return None
    data = dict(row)
    data.pop("storage_path", None)
    for key in (
        "skills",
        "experience",
        "education",
        "projects",
        "certifications",
        "languages",
        "links",
        "preferred_roles",
    ):
        val = data.get(key)
        if isinstance(val, str) and val.strip():
            try:
                data[key] = json.loads(val)
            except ValueError:
                data[key] = []
        elif val is None:
            data[key] = []
    if isinstance(data.get("extracted_json"), str) and data["extracted_json"].strip():
        try:
            data["extracted_json"] = json.loads(data["extracted_json"])
        except ValueError:
            pass
    return data


def get_user_resume(conn: sqlite3.Connection, user_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM user_resumes WHERE user_id = ?",
        (user_id,),
    ).fetchone()
    return _decode_resume_row(row)


def _store_extracted_fields(
    conn: sqlite3.Connection,
    *,
    user_id: int,
    extracted: dict[str, Any],
    ai_model: str,
) -> None:
    conn.execute(
        """UPDATE user_resumes SET
            full_name = ?,
            email = ?,
            phone = ?,
            location = ?,
            summary = ?,
            skills = ?,
            total_experience_years = ?,
            experience = ?,
            education = ?,
            projects = ?,
            certifications = ?,
            languages = ?,
            links = ?,
            preferred_roles = ?,
            work_authorization = ?,
            parse_status = 'COMPLETED',
            parse_error = NULL,
            ai_provider = 'openrouter',
            ai_model = ?,
            extracted_json = ?,
            updated_at = CURRENT_TIMESTAMP
        WHERE user_id = ?""",
        (
            extracted.get("full_name"),
            extracted.get("email"),
            extracted.get("phone"),
            extracted.get("location"),
            extracted.get("summary"),
            json.dumps(extracted.get("skills") or [], ensure_ascii=False),
            extracted.get("total_experience_years"),
            json.dumps(extracted.get("experience") or [], ensure_ascii=False),
            json.dumps(extracted.get("education") or [], ensure_ascii=False),
            json.dumps(extracted.get("projects") or [], ensure_ascii=False),
            json.dumps(extracted.get("certifications") or [], ensure_ascii=False),
            json.dumps(extracted.get("languages") or [], ensure_ascii=False),
            json.dumps(extracted.get("links") or [], ensure_ascii=False),
            json.dumps(extracted.get("preferred_roles") or [], ensure_ascii=False),
            extracted.get("work_authorization"),
            ai_model,
            json.dumps(extracted, ensure_ascii=False),
            user_id,
        ),
    )


def save_and_parse_resume(
    conn: sqlite3.Connection,
    *,
    user_id: int,
    filename: str,
    content_type: str | None,
    data_bytes: bytes,
    parser_fn: Callable[[str], tuple[dict[str, Any], str]] | None = None,
) -> dict[str, Any]:
    """Save the user's PDF/DOC/DOCX resume, extract text, and parse via OpenRouter + LangChain."""
    safe_name = _sanitize_filename(filename)
    ext = Path(safe_name).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise ValueError("Only PDF, DOC, and DOCX resume files are supported.")
    if not data_bytes:
        raise ValueError("Uploaded resume file is empty.")
    if len(data_bytes) > MAX_RESUME_BYTES:
        raise ValueError("Resume file exceeds the 10 MB limit.")

    raw_text = extract_resume_text(safe_name, data_bytes)
    if not raw_text.strip():
        raise ValueError("Could not extract readable text from this resume file.")

    # Save new file first, remember old path to clean up after DB upsert succeeds
    prev = conn.execute("SELECT storage_path FROM user_resumes WHERE user_id = ?", (user_id,)).fetchone()
    old_storage_path = prev["storage_path"] if prev and prev["storage_path"] else None

    RESUMES_DIR.mkdir(parents=True, exist_ok=True)
    disk_name = f"u{user_id}_{uuid.uuid4().hex}_{safe_name}"
    dest = RESUMES_DIR / disk_name
    dest.write_bytes(data_bytes)

    resolved_ct = (content_type or "").strip() or (
        "application/pdf"
        if ext == ".pdf"
        else "application/msword"
        if ext == ".doc"
        else "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    )

    conn.execute(
        """INSERT INTO user_resumes
        (user_id, filename, content_type, file_size, storage_path, raw_text, parse_status, parse_error, uploaded_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, 'PENDING', NULL, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
        ON CONFLICT(user_id) DO UPDATE SET
            filename = excluded.filename,
            content_type = excluded.content_type,
            file_size = excluded.file_size,
            storage_path = excluded.storage_path,
            raw_text = excluded.raw_text,
            full_name = NULL,
            email = NULL,
            phone = NULL,
            location = NULL,
            summary = NULL,
            skills = NULL,
            total_experience_years = NULL,
            experience = NULL,
            education = NULL,
            projects = NULL,
            certifications = NULL,
            languages = NULL,
            links = NULL,
            preferred_roles = NULL,
            work_authorization = NULL,
            ai_model = NULL,
            extracted_json = NULL,
            parse_status = 'PENDING',
            parse_error = NULL,
            uploaded_at = CURRENT_TIMESTAMP,
            updated_at = CURRENT_TIMESTAMP""",
        (user_id, safe_name, resolved_ct, len(data_bytes), str(dest), raw_text),
    )

    if old_storage_path and old_storage_path != str(dest):
        try:
            old_path = Path(old_storage_path)
            if old_path.exists():
                old_path.unlink()
        except OSError:
            pass

    from modules.services.resume_customizer import invalidate_unsent_customized_resumes
    invalidate_unsent_customized_resumes(conn, user_id)

    parse = parser_fn or parse_resume_with_openrouter
    try:
        extracted, model_name = parse(raw_text)
        _store_extracted_fields(conn, user_id=user_id, extracted=extracted, ai_model=model_name)
    except ResumeConfigError as exc:
        conn.execute(
            "UPDATE user_resumes SET parse_status = 'NEEDS_API_KEY', parse_error = ?, updated_at = CURRENT_TIMESTAMP WHERE user_id = ?",
            (str(exc)[:500], user_id),
        )
    except Exception as exc:
        conn.execute(
            "UPDATE user_resumes SET parse_status = 'FAILED', parse_error = ?, updated_at = CURRENT_TIMESTAMP WHERE user_id = ?",
            (str(exc)[:500], user_id),
        )

    return get_user_resume(conn, user_id) or {}


def reparse_user_resume(
    conn: sqlite3.Connection,
    *,
    user_id: int,
    parser_fn: Callable[[str], tuple[dict[str, Any], str]] | None = None,
) -> dict[str, Any]:
    """Re-run OpenRouter + LangChain extraction on the user's already-uploaded resume."""
    row = conn.execute(
        "SELECT raw_text FROM user_resumes WHERE user_id = ?",
        (user_id,),
    ).fetchone()
    if not row:
        raise LookupError("No uploaded resume found for this user.")
    raw_text = (row["raw_text"] or "").strip()
    if not raw_text:
        raise ValueError("Stored resume has no extracted text to parse.")

    parse = parser_fn or parse_resume_with_openrouter
    try:
        extracted, model_name = parse(raw_text)
        _store_extracted_fields(conn, user_id=user_id, extracted=extracted, ai_model=model_name)
    except ResumeConfigError as exc:
        conn.execute(
            "UPDATE user_resumes SET parse_status = 'NEEDS_API_KEY', parse_error = ?, updated_at = CURRENT_TIMESTAMP WHERE user_id = ?",
            (str(exc)[:500], user_id),
        )
    except Exception as exc:
        conn.execute(
            "UPDATE user_resumes SET parse_status = 'FAILED', parse_error = ?, updated_at = CURRENT_TIMESTAMP WHERE user_id = ?",
            (str(exc)[:500], user_id),
        )

    return get_user_resume(conn, user_id) or {}


def delete_user_resume(conn: sqlite3.Connection, user_id: int) -> bool:
    row = conn.execute("SELECT storage_path FROM user_resumes WHERE user_id = ?", (user_id,)).fetchone()
    if not row:
        return False
    from modules.services.resume_customizer import invalidate_unsent_customized_resumes
    invalidate_unsent_customized_resumes(conn, user_id)
    conn.execute("DELETE FROM user_resumes WHERE user_id = ?", (user_id,))
    try:
        p = Path(row["storage_path"])
        if p.exists():
            p.unlink()
    except OSError:
        pass
    return True
