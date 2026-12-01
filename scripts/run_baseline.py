"""Measure the model on the golden queries: execution accuracy, latency, and where it fails.

Usage (database up, model server running, golden files present):
    python scripts/run_baseline.py --mode all       # whole schema in the prompt (no retrieval)
    python scripts/run_baseline.py --mode oracle    # only the tables the golden SQL uses
                                                    # (what perfect retrieval would give)
    python scripts/run_baseline.py --mode retrieved # BM25 + FK-walk selected tables
Options: --repair (verify + up to 2 repair retries), --split dev|test|all, --limit N,
--out FILE, --label TEXT, --max-tokens N, --examples K (0 = off, max 3: retrieved few-shot
examples from data/training/train.jsonl, prompt v3; golden items never become examples),
--value-hints (off by default: list allowed values of small closed columns in the context).
Writes eval/results/<label>.json and prints a summary.

Funnel per question: JSON valid -> Guard passes -> executes -> rows match the golden answer.
"""

import argparse
import json
import os
import statistics
import sys
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path

import psycopg

from t2sql.core.config import REPO_ROOT, Settings
from t2sql.core.profile import load_profile
from t2sql.core.result_compare import results_match
from t2sql.core.test_ledger import TestSpendError, check_and_record
from t2sql.dialects import get_dialect
from t2sql.generation.client import ModelServerError, chat
from t2sql.generation.prompt import (
    MAX_EXAMPLES,
    PROMPT_VERSION,
    PROMPT_VERSION_WITH_EXAMPLES,
    build_messages,
    prompt_version,
)
from t2sql.graph.pipeline import prerepair_rewriter
from t2sql.graph.repair import MAX_RETRIES, generate_with_repair
from t2sql.retrieval.context import render_context
from t2sql.retrieval.dictionary import load_dictionary
from t2sql.retrieval.examples import ExampleStore, examples_for_eval, load_training_jsonl
from t2sql.retrieval.retrieve import select_tables_with_reason
from t2sql.validation.executor import QueryTimeout, run_guarded
from t2sql.validation.golden import load_all_golden
from t2sql.validation.guard import guard_sql
from t2sql.validation.splits import split_of
from t2sql.validation.verify import repair_hint, tables_in_sql, verify_sql


def percentile(values: list[float], q: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(q * len(ordered)))] if ordered else 0.0


