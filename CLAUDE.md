# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

A Python 3.11+ application for generating patent reports from the [USPTO Open Data Portal API](https://api.uspto.gov). The UI is a Streamlit web app with login-protected access. The `USPTOClient` class in `uspto_client.py` is the core library.

## Commands

**Install dependencies:**
```bash
pip install -r requirements.txt
# or with uv
uv pip install -r requirements.txt
```

**Run the Streamlit frontend:**
```bash
streamlit run app.py
# or with uv
uv run streamlit run app.py
```

**Run the FastAPI backend (not currently used by the frontend):**
```bash
uvicorn app:app --reload
```

There are no configured test or lint commands.

## Architecture

```
app.py (Streamlit UI)
  └── loads auth_config.yaml for login (streamlit-authenticator + bcrypt)
  └── loads .env for USPTO_API_KEY
  └── writes usage events to usage_logs.db (SQLite, stdlib)
  └── instantiates USPTOClient (cached as a Streamlit resource)
        └── queries https://api.uspto.gov/api/v1/patent/applications
        └── generates and formats reports as plain-text dicts
```

**`uspto_client.py`** — Core client. Key methods:
- `get_application(number)` — single patent lookup
- `get_applications_batch(numbers)` — multiple lookups with 1.5s delay between requests
- `generate_report(number)` — returns a structured dict with inventors, applicants, assignment history, filing dates, and status
- `generate_full_report(number)` — adds classifications, continuity, attorneys, transactions, documents
- `generate_complete_report(number)` — full API data including prosecution events and enhanced assignment details
- `print_report(report)` — formats the dict into a ~72-char-wide plain-text string
- `search(query, start, rows)` — Lucene-style free-text search

The client enforces rate limits (~45–60 req/min). The delay is configurable: `USPTOClient(api_key=..., delay=2.0)`.

**`app.py`** — Streamlit frontend. Supports single and batch mode. Renders reports and provides per-report `.txt` download buttons. Logs every generate and download action to `usage_logs.db`.

**`auth_config.yaml`** — Stores user credentials and cookie settings for `streamlit-authenticator`. Passwords must be bcrypt-hashed.

**`usage_logs.db`** — SQLite database (gitignored) written by `app.py`. One row per user action. Schema:

| Column | Description |
|---|---|
| `timestamp` | ISO-8601 UTC |
| `username` | Logged-in user (`user1`–`user4`) |
| `action` | `generate` or `download` |
| `patent_numbers` | Comma-separated patent numbers |
| `report_mode` | `Standard`, `Full`, or `Complete` |
| `docket` | Case docket number if provided |
| `status` | `success` or `error` |
| `error_msg` | Error detail when `status = error` |
| `duration_ms` | Wall-clock time for the API call |

Query the log:
```bash
sqlite3 usage_logs.db "SELECT timestamp, username, action, patent_numbers, report_mode, status FROM events ORDER BY timestamp DESC LIMIT 50;"
```

The admin panel (visible in the sidebar to `user1` only) shows the same data inside the app.

## Configuration

- **`USPTO_API_KEY`** in `.env` (see `.env.example`). Obtained from https://data.uspto.gov/ (requires ID.me verification).
- **`auth_config.yaml`** — update default credentials and cookie secret key before deploying.

Generate a bcrypt hash for a new password:
```bash
python -c "import bcrypt; print(bcrypt.hashpw(b'PASSWORD', bcrypt.gensalt()).decode())"
```

Generate a secure cookie key:
```bash
python -c "import secrets; print(secrets.token_hex(32))"
```
