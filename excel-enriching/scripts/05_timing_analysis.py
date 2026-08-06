#!/usr/bin/env python3
"""
Step 5 — Turn the observed timings into a revised full-run estimate.

Measures the real wall-clock cost of a HIT vs a MISS from the run log (a miss
is cheaper: it costs one search call and skips the follow-up application
fetch), then applies the per-era hit rates to the full asserters population to
estimate how long the remaining fetch would actually take.

Observed: hit ~3.53s, miss ~1.74s (at --delay 1.5).

Resulting estimates for the ~71,183 remaining patents:
    ODP for everything ............................ ~58 hours (~2.4 days)
    skip ODP for pre-1999 (straight to BigQuery) ... ~53 hours (~2.2 days)
    random-sample-scoped subset (~22,281) ......... ~18 hours
"""

import re
from datetime import datetime
from pathlib import Path

EXCEL_DIR = Path(__file__).resolve().parent.parent
LOG = EXCEL_DIR / "raw_test_batch_run.log"

# Remaining unique asserters-only patents per bucket, with the hit rate observed
# in the 200-patent test batch.
BUCKETS = {
    "pre-1999":  (11477, 0 / 60),
    "1999-2006": (15197, 25 / 60),
    "2006+":     (36576, 57 / 60),
    "prefixed":  (7934, 18 / 20),
}
RANDOM_SAMPLE_SCOPE = 22281  # unique patents in the "included in random sample" subset


def parse_ts(line: str):
    m = re.match(r'^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3})', line)
    return datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S,%f") if m else None


def main() -> None:
    events = []
    with open(LOG) as f:
        for line in f:
            ts = parse_ts(line)
            if not ts:
                continue
            if "Searching patents:" in line:
                events.append((ts, "search"))
            elif "NOT FOUND" in line:
                events.append((ts, "miss"))
            elif "Fetching application" in line:
                events.append((ts, "hit"))

    # A full per-patent cycle = one search to the next search (includes the
    # inter-patent sleep), labelled by whichever outcome fell in between.
    cycles, kinds = [], []
    last_ts, last_kind = None, None
    for ts, kind in events:
        if kind == "search":
            if last_ts is not None:
                cycles.append((ts - last_ts).total_seconds())
                kinds.append(last_kind)
            last_ts, last_kind = ts, None
        else:
            last_kind = kind

    hits = [c for c, k in zip(cycles, kinds) if k == "hit"]
    misses = [c for c, k in zip(cycles, kinds) if k == "miss"]
    t_hit = sum(hits) / len(hits) if hits else 3.53
    t_miss = sum(misses) / len(misses) if misses else 1.74
    print("hit cycles  n=%d mean=%.2fs" % (len(hits), t_hit))
    print("miss cycles n=%d mean=%.2fs" % (len(misses), t_miss))
    print()

    total = 0.0
    skip_pre1999 = 0.0
    for name, (n, hit_rate) in BUCKETS.items():
        per_patent = hit_rate * t_hit + (1 - hit_rate) * t_miss
        seconds = n * per_patent
        total += seconds
        if name != "pre-1999":
            skip_pre1999 += seconds
        print(f"{name:12s} n={n:6d} hit_rate={hit_rate:.0%} "
              f"per_patent={per_patent:.2f}s -> {seconds / 3600:.1f}h")

    n_all = sum(n for n, _ in BUCKETS.values())
    print()
    print("FULL asserters-only run (%d), ODP for everything: %.1f hours (%.1f days)"
          % (n_all, total / 3600, total / 3600 / 24))
    print("FULL run, skip ODP for pre-1999 (route straight to BigQuery): %.1f hours (%.1f days)"
          % (skip_pre1999 / 3600, skip_pre1999 / 3600 / 24))
    print()
    print("RANDOM-SAMPLE-SCOPED subset (~%d patents, same era mix assumed): %.1f hours"
          % (RANDOM_SAMPLE_SCOPE, total * (RANDOM_SAMPLE_SCOPE / n_all) / 3600))


if __name__ == "__main__":
    main()
