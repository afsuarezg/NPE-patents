#!/usr/bin/env python3
"""
Enrich a patent list with inventors, applicants, and assignees — self-contained.

One command takes a list of patent numbers and produces a flat results CSV:

    python excel-enriching/scripts/run_enrichment.py \\
        --patents-file excel-enriching/test_sample_200.txt \\
        --output excel-enriching/test_batch_200_results.csv

**Everything this pipeline extracts stays inside excel-enriching/output/.**
Nothing is ever written to batch/output/ — that is the whole point of this
module. Code, by contrast, is shared freely: the USPTO fetch, every topic
derivation, and the BigQuery recovery are imported from batch/extract.py and
batch/from_bigquery.py rather than reimplemented. Both of those already take an
``--output-dir``, so isolation needs no change to either.

Stages (each idempotent — rerun the same command to resume):

  1. read input    comma-separated .txt, or a CSV with a patent_id column
  2. seed          copy any patent already cached in batch/output/reports/ into
                   this pipeline's cache. Read-only against batch/; costs no API
                   calls. Disable with --no-seed.
  3. fetch         USPTO ODP, via extract.main(--output-dir <local>)
  4. misses        write output/not_found.csv from the local summary
  5. BigQuery      emit output/gpat_query.sql for the misses, then stop and ask
                   you to run it (see below). --skip-bigquery bypasses this.
  6. build         join the input list against the local summary -> results CSV

BigQuery is deliberately manual: querying Google Patents Public Data needs no
credentials and no extra dependency if you run the generated SQL in the free
BigQuery sandbox console yourself. So when patents are missing, this exits with
code 10 and prints the exact command to resume with once you have downloaded
the results CSV:

    python excel-enriching/scripts/run_enrichment.py \\
        --patents-file <same list> --resume-bigquery --results ~/Downloads/results.csv

Exit codes: 0 complete · 10 awaiting a BigQuery run · 2 error.
"""

from __future__ import annotations

import argparse
import csv
import logging
import re
import shutil
import sys
from pathlib import Path

from _paths import (BATCH_REPORTS, EXCEL_DIR, OUTPUT_DIR, load_summary)

# batch/ holds the fetch + recovery implementations we reuse wholesale.
BATCH_DIR = EXCEL_DIR.parent / "batch"
sys.path.insert(0, str(BATCH_DIR))

import extract          # noqa: E402
import from_bigquery    # noqa: E402

import build_results    # noqa: E402  (local module; imported after path setup)

EXIT_BIGQUERY_PENDING = 10
BQ_CONSOLE = "https://console.cloud.google.com/bigquery"


# ----------------------------------------------------------------------
# Input
# ----------------------------------------------------------------------
# Column names that hold patent numbers, in preference order.
PATENT_COLUMNS = ("patent_id", "patents", "patent_number", "patent_no", "patent")

# One cell may list several patents. The asserters export uses "; " throughout;
# comma and pipe are accepted defensively. Whitespace alone is NOT a separator —
# it would split nothing here and risks mangling an unexpected format.
CELL_SEPARATORS = re.compile(r"[;,|]+")

# Utility numbers plus the design/reissue/plant/statutory prefixes USPTO issues.
PATENT_TOKEN = re.compile(r"^(?:D|RE|PP|AI|RX|H|T|X)?\d+$", re.IGNORECASE)


def _patent_column(header: list[str] | None, override: str | None) -> int:
    """Index of the column holding patent numbers.

    extract.read_patent_ids() defaults to the second column when it finds no
    ``patent_id`` header. That is right for patentlist.csv and badly wrong for
    the asserters export, whose second column is ``lmi_case_id`` — it would
    silently feed case IDs to the API. So guess only when there is nothing to
    guess wrong: a recognised name, or a single column. Otherwise say so.
    """
    if not header:
        raise SystemExit("ERROR: input CSV has no header row. Use a .txt list instead.")
    lowered = [h.strip().lower() for h in header]
    if override:
        if override.strip().lower() not in lowered:
            raise SystemExit(f"ERROR: column {override!r} not in this CSV. "
                             f"Columns: {', '.join(header)}")
        return lowered.index(override.strip().lower())
    for name in PATENT_COLUMNS:
        if name in lowered:
            return lowered.index(name)
    if len(header) == 1:
        return 0
    raise SystemExit(
        f"ERROR: no patent-number column found. Columns: {', '.join(header)}\n"
        f"Expected one of: {', '.join(PATENT_COLUMNS)}. "
        "Pass --patent-column <name> to choose explicitly.")


