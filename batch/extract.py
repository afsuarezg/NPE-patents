#!/usr/bin/env python3
"""
Batch USPTO extraction runner.

Reads a CSV of patent GRANT numbers (default ``patentlist.csv``), resolves each
to a USPTO application record via :class:`USPTOClient`, and writes one JSON
report per patent plus a flat CSV summary.

The job is long (~8-12 hrs for the full ~10k list at the ODP rate limit) and is
designed to be interrupted and resumed: each patent's result is checkpointed to
its own file, so re-running skips whatever is already done. Successes and
confirmed "not found" results are skipped on rerun; transient failures
(timeouts, 5xx, network blips) are NOT marked done and are retried next run.

Usage:
    python batch/extract.py --patents 5206244,D598183,RE36769,PP11995 --output-dir batch/_test
    python batch/extract.py --limit 20
    python batch/extract.py                 # full run, resumable

Requires USPTO_API_KEY in the environment or a .env file at the repo root.
"""

from __future__ import annotations

import argparse
import csv
import functools
import logging
import os
import re
import sys
import time
from pathlib import Path

# Make the repo-root modules importable regardless of the current working dir.
REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from dotenv import load_dotenv  # noqa: E402

from uspto_client import USPTOClient, USPTOClientError  # noqa: E402

logger = logging.getLogger("batch.extract")

def _digits(s: str) -> str:
    """Return the digit sequence of a patent number, with leading zeros dropped."""
    return re.sub(r"\D", "", s or "").lstrip("0")


def digits_match(requested: str, returned: str) -> bool:
    """True if two patent numbers refer to the same numeric id (ignoring
    prefix/case/zero-padding). Used to catch the API returning a *different*
    patent than the one asked for."""
    a, b = _digits(requested), _digits(returned)
    return bool(a) and a == b

# Columns written to summary.csv, in order.
#
# The curated summary is intentionally narrow: three identity/join keys plus the
# study topics (inventors, applicants, original assignees, assignee type, CPC
# subclass, art unit) and a status. The full Complete report is still saved
# verbatim as JSON under reports/, so any dropped field (e.g. inventor/applicant
# addresses and country codes) can be re-derived later (see --rebuild-summary)
# without re-hitting the API.
SUMMARY_COLUMNS = [
    "input_patent_number",
    "patent_number",
    "application_number",
    "inventors",
    "applicants",
    "original_assignees",
    "assignee_type",
    "cpc_subclass",
    "art_unit",
    "status",
    "source",
]

# Uppercase, punctuation-free tokens that mark an assignee name as an
# organization rather than an individual. Matched against dot-stripped tokens
# so "L.L.C." -> "LLC", "S.P.A." -> "SPA", etc. all resolve.
_ORG_TOKENS = {
    "INC", "INCORPORATED", "LLC", "LLP", "LP", "LTD", "LIMITED", "CORP",
    "CORPORATION", "CO", "COMPANY", "COMPANIES", "GMBH", "AG", "SA", "SPA",
    "NV", "BV", "PLC", "KG", "OY", "AB", "AS", "SARL", "SAS", "PTY", "PTE",
    "KABUSHIKI", "KAISHA", "AKTIENGESELLSCHAFT", "SE",
    "UNIVERSITY", "UNIVERSITE", "UNIVERSITAT", "INSTITUTE", "INSTITUT",
    "FOUNDATION", "TRUST", "HOLDINGS", "HOLDING", "LABORATORIES", "LABS",
    "SYSTEMS", "TECHNOLOGIES", "TECHNOLOGY", "PHARMACEUTICALS", "PHARMA",
    "THERAPEUTICS", "BIOSCIENCES", "INDUSTRIES", "GROUP", "INTERNATIONAL",
    "ENTERPRISES", "PARTNERS", "PARTNERSHIP", "ASSOCIATION", "ASSOCIATES",
    "COUNCIL", "COLLEGE", "HOSPITAL", "CLINIC", "BANK", "AGENCY",
    "DEPARTMENT", "GOVERNMENT", "COMMISSION", "BOARD", "CORPORATIONS",
}


