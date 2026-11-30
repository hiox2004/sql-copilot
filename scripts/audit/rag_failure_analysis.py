"""R3: read-only failure analysis of the retrieved-examples dev run (base Qwen3-4B + 3 examples).

Reads the measured run files only (never writes to eval/results), re-executes the golden SQL and
each failing model SQL through `guard_sql` then `run_guarded`, and prints:

  * the per-item evidence (question, golden SQL, model SQL, row counts, first rows),
  * the item-level comparison with the no-example runs (matrix dev1 / dev2),
  * the examples that retrieval would have shown for each item (rebuilt the same way as
    `scripts/run_baseline.py --examples 3`), for the items the examples broke.

The root-cause labels in `LABELS` are the author's READING of the evidence (not computed); the
counts and shares printed by `--stats` are COMPUTED from those labels and the measured runs.

Usage (venv active, database running, no model server needed):
    python scripts/audit/rag_failure_analysis.py --evidence [--dump FILE.json]
    python scripts/audit/rag_failure_analysis.py --stats
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import psycopg

from t2sql.core.config import REPO_ROOT, Settings
from t2sql.core.profile import load_profile
from t2sql.core.result_compare import results_match
from t2sql.dialects import get_dialect
from t2sql.retrieval.dictionary import load_dictionary
from t2sql.retrieval.examples import ExampleStore, examples_for_eval, load_training_jsonl
from t2sql.validation.executor import QueryTimeout, run_guarded
from t2sql.validation.golden import GoldenItem, load_all_golden
from t2sql.validation.guard import GuardViolation, guard_sql

RESULTS = REPO_ROOT / "eval" / "results"
RUN_WITH_EXAMPLES = RESULTS / "base_ex3_dev.json"
RUN_NO_EX = {
    "dev1": RESULTS / "matrix_qwen3-4b_dev1.json",
    "dev2": RESULTS / "matrix_qwen3-4b_dev2.json",
}
RUN_FT = RESULTS / "matrix_A1-q4km_dev1.json"
FIRST_ROWS = 3

# Failure classes (READING). LABELS below: item id -> (class, root cause, cheapest fix class,
# golden_defect flag). Read off --evidence; the write-up is docs/audit/13-rag-failures.md.
# Class names are fixed here so --stats counts them the same way every time.
CLASSES = (
    "definition_missed",
    "wrong_join",
    "wrong_time_window",
    "wrong_aggregate",
    "wrong_filter_value",
    "tie_order_limit",
    "output_shape",
    "golden_defect",
    "invented_column",
    "other",
)
FIX_CLASSES = (
    "prompt_wording",
    "dictionary_hint",
    "example_selection",
    "value_hints",
    "schema_pruning",
    "repair_loop",
    "not_fixable",
)
#   id: (class, root cause, cheapest fix class, golden_defect)
LABELS: dict[str, tuple[str, str, str, bool]] = {
    "commerce_17": (
        "invented_column",
        "o.name does not exist (org name is in organizations)",
        "repair_loop",
        False,
    ),
    "commerce_25": (
        "output_shape",
        "extra columns org_id and customer_name in the output",
        "prompt_wording",
        False,
    ),
    "commerce_26": (
        "golden_defect",
        "ties at 149 on overdue total; golden breaks ties by name, question states no tie rule",
        "not_fixable",
        True,
    ),
    "commerce_27": (
        "invented_column",
        "o.org_name does not exist; order-level logic instead of org-level",
        "repair_loop",
        False,
    ),
    "sales_hr_18": (
        "wrong_filter_value",
        "'at least 3 wins' threshold missing (8 rows, golden 6)",
        "prompt_wording",
        False,
    ),
    "sales_hr_19": (
        "output_shape",
        "month text '1-2026' instead of requested '2026-01' format",
        "prompt_wording",
        False,
    ),
    "subscriptions_03": (
        "definition_missed",
        "MRR summed over all statuses, not active+past_due",
        "dictionary_hint",
        False,
    ),
    "subscriptions_14": (
        "output_shape",
        "extra column tier in the output",
        "prompt_wording",
        False,
    ),
    "subscriptions_19": (
        "golden_defect",
        "tie at 2 redemptions; golden breaks ties by code, question silent, order_matters true",
        "not_fixable",
        True,
    ),
    "subscriptions_27": (
        "wrong_aggregate",
        "MAX per (subscription, event type) instead of the latest event per subscription",
        "example_selection",
        False,
    ),
    "subscriptions_28": (
        "wrong_join",
        "invoices.subscription_id joined to plans.id (wrong FK path)",
        "dictionary_hint",
        False,
    ),
    "subscriptions_30": (
        "wrong_time_window",
        "canceled-in-window put in WHERE, shrinking the denominator (100% results)",
        "prompt_wording",
        False,
    ),
    "support_08": (
        "wrong_aggregate",
        "percentage multiplied by 100 twice (5681.82)",
        "prompt_wording",
        False,
    ),
    "support_13": (
        "wrong_time_window",
        "upper bound < pinned instant; 17 surveys sit exactly at "
        "REF_NOW, so the boundary decides the count",
        "prompt_wording",
        False,
    ),
    "support_14": (
        "wrong_join",
        "inner join through assigned agent drops unassigned tickets (890 vs 900); join not needed",
        "prompt_wording",
        False,
    ),
    "support_21": (
        "invented_column",
        "ticket_id does not exist in support_tickets",
        "repair_loop",
        False,
    ),
    "support_24": (
        "wrong_filter_value",
        "extra status='resolved' filter; golden counts resolved_at in October (reopened tickets)",
        "prompt_wording",
        False,
    ),
    "support_26": (
        "wrong_aggregate",
        "averages all agent comments, not the first reply per ticket",
        "example_selection",
        False,
    ),
    "usage_02": (
        "wrong_filter_value",
        "country 'United States' used, data stores 'US'",
        "value_hints",
        False,
    ),
    "usage_06": (
        "wrong_filter_value",
        "spurious WHERE read_at IS NULL OR <= now; every read percent 100",
        "prompt_wording",
        False,
    ),
    "usage_08": (
        "invented_column",
        "organizations has no org_id; subquery binds to the outer row "
        "(more than one row); no event_count > 0",
        "repair_loop",
        False,
    ),
    "usage_10": (
        "wrong_join",
        "unneeded join to support_tickets drops the org with no tickets (22 vs 23)",
        "prompt_wording",
        False,
    ),
    "usage_11": (
        "definition_missed",
        "'not revoked' written as revoked_at IS NULL OR < now",
        "dictionary_hint",
        False,
    ),
    "usage_29": (
        "wrong_time_window",
        "date range starts 10-30, so LAG has no 10-29 row; first change NULL",
        "prompt_wording",
        False,
    ),
    "xp2_sub_net_mrr_change_events_a": (
        "wrong_aggregate",
        "no GROUP BY/SUM: 31 raw rows instead of 2 totals",
        "prompt_wording",
        False,
    ),
    "xp2_sub_revenue_this_month_a": (
        "wrong_time_window",
        "paid_at < pinned instant, question says 'through' the pinned time (9 rows at REF_NOW)",
        "prompt_wording",
        False,
    ),
    "xp2_support_team_agent_reply_tickets_b": (
        "tie_order_limit",
        "ORDER BY team missing although the question asks for it",
        "prompt_wording",
        False,
    ),
    "xp_case_enterprise_mrr_pct_b": (
        "wrong_aggregate",
        "plain SUM mixed with SUM() OVER () without GROUP BY (SQL error)",
        "repair_loop",
        False,
    ),
    "xp_window_orders_mom_lag_a": (
        "wrong_aggregate",
        "returns previous month's count, not the difference",
        "example_selection",
        False,
    ),
    "xp_window_orders_mom_lag_b": (
        "wrong_aggregate",
        "LAG without the default 0 (NULL first row) and previous count, not difference",
        "example_selection",
        False,
    ),
    "xp_window_running_revenue_a": (
        "output_shape",
        "cents, not dollars: SUM(amount_cents) with no /100 (325300 vs 3253.00)",
        "dictionary_hint",
        False,
    ),
    "xp_window_running_revenue_b": (
        "output_shape",
        "cents, not dollars: SUM(amount_cents) with no /100 (325300 vs 3253.00)",
        "dictionary_hint",
        False,
    ),
}


def _load_run(path: Path) -> dict[str, dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return {item["id"]: item for item in data["items"]}


def _truncate(text: str, n: int = 220) -> str:
    text = " ".join(text.split())
    return text if len(text) <= n else text[: n - 3] + "..."


class Runner:
    """Guard then read-only execute, mirroring scripts/run_sql.py."""

    def __init__(self) -> None:
        profile = load_profile(REPO_ROOT / "data" / "profiles" / "saas.yaml")
        self.dictionary = load_dictionary(REPO_ROOT / profile.dictionary)
        self.dialect = get_dialect(profile.dialect)
        self.conn = psycopg.connect(Settings.from_env().ro_dsn)

    def close(self) -> None:
        self.conn.close()

    def run(self, sql: str) -> dict[str, Any]:
        try:
            guarded = guard_sql(
                sql,
                dialect=self.dialect,
                allowed_tables=set(self.dictionary.tables),
                blocked_columns=self.dictionary.blocked_columns(),
            )
        except GuardViolation as exc:
            return {"ok": False, "error": f"guard: {exc}", "rows": [], "columns": [], "n": 0}
        try:
            result = run_guarded(self.conn, guarded.sql)
        except QueryTimeout as exc:
            return {"ok": False, "error": f"timeout: {exc}", "rows": [], "columns": [], "n": 0}
        except psycopg.Error as exc:
            return {
                "ok": False,
                "error": f"db: {str(exc).strip()}",
                "rows": [],
                "columns": [],
                "n": 0,
            }
        return {
            "ok": True,
            "error": "",
            "columns": list(result.columns),
            "rows": [list(r) for r in result.rows[:FIRST_ROWS]],
            "n": len(result.rows),
            "all_rows": [tuple(r) for r in result.rows],
        }


def _evidence(runner: Runner, golden: dict[str, GoldenItem], ex3: dict[str, Any]) -> list[dict]:
    failing = [i for i in ex3 if ex3[i]["stage"] != "match"]
    out = []
    for item_id in sorted(failing):
        g = golden[item_id]
        model = ex3[item_id]
        gold = runner.run(g.sql)
        if not gold["ok"]:
            raise RuntimeError(f"golden SQL for {item_id} did not run: {gold['error']}")
        mine = (
            runner.run(model["sql"])
            if model["sql"]
            else {"ok": False, "error": "no sql", "rows": [], "columns": [], "n": 0}
        )
        recomputed = bool(
            mine["ok"]
            and results_match(gold["all_rows"], mine["all_rows"], order_matters=g.order_matters)
        )
        out.append(
            {
                "id": item_id,
                "difficulty": g.difficulty,
                "stage": model["stage"],
                "order_matters": g.order_matters,
                "question": g.question,
                "golden_sql": g.sql,
                "model_sql": model["sql"],
                "model_error": model.get("error_text") or model.get("first_error") or "",
                "golden_cols": gold["columns"],
                "golden_n": gold["n"],
                "golden_head": gold["rows"],
                "model_cols": mine["columns"],
                "model_n": mine["n"],
                "model_head": mine["rows"],
                "model_run_error": mine["error"],
                "recomputed_match": recomputed,
            }
        )
    return out


def _print_evidence(rows: list[dict]) -> None:
    for r in rows:
        head = f"=== {r['id']} [{r['difficulty']}] stage={r['stage']}"
        print(f"{head} order_matters={r['order_matters']}")
        print(f"Q: {r['question']}")
        print(f"G: {_truncate(r['golden_sql'])}")
        print(f"M: {_truncate(r['model_sql'] or '(none)')}")
        if r["model_run_error"]:
            print(f"   model run: {_truncate(r['model_run_error'], 160)}")
        print(
            f"   golden cols={r['golden_cols']} n={r['golden_n']} head={_short(r['golden_head'])}"
        )
        print(f"   model  cols={r['model_cols']} n={r['model_n']} head={_short(r['model_head'])}")


def _short(rows: list) -> str:
    return _truncate(json.dumps(rows, default=str), 170)


def _shown_examples(store: ExampleStore, question: str) -> list[str]:
    return [f"{e.question} -> {_truncate(e.sql, 120)}" for e in store.top_examples(question, k=3)]


def _stats(rows: list[dict], ex3: dict, dev1: dict, dev2: dict) -> None:
    n_fail = len(rows)
    print(f"failures in base_ex3_dev: {n_fail} of {len(ex3)}")
    labelled = {r["id"]: LABELS[r["id"]] for r in rows if r["id"] in LABELS}
    missing = [r["id"] for r in rows if r["id"] not in LABELS]
    print(f"labelled: {len(labelled)}  unlabelled: {missing}")
    cls = Counter(v[0] for v in labelled.values())
    print("class share (of failures):")
    for c in CLASSES:
        print(f"  {c:20s} {cls.get(c, 0):3d}  {100 * cls.get(c, 0) / max(n_fail, 1):5.1f}%")
    fix = Counter(v[2] for v in labelled.values())
    print("cheapest fix class:", dict(fix))
    golden_defects = [i for i, v in labelled.items() if v[3]]
    print(f"golden-defect failures: {len(golden_defects)} -> {sorted(golden_defects)}")
    correct = len(ex3) - n_fail
    print(
        f"score now {100 * correct / len(ex3):.1f}%; ceiling if every golden-defect item were "
        f"answered as intended: {100 * (correct + len(golden_defects)) / len(ex3):.1f}%"
    )
    # Examples vs no-example runs
    for name, run in (("dev1", dev1), ("dev2", dev2)):
        fixed = [i for i in ex3 if ex3[i]["stage"] == "match" and run[i]["stage"] != "match"]
        broke = [i for i in ex3 if not ex3[i]["stage"] == "match" and run[i]["stage"] == "match"]
        both_fail = [r["id"] for r in rows if run[r["id"]]["stage"] != "match"]
        print(
            f"vs {name}: examples fixed {len(fixed)}, broke {len(broke)}, "
            f"net {len(fixed) - len(broke):+d}; failures also failing without examples: "
            f"{len(both_fail)}/{n_fail}"
        )
        if name == "dev1":
            print("  broke:", sorted(broke))
    ft_pass = None
    if RUN_FT.exists():
        ft = _load_run(RUN_FT)
        ft_pass = [r["id"] for r in rows if ft.get(r["id"], {}).get("stage") == "match"]
        print(f"fine-tuned A1 (dev1) passes {len(ft_pass)} of these {n_fail} failures")


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--evidence", action="store_true", help="print per-item evidence")
    parser.add_argument("--stats", action="store_true", help="print computed shares (uses LABELS)")
    parser.add_argument("--dump", type=Path, help="write evidence JSON here (outside eval/results)")
    parser.add_argument(
        "--broke-examples",
        action="store_true",
        help="show the examples retrieval would have shown for items examples broke",
    )
    args = parser.parse_args()
    if not (args.evidence or args.stats or args.broke_examples):
        parser.error("choose --evidence, --stats or --broke-examples")

    golden_items = load_all_golden(REPO_ROOT / "data" / "eval" / "golden")
    golden = {g.id: g for g in golden_items}
    ex3 = _load_run(RUN_WITH_EXAMPLES)
    dev1, dev2 = _load_run(RUN_NO_EX["dev1"]), _load_run(RUN_NO_EX["dev2"])

    runner = Runner()
    try:
        rows = _evidence(runner, golden, ex3)
        if args.dump:
            args.dump.write_text(json.dumps(rows, indent=1, default=str), encoding="utf-8")
        if args.evidence:
            _print_evidence(rows)
        if args.stats:
            _stats(rows, ex3, dev1, dev2)
        if args.broke_examples:
            base = ExampleStore(
                load_training_jsonl(REPO_ROOT / "data" / "training" / "train.jsonl")
            )
            store = examples_for_eval("dev", base, golden_items)
            broke = sorted(
                i for i in ex3 if ex3[i]["stage"] != "match" and dev1[i]["stage"] == "match"
            )
            print(f"store size after leak filter: {len(store)}")
            for item_id in broke:
                print(f"=== {item_id}: Q: {golden[item_id].question}")
                for line in _shown_examples(store, golden[item_id].question):
                    print("   shown:", line)
        bad = [r["id"] for r in rows if r["recomputed_match"]]
        if bad:
            print("WARNING: recomputed match differs from recorded failure:", bad)
    finally:
        runner.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
