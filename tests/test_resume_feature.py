import base64
import io
import sys
from pathlib import Path

import pytest
from docx import Document
from fastapi.testclient import TestClient

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import app as recruitiq_app
from modules.auth.auth_manager import login_rate_limiter, register_rate_limiter
from modules.services import resume_service


def _build_sample_docx() -> bytes:
    doc = Document()
    doc.add_paragraph("Jordan Taylor")
    doc.add_paragraph("Email: jordan@example.com | Location: Austin, TX")
    doc.add_paragraph("Skills: Python, FastAPI, LangChain, PostgreSQL, Docker")
    doc.add_paragraph("Experience: Senior Backend Engineer at Acme Corp (2022 - Present)")
    doc.add_paragraph("Projects: RecruitIQ Job Matcher using Python and OpenRouter")
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


@pytest.fixture
def resume_env(tmp_path, monkeypatch):
    db_path = tmp_path / "resume_test.db"
    resumes_dir = tmp_path / "resumes"
    monkeypatch.setenv("RECRUITIQ_DB_PATH", str(db_path))
    monkeypatch.setenv("OPENROUTER_API_KEY", "")
    monkeypatch.setattr(recruitiq_app, "DB", db_path)
    monkeypatch.setattr(resume_service, "RESUMES_DIR", resumes_dir)
    recruitiq_app._migrated_dbs.clear()
    login_rate_limiter.reset()
    register_rate_limiter.reset()

    with TestClient(recruitiq_app.app) as c1, TestClient(recruitiq_app.app) as c2:
        for c, email, name in ((c1, "ruser1@example.com", "Resume User 1"), (c2, "ruser2@example.com", "Resume User 2")):
            c.post(
                "/api/auth/register",
                json={
                    "full_name": name,
                    "email": email,
                    "password": "ResumePassword2026!",
                    "confirm_password": "ResumePassword2026!",
                    "accepted_terms": True,
                },
            )
            c.post("/api/auth/login", json={"email": email, "password": "ResumePassword2026!"})
        yield c1, c2


def test_resume_page_and_upload_parse_isolation(resume_env, monkeypatch):
    c1, c2 = resume_env
    csrf1 = c1.cookies.get("recruitiq_csrf")

    # Standalone HTML page loads
    page = c1.get("/resume")
    assert page.status_code == 200
    assert "Upload" in page.text and "Resume" in page.text

    # Upload DOCX while OPENROUTER_API_KEY is blank -> saves & extracts text, flags NEEDS_API_KEY
    docx_b64 = base64.b64encode(_build_sample_docx()).decode("ascii")
    up = c1.post(
        "/api/resume/upload",
        headers={"X-CSRF-Token": csrf1},
        json={
            "filename": "jordan_resume.docx",
            "content_type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "data_base64": docx_b64,
        },
    )
    assert up.status_code == 200
    payload = up.json()
    assert payload["openrouter_configured"] is False
    assert payload["resume"]["parse_status"] == "NEEDS_API_KEY"
    assert "Python, FastAPI, LangChain" in payload["resume"]["raw_text"]

    # User 2 cannot see User 1's resume
    assert c2.get("/api/resume").json()["resume"] is None

    # Re-parse with mocked OpenRouter LangChain parser
    def fake_parser(raw_text: str):
        assert "Jordan Taylor" in raw_text
        return (
            {
                "full_name": "Jordan Taylor",
                "email": "jordan@example.com",
                "phone": None,
                "location": "Austin, TX",
                "summary": "Backend engineer specializing in Python and AI workflows.",
                "skills": ["Python", "FastAPI", "LangChain", "PostgreSQL", "Docker"],
                "total_experience_years": 4.0,
                "experience": [
                    {
                        "role": "Senior Backend Engineer",
                        "company": "Acme Corp",
                        "duration": "2022 - Present",
                        "location": "Austin, TX",
                        "highlights": ["Built FastAPI services"],
                    }
                ],
                "education": [],
                "projects": [
                    {
                        "name": "RecruitIQ Job Matcher",
                        "description": "Similarity scoring for jobs",
                        "technologies": ["Python", "OpenRouter"],
                        "url": "",
                    }
                ],
                "certifications": [],
                "languages": ["English"],
                "links": [],
                "preferred_roles": ["Backend Engineer"],
                "work_authorization": None,
            },
            "openrouter/free",
        )

    monkeypatch.setattr(resume_service, "parse_resume_with_openrouter", fake_parser)
    reparse = c1.post("/api/resume/reparse", headers={"X-CSRF-Token": csrf1})
    assert reparse.status_code == 200
    r = reparse.json()["resume"]
    assert r["parse_status"] == "COMPLETED"
    assert r["full_name"] == "Jordan Taylor"
    assert r["location"] == "Austin, TX"
    assert "LangChain" in r["skills"]
    assert r["projects"][0]["name"] == "RecruitIQ Job Matcher"
    assert r["experience"][0]["company"] == "Acme Corp"

    # Delete removes resume
    assert c1.delete("/api/resume", headers={"X-CSRF-Token": csrf1}).status_code == 200
    assert c1.get("/api/resume").json()["resume"] is None


