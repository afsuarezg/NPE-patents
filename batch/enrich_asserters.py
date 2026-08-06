#!/usr/bin/env python3
"""
Join USPTO inventor/applicant/assignee data onto the asserters restricted-data
litigation file, by patent number, from the tracked ``batch/output/summary.csv``.

The restricted-data CSV (``case_node_id, lmi_case_id, patents``) is a licensed,
gitignored litigation-database export and is never modified in place — this
script only ever *reads* it and writes a new, separately-gitignored
``*-enriched.csv`` file alongside it (matching the existing
``*restricted-data*.csv`` gitignore pattern automatically; verify with
``git check-ignore -v`` before committing anything nearby).

The ``patents`` column is multi-valued (``"; "``-joined patent numbers). The
three new columns — ``inventors``, ``applicants``, ``assignees`` — mirror that
shape exactly, so a row's Nth patent-group corresponds to its Nth entry in
each new column:

    patents:    "4446893; 4450876; 4450893"
    inventors:  "A. Smith|B. Jones; ; C. Lee"
                 ^^^^^^^^^^^^^^^^^^  ^  ^^^^^
                 patent 1 (2 names)  |  patent 3 (1 name)
                                     patent 2: no cached data yet (blank group)

Groups are joined with ``"; "`` (matching the ``patents`` column's own
convention) and names within a group are joined with ``"|"`` — not ``"; "`` or
``","`` — to avoid colliding with the inter-patent separator or with commas
inside "Last, First" names.

Zero API calls: purely a join against whatever is already in ``summary.csv``,
so it is safe and cheap to re-run after every batch/extract.py run (initial
test batch, later full run, BigQuery recovery, ...) to pick up newly-fetched
patents incrementally.

Usage:
    python batch/enrich_asserters.py \\
        --restricted-data /path/to/asserters-with-codes-extended-...-restricted-data.csv
        # --output defaults to the same path with "-enriched" inserted before .csv
"""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

NEW_COLUMNS = ["inventors", "applicants", "assignees"]

# Maps a summary.csv column to its corresponding new output column.
_SUMMARY_TO_NEW = {
    "inventors": "inventors",
    "applicants": "applicants",
    "original_assignees": "assignees",
}


def load_lookup(summary_path: Path) -> dict[str, dict[str, str]]:
    """Build ``input_patent_number -> {"inventors": ..., "applicants": ...,
    "assignees": ...}`` from summary.csv. Missing/blank fields (not yet
    fetched, not_found, or the ok-gpat inventors/applicants blank-out) simply
    are not present in the dict / are empty strings."""
    lookup: dict[str, dict[str, str]] = {}
    with open(summary_path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for row in reader:
            pn = row.get("input_patent_number", "").strip()
            if not pn:
                continue
            lookup[pn] = {
                new_col: (row.get(summary_col) or "")
                for summary_col, new_col in _SUMMARY_TO_NEW.items()
            }
    return lookup


def default_output_path(restricted_data_path: Path) -> Path:
    """Insert "-enriched" before the final .csv extension, same directory."""
    stem = restricted_data_path.stem  # strips one .csv
    return restricted_data_path.with_name(f"{stem}-enriched.csv")


def enrich(restricted_data_path: Path, lookup: dict[str, dict[str, str]],
           output_path: Path) -> tuple[int, int]:
    """Write the enriched CSV. Returns (rows_written, rows_with_any_match)."""
    rows_written = 0
    rows_matched = 0
    with open(restricted_data_path, newline="", encoding="utf-8-sig") as fin:
        reader = csv.reader(fin)
        header = next(reader)
        lowered = [h.strip().lower() for h in header]
        try:
            patents_col = lowered.index("patents")
        except ValueError:
            print(f"ERROR: no 'patents' column found in {restricted_data_path} "
                  f"(columns: {header})", file=sys.stderr)
            raise SystemExit(2)

        with open(output_path, "w", newline="", encoding="utf-8") as fout:
            writer = csv.writer(fout)
            writer.writerow(header + NEW_COLUMNS)

            for row in reader:
                patents_raw = row[patents_col].strip() if len(row) > patents_col else ""
                tokens = [t.strip() for t in patents_raw.split(";") if t.strip()]

                per_column_groups: dict[str, list[str]] = {c: [] for c in NEW_COLUMNS}
                any_match = False
                for tok in tokens:
                    entry = lookup.get(tok)
                    for col in NEW_COLUMNS:
                        names = (entry or {}).get(col, "")
                        if names:
                            any_match = True
                        # names is "; "-joined from summary.csv; re-join with "|"
                        # for the intra-patent-group separator here.
                        group = "|".join(n.strip() for n in names.split(";") if n.strip())
                        per_column_groups[col].append(group)

                new_values = ["; ".join(per_column_groups[c]) for c in NEW_COLUMNS]
                writer.writerow(row + new_values)
                rows_written += 1
                if any_match:
                    rows_matched += 1

    return rows_written, rows_matched


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Join USPTO inventor/applicant/assignee data onto the asserters "
                     "restricted-data file (reads summary.csv, writes a new "
                     "-enriched.csv; never modifies the source).")
    p.add_argument("--restricted-data", required=True,
                    help="Absolute path to the asserters ...-restricted-data.csv file.")
    p.add_argument("--summary", default=str(REPO_ROOT / "batch" / "output" / "summary.csv"),
                    help="Path to summary.csv. Default: batch/output/summary.csv")
    p.add_argument("--output", default=None,
                    help="Output path. Default: <restricted-data-path> with "
                         "'-enriched' inserted before .csv, same directory.")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    restricted_data_path = Path(args.restricted_data)
    summary_path = Path(args.summary)
    output_path = Path(args.output) if args.output else default_output_path(restricted_data_path)

    if not restricted_data_path.exists():
        print(f"ERROR: restricted-data file not found: {restricted_data_path}", file=sys.stderr)
        return 2
    if not summary_path.exists():
        print(f"ERROR: summary.csv not found: {summary_path}", file=sys.stderr)
        return 2

    lookup = load_lookup(summary_path)
    rows_written, rows_matched = enrich(restricted_data_path, lookup, output_path)

    print(f"Wrote {rows_written} rows to {output_path}")
    print(f"{rows_matched}/{rows_written} rows have at least one patent with cached USPTO data "
          f"({len(lookup)} patents in summary.csv)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
