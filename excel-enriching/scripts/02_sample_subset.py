#!/usr/bin/env python3
"""
Step 2 — Size the "included in random sample" subset (zero API calls).

The MASTER 20-column asserters export (which lives OUTSIDE the git repo, one
level up in ~/Documents/NPE/) carries an `included in random sample` flag that
the 3-column restricted-data.csv does not. That flag marks a designed research
subset, so it is the natural lever for scoping the fetch down from ~71k patents.

Result: 21,715 of 120,328 rows (16,717 of 93,693 cases) are flagged, covering
22,281 unique patent tokens — roughly a third of the full asserters patent set.
"""

import csv
from pathlib import Path

# The master export is outside the repo, in the parent NPE/ directory.
NPE_DIR = Path(__file__).resolve().parent.parent.parent.parent
MASTER = NPE_DIR / "asserters-with-codes-extended-2026-08-03PDT20-57-17.csv"


def main() -> None:
    total = 0
    sample_rows = 0
    case_ids_all: set[str] = set()
    case_ids_sample: set[str] = set()
    patents_sample: set[str] = set()

    with open(MASTER, newline='', encoding='utf-8-sig') as f:
        for row in csv.DictReader(f):
            total += 1
            case_ids_all.add(row.get('case_node_id', ''))
            if (row.get('included in random sample') or '').strip() == '1':
                sample_rows += 1
                case_ids_sample.add(row.get('case_node_id', ''))
                for tok in (row.get('patents') or '').split(';'):
                    tok = tok.strip()
                    if tok:
                        patents_sample.add(tok)

    print("total rows:", total)
    print("unique case_node_id (all):", len(case_ids_all))
    print("rows with included-in-random-sample=1:", sample_rows)
    print("unique case_node_id in sample:", len(case_ids_sample))
    print("unique patent tokens in sample subset:", len(patents_sample))


if __name__ == "__main__":
    main()
