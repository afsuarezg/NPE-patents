"""
USPTO Open Data Portal API Client.

Provides functions to query patent application data from the
USPTO ODP API (https://api.uspto.gov).
"""

from __future__ import annotations

import re
import time
import logging
from typing import Any
import os
from dotenv import load_dotenv
import requests

logger = logging.getLogger(__name__)

BASE_URL = "https://api.uspto.gov/api/v1/patent/applications"
SEARCH_URL = f"{BASE_URL}/search"

# USPTO ODP rate limit is ~45-60 req/min depending on tier.
DEFAULT_DELAY_SECONDS = 1.5  # conservative delay between requests
MAX_RETRIES = 3
RETRY_BACKOFF_SECONDS = 10  # wait after a 429 before retrying


class USPTOClientError(Exception):
    """Custom exception for USPTO API errors."""

    def __init__(self, status_code: int, detail: str):
        self.status_code = status_code
        self.detail = detail
        super().__init__(f"USPTO API error {status_code}: {detail}")


class USPTOClient:
    """Client wrapper around the USPTO Open Data Portal API."""

    def __init__(self, api_key: str, delay: float = DEFAULT_DELAY_SECONDS):
        """
        Args:
            api_key: Your USPTO ODP API key (X-API-KEY header).
            delay:   Seconds to wait between consecutive requests
                     to respect rate limits.
        """
        if not api_key or api_key == "your_actual_api_key_here":
            raise ValueError(
                "A valid USPTO API key is required. "
                "Set it in the .env file or pass it directly."
            )
        self.api_key = api_key
        self.delay = delay
        self.session = requests.Session()
        self.session.headers.update(
            {
                "accept": "application/json",
                "X-API-KEY": self.api_key,
            }
        )

    # ------------------------------------------------------------------
    # Internal HTTP helper
    # ------------------------------------------------------------------
    def _get(self, url: str, params: dict | None = None) -> requests.Response:
        """GET with automatic retry on 429 (exponential-ish backoff)."""
        wait = RETRY_BACKOFF_SECONDS
        for attempt in range(MAX_RETRIES):
            response = self.session.get(url, params=params)
            if response.status_code != 429:
                return response
            if attempt < MAX_RETRIES - 1:
                logger.warning("429 Too Many Requests — retrying in %ss (attempt %d/%d)", wait, attempt + 1, MAX_RETRIES)
                time.sleep(wait)
                wait *= 2
        return response  # return final 429 for caller to raise

    # ------------------------------------------------------------------
    # Single application lookup
    # ------------------------------------------------------------------
    def get_application(self, application_number: str) -> dict[str, Any]:
        """
        Retrieve metadata for a single patent application.

        Args:
            application_number: The application number without spaces
                                or special characters (e.g. "14412875").

        Returns:
            Parsed JSON response from the USPTO API.

        Raises:
            USPTOClientError: On non-200 responses.
        """
        url = f"{BASE_URL}/{application_number}"
        logger.info("Fetching application %s", application_number)

        response = self._get(url)

        if response.status_code == 200:
            return response.json()

        raise USPTOClientError(
            status_code=response.status_code,
            detail=response.text,
        )

    # ------------------------------------------------------------------
    # Batch lookup (multiple application numbers)
    # ------------------------------------------------------------------
    def get_applications_batch(
        self, application_numbers: list[str]
    ) -> dict[str, Any]:
        """
        Look up multiple patent applications, respecting rate limits.

        Args:
            application_numbers: List of application numbers to look up.

        Returns:
            A dict mapping each application number to either its JSON
            payload or an error dict {"error": ..., "status_code": ...}.
        """
        results: dict[str, Any] = {}
        total = len(application_numbers)

        for idx, app_num in enumerate(application_numbers):
            try:
                results[app_num] = self.get_application(app_num)
            except USPTOClientError as exc:
                logger.warning(
                    "Error fetching %s: %s", app_num, exc.detail
                )
                results[app_num] = {
                    "error": exc.detail,
                    "status_code": exc.status_code,
                }
            except Exception as exc:
                logger.exception("Unexpected error for %s", app_num)
                results[app_num] = {
                    "error": str(exc),
                    "status_code": 500,
                }

            # Rate-limit delay (skip after the last request)
            if idx < total - 1:
                time.sleep(self.delay)

        return results

    # ------------------------------------------------------------------
    # Report generation
    # ------------------------------------------------------------------
    def generate_report(self, application_number: str) -> dict[str, Any]:
        """
        Build a structured report for a patent application.

        The report pulls data from the full ``PatentDataResponse`` returned by
        ``GET /api/v1/patent/applications/{applicationNumberText}`` and
        extracts:

        * **inventors** – full names and correspondence addresses for every
          inventor listed on the application.
        * **filing_dates** – the initial ``filingDate`` as well as the
          ``effectiveFilingDate``.
        * **applicants** – names, country codes, and correspondence addresses
          for each initial applicant.
        * **assignment_history** – a chronological trace of every recorded
          assignment (transfer), including assignors, assignees, conveyance
          language, and key dates.

        Args:
            application_number: The application number without spaces or
                special characters (e.g. ``"14412875"``).

        Returns:
            A dictionary with the following top-level keys:

            - ``application_number`` (str)
            - ``invention_title`` (str)
            - ``filing_date`` (str | None)
            - ``effective_filing_date`` (str | None)
            - ``application_status`` (str | None)
            - ``patent_number`` (str | None)
            - ``ppubs_url`` (str | None)
            - ``inventors`` (list[dict])
            - ``applicants`` (list[dict])
            - ``assignment_history`` (list[dict])

        Raises:
            USPTOClientError: On non-200 responses from the API.
        """
        raw = self.get_application(application_number)

        # The response wraps results in patentFileWrapperDataBag (list).
        wrapper_bag = raw.get("patentFileWrapperDataBag", [])
        if not wrapper_bag:
            return {"application_number": application_number, "error": "No data returned"}

        app_data = wrapper_bag[0]
        meta: dict[str, Any] = app_data.get("applicationMetaData", {})

        # -- Inventors ---------------------------------------------------
        inventors = []
        for inv in meta.get("inventorBag", []):
            inventor_entry: dict[str, Any] = {
                "name": self._format_person_name(inv),
                "country_code": inv.get("countryCode"),
                "correspondence_addresses": self._extract_correspondence_addresses(
                    inv.get("correspondenceAddressBag", [])
                ),
            }
            inventors.append(inventor_entry)

        # -- Applicants --------------------------------------------------
        applicants = []
        for appl in meta.get("applicantBag", []):
            applicant_entry: dict[str, Any] = {
                "name": appl.get("applicantNameText") or self._format_person_name(appl),
                "country_code": appl.get("countryCode"),
                "correspondence_addresses": self._extract_correspondence_addresses(
                    appl.get("correspondenceAddressBag", [])
                ),
            }
            applicants.append(applicant_entry)

        # -- Assignment / transfer history --------------------------------
        assignment_history = []
        for assignment in app_data.get("assignmentBag", []):
            assignors = [
                {
                    "name": a.get("assignorName"),
                    "execution_date": a.get("executionDate"),
                }
                for a in assignment.get("assignorBag", [])
            ]

            assignees = []
            for ae in assignment.get("assigneeBag", []):
                addr = ae.get("assigneeAddress", {})
                assignees.append(
                    {
                        "name": ae.get("assigneeNameText"),
                        "address": self._format_flat_address(addr),
                    }
                )

            raw_corr = assignment.get("correspondenceAddress", [])
            if isinstance(raw_corr, dict):
                raw_corr = [raw_corr]
            elif not isinstance(raw_corr, list):
                raw_corr = []
            corr_addrs = [
                {
                    "name": c.get("correspondentNameText"),
                    "address": ", ".join(
                        filter(
                            None,
                            [
                                c.get("addressLineOneText"),
                                c.get("addressLineTwoText"),
                                c.get("addressLineThreeText"),
                                c.get("addressLineFourText"),
                            ],
                        )
                    ),
                }
                for c in raw_corr
            ]

            assignment_history.append(
                {
                    "reel_frame": assignment.get("reelAndFrameNumber"),
                    "received_date": assignment.get("assignmentReceivedDate"),
                    "recorded_date": assignment.get("assignmentRecordedDate"),
                    "mailed_date": assignment.get("assignmentMailedDate"),
                    "conveyance_text": assignment.get("conveyanceText"),
                    "assignors": assignors,
                    "assignees": assignees,
                    "correspondence_addresses": corr_addrs,
                    "document_url": assignment.get("assignmentDocumentLocationURI"),
                }
            )

        # Sort assignments chronologically by recorded date
        assignment_history.sort(key=lambda a: a.get("recorded_date") or "")

        report: dict[str, Any] = {
            "application_number": application_number,
            "invention_title": meta.get("inventionTitle"),
            "filing_date": meta.get("filingDate"),
            "effective_filing_date": meta.get("effectiveFilingDate"),
            "application_status": meta.get("applicationStatusDescriptionText"),
            "patent_number": meta.get("patentNumber"),
            "ppubs_url": (
                f"https://image-ppubs.uspto.gov/dirsearch-public/print/downloadPdf/{meta.get('patentNumber')}"
                if meta.get("patentNumber")
                else None
            ),
            "ppubs_view_url": (
                f"https://ppubs.uspto.gov/pubwebapp/external.html?q=({meta.get('patentNumber')}).pn.&db=USPAT&type=ids"
                if meta.get("patentNumber")
                else None
            ),
            "first_inventor_name": meta.get("firstInventorName"),
            "first_applicant_name": meta.get("firstApplicantName"),
            "inventors": inventors,
            "applicants": applicants,
            "assignment_history": assignment_history,
        }
        return report

    # ------------------------------------------------------------------
    # Report pretty-printing
    # ------------------------------------------------------------------
    def print_report(self, report: dict[str, Any]) -> str:
        """
        Return a human-readable, plain-text rendering of a report dict
        produced by :meth:`generate_report`.
        """
        lines: list[str] = []
        sep = "=" * 72

        lines.append(sep)
        lines.append(f"  PATENT APPLICATION REPORT – {report.get('application_number', 'N/A')}")
        lines.append(sep)

        lines.append(f"  Title             : {report.get('invention_title', 'N/A')}")
        lines.append(f"  Filing Date       : {report.get('filing_date', 'N/A')}")
        lines.append(f"  Effective Filing  : {report.get('effective_filing_date', 'N/A')}")
        lines.append(f"  Application Status: {report.get('application_status', 'N/A')}")
        lines.append(f"  Patent Number     : {report.get('patent_number', 'N/A')}")
        if report.get("ppubs_url"):
            lines.append(f"  USPTO PDF         : {report['ppubs_url']}")
        if report.get("ppubs_view_url"):
            lines.append(f"  USPTO Viewer      : {report['ppubs_view_url']}")
        if report.get("patent_number"):
            lines.append(f"  Google Patents     : https://patents.google.com/patent/US{report['patent_number']}")
        lines.append("")

        # -- Litigation Context (optional) --------------------------------
        if report.get("docket_number"):
            sec = "-" * 72
            lines.append(sec)
            lines.append("  LITIGATION CONTEXT")
            lines.append(sec)

            docket = report["docket_number"]
            case_year = report.get("case_year")

            lines.append(f"  Case Docket        : {docket}")
            if case_year is None:
                lines.append("  Case Filing Year   : Could not parse from docket number")
            else:
                lines.append(f"  Case Filing Year   : {case_year}")

                # Determine patent's last activity date
                filing_date = report.get("filing_date")
                filing_year = int(filing_date[:4]) if filing_date and len(filing_date) >= 4 else None

                last_transfer_date = None
                last_transfer_year = None
                for asgn in report.get("assignment_history", []):
                    rd = asgn.get("recorded_date")
                    if rd and (last_transfer_date is None or rd > last_transfer_date):
                        last_transfer_date = rd
                        last_transfer_year = int(rd[:4]) if len(rd) >= 4 else None

                if last_transfer_year is not None and filing_year is not None:
                    if last_transfer_year >= filing_year:
                        activity_year = last_transfer_year
                        activity_date = last_transfer_date
                        activity_label = "last transfer"
                    else:
                        activity_year = filing_year
                        activity_date = filing_date
                        activity_label = "filing date"
                elif last_transfer_year is not None:
                    activity_year = last_transfer_year
                    activity_date = last_transfer_date
                    activity_label = "last transfer"
                elif filing_year is not None:
                    activity_year = filing_year
                    activity_date = filing_date
                    activity_label = "filing date"
                else:
                    activity_year = None

                if activity_year is not None:
                    lines.append(f"  Patent Last Activity: {activity_date} ({activity_label})")
                    diff = case_year - activity_year
                    if diff > 0:
                        years_label = f"{diff} year{'s' if diff != 1 else ''}"
                        lines.append(f"  Years Before Lawsuit: {years_label}")
                    elif diff == 0:
                        lines.append("  Years Before Lawsuit: same year")
                    else:
                        years_label = f"{abs(diff)} year{'s' if abs(diff) != 1 else ''} after case filing"
                        lines.append(f"  Years Before Lawsuit: {years_label}")

            lines.append("")

        # -- Inventors ---------------------------------------------------
        lines.append("-" * 72)
        lines.append("  INVENTORS")
        lines.append("-" * 72)
        for idx, inv in enumerate(report.get("inventors", []), start=1):
            name = inv.get('name', 'N/A')
            country = inv.get('country_code')
            suffix = f"  (Country: {country})" if country else ""
            lines.append(f"  [{idx}] {name}{suffix}")
            seen_addrs: set[str] = set()
            for addr in inv.get("correspondence_addresses", []):
                # Strip trailing category labels (e.g. "residence", "postal")
                # so addresses that differ only by category are not duplicated.
                core = addr.rsplit(", ", 1)
                key = core[0] if len(core) > 1 and core[1].strip().lower() in ("residence", "postal") else addr
                if key not in seen_addrs:
                    seen_addrs.add(key)
                    lines.append(f"      Address: {key}")
        lines.append("")

        # -- Applicants --------------------------------------------------
        lines.append("-" * 72)
        lines.append("  APPLICANTS")
        lines.append("-" * 72)
        if report.get("applicants"):
            for idx, appl in enumerate(report["applicants"], start=1):
                name = appl.get('name', 'N/A')
                country = appl.get('country_code')
                suffix = f"  (Country: {country})" if country else ""
                lines.append(f"  [{idx}] {name}{suffix}")
                for addr in appl.get("correspondence_addresses", []):
                    lines.append(f"      Address: {addr}")
        else:
            lines.append("  No information available from the API. In this case, the applicant is the inventor.")
        lines.append("")

        # -- Assignment History -------------------------------------------
        lines.append("-" * 72)
        lines.append("  ASSIGNMENT / TRANSFER HISTORY")
        lines.append("-" * 72)
        if report.get("assignment_history"):
            for idx, asgn in enumerate(report["assignment_history"], start=1):
                lines.append(f"  Transfer #{idx}")
                # lines.append(f"    Reel/Frame     : {asgn.get('reel_frame', 'N/A')}")
                lines.append(f"    Received       : {asgn.get('received_date', 'N/A')}")
                # lines.append(f"    Recorded       : {asgn.get('recorded_date', 'N/A')}")
                # lines.append(f"    Mailed         : {asgn.get('mailed_date', 'N/A')}")
                # lines.append(f"    Conveyance     : {asgn.get('conveyance_text', 'N/A')}")
                for aor in asgn.get("assignors", []):
                    lines.append(f"    Assignor       : {aor.get('name', 'N/A')}  (Executed: {aor.get('execution_date', 'N/A')})")
                for aee in asgn.get("assignees", []):
                    lines.append(f"    Assignee       : {aee.get('name', 'N/A')}")
                    if aee.get("address"):
                        lines.append(f"      Address      : {aee['address']}")
                for c in asgn.get("correspondence_addresses", []):
                    lines.append(f"    Correspondence : {c.get('name', 'N/A')}, {c.get('address', '')}")
                if asgn.get("document_url"):
                    lines.append(f"    Document URL   : {asgn['document_url']}")
                lines.append("")
        else:
            lines.append("  No information available from the API. In this case, the assignee is the applicant.")
            lines.append("")

        lines.append(sep)
        text = "\n".join(lines)
        return text

    # ------------------------------------------------------------------
    # Static helpers
    # ------------------------------------------------------------------
    @staticmethod
    def parse_docket_year(docket_number: str) -> int | None:
        """Extract filing year from a US federal court docket number.

        Handles formats like '2:23-cv-00123', '1:2023-cv-456', '23-cv-1234'.
        Returns None if year cannot be determined.
        """
        m = re.search(r'(?:^|\d+:)((?:20|19)\d{2}|\d{2})-', docket_number.strip())
        if m:
            year = int(m.group(1))
            return year + 2000 if year < 100 else year
        return None

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _format_person_name(person: dict[str, Any]) -> str:
        """Build ``'First Middle Last'`` from name-part fields."""
        parts = [
            person.get("namePrefix"),
            person.get("firstName"),
            person.get("middleName"),
            person.get("lastName"),
            person.get("nameSuffix"),
        ]
        full = " ".join(p for p in parts if p)
        return full or person.get("inventorNameText") or person.get("applicantNameText") or "N/A"

    @staticmethod
    def _extract_correspondence_addresses(
        address_bag: list[dict[str, Any]],
    ) -> list[str]:
        """Return a list of one-line formatted correspondence addresses."""
        results: list[str] = []
        for addr in address_bag:
            parts = [
                addr.get("cityName"),
                addr.get("geographicRegionName") or addr.get("geographicRegionCode"),
                addr.get("countryName") or addr.get("countryCode"),
                addr.get("postalAddressCategory"),
            ]
            results.append(", ".join(p for p in parts if p))
        return results[:1]

    @staticmethod
    def _format_flat_address(addr: dict[str, Any]) -> str:
        """Format a flat address object into a single line."""
        if not addr:
            return ""
        parts = [
            addr.get("addressLineOneText"),
            addr.get("addressLineTwoText"),
            addr.get("cityName"),
            addr.get("geographicRegionName") or addr.get("geographicRegionCode"),
            addr.get("countryName"),
            addr.get("postalCode"),
        ]
        return ", ".join(p for p in parts if p)

    # ------------------------------------------------------------------
    # Patent-number (granted) → application lookup
    # ------------------------------------------------------------------
    def get_application_by_patent_number(self, patent_number: str) -> dict[str, Any]:
        """
        Retrieve the application record for a *granted* patent by its patent number.

        Uses the search endpoint with ``applicationMetaData.patentNumber:{patent_number}``
        to resolve the patent number to an application number, then delegates to
        :meth:`get_application`.

        Args:
            patent_number: The issued patent number (e.g. ``"12127547"``).

        Returns:
            Parsed JSON response from the USPTO API for the resolved application.

        Raises:
            USPTOClientError: If no matching application is found or on API errors.
        """
        results = self.search(f"applicationMetaData.patentNumber:{patent_number}", rows=1)
        bag = results.get("patentFileWrapperDataBag", [])
        if not bag:
            raise USPTOClientError(404, f"No application found for patent number {patent_number}")
        app_num = bag[0].get("applicationNumberText") or bag[0].get("applicationMetaData", {}).get("applicationNumberText")
        if not app_num:
            raise USPTOClientError(500, "Could not extract application number from search result")
        return self.get_application(app_num)

    def generate_report_by_patent_number(self, patent_number: str) -> dict[str, Any]:
        """
        Build a structured report for a *granted* patent identified by its patent number.

        Resolves the patent number to an application number via the search endpoint,
        then delegates to :meth:`generate_report`.

        Args:
            patent_number: The issued patent number (e.g. ``"12127547"``).

        Returns:
            Same structure as :meth:`generate_report`.

        Raises:
            USPTOClientError: If no matching application is found or on API errors.
        """
        results = self.search(f"applicationMetaData.patentNumber:{patent_number}", rows=1)
        bag = results.get("patentFileWrapperDataBag", [])
        if not bag:
            raise USPTOClientError(404, f"No application found for patent number {patent_number}")
        app_num = bag[0].get("applicationNumberText") or bag[0].get("applicationMetaData", {}).get("applicationNumberText")
        if not app_num:
            raise USPTOClientError(500, "Could not extract application number from search result")
        time.sleep(self.delay)
        return self.generate_report(app_num)

    # ------------------------------------------------------------------
    # Free-text / advanced search
    # ------------------------------------------------------------------
    def search(self, query: str, start: int = 0, rows: int = 20) -> dict[str, Any]:
        """
        Search patent applications using the USPTO search endpoint.

        Args:
            query: A Lucene-style query string, e.g.
                   "applicationMetaData.inventionTitle:Quantum"
            start: Pagination offset.
            rows:  Number of results to return.

        Returns:
            Parsed JSON search results.

        Raises:
            USPTOClientError: On non-200 responses.
        """
        params = {"q": query, "start": start, "rows": rows}
        logger.info("Searching patents: %s", query)

        response = self._get(SEARCH_URL, params=params)

        if response.status_code == 200:
            return response.json()

        raise USPTOClientError(
            status_code=response.status_code,
            detail=response.text,
        )

if __name__ == "__main__":
    load_dotenv()
    client = USPTOClient(api_key=os.getenv("USPTO_API_KEY"))

    # Generate and display a full patent application report
    report = client.generate_report("14104993")
    print(client.print_report(report))