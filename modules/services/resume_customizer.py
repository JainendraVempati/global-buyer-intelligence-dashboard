"""AI-powered per-JD resume customizer with style-preserving DOCX XML rewriting and PDF export."""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import time
from pathlib import Path
from typing import Any, Callable

from docx import Document
from pydantic import BaseModel, Field

from modules.email.outreach_service import add_draft_attachment, delete_draft_attachment
from modules.services.lock_util import SCRATCH_DIR, word_com_lock
from modules.services.resume_service import (
    DEFAULT_OPENROUTER_MODEL,
    OPENROUTER_MAX_ATTEMPTS,
    OPENROUTER_TIMEOUT_MS,
    _extract_json_object,
    _extract_message_text,
    _is_non_retryable_openrouter_error,
)

_SUMMARY_HEADERS = frozenset({
    "summary",
    "professional summary",
    "career summary",
    "executive summary",
    "profile",
    "objective",
    "about me",
})
_EXPERIENCE_HEADERS = frozenset({
    "experience",
    "work experience",
    "professional experience",
    "employment history",
    "projects",
    "key projects",
    "project experience",
})
_SKILLS_HEADERS = frozenset({
    "skills",
    "technical skills",
    "core competencies",
    "technologies",
    "tech stack",
    "skills & tools",
})
_STOP_HEADERS = frozenset({
    "education",
    "certifications",
    "certificates",
    "awards",
    "publications",
    "languages",
    "references",
    "interests",
    "volunteer",
})


class TailoredResumeSchema(BaseModel):
    rewritten_summary: str | None = None
    rewritten_paragraphs: dict[str, str] = Field(default_factory=dict)
    rewritten_skills: list[str] = Field(default_factory=list)


def _normalize_heading(text: str) -> str:
    cleaned = re.sub(r"[^a-z0-9 &]+", " ", (text or "").strip().lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def _build_docx_from_resume_record(resume_row: dict[str, Any], dest_docx: Path) -> Path:
    """Fallback DOCX builder from extracted resume fields/raw_text when pdf2docx is unavailable."""
    doc = Document()
    full_name = resume_row.get("full_name") or "Candidate Resume"
    doc.add_heading(str(full_name), level=1)

    contact_parts = [
        str(x).strip()
        for x in (resume_row.get("email"), resume_row.get("phone"), resume_row.get("location"))
        if x and str(x).strip()
    ]
    if contact_parts:
        doc.add_paragraph(" | ".join(contact_parts))

    summary = (resume_row.get("summary") or "").strip()
    if summary:
        doc.add_heading("Professional Summary", level=2)
        doc.add_paragraph(summary)

    skills = resume_row.get("skills") or []
    if skills:
        doc.add_heading("Technical Skills", level=2)
        doc.add_paragraph(", ".join(str(s) for s in skills if str(s).strip()))

    experience = resume_row.get("experience") or []
    if experience:
        doc.add_heading("Work Experience", level=2)
        for item in experience:
            if not isinstance(item, dict):
                continue
            header = " — ".join(
                str(x).strip()
                for x in (item.get("role"), item.get("company"), item.get("duration"))
                if x and str(x).strip()
            )
            if header:
                doc.add_paragraph(header)
            for h in item.get("highlights") or []:
                if str(h).strip():
                    doc.add_paragraph(f"• {str(h).strip()}")

    projects = resume_row.get("projects") or []
    if projects:
        doc.add_heading("Projects", level=2)
        for proj in projects:
            if not isinstance(proj, dict):
                continue
            title = str(proj.get("name") or "").strip()
            desc = str(proj.get("description") or "").strip()
            if title:
                doc.add_paragraph(title)
            if desc:
                doc.add_paragraph(f"• {desc}")

    education = resume_row.get("education") or []
    if education:
        doc.add_heading("Education", level=2)
        for ed in education:
            if not isinstance(ed, dict):
                continue
            line = " — ".join(
                str(x).strip()
                for x in (ed.get("degree"), ed.get("institution"), ed.get("year"))
                if x and str(x).strip()
            )
            if line:
                doc.add_paragraph(line)

    if not summary and not skills and not experience and not projects:
        raw_text = (resume_row.get("raw_text") or "").strip()
        if raw_text:
            doc.add_heading("Professional Summary", level=2)
            for line in raw_text.splitlines():
                if line.strip():
                    doc.add_paragraph(line.strip())

    dest_docx.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(dest_docx))
    return dest_docx


