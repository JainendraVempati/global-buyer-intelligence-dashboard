# LinkedIn Automation System

An AI-assisted LinkedIn automation project for searching and collecting
relevant LinkedIn posts using dynamically generated search queries. The
system uses a dedicated browser profile for authentication and
Playwright to interact with LinkedIn.

> **Important:** This project is intended for personal/research use and
> authorized workflows. Use LinkedIn in accordance with its User
> Agreement and applicable laws. Avoid high-volume activity, bypassing
> access controls, or collecting data you do not have permission to use.
> The login step is performed manually; the project reuses the
> authenticated browser session.

## Project Goals

-   Accept a user-defined recruitment, job, or lead-generation
    objective.
-   Generate relevant LinkedIn search queries dynamically instead of
    relying on fixed keywords.
-   Open LinkedIn using a persistent Playwright browser profile.
-   Search for relevant posts and collect their available content.
-   Save extracted results in a structured JSON file for later filtering
    and processing.

## How It Works

1.  **User input:** The user provides the type of posts, roles, skills,
    industry, location, or other criteria to find.
2.  **Query generation:** The query engine (where configured, using a
    local Ollama model such as Qwen) turns the request into search
    queries. Search terms should come from the user's request rather
    than being hardcoded in the scraper.
3.  **Authentication:** Playwright opens LinkedIn in a dedicated browser
    profile. The user signs in manually the first time.
4.  **Session reuse:** The browser profile retains the authenticated
    session, so the user normally does not need to sign in again unless
    LinkedIn expires the session.
5.  **Search and extraction:** The automation opens the generated
    LinkedIn searches and collects the post information exposed on the
    page.
6.  **Output:** Extracted posts are saved to `linkedin_posts.json` for
    review or downstream processing.

## Technology Stack

-   **Python** --- application logic
-   **Playwright** --- browser automation
-   **Chromium / Chrome** --- browser used by Playwright
-   **Ollama + Qwen** --- optional local LLM for dynamic query
    generation
-   **JSON** --- structured output storage

## Project Structure

The exact filenames may differ as the project evolves. A compact layout
can look like this:

``` text
linkedin-automation/
├── modules/
│   ├── linkedin_login.py       # Opens LinkedIn and supports manual login
│   ├── linkedin_search.py      # Runs dynamically supplied LinkedIn searches
│   ├── linkedin_extractor.py   # Extracts available post information
│   └── linkedin_debug.py       # Helps inspect and troubleshoot page elements
├── data/
│   └── linkedin_automation_profile/  # Persistent browser session (local only)
├── query_engine.py             # Generates search queries from user input
├── linkedin_posts.json         # Extracted post data (generated output)
├── requirements.txt
├── .env                        # Optional local configuration; do not commit
├── .gitignore
└── README.md
```

Keep the browser profile, credentials, cookies, tokens, and other
private data out of version control.

## Requirements

-   Python 3.10 or later
-   Google Chrome or a compatible Chromium browser
-   Playwright
-   Ollama and a downloaded Qwen model, if using local LLM-based query
    generation

## Installation

Clone the repository and move into the project directory:

``` bash
git clone <your-repository-url>
cd linkedin-automation
```

Create and activate a virtual environment:

``` bash
python -m venv .venv
```

Windows PowerShell:

``` powershell
.venv\Scripts\Activate.ps1
```

macOS / Linux:

``` bash
source .venv/bin/activate
```

Install dependencies:

``` bash
pip install -r requirements.txt
```

Install the Playwright browser:

``` bash
playwright install chromium
```

If the project uses Ollama for query generation, install and start
Ollama separately, then pull the model configured by your query engine.
For example:

``` bash
ollama pull qwen2.5:7b
```

## Running the Project

Run commands from the repository root. Use the scripts that exist in
your current project version.

### 1. Sign in to LinkedIn

``` bash
python modules/linkedin_login.py
```

A browser window opens. Sign in manually and complete any verification
requested by LinkedIn. Do not share your login credentials with the
script.

### 2. Run LinkedIn searches

``` bash
python modules/linkedin_search.py
```

Provide the search queries through the project's input or
query-generation flow. The search module should receive queries as input
rather than embedding fixed roles, locations, or keywords in the source
code.

### 3. Extract posts

``` bash
python modules/linkedin_extractor.py
```

The extractor collects the post fields available to the automation and
writes the results to `linkedin_posts.json`. The exact fields depend on
the current extractor implementation and the content visible on
LinkedIn.

## Output

The main generated output is:

``` text
linkedin_posts.json
```

It contains the collected LinkedIn post records. Depending on the
current implementation, records may include fields such as post text,
post URL, author information, date, and publicly visible contact
details. Check the actual JSON output to confirm which fields are
present.

Review the extracted data before using it. Do not assume every post or
contact detail is accurate.

## Configuration and Privacy

-   Keep configuration values outside source code where practical.
-   Do not commit `.env`, browser profiles, cookies, authentication
    state, or personal data.
-   Add private/generated files to `.gitignore`.
-   Do not publish collected personal information or use it for
    unsolicited or unlawful outreach.
-   Use reasonable request rates and stop automation if LinkedIn
    displays a restriction, verification challenge, or warning.
-   Do not attempt to bypass LinkedIn security controls or CAPTCHA.

Example `.gitignore` entries:

``` gitignore
.venv/
__pycache__/
.env
data/linkedin_automation_profile/
linkedin_posts.json
*.log
```

## Troubleshooting

### Browser does not launch

-   Confirm that Playwright is installed in the active virtual
    environment.
-   Run `playwright install chromium`.
-   Check whether the script expects a particular Chrome executable
    path.
-   Close any browser process that is locking the same persistent
    profile.

### LinkedIn asks you to sign in again

-   Open the dedicated automation profile and sign in manually.
-   Do not delete the profile unless you are prepared to authenticate
    again.
-   LinkedIn may expire sessions periodically.

### Search results or posts are missing

-   Check that the search query is valid and that LinkedIn displays
    results in the browser.
-   LinkedIn page structure can change, which may require updating
    Playwright selectors.
-   Some posts or fields may not be visible to the signed-in account.

### Ollama or Qwen is unavailable

-   Confirm Ollama is running.
-   Check the installed model name with `ollama list`.
-   Make sure the model name in the query-generation configuration
    matches the installed model.

## Current Status

The project has been used to open LinkedIn with a persistent browser
session and extract posts. A previous extraction run collected 12 posts
and saved them to `linkedin_posts.json`. The current feature set and
output fields should be verified against the latest source code before
publishing a release.

## Future Improvements

-   Add a simple interface for entering search criteria.
-   Validate and normalize extracted post records.
-   Add configurable filters for relevance, date, role, and location.
-   Store reviewed results in a database.
-   Add duplicate detection and structured export options.
-   Add tests for query generation, extraction, and data validation.

## Disclaimer

This is an independent learning and automation project and is not
affiliated with or endorsed by LinkedIn. The user is responsible for
ensuring that all use complies with LinkedIn's terms, privacy
requirements, and applicable laws.
