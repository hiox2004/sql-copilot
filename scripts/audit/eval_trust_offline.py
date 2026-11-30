"""Offline trust-state evaluation on the DEV split. Read-only: no model calls, no database.

Reads eval/results/consistency_s1.json (greedy correctness and sample agreement per item) and
eval/results/rag_b1_hybrid_ex3.json (the saved SQL), joins both to the golden question by id,
keeps DEV items only (t2sql.validation.splits), and computes the trust state of each greedy
answer under two flag settings:

  A  agreement only          decide_state(agreement, [], answered)
  B  agreement + flags       decide_state(agreement, units + definition flags, answered)

Prints, per variant: state counts, accuracy per state with Wilson 95% intervals, and per-flag
counts. Also prints how often the ambiguity check fires on the dev questions.

Not included: validation.sanity row checks (empty_result, hit_row_cap, ...). The saved results
have no result rows, so they cannot be computed offline. Units flags see output names taken from
the SQL's top-level SELECT list; `rows` is empty.

Usage: python scripts/audit/eval_trust_offline.py
"""

from __future__ import annotations

import collections
import json
import sys
from pathlib import Path

import sqlglot
import yaml
from sqlglot import exp

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from t2sql.core.consistency import wilson_interval  # noqa: E402
from t2sql.core.trust import decide_state  # noqa: E402
from t2sql.dialects import get_dialect  # noqa: E402
from t2sql.retrieval.ambiguity import detect_ambiguity  # noqa: E402
from t2sql.retrieval.dictionary import load_dictionary  # noqa: E402
from t2sql.validation.definition_check import check_definitions  # noqa: E402
from t2sql.validation.golden import load_all_golden  # noqa: E402
from t2sql.validation.splits import split_of  # noqa: E402
from t2sql.validation.units_check import check_units  # noqa: E402

CONSISTENCY = ROOT / "eval" / "results" / "consistency_s1.json"
RAG = ROOT / "eval" / "results" / "rag_b1_hybrid_ex3.json"
GOLDEN_DIR = ROOT / "data" / "eval" / "golden"
DICT_PATH = ROOT / "data" / "dictionaries" / "saas.yaml"
PROFILE = yaml.safe_load((ROOT / "data" / "profiles" / "saas.yaml").read_text(encoding="utf-8"))
SQLGLOT_DIALECT = get_dialect(PROFILE["dialect"]).sqlglot_name


def output_columns(sql: str) -> list[str]:
    try:
        tree = sqlglot.parse_one(sql, read=SQLGLOT_DIALECT)
    except sqlglot.errors.SqlglotError:
        return []
    if not isinstance(tree, exp.Select):
        return []
    return [e.alias_or_name for e in tree.expressions]


def pct_ci(successes: int, n: int) -> str:
    if n == 0:
        return "n/a"
    lo, hi = wilson_interval(successes, n)
    return f"{100 * successes / n:.1f}% [{100 * lo:.1f}, {100 * hi:.1f}] ({successes}/{n})"


def main() -> int:
    golden = {g.id: g for g in load_all_golden(GOLDEN_DIR)}
    dictionary = load_dictionary(DICT_PATH)
    cons = json.loads(CONSISTENCY.read_text(encoding="utf-8"))["items"]
    rag = {i["id"]: i for i in json.loads(RAG.read_text(encoding="utf-8"))["items"]}

    rows = []
    for it in cons:
        if split_of(it["template"]) != "dev":
            continue
        g = golden[it["id"]]
        sql = rag.get(it["id"], {}).get("sql") or it["greedy_sql"]
        cols = output_columns(sql)
        units = check_units(sql, cols, [], g.question, sqlglot_dialect=SQLGLOT_DIALECT)
        defs = check_definitions(g.question, sql, sqlglot_dialect=SQLGLOT_DIALECT)
        rows.append(
            {
                "id": it["id"],
                "question": g.question,
                "correct": bool(it["greedy_correct"]),
                "agreement": it["agreement"],
                "answered": bool(sql.strip()),
                "units": units,
                "defs": defs,
                "ambiguous": detect_ambiguity(g.question, dictionary),
            }
        )

    n = len(rows)
    print(f"# Trust offline, dev split, n={n}\n")
    print(f"Greedy accuracy: {pct_ci(sum(r['correct'] for r in rows), n)}")
    print(f"Agreement values: {collections.Counter(round(r['agreement'], 2) for r in rows)}\n")

    variants = {
        "A agreement only": lambda r: [],
        "B agreement + units/definition flags": lambda r: r["units"] + r["defs"],
    }
    for label, flags_for in variants.items():
        print(f"## {label}\n")
        by_state: dict[str, list[bool]] = collections.defaultdict(list)
        for r in rows:
            verdict = decide_state(r["agreement"], flags_for(r), r["answered"])
            by_state[verdict.state].append(r["correct"])
        print("| state | n | accuracy [Wilson 95%] |")
        print("|---|---|---|")
        for state in ("confident", "check", "none"):
            outcomes = by_state.get(state, [])
            print(f"| {state} | {len(outcomes)} | {pct_ci(sum(outcomes), len(outcomes))} |")
        print()

    print("## Flags raised (variant B inputs)\n")
    print("| code | n flagged | correct among flagged |")
    print("|---|---|---|")
    per_code: dict[str, list[bool]] = collections.defaultdict(list)
    for r in rows:
        for code in {f.code for f in r["units"] + r["defs"]}:
            per_code[code].append(r["correct"])
    for code in sorted(per_code, key=lambda c: -len(per_code[c])):
        outcomes = per_code[code]
        print(f"| {code} | {len(outcomes)} | {pct_ci(sum(outcomes), len(outcomes))} |")
    print()

    amb = [r for r in rows if r["ambiguous"]]
    print("## Ambiguity check on dev questions\n")
    print(f"Fires on {len(amb)}/{n} dev questions; their greedy accuracy: "
          f"{pct_ci(sum(r['correct'] for r in amb), len(amb))}")
    for r in amb[:12]:
        print(f"- {r['id']}: {r['question']!r}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
