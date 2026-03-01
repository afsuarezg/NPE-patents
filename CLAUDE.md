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
  └── instantiates USPTOClient (cached as a Streamlit resource)
        └── queries https://api.uspto.gov/api/v1/patent/applications
        └── generates and formats reports as plain-text dicts
```

**`uspto_client.py`** — Core client. Key methods:
- `get_application(number)` — single patent lookup
- `get_applications_batch(numbers)` — multiple lookups with 1.5s delay between requests
- `generate_report(number)` — returns a structured dict with inventors, applicants, assignment history, filing dates, and status
- `print_report(report)` — formats the dict into a ~72-char-wide plain-text string
- `search(query, start, rows)` — Lucene-style free-text search

The client enforces rate limits (~45–60 req/min). The delay is configurable: `USPTOClient(api_key=..., delay=2.0)`.

**`app.py`** — Streamlit frontend. Supports single and batch mode. Renders reports and provides per-report `.txt` download buttons.

**`auth_config.yaml`** — Stores user credentials and cookie settings for `streamlit-authenticator`. Passwords must be bcrypt-hashed.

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