def prepare_base_docx(resume_row: dict[str, Any], dest_docx: Path) -> tuple[Path, str]:
    """Produce a working .docx from the user's uploaded PDF/DOCX/DOC resume."""
    src_path = Path(str(resume_row.get("storage_path") or ""))
    if not src_path.exists():
        raise FileNotFoundError("Original uploaded resume file could not be found on disk.")

    dest_docx.parent.mkdir(parents=True, exist_ok=True)
    ext = src_path.suffix.lower()

    if ext == ".docx":
        shutil.copy2(src_path, dest_docx)
        return dest_docx, "docx-direct"

    if ext == ".pdf":
        try:
            from pdf2docx import Converter  # type: ignore[import-not-found]

            cv = Converter(str(src_path))
            try:
                cv.convert(str(dest_docx))
            finally:
                cv.close()
            if dest_docx.exists() and dest_docx.stat().st_size > 0:
                return dest_docx, "pdf2docx"
        except Exception:
            pass
        return _build_docx_from_resume_record(resume_row, dest_docx), "text-fallback-docx"

    return _build_docx_from_resume_record(resume_row, dest_docx), "text-fallback-docx"


def extract_docx_sections(docx_path: Path) -> dict[str, Any]:
    """Extract summary, experience/project paragraphs, and skills from a .docx file."""
    doc = Document(str(docx_path))
    summary_items: list[dict[str, Any]] = []
    exp_items: list[dict[str, Any]] = []
    skills_items: list[dict[str, Any]] = []

    section: str | None = None
    for idx, para in enumerate(doc.paragraphs):
        txt = (para.text or "").strip()
        if not txt:
            continue
        norm = _normalize_heading(txt)
        is_short_heading = len(txt.split()) <= 5 and len(txt) <= 50
        if is_short_heading:
            if norm in _SUMMARY_HEADERS:
                section = "summary"
                continue
            if norm in _EXPERIENCE_HEADERS:
                section = "experience"
                continue
            if norm in _SKILLS_HEADERS:
                section = "skills"
                continue
            if norm in _STOP_HEADERS:
                section = None
                continue

        if section == "summary":
            summary_items.append({"index": idx, "text": txt})
        elif section == "experience":
            if len(txt) >= 25:
                exp_items.append({"index": idx, "text": txt})
        elif section == "skills":
            skills_items.append({"index": idx, "text": txt})

    # Fallback if no standard headings were detected: use top long paragraphs
    if not summary_items and not exp_items:
        for idx, para in enumerate(doc.paragraphs):
            txt = (para.text or "").strip()
            if len(txt) >= 60:
                exp_items.append({"index": idx, "text": txt})
            if len(exp_items) >= 10:
                break

    return {
        "summary": summary_items[:4],
        "experience": exp_items[:18],
        "skills": skills_items[:8],
    }


def _deterministic_tailor(jd_context: dict[str, Any], sections: dict[str, Any]) -> dict[str, Any]:
    """Safe deterministic fallback when external LLM APIs are unavailable."""
    raw_skills = jd_context.get("required_skills") or []
    if isinstance(raw_skills, str):
        try:
            parsed = json.loads(raw_skills)
            jd_skills = [str(s).strip() for s in parsed if str(s).strip()] if isinstance(parsed, list) else [raw_skills]
        except ValueError:
            jd_skills = [s.strip() for s in raw_skills.split(",") if s.strip()]
    else:
        jd_skills = [str(s).strip() for s in raw_skills if str(s).strip()]

    top_skills = jd_skills[:6]
    job_title = (jd_context.get("job_title") or "").strip()

    rewritten_summary = None
    if sections.get("summary"):
        base_sum = sections["summary"][0]["text"]
        if top_skills:
            missing = [s for s in top_skills[:4] if s.lower() not in base_sum.lower()]
            if missing:
                role_note = f" aligned with {job_title} requirements" if job_title else ""
                rewritten_summary = f"{base_sum.rstrip('.')} — Experienced with {', '.join(missing)}{role_note}."

    rewritten_skills: list[str] = []
    if sections.get("skills"):
        existing_text = ", ".join(item["text"] for item in sections["skills"])
        missing = [s for s in top_skills if s.lower() not in existing_text.lower()]
        if missing:
            rewritten_skills = [f"{sections['skills'][0]['text'].rstrip(', ')}, {', '.join(missing)}"]

    return {
        "rewritten_summary": rewritten_summary,
        "rewritten_paragraphs": {},
        "rewritten_skills": rewritten_skills,
    }


