# excel-enriching — self-contained patent enrichment

Takes a list of patent numbers and produces a flat, Excel-ready CSV of
**inventors / applicants / assignees**, falling back to Google Patents
(BigQuery) for patents the USPTO API cannot resolve.

> **All data this pipeline extracts stays inside `excel-enriching/output/`.**
> Nothing is ever written to `batch/output/`. Code is shared freely — the USPTO
> fetch, every topic derivation, and the BigQuery recovery are imported from
> `batch/extract.py` and `batch/from_bigquery.py` rather than reimplemented.

## Quick start

```bash
/Users/andres/Documents/NPE/NPE-patents-1/.venv/bin/python3 \
    excel-enriching/scripts/run_enrichment.py \
    --patents-file excel-enriching/test_sample_200.txt \
    --output excel-enriching/test_batch_200_results.csv
```

Stages, all idempotent — rerun the same command to resume:

1. **read input** — a comma/newline-separated `.txt`, or a CSV with a `patent_id` column
2. **seed** — copy any patent already cached in `batch/output/reports/` into this
   pipeline's cache (read-only against `batch/`, costs no API calls). `--no-seed` disables.
3. **fetch** — USPTO ODP for whatever is left, into `output/`
4. **misses** — write `output/not_found.csv`
5. **BigQuery** — emit `output/gpat_query.sql` and stop (see below). `--skip-bigquery` bypasses.
6. **build** — join the input list against the local summary → results CSV

Exit codes: **0** complete · **10** awaiting a BigQuery run · **2** error.

### The BigQuery step is deliberately manual

Querying Google Patents Public Data needs no credentials and no extra
dependency *if you run the generated SQL yourself* in the free BigQuery sandbox.
So when patents are missing, the run exits **10** and prints exactly what to do:

1. Open <https://console.cloud.google.com/bigquery> (free sandbox; a Google
   login, no billing)
2. Paste and run `excel-enriching/output/gpat_query.sql`
3. **Download > CSV**
4. Resume:

```bash
... run_enrichment.py --patents-file excel-enriching/test_sample_200.txt \
    --resume-bigquery --results ~/Downloads/results.csv \
    --output excel-enriching/test_batch_200_results.csv
```

Validate on a small diverse subset first with `--bigquery-sample 20` — field
fill rates for pre-2006 patents are not guaranteed.

**If the console errors on `p.inventor`** (that column has not been verified
against the live table), delete the two `inventor_orig` / `inventor_harm`
`ARRAY_TO_STRING` lines from the `.sql` and rerun. Ingest tolerates their
absence: inventors stay blank, everything else still recovers.

**Do not** resume with `batch/from_bigquery.py ingest`: that writes into
`batch/output/` and undoes the isolation. Always go through `run_enrichment.py`.

**Finish one list's BigQuery loop before starting another.** `output/` is a
shared cache and `output/not_found.csv` is rewritten on every run. Emitting SQL
for list A and then running list B before ingesting A's results would match A's
downloaded rows against B's target set — silently dropping recoveries, with no
warning. Pass `--output-dir` per list if you need to interleave them.

## Layout

| Path | What it is |
|---|---|
| `test_batch_200_results.csv` | **The deliverable.** One row per input patent: number, era bucket, status, application number, inventors, applicants, assignees. Opens directly in Excel. |
| `test_sample_200.txt` | The exact 200 patent numbers probed. **Authoritative** — see the reproducibility caveat below. |
| `raw_test_batch_run.log` | Verbatim log of the original 2026-08-05 run. Historical record; no longer read by any script. |
| `output/` | Everything extracted. Gitignored except `summary.csv`, mirroring `batch/output/`. |
| `output/reports/<pn>.json\|.notfound` | Per-patent cache — authoritative, and what makes reruns free. |
| `output/summary.csv` | This pipeline's own summary. **Not** `batch/output/summary.csv`. |
| `output/not_found.csv` | Patents ODP had nothing for; the input to the BigQuery step. |
| `scripts/` | See below. |

### `status` values in the deliverable

| Value | Meaning |
|---|---|
| `ok` | Resolved by the USPTO ODP API |
| `ok-mismatch` | Resolved, but the API returned a *different* number — review it |
| `ok-gpat` | Recovered from Google Patents via BigQuery |
| `not_found` | Neither source had it |

## Headline result (2026-08-05 probe)

200 patents → **100 resolved, 100 not found**, almost entirely explained by era:

