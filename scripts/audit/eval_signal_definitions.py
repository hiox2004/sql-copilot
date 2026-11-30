"""Does the definition checker's flag predict a wrong answer? Read-only, no model calls.

Reads one eval result file (default: eval/results/rag_b1_hybrid_ex3.json), joins each item to
its golden question by id, keeps DEV items only (t2sql.validation.splits), runs
check_definitions on (question, generated SQL), and compares flags with correctness
(item["match"] is True).

Prints a 2x2 table (flagged vs correct), precision of "flag => wrong", recall of wrong answers,
per-rule counts, and the flagged items with their rule codes.

Usage: python scripts/audit/eval_signal_definitions.py [--results PATH]
"""

from __future__ import annotations

import argparse
import collections
import json
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from t2sql.dialects import get_dialect  # noqa: E402
from t2sql.validation.definition_check import check_definitions  # noqa: E402
from t2sql.validation.golden import load_all_golden  # noqa: E402
from t2sql.validation.splits import split_of  # noqa: E402

DEFAULT_RESULTS = ROOT / "eval" / "results" / "rag_b1_hybrid_ex3.json"
GOLDEN_DIR = ROOT / "data" / "eval" / "golden"
_PROFILE = yaml.safe_load((ROOT / "data" / "profiles" / "saas.yaml").read_text(encoding="utf-8"))
SQLGLOT_DIALECT = get_dialect(_PROFILE["dialect"]).sqlglot_name


def pct(num: int, den: int) -> str:
    return f"{num}/{den} ({100 * num / den:.1f}%)" if den else f"{num}/{den} (n/a)"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--results", type=Path, default=DEFAULT_RESULTS)
    args = ap.parse_args(argv)

    golden = {g.id: g for g in load_all_golden(GOLDEN_DIR)}
    data = json.loads(args.results.read_text(encoding="utf-8"))
    items = data["items"]

    rows = []
    skipped = collections.Counter()
    for it in items:
        template = it.get("template", "")
        if split_of(template) != "dev":
            skipped["not_dev"] += 1
            continue
        g = golden.get(it["id"])
        if g is None:
            skipped["no_golden_item"] += 1
            continue
        sql = it.get("sql") or ""
        correct = it.get("match") is True
        flags = check_definitions(g.question, sql, sqlglot_dialect=SQLGLOT_DIALECT)
        rows.append(
            {
                "id": it["id"],
                "question": g.question,
                "sql": sql,
                "correct": correct,
                "codes": [f.code for f in flags],
            }
        )

    flagged = [r for r in rows if r["codes"]]
    unflagged = [r for r in rows if not r["codes"]]
    fl_wrong = sum(1 for r in flagged if not r["correct"])
    fl_right = len(flagged) - fl_wrong
    un_wrong = sum(1 for r in unflagged if not r["correct"])
    un_right = len(unflagged) - un_wrong
    wrong_total = fl_wrong + un_wrong

    print(f"results: {args.results.name}  dev items scored: {len(rows)}  skipped: {dict(skipped)}")
    print(f"correct per file summary: {data['summary'].get('execution_accuracy_pct')}% (match)")
    print()
    print("2x2 (rows = checker, cols = answer)")
    print(f"{'':<14}{'correct':>12}{'wrong':>12}{'total':>10}")
    print(f"{'flagged':<14}{fl_right:>12}{fl_wrong:>12}{len(flagged):>10}")
    print(f"{'not flagged':<14}{un_right:>12}{un_wrong:>12}{len(unflagged):>10}")
    print(f"{'total':<14}{fl_right + un_right:>12}{fl_wrong + un_wrong:>12}{len(rows):>10}")
    print()
    print(f"precision of 'flag => wrong': {pct(fl_wrong, len(flagged))}")
    print(f"recall of wrong answers:      {pct(fl_wrong, wrong_total)}")
    print(f"wrong answers not flagged:    {un_wrong}  (checker silent, out of scope or unknown)")
    print()

    by_code: dict[str, list[int]] = collections.defaultdict(lambda: [0, 0])
    for r in flagged:
        for code in set(r["codes"]):
            by_code[code][0] += 1
            by_code[code][1] += 0 if r["correct"] else 1
    print(f"{'rule code':<34}{'flagged':>9}{'of which wrong':>16}")
    for code, (n, w) in sorted(by_code.items(), key=lambda kv: (-kv[1][0], kv[0])):
        print(f"{code:<34}{n:>9}{w:>16}")
    print()

    print("flagged items")
    for r in sorted(flagged, key=lambda r: (r["correct"], r["id"])):
        verdict = "correct" if r["correct"] else "WRONG"
        print(f"  {r['id']:<16} {verdict:<8} {','.join(sorted(set(r['codes'])))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