def tailor_resume_with_ai(
    jd_context: dict[str, Any],
    sections: dict[str, Any],
) -> tuple[dict[str, Any], str]:
    """Tailor extracted resume sections to match the target job description via OpenRouter (with fallbacks)."""
    if not sections.get("summary") and not sections.get("experience") and not sections.get("skills"):
        return {"rewritten_summary": None, "rewritten_paragraphs": {}, "rewritten_skills": []}, "deterministic"

    prompt_text = (
        "You are an expert technical resume editor. Tailor the candidate's existing resume sections "
        "to align with the target job description while staying 100% truthful to the candidate's real "
        "history (do NOT invent fake companies, degrees, or roles). Weave relevant job-description "
        "technologies naturally into the summary, experience/project bullets, and skills.\n\n"
        "Return ONLY a valid JSON object with exact keys:\n"
        '- "rewritten_summary": string or null\n'
        '- "rewritten_paragraphs": object mapping string paragraph index (from the input) to rewritten text\n'
        '- "rewritten_skills": list of strings\n\n'
        f"TARGET JOB:\n{json.dumps(jd_context, ensure_ascii=False)}\n\n"
        f"RESUME SECTIONS:\n{json.dumps(sections, ensure_ascii=False)}"
    )

    api_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    model = os.environ.get("OPENROUTER_MODEL", DEFAULT_OPENROUTER_MODEL).strip() or DEFAULT_OPENROUTER_MODEL

    if api_key:
        try:
            from langchain_openrouter import ChatOpenRouter  # type: ignore[import-not-found]

            init_kwargs: dict[str, Any] = {
                "model": model,
                "api_key": api_key,
                "temperature": 0.2,
                "timeout": OPENROUTER_TIMEOUT_MS,
                "max_retries": 1,
                "app_url": os.environ.get("OPENROUTER_SITE_URL", "http://localhost:8000"),
                "app_title": os.environ.get("OPENROUTER_APP_NAME", "RecruitIQ"),
            }
            base_url = os.environ.get("OPENROUTER_API_BASE", "").strip()
            if base_url:
                init_kwargs["base_url"] = base_url
            llm = ChatOpenRouter(**init_kwargs)

            for attempt in range(1, OPENROUTER_MAX_ATTEMPTS + 1):
                try:
                    resp = llm.invoke(prompt_text)
                    content = _extract_message_text(getattr(resp, "content", ""))
                    parsed = _extract_json_object(content)
                    validated = TailoredResumeSchema.model_validate(parsed)
                    meta = getattr(resp, "response_metadata", None) or {}
                    used_model = str(meta.get("model_name") or "").strip() or model
                    return validated.model_dump(), used_model
                except Exception as exc:
                    if _is_non_retryable_openrouter_error(exc):
                        break
                    if attempt < OPENROUTER_MAX_ATTEMPTS:
                        time.sleep(1.0 * attempt)
        except Exception:
            pass

    # Secondary Gemini fallback if configured
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if gemini_key:
        try:
            from google import genai  # type: ignore[import-not-found]

            gemini_model = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash"
            client = genai.Client(api_key=gemini_key)
            resp = client.models.generate_content(model=gemini_model, contents=prompt_text)
            parsed = _extract_json_object(getattr(resp, "text", "") or "")
            validated = TailoredResumeSchema.model_validate(parsed)
            return validated.model_dump(), gemini_model
        except Exception:
            pass

    return _deterministic_tailor(jd_context, sections), "deterministic"


def _overwrite_paragraph_preserving_runs(paragraph: Any, new_text: str) -> None:
    """Replace paragraph text run-by-run so original font, size, bold/italic, and color remain intact."""
    cleaned = (new_text or "").strip()
    if not cleaned:
        return
    runs = paragraph.runs
    if not runs:
        paragraph.text = cleaned
        return
    first_non_empty = next((r for r in runs if (r.text or "").strip()), runs[0])
    for r in runs:
        r.text = ""
    first_non_empty.text = cleaned


