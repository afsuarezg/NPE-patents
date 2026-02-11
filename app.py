"""
FastAPI backend for querying the USPTO Open Data Portal.

Run with:
    uvicorn app:app --reload
"""

import logging
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, Field

load_dotenv()  # reads .env into os.environ

import os  # noqa: E402  (must come after load_dotenv)

from uspto_client import USPTOClient, USPTOClientError  # noqa: E402

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
USPTO_API_KEY = os.getenv("USPTO_API_KEY", "")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(name)s  %(message)s",
)
logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# App lifespan – create a shared client once on startup
# ---------------------------------------------------------------------------
client: USPTOClient | None = None


@asynccontextmanager
async def lifespan(application: FastAPI):
    global client
    try:
        client = USPTOClient(api_key=USPTO_API_KEY)
        logger.info("USPTO client initialised successfully.")
    except ValueError as exc:
        logger.error("Failed to initialise USPTO client: %s", exc)
        # Allow the server to start so the /health endpoint can report the issue
        client = None
    yield


app = FastAPI(
    title="USPTO Patent Lookup API",
    description=(
        "A thin backend that proxies requests to the USPTO Open Data Portal "
        "and returns patent application metadata."
    ),
    version="0.1.0",
    lifespan=lifespan,
)


# ---------------------------------------------------------------------------
# Request / response models
# ---------------------------------------------------------------------------
class BatchRequest(BaseModel):
    """Body for the batch-lookup endpoint."""

    application_numbers: list[str] = Field(
        ...,
        min_length=1,
        max_length=50,
        examples=[["14412875", "16123456"]],
        description="List of patent application numbers to look up (max 50).",
    )


class SearchRequest(BaseModel):
    """Body for the search endpoint."""

    query: str = Field(
        ...,
        examples=["applicationMetaData.inventionTitle:Quantum"],
        description="Lucene-style query string for the USPTO search endpoint.",
    )
    start: int = Field(default=0, ge=0, description="Pagination offset.")
    rows: int = Field(default=20, ge=1, le=100, description="Number of results.")


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------
def _require_client() -> USPTOClient:
    if client is None:
        raise HTTPException(
            status_code=503,
            detail=(
                "USPTO client is not initialised. "
                "Make sure USPTO_API_KEY is set in the .env file."
            ),
        )
    return client


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------
@app.get("/health")
async def health_check():
    """Simple health / readiness probe."""
    return {
        "status": "ok" if client is not None else "degraded",
        "client_ready": client is not None,
    }


@app.get("/patent/{application_number}")
async def get_single_patent(application_number: str):
    """
    Look up a single patent application by its application number.

    **Example:** `GET /patent/14412875`
    """
    c = _require_client()
    try:
        return c.get_application(application_number)
    except USPTOClientError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail)


@app.post("/patents/batch")
async def get_patents_batch(body: BatchRequest):
    """
    Look up multiple patent applications in a single request.

    The response is a JSON object keyed by application number.
    Each value is either the full USPTO payload or an error object
    `{"error": "...", "status_code": 404}`.
    """
    c = _require_client()
    return c.get_applications_batch(body.application_numbers)


@app.post("/patents/search")
async def search_patents(body: SearchRequest):
    """
    Search patent applications using a Lucene-style query.

    **Example body:**
    ```json
    {"query": "applicationMetaData.inventionTitle:Quantum", "rows": 10}
    ```
    """
    c = _require_client()
    try:
        return c.search(query=body.query, start=body.start, rows=body.rows)
    except USPTOClientError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail)
