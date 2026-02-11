"""
USPTO Open Data Portal API Client.

Provides functions to query patent application data from the
USPTO ODP API (https://api.uspto.gov).
"""

import time
import logging
from typing import Any

import requests

logger = logging.getLogger(__name__)

BASE_URL = "https://api.uspto.gov/api/v1/patent/applications"
SEARCH_URL = f"{BASE_URL}/search"

# USPTO ODP rate limit is ~45-60 req/min depending on tier.
DEFAULT_DELAY_SECONDS = 1.5  # conservative delay between requests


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

        response = self.session.get(url)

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

        response = self.session.get(SEARCH_URL, params=params)

        if response.status_code == 200:
            return response.json()

        raise USPTOClientError(
            status_code=response.status_code,
            detail=response.text,
        )