def read_input(path: Path, patent_column: str | None = None) -> list[str]:
    """Patent numbers from a CSV or a plain text list.

    Cells holding several patents are exploded: the asserters export packs them
    as ``"4446893; 4450876; 4450893"`` in one ``patents`` cell, so reading the
    cell verbatim would send that whole string to the API as a single number.
    120,328 such rows flatten to ~72,500 distinct patents.

    Tokens that do not look like patent numbers are passed through unchanged but
    reported, matching extract.py's policy of querying exactly what was listed
    and marking the result honestly rather than guessing at a transformation.
    """
    if not path.exists():
        raise SystemExit(f"ERROR: input file not found: {path}")

    cells: list[str] = []
    if path.suffix.lower() == ".csv":
        with open(path, newline="", encoding="utf-8-sig") as f:
            reader = csv.reader(f)
            col = _patent_column(next(reader, None), patent_column)
            cells = [row[col] for row in reader if len(row) > col and row[col].strip()]
    else:
        # A plain list has no structure to mangle, so whitespace counts as a
        # separator here (it does not for CSV cells). Handles one long
        # comma-separated line as in test_sample_200.txt, and newline lists.
        cells = [t for t in re.split(r"\s+", path.read_text()) if t]

    tokens: list[str] = []
    for cell in cells:
        tokens.extend(t.strip() for t in CELL_SEPARATORS.split(cell) if t.strip())

    ids = extract.dedupe_preserve_order(tokens)
    if not ids:
        raise SystemExit(f"ERROR: no patent numbers found in {path}")

    if len(tokens) != len(cells):
        print(f"[input] {len(cells):,} cell(s) -> {len(tokens):,} token(s) "
              f"-> {len(ids):,} unique")

    odd = [t for t in ids if not PATENT_TOKEN.match(t)]
    if odd:
        shown = ", ".join(odd[:5])
        more = f" (+{len(odd) - 5} more)" if len(odd) > 5 else ""
        print(f"[input] WARNING: {len(odd)} token(s) do not look like patent "
              f"numbers and will almost certainly come back not_found: "
              f"{shown}{more}")
    return ids


# ----------------------------------------------------------------------
# Stages
# ----------------------------------------------------------------------
def seed_from_cache(patents: list[str], src: Path, dst: Path) -> int:
    """Copy already-fetched reports for ``patents`` from another cache.

    Pure cache warm-up: ``extract.scan_done()`` then skips those patents, so a
    list overlapping an earlier run costs no API calls. Copies both ``.json``
    (hits) and ``.notfound`` (confirmed misses) so misses are not re-queried
    either. The source is only ever read.
    """
    if not src.exists():
        return 0
    dst.mkdir(parents=True, exist_ok=True)
    copied = 0
    for pn in patents:
        safe = pn.replace("/", "_")
        for suffix in (".json", ".notfound"):
            s, d = src / f"{safe}{suffix}", dst / f"{safe}{suffix}"
            if s.exists() and not d.exists():
                shutil.copy2(s, d)
                copied += 1
    return copied


def stage_fetch(patents: list[str], output_dir: Path,
                delay: float, timeout: float, mode: str) -> int:
    """Fetch whatever is not cached yet, then leave summary.csv rebuilt.

    Work out ``todo`` here rather than handing the whole list to extract.main():
    it demands a USPTO_API_KEY before it computes what is left to do, so a fully
    cached list would fail for want of a key it never needs. When nothing is
    outstanding we take its --rebuild-summary path, which touches no network.
    """
    reports_dir = output_dir / "reports"
    done = extract.scan_done(reports_dir, include_notfound=True)
    todo = [p for p in patents if p not in done]

    if not todo:
        print(f"[fetch] all {len(patents)} patent(s) already cached — "
              "rebuilding summary, no API calls.")
        return extract.main(["--rebuild-summary", "--output-dir", str(output_dir)])

    print(f"[fetch] {len(patents) - len(todo)} cached, {len(todo)} to fetch "
          f"(~{len(todo) * 2 * delay / 60:.0f} min at delay={delay}s).")
    return extract.main([
        "--patents", ",".join(todo),
        "--output-dir", str(output_dir),
        "--delay", str(delay),
        "--timeout", str(timeout),
        "--mode", mode,
    ])


