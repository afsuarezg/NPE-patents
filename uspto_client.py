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
    # Full report generation (all available API fields, single API call)
    # ------------------------------------------------------------------
    def generate_full_report(self, application_number: str) -> dict[str, Any]:
        """
        Build a comprehensive report for a patent application.

        Extends :meth:`generate_report` by extracting every field available
        in the ``GET /api/v1/patent/applications/{applicationNumberText}``
        response, including:

        * Additional ``applicationMetaData`` fields (grant date, publication
          data, application type, art unit, CPC/USPC/IPC classifications,
          entity status, AIA indicator, attorney docket number).
        * Top-level data bags that :meth:`generate_report` ignores:
          patent term adjustment, attorneys, continuity (parent/child
          applications), foreign priority claims, prosecution transactions,
          and document metadata.

        This method makes the **same single API call** as
        :meth:`generate_report`.  The returned dict is a strict superset —
        every key present in :meth:`generate_report` output is present here
        with the same value.

        Args:
            application_number: The application number without spaces or
                special characters (e.g. ``"14412875"``).

        Returns:
            A dict containing all keys from :meth:`generate_report` plus:

            - ``grant_date`` (str | None)
            - ``publication_number`` (str | None)
            - ``publication_date`` (str | None)
            - ``application_type`` (str | None)
            - ``confirmation_number`` (str | None)
            - ``attorney_docket_number`` (str | None)
            - ``art_unit`` (str | None)
            - ``cpc_classifications`` (list[str])
            - ``uspc_classifications`` (list[str])
            - ``ipc_classifications`` (list[str])
            - ``entity_status`` (str | None)
            - ``first_inventor_to_file`` (bool | None)
            - ``customer_number`` (str | None)
            - ``patent_term_adjustment`` (dict)
            - ``attorneys`` (list[dict])
            - ``continuity`` (dict with ``parent_applications`` / ``child_applications``)
            - ``foreign_priority`` (list[dict])
            - ``transactions`` (list[dict])
            - ``documents`` (list[dict])

        Raises:
            USPTOClientError: On non-200 responses from the API.
        """
        raw = self.get_application(application_number)

        wrapper_bag = raw.get("patentFileWrapperDataBag", [])
        if not wrapper_bag:
            return {"application_number": application_number, "error": "No data returned"}

        app_data = wrapper_bag[0]
        meta: dict[str, Any] = app_data.get("applicationMetaData", {})

        # -- Inventors (same logic as generate_report) -------------------
        inventors = []
        for inv in meta.get("inventorBag", []):
            inventors.append({
                "name": self._format_person_name(inv),
                "country_code": inv.get("countryCode"),
                "correspondence_addresses": self._extract_correspondence_addresses(
                    inv.get("correspondenceAddressBag", [])
                ),
            })

        # -- Applicants (same logic as generate_report) ------------------
        applicants = []
        for appl in meta.get("applicantBag", []):
            applicants.append({
                "name": appl.get("applicantNameText") or self._format_person_name(appl),
                "country_code": appl.get("countryCode"),
                "correspondence_addresses": self._extract_correspondence_addresses(
                    appl.get("correspondenceAddressBag", [])
                ),
            })

        # -- Assignment history (same logic as generate_report) ----------
        assignment_history = []
        for assignment in app_data.get("assignmentBag", []):
            assignors = [
                {"name": a.get("assignorName"), "execution_date": a.get("executionDate")}
                for a in assignment.get("assignorBag", [])
            ]
            assignees = []
            for ae in assignment.get("assigneeBag", []):
                addr = ae.get("assigneeAddress", {})
                assignees.append({
                    "name": ae.get("assigneeNameText"),
                    "address": self._format_flat_address(addr),
                })
            raw_corr = assignment.get("correspondenceAddress", [])
            if isinstance(raw_corr, dict):
                raw_corr = [raw_corr]
            elif not isinstance(raw_corr, list):
                raw_corr = []
            corr_addrs = [
                {
                    "name": c.get("correspondentNameText"),
                    "address": ", ".join(filter(None, [
                        c.get("addressLineOneText"),
                        c.get("addressLineTwoText"),
                        c.get("addressLineThreeText"),
                        c.get("addressLineFourText"),
                    ])),
                }
                for c in raw_corr
            ]
            assignment_history.append({
                "reel_frame": assignment.get("reelAndFrameNumber"),
                "received_date": assignment.get("assignmentReceivedDate"),
                "recorded_date": assignment.get("assignmentRecordedDate"),
                "mailed_date": assignment.get("assignmentMailedDate"),
                "conveyance_text": assignment.get("conveyanceText"),
                "assignors": assignors,
                "assignees": assignees,
                "correspondence_addresses": corr_addrs,
                "document_url": assignment.get("assignmentDocumentLocationURI"),
            })
        assignment_history.sort(key=lambda a: a.get("recorded_date") or "")

        patent_number = meta.get("patentNumber")

        report: dict[str, Any] = {
            # ---- Existing generate_report() fields (identical values) ----
            "application_number": application_number,
            "invention_title": meta.get("inventionTitle"),
            "filing_date": meta.get("filingDate"),
            "effective_filing_date": meta.get("effectiveFilingDate"),
            "application_status": meta.get("applicationStatusDescriptionText"),
            "patent_number": patent_number,
            "ppubs_url": (
                f"https://image-ppubs.uspto.gov/dirsearch-public/print/downloadPdf/{patent_number}"
                if patent_number else None
            ),
            "ppubs_view_url": (
                f"https://ppubs.uspto.gov/pubwebapp/external.html?q=({patent_number}).pn.&db=USPAT&type=ids"
                if patent_number else None
            ),
            "first_inventor_name": meta.get("firstInventorName"),
            "first_applicant_name": meta.get("firstApplicantName"),
            "inventors": inventors,
            "applicants": applicants,
            "assignment_history": assignment_history,
            # ---- Additional applicationMetaData fields ------------------
            "grant_date": meta.get("grantDate"),
            "publication_number": meta.get("earliestPublicationNumber"),
            "publication_date": meta.get("earliestPublicationDate"),
            "application_type": (
                meta.get("applicationTypeLabelName") or meta.get("applicationTypeCode")
            ),
            "confirmation_number": meta.get("applicationConfirmationNumber"),
            "attorney_docket_number": meta.get("docketNumber"),
            "art_unit": meta.get("groupArtUnitNumber"),
            "cpc_classifications": self._extract_classifications(
                meta.get("cpcClassificationBag", [])
            ),
            "uspc_classifications": self._extract_classifications(
                meta.get("uspcClassificationBag", [])
            ),
            "ipc_classifications": self._extract_classifications(
                meta.get("ipcClassificationBag", [])
            ),
            "entity_status": meta.get("businessEntityStatusCategory"),
            "first_inventor_to_file": meta.get("firstInventorToFileIndicator"),
            "customer_number": meta.get("customerNumber"),
            # ---- Additional top-level data bags -------------------------
            "patent_term_adjustment": self._extract_pta(
                app_data.get("patentTermAdjustmentData", {})
            ),
            "attorneys": self._extract_attorneys(
                app_data.get("attorneyBag", [])
            ),
            "continuity": self._extract_continuity(
                app_data.get("continuityBag", {})
            ),
            "foreign_priority": self._extract_foreign_priority(
                app_data.get("foreignPriorityBag", [])
            ),
            "transactions": self._extract_transactions(
                app_data.get("transactionBag", [])
            ),
            "documents": self._extract_documents(
                app_data.get("documentBag", [])
            ),
        }
        return report

    # ------------------------------------------------------------------
    # Complete report generation (every field in PatentDataResponse)
    # ------------------------------------------------------------------
    def generate_complete_report(self, application_number: str) -> dict[str, Any]:
        """
        Build the most comprehensive report for a patent application, extracting
        every field available in the ``PatentDataResponse`` returned by
        ``GET /api/v1/patent/applications/{applicationNumberText}``.

        Extends :meth:`generate_full_report` by additionally capturing:

        * Top-level ``correspondenceAddressBag`` — application-level
          correspondence addresses separate from inventors/applicants.
        * ``recordAttorney`` — full power-of-attorney record including firm
          addresses, telecommunications data, and individual attorney entries
          from both ``powerOfAttorneyBag`` and ``attorneyBag``.
        * ``parentContinuityBag`` / ``childContinuityBag`` — parsed directly
          from the top-level response bags, including status descriptions and
          patent numbers for related applications.
        * ``eventDataBag`` — chronological prosecution event log with event
          codes and descriptions.
        * ``pgpubDocumentMetaData`` and ``grantDocumentMetaData`` — raw
          document metadata for the pre-grant publication and the grant.
        * Enhanced assignment entries including ``reel_number``,
          ``frame_number``, ``image_available``, ``page_count``, and
          ``domestic_representative`` fields.

        Args:
            application_number: The application number without spaces or
                special characters (e.g. ``"14412875"``).

        Returns:
            A dict containing all keys from :meth:`generate_full_report` plus:

            - ``correspondence_addresses`` (list[dict]) — application-level
              correspondence addresses with name, address, and category.
            - ``record_attorney`` (dict) — full POA record with
              ``patron_id``, ``organization_name``, ``correspondence_addresses``,
              ``telecom``, ``power_of_attorney`` list, and ``attorneys`` list.
            - ``events`` (list[dict]) — prosecution events sorted by date,
              each with ``code``, ``description``, and ``date``.
            - ``pgpub_document_metadata`` (dict | None) — raw pre-grant
              publication document metadata from the API.
            - ``grant_document_metadata`` (dict | None) — raw grant document
              metadata from the API.

            Each entry in ``assignment_history`` gains: ``reel_number``,
            ``frame_number``, ``image_available``, ``page_count``, and
            ``domestic_representative`` keys (relative to
            :meth:`generate_full_report`).

        Raises:
            USPTOClientError: On non-200 responses from the API.
        """
        raw = self.get_application(application_number)

        wrapper_bag = raw.get("patentFileWrapperDataBag", [])
        if not wrapper_bag:
            return {"application_number": application_number, "error": "No data returned"}

        app_data = wrapper_bag[0]
        meta: dict[str, Any] = app_data.get("applicationMetaData", {})

        # -- Inventors ---------------------------------------------------
        inventors = []
        for inv in meta.get("inventorBag", []):
            inventors.append({
                "name": self._format_person_name(inv),
                "country_code": inv.get("countryCode"),
                "correspondence_addresses": self._extract_correspondence_addresses(
                    inv.get("correspondenceAddressBag", [])
                ),
            })

        # -- Applicants --------------------------------------------------
        applicants = []
        for appl in meta.get("applicantBag", []):
            applicants.append({
                "name": appl.get("applicantNameText") or self._format_person_name(appl),
                "country_code": appl.get("countryCode"),
                "correspondence_addresses": self._extract_correspondence_addresses(
                    appl.get("correspondenceAddressBag", [])
                ),
            })

        # -- Enhanced assignment history (adds domestic rep, image flag, counts)
        assignment_history = []
        for assignment in app_data.get("assignmentBag", []):
            assignors = [
                {"name": a.get("assignorName"), "execution_date": a.get("executionDate")}
                for a in assignment.get("assignorBag", [])
            ]
            assignees = []
            for ae in assignment.get("assigneeBag", []):
                addr = ae.get("assigneeAddress", {})
                assignees.append({
                    "name": ae.get("assigneeNameText"),
                    "address": self._format_flat_address(addr),
                })
            raw_corr = assignment.get("correspondenceAddress", [])
            if isinstance(raw_corr, dict):
                raw_corr = [raw_corr]
            elif not isinstance(raw_corr, list):
                raw_corr = []
            corr_addrs = [
                {
                    "name": c.get("correspondentNameText"),
                    "address": ", ".join(filter(None, [
                        c.get("addressLineOneText"),
                        c.get("addressLineTwoText"),
                        c.get("addressLineThreeText"),
                        c.get("addressLineFourText"),
                    ])),
                }
                for c in raw_corr
            ]
            dom_rep_raw = assignment.get("domesticRepresentative") or {}
            domestic_representative = None
            if dom_rep_raw and any(
                dom_rep_raw.get(k) for k in ("name", "addressLineOneText", "cityName")
            ):
                domestic_representative = {
                    "name": dom_rep_raw.get("name"),
                    "address": self._format_flat_address(dom_rep_raw),
                    "email": dom_rep_raw.get("emailAddress"),
                }
            assignment_history.append({
                "reel_frame": assignment.get("reelAndFrameNumber"),
                "reel_number": assignment.get("reelNumber"),
                "frame_number": assignment.get("frameNumber"),
                "received_date": assignment.get("assignmentReceivedDate"),
                "recorded_date": assignment.get("assignmentRecordedDate"),
                "mailed_date": assignment.get("assignmentMailedDate"),
                "conveyance_text": assignment.get("conveyanceText"),
                "page_count": assignment.get("pageTotalQuantity"),
                "image_available": assignment.get("imageAvailableStatusCode"),
                "assignors": assignors,
                "assignees": assignees,
                "correspondence_addresses": corr_addrs,
                "domestic_representative": domestic_representative,
                "document_url": assignment.get("assignmentDocumentLocationURI"),
            })
        assignment_history.sort(key=lambda a: a.get("recorded_date") or "")

        patent_number = meta.get("patentNumber")

        # -- Top-level correspondence addresses --------------------------
        top_correspondence = []
        for addr in app_data.get("correspondenceAddressBag", []):
            top_correspondence.append({
                "name": addr.get("nameLineOneText"),
                "name_two": addr.get("nameLineTwoText"),
                "address": ", ".join(filter(None, [
                    addr.get("addressLineOneText"),
                    addr.get("addressLineTwoText"),
                    addr.get("cityName"),
                    addr.get("geographicRegionName") or addr.get("geographicRegionCode"),
                    addr.get("postalCode"),
                    addr.get("countryName") or addr.get("countryCode"),
                ])),
                "category": addr.get("postalAddressCategory"),
            })

        # -- Continuity: parsed directly from parent/child bags ----------
        parent_apps = []
        for p in app_data.get("parentContinuityBag", []):
            parent_apps.append({
                "app_num": p.get("parentApplicationNumberText"),
                "patent_number": p.get("parentPatentNumber"),
                "relationship": (
                    p.get("claimParentageTypeCodeDescriptionText")
                    or p.get("claimParentageTypeCode")
                ),
                "filing_date": p.get("parentApplicationFilingDate"),
                "status": p.get("parentApplicationStatusDescriptionText"),
                "first_inventor_to_file": p.get("firstInventorToFileIndicator"),
            })
        child_apps = []
        for c in app_data.get("childContinuityBag", []):
            child_apps.append({
                "app_num": c.get("childApplicationNumberText"),
                "patent_number": c.get("childPatentNumber"),
                "relationship": (
                    c.get("claimParentageTypeCodeDescriptionText")
                    or c.get("claimParentageTypeCode")
                ),
                "filing_date": c.get("childApplicationFilingDate"),
                "status": c.get("childApplicationStatusDescriptionText"),
                "first_inventor_to_file": c.get("firstInventorToFileIndicator"),
            })

        report: dict[str, Any] = {
            # ---- Core fields (same as generate_report) ------------------
            "application_number": application_number,
            "invention_title": meta.get("inventionTitle"),
            "filing_date": meta.get("filingDate"),
            "effective_filing_date": meta.get("effectiveFilingDate"),
            "application_status": meta.get("applicationStatusDescriptionText"),
            "patent_number": patent_number,
            "ppubs_url": (
                f"https://image-ppubs.uspto.gov/dirsearch-public/print/downloadPdf/{patent_number}"
                if patent_number else None
            ),
            "ppubs_view_url": (
                f"https://ppubs.uspto.gov/pubwebapp/external.html?q=({patent_number}).pn.&db=USPAT&type=ids"
                if patent_number else None
            ),
            "first_inventor_name": meta.get("firstInventorName"),
            "first_applicant_name": meta.get("firstApplicantName"),
            "inventors": inventors,
            "applicants": applicants,
            "assignment_history": assignment_history,
            # ---- Extended metadata (same as generate_full_report) -------
            "grant_date": meta.get("grantDate"),
            "publication_number": meta.get("earliestPublicationNumber"),
            "publication_date": meta.get("earliestPublicationDate"),
            "application_type": (
                meta.get("applicationTypeLabelName") or meta.get("applicationTypeCode")
            ),
            "confirmation_number": meta.get("applicationConfirmationNumber"),
            "attorney_docket_number": meta.get("docketNumber"),
            "art_unit": meta.get("groupArtUnitNumber"),
            "cpc_classifications": self._extract_classifications(
                meta.get("cpcClassificationBag", [])
            ),
            "uspc_classifications": self._extract_classifications(
                meta.get("uspcClassificationBag", [])
            ),
            "ipc_classifications": self._extract_classifications(
                meta.get("ipcClassificationBag", [])
            ),
            "entity_status": meta.get("businessEntityStatusCategory"),
            "first_inventor_to_file": meta.get("firstInventorToFileIndicator"),
            "customer_number": meta.get("customerNumber"),
            "patent_term_adjustment": self._extract_pta(
                app_data.get("patentTermAdjustmentData", {})
            ),
            "attorneys": self._extract_attorneys(
                app_data.get("attorneyBag", [])
            ),
            "foreign_priority": self._extract_foreign_priority(
                app_data.get("foreignPriorityBag", [])
            ),
            "transactions": self._extract_transactions(
                app_data.get("transactionBag", [])
            ),
            "documents": self._extract_documents(
                app_data.get("documentBag", [])
            ),
            # ---- Complete-only fields -----------------------------------
            "continuity": {
                "parent_applications": parent_apps,
                "child_applications": child_apps,
            },
            "correspondence_addresses": top_correspondence,
            "record_attorney": self._extract_record_attorney(
                app_data.get("recordAttorney", {})
            ),
            "events": self._extract_events(
                app_data.get("eventDataBag", [])
            ),
            "pgpub_document_metadata": app_data.get("pgpubDocumentMetaData") or None,
            "grant_document_metadata": app_data.get("grantDocumentMetaData") or None,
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

    def print_full_report(self, report: dict[str, Any]) -> str:
        """
        Return a human-readable, plain-text rendering of a full report dict
        produced by :meth:`generate_full_report`.

        Builds on :meth:`print_report` and appends additional sections for
        application details (grant date, type, art unit, etc.),
        classifications, patent term adjustment, attorneys, continuity, and
        foreign priority.  Transactions and documents are intentionally
        omitted from the formatted output (too verbose) but remain available
        in the report dict.
        """
        sep = "=" * 72
        sec = "-" * 72

        # Start with the standard report, strip its closing separator so we
        # can continue adding sections.
        base = self.print_report(report)
        lines = base.split("\n")
        if lines and lines[-1] == sep:
            lines.pop()

        # -- Application Details -----------------------------------------
        detail_lines: list[str] = []
        if report.get("grant_date"):
            detail_lines.append(f"  Grant Date        : {report['grant_date']}")
        if report.get("publication_number"):
            detail_lines.append(f"  Publication No.   : {report['publication_number']}")
        if report.get("publication_date"):
            detail_lines.append(f"  Publication Date  : {report['publication_date']}")
        if report.get("application_type"):
            detail_lines.append(f"  Application Type  : {report['application_type']}")
        if report.get("art_unit"):
            detail_lines.append(f"  Art Unit          : {report['art_unit']}")
        if report.get("entity_status"):
            detail_lines.append(f"  Entity Status     : {report['entity_status']}")
        if report.get("confirmation_number"):
            detail_lines.append(f"  Confirmation No.  : {report['confirmation_number']}")
        if report.get("attorney_docket_number"):
            detail_lines.append(f"  Attorney Docket   : {report['attorney_docket_number']}")
        if report.get("customer_number"):
            detail_lines.append(f"  Customer No.      : {report['customer_number']}")
        fit = report.get("first_inventor_to_file")
        if fit is not None:
            detail_lines.append(
                f"  AIA First-to-File : {'Yes' if fit else 'No'}"
            )
        if detail_lines:
            lines.append(sec)
            lines.append("  APPLICATION DETAILS")
            lines.append(sec)
            lines.extend(detail_lines)
            lines.append("")

        # -- Patent Term Adjustment --------------------------------------
        pta = report.get("patent_term_adjustment") or {}
        if pta and pta.get("adjustment_total_quantity") is not None:
            lines.append(sec)
            lines.append("  PATENT TERM ADJUSTMENT")
            lines.append(sec)
            lines.append(f"  Total Adjustment  : {pta['adjustment_total_quantity']} days")
            if pta.get("a_delay_quantity") is not None:
                lines.append(f"  A Delay           : {pta['a_delay_quantity']} days")
            if pta.get("b_delay_quantity") is not None:
                lines.append(f"  B Delay           : {pta['b_delay_quantity']} days")
            if pta.get("c_delay_quantity") is not None:
                lines.append(f"  C Delay           : {pta['c_delay_quantity']} days")
            if pta.get("overlap_delay_quantity") is not None:
                lines.append(f"  Overlap Delay     : {pta['overlap_delay_quantity']} days")
            lines.append("")

        # -- Classifications ---------------------------------------------
        cpc = report.get("cpc_classifications") or []
        uspc = report.get("uspc_classifications") or []
        ipc = report.get("ipc_classifications") or []
        if cpc or uspc or ipc:
            lines.append(sec)
            lines.append("  CLASSIFICATIONS")
            lines.append(sec)
            if cpc:
                lines.append(f"  CPC : {', '.join(cpc)}")
            if uspc:
                lines.append(f"  USPC: {', '.join(uspc)}")
            if ipc:
                lines.append(f"  IPC : {', '.join(ipc)}")
            lines.append("")

        # -- Prosecution Attorneys ---------------------------------------
        attorneys = report.get("attorneys") or []
        if attorneys:
            lines.append(sec)
            lines.append("  PROSECUTION ATTORNEYS")
            lines.append(sec)
            for att in attorneys:
                name = att.get("name", "N/A")
                suffix_parts = []
                if att.get("registration_number"):
                    suffix_parts.append(f"Reg. No. {att['registration_number']}")
                if att.get("customer_number"):
                    suffix_parts.append(f"Customer No. {att['customer_number']}")
                suffix = f"  ({', '.join(suffix_parts)})" if suffix_parts else ""
                lines.append(f"  {name}{suffix}")
            lines.append("")

        # -- Continuity / Patent Family ----------------------------------
        continuity = report.get("continuity") or {}
        parents = continuity.get("parent_applications") or []
        children = continuity.get("child_applications") or []
        if parents or children:
            lines.append(sec)
            lines.append("  CONTINUITY / PATENT FAMILY")
            lines.append(sec)
            if parents:
                lines.append("  Parent Applications:")
                for p in parents:
                    rel = f"  [{p['relationship']}]" if p.get("relationship") else ""
                    date = f"  (filed {p['filing_date']})" if p.get("filing_date") else ""
                    lines.append(f"    {p.get('app_num', 'N/A')}{rel}{date}")
            if children:
                lines.append("  Child Applications:")
                for c in children:
                    rel = f"  [{c['relationship']}]" if c.get("relationship") else ""
                    date = f"  (filed {c['filing_date']})" if c.get("filing_date") else ""
                    lines.append(f"    {c.get('app_num', 'N/A')}{rel}{date}")
            lines.append("")

        # -- Foreign Priority --------------------------------------------
        foreign_priority = report.get("foreign_priority") or []
        if foreign_priority:
            lines.append(sec)
            lines.append("  FOREIGN PRIORITY CLAIMS")
            lines.append(sec)
            for fp in foreign_priority:
                parts = [fp.get("country") or "N/A"]
                if fp.get("app_num"):
                    parts.append(f"App. No. {fp['app_num']}")
                if fp.get("filing_date"):
                    parts.append(f"filed {fp['filing_date']}")
                lines.append(f"  {' | '.join(parts)}")
            lines.append("")

        lines.append(sep)
        return "\n".join(lines)

    def print_complete_report(self, report: dict[str, Any]) -> str:
        """
        Return a human-readable, plain-text rendering of a complete report dict
        produced by :meth:`generate_complete_report`.

        Builds on :meth:`print_full_report` and appends sections for
        application-level correspondence addresses, the record attorney / POA
        record, and the prosecution event log.  Raw document metadata
        (``pgpub_document_metadata``, ``grant_document_metadata``) is
        summarised if present.
        """
        sep = "=" * 72
        sec = "-" * 72

        base = self.print_full_report(report)
        lines = base.split("\n")
        if lines and lines[-1] == sep:
            lines.pop()

        # -- Application Correspondence Addresses ------------------------
        corr_addrs = report.get("correspondence_addresses") or []
        if corr_addrs:
            lines.append(sec)
            lines.append("  APPLICATION CORRESPONDENCE ADDRESSES")
            lines.append(sec)
            for addr in corr_addrs:
                name = addr.get("name") or ""
                name2 = addr.get("name_two") or ""
                address = addr.get("address") or ""
                category = addr.get("category") or ""
                label = f"  {name}"
                if name2:
                    label += f" / {name2}"
                lines.append(label)
                if address:
                    lines.append(f"    Address  : {address}")
                if category:
                    lines.append(f"    Category : {category}")
            lines.append("")

        # -- Record Attorney / Power of Attorney -------------------------
        rec_att = report.get("record_attorney") or {}
        if rec_att and (
            rec_att.get("patron_id")
            or rec_att.get("power_of_attorney")
            or rec_att.get("attorneys")
        ):
            lines.append(sec)
            lines.append("  RECORD ATTORNEY / POWER OF ATTORNEY")
            lines.append(sec)
            if rec_att.get("patron_id"):
                lines.append(f"  Customer No.      : {rec_att['patron_id']}")
            if rec_att.get("organization_name"):
                lines.append(f"  Organization      : {rec_att['organization_name']}")
            for ca in rec_att.get("correspondence_addresses") or []:
                if ca.get("name"):
                    lines.append(f"  Firm              : {ca['name']}")
                if ca.get("address"):
                    lines.append(f"  Firm Address      : {ca['address']}")
            for tel in rec_att.get("telecom") or []:
                num = tel.get("number", "")
                ext = f" x{tel['extension']}" if tel.get("extension") else ""
                lines.append(f"  Phone             : {num}{ext}")
            poa_list = rec_att.get("power_of_attorney") or []
            if poa_list:
                lines.append("  Power of Attorney:")
                for att in poa_list:
                    reg = f"  (Reg. {att['registration_number']})" if att.get("registration_number") else ""
                    active = f"  [{att['active']}]" if att.get("active") else ""
                    lines.append(f"    {att.get('name', 'N/A')}{reg}{active}")
                    for addr in att.get("addresses") or []:
                        if addr.get("firm"):
                            lines.append(f"      Firm    : {addr['firm']}")
                        if addr.get("address"):
                            lines.append(f"      Address : {addr['address']}")
                    for tel in att.get("telecom") or []:
                        num = tel.get("number", "")
                        ext = f" x{tel['extension']}" if tel.get("extension") else ""
                        lines.append(f"      Phone   : {num}{ext}")
            att_list = rec_att.get("attorneys") or []
            if att_list:
                lines.append("  Attorneys of Record:")
                for att in att_list:
                    reg = f"  (Reg. {att['registration_number']})" if att.get("registration_number") else ""
                    active = f"  [{att['active']}]" if att.get("active") else ""
                    lines.append(f"    {att.get('name', 'N/A')}{reg}{active}")
            lines.append("")

        # -- Prosecution Events ------------------------------------------
        events = report.get("events") or []
        if events:
            lines.append(sec)
            lines.append("  PROSECUTION EVENTS")
            lines.append(sec)
            for ev in events:
                date = ev.get("date") or "N/A"
                code = ev.get("code") or ""
                desc = ev.get("description") or ""
                code_str = f"  [{code}]" if code else ""
                lines.append(f"  {date}{code_str}  {desc}")
            lines.append("")

        # -- Pre-Grant Publication Metadata ------------------------------
        pgpub = report.get("pgpub_document_metadata") or {}
        if pgpub:
            lines.append(sec)
            lines.append("  PRE-GRANT PUBLICATION METADATA")
            lines.append(sec)
            for key, val in pgpub.items():
                if val is not None:
                    lines.append(f"  {key}: {val}")
            lines.append("")

        # -- Grant Document Metadata -------------------------------------
        grant_doc = report.get("grant_document_metadata") or {}
        if grant_doc:
            lines.append(sec)
            lines.append("  GRANT DOCUMENT METADATA")
            lines.append(sec)
            for key, val in grant_doc.items():
                if val is not None:
                    lines.append(f"  {key}: {val}")
            lines.append("")

        lines.append(sep)
        return "\n".join(lines)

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

    @staticmethod
    def _extract_classifications(bag: list) -> list[str]:
        """Extract classification code strings from a CPC/USPC/IPC bag."""
        codes: list[str] = []
        for item in bag:
            if isinstance(item, str):
                codes.append(item)
            elif isinstance(item, dict):
                code = (
                    item.get("classificationSymbolText")
                    or item.get("cpcCode")
                    or item.get("uspcCode")
                    or item.get("ipcCode")
                    or item.get("classificationCode")
                )
                if code:
                    codes.append(str(code))
        return codes

    @staticmethod
    def _extract_pta(data: dict[str, Any]) -> dict[str, Any]:
        """Extract patent term adjustment fields."""
        if not data:
            return {}
        return {
            "adjustment_total_quantity": (
                data.get("patentTermAdjustmentTotalQuantity")
                or data.get("adjustmentTotalQuantity")
            ),
            "a_delay_quantity": data.get("aDelayQuantity"),
            "b_delay_quantity": data.get("bDelayQuantity"),
            "c_delay_quantity": data.get("cDelayQuantity"),
            "overlap_delay_quantity": (
                data.get("overlappingDelayQuantity")
                or data.get("overlapDelayQuantity")
            ),
        }

    @staticmethod
    def _extract_attorneys(bag: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Extract attorney/agent records."""
        attorneys: list[dict[str, Any]] = []
        for att in bag:
            name_parts = [
                att.get("namePrefix"),
                att.get("firstName"),
                att.get("middleName"),
                att.get("lastName"),
                att.get("nameSuffix"),
            ]
            name = (
                " ".join(p for p in name_parts if p)
                or att.get("fullName")
                or att.get("registrantName")
                or "N/A"
            )
            attorneys.append({
                "name": name,
                "registration_number": (
                    att.get("registrationNumber")
                    or att.get("registrationNumberText")
                ),
                "customer_number": att.get("customerNumber"),
            })
        return attorneys

    @staticmethod
    def _extract_record_attorney(data: dict[str, Any]) -> dict[str, Any]:
        """Extract the full recordAttorney structure (POA + attorney bags)."""
        if not data:
            return {}
        cust = data.get("customerNumberCorrespondenceData", {})

        poa_addresses = [
            {
                "name": addr.get("nameLineOneText"),
                "address": ", ".join(filter(None, [
                    addr.get("addressLineOneText"),
                    addr.get("addressLineTwoText"),
                    addr.get("cityName"),
                    addr.get("geographicRegionName") or addr.get("geographicRegionCode"),
                    addr.get("postalCode"),
                    addr.get("countryName") or addr.get("countryCode"),
                ])),
            }
            for addr in cust.get("powerOfAttorneyAddressBag", [])
        ]

        telecom = [
            {
                "number": tel.get("telecommunicationNumber"),
                "extension": tel.get("extensionNumber"),
                "type": tel.get("telecomTypeCode"),
            }
            for tel in cust.get("telecommunicationAddressBag", [])
        ]

        def _build_att(att: dict[str, Any]) -> dict[str, Any]:
            name = " ".join(filter(None, [
                att.get("namePrefix"),
                att.get("firstName"),
                att.get("middleName"),
                att.get("lastName"),
                att.get("nameSuffix"),
            ])) or att.get("preferredName") or "N/A"
            addresses = [
                {
                    "firm": addr.get("nameLineOneText"),
                    "address": ", ".join(filter(None, [
                        addr.get("addressLineOneText"),
                        addr.get("addressLineTwoText"),
                        addr.get("cityName"),
                        addr.get("geographicRegionName") or addr.get("geographicRegionCode"),
                        addr.get("postalCode"),
                        addr.get("countryName") or addr.get("countryCode"),
                    ])),
                }
                for addr in att.get("attorneyAddressBag", [])
            ]
            att_telecom = [
                {
                    "number": tel.get("telecommunicationNumber"),
                    "extension": tel.get("extensionNumber"),
                    "type": tel.get("telecomTypeCode"),
                }
                for tel in att.get("telecommunicationAddressBag", [])
            ]
            return {
                "name": name,
                "registration_number": att.get("registrationNumber"),
                "active": att.get("activeIndicator"),
                "category": att.get("registeredPractitionerCategory"),
                "addresses": addresses,
                "telecom": att_telecom,
            }

        return {
            "patron_id": cust.get("patronIdentifier"),
            "organization_name": cust.get("organizationStandardName"),
            "correspondence_addresses": poa_addresses,
            "telecom": telecom,
            "power_of_attorney": [_build_att(a) for a in data.get("powerOfAttorneyBag", [])],
            "attorneys": [_build_att(a) for a in data.get("attorneyBag", [])],
        }

    @staticmethod
    def _extract_events(bag: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Extract prosecution event records, sorted chronologically by date."""
        events = [
            {
                "code": ev.get("eventCode"),
                "description": ev.get("eventDescriptionText"),
                "date": ev.get("eventDate"),
            }
            for ev in bag
        ]
        events.sort(key=lambda e: e.get("date") or "")
        return events

    @staticmethod
    def _extract_continuity(data: dict[str, Any] | list) -> dict[str, Any]:
        """Extract parent and child application continuity relationships."""
        parents: list[dict[str, Any]] = []
        children: list[dict[str, Any]] = []

        if isinstance(data, dict):
            for p in (
                data.get("parentContinuityBag")
                or data.get("parentApplicationBag")
                or []
            ):
                parents.append({
                    "app_num": (
                        p.get("applicationNumberText")
                        or p.get("parentApplicationNumberText")
                    ),
                    "relationship": (
                        p.get("continuityTypeCodeDescriptionText")
                        or p.get("relationshipCode")
                    ),
                    "filing_date": p.get("filingDate"),
                })
            for c in (
                data.get("childContinuityBag")
                or data.get("childApplicationBag")
                or []
            ):
                children.append({
                    "app_num": (
                        c.get("applicationNumberText")
                        or c.get("childApplicationNumberText")
                    ),
                    "relationship": (
                        c.get("continuityTypeCodeDescriptionText")
                        or c.get("relationshipCode")
                    ),
                    "filing_date": c.get("filingDate"),
                })
        elif isinstance(data, list):
            for item in data:
                rel = (
                    item.get("continuityTypeCodeDescriptionText")
                    or item.get("relationshipCode")
                    or ""
                )
                entry = {
                    "app_num": item.get("applicationNumberText"),
                    "relationship": rel,
                    "filing_date": item.get("filingDate"),
                }
                if item.get("parentApplicationIndicator") or "parent" in rel.lower():
                    parents.append(entry)
                else:
                    children.append(entry)

        return {"parent_applications": parents, "child_applications": children}

    @staticmethod
    def _extract_foreign_priority(bag: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Extract foreign priority claim records."""
        result: list[dict[str, Any]] = []
        for fp in bag:
            result.append({
                "country": (
                    fp.get("ipOfficeCode")
                    or fp.get("priorityCountryCode")
                    or fp.get("countryCode")
                ),
                "app_num": (
                    fp.get("applicationNumberText")
                    or fp.get("priorityApplicationNumberText")
                ),
                "filing_date": fp.get("filingDate") or fp.get("priorityDate"),
            })
        return result

    @staticmethod
    def _extract_transactions(bag: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Extract prosecution transaction/history records, sorted by date."""
        result: list[dict[str, Any]] = []
        for tx in bag:
            result.append({
                "date": tx.get("transactionDate") or tx.get("recordedDate"),
                "code": tx.get("transactionCode"),
                "description": (
                    tx.get("transactionDescriptionText")
                    or tx.get("description")
                ),
            })
        result.sort(key=lambda t: t.get("date") or "")
        return result

    @staticmethod
    def _extract_documents(bag: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Extract document metadata records."""
        result: list[dict[str, Any]] = []
        for doc in bag:
            result.append({
                "code": doc.get("documentCode"),
                "description": (
                    doc.get("documentCodeDescriptionText")
                    or doc.get("description")
                ),
                "mail_date": doc.get("mailDate") or doc.get("documentMailDate"),
                "type": (
                    doc.get("documentTypeDescriptionText")
                    or doc.get("documentType")
                ),
            })
        return result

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

    def generate_full_report_by_patent_number(self, patent_number: str) -> dict[str, Any]:
        """
        Build a full report for a *granted* patent identified by its patent number.

        Resolves the patent number to an application number via the search
        endpoint, then delegates to :meth:`generate_full_report`.

        Args:
            patent_number: The issued patent number (e.g. ``"12127547"``).

        Returns:
            Same structure as :meth:`generate_full_report`.

        Raises:
            USPTOClientError: If no matching application is found or on API errors.
        """
        results = self.search(f"applicationMetaData.patentNumber:{patent_number}", rows=1)
        bag = results.get("patentFileWrapperDataBag", [])
        if not bag:
            raise USPTOClientError(404, f"No application found for patent number {patent_number}")
        app_num = (
            bag[0].get("applicationNumberText")
            or bag[0].get("applicationMetaData", {}).get("applicationNumberText")
        )
        if not app_num:
            raise USPTOClientError(500, "Could not extract application number from search result")
        time.sleep(self.delay)
        return self.generate_full_report(app_num)

    def generate_complete_report_by_patent_number(self, patent_number: str) -> dict[str, Any]:
        """
        Build a complete report for a *granted* patent identified by its
        patent number.

        Resolves the patent number to an application number via the search
        endpoint, then delegates to :meth:`generate_complete_report`.

        Args:
            patent_number: The issued patent number (e.g. ``"12127547"``).

        Returns:
            Same structure as :meth:`generate_complete_report`.

        Raises:
            USPTOClientError: If no matching application is found or on API
                errors.
        """
        results = self.search(f"applicationMetaData.patentNumber:{patent_number}", rows=1)
        bag = results.get("patentFileWrapperDataBag", [])
        if not bag:
            raise USPTOClientError(404, f"No application found for patent number {patent_number}")
        app_num = (
            bag[0].get("applicationNumberText")
            or bag[0].get("applicationMetaData", {}).get("applicationNumberText")
        )
        if not app_num:
            raise USPTOClientError(500, "Could not extract application number from search result")
        time.sleep(self.delay)
        return self.generate_complete_report(app_num)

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

    # ------------------------------------------------------------------
    # Report persistence helpers
    # ------------------------------------------------------------------
    @staticmethod
    def save_report(report: dict[str, Any], filepath: str) -> None:
        """Save a report dict to a JSON file.

        Args:
            report:   Dict returned by :meth:`generate_report` or
                      :meth:`generate_full_report`.
            filepath: Destination path (e.g. ``"data/14412875.json"``).
        """
        import json
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2, ensure_ascii=False)

    @staticmethod
    def load_report(filepath: str) -> dict[str, Any]:
        """Load a report dict previously saved with :meth:`save_report`.

        Args:
            filepath: Path to the JSON file.

        Returns:
            The report dict.
        """
        import json
        with open(filepath, encoding="utf-8") as f:
            return json.load(f)


if __name__ == "__main__":
    load_dotenv()
    client = USPTOClient(api_key=os.getenv("USPTO_API_KEY"))

    # Generate and display a full patent application report
    report = client.generate_report("14104993")
    print(client.print_report(report))