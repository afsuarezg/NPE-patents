"""
USPTO Patent Report – Streamlit Frontend.

Authenticated web interface that lets users generate patent application
reports by entering one or more application numbers.
"""

import os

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

with open(CONFIG_PATH, encoding="utf-8") as f:
    auth_config = yaml.load(f, Loader=SafeLoader)

authenticator = stauth.Authenticate(
    auth_config["credentials"],
    auth_config["cookie"]["name"],
    auth_config["cookie"]["key"],
    auth_config["cookie"]["expiry_days"],
)

authenticator.login(location="main")

if st.session_state["authentication_status"] is False:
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
@st.cache_resource
def get_client() -> USPTOClient:
    api_key = os.getenv("USPTO_API_KEY")
    if not api_key:
        st.error("USPTO_API_KEY not found in environment. Check your .env file.")
        st.stop()
    return USPTOClient(api_key=api_key)


client = get_client()

# ── Input section ─────────────────────────────────────────────────────
st.subheader("Enter Patent Numbers")

input_mode = st.radio(
    "Input mode",
    ["Single", "Multiple"],
    horizontal=True,
)

lookup_mode = st.radio(
    "Lookup by",
    ["Application number", "Patent number (granted)"],
    horizontal=True,
    help=(
        "**Application number** — the number assigned when the application was filed (e.g. 14412875). "
        "**Patent number (granted)** — the number printed on the issued patent (e.g. 12127547)."
    ),
)

by_patent_number = lookup_mode == "Patent number (granted)"

docket_number = st.text_input(
    "Case Docket Number (optional)",
    placeholder="e.g. 2:23-cv-00123",
    help="US federal court PACER docket number. If provided, the report will include a Litigation Context section showing how many years before the lawsuit the patent was last active.",
)

if input_mode == "Single":
    label = "Patent number" if by_patent_number else "Application number"
    placeholder = "e.g. 12127547" if by_patent_number else "e.g. 14412875"
    single_code = st.text_input(label, placeholder=placeholder)
    patent_codes = [single_code.strip()] if single_code.strip() else []
else:
    label = "Patent numbers (one per line)" if by_patent_number else "Application numbers (one per line)"
    placeholder = "12127547\n11234567" if by_patent_number else "14412875\n16123456\n15987654"
    multi_codes = st.text_area(label, placeholder=placeholder, height=150)
    patent_codes = [line.strip() for line in multi_codes.splitlines() if line.strip()]

# ── Generate reports ──────────────────────────────────────────────────
if st.button("Generate Report(s)", type="primary", disabled=not patent_codes):
    for code in patent_codes:
        with st.spinner(f"Fetching report for **{code}**…"):
            try:
                if by_patent_number:
                    report = client.generate_report_by_patent_number(code)
                else:
                    report = client.generate_report(code)

                if "error" in report and len(report) == 2:
                    # generate_report returns {"application_number", "error"}
                    st.error(f"**{code}** — {report['error']}")
                    continue

                if docket_number.strip():
                    report["docket_number"] = docket_number.strip()
                    report["case_year"] = USPTOClient.parse_docket_year(docket_number)

                rendered = client.print_report(report)

                st.success(f"Report for {code}")
                st.code(rendered, language="text")

                # Offer a download button for each report
                st.download_button(
                    label=f"Download report – {code}",
                    data=rendered,
                    file_name=f"patent_report_{code}.txt",
                    mime="text/plain",
                    key=f"dl_{code}",
                )

            except USPTOClientError as exc:
                st.error(
                    f"**{code}** — API error {exc.status_code}: {exc.detail}"
                )
            except Exception as exc:
                st.error(f"**{code}** — Unexpected error: {exc}")

        st.divider()
elif patent_codes:
    pass  # button not clicked yet
else:
    st.caption("Enter at least one application number above, then click **Generate Report(s)**.")