def stage_collect_misses(patents: list[str], output_dir: Path) -> list[str]:
    """Write output/not_found.csv — the patents ODP had nothing for.

    Nothing in the repo wrote this file before; the one in batch/output/ was
    produced ad hoc. It is from_bigquery's default input, so generating it here
    is what makes the recovery step a pipeline stage rather than a manual chore.
    """
    summary = load_summary(output_dir / "summary.csv")
    misses = [pn for pn in patents if summary.get(pn, {}).get("status") == "not_found"]
    path = output_dir / "not_found.csv"
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["input_patent_number"])
        w.writerows([[pn] for pn in misses])
    print(f"[misses] {len(misses)}/{len(patents)} not found in ODP -> {path}")
    return misses


def stage_emit_sql(output_dir: Path, sample: int | None) -> Path:
    """Generate the BigQuery SQL for the misses (reuses from_bigquery verbatim)."""
    args = argparse.Namespace(
        input=str(output_dir / "not_found.csv"),
        output_dir=str(output_dir),
        out=None,
        sample=sample,
    )
    # Mute its INFO chatter: it signs off by telling you to resume with
    # `batch/from_bigquery.py ingest`, which would write into batch/output/ and
    # undo the isolation. Print our own instructions instead. WARNING keeps
    # real errors visible.
    level = from_bigquery.logger.level
    from_bigquery.logger.setLevel(logging.WARNING)
    try:
        if from_bigquery.cmd_emit_sql(args) != 0:
            raise SystemExit("ERROR: could not generate the BigQuery SQL.")
    finally:
        from_bigquery.logger.setLevel(level)
    return output_dir / ("gpat_query_sample.sql" if sample else "gpat_query.sql")


def stage_ingest(results: Path, output_dir: Path) -> int:
    """Fold a downloaded BigQuery results CSV into the local cache and summary.

    ``merge=True`` writes reports/<pn>.json with _status = ok-gpat, drops the
    matching .notfound marker, and rebuilds summary.csv — all inside output_dir.
    """
    not_found = output_dir / "not_found.csv"
    if not not_found.exists():
        raise SystemExit(
            f"ERROR: {not_found} is missing — it records which patents the SQL "
            "targeted.\nRun without --resume-bigquery first to regenerate it.")
    if not results.exists():
        raise SystemExit(f"ERROR: results CSV not found: {results}")
    args = argparse.Namespace(
        input=str(not_found),
        results=str(results),
        output_dir=str(output_dir),
        merge=True,
    )
    return from_bigquery.cmd_ingest(args)


def _script_path() -> str:
    """This script's path as the user would type it — the resume command has to
    be copy-pasteable, so a bare filename will not do."""
    script = Path(__file__).resolve()
    try:
        return str(script.relative_to(Path.cwd()))
    except ValueError:
        return str(script)


def print_bigquery_instructions(sql_path: Path, n: int, argv_hint: str) -> None:
    print()
    print("=" * 72)
    print(f"  ACTION NEEDED — {n} patent(s) missing from the USPTO ODP API.")
    print("=" * 72)
    print(f"  1. Open {BQ_CONSOLE}")
    print(f"  2. Paste and run:  {sql_path}")
    print("  3. Download > CSV")
    print("  4. Resume with:")
    print()
    print(f"       {argv_hint}")
    print()
    print("  The sandbox is free and needs no billing — just a Google login.")
    print("=" * 72)