def _run_prompt_version(records: list[dict]) -> str:
    """One label for the run: the per-item version, or "mixed" if items differ."""
    versions = {r["prompt_version"] for r in records}
    if len(versions) == 1:
        return versions.pop()
    return "mixed" if versions else PROMPT_VERSION


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["all", "oracle", "retrieved"], default="all")
    parser.add_argument(
        "--split",
        choices=["dev", "test", "all"],
        default="dev",
        help="dev for tuning; test only for final numbers (see t2sql.validation.splits)",
    )
    parser.add_argument(
        "--force-respend",
        action="store_true",
        help="spend the test split again for an already-spent config (row marked forced)",
    )
    parser.add_argument(
        "--model-file",
        default="",
        help="GGUF file being served (recorded in the test ledger; default: $MODEL)",
    )
    parser.add_argument(
        "--spend-recorded",
        action="store_true",
        help="internal: run_model_matrix.py already wrote this test spend to the ledger",
    )
    parser.add_argument("--repair", action="store_true", help="verify + repair retries")
    parser.add_argument(
        "--prerepair",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="deterministic column rename before a retry (default: on iff --repair; production "
        "always runs it, so use --prerepair with --repair to match production)",
    )
    parser.add_argument("--retries", type=int, default=MAX_RETRIES, help="max repair retries")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--label", default="")
    parser.add_argument("--max-tokens", type=int, default=512)
    parser.add_argument(
        "--examples", type=int, default=0, help=f"retrieved examples per question, 0-{MAX_EXAMPLES}"
    )
    parser.add_argument(
        "--value-hints",
        action="store_true",
        help="append allowed values of enum-like columns to the context (A/B, default off)",
    )
    parser.add_argument(
        "--constrained-json",
        action="store_true",
        help="ask the server for schema-constrained JSON (falls back to plain if rejected; "
        "default off). Per-item and summary 'constrained' fields record what was applied.",
    )
    args = parser.parse_args()
    if not 0 <= args.examples <= MAX_EXAMPLES:
        parser.error(f"--examples must be between 0 and {MAX_EXAMPLES}")
    if args.prerepair is None:
        args.prerepair = args.repair
    if args.examples and args.split == "all":
        parser.error("--examples needs --split dev or test (examples are split-aware)")
    label = args.label or f"baseline_{args.mode}"
    model_file = Path(args.model_file or os.environ.get("MODEL", "")).name

    if args.split in ("test", "all") and not args.spend_recorded:
        if not model_file:
            parser.error("test split needs the model file: pass --model-file or set MODEL")
        config = {
            "model": model_file,
            "prompt_version": PROMPT_VERSION_WITH_EXAMPLES if args.examples else PROMPT_VERSION,
            "mode": args.mode,
            "repair": args.repair,
            "retries": args.retries if args.repair else 0,
            "prerepair": args.prerepair,
            "split": args.split,
            "examples": args.examples,
            "value_hints": args.value_hints,
            "constrained_json": args.constrained_json,
            "limit": args.limit,  # a dry run (--limit 3) must not block the full run
        }
        try:
            check_and_record(config, label, force=args.force_respend)
        except TestSpendError as exc:
            print(f"REFUSING: {exc}", file=sys.stderr)
            return 2

    settings = Settings.from_env()
    profile = load_profile(REPO_ROOT / "data" / "profiles" / "saas.yaml")
    dictionary = load_dictionary(REPO_ROOT / profile.dictionary)
    dialect = get_dialect(profile.dialect)
    all_golden = load_all_golden(REPO_ROOT / "data" / "eval" / "golden")
    golden = all_golden
    if args.split != "all":
        golden = [g for g in golden if split_of(g.template) == args.split]
    example_store = None
    if args.examples:
        base = ExampleStore(load_training_jsonl(REPO_ROOT / "data" / "training" / "train.jsonl"))
        # Drops any example equal to a golden item (either split), so nothing leaks into scoring.
        example_store = examples_for_eval(args.split, base, all_golden)
    if args.limit:
        golden = golden[: args.limit]
    known = set(dictionary.tables)
    guard_kwargs = {
        "dialect": dialect,
        "allowed_tables": known,
        "blocked_columns": dictionary.blocked_columns(),
    }

    verify_kwargs = {
        "dialect": dialect,
        "allowed_tables": known,
        "blocked_columns": dictionary.blocked_columns(),
    }
    records = []
    with psycopg.connect(settings.ro_dsn) as conn:
        schema = dialect.introspect(conn, profile.schema_name)
        for n, item in enumerate(golden, 1):
            expected = run_guarded(conn, guard_sql(item.sql, **guard_kwargs).sql).rows
            tables = None
            fallback = False  # True when retrieval found nothing and the fallback set was shown
            if args.mode == "oracle":
                tables = set(tables_in_sql(item.sql, dialect.sqlglot_name, known))
            elif args.mode == "retrieved":
                picked, fallback = select_tables_with_reason(item.question, schema, dictionary)
                tables = set(picked) or None
            context = render_context(
                schema,
                dictionary,
                settings.ref_now,
                tables,
                value_hints=args.value_hints,
                catalog=fallback,
            )
            record = {"id": item.id, "difficulty": item.difficulty, "template": item.template}
            record["fallback"] = fallback
            shown = []
            if example_store is not None:
                shown = example_store.top_examples(item.question, k=args.examples)
            messages = build_messages(item.question, context, settings.ref_now, shown or None)
            record["examples_used"] = len(shown)
            record["prompt_version"] = prompt_version(shown or None)
            record["examples_rendered"] = record["prompt_version"] == PROMPT_VERSION_WITH_EXAMPLES
            replies = []

            def ask(msgs, replies=replies):
                reply = chat(
                    settings.llm_base_url,
                    msgs,
                    max_tokens=args.max_tokens,
                    constrained=args.constrained_json,
                )
                replies.append(reply)
                return reply

            def verify(sql):
                return verify_sql(conn, sql, **verify_kwargs)

            def hint(error, sql):
                return repair_hint(
                    error,
                    sql,
                    schema,
                    sqlglot_dialect=dialect.sqlglot_name,
                    blocked_columns=dictionary.blocked_columns(),
                )

            rewriter = prerepair_rewriter(schema, dictionary, dialect)
            try:
                outcome = generate_with_repair(
                    messages,
                    ask=ask,
                    verify=verify,
                    hint=hint,
                    max_retries=args.retries if args.repair else 0,
                    prerepair=rewriter if args.prerepair else None,
                )
            except ModelServerError as exc:
                print(f"model server problem: {exc}", file=sys.stderr)
                return 1
            seconds = outcome.seconds
            record.update(
                seconds=round(seconds, 2),
                prompt_tokens=replies[0].prompt_tokens,
                attempts=len(outcome.attempts),
                constrained=replies[0].constrained,
            )
            data = outcome.data
            record["json_ok"] = data is not None
            record["stage"] = "json"
            # Offline analysis: the model's last SQL, the error that rejected it, and the retries.
            record["retries_used"] = max(len(outcome.attempts) - 1, 0)
            record["prerepaired"] = outcome.prerepaired
            # first_error: the model's first rejection (the one a prerepair rewrite may fix).
            # error_text: the final error, empty when the item ended with a verified query.
            record["first_error"] = outcome.attempts[0].error if outcome.attempts else ""
            record["error_text"] = (
                "" if outcome.ok else (outcome.attempts[-1].error if outcome.attempts else "")
            )
            if data is not None:
                record["sql"] = outcome.sql if outcome.prerepaired else outcome.attempts[-1].sql
                if outcome.ok:
                    record["guard_ok"] = True
                    record["stage"] = "guard"
                    try:
                        actual = run_guarded(conn, outcome.sql)
                        record["exec_ok"] = True
                        record["stage"] = "exec"
                        record["match"] = results_match(
                            expected, actual.rows, order_matters=item.order_matters
                        )
                        record["stage"] = "match" if record["match"] else "wrong_rows"
                    except QueryTimeout:
                        record["error"] = "timeout"
                    except psycopg.Error as exc:
                        conn.rollback()
                        record["error"] = str(exc).strip().splitlines()[0][:150]
                else:
                    record["guard_ok"] = False
                    # Valid JSON, but the Guard or plain EXPLAIN rejected the SQL every time.
                    record["stage"] = "verify"
                    record["error"] = "verify:" + outcome.attempts[-1].error[:150]
            else:
                record["raw"] = replies[-1].text[:200]
            record["first_try_ok"] = outcome.attempts[0].error == "" if outcome.attempts else False
            records.append(record)
            flag = "MATCH" if record.get("match") else record["stage"]
            print(f"[{n}/{len(golden)}] {item.id}: {flag} ({seconds:.1f}s)", flush=True)

    total = len(records)
    pct = lambda k: 100 * sum(1 for r in records if r.get(k)) / total  # noqa: E731
    seconds = [r["seconds"] for r in records]
    by_diff: dict[str, list[bool]] = defaultdict(list)
    for r in records:
        by_diff[r["difficulty"]].append(bool(r.get("match")))
    summary = {
        "label": label,
        "mode": args.mode,
        "split": args.split,
        "repair": args.repair,
        "retries": args.retries if args.repair else 0,
        "prerepair": args.prerepair,
        "prerepaired": sum(1 for r in records if r.get("prerepaired")),
        "prompt_version": _run_prompt_version(records),
        "value_hints": args.value_hints,
        "constrained_json": args.constrained_json,
        "constrained_applied": sum(1 for r in records if r.get("constrained")),
        "examples_k": args.examples,
        "items_with_examples": sum(1 for r in records if r["examples_rendered"]),
        "date": datetime.now(UTC).isoformat(timespec="seconds"),
        "n": total,
        "json_valid_pct": round(pct("json_ok"), 1),
        "guard_pass_pct": round(pct("guard_ok"), 1),
        "executes_pct": round(pct("exec_ok"), 1),
        "execution_accuracy_pct": round(pct("match"), 1),
        "by_difficulty": {d: f"{sum(v)}/{len(v)}" for d, v in sorted(by_diff.items())},
        "latency_s": {
            "p50": round(statistics.median(seconds), 2),
            "p95": round(percentile(seconds, 0.95), 2),
        },
        "avg_prompt_tokens": round(
            statistics.mean(r["prompt_tokens"] for r in records if r.get("prompt_tokens")), 0
        ),
        "errors": Counter(r["error"] for r in records if r.get("error")).most_common(8),
    }
    out_dir = REPO_ROOT / "eval" / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"{label}.json").write_text(
        json.dumps({"summary": summary, "items": records}, indent=2, default=str), encoding="utf-8"
    )
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
