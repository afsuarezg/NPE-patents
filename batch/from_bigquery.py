#!/usr/bin/env python3
"""
Recover ``not_found`` patents from Google Patents Public Data (BigQuery).

The patents in ``batch/output/not_found.csv`` are absent from the USPTO ODP
application API that :mod:`batch.extract` uses — they are overwhelmingly pre-2006
grants that predate ODP's coverage horizon. The Google Patents Public Data table
``patents-public-data.patents.publications`` *does* cover that era (all patent
types, back decades) and carries the four study topics: original assignee, CPC
subclass (retroactively applied to pre-2013 patents), USPTO group art unit, and
grant/filing dates.

This runs in two steps so it needs **no Google credentials and no new
dependency** — just the BigQuery *sandbox* (a Google login, no billing):

    # 1. Generate the SQL from not_found.csv
    python batch/from_bigquery.py emit-sql
    python batch/from_bigquery.py emit-sql --sample 20      # small validation run first

    #    -> run batch/output/gpat_query.sql in the BigQuery sandbox console
    #       (https://console.cloud.google.com/bigquery) and "Download > CSV"

    # 2. Ingest the exported results
    python batch/from_bigquery.py ingest --results ~/Downloads/results.csv
    python batch/from_bigquery.py ingest --results results.csv --merge   # fold into summary.csv

``ingest`` writes ``batch/output/recovered_from_gpat.csv`` (the same schema as
``summary.csv``) and, with ``--merge``, folds the recovered rows into the
tracked ``summary.csv`` (recovered rows get ``status = ok-gpat`` so their
Google-Patents provenance stays visible). Recovered columns: ``inventors``,
``original_assignees``, CPC, art unit, and dates. **``applicants`` is always
blank** for ``ok-gpat`` — Google Patents has no applicant field, and for the
pre-2006 grants this recovers, an applicant distinct from the inventor mostly
does not exist (the concept begins with the AIA, 2012-09-16).

NOTE: the 2,413 ``ok-gpat`` rows already in ``batch/output/`` predate the
inventor column and will NOT gain inventors from ``--rebuild-summary`` — their
cached ``reports/*.json`` were written from an export that never had it. Re-run
the query and re-ingest if those inventors are wanted.

All the topic derivations, the summary-row shape, and the summary rebuild are
imported from :mod:`batch.extract` verbatim — this module only shapes each
BigQuery row into the small dict those functions expect.
"""

from __future__ import annotations

import argparse
import csv
import logging
import re
import sys
from pathlib import Path

# This file lives in batch/ next to extract.py. Put both batch/ and the repo
# root on the path so we can import the sibling module and uspto_client.
BATCH_DIR = Path(__file__).resolve().parent
REPO_ROOT = BATCH_DIR.parent
sys.path.insert(0, str(BATCH_DIR))
sys.path.insert(0, str(REPO_ROOT))

from extract import (  # noqa: E402  (sibling module; also puts REPO_ROOT on sys.path)
    SUMMARY_COLUMNS,
    dedupe_preserve_order,
    read_patent_ids,
    rebuild_summary,
    summary_row,
)
from uspto_client import USPTOClient  # noqa: E402

logger = logging.getLogger("batch.from_bigquery")

BQ_TABLE = "patents-public-data.patents.publications"

# Flat columns produced by the emitted SQL (BigQuery CSV export needs a flat
# schema, so every REPEATED/RECORD field is collapsed with ARRAY_TO_STRING).
RESULT_COLUMNS = [
    "match_key", "publication_number", "application_number",
    "grant_date", "filing_date", "assignee_orig", "assignee_harm",
    "inventor_orig", "inventor_harm",
    "art_unit", "cpc_primary", "cpc_all", "uspc_all",
]

# publication_number / application_number look like ``US-<number>-<kind>``; the
# kind is a letter then optional digits (A, B1, B2, S, S1, E, E1, P2, ...).
_PUB_RE = re.compile(r"^US-(.+)-[A-Z][0-9]*$")


# ----------------------------------------------------------------------
# Number normalization (must mirror the SQL-side match key exactly)
# ----------------------------------------------------------------------
def normalize_key(pn: str) -> str:
    """Normalize a patent number to a stable match key: uppercase letter prefix
    plus its digits with leading zeros stripped. The D/PP/RE prefix is preserved
    so a design number never collides with a like-numbered utility patent.

        '5206244'  -> '5206244'      '05206244' -> '5206244'
        'D0343281' -> 'D343281'      'RE36151'  -> 'RE36151'
        'PP09260'  -> 'PP9260'
    """
    s = (pn or "").strip().upper()
    m = re.match(r"^([A-Z]*)0*(\d+)$", s)
    if not m:
        return s
    return f"{m.group(1)}{m.group(2)}"