# ----------------------------------------------------------------------
# Input handling
# ----------------------------------------------------------------------
def read_patent_ids(csv_path: Path) -> list[str]:
    """Read the ``patent_id`` column from the input CSV.

    Handles the CRLF encoding and blank cells in patentlist.csv. Falls back to
    the second column if there is no ``patent_id`` header.
    """
    ids: list[str] = []
    with open(csv_path, newline="", encoding="utf-8-sig") as f:
        reader = csv.reader(f)
        header = next(reader, None)
        col = 1  # default: second column
        if header:
            lowered = [h.strip().lower() for h in header]
            if "patent_id" in lowered:
                col = lowered.index("patent_id")
            elif len(header) == 1:
                col = 0
        for row in reader:
            if len(row) <= col:
                continue
            val = row[col].strip()
            if val:
                ids.append(val)
    return ids


def dedupe_preserve_order(items: list[str]) -> list[str]:
    """Drop duplicates while keeping first-seen order."""
    seen: set[str] = set()
    out: list[str] = []
    for it in items:
        if it not in seen:
            seen.add(it)
            out.append(it)
    return out


# ----------------------------------------------------------------------
# Checkpoint helpers
# ----------------------------------------------------------------------
def scan_done(reports_dir: Path, include_notfound: bool) -> set[str]:
    """Return the set of patent numbers already resolved (skip on rerun)."""
    done: set[str] = set()
    if not reports_dir.exists():
        return done
    for p in reports_dir.glob("*.json"):
        done.add(p.stem)
    if include_notfound:
        for p in reports_dir.glob("*.notfound"):
            done.add(p.stem)
    return done


def is_not_found_report(report: dict) -> bool:
    """Match the client's empty-result shape: {application_number, error}."""
    return isinstance(report, dict) and "error" in report and len(report) == 2


# ----------------------------------------------------------------------
# Per-patent fetch (with D/RE/PP bare-digit fallback)
# ----------------------------------------------------------------------
def fetch_report(client: USPTOClient, generate, pn: str) -> tuple[dict | None, str]:
    """Fetch a report for ``pn`` using the number **exactly as listed**.

    Returns ``(report_or_None, resolved_form)``. ``report`` is None when the
    patent is not found (404 or empty result). ``resolved_form`` is ``"raw"``
    for a hit — reserved for future normalization variants (see NOTE).
    Raises on transient errors so the caller can log and retry on a later run.

    NOTE: We deliberately do NOT transform prefixed numbers (D/RE/PP). Stripping
    the prefix (e.g. ``D598183`` -> ``598183``) does not normalize the number —
    it asks for a *different, real* utility patent and would silently return
    wrong data. The correct stored format for prefixed patents is unknown until
    a live run is observed; design that normalization from real 404 evidence,
    then add it here as a new ``resolved_form`` value.
    """
    try:
        report = generate(pn)
        if is_not_found_report(report):
            return None, "not-found"
        return report, "raw"
    except USPTOClientError as exc:
        if exc.status_code == 404:
            return None, "not-found"
        raise  # transient / unexpected — caller logs & retries


# ----------------------------------------------------------------------
# Topic derivations (all from the ODP Complete report already fetched)
# ----------------------------------------------------------------------
def inventor_names(report: dict) -> list[str]:
    """Inventor full names, in the order returned by the API. Addresses and
    country codes are also in the cached JSON (``report["inventors"]``) if
    ever needed later — not surfaced in the summary."""
    names = [(inv.get("name") or "").strip()
             for inv in (report.get("inventors") or []) if isinstance(inv, dict)]
    return [n for n in names if n]


def applicant_names(report: dict) -> list[str]:
    """Applicant full names, in the order returned by the API."""
    names = [(a.get("name") or "").strip()
             for a in (report.get("applicants") or []) if isinstance(a, dict)]
    return [n for n in names if n]


