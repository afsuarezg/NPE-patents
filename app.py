"""
USPTO Patent Report – Streamlit Frontend.

Authenticated web interface that lets users generate patent application
reports by entering one or more application numbers.
"""

import os
import sqlite3
import time
from datetime import datetime, timezone

import streamlit as st
import streamlit_authenticator as stauth
import yaml
from yaml.loader import SafeLoader
from dotenv import load_dotenv

from uspto_client import USPTOClient, USPTOClientError

# ── Page configuration ────────────────────────────────────────────────
st.set_page_config(
    page_title="USPTO Patent Report Tool",
    page_icon="📄",
    layout="wide",
)

# ── Load environment variables ────────────────────────────────────────
load_dotenv()

# ── Authentication ────────────────────────────────────────────────────
CONFIG_PATH = os.path.join(os.path.dirname(__file__), "auth_config.yaml")
DB_PATH = os.path.join(os.path.dirname(__file__), "usage_logs.db")


@st.cache_resource
def _init_db() -> None:
    """Create the events table if it doesn't exist (runs once per process)."""
    con = sqlite3.connect(DB_PATH)
    con.execute("""
        CREATE TABLE IF NOT EXISTS events (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp     TEXT    NOT NULL,
            username      TEXT,
            action        TEXT    NOT NULL,
            patent_numbers TEXT,
            report_mode   TEXT,
            docket        TEXT,
            status        TEXT,
            error_msg     TEXT,
            duration_ms   INTEGER
        )
    """)
    con.commit()
    con.close()


def log_event(
    action: str,
    patent_numbers: list | None = None,
    report_mode: str | None = None,
    docket: str | None = None,
    status: str = "success",
    error_msg: str | None = None,
    duration_ms: int | None = None,
) -> None:
    """Persist one user interaction event to the SQLite log."""
    try:
        username = st.session_state.get("username", "unknown")
        ts = datetime.now(timezone.utc).isoformat()
        pn = ",".join(patent_numbers) if patent_numbers else None
        con = sqlite3.connect(DB_PATH)
        con.execute(
            "INSERT INTO events "
            "(timestamp, username, action, patent_numbers, report_mode, docket, status, error_msg, duration_ms) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (ts, username, action, pn, report_mode, docket or None, status, error_msg, duration_ms),
        )
        con.commit()
        con.close()
    except Exception:
        pass  # Never let logging crash the app


_init_db()

if os.path.exists(CONFIG_PATH):
    with open(CONFIG_PATH, encoding="utf-8") as f:
        auth_config = yaml.load(f, Loader=SafeLoader)
else:
    # Running on Streamlit Cloud — load from secrets
    auth_config = yaml.load(st.secrets["auth_config_yaml"], Loader=SafeLoader)

authenticator = stauth.Authenticate(
    auth_config["credentials"],
    auth_config["cookie"]["name"],
    auth_config["cookie"]["key"],
    auth_config["cookie"]["expiry_days"],
)

authenticator.login(location="main")

if st.session_state["authentication_status"] is False:
    time.sleep(2)
    st.error("Incorrect username or password.")
    st.stop()

if st.session_state["authentication_status"] is None:
    st.info("Please log in to access the Patent Report Tool.")
    st.stop()

# ── Authenticated content starts here ─────────────────────────────────

# Header & logout
col_title, col_logout = st.columns([9, 1])
with col_title:
    st.title("USPTO Patent Application Report Tool")
    st.markdown(f"Welcome, **{st.session_state['name']}**.")
with col_logout:
    st.write("")  # spacing
    authenticator.logout(button_name="Logout", location="main")

st.divider()

# ── Initialize the USPTO client (cached across reruns) ────────────────
def get_client() -> USPTOClient:
    api_key = os.getenv("USPTO_API_KEY") or st.secrets.get("USPTO_API_KEY")
    if not api_key:
        st.error("USPTO_API_KEY not found in environment. Check your .env file or Streamlit secrets.")
        st.stop()
    return USPTOClient(api_key=api_key)


client = get_client()

# ── Session state ─────────────────────────────────────────────────────
if "reports" not in st.session_state:
    st.session_state["reports"] = []  # list of {"code": str, "rendered": str}

# ── Input section ─────────────────────────────────────────────────────
st.subheader("Enter Patent Numbers")

docket_number = st.text_input(
    "Case Docket Number (optional)",
    value="2:24-cv-00887",
    placeholder="e.g. 2:23-cv-00123",
    help="US federal court PACER docket number. If provided, the report will include a Litigation Context section showing how many years before the lawsuit the patent was last active.",
)