def _pub_token(pub: str) -> str:
    """The number token of a ``US-<number>-<kind>`` id, e.g. ``US-D343281-S`` ->
    ``D343281``. Returns ``""`` if it does not match that shape."""
    m = _PUB_RE.match((pub or "").strip().upper())
    return m.group(1) if m else ""


def _key_from_pub(pub: str) -> str:
    """Fallback match key derived straight from publication_number, used only if
    the exported CSV lacks the ``match_key`` column."""
    return normalize_key(_pub_token(pub))


# ----------------------------------------------------------------------
# emit-sql
# ----------------------------------------------------------------------
def _classify(pn: str) -> str:
    """Leading letter class of a normalized number ("" utility, D, RE, PP)."""
    m = re.match(r"^([A-Z]+)", normalize_key(pn))
    return m.group(1) if m else ""


def select_sample(targets: list[str], n: int) -> list[str]:
    """Pick a diverse ~``n``-patent subset for the validation run: a couple of
    each non-utility prefix (D/RE/PP) plus utility numbers spread across the
    range (``not_found.csv`` is sorted, so evenly-spaced picks span old→new)."""
    buckets: dict[str, list[str]] = {}
    for pn in targets:
        buckets.setdefault(_classify(pn), []).append(pn)
    chosen: list[str] = []
    for cls, items in buckets.items():
        if cls:  # non-utility prefixes: take a couple each
            chosen.extend(items[:2])
    util = buckets.get("", [])
    remaining = max(0, n - len(chosen))
    if util and remaining:
        step = max(1, len(util) // remaining)
        chosen.extend(util[::step][:remaining])
    return dedupe_preserve_order(chosen)[:n]


def build_sql(keys: list[str]) -> str:
    """Render the BigQuery query that returns one flat, CSV-exportable row per
    target. The match key is recomputed in SQL the same way as
    :func:`normalize_key` (prefix letters + zero-stripped digits) and
    ``QUALIFY`` keeps the earliest grant per key (drops reexam certificates)."""
    # keys are [A-Z0-9]+ only, so no escaping is needed; wrap and chunk for
    # console readability.
    literals = [f"'{k}'" for k in keys]
    lines = [", ".join(literals[i:i + 10]) for i in range(0, len(literals), 10)]
    array_body = ",\n    ".join(lines)
    token = r"REGEXP_EXTRACT(p.publication_number, r'^US-(.+)-[A-Z][0-9]*$')"
    return f"""\
-- Generated by batch/from_bigquery.py from not_found.csv ({len(keys)} target patents).
-- Run in the BigQuery sandbox (free, no billing) then Download results as CSV.
-- Tip: use "More > Query settings" or a dry run to confirm the bytes scanned
-- (bibliographic columns only, comfortably within the 1 TB/month free tier).
WITH targets AS (
  SELECT key FROM UNNEST([
    {array_body}
  ]) AS key
),
matched AS (
  SELECT
    CONCAT(
      IFNULL(REGEXP_EXTRACT({token}, r'^([A-Z]+)'), ''),
      CAST(CAST(REGEXP_EXTRACT({token}, r'([0-9]+)$') AS INT64) AS STRING)
    )                                                                              AS match_key,
    p.publication_number,
    p.application_number,
    p.grant_date,
    p.filing_date,
    ARRAY_TO_STRING(p.assignee, '|')                                               AS assignee_orig,
    ARRAY_TO_STRING(ARRAY(SELECT a.name FROM UNNEST(p.assignee_harmonized) a), '|') AS assignee_harm,
    ARRAY_TO_STRING(p.inventor, '|')                                               AS inventor_orig,
    ARRAY_TO_STRING(ARRAY(SELECT i.name FROM UNNEST(p.inventor_harmonized) i), '|') AS inventor_harm,
    IFNULL(p.art_unit, '')                                                         AS art_unit,
    ARRAY_TO_STRING(ARRAY(SELECT c.code FROM UNNEST(p.cpc) c WHERE c.first), ';')  AS cpc_primary,
    ARRAY_TO_STRING(ARRAY(SELECT c.code FROM UNNEST(p.cpc) c), ';')                AS cpc_all,
    ARRAY_TO_STRING(ARRAY(SELECT u.code FROM UNNEST(p.uspc) u), ';')               AS uspc_all
  FROM `{BQ_TABLE}` p
  WHERE p.country_code = 'US' AND p.grant_date != 0
)
SELECT m.* FROM matched m
JOIN targets t ON m.match_key = t.key
QUALIFY ROW_NUMBER() OVER (PARTITION BY m.match_key ORDER BY m.grant_date) = 1
ORDER BY m.match_key
"""


def cmd_emit_sql(args: argparse.Namespace) -> int:
    input_csv = Path(args.input)
    if not input_csv.exists():
        logger.error("Input not found: %s", input_csv)
        return 2
    targets = dedupe_preserve_order(read_patent_ids(input_csv))
    if args.sample:
        targets = select_sample(targets, args.sample)
    keys = dedupe_preserve_order([normalize_key(pn) for pn in targets])

    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / (args.out or ("gpat_query_sample.sql" if args.sample else "gpat_query.sql"))
    out_path.write_text(build_sql(keys), encoding="utf-8")
    logger.info("Wrote %s (%d target key(s)).", out_path, len(keys))
    logger.info("Next: run it in the BigQuery sandbox console and Download > CSV, "
                "then: python batch/from_bigquery.py ingest --results <that.csv>")
    return 0


# ----------------------------------------------------------------------
# ingest
# ----------------------------------------------------------------------
def _split_codes(cell: str) -> list[str]:
    """Split a ``;``-joined classification cell (CPC/USPC) into clean parts.
    Classification codes never contain ``;``, so this is unambiguous."""
    return [p.strip() for p in (cell or "").split(";") if p.strip()]


def _split_names(cell: str) -> list[str]:
    """Split a ``|``-joined assignee cell into clean names. Assignee *names* can
    themselves contain ``;`` — Google renders individuals as ``"Last; First"`` —
    which is why the SQL joins on ``|`` (never present in names) and we normalize
    the intra-name ``;`` to ``,`` so ``extract.classify_assignee_type`` recognizes
    the person (its individual test keys on a comma)."""
    out: list[str] = []
    for part in (cell or "").split("|"):
        part = part.replace(";", ",").strip()
        if part:
            out.append(part)
    return out


def _fmt_date(v) -> str:
    """YYYYMMDD integer (as exported) -> ISO ``YYYY-MM-DD``; passthrough otherwise."""
    s = str(v or "").strip()
    if len(s) == 8 and s.isdigit():
        return f"{s[0:4]}-{s[4:6]}-{s[6:8]}"
    return s


def _grant_int(row: dict) -> int:
    s = str(row.get("grant_date") or "").strip()
    return int(s) if s.isdigit() else 0


def row_to_report(row: dict) -> dict:
    """Shape one BigQuery result row into the minimal report dict that
    ``extract``'s derivation functions and :func:`summary_row` consume.

    Assignee: prefer the original as-filed ``assignee`` string, falling back to
    the harmonized name when the original is blank (common for old patents).
    The names go under ``applicants`` so ``original_assignees`` returns them via
    its no-assignment-history fallback — NOT real applicant data;
    ``summary_row()`` special-cases ``status == "ok-gpat"`` to leave the
    ``applicants`` summary column blank rather than surface it.

    Inventor: real data, kept strictly separate from that assignee vessel above.
    Same original-then-harmonized preference. Tolerates the column being absent
    so an older exported CSV still ingests (inventors simply stay blank).

    CPC: prefer the primary (``cpc.first``) codes, else all CPC codes.
    """
    names = _split_names(row.get("assignee_orig", "")) or _split_names(row.get("assignee_harm", ""))
    inventors = _split_names(row.get("inventor_orig", "")) or _split_names(row.get("inventor_harm", ""))
    cpc = _split_codes(row.get("cpc_primary", "")) or _split_codes(row.get("cpc_all", ""))
    return {
        "patent_number": (row.get("match_key") or _key_from_pub(row.get("publication_number", ""))),
        "application_number": _pub_token(row.get("application_number", "")),
        "art_unit": (row.get("art_unit") or "").strip(),
        "cpc_classifications": cpc,
        "uspc_classifications": _split_codes(row.get("uspc_all", "")),
        "inventors": [{"name": n} for n in inventors],
        "applicants": [{"name": n} for n in names],
        "first_applicant_name": names[0] if names else "",
        "assignment_history": [],
        "grant_date": _fmt_date(row.get("grant_date")),
        "filing_date": _fmt_date(row.get("filing_date")),
    }


def _index_results(results_csv: Path) -> dict[str, dict]:
    """Read the exported CSV, indexed by match key. On duplicate keys (e.g. a
    reexam certificate slipped through) keep the earliest grant = original."""
    by_key: dict[str, dict] = {}
    with open(results_csv, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for row in reader:
            key = (row.get("match_key") or "").strip() or _key_from_pub(row.get("publication_number", ""))
            if not key:
                continue
            prev = by_key.get(key)
            if prev is None or _grant_int(row) < _grant_int(prev):
                by_key[key] = row
    return by_key


def cmd_ingest(args: argparse.Namespace) -> int:
    input_csv = Path(args.input)
    results_csv = Path(args.results)
    for p in (input_csv, results_csv):
        if not p.exists():
            logger.error("File not found: %s", p)
            return 2

    output_dir = Path(args.output_dir)
    reports_dir = output_dir / "reports"
    recovered_path = output_dir / "recovered_from_gpat.csv"
    missing_path = output_dir / "gpat_still_missing.csv"

    targets = dedupe_preserve_order(read_patent_ids(input_csv))
    results = _index_results(results_csv)
    logger.info("Ingest: %d target patents; %d row(s) in results CSV.", len(targets), len(results))

    rows_out: list[dict] = []
    missing: list[str] = []
    recovered = 0
    if args.merge:
        reports_dir.mkdir(parents=True, exist_ok=True)

    for pn in targets:
        row = results.get(normalize_key(pn))
        if row is None:
            rows_out.append(summary_row(pn, "", {}, "not_found"))
            missing.append(pn)
            continue
        report = row_to_report(row)
        rows_out.append(summary_row(pn, "gpat", report, "ok-gpat"))
        recovered += 1
        if args.merge:
            safe = pn.replace("/", "_")
            report["_resolved_form"] = "gpat"
            report["_status"] = "ok-gpat"
            USPTOClient.save_report(report, str(reports_dir / f"{safe}.json"))
            notfound = reports_dir / f"{safe}.notfound"
            if notfound.exists():
                notfound.unlink()  # so rebuild_summary emits one row, not two

    with open(recovered_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=SUMMARY_COLUMNS)
        writer.writeheader()
        writer.writerows(rows_out)

    with open(missing_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["input_patent_number"])
        writer.writerows([[pn] for pn in missing])

    logger.info("Recovered %d/%d (%.1f%%); %d still missing -> %s",
                recovered, len(targets), (recovered / len(targets) * 100 if targets else 0),
                len(missing), missing_path.name)
    logger.info("Wrote %s", recovered_path)

    if args.merge:
        n = rebuild_summary(reports_dir, output_dir / "summary.csv")
        logger.info("Merged into summary.csv (%d rows).", n)
    else:
        logger.info("Review %s, then re-run with --merge to fold into summary.csv.",
                    recovered_path.name)
    return 0


# ----------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------
def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Recover not_found patents from Google Patents Public Data (BigQuery).")
    default_input = str(REPO_ROOT / "batch" / "output" / "not_found.csv")
    default_out = str(REPO_ROOT / "batch" / "output")
    sub = p.add_subparsers(dest="command", required=True)

    e = sub.add_parser("emit-sql", help="Generate the BigQuery SQL from not_found.csv.")
    e.add_argument("--input", default=default_input, help="Patent-number CSV. Default: not_found.csv")
    e.add_argument("--output-dir", default=default_out, help="Where to write the .sql. Default: batch/output")
    e.add_argument("--out", default=None, help="Output .sql filename (default gpat_query[_sample].sql).")
    e.add_argument("--sample", type=int, default=None,
                   help="Emit a diverse N-patent validation query instead of the full list.")
    e.set_defaults(func=cmd_emit_sql)

    g = sub.add_parser("ingest", help="Ingest the exported BigQuery results CSV.")
    g.add_argument("--results", required=True, help="CSV downloaded from the BigQuery console.")
    g.add_argument("--input", default=default_input, help="The same not_found.csv used for emit-sql.")
    g.add_argument("--output-dir", default=default_out, help="Output directory. Default: batch/output")
    g.add_argument("--merge", action="store_true",
                   help="Also write reports/*.json (status ok-gpat), drop matching .notfound "
                        "markers, and rebuild summary.csv.")
    g.set_defaults(func=cmd_ingest)
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.StreamHandler(sys.stdout)])
    args = parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
