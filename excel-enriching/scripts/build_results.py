#!/usr/bin/env python3
"""
Build the flat, Excel-friendly results CSV for one input patent list.

Joins the input list against **this pipeline's own** summary
(``excel-enriching/output/summary.csv``) — never ``batch/output/summary.csv``.

Output columns:
    patent_number, era_bucket, status,
    application_number, inventors, applicants, assignees

``status`` is copied straight from the summary row:

    ok           resolved by the USPTO ODP API
    ok-mismatch  resolved, but the API returned a different number (review it)
    ok-gpat      recovered from Google Patents via BigQuery
    not_found    neither source had it

Why this no longer reads the run log: the previous version derived ``status`` by
pairing lines in ``raw_test_batch_run.log``, then looked each patent up with
``dict.get(pn, {})``. Three things went wrong with that. Its length assertion
counted outcomes rather than checking membership, so a wrong number in the log
sailed past it and died later with a ``KeyError``. A patent missing from the
summary produced a silently blank row while the totals still looked healthy.
And gating the lookup on the log-derived status meant BigQuery-recovered data
would have been thrown away, since the log still said ``not_found``. Reading the
summary directly removes all three.
"""

from __future__ import annotations

import argparse
import csv
import re
from collections import Counter
from pathlib import Path

from _paths import SUMMARY, load_summary

COLUMNS = ["patent_number", "era_bucket", "status",
           "application_number", "inventors", "applicants", "assignees"]


def era_bucket(t: str) -> str:
    """Coarse age bucket, used to read coverage at a glance.

    The cutoffs are grant-number proxies for dates: ODP has essentially nothing
    before 1999 and is patchy until ~2006. Prefixed numbers (design, reissue,
    plant) get their own buckets because they fail for different reasons.
    """
    if t.isdigit():
        n = int(t)
        if n < 6_000_000:
            return "pre-1999"
        if n < 7_000_000:
            return "1999-2006"
        return "2006+"
    m = re.match(r'^([A-Z]+)', t)
    return f"prefixed-{m.group(1)}" if m else "prefixed-?"


def build_rows(patents: list[str], summary: dict[str, dict]) -> list[dict]:
    """One row per input patent, sorted by era then number for easy scanning."""
    rows = [{
        "patent_number": pn,
        "era_bucket": era_bucket(pn),
        "status": summary[pn]["status"],
        "application_number": summary[pn].get("application_number", ""),
        "inventors": summary[pn].get("inventors", ""),
        "applicants": summary[pn].get("applicants", ""),
        # summary.csv calls this original_assignees; flattened to `assignees`.
        "assignees": summary[pn].get("original_assignees", ""),
    } for pn in patents]
    rows.sort(key=lambda r: (r["era_bucket"], r["patent_number"]))
    return rows


def write_csv(rows: list[dict], output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    with open(output, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(rows)


def build(patents: list[str], output: Path, summary_path: Path = SUMMARY) -> list[dict]:
    """Load the summary, require a row for every input patent, write the CSV."""
    summary = load_summary(summary_path, required=patents)
    rows = build_rows(patents, summary)
    write_csv(rows, output)
    return rows


def report(rows: list[dict], output: Path, summary_path: Path) -> None:
    counts = Counter(r["status"] for r in rows)
    print(f"Read summary from {summary_path}")
    print(f"Wrote {len(rows)} rows to {output}")
    print("status counts:", dict(counts))
    print("era_bucket counts:", dict(Counter(r["era_bucket"] for r in rows)))
    filled = sum(1 for r in rows if r["inventors"] or r["applicants"] or r["assignees"])
    print(f"rows with any inventor/applicant/assignee data: {filled}/{len(rows)}")


def main(argv: list[str] | None = None) -> int:
    from run_enrichment import read_input  # local import: avoids a cycle

    p = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    p.add_argument("--patents-file", required=True,
                   help="A .txt list, or a CSV with a patent-number column.")
    p.add_argument("--patent-column", default=None, metavar="NAME",
                   help="CSV column holding the patent numbers.")
    p.add_argument("--output", required=True, help="Results CSV to write.")
    p.add_argument("--summary", default=str(SUMMARY),
                   help=f"Summary to join against. Default: {SUMMARY}")
    args = p.parse_args(argv)

    patents = read_input(Path(args.patents_file), args.patent_column)
    output = Path(args.output)
    summary_path = Path(args.summary)
    rows = build(patents, output, summary_path)
    report(rows, output, summary_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
