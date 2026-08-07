#!/usr/bin/env python3
"""
Step 3 — Build the stratified 200-patent test sample (zero API calls).

Picks a representative probe set to measure the REAL ODP not-found rate on the
asserters population before committing to a multi-day fetch. Stratified so each
era and the untested D/RE/PP prefix path all get measured independently:

    60  pre-1999   (<6,000,000)
    60  1999-2006  (6,000,000-6,999,999)
    60  2006+      (>=7,000,000)
    20  prefixed   (D / RE / PP)

Already-cached patents are excluded — re-fetching them would test nothing.

!! REPRODUCIBILITY CAVEAT !!
The original run of this script sampled directly from a `set`, whose iteration
order for strings varies between Python processes (hash randomization). So even
with the fixed seed, THIS SCRIPT WILL NOT REGENERATE THE ORIGINAL 200 TOKENS.
The authoritative record of what was actually fetched is the sibling file
`../test_sample_200.txt` (and the run log `../raw_test_batch_run.log`) — use
those, not a re-run, to know which patents were in the test batch.

A `sorted()` has been added below so that future runs are at least
self-consistent (same seed -> same sample), which the original was not.
"""

import csv
import random
import re

from _paths import BATCH_SUMMARY, EXCEL_DIR, REPO_ROOT, find_input

ASSERTERS = "asserters-with-codes-extended-2026-08-03PDT20-57-17-restricted-data.csv"
RESTRICTED = find_input(EXCEL_DIR / ASSERTERS, REPO_ROOT / ASSERTERS)
# Deliberately the BATCH summary, not this pipeline's: the point is to exclude
# patents already fetched there so the sample probes genuinely unknown ones.
# Read-only, and only the patent-number column is used.
SUMMARY = BATCH_SUMMARY
# Writes to a NEW file rather than clobbering the authoritative test_sample_200.txt.
OUT = EXCEL_DIR / "test_sample_200_regenerated.txt"

SEED = 20260805


def main() -> None:
    random.seed(SEED)

    # Patents already fetched (exact-string, matching how extract.py keys reports/).
    done: set[str] = set()
    with open(SUMMARY, newline='', encoding='utf-8-sig') as f:
        for row in csv.DictReader(f):
            done.add(row['input_patent_number'])

    tokens: set[str] = set()
    with open(RESTRICTED, newline='', encoding='utf-8-sig') as f:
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

    asserters_only = tokens - done
    print("asserters-only unique tokens (need fetch):", len(asserters_only))

    pre1999, mid, post2006, prefixed = [], [], [], []
    for t in asserters_only:
        if t.isdigit():
            n = int(t)
            if n < 6_000_000:
                pre1999.append(t)
            elif n < 7_000_000:
                mid.append(t)
            else:
                post2006.append(t)
        else:
            prefixed.append(t)

    print("buckets: pre1999=%d mid=%d post2006=%d prefixed=%d"
          % (len(pre1999), len(mid), len(post2006), len(prefixed)))

    # sorted() so the seed actually reproduces across processes (the original
    # sampled unordered set-derived lists and therefore did not).
    def pick(lst, n):
        return random.sample(sorted(lst), min(n, len(lst)))

    sample = pick(pre1999, 60) + pick(mid, 60) + pick(post2006, 60) + pick(prefixed, 20)
    random.shuffle(sample)
    print("sample size:", len(sample))

    prefix_counts: dict[str, int] = {}
    for t in sample:
        m = re.match(r'^([A-Z]+)', t)
        key = m.group(1) if m else "numeric"
        prefix_counts[key] = prefix_counts.get(key, 0) + 1
    print("sample prefix breakdown:", prefix_counts)

    OUT.write_text(",".join(sample))
    print("wrote", len(sample), "tokens to", OUT)
    print("NOTE: this is a NEW sample, not the original 200 (see docstring).")


if __name__ == "__main__":
    main()
