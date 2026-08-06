# Test-batch results & session analysis code

Artifacts from the 2026-08-05 session that added USPTO **inventor / applicant /
assignee** data to the asserters litigation file.

This folder is the **inspection copy** of a 200-patent probe run — a measurement
of how much of the asserters patent population USPTO's ODP API can actually
resolve, run before committing to a multi-day full fetch.

> ⚠️ This folder is **not** currently covered by `.gitignore`. Everything in it
> is patent numbers + public USPTO bibliographic data (no `case_node_id` /
> `lmi_case_id` litigation linkage), so it is not licensed data — but it is also
> not yet protected from an accidental `git add`.

---

## Files

| File | What it is |
|---|---|
| `test_batch_200_results.csv` | **The main deliverable.** One row per test-batch patent (200 rows): patent number, era bucket, ok/not_found, and for hits the application number, inventors, applicants, assignees. Opens directly in Excel. |
| `test_sample_200.txt` | The exact 200 patent numbers probed, comma-separated. **Authoritative** — see the reproducibility caveat below. |
| `raw_test_batch_run.log` | Verbatim log of the actual run (every search / fetch / NOT FOUND line, timestamped). Ground truth behind everything else here. |
| `scripts/` | The analysis code written during the session (see below). |

## Headline result

200 patents probed → **100 resolved, 100 not found**. The split is almost
entirely explained by grant era:

| Era bucket | Hits | Not-found rate |
|---|---|---|
| pre-1999 (`<6,000,000`) | 0 / 60 | **100%** |
| 1999–2006 (`6.0M–7.0M`) | 25 / 60 | 58% |
| 2006+ (`≥7,000,000`) | 57 / 60 | **5%** |
| prefixed `D…` (design) | 15 / 16 | 6% |
| prefixed `RE…` (reissue) | 3 / 4 | 25% |

Two findings worth carrying forward:

1. **ODP has essentially no coverage before 1999.** Those patents need the
   Google Patents / BigQuery recovery path (`batch/from_bigquery.py`) instead —
   querying ODP for them is wasted time.
2. **`D…` / `RE…` numbers resolve as-listed.** The prefix-normalization concern
   flagged in `batch/extract.py`'s `fetch_report()` docstring turned out to be a
   non-issue; no transformation is needed.

### Caveat on the `applicants` column

`applicants` is populated for only **29 of the 100 hits**, and *all* of them are
2006+ patents (24 of 57 in that bucket, plus 5 recent design/reissue grants).
It is empty for every pre-2006 hit. This is not a bug — the "applicant" as an
entity distinct from the inventor was introduced by the America Invents Act
(applications filed on/after 2012-09-16), so ODP has no applicant record for
older filings. For those, `inventors` (100/100 populated on hits) and
`assignees` (93/100) are the usable fields.

---

## `scripts/`

Numbered in the order they were actually used. All are read-only analyses
(no API calls) except that step 3 writes a sample file.

| Script | Purpose |
|---|---|
| `01_analyze_asserters.py` | Scope the job: unique patent tokens, era histogram, prefix breakdown, overlap with the already-fetched `patentlist.csv` set. |
| `02_sample_subset.py` | Size the master file's `included in random sample` subset (a possible narrower scope). Reads the master export outside the repo. |
| `03_build_test_sample.py` | Build the stratified 200-patent probe set, excluding already-cached patents. |
| `04_analyze_test_results.py` | Parse the run log into the era/prefix hit-miss table above. |
| `05_timing_analysis.py` | Convert observed hit/miss timings into a revised estimate for the remaining fetch. |
| `06_build_results_csv.py` | Build `test_batch_200_results.csv` from the sample list + run log + `summary.csv`. |
| `_summary_path.py` | Helper (not a step): locates a `summary.csv` that actually has the `inventors`/`applicants` columns — see below. |

Run any of them with the project venv:

```bash
/Users/andres/Documents/NPE/NPE-patents-1/.venv/bin/python3 \
    excel-enriching/scripts/04_analyze_test_results.py
```

### ⚠️ Reproducibility caveat on `03_build_test_sample.py`

The original sampling drew from an unordered Python `set`, whose string
iteration order changes between processes. **Re-running step 3 will therefore
produce a _different_ 200 patents**, even though the seed is fixed. A `sorted()`
has since been added so future runs are self-consistent, and the script now
writes to `test_sample_200_regenerated.txt` rather than overwriting the
authoritative list.

In fact a re-run now yields a set with **zero overlap** with the original 200 —
the script excludes already-fetched patents, and these 200 are now cached, so
they are all filtered out by design. (Verified 2026-08-05.)

**`test_sample_200.txt` and `raw_test_batch_run.log` are the record of what was
actually fetched.** Use those, not a re-run.

### ⚠️ Which `summary.csv` gets read

At the time of writing, the **primary checkout is on an older branch**
(`add-batch-extraction`), so its `batch/output/summary.csv` is the previous
9-column schema *without* `inventors` / `applicants`. The updated 11-column file
lives on the `main` branch inside the git worktree
`.claude/worktrees/lexical-puzzling-token/`.

Reading the wrong one produces **silently blank** inventor/applicant fields
rather than an error, so `_summary_path.py` checks candidate paths for the
column and picks the first that has it, printing which file it used. Steps 3 and
6 go through it.

Once the branch situation is resolved (the primary checkout updated to `main`),
the first candidate will be the right one and the worktree fallback becomes
unnecessary. If neither has the columns, the scripts warn instead of failing
quietly.

---

## Related files produced by the same session (living elsewhere)

These are the *real* deliverables — not duplicated here.

> 🔀 **The first three live on branch `main`, and the primary checkout is
> currently on `add-batch-extraction` (`00e6803`).** Until it is switched or
> merged to `main`, `batch/enrich_asserters.py` **does not exist** in the working
> tree and `batch/output/summary.csv` is still the old 9-column schema. The
> commits themselves are safe — branches live in the shared `.git`, so they
> survive removal of the worktree they were made in.

| Path | What |
|---|---|
| `batch/enrich_asserters.py` | New join script: attaches inventors/applicants/assignees to the asserters file. Committed (`e3de3d0`, branch `main`). |
| `batch/extract.py` | Extended `summary.csv` schema with `inventors` / `applicants`. Committed (`1fbc7e3`, branch `main`). |
| `batch/output/summary.csv` | Rebuilt with the new columns; 10,365 patents cached so far. Branch `main`. |
| `asserters-with-codes-extended-2026-08-03PDT20-57-17-restricted-data-enriched.csv` | The enriched litigation file (120,328 rows). Present in the working tree now; gitignored — licensed data. |

## Status / what's next

Of the ~72,496 unique patents referenced by the asserters file, **~71,183 have
not been fetched yet** (only 1,312 overlapped the earlier `patentlist.csv` run,
plus these 200). Estimated remaining time, from the measured timings:

- Full remaining set via ODP: **~58 h (~2.4 days)**
- Same, but routing pre-1999 straight to BigQuery: **~53 h (~2.2 days)**
- `included in random sample` subset only (~22,281 patents): **~18 h**
- 2006+ bucket only (fastest payoff, 95% hit rate): **~35 h**

Roughly half of whatever is fetched will still need the BigQuery recovery pass
afterwards — that is the pipeline's normal two-step design, not extra overhead.
