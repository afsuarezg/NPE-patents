# USPTO Patent Report Tool – Streamlit Frontend Setup

## Overview

This guide covers the Streamlit-based web frontend for the USPTO Patent Report
Tool. The app provides:

- **Login-protected access** via `streamlit-authenticator`
- **Single or batch input** of patent application numbers
- **Formatted report display** using `USPTOClient.generate_report()`
- **Per-report download buttons** (plain-text `.txt` files)

---

## Project Files

| File | Purpose |
|---|---|
| `app.py` | Streamlit application (UI + auth logic) |
| `auth_config.yaml` | User credentials and cookie settings |
| `uspto_client.py` | Existing USPTO API client (unchanged) |
| `.env` | Stores `USPTO_API_KEY` (already present) |
| `requirements.txt` | Python dependencies |

---

## 1. Install Dependencies

Make sure your virtual environment is active, then install all requirements:

```bash
# Using uv (already set up in this project)
uv pip install -r requirements.txt

# Or with pip
pip install -r requirements.txt
```

The new dependencies added for the frontend are:

| Package | Version | Purpose |
|---|---|---|
| `streamlit` | >= 1.40.0 | Web framework / UI |
| `streamlit-authenticator` | >= 0.4.1 | Login / logout / session management |
| `bcrypt` | >= 4.0.0 | Password hashing |
| `pyyaml` | >= 6.0 | YAML config parsing |

---

## 2. Configure Authentication

### auth_config.yaml

The file `auth_config.yaml` stores user credentials and cookie settings:

```yaml
credentials:
  usernames:
    admin:
      name: "Admin User"
      password: "<bcrypt-hashed-password>"

cookie:
  name: "uspto_report_tool_cookie"
  key: "a_random_secret_key_change_this_in_production"
  expiry_days: 7
```

### Default credentials (change before deploying!)

| Field | Value |
|---|---|
| Username | `admin` |
| Password | `changeme123` |

### Adding a new user

1. Generate a bcrypt hash of the desired password:

   ```bash
   python -c "import bcrypt; print(bcrypt.hashpw(b'THE_PASSWORD', bcrypt.gensalt()).decode())"
   ```

2. Add the user entry in `auth_config.yaml` under `credentials > usernames`:

   ```yaml
   credentials:
     usernames:
       admin:
         name: "Admin User"
         password: "$2b$12$..."
       jsmith:
         name: "Jane Smith"
         password: "$2b$12$..."   # output from step 1
   ```

### Cookie security

Before deploying to production, change the `cookie > key` value to a strong
random string (e.g. generate one with `python -c "import secrets; print(secrets.token_hex(32))"`).

---

## 3. Run the Application

```bash
# Using uv
uv run streamlit run app.py

# Or directly
streamlit run app.py
```

The app will open in your browser at **http://localhost:8501**.

---

## 4. Using the App

### Login

1. Enter your **username** and **password** on the login screen.
2. If credentials are correct, you are redirected to the main tool.
3. A session cookie keeps you logged in for the configured number of days.

### Generating reports

1. Choose **Single application** or **Multiple applications** mode.
2. Enter one or more patent application numbers (e.g. `14412875`).
3. Click **Generate Report(s)**.
4. Each report is displayed in a formatted text block.
5. Use the **Download** button below each report to save it as a `.txt` file.

### Logout

Click the **Logout** button in the top-right corner.

---

## 5. Application Architecture

```
Browser
  │
  ▼
┌──────────────────────────────────────┐
│  app.py  (Streamlit)                 │
│                                      │
│  1. auth_config.yaml ──► login gate  │
│  2. User input (patent codes)        │
│  3. USPTOClient.generate_report()    │
│  4. USPTOClient.print_report()       │
│  5. Display + download               │
└──────────────┬───────────────────────┘
               │  HTTP (requests)
               ▼
       USPTO ODP API
   https://api.uspto.gov
```

### Key code flow in `app.py`

| Step | What happens |
|---|---|
| Lines 1–15 | Imports (Streamlit, authenticator, YAML, USPTO client) |
| Lines 17–21 | Page config (`st.set_page_config`) |
| Lines 23–27 | Load `.env` for the API key |
| Lines 29–44 | Load `auth_config.yaml` and create the `Authenticate` object |
| Lines 46–53 | Login gate – blocks unauthenticated users with `st.stop()` |
| Lines 57–63 | Header with title, welcome message, and logout button |
| Lines 66–72 | `@st.cache_resource` creates a singleton `USPTOClient` |
| Lines 76–94 | Input section – radio toggle for single vs. multiple mode |
| Lines 97–124 | Report generation loop with error handling and download buttons |

---

## 6. Customization

### Change the page title / icon

Edit the `st.set_page_config()` call at the top of `app.py`:

```python
st.set_page_config(
    page_title="Your Custom Title",
    page_icon="🔍",
    layout="wide",
)
```

### Add session-based rate limiting

Wrap the generation loop with a counter stored in `st.session_state`:

```python
if "report_count" not in st.session_state:
    st.session_state.report_count = 0

MAX_REPORTS = 50  # per session

if st.session_state.report_count >= MAX_REPORTS:
    st.warning("Report limit reached for this session.")
    st.stop()
```

### Deploy to Streamlit Community Cloud

1. Push the project to a GitHub repository.
2. Go to https://share.streamlit.io and link the repo.
3. Set `USPTO_API_KEY` in the app's **Secrets** settings (instead of `.env`).
4. Streamlit Cloud provides optional built-in viewer auth by email.

---

## 7. Troubleshooting

| Issue | Solution |
|---|---|
| `ModuleNotFoundError: No module named 'streamlit'` | Run `uv pip install -r requirements.txt` |
| `USPTO_API_KEY not found` | Ensure `.env` exists with a valid key |
| Login always fails | Verify the password hash in `auth_config.yaml` matches (regenerate with the bcrypt command above) |
| `AttributeError: 'str' object has no attribute 'get'` | Already fixed in `uspto_client.py` (correspondenceAddress normalization) |
| Port 8501 already in use | Kill the existing process or run with `--server.port 8502` |