def test_openrouter_free_defaults_and_parsing(monkeypatch):
    import types
    from types import SimpleNamespace

    assert resume_service.DEFAULT_OPENROUTER_MODEL == "openrouter/free"

    # Blank key fails with ResumeConfigError
    monkeypatch.setenv("OPENROUTER_API_KEY", "")
    monkeypatch.delenv("OPENROUTER_MODEL", raising=False)
    with pytest.raises(resume_service.ResumeConfigError):
        resume_service.parse_resume_with_openrouter("Jane Doe resume text")

    # Mock langchain_openrouter.ChatOpenRouter so we verify constructor args,
    # <think> stripping, prose wrapping, list content blocks, null coercion, and retries.
    init_calls = []
    responses = [
        SimpleNamespace(content="", response_metadata={}),
        SimpleNamespace(
            content=[
                {
                    "type": "text",
                    "text": (
                        "<think>Extracting fields...</think>\n"
                        "Here is the parsed resume:\n"
                        "```json\n"
                        "{\n"
                        '  "full_name": "Jane Doe",\n'
                        '  "email": "jane@example.com",\n'
                        '  "phone": null,\n'
                        '  "skills": ["Python", "SQL"],\n'
                        '  "total_experience_years": "3.5 years",\n'
                        '  "experience": [{"role": "Engineer", "company": null, "highlights": "Built APIs"}],\n'
                        '  "projects": ["not-a-dict", {"name": "Proj A", "technologies": "FastAPI"}],\n'
                        '  "education": [{"degree": "B.S.", "institution": "State U", "year": 2020}]\n'
                        "}\n"
                        "```\n"
                        "Hope this helps!"
                    ),
                }
            ],
            response_metadata={"model_name": "meta-llama/llama-3.3-70b-instruct:free"},
        ),
    ]

    class FakeChatOpenRouter:
        def __init__(self, **kwargs):
            init_calls.append(kwargs)

        def __call__(self, *args, **kwargs):
            return responses.pop(0)

    fake_mod = types.ModuleType("langchain_openrouter")
    fake_mod.ChatOpenRouter = FakeChatOpenRouter
    monkeypatch.setitem(sys.modules, "langchain_openrouter", fake_mod)
    monkeypatch.setattr(resume_service.time, "sleep", lambda _s: None)
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test-key")
    monkeypatch.setenv("OPENROUTER_MODEL", "openrouter/free")

    extracted, used_model = resume_service.parse_resume_with_openrouter("Jane Doe Python Engineer")
    assert init_calls[0]["model"] == "openrouter/free"
    assert init_calls[0]["timeout"] == resume_service.OPENROUTER_TIMEOUT_MS
    assert used_model == "meta-llama/llama-3.3-70b-instruct:free"
    assert extracted["full_name"] == "Jane Doe"
    assert extracted["total_experience_years"] == 3.5
    assert extracted["experience"][0]["company"] == ""
    assert extracted["experience"][0]["highlights"] == ["Built APIs"]
    assert len(extracted["projects"]) == 1
    assert extracted["projects"][0]["technologies"] == ["FastAPI"]
    assert extracted["education"][0]["year"] == "2020"

    # Non-retryable 401 should fail fast on attempt 1 (no sleep/retries)
    attempts = {"count": 0}
    sleeps = {"count": 0}

    class AuthFailChatOpenRouter:
        def __init__(self, **kwargs):
            pass

        def __call__(self, *args, **kwargs):
            attempts["count"] += 1
            raise RuntimeError("Error code: 401 - Invalid API key")

    fake_mod.ChatOpenRouter = AuthFailChatOpenRouter
    monkeypatch.setattr(resume_service.time, "sleep", lambda _s: sleeps.__setitem__("count", sleeps["count"] + 1))

    with pytest.raises(RuntimeError, match="authentication/access error"):
        resume_service.parse_resume_with_openrouter("Jane Doe Python Engineer")
    assert attempts["count"] == 1
    assert sleeps["count"] == 0