def original_assignees(report: dict) -> list[str]:
    """Original (first) assignee name(s).

    The original owner is the assignee on the *earliest recorded* assignment.
    ``assignment_history`` is already sorted by ``recorded_date`` in
    ``USPTOClient``; we re-pick the earliest defensively (ISO ``YYYY-MM-DD``
    dates sort lexicographically). When no assignment is recorded, the applicant
    is the original assignee (``applicants`` / ``first_applicant_name``).
    """
    history = [h for h in (report.get("assignment_history") or []) if isinstance(h, dict)]
    if history:
        dated = [h for h in history if h.get("recorded_date")]
        first = min(dated, key=lambda h: h["recorded_date"]) if dated else history[0]
        names = [(a.get("name") or "").strip()
                 for a in (first.get("assignees") or []) if isinstance(a, dict)]
        names = [n for n in names if n]
        if names:
            return names
    # Fallback: applicant is the original assignee when no assignment is recorded.
    names = [(a.get("name") or "").strip()
             for a in (report.get("applicants") or []) if isinstance(a, dict)]
    names = [n for n in names if n]
    if names:
        return names
    fa = (report.get("first_applicant_name") or "").strip()
    return [fa] if fa else []


def classify_assignee_type(name: str) -> str:
    """Classify a single assignee name as ``organization`` / ``individual`` /
    ``unknown`` via a name heuristic (no authoritative field exists in ODP)."""
    if not name or not name.strip():
        return "unknown"
    # Dot-strip so "L.L.C." -> "LLC", then split on remaining separators.
    cleaned = re.sub(r"[^A-Z0-9\s]", " ", name.upper().replace(".", ""))
    tokens = set(cleaned.split())
    if tokens & _ORG_TOKENS:
        return "organization"
    # "LAST, FIRST" with no org marker is a person.
    if "," in name:
        return "individual"
    return "unknown"


def assignee_type(names: list[str]) -> str:
    """One assignee-type value for a (possibly multi-name) original-assignee set:
    the shared type, ``mixed`` if known types disagree, else ``unknown``/``""``."""
    if not names:
        return ""
    known = {classify_assignee_type(n) for n in names}
    known.discard("unknown")
    if not known:
        return "unknown"
    if len(known) == 1:
        return next(iter(known))
    return "mixed"


def cpc_subclasses(report: dict) -> list[str]:
    """Distinct CPC subclass codes (section+class+subclass = first 4 chars) from
    ``cpc_classifications`` (e.g. ``"A61K  31/4035"`` -> ``"A61K"``)."""
    out: list[str] = []
    seen: set[str] = set()
    for sym in report.get("cpc_classifications") or []:
        if not sym:
            continue
        sub = re.sub(r"\s+", "", str(sym))[:4].upper()
        if sub and sub not in seen:
            seen.add(sub)
            out.append(sub)
    return out


def art_unit(report: dict) -> str:
    """Group art unit (``groupArtUnitNumber``), e.g. ``"1621"``."""
    return str(report.get("art_unit") or "").strip()


# ----------------------------------------------------------------------
# Summary building
# ----------------------------------------------------------------------
def source_for_status(status: str) -> str:
    """Human-readable provenance for the ``source`` column, derived from status.

    ``ok`` / ``ok-mismatch`` are resolved from the USPTO ODP API; ``ok-gpat`` is
    recovered from Google Patents via BigQuery (see ``batch/from_bigquery.py``);
    anything else (``not_found``) has no source.
    """
    if status == "ok-gpat":
        return "BigQuery"
    if status in ("ok", "ok-mismatch"):
        return "USPTO"
    return ""


def summary_row(input_pn: str, resolved_form: str, report: dict, status: str) -> dict:
    """Build one slim summary row. ``resolved_form`` is accepted for call-site
    compatibility but no longer emitted as a column. Every value tolerates an
    empty ``report`` ({}) so not-found rows render as blank-topic cells.

    ``ok-gpat`` rows (see ``from_bigquery.row_to_report``) stuff assignee names
    into ``report["applicants"]`` as an internal fallback vessel for
    ``original_assignees()`` — that is not real applicant data, so the
    ``applicants`` column is left blank for that status rather than surfacing a
    mislabeled value. Google Patents has no applicant field, and for the
    pre-2006 grants BigQuery recovers, an applicant distinct from the inventor
    largely does not exist (that concept begins with the AIA, 2012-09-16).
    ``inventors`` *is* real for ``ok-gpat`` — it comes from the table's own
    ``inventor`` column — so it is emitted normally.
    """
    assignees = original_assignees(report)
    is_gpat = status == "ok-gpat"
    return {
        "input_patent_number": input_pn,
        "patent_number": report.get("patent_number", ""),
        "application_number": report.get("application_number", ""),
        "inventors": "; ".join(inventor_names(report)),
        "applicants": "" if is_gpat else "; ".join(applicant_names(report)),
        "original_assignees": "; ".join(assignees),
        "assignee_type": assignee_type(assignees),
        "cpc_subclass": ";".join(cpc_subclasses(report)),
        "art_unit": art_unit(report),
        "status": status,
        "source": source_for_status(status),
    }


