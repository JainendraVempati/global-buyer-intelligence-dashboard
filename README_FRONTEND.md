# RecruitIQ — Recruitment Intelligence Workspace

A local-first dashboard for your existing Qwen + LinkedIn Playwright + Gemini + SQLite workflow.

## What is included

- Premium responsive web dashboard (HTML, CSS, JavaScript)
- FastAPI API for dashboard metrics, job requirements, recruiter contacts, candidate marketing, source posts and job detail views
- Search orchestration that calls your existing `query_engine`, `linkedin_extractor`, `ai_manager`, `filtering` and `database_manager` modules
- Your current SQLite database and existing source modules/data JSON files
- CSV export for job requirements

## Security

This package intentionally excludes `.env`, `session.json`, LinkedIn browser profiles, cookies and browser caches. This is deliberate: those files can contain credentials or authenticated sessions.

Create your own `.env` locally. Never commit it or share it. If the original ZIP was shared beyond your trusted environment, rotate the exposed API keys and Gmail app password and invalidate the LinkedIn session.

Example `.env` (fill locally; do not send it to anyone):

```env
GEMINI_API_KEY=your_key_here
GEMINI_MODEL=gemini-3.5-flash-lite
```

Ollama must be installed and running locally, with the model your query engine expects:

```powershell
ollama pull qwen2.5:7b
ollama serve
```

The LinkedIn extractor opens a visible browser. Sign in manually when prompted. Do not automate CAPTCHA or bypass LinkedIn security controls.

## Windows setup

1. Extract this project folder.
2. Open PowerShell in the project root (the folder containing `app.py`).
3. Create/activate your virtual environment if needed:

```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
```

4. Install dependencies:

```powershell
python -m pip install --upgrade pip
pip install -r requirements.txt
playwright install chromium
```

5. Create `.env` in the project root and add your Gemini key.
6. Start Ollama in another terminal and ensure `qwen2.5:7b` is available.
7. Start the dashboard:

```powershell
uvicorn app:app --host 127.0.0.1 --port 8000 --reload
```

8. Open `http://127.0.0.1:8000`.

## Search workflow

1. Open Search studio.
2. Enter a natural-language requirement.
3. Choose Recruitment or B2B lead generation (the query engine makes the authoritative classification from the text).
4. Keep LinkedIn collection enabled to run the full workflow, or disable it to test query analysis without opening LinkedIn.
5. Start discovery. The visible LinkedIn browser may require manual sign-in.
6. Monitor Activity & pipeline.
7. Review jobs, recruiters, candidate marketing and original source posts.

The API runs one search pipeline at a time. The dashboard does not send outreach emails. Outreach approval, resume customization, SMTP sending, follow-ups and IMAP reply sync are future workflow stages and must be added with explicit human review and test mode.

## Existing project compatibility notes

- The API imports your existing modules; it does not replace the Qwen/Gemini/Playwright logic.
- The search pipeline imports analyzed records into the SQLite database after analysis/filtering.
- Existing records are retained. The database manager's source-key behavior controls re-imports.
- LinkedIn browser state is not included. The extractor creates `data/linkedin_automation_profile` when it launches; authenticate manually.
- The frontend displays actual SQLite data. If a field is missing in source records, it displays “—” rather than inventing values.

## API endpoints

- `GET /api/health`
- `GET /api/dashboard`
- `GET /api/jobs`
- `GET /api/jobs/{id}`
- `GET /api/recruiters`
- `GET /api/candidates`
- `GET /api/posts`
- `GET /api/pipeline/status`
- `POST /api/search`

## Troubleshooting

- **Qwen/Ollama error:** check `ollama list`, then `ollama run qwen2.5:7b`.
- **Gemini error:** verify `GEMINI_API_KEY` and model availability in `.env`.
- **LinkedIn login:** complete login manually in the opened browser window.
- **Database not found:** verify `data/recruitment.db` exists.
- **Port in use:** start with `--port 8001` and open `http://127.0.0.1:8001`.
