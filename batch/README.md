# Batch USPTO Extraction

`extract.py` pulls USPTO data for every patent **grant number** in a CSV
(default `../patentlist.csv`, column `patent_id`) by reusing the `USPTOClient`
in the repo root. It is built to run for hours and survive interruptions.

## Prerequisites

1. Python 3.11+ with the repo's dependencies installed (`pip install -r ../requirements.txt`).
2. A USPTO API key. Create a `.env` file at the **repo root** (not here):
   ```
   USPTO_API_KEY=your_actual_api_key_here
   ```
   Get one at https://data.uspto.gov/ (requires ID.me verification).

## Usage

Run from the repo root (or anywhere — the script finds the repo root itself):

```bash
# 1. Resolution test — confirm the client resolves each patent KIND before a long run
python batch/extract.py --patents 5206244,D598183,RE36769,PP11995 --output-dir batch/_test

# 2. Small subset, then re-run to confirm resume works ("20 already done, 0 to do")
python batch/extract.py --limit 20

# 3. Full run (~8-12 hrs, resumable). Ctrl-C any time; re-run to continue.
python batch/extract.py
```

### Flags

| Flag | Default | Purpose |
|---|---|---|
| `--input` | `patentlist.csv` | Input CSV (reads the `patent_id` column) |
| `--output-dir` | `batch/output` | Where checkpoints + summaries are written |
| `--mode` | `complete` | `standard` / `full` / `complete` (all cost the same 2 API calls) |
| `--delay` | `1.5` | Seconds between requests; raise to `2.0` if you see 429s |
| `--timeout` | `30` | Per-request socket timeout (the client sets none) |
| `--limit` | — | Process only the first N unique patents (testing) |
| `--patents` | — | Comma-separated numbers instead of the CSV |
| `--retry-not-found` | off | Also re-attempt patents previously marked `.notfound` |
| `--rebuild-summary` | off | Rebuild `summary.csv` from cached `reports/*.json` (no API key, no API calls) and exit |

## Output layout (`batch/output/`, gitignored)

```
reports/<patent>.json       full Complete report per patent  (success → skipped on rerun)
reports/<patent>.notfound   empty marker: 404 / no data      (skipped on rerun)
summary.csv                 slim one-row-per-patent view (the study topics below)
errors.csv                  transient failures (NOT skipped → retried next run)
run.log                     progress, rate, ETA, final counts
```

### What is stored

The **full Complete report** is saved verbatim to `reports/<patent>.json` and kept as
a raw cache — nothing from the API is thrown away. The curated **`summary.csv`** is
intentionally narrow: three identity/join keys plus the study topics below.

`summary.csv` columns:

| Column | Meaning |
|---|---|
| `input_patent_number` | the number as listed in the input CSV |
| `patent_number` | patent number the API returned (join key; drives the `ok-mismatch` check) |
| `application_number` | resolved USPTO application number (join key) |
| `inventors` | `;`-joined inventor full name(s), in API order |
| `applicants` | `;`-joined applicant full name(s), in API order |
| `original_assignees` | `;`-joined assignee name(s) on the **earliest recorded assignment**, falling back to the applicant when no assignment is recorded |
| `assignee_type` | `organization` / `individual` / `mixed` / `unknown`, derived from the assignee name(s) by a keyword + "LAST, FIRST" heuristic |
| `cpc_subclass` | `;`-joined distinct CPC subclasses (first 4 chars of each symbol, e.g. `A61K`) |
| `art_unit` | group art unit number (e.g. `1621`) |
| `status` | `ok` / `ok-mismatch` / `not_found` |
| `source` | `USPTO` / `BigQuery` / blank (`not_found`) — see the BigQuery recovery section below |

Because the full JSON is retained, the summary can be re-derived at any time with
`--rebuild-summary` (zero API calls) if the columns or a derivation change — no re-fetch
needed. Citations are **not** included: the ODP applications endpoint returns no citation
data.

## How resume works

Every patent is checkpointed to its own file. On startup the runner scans
`reports/` and skips anything already resolved. **Successes and confirmed
"not found" are skipped; transient errors are not** — so 404s aren't retried
forever, but timeouts / 5xx / network blips are automatically retried the next
time you run the same command.

## Prefix caveat (D / RE / PP) — read before the full run

Design (`D…`), reissue (`RE…`), and plant (`PP…`) numbers — ~8.4% of the list
(784 `D`, 49 `RE`, 18 `PP`) — are queried **exactly as listed**, with no
transformation. The runner deliberately does *not* strip prefixes: `D598183`
→ `598183` would ask for a *different, real* utility patent and silently return
wrong data. So a prefixed number either resolves as-is or is honestly marked
`not_found`.