report_mode = st.radio(
    "Report detail level",
    options=["Standard", "Full", "Complete"],
    index=0,
    horizontal=True,
    help=(
        "**Standard** — inventors, applicants, assignment history, filing dates, status.  "
        "**Full** — adds classifications, continuity, attorneys, PTA, transactions, documents.  "
        "**Complete** — everything in the API: correspondence addresses, record attorney/POA, "
        "prosecution events, document metadata, and enhanced assignment details."
    ),
)

multi_codes = st.text_area(
    "Patent number(s) — one per line",
    value="10686871\n10893095\n11695823\n12113850\n12113851\n12126673\n12126674",
    placeholder="12127547\n11234567",
    height=100,
)
patent_codes = [line.strip() for line in multi_codes.splitlines() if line.strip()]

# ── Generate reports ──────────────────────────────────────────────────
if st.button("Generate Report(s)", type="primary", disabled=not patent_codes):
    st.session_state["reports"] = []
    _docket = docket_number.strip() or None
    for code in patent_codes:
        t0 = time.time()
        with st.spinner(f"Fetching report for **{code}**…"):
            try:
                if report_mode == "Complete":
                    report = client.generate_complete_report_by_patent_number(code)
                elif report_mode == "Full":
                    report = client.generate_full_report_by_patent_number(code)
                else:
                    report = client.generate_report_by_patent_number(code)

                duration = int((time.time() - t0) * 1000)

                if "error" in report and len(report) == 2:
                    st.session_state["reports"].append({"code": code, "error": report["error"]})
                    log_event("generate", [code], report_mode, _docket, "error", report["error"], duration)
                    continue

                if docket_number.strip():
                    report["docket_number"] = docket_number.strip()
                    report["case_year"] = USPTOClient.parse_docket_year(docket_number)

                if report_mode == "Complete":
                    rendered = client.print_complete_report(report)
                elif report_mode == "Full":
                    rendered = client.print_full_report(report)
                else:
                    rendered = client.print_report(report)
                st.session_state["reports"].append({
                    "code": code,
                    "rendered": rendered,
                    "report_mode": report_mode,
                    "ppubs_url": report.get("ppubs_url"),
                    "ppubs_view_url": report.get("ppubs_view_url"),
                })
                log_event("generate", [code], report_mode, _docket, "success", None, duration)

            except USPTOClientError as exc:
                duration = int((time.time() - t0) * 1000)
                err = f"API error {exc.status_code}: {exc.detail}"
                st.session_state["reports"].append({"code": code, "error": err})
                log_event("generate", [code], report_mode, _docket, "error", err, duration)
            except Exception as exc:
                duration = int((time.time() - t0) * 1000)
                err = f"Unexpected error: {exc}"
                st.session_state["reports"].append({"code": code, "error": err})
                log_event("generate", [code], report_mode, _docket, "error", err, duration)
elif not patent_codes:
    st.caption("Enter at least one application number above, then click **Generate Report(s)**.")

# ── Render persisted reports ───────────────────────────────────────────
for item in st.session_state["reports"]:
    if "error" in item:
        st.error(f"**{item['code']}** — {item['error']}")
    else:
        st.success(f"Report for {item['code']}")
        st.code(item["rendered"], language="text")
        col1, col2, col3 = st.columns(3)
        if item.get("ppubs_view_url"):
            col1.link_button("View on USPTO", item["ppubs_view_url"])
        if item.get("ppubs_url"):
            col2.link_button("Download PDF from USPTO", item["ppubs_url"])
        col3.link_button(
            "View on Google Patents",
            f"https://patents.google.com/patent/US{item['code']}",
        )
        downloaded = st.download_button(
            label=f"Download report – {item['code']}",
            data=item["rendered"],
            file_name=f"patent_report_{item['code']}.txt",
            mime="text/plain",
            key=f"dl_{item['code']}",
        )
        if downloaded:
            log_event("download", [item["code"]], item.get("report_mode"))
    st.divider()

# ── Admin: Usage log (user1 only) ─────────────────────────────────────
if st.session_state.get("username") == "user1":
    with st.sidebar.expander("Usage Log (Admin)"):
        try:
            con = sqlite3.connect(DB_PATH)
            rows = con.execute(
                "SELECT timestamp, username, action, patent_numbers, report_mode, status, duration_ms "
                "FROM events ORDER BY timestamp DESC LIMIT 200"
            ).fetchall()
            con.close()
            if rows:
                cols = ["timestamp", "username", "action", "patents", "mode", "status", "ms"]
                st.dataframe(
                    [dict(zip(cols, r)) for r in rows],
                    use_container_width=True,
                )
            else:
                st.caption("No events logged yet.")
        except Exception as exc:
            st.caption(f"Could not load log: {exc}")
