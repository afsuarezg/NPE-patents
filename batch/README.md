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
summary.csv                 slim one-row-per-patent view (the 4 study topics)
errors.csv                  transient failures (NOT skipped → retried next run)
run.log                     progress, rate, ETA, final counts
```

### What is stored

The **full Complete report** is saved verbatim to `reports/<patent>.json` and kept as
a raw cache — nothing from the API is thrown away. The curated **`summary.csv`** is
intentionally narrow: three identity/join keys plus the four study topics.

`summary.csv` columns:

| Column | Meaning |
|---|---|
| `input_patent_number` | the number as listed in the input CSV |
| `patent_number` | patent number the API returned (join key; drives the `ok-mismatch` check) |
| `application_number` | resolved USPTO application number (join key) |
| `original_assignees` | `;`-joined assignee name(s) on the **earliest recorded assignment**, falling back to the applicant when no assignment is recorded |
| `assignee_type` | `organization` / `individual` / `mixed` / `unknown`, derived from the assignee name(s) by a keyword + "LAST, FIRST" heuristic |
| `cpc_subclass` | `;`-joined distinct CPC subclasses (first 4 chars of each symbol, e.g. `A61K`) |
| `art_unit` | group art unit number (e.g. `1621`) |
| `status` | `ok` / `ok-mismatch` / `not_found` |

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
