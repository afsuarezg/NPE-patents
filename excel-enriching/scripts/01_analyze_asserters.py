#!/usr/bin/env python3
"""
Step 1 — Scope the job (zero API calls).

Counts the unique patent tokens in the asserters restricted-data file, buckets
them by grant-number era, breaks down the D/RE/PP prefixed share, and measures
the overlap with the patents already fetched by the earlier patentlist.csv run.

This is what established that the asserters file references ~72,496 unique
patents of which only ~1,312 were already cached, leaving ~71,183 to fetch.
"""

import csv
import re
from collections import Counter
from pathlib import Path

from _paths import EXCEL_DIR, REPO_ROOT, find_input

# Both inputs have moved as the repo was reorganized (the asserters export into
# excel-enriching/, patentlist.csv into batch/), so accept either location.
ASSERTERS = "asserters-with-codes-extended-2026-08-03PDT20-57-17-restricted-data.csv"
RESTRICTED = find_input(EXCEL_DIR / ASSERTERS, REPO_ROOT / ASSERTERS)
PATENTLIST = find_input(REPO_ROOT / "batch" / "patentlist.csv",
                        REPO_ROOT / "patentlist.csv")


def normalize_key(s: str) -> str:
    """Uppercase prefix + zero-stripped digits, e.g. D0343281 -> D343281.
    Mirrors from_bigquery.normalize_key so the overlap count is prefix- and
    zero-padding-insensitive."""
    s = s.strip().upper()
    m = re.match(r'^([A-Z]*)0*([0-9]+)$', s)
    if not m:
        return s
    prefix, digits = m.groups()
    return f"{prefix}{digits}"


def read_asserter_tokens(path: Path) -> set[str]:
    """Explode the multi-valued '; '-joined `patents` column into unique tokens."""
    tokens: set[str] = set()
    with open(path, newline='', encoding='utf-8-sig') as f:
        r = csv.reader(f)
        next(r)
        for row in r:
            val = row[2].strip() if len(row) > 2 else ""
            if not val:
                continue
            for tok in val.split(";"):
                tok = tok.strip()
                if tok:
                    tokens.add(tok)
    return tokens


def main() -> None:
    tokens = read_asserter_tokens(RESTRICTED)
    print("raw unique tokens:", len(tokens))

    numeric_tokens = [t for t in tokens if t.isdigit()]
    prefixed_tokens = [t for t in tokens if not t.isdigit()]
    print("numeric tokens:", len(numeric_tokens), " prefixed tokens:", len(prefixed_tokens))

    # US 6,000,000 issued Dec 1999; US 7,000,000 issued Feb 2006. These are the
    # boundaries that matter because ODP's coverage horizon sits around 2006.
    buckets = {"pre-1999 (<6,000,000)": 0, "1999-2006 (6M-7M)": 0, "2006+ (>=7,000,000)": 0}
    for t in numeric_tokens:
        n = int(t)
        if n < 6_000_000:
            buckets["pre-1999 (<6,000,000)"] += 1
        elif n < 7_000_000:
            buckets["1999-2006 (6M-7M)"] += 1
        else:
            buckets["2006+ (>=7,000,000)"] += 1
    print("numeric era buckets:", buckets)

    prefix_counter = Counter()
    for t in prefixed_tokens:
        m = re.match(r'^([A-Z]+)', t)
        prefix_counter[m.group(1) if m else "?"] += 1
    print("prefix breakdown:", prefix_counter)

    norm_tokens = {normalize_key(t) for t in tokens}
    print("normalized unique tokens:", len(norm_tokens), " (raw was", len(tokens), ")")

    pl_tokens: set[str] = set()
    with open(PATENTLIST, newline='', encoding='utf-8-sig') as f:
        r = csv.reader(f)
        header = next(r)
        lowered = [h.strip().lower() for h in header]
        col = lowered.index("patent_id") if "patent_id" in lowered else 1
        for row in r:
            if len(row) > col and row[col].strip():
                pl_tokens.add(row[col].strip())

    print()
    print("patentlist.csv unique raw tokens:", len(pl_tokens))
    pl_norm = {normalize_key(t) for t in pl_tokens}
    print("patentlist.csv unique normalized tokens:", len(pl_norm))
    print("overlap (raw exact-string):", len(tokens & pl_tokens))
    print("overlap (normalized):", len(norm_tokens & pl_norm))
    print("asserters-only (normalized, need fetch):", len(norm_tokens - pl_norm))


if __name__ == "__main__":
    main()
