"""Offline check: do the result-sanity flags separate right answers from wrong ones?

Dev split only.

Data limits (checked on eval/results/rag_b1_hybrid_ex3.json):
  * The run JSON does NOT store result rows. Per item it keeps `sql`, `stage`, `match`, `exec_ok`,
    `first_error`, `template`, `id` but not the rows or columns the query returned.
  * So this script re-runs each item's model SQL, read-only, through the same path as
    scripts/run_sql.py (guard_sql, then run_guarded on the read-only role) to recover the rows,
    then calls t2sql.validation.sanity.check_result. The question text comes from the golden file,
    matched by item id. The database is pinned, so the rows should match the run; the script does
    not verify that beyond the 'stage' cross-check.
  * Items that never executed (stage verify/guard, or exec errors) have no rows, so no flag can
    fire for them. They count as "not flagged" in the 2x2 table, which is the honest reading.
  * "Correct" = stage 'match' (the run's own execution-accuracy verdict). Dev only: items are
    kept when split_of(template) == "dev", the same rule as the golden split.

Usage (venv active, database running, no model server needed):
    python scripts/audit/eval_signal_sanity.py [--run FILE] [--golden-dir DIR] [--no-db]

--no-db prints only the run-side counts (no flags computed) for when the database is down.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from t2sql.core.config import REPO_ROOT
from t2sql.core.profile import load_profile
from t2sql.dialects import get_dialect
from t2sql.retrieval.dictionary import load_dictionary
from t2sql.validation.golden import load_all_golden
from t2sql.validation.guard import GuardViolation, guard_sql
from t2sql.validation.sanity import check_result
from t2sql.validation.splits import split_of

DEFAULT_RUN = REPO_ROOT / "eval" / "results" / "rag_b1_hybrid_ex3.json"
DEFAULT_GOLDEN = REPO_ROOT / "data" / "eval" / "golden"


def _load_dev_items(run_path: Path) -> list[dict[str, Any]]:
    data = json.loads(run_path.read_text(encoding="utf-8"))
    return [item for item in data["items"] if split_of(item["template"]) == "dev"]


def _is_correct(item: dict[str, Any]) -> bool:
    correct = item["stage"] == "match"
    if "match" in item and item["match"] is not None:
        assert bool(item["match"]) == correct, f"stage and match disagree for {item['id']}"
    return correct


def _execute_items(items: list[dict[str, Any]], golden: dict[str, Any]) -> dict[str, list]:
    """Return {item id: flags} for every item, re-running its model SQL read-only."""
    import psycopg

    from t2sql.core.config import Settings
    from t2sql.validation.executor import QueryTimeout, run_guarded

    profile = load_profile(REPO_ROOT / "data" / "profiles" / "saas.yaml")
    dictionary = load_dictionary(REPO_ROOT / profile.dictionary)
    dialect = get_dialect(profile.dialect)
    conn = psycopg.connect(Settings.from_env().ro_dsn)
    flags_by_id: dict[str, list] = {}
    try:
        for item in items:
            question = golden[item["id"]].question
            flags_by_id[item["id"]] = []
            if not item.get("sql"):
                continue
            try:
                guarded = guard_sql(
                    item["sql"],
                    dialect=dialect,
                    allowed_tables=set(dictionary.tables),
                    blocked_columns=dictionary.blocked_columns(),
                )
                result = run_guarded(conn, guarded.sql)
            except (GuardViolation, QueryTimeout, psycopg.Error):
                continue  # no rows, so no flag can fire
            flags_by_id[item["id"]] = check_result(
                question, list(result.columns), [tuple(r) for r in result.rows]
            )
    finally:
        conn.close()
    return flags_by_id


# Stages where the run got a result set back (so re-execution can produce rows).
EXECUTED_STAGES = ("match", "wrong_rows")


def _pct(num: int, den: int) -> str:
    return "n/a" if den == 0 else f"{100 * num / den:.1f}% ({num}/{den})"


def _print_run_side(items: list[dict[str, Any]]) -> None:
    print(f"dev items: {len(items)}")
    print("stage counts:", dict(Counter(item["stage"] for item in items)))
    print("correct (stage match):", sum(_is_correct(i) for i in items))


def _print_report(
    run_label: str, items: list[dict[str, Any]], flags_by_id: dict[str, list]
) -> None:
    tp = fp = fn = tn = 0
    per_flag: Counter = Counter()
    per_flag_wrong: Counter = Counter()
    not_executed = 0
    for item in items:
        correct = _is_correct(item)
        flags = flags_by_id[item["id"]]
        if not correct and item["stage"] not in EXECUTED_STAGES:
            not_executed += 1
        flagged = bool(flags)
        if flagged and not correct:
            tp += 1
        elif flagged and correct:
            fp += 1
        elif not flagged and not correct:
            fn += 1
        else:
            tn += 1
        for code in {f.code for f in flags}:
            per_flag[code] += 1
            if not correct:
                per_flag_wrong[code] += 1

    total = tp + fp + fn + tn
    wrong = tp + fn
    print(f"Result-sanity signals vs correctness, DEV split, n={total} (run: {run_label})")
    print()
    print("                    correct    wrong")
    print(f"  flagged          {fp:>7}  {tp:>7}")
    print(f"  not flagged      {tn:>7}  {fn:>7}")
    print()
    print(f"precision of 'flag => wrong': {_pct(tp, tp + fp)}")
    print(f"recall of wrong answers:      {_pct(tp, wrong)}")
    print(f"wrong answers total:          {wrong} of {total}")
    print(f"wrong without any result rows (verify/guard/exec error, never flagged): {not_executed}")
    print()
    print("per flag (items it fired on / of those, how many were wrong):")
    for code in sorted(per_flag):
        print(f"  {code:<16} fired={per_flag[code]:>3}  wrong={per_flag_wrong[code]:>3}")
    if not per_flag:
        print("  (no flag fired on any dev item)")


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--run", type=Path, default=DEFAULT_RUN)
    parser.add_argument("--golden-dir", type=Path, default=DEFAULT_GOLDEN)
    parser.add_argument(
        "--no-db", action="store_true", help="skip re-execution; print run-side counts only"
    )
    args = parser.parse_args()

    items = _load_dev_items(args.run)
    if args.no_db:
        _print_run_side(items)
        return 0

    golden = {g.id: g for g in load_all_golden(args.golden_dir)}
    missing = [i["id"] for i in items if i["id"] not in golden]
    if missing:
        print(
            f"error: {len(missing)} run items not in the golden set, e.g. {missing[:3]}",
            file=sys.stderr,
        )
        return 1
    try:
        flags_by_id = _execute_items(items, golden)
    except Exception as exc:  # database down or unreachable: fall back to run-side counts
        print(
            f"database unavailable ({type(exc).__name__}); run-side counts only:", file=sys.stderr
        )
        _print_run_side(items)
        return 2
    _print_report(args.run.name, items, flags_by_id)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