def rebuild_summary(reports_dir: Path, summary_path: Path) -> int:
    """Regenerate summary.csv from all terminal results on disk (reports/*.json
    successes + reports/*.notfound misses). This is authoritative and complete
    even after a resumed run; transient errors are NOT here (see errors.csv)."""
    rows: list[dict] = []
    for jp in sorted(reports_dir.glob("*.json")):
        try:
            report = USPTOClient.load_report(str(jp))
        except Exception as exc:  # noqa: BLE001 - corrupt/partial file, skip
            logger.warning("Could not read %s for summary: %s", jp.name, exc)
            continue
        rows.append(summary_row(jp.stem, report.get("_resolved_form", ""),
                                report, report.get("_status", "ok")))
    for nf in sorted(reports_dir.glob("*.notfound")):
        rows.append(summary_row(nf.stem, "", {}, "not_found"))
    rows.sort(key=lambda r: r["input_patent_number"])
    with open(summary_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=SUMMARY_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    return len(rows)


# ----------------------------------------------------------------------
# Main
# ----------------------------------------------------------------------
def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Batch-extract USPTO data by patent grant number.")
    p.add_argument("--input", default=str(REPO_ROOT / "patentlist.csv"),
                   help="Input CSV path (reads the patent_id column). Default: patentlist.csv")
    p.add_argument("--output-dir", default=str(REPO_ROOT / "batch" / "output"),
                   help="Directory for checkpoints and summaries. Default: batch/output")
    p.add_argument("--mode", choices=["standard", "full", "complete"], default="complete",
                   help="Report depth (all cost the same 2 API calls). Default: complete")
    p.add_argument("--delay", type=float, default=1.5,
                   help="Seconds between requests. Raise to 2.0 if 429s appear. Default: 1.5")
    p.add_argument("--timeout", type=float, default=30.0,
                   help="Per-request socket timeout in seconds. Default: 30")
    p.add_argument("--limit", type=int, default=None,
                   help="Process only the first N unique patents (for testing).")
    p.add_argument("--patents", default=None,
                   help="Comma-separated patent numbers to process instead of the CSV.")
    p.add_argument("--retry-not-found", action="store_true",
                   help="Also re-attempt patents previously marked .notfound.")
    p.add_argument("--rebuild-summary", action="store_true",
                   help="Rebuild summary.csv from existing reports/*.json "
                        "(no API key, no API calls) and exit. Use after changing "
                        "the summary columns or a derivation.")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.StreamHandler(sys.stdout)],
    )

    output_dir = Path(args.output_dir)
    reports_dir = output_dir / "reports"
    summary_path = output_dir / "summary.csv"

    # --- Rebuild-only mode: re-derive summary.csv from cached JSON ----
    # No API key and no network — just reads reports/ and rewrites summary.csv.
    if args.rebuild_summary:
        if not reports_dir.exists():
            logger.error("No reports directory at %s — nothing to rebuild.", reports_dir)
            return 2
        n = rebuild_summary(reports_dir, summary_path)
        logger.info("Rebuilt %s from %d report file(s) — no API calls.", summary_path, n)
        return 0

    # --- API key (fail fast, before creating any output) -------------
    load_dotenv(REPO_ROOT / ".env")
    api_key = os.getenv("USPTO_API_KEY")
    if not api_key:
        logger.error(
            "USPTO_API_KEY not set. Create %s with USPTO_API_KEY=... "
            "(copy .env.example) or export it in your shell.", REPO_ROOT / ".env")
        return 2

    reports_dir.mkdir(parents=True, exist_ok=True)
    errors_path = output_dir / "errors.csv"
    log_path = output_dir / "run.log"
    logging.getLogger().addHandler(logging.FileHandler(log_path))

    client = USPTOClient(api_key=api_key, delay=args.delay)
    # Inject a per-request timeout without touching the client (it sets none).
    client.session.request = functools.partial(client.session.request, timeout=args.timeout)

    generate = {
        "standard": client.generate_report_by_patent_number,
        "full": client.generate_full_report_by_patent_number,
        "complete": client.generate_complete_report_by_patent_number,
    }[args.mode]

    # --- Build the work list -----------------------------------------
    if args.patents:
        patents = [c.strip() for c in args.patents.split(",") if c.strip()]
    else:
        patents = read_patent_ids(Path(args.input))
    patents = dedupe_preserve_order(patents)
    total_unique = len(patents)
    if args.limit is not None:
        patents = patents[: args.limit]

    done = scan_done(reports_dir, include_notfound=not args.retry_not_found)
    todo = [p for p in patents if p not in done]

    logger.info("Input: %d rows -> %d unique; %d already done; %d to do (mode=%s, delay=%ss)",
                total_unique, len(patents), len(patents) - len(todo), len(todo), args.mode, args.delay)

    # --- Ensure errors.csv has a header ------------------------------
    if not errors_path.exists():
        with open(errors_path, "w", newline="", encoding="utf-8") as f:
            csv.writer(f).writerow(["input_patent_number", "status_code", "detail"])

    ok = not_found = errors = 0
    start = time.monotonic()

    for i, pn in enumerate(todo, 1):
        safe = pn.replace("/", "_")  # patent numbers have no slashes, but be safe
        try:
            report, resolved_form = fetch_report(client, generate, pn)
            if report is None:
                (reports_dir / f"{safe}.notfound").touch()
                not_found += 1
                logger.info("[%d/%d] %s -> NOT FOUND", i, len(todo), pn)
            else:
                returned = str(report.get("patent_number") or "")
                # Flag (don't drop) records where the API returned a different
                # patent number than we asked for — the key safety net now that
                # we no longer transform prefixed numbers.
                status = "ok" if (not returned or digits_match(pn, returned)) else "ok-mismatch"
                report["_resolved_form"] = resolved_form
                report["_status"] = status
                USPTOClient.save_report(report, str(reports_dir / f"{safe}.json"))
                _append_summary(summary_path, summary_row(pn, resolved_form, report, status))
                ok += 1
                if status == "ok-mismatch":
                    logger.warning("[%d/%d] %s -> API returned patent_number=%r (MISMATCH — review)",
                                   i, len(todo), pn, returned)
        except USPTOClientError as exc:
            errors += 1
            _append_error(errors_path, pn, exc.status_code, exc.detail)
            logger.warning("[%d/%d] %s -> API error %s: %s (will retry next run)",
                           i, len(todo), pn, exc.status_code, exc.detail)
        except Exception as exc:  # noqa: BLE001 - timeout/network/etc.
            errors += 1
            _append_error(errors_path, pn, "EXC", str(exc))
            logger.warning("[%d/%d] %s -> %s: %s (will retry next run)",
                           i, len(todo), pn, type(exc).__name__, exc)

        time.sleep(args.delay)  # inter-patent pacing

        if i % 25 == 0:
            elapsed = time.monotonic() - start
            rate = i / elapsed if elapsed else 0
            remaining = (len(todo) - i) / rate if rate else 0
            logger.info("progress %d/%d | ok=%d not_found=%d err=%d | %.2f/s | ETA %.1f min",
                        i, len(todo), ok, not_found, errors, rate, remaining / 60)

    n_summary = rebuild_summary(reports_dir, summary_path)
    logger.info("DONE. this run: ok=%d not_found=%d errors=%d | summary.csv rows=%d | outputs in %s",
                ok, not_found, errors, n_summary, output_dir)
    if errors:
        logger.info("Re-run the same command to retry the %d transient error(s) in %s",
                    errors, errors_path)
    return 0


def _append_summary(summary_path: Path, row: dict) -> None:
    exists = summary_path.exists()
    with open(summary_path, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=SUMMARY_COLUMNS)
        if not exists:
            writer.writeheader()
        writer.writerow(row)


def _append_error(errors_path: Path, pn: str, code, detail) -> None:
    with open(errors_path, "a", newline="", encoding="utf-8") as f:
        csv.writer(f).writerow([pn, code, detail])


if __name__ == "__main__":
    raise SystemExit(main())