def rewrite_docx_preserving_styles(
    source_docx: Path,
    dest_docx: Path,
    sections: dict[str, Any],
    tailored: dict[str, Any],
) -> Path:
    """Apply tailored summary, experience paragraphs, and skills back into DOCX XML run-by-run."""
    doc = Document(str(source_docx))

    rewritten_summary = (tailored.get("rewritten_summary") or "").strip()
    if rewritten_summary and sections.get("summary"):
        idx = sections["summary"][0]["index"]
        if 0 <= idx < len(doc.paragraphs):
            _overwrite_paragraph_preserving_runs(doc.paragraphs[idx], rewritten_summary)

    rewritten_paras = tailored.get("rewritten_paragraphs") or {}
    if isinstance(rewritten_paras, dict):
        for raw_idx, new_text in rewritten_paras.items():
            try:
                idx = int(raw_idx)
            except (TypeError, ValueError):
                continue
            if 0 <= idx < len(doc.paragraphs) and str(new_text or "").strip():
                _overwrite_paragraph_preserving_runs(doc.paragraphs[idx], str(new_text))

    rewritten_skills = [str(s).strip() for s in (tailored.get("rewritten_skills") or []) if str(s).strip()]
    if rewritten_skills and sections.get("skills"):
        skill_items = sections["skills"]
        if len(skill_items) == 1:
            idx = skill_items[0]["index"]
            if 0 <= idx < len(doc.paragraphs):
                _overwrite_paragraph_preserving_runs(doc.paragraphs[idx], ", ".join(rewritten_skills))
        else:
            for item, new_skill_line in zip(skill_items, rewritten_skills):
                idx = item["index"]
                if 0 <= idx < len(doc.paragraphs):
                    _overwrite_paragraph_preserving_runs(doc.paragraphs[idx], new_skill_line)

    dest_docx.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(dest_docx))
    return dest_docx


def convert_docx_to_pdf(docx_path: Path, pdf_path: Path) -> tuple[Path, str]:
    """Convert DOCX to PDF using docx2pdf + Word COM lock, falling back to DOCX if unavailable."""
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        from docx2pdf import convert as docx2pdf_convert  # type: ignore[import-not-found]

        with word_com_lock(timeout_seconds=120.0):
            docx2pdf_convert(str(docx_path), str(pdf_path))
        if pdf_path.exists() and pdf_path.stat().st_size > 0:
            return pdf_path, "docx2pdf"
    except Exception:
        pass
    return docx_path, "docx-fallback"


def _fetch_job_context_for_draft(conn: sqlite3.Connection, user_id: int, draft_id: int) -> tuple[dict[str, Any], dict[str, Any]]:
    draft = conn.execute(
        "SELECT * FROM email_drafts WHERE draft_id = ? AND user_id = ?",
        (draft_id, user_id),
    ).fetchone()
    if not draft:
        raise LookupError("Email draft not found.")
    if draft["activity_type"] != "JOB" or not draft["job_activity_id"]:
        raise ValueError("Resume customization is only available for Recruitment (JOB) email drafts.")
    if draft["status"] == "SENT":
        raise ValueError("Cannot customize resume on a draft that has already been sent.")

    job_row = conn.execute(
        """SELECT j.*,
                  (SELECT ps.original_content FROM post_sources ps WHERE ps.job_id = j.id ORDER BY ps.id DESC LIMIT 1) AS post_content
           FROM user_job_activity a
           JOIN job_requirements j ON j.id = a.job_id
           WHERE a.activity_id = ? AND a.user_id = ?""",
        (draft["job_activity_id"], user_id),
    ).fetchone()
    if not job_row:
        raise LookupError("Linked job requirement not found.")

    job_dict = dict(job_row)
    jd_context = {
        "job_title": job_dict.get("job_title"),
        "company_name": job_dict.get("company_name"),
        "required_skills": job_dict.get("required_skills"),
        "experience": job_dict.get("experience"),
        "location": job_dict.get("location"),
        "employment_type": job_dict.get("employment_type"),
        "job_responsibilities": job_dict.get("job_responsibilities"),
        "eligibility_requirements": job_dict.get("eligibility_requirements"),
        "summary": job_dict.get("summary"),
        "post_excerpt": (job_dict.get("post_content") or "")[:3000],
    }
    return dict(draft), jd_context


def remove_customized_resume_from_draft(conn: sqlite3.Connection, *, user_id: int, draft_id: int) -> bool:
    """Remove any attached customized resume from an unsent draft."""
    row = conn.execute(
        "SELECT status, customized_resume_attachment_id FROM email_drafts WHERE draft_id = ? AND user_id = ?",
        (draft_id, user_id),
    ).fetchone()
    if not row:
        raise LookupError("Email draft not found.")
    if row["status"] == "SENT":
        raise ValueError("Cannot remove customized resume from a sent draft.")
    att_id = row["customized_resume_attachment_id"]
    conn.execute(
        "UPDATE email_drafts SET customized_resume_attachment_id = NULL, updated_at = CURRENT_TIMESTAMP WHERE draft_id = ? AND user_id = ?",
        (draft_id, user_id),
    )
    if att_id:
        delete_draft_attachment(conn, user_id=user_id, draft_id=draft_id, attachment_id=int(att_id))
        return True
    return False


