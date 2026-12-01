"""Review user feedback and promote approved items into the example store.

The API only records feedback. Nothing reaches a prompt unless a human runs this script.

Usage (venv active):
    python scripts/promote_feedback.py --list
    python scripts/promote_feedback.py --review --approve <ID> [<ID> ...] --reject <ID> [<ID> ...]
    python scripts/promote_feedback.py --promote              # dry run (default)
    python scripts/promote_feedback.py --promote --write      # append accepted rows

--review writes to feedback.reviews.jsonl next to the feedback log; it never edits the log.
--promote needs the database (read-only role) only when at least one item is approved.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import sys
from pathlib import Path

from t2sql.core.config import DEFAULT_PROFILE_ID, PROFILE_ID_PATTERN, REPO_ROOT, Settings
from t2sql.core.profile import load_profile
from t2sql.dialects import get_dialect
from t2sql.feedback.heldout import heldout_gold_for
from t2sql.feedback.promote import promote, row_question
from t2sql.feedback.store import (
    DEFAULT_FEEDBACK_PATH,
    FeedbackError,
    append_lines,
    append_review,
    apply_reviews,
    read_feedback,
    read_reviews,
    reviews_path_for,
)
from t2sql.retrieval.dictionary import load_dictionary

EXAMPLES_B1 = REPO_ROOT / "data" / "training" / "examples_b1.jsonl"
EXAMPLES_FEEDBACK = REPO_ROOT / "data" / "training" / "examples_feedback.jsonl"


def _read_rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    rows: list[dict] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return rows


def _cmd_list(records, reviews) -> int:
    pending = [r for r in records if r.id not in reviews]
    print(f"{len(pending)} pending of {len(records)} feedback items")
    for n, rec in enumerate(pending, start=1):
        fix = "yes" if rec.corrected_sql else "no"
        head = f"{n:>3}. {rec.id}  {rec.ts}  {rec.verdict:<4}"
        print(f"{head}  profile={rec.profile_id}  correction={fix}")
        print(f"     Q: {rec.question}")
        print(f"     SQL: {rec.sql[:200]}")
        if rec.corrected_sql:
            print(f"     FIX: {rec.corrected_sql[:200]}")
        if rec.comment:
            print(f"     comment (untrusted): {rec.comment}")
    return 0


def _cmd_review(records, reviews_path: Path, approve: list[str], reject: list[str]) -> int:
    if not approve and not reject:
        print("--review needs --approve and/or --reject IDs", file=sys.stderr)
        return 2
    known = {r.id for r in records}
    both = set(approve) & set(reject)
    if both:
        print(f"an ID cannot be approved and rejected: {sorted(both)}", file=sys.stderr)
        return 2
    unknown = [i for i in approve + reject if i not in known]
    if unknown:
        print(f"unknown feedback IDs: {unknown}", file=sys.stderr)
        return 2
    for fid in approve:
        append_review(reviews_path, fid, "approve")
    for fid in reject:
        append_review(reviews_path, fid, "reject")
    print(f"recorded {len(approve)} approve and {len(reject)} reject in {reviews_path}")
    return 0


def _profile_file(profile_id: str) -> Path:
    return REPO_ROOT / "data" / "profiles" / f"{profile_id}.yaml"


def _examples_file(profile_id: str) -> Path:
    """saas keeps its existing file; every other profile gets its own, so rows never mix."""
    if profile_id == DEFAULT_PROFILE_ID:
        return EXAMPLES_FEEDBACK
    return REPO_ROOT / "data" / "training" / f"examples_feedback_{profile_id}.jsonl"


def _cmd_promote(records, reviews, feedback_path: Path, write: bool) -> int:
    from t2sql.validation.executor import run_guarded

    reviewed = apply_reviews(records, reviews)
    groups: dict[str, list] = {}
    for rec in reviewed:
        groups.setdefault(rec.profile_id, []).append(rec)

    # Every group is checked against its own profile's frozen held-out gold (heldout.py). A profile
    # with no configured gold is refused. The existing-question dedupe is saas only (its store).
    needs_db = any(r.reviewed for r in reviewed)
    if needs_db:
        import psycopg

        conn_cm = psycopg.connect(Settings.from_env().ro_dsn)
    else:
        conn_cm = contextlib.nullcontext(None)

    accepted_by_file: dict[Path, list[dict]] = {}
    rejected_all: list = []
    with conn_cm as conn:
        for pid in sorted(groups):
            group = groups[pid]
            if not PROFILE_ID_PATTERN.fullmatch(pid) or not _profile_file(pid).is_file():
                rejected_all += [(r, f"no profile data/profiles/{pid}.yaml") for r in group]
                continue
            held_out = heldout_gold_for(pid, root=REPO_ROOT)
            if held_out is None:
                reason = f"no held-out gold configured for profile {pid} (feedback/heldout.py)"
                rejected_all += [(r, reason) for r in group]
                continue
            profile = load_profile(_profile_file(pid))
            dictionary = load_dictionary(REPO_ROOT / profile.dictionary)
            dialect = get_dialect(profile.dialect)
            is_saas = pid == DEFAULT_PROFILE_ID
            existing = (
                _read_rows(EXAMPLES_B1) + _read_rows(EXAMPLES_FEEDBACK)
                if is_saas
                else _read_rows(_examples_file(pid))
            )
            runner = _no_db if conn is None else (lambda sql: run_guarded(conn, sql).rows)
            accepted, rejected = promote(
                group,
                dictionary,
                dialect,
                runner,
                held_out,
                existing,
                ref_now=profile.ref_now,
            )
            print(f"profile {pid}: {len(group)} item(s), ref_now {profile.ref_now.isoformat()}")
            accepted_by_file.setdefault(_examples_file(pid), []).extend(accepted)
            rejected_all.extend(rejected)

    for rec, reason in rejected_all:
        print(f"REJECTED {rec.id} [{rec.profile_id}]: {reason}")
    total = 0
    for rows in accepted_by_file.values():
        for row in rows:
            print(f"ACCEPTED {row['meta']['feedback_id']}: {row_question(row)}")
        total += len(rows)
    mode = "WRITE" if write else "DRY RUN"
    print(f"[{mode}] {total} accepted, {len(rejected_all)} rejected")
    if write:
        for path, rows in accepted_by_file.items():
            if not rows:
                continue
            n = append_lines(
                path,
                (json.dumps(r, ensure_ascii=False, separators=(",", ":")) for r in rows),
            )
            print(f"appended {n} rows to {path}")
    else:
        print("nothing written; re-run with --write to append accepted rows")
    return 0


def _no_db(sql: str):  # pragma: no cover - only reached when nothing is approved
    raise RuntimeError("database not needed: no approved items")


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--list", action="store_true", help="show pending feedback, numbered")
    mode.add_argument("--review", action="store_true", help="record approve/reject decisions")
    mode.add_argument(
        "--promote", action="store_true", help="promote approved items (dry run by default)"
    )
    parser.add_argument("--approve", nargs="*", default=[], metavar="ID")
    parser.add_argument("--reject", nargs="*", default=[], metavar="ID")
    writes = parser.add_mutually_exclusive_group()
    writes.add_argument("--dry-run", action="store_true", help="explicit form of the default")
    writes.add_argument("--write", action="store_true", help="with --promote, append accepted rows")
    parser.add_argument("--feedback", type=Path, default=DEFAULT_FEEDBACK_PATH)
    args = parser.parse_args()

    feedback_path: Path = args.feedback
    reviews_path = reviews_path_for(feedback_path)
    try:
        records, bad = read_feedback(feedback_path)
        if bad:
            print(
                f"note: {bad} malformed line(s) in the feedback log were skipped", file=sys.stderr
            )
        reviews = read_reviews(reviews_path)
        if args.list:
            return _cmd_list(records, reviews)
        if args.review:
            return _cmd_review(records, reviews_path, args.approve, args.reject)
        return _cmd_promote(records, reviews, feedback_path, write=args.write)
    except FeedbackError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
