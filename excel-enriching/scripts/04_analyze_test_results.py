#!/usr/bin/env python3
"""
Step 4 — Parse the test-batch run log into the era/prefix not-found breakdown.

Reads ../raw_test_batch_run.log and pairs each "Searching patents: ..." line
with the outcome that follows it ("NOT FOUND" = miss, "Fetching application"
= hit), then reports the hit/miss split per era bucket.

This is the analysis that produced the headline finding:

    pre-1999     0/60 hit  (100% not found)
    1999-2006   25/60 hit  ( 58% not found)
    2006+       57/60 hit  (  5% not found)
    prefixed-D  15/16 hit  (  6% not found)  <- D/RE resolve as-listed; no
    prefixed-RE  3/4  hit  ( 25% not found)     prefix normalization needed
"""

import re
from collections import defaultdict
from pathlib import Path

EXCEL_DIR = Path(__file__).resolve().parent.parent
LOG = EXCEL_DIR / "raw_test_batch_run.log"


def parse_outcomes(log_path: Path) -> dict[str, str]:
    """patent_number -> 'ok' | 'not_found', by pairing each search with the
    terminal line that follows it."""
    outcomes: dict[str, str] = {}
    current: str | None = None
    with open(log_path) as f:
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
    return outcomes


def bucket(t: str) -> str:
    if t.isdigit():
        n = int(t)
        if n < 6_000_000:
            return "pre-1999"
        if n < 7_000_000:
            return "1999-2006"
        return "2006+"
    m = re.match(r'^([A-Z]+)', t)
    return "prefixed-" + (m.group(1) if m else "?")


def main() -> None:
    outcomes = parse_outcomes(LOG)
    print("total classified:", len(outcomes))
    print("ok:", sum(1 for v in outcomes.values() if v == "ok"),
          "not_found:", sum(1 for v in outcomes.values() if v == "not_found"))
    print()

    stats: dict[str, dict[str, int]] = defaultdict(lambda: {"ok": 0, "not_found": 0})
    for pn, outcome in outcomes.items():
        stats[bucket(pn)][outcome] += 1

    for k in sorted(stats):
        v = stats[k]
        total = v["ok"] + v["not_found"]
        rate = v["not_found"] / total * 100 if total else 0
        print(f"{k:15s} ok={v['ok']:3d} not_found={v['not_found']:3d} "
              f"total={total:3d} not_found_rate={rate:.0f}%")

    print()
    print("prefixed outcomes (the previously-untested D/RE/PP path):")
    for pn, outcome in sorted(outcomes.items()):
        if not pn.isdigit():
            print(" ", pn, outcome)


if __name__ == "__main__":
    main()
