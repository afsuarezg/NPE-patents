"""
Locate a batch/output/summary.csv that actually has the inventors/applicants
columns (added in commit 1fbc7e3).

Why this is needed: those columns landed on the `main` branch inside the git
worktree `.claude/worktrees/lexical-puzzling-token`, while the primary checkout
may still be sitting on an older branch whose summary.csv predates them. Reading
the wrong one yields silently-blank inventor/applicant fields rather than an
error, so we check for the column explicitly instead of trusting a fixed path.
"""

import csv
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent

CANDIDATES = [
    REPO_ROOT / "batch" / "output" / "summary.csv",
    REPO_ROOT / ".claude" / "worktrees" / "lexical-puzzling-token" / "batch" / "output" / "summary.csv",
]


def has_new_columns(path: Path) -> bool:
    try:
        with open(path, newline="", encoding="utf-8-sig") as f:
            header = next(csv.reader(f), [])
        return "inventors" in header and "applicants" in header
    except OSError:
        return False


def resolve_summary(require_new_columns: bool = True) -> Path:
    """First candidate carrying the new schema.

    When ``require_new_columns`` is set and no candidate has them, this REFUSES
    to fall back to the older file: callers that write inventor/applicant data
    would otherwise overwrite a good deliverable with silently-blank columns.
    Callers that only need the patent-number column pass False.
    """
    existing = [p for p in CANDIDATES if p.exists()]
    if not existing:
        raise SystemExit(
            "ERROR: no summary.csv found. Looked in:\n  "
            + "\n  ".join(str(p) for p in CANDIDATES))

    for p in existing:
        if has_new_columns(p):
            return p

    if require_new_columns:
        raise SystemExit(
            "ERROR: no summary.csv has the inventors/applicants columns "
            "(added in commit 1fbc7e3).\n"
            "Refusing to run — this would write blank columns over the existing\n"
            "deliverable. Check out branch `main` in the primary checkout, then retry.\n"
            "Checked:\n  " + "\n  ".join(str(p) for p in existing))
    return existing[0]
