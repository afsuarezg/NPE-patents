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

## Output layout (`batch/output/`, gitignored)

```
reports/<patent>.json       one Complete report per patent  (success → skipped on rerun)
reports/<patent>.notfound   empty marker: 404 / no data      (skipped on rerun)
summary.csv                 flat one-row-per-patent summary
errors.csv                  transient failures (NOT skipped → retried next run)
run.log                     progress, rate, ETA, final counts
```

`summary.csv` columns: `input_patent_number, resolved_form, application_number,
patent_number, invention_title, filing_date, effective_filing_date, grant_date,
application_status, first_inventor_name, first_applicant_name, assignment_count,
status`.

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
