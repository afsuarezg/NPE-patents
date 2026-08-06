#!/usr/bin/env python3
"""
Step 6 — Build test_batch_200_results.csv (the inspection deliverable).

Joins three sources into one flat, Excel-friendly table covering exactly the
200 patents in the test batch:

    ../test_sample_200.txt      which patents were probed
    ../raw_test_batch_run.log   what happened to each (ok / not_found)
    <repo>/batch/output/summary.csv   the USPTO record for the hits

Output columns:
    patent_number, era_bucket, status,
    application_number, inventors, applicants, assignees

Sorted by era_bucket then patent_number. Non-hit rows carry blanks for the
USPTO fields (nothing was returned to record).
"""

import csv
import re
from collections import Counter
from pathlib import Path

from _summary_path import resolve_summary

EXCEL_DIR = Path(__file__).resolve().parent.parent

SAMPLE = EXCEL_DIR / "test_sample_200.txt"
LOG = EXCEL_DIR / "raw_test_batch_run.log"
# Resolved at run time — see _summary_path.py for why a fixed path won't do.
SUMMARY = resolve_summary()
OUTPUT = EXCEL_DIR / "test_batch_200_results.csv"

COLUMNS = ["patent_number", "era_bucket", "status",
           "application_number", "inventors", "applicants", "assignees"]


def era_bucket(t: str) -> str:
    if t.isdigit():
        n = int(t)
        if n < 6_000_000:
            return "pre-1999"
        if n < 7_000_000:
            return "1999-2006"
        return "2006+"
    m = re.match(r'^([A-Z]+)', t)
    return f"prefixed-{m.group(1)}" if m else "prefixed-?"


def main() -> None:
    sample = [t.strip() for t in SAMPLE.read_text().split(",") if t.strip()]
    assert len(sample) == 200, f"expected 200 tokens, got {len(sample)}"

    # Pair each search line with the terminal line that follows it.
    outcomes: dict[str, str] = {}
    current: str | None = None
    with open(LOG) as f:
        for line in f:
            m = re.search(r'Searching patents: applicationMetaData\.patentNumber:(\S+)', line)
            if m:
                current = m.group(1)
                continue
            if current and "NOT FOUND" in line:
                outcomes[current] = "not_found"
                current = None
            elif current and "Fetching application" in line:
                outcomes[current] = "ok"
                current = None
    assert len(outcomes) == 200, f"expected 200 outcomes parsed, got {len(outcomes)}"

    summary: dict[str, dict] = {}
    with open(SUMMARY, newline='', encoding='utf-8-sig') as f:
        for row in csv.DictReader(f):
            summary[row['input_patent_number']] = row

    rows = []
    for pn in sample:
        status = outcomes[pn]
        rec = summary.get(pn, {}) if status == "ok" else {}
        rows.append({
            "patent_number": pn,
            "era_bucket": era_bucket(pn),
            "status": status,
            "application_number": rec.get("application_number", ""),
            "inventors": rec.get("inventors", ""),
            "applicants": rec.get("applicants", ""),
            # summary.csv calls this original_assignees; flattened to `assignees` here.
            "assignees": rec.get("original_assignees", ""),
        })

    rows.sort(key=lambda r: (r["era_bucket"], r["patent_number"]))

    with open(OUTPUT, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(rows)

    print(f"Read summary from {SUMMARY}")
    print(f"Wrote {len(rows)} rows to {OUTPUT}")
    print("ok=%d not_found=%d" % (
        sum(1 for r in rows if r["status"] == "ok"),
        sum(1 for r in rows if r["status"] == "not_found")))
    print("era_bucket counts:", dict(Counter(r["era_bucket"] for r in rows)))


if __name__ == "__main__":
    main()