| Era bucket | Hits | Not-found rate |
|---|---|---|
| pre-1999 (`<6,000,000`) | 0 / 60 | **100%** |
| 1999–2006 (`6.0M–7.0M`) | 25 / 60 | 58% |
| 2006+ (`≥7,000,000`) | 57 / 60 | **5%** |
| prefixed `D…` (design) | 15 / 16 | 6% |
| prefixed `RE…` (reissue) | 3 / 4 | 25% |

1. **ODP has essentially no coverage before 1999.** Those patents need the
   BigQuery path — querying ODP for them is wasted time.
2. **`D…` / `RE…` numbers resolve as-listed.** The prefix-normalization concern
   in `batch/extract.py`'s `fetch_report()` docstring is a non-issue.

### Why `applicants` is so often blank

`applicants` is populated for only **29 of the 100 hits**, all of them 2006+.
This is not a bug: the "applicant" as an entity distinct from the inventor was
introduced by the America Invents Act, for applications filed on or after
**2012-09-16**. Older filings have no applicant record.

**BigQuery cannot fill this gap either** — Google Patents has no applicant
field, so `ok-gpat` rows always have a blank `applicants`. They *do* carry
`inventors` and `assignees`. Since nearly every miss is a pre-2006 grant, this
costs almost nothing in practice.

## `scripts/`

| Script | Purpose |
|---|---|
| **`run_enrichment.py`** | **The entry point.** Orchestrates all six stages above. |
| `build_results.py` | Builds the results CSV from the local summary. Shared by the orchestrator and step 6. |
| `_paths.py` | Paths, plus `load_summary()` — which **fails loudly** if any input patent lacks a row. |
| `01_analyze_asserters.py` | Scope the job: unique tokens, era histogram, prefix breakdown, overlap with `patentlist.csv`. |
| `02_sample_subset.py` | Size the master file's `included in random sample` subset. Reads the master export outside the repo. |
| `03_build_test_sample.py` | Build a stratified probe set, excluding patents already cached in `batch/`. |
| `04_analyze_test_results.py` | Parse the original run log into the era/prefix table above. |
| `05_timing_analysis.py` | Convert observed timings into an estimate for the remaining fetch. |
| `06_build_results_csv.py` | Thin wrapper: rebuild `test_batch_200_results.csv` from data already in `output/`. |

### Why step 6 no longer reads the run log

It used to derive each patent's status by pairing lines in
`raw_test_batch_run.log`, then look the patent up in the shared summary with
`dict.get(pn, {})`. Three things were wrong with that, all now fixed by reading
the local summary directly:

- its length assertion counted outcomes rather than checking membership, so a
  wrong number in the log passed it and died later with a `KeyError`;
- a patent missing from the summary produced a **silently blank** row while the
  printed totals still looked healthy;
- gating the lookup on the log-derived status would have **discarded
  BigQuery-recovered data**, since the log still says `not_found`.

A missing summary row is now a hard error naming the patents.

### ⚠️ Reproducibility caveat on `03_build_test_sample.py`

The original sampling drew from an unordered `set`, whose iteration order
changes between processes, so **a re-run produces a different 200 patents** even
with the fixed seed. A `sorted()` has since been added, and the script writes to
`test_sample_200_regenerated.txt` rather than overwriting the authoritative
list. A re-run now yields zero overlap with the original 200 — it excludes
already-fetched patents, and these are all cached.

**`test_sample_200.txt` is the record of what was actually fetched.**

## Related, living elsewhere

| Path | What |
|---|---|
| `batch/` | The other pipeline: `patentlist.csv` → `batch/output/`. Untouched by this one. |
| `batch/enrich_asserters.py` | Joins inventors/applicants/assignees onto the asserters file. |
| `asserters-...-restricted-data-enriched.csv` | The enriched litigation file (120,328 rows). Gitignored — licensed data. |

## What's next

Of the ~72,496 unique patents in the asserters file, **~71,183 are still
unfetched** (1,312 overlapped `patentlist.csv`, plus these 200). Measured
estimates:

- Full remaining set via ODP: **~58 h (~2.4 days)**
- Routing pre-1999 straight to BigQuery: **~53 h**
- `included in random sample` subset only (~22,281): **~18 h**
- 2006+ bucket only (fastest payoff, 95% hit rate): **~35 h**

Roughly half of whatever is fetched will need the BigQuery pass afterwards —
the pipeline's normal two-step design, not extra overhead.