def invalidate_unsent_customized_resumes(conn: sqlite3.Connection, user_id: int) -> int:
    """Clear customized resume attachments on all unsent drafts when the user's base resume changes."""
    rows = conn.execute(
        """SELECT draft_id, customized_resume_attachment_id
        FROM email_drafts
        WHERE user_id = ? AND status != 'SENT' AND customized_resume_attachment_id IS NOT NULL""",
        (user_id,),
    ).fetchall()
    removed = 0
    for r in rows:
        if remove_customized_resume_from_draft(conn, user_id=user_id, draft_id=int(r["draft_id"])):
            removed += 1

    # Clean up any user scratch files from previous resume versions
    if SCRATCH_DIR.exists():
        for p in SCRATCH_DIR.glob(f"*_u{user_id}_*"):
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass
    return removed


def customize_resume_for_draft(
    conn: sqlite3.Connection,
    *,
    user_id: int,
    draft_id: int,
    tailor_fn: Callable[[dict[str, Any], dict[str, Any]], tuple[dict[str, Any], str]] | None = None,
    converter_fn: Callable[[Path, Path], tuple[Path, str]] | None = None,
) -> dict[str, Any]:
    """Tailor the user's uploaded resume to the draft's JD and attach it to the draft."""
    from modules.services.resume_service import get_user_resume

    draft, jd_context = _fetch_job_context_for_draft(conn, user_id, draft_id)

    resume_row = conn.execute(
        "SELECT * FROM user_resumes WHERE user_id = ?",
        (user_id,),
    ).fetchone()
    if not resume_row:
        raise ValueError("No resume uploaded yet. Please upload your resume on the My Resume page first.")

    decoded_resume = get_user_resume(conn, user_id) or {}
    decoded_resume["storage_path"] = resume_row["storage_path"]

    SCRATCH_DIR.mkdir(parents=True, exist_ok=True)
    stamp = int(time.time())
    base_docx = SCRATCH_DIR / f"base_u{user_id}_d{draft_id}_{stamp}.docx"
    tailored_docx = SCRATCH_DIR / f"tailored_u{user_id}_d{draft_id}_{stamp}.docx"
    tailored_pdf = SCRATCH_DIR / f"tailored_u{user_id}_d{draft_id}_{stamp}.pdf"

    _, prep_method = prepare_base_docx(decoded_resume, base_docx)
    sections = extract_docx_sections(base_docx)

    run_tailor = tailor_fn or tailor_resume_with_ai
    tailored, ai_model = run_tailor(jd_context, sections)

    rewrite_docx_preserving_styles(base_docx, tailored_docx, sections, tailored)

    run_convert = converter_fn or convert_docx_to_pdf
    output_path, conv_method = run_convert(tailored_docx, tailored_pdf)

    # Remove previous customized resume attachment on this draft if re-customizing
    if draft.get("customized_resume_attachment_id"):
        remove_customized_resume_from_draft(conn, user_id=user_id, draft_id=draft_id)

    raw_name = (decoded_resume.get("full_name") or Path(decoded_resume.get("filename") or "Resume").stem).strip()
    safe_stem = re.sub(r"[^A-Za-z0-9._\-]+", "_", raw_name).strip("._") or "Candidate"
    out_ext = output_path.suffix.lower() or ".pdf"
    attach_filename = f"{safe_stem}_Customized_{stamp}{out_ext}"
    content_type = (
        "application/pdf"
        if out_ext == ".pdf"
        else "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    )

    attachment = add_draft_attachment(
        conn,
        user_id=user_id,
        draft_id=draft_id,
        filename=attach_filename,
        content_type=content_type,
        data_bytes=output_path.read_bytes(),
        attachment_kind="FILE",
    )

    conn.execute(
        "UPDATE email_drafts SET customized_resume_attachment_id = ?, updated_at = CURRENT_TIMESTAMP WHERE draft_id = ? AND user_id = ?",
        (attachment["attachment_id"], draft_id, user_id),
    )

    # Clean up temporary scratch artifacts
    for tmp in (base_docx, tailored_docx, tailored_pdf):
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass

    return {
        "attachment": attachment,
        "ai_model": ai_model,
        "prep_method": prep_method,
        "converter": conv_method,
        "view_url": f"/api/email/drafts/{draft_id}/customized-resume/view",
    }