# ----------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------
def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Enrich a patent list with inventors/applicants/assignees.",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--patents-file", required=True,
                   help="A .txt list, or a CSV with a patent-number column. "
                        "Cells holding several patents are split automatically.")
    p.add_argument("--patent-column", default=None, metavar="NAME",
                   help="CSV column holding the patent numbers. Default: the "
                        f"first of {', '.join(PATENT_COLUMNS)} that is present.")
    p.add_argument("--limit", type=int, default=None, metavar="N",
                   help="Process only the first N unique patents, in input "
                        "order. Useful for a bounded trial run.")
    p.add_argument("--output", default=None,
                   help="Results CSV. Default: excel-enriching/<input-stem>_results.csv")
    p.add_argument("--output-dir", default=str(OUTPUT_DIR),
                   help=f"Where extracted data goes. Default: {OUTPUT_DIR}")
    p.add_argument("--no-seed", action="store_true",
                   help="Do not warm the cache from batch/output/reports/.")
    p.add_argument("--seed-from", default=str(BATCH_REPORTS),
                   help=f"Cache to seed from (read-only). Default: {BATCH_REPORTS}")
    p.add_argument("--skip-bigquery", action="store_true",
                   help="Do not generate recovery SQL for the misses.")
    p.add_argument("--bigquery-sample", type=int, default=None, metavar="N",
                   help="Emit SQL for a diverse N-patent validation subset first.")
    p.add_argument("--resume-bigquery", action="store_true",
                   help="Ingest a downloaded BigQuery results CSV (needs --results).")
    p.add_argument("--results", default=None,
                   help="The CSV downloaded from the BigQuery console.")
    p.add_argument("--mode", choices=["standard", "full", "complete"], default="complete")
    p.add_argument("--delay", type=float, default=1.5,
                   help="Seconds between USPTO requests. Default: 1.5")
    p.add_argument("--timeout", type=float, default=30.0)
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    # extract.main() configures this itself, but the BigQuery ingest path never
    # calls it — without a handler its "Recovered N/M" summary vanishes.
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.StreamHandler(sys.stdout)])

    patents_file = Path(args.patents_file).resolve()
    output_dir = Path(args.output_dir)
    output = Path(args.output) if args.output else \
        EXCEL_DIR / f"{patents_file.stem}_results.csv"

    patents = read_input(patents_file, args.patent_column)
    if args.limit is not None:
        # Slice here, not in extract: every later stage (misses, BigQuery, the
        # results CSV) must see the same list, or the deliverable would demand
        # summary rows for patents that were never fetched.
        patents = patents[:args.limit]
        print(f"[input] --limit {args.limit}: taking the first {len(patents):,}")
    print(f"[input] {len(patents):,} unique patent(s) from {patents_file.name}")
    print(f"[data]  everything extracted stays in {output_dir}")

    pending = False

    if args.resume_bigquery:
        if not args.results:
            raise SystemExit("ERROR: --resume-bigquery requires --results <downloaded.csv>")
        if stage_ingest(Path(args.results).expanduser(), output_dir) != 0:
            return 2
    else:
        if not args.no_seed:
            n = seed_from_cache(patents, Path(args.seed_from), output_dir / "reports")
            print(f"[seed]  copied {n} cached report file(s) from {args.seed_from}")
        if stage_fetch(patents, output_dir, args.delay, args.timeout, args.mode) != 0:
            return 2

        misses = stage_collect_misses(patents, output_dir)
        if misses and not args.skip_bigquery:
            sql = stage_emit_sql(output_dir, args.bigquery_sample)
            hint = (f"{sys.executable} {_script_path()} "
                    f"--patents-file {args.patents_file} "
                    f"--resume-bigquery --results ~/Downloads/results.csv")
            if args.output:
                hint += f" --output {args.output}"
            if args.output_dir != str(OUTPUT_DIR):
                hint += f" --output-dir {args.output_dir}"
            print_bigquery_instructions(sql, args.bigquery_sample or len(misses), hint)
            pending = True

    # Always build: a USPTO-only pass should still leave a usable CSV.
    rows = build_results.build(patents, output, output_dir / "summary.csv")
    print()
    build_results.report(rows, output, output_dir / "summary.csv")

    if pending:
        print(f"\nExit {EXIT_BIGQUERY_PENDING}: results written, "
              "but BigQuery recovery is still outstanding (see above).")
        return EXIT_BIGQUERY_PENDING
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
