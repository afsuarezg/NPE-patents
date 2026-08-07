#!/usr/bin/env python3
"""
Step 6 — Build test_batch_200_results.csv (the inspection deliverable).

Kept as a numbered step so the narrative in README.md still reads in order. The
logic moved to build_results.py so run_enrichment.py can share it; this only
pins the test batch's paths and rebuilds the CSV from data already extracted
into excel-enriching/output/.

It no longer parses raw_test_batch_run.log — status now comes from the local
summary's own column, which is what lets BigQuery-recovered rows (ok-gpat)
appear here at all. See build_results.py for the full rationale.

To fetch as well as build, use the orchestrator instead:

    python excel-enriching/scripts/run_enrichment.py \\
        --patents-file excel-enriching/test_sample_200.txt \\
        --output excel-enriching/test_batch_200_results.csv
"""

import build_results
from _paths import EXCEL_DIR, SUMMARY
from run_enrichment import read_input

SAMPLE = EXCEL_DIR / "test_sample_200.txt"
OUTPUT = EXCEL_DIR / "test_batch_200_results.csv"


def main() -> None:
    patents = read_input(SAMPLE)
    rows = build_results.build(patents, OUTPUT, SUMMARY)
    build_results.report(rows, OUTPUT, SUMMARY)


if __name__ == "__main__":
    main()