As a safety net, every hit is checked: if the API returns a different patent
number than requested, the row is flagged `ok-mismatch` in `summary.csv` (not
silently accepted).

**The resolution test (step 1) exists to learn the real ODP stored format.**
Run it first and inspect the `D`/`RE`/`PP` outcomes:
- If they resolve as-is → nothing more to do.
- If they all come back `not_found` → the format differs (likely zero-padding
  like `D0598183`, not prefix-stripping). Design the correct normalization from
  those real 404s and add it in `fetch_report()` as a new `resolved_form` value.

**Confirmed at scale (2026-08-05):** a stratified 200-patent test batch from a
different, prefix-heavier population (the asserters litigation file, ~11% D/RE/PP)
resolved 15/16 `D` and 3/4 `RE` numbers **as-listed, no transformation needed**
(overall not-found rate for prefixed numbers: ~9%, in line with the non-prefixed
2006+ miss rate — not a systematically different failure mode). Prefix handling
needs no further work.

## Recovering `not_found` patents via Google Patents (BigQuery)

The ODP application endpoint only covers ~76% of the list — pre-2006 grants are
largely absent, so ~2,431 patents end up `not_found`. Those patents *are* in the
**Google Patents Public Data** table `patents-public-data.patents.publications`
(all patent types, back decades, with original assignee, CPC — retroactively
applied to pre-2013 patents — USPC, art unit, and dates).

`from_bigquery.py` recovers them in two steps, needing **no Google credentials
and no extra dependency** — just the free BigQuery *sandbox* (a Google login, no
billing). It reuses `extract.py`'s topic derivations and summary rebuild verbatim.

```bash
# 1. Validate on a diverse 20-patent sample FIRST (field fill rates for old
#    patents are not guaranteed — see caveats).
python batch/from_bigquery.py emit-sql --sample 20
#    -> run batch/output/gpat_query_sample.sql in the BigQuery sandbox console
#       (console.cloud.google.com/bigquery), then "Download > CSV"
python batch/from_bigquery.py ingest --results ~/Downloads/sample.csv
#    inspect batch/output/recovered_from_gpat.csv

# 2. Full run
python batch/from_bigquery.py emit-sql                       # -> gpat_query.sql
#    run it in the console, Download > CSV
python batch/from_bigquery.py ingest --results ~/Downloads/results.csv
python batch/from_bigquery.py ingest --results results.csv --merge   # fold into summary.csv
```

Outputs (all gitignored under `output/`):
- `gpat_query.sql` / `gpat_query_sample.sql` — the query, with the target numbers
  inlined. Every repeated field is flattened with `ARRAY_TO_STRING` so the result
  exports cleanly to CSV; matching is on a normalized key (prefix + zero-stripped
  digits) computed identically in SQL and Python, so `D0343281` ↔ `D343281`.
- `recovered_from_gpat.csv` — same schema as `summary.csv`; recovered
  rows carry `status = ok-gpat`, unrecovered stay `not_found`. Recovered
  columns: `inventors`, `original_assignees`, CPC, art unit, dates.
  **`applicants` is always blank** — Google Patents has no applicant field, and
  for the pre-2006 grants this recovers, an applicant distinct from the inventor
  mostly does not exist (that concept begins with the AIA, 2012-09-16).
- `gpat_still_missing.csv` — the patents BigQuery didn't return (includes the ~3
  invalid input numbers, e.g. `10096099`, that aren't real granted patents).

`--merge` writes `reports/<pn>.json` (`_status = ok-gpat`), removes the matching
`.notfound` marker so `--rebuild-summary` emits one row (not two), and regenerates
`summary.csv`. Provenance stays visible via the `ok-gpat` status.

`--merge` **overwrites the git-tracked `summary.csv` and deletes `.notfound`
markers** — commit or stash `summary.csv` first (`git add -A && git commit`) so a
bad merge is one `git checkout -- batch/output/summary.csv` away. It is off by
default; review `recovered_from_gpat.csv` before merging.

> **The 2,431 patents already recovered here predate the `inventor` column.**
> Their cached `reports/*.json` came from an export that never had it, so
> `--rebuild-summary` will not backfill their inventors. Re-run the query and
> re-ingest if those are wanted.

**Caveats (why validate on a sample first):**
- The original `assignee` string can be sparse for old patents; the script falls
  back to `assignee_harmonized` (more complete, but normalized/upper-cased — the
  org-vs-individual heuristic still applies).
- CPC on pre-2013 patents is a retroactive back-conversion (available; accuracy
  "unproven" per USPTO). `uspc` is captured in the report JSON as a cross-check.
- `art_unit` fill for the 1993–2006 era is unverified until you run the sample.
- Cost is driven by the columns selected (all bibliographic), not the row filter;
  a dry run in the console confirms it's within the free 1 TB/month tier.
