"""
Paths and summary loading for the excel-enriching pipeline.

This pipeline keeps **all of its extracted data inside excel-enriching/output/**
so that running a list here never writes into batch/output/. Code is shared
freely with batch/ (see run_enrichment.py); data is not.

Replaces the old _summary_path.py, whose job was picking between two git
checkouts' copies of batch/output/summary.csv. That ambiguity is gone — the
summary this pipeline reads is its own, at a fixed path. The check that matters
now is the one the old module never did: that every patent asked for actually
has a row (see :func:`load_summary`).
"""

from __future__ import annotations

import csv
from pathlib import Path

EXCEL_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = EXCEL_DIR.parent

# Everything this pipeline extracts lives under here — mirroring the layout of
# batch/output/ so extract.py and from_bigquery.py work against it unmodified.
OUTPUT_DIR = EXCEL_DIR / "output"
REPORTS_DIR = OUTPUT_DIR / "reports"
SUMMARY = OUTPUT_DIR / "summary.csv"
NOT_FOUND = OUTPUT_DIR / "not_found.csv"

# The batch pipeline's cache. Read-only from here: used to seed already-fetched
# patents so a rerun costs no API calls. Never written to.
BATCH_REPORTS = REPO_ROOT / "batch" / "output" / "reports"
BATCH_SUMMARY = REPO_ROOT / "batch" / "output" / "summary.csv"


def find_input(*candidates: Path) -> Path:
    """First candidate path that exists.

    Input files have moved around as the repo was reorganized (patentlist.csv
    to batch/, the asserters exports into excel-enriching/), so callers pass
    every plausible location rather than betting on one.
    """
    for p in candidates:
        if p.exists():
            return p
    raise SystemExit(
        "ERROR: input file not found. Looked in:\n  "
        + "\n  ".join(str(p) for p in candidates))


def load_summary(path: Path = SUMMARY,
                 required: list[str] | None = None) -> dict[str, dict]:
    """Load a summary.csv keyed on ``input_patent_number``.

    When ``required`` is given, every one of those patent numbers must have a
    row or this raises. That guard is the point: the previous version of this
    pipeline silently emitted blank inventor/applicant/assignee cells for any
    patent missing from the summary, while still reporting healthy counts. A
    gap here means the fetch stage did not finish — fail loudly instead.
    """
    if not path.exists():
        raise SystemExit(
            f"ERROR: {path} does not exist.\n"
            "Run the fetch stage first:\n"
            "  python excel-enriching/scripts/run_enrichment.py "
            "--patents-file <your-list>")

    rows: dict[str, dict] = {}
    with open(path, newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            rows[row["input_patent_number"]] = row

    if required is not None:
        missing = [pn for pn in required if pn not in rows]
        if missing:
            shown = ", ".join(missing[:10])
            more = f" (+{len(missing) - 10} more)" if len(missing) > 10 else ""
            raise SystemExit(
                f"ERROR: {len(missing)} of {len(required)} patent(s) have no row "
                f"in {path.name}:\n  {shown}{more}\n"
                "The fetch stage did not complete for these. Re-run "
                "run_enrichment.py to finish it.")
    return rows
